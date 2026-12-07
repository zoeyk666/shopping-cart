"""Mac-local order journal. Reserve before native dispatch, observe on every replay."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import sqlite3

from model import HandError, NotDispatched, Receipts


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _digest(value):
    return hashlib.sha256(_json(value).encode()).hexdigest()


def _now():
    return datetime.now(timezone.utc).isoformat()


def _text(value, what):
    if not isinstance(value, str) or not value.strip() or not value.isprintable():
        raise HandError("incomplete_purchase", "缺少可核对的" + what + "。")
    return value.strip()


def _number(value, what, minimum=0):
    if type(value) is not int or value < minimum:
        raise HandError("incomplete_purchase", what + "必须为有效整数，金额单位为分。")
    return value


def _line(raw, platform):
    if not isinstance(raw, dict):
        raise HandError("incomplete_purchase", "商品行必须为对象。")
    specs = raw.get("specs")
    if not isinstance(specs, list) or not specs:
        raise HandError("incomplete_purchase", "商品行缺少准确规格。")
    line = dict(product=_text(raw.get("product"), "商品全名"),
                specs=sorted(set(_text(s, "规格") for s in specs)),
                quantity=_number(raw.get("quantity"), "数量", 1),
                unit_price_cents=_number(raw.get("unit_price_cents"), "商品单价"))
    for key in ("item_id", "sku_id"):
        value = raw.get(key)
        line[key] = None if value is None and platform == "hema" else _text(value, key)
    if "sales_unit" in raw:
        line["sales_unit"] = _text(raw["sales_unit"], "销售单位")
    if "line_total_cents" in raw:
        line["line_total_cents"] = _number(raw["line_total_cents"], "商品行总价")
        if line["line_total_cents"] != line["unit_price_cents"] * line["quantity"]:
            raise HandError("price_unconfirmed", "行总价和单价、数量不符。")
    return line


def _identity(line):
    if line["item_id"] and line["sku_id"]:
        return [line["item_id"], line["sku_id"]]
    return [line["product"], line["specs"]]


def _same_product(wanted, actual):
    exact_sku = (wanted.get("item_id") and wanted.get("sku_id") and
                 wanted["item_id"] == actual.get("item_id") and
                 wanted["sku_id"] == actual.get("sku_id"))
    return (actual["product"] == wanted["product"] and
            (exact_sku or actual["specs"] == wanted["specs"]) and
            all(wanted[k] is None or actual[k] == wanted[k] for k in ("item_id", "sku_id")))


def _overlaps(a, b):
    return _identity(a) == _identity(b) or _same_product(a, b) or _same_product(b, a)


def _lines(raw, platform):
    if not isinstance(raw, list) or not raw:
        raise HandError("incomplete_purchase", "缺少要下单的商品明细。")
    lines = sorted((_line(row, platform) for row in raw), key=_json)
    for i, line in enumerate(lines):
        if any(_overlaps(line, other) for other in lines[:i]):
            raise HandError("ambiguous_item", "有重复或无法区分的商品行，请合并目标数量。")
    return lines


def _match_lines(wanted, actual):
    if len(wanted) != len(actual):
        return False
    for row in wanted:
        matches = [line for line in actual if _same_product(row, line)]
        if len(matches) != 1 or any(matches[0][key] != row[key]
                                    for key in ("quantity", "unit_price_cents")):
            return False
    return True


def _quote(raw, platform, requested=None):
    if not isinstance(raw, dict):
        raise HandError("checkout_unconfirmed", "当前页面没有可验证的结算预览。")
    quote = dict(items=_lines(raw.get("items"), platform),
                 address_alias=_text(raw.get("address_alias"), "收货地址别名"),
                 delivery=_text(raw.get("delivery"), "配送承诺"),
                 total_cents=_number(raw.get("total_cents"), "订单实付总价"),
                 payment_method=_text(raw.get("payment_method"), "支付渠道"))
    if raw.get("address_mode") == "use_current" and platform in {"hema", "taobao"}:
        quote["address_mode"] = "use_current"
        if platform == "hema":
            quote.update(goods_cents=_number(raw.get("goods_cents"), "商品金额"),
                         packing_cents=_number(raw.get("packing_cents"), "环保包装费"))
        _text(raw.get("address_ref"), "当前地点指纹")
    _delivery_result(quote, requested)
    if platform == "hema" and raw.get("shipping") is not None:
        quote["shipping"] = raw["shipping"]
    for key in ("checkout_ref", "address_ref", "payment_ref"):
        if raw.get(key):
            quote[key] = _text(raw[key], key)
    # A relative mainland delivery label can look identical after midnight
    # while referring to another actual day.
    for offset, labels in ((2, ("后天", "后日")), (1, ("明天", "明日", "次日", "明晨")),
                           (0, ("今天", "今日", "今晚"))):
        if any(label in quote["delivery"] for label in labels):
            today = datetime.now(timezone(timedelta(hours=8))).date()
            quote["delivery_date"] = (today + timedelta(days=offset)).isoformat()
            break
    return quote


def _delivery_result(quote, requested):
    if requested == "next_morning" and "delivery_status" not in quote:
        from purchase_ax import next_morning
        quote.update(delivery_requested=requested,
                     delivery_status="matched" if next_morning(quote["delivery"]) else "fallback")


def _public_quote(quote, requested=None):
    result = {k: v for k, v in quote.items() if k not in ("address_ref", "checkout_ref", "payment_ref")}
    if quote.get("address_mode") == "use_current":
        result["address_ref"] = quote["address_ref"]
    _delivery_result(result, requested)  # Includes outstanding previews created by older clients.
    return result


def _date(raw):
    if not isinstance(raw, str):
        return None
    try:
        value = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return value if value.utcoffset() is not None else None


class Purchase:
    platforms = ("taobao", "hema")

    def __init__(self, adapter, path=None):
        self.adapter = adapter
        self.platform = adapter.platform
        if self.platform not in self.platforms:
            raise HandError("platform_unsupported", "订单操作支持淘宝与盒马。")
        self.path = Path(path) if path is not None else (
            Path.home() / "Library" / "Application Support" / "shopping-hand" / "purchases.sqlite3")
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Open with private mode from the instant the journal file exists.
        fd = os.open(str(self.path), os.O_RDWR | os.O_CREAT, 0o600)
        os.close(fd)
        self.db = sqlite3.connect(str(self.path), timeout=30)
        self.db.row_factory = sqlite3.Row
        self.receipts = Receipts(self.db)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS purchase_order (
                id TEXT PRIMARY KEY, platform TEXT NOT NULL, intent TEXT, quote TEXT,
                quote_key TEXT, submitted_at TEXT, order_ref TEXT,
                detail TEXT, confirmed_at TEXT,
                UNIQUE(platform, order_ref)
            );
            CREATE INDEX IF NOT EXISTS purchase_quote ON purchase_order(platform, quote_key);
            CREATE TABLE IF NOT EXISTS purchase_add (
                op TEXT NOT NULL, product_key TEXT NOT NULL, line TEXT NOT NULL,
                before_qty INTEGER NOT NULL, confirmed_at TEXT,
                retry_count INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (op, product_key)
            );
        """)
        columns = {row[1] for row in self.db.execute("PRAGMA table_info(purchase_add)")}
        if "retry_count" not in columns:
            with self.db:
                self.db.execute("ALTER TABLE purchase_add ADD COLUMN retry_count INTEGER NOT NULL DEFAULT 0")

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.db.close()

    @contextmanager
    def _ui(self):
        # SQLite reservations outlive this lock. flock also serializes native
        # foreground navigation across CLI processes, including read-back calls.
        lock_path = self.path.parent / "purchase-ui.lock"
        with os.fdopen(os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600), "r+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    def _operation(self, op, create=False):
        _text(op, "operation_id")
        if op.strip() != op or len(op) > 128:
            raise HandError("invalid_operation_id", "operation_id 应为 1 至 128 个可打印字符。")
        if create:
            with self.db:
                self.db.execute("INSERT OR IGNORE INTO purchase_order (id, platform) VALUES (?, ?)",
                                (op, self.platform))
        row = self.db.execute("SELECT * FROM purchase_order WHERE id=?", (op,)).fetchone()
        if row is None:
            raise HandError("unknown_operation", "本机未找到该操作记录。")
        if row["platform"] != self.platform:
            raise HandError("operation_conflict", "该 operation_id 已绑定其他平台。")
        return row

    def _key(self, op, stage, product_key=None):
        return "purchase-" + _digest([self.platform, op, stage, product_key])

    def _reserve(self, key):
        if not self.receipts.reserve(key):
            raise HandError("operation_already_attempted", "该动作已预留，只允许读回。")

    @staticmethod
    def _same_basket(a, b):
        # A changed price on a retry does not identify a new order.
        return (len(a) == len(b) and all(any(_overlaps(x, y) and x["quantity"] == y["quantity"]
                                             for y in b) for x in a))

    def _unresolved(self, op, quote):
        previous = self.db.execute("SELECT * FROM purchase_order WHERE platform=? AND id<>? AND "
                                   "submitted_at IS NOT NULL AND confirmed_at IS NULL", (self.platform, op))
        for order in previous:
            if self.receipts.status(self._key(order["id"], "submit")) != "unknown":
                continue
            prior = json.loads(order["quote"])
            same_ref = prior.get("checkout_ref") and prior["checkout_ref"] == quote.get("checkout_ref")
            same_dest = (prior["address_ref"] == quote["address_ref"] if
                         prior.get("address_ref") and quote.get("address_ref") else
                         prior["address_alias"] == quote["address_alias"])
            if same_ref or (same_dest and self._same_basket(prior["items"], quote["items"])):
                raise HandError("previous_order_unknown", "相同结算有未核实的订单，请只读回执 " + order["id"] + "。")

    def _cart(self):
        cart = self.adapter.cart()
        if not isinstance(cart, dict) or not isinstance(cart.get("items"), list) or cart.get("complete") is False:
            raise HandError("cart_incomplete", "未能读全当前购物车。")
        items = []
        for row in cart["items"]:
            if not isinstance(row, dict):
                raise HandError("cart_incomplete", "购物车商品行未能读回。")
            item = dict(product=_text(row.get("product"), "购物车商品名"), specs=[])
            specs = row.get("specs")
            if specs is not None:
                if not isinstance(specs, list):
                    raise HandError("cart_incomplete", "购物车规格格式未核实。")
                item["specs"] = sorted(set(_text(s, "购物车规格") for s in specs))
            for key in ("item_id", "sku_id"):
                item[key] = _text(row[key], key) if row.get(key) is not None else None
            for key, minimum in (("quantity", 1), ("unit_price_cents", 0)):
                item[key] = _number(row[key], key, minimum) if row.get(key) is not None else None
            item["selected"] = row.get("selected") if type(row.get("selected")) is bool else None
            items.append(item)
        return {"items": items}

    def cart(self):
        with self._ui():
            return self._cart()

    @staticmethod
    def _cart_quantity(cart, wanted):
        rows = []
        for item in cart["items"]:
            ids = ("item_id", "sku_id")
            if any(wanted[k] and item[k] and wanted[k] != item[k] for k in ids):
                continue
            same_sku = all(wanted[k] and wanted[k] == item[k] for k in ids)
            same_item_id = wanted["item_id"] and wanted["item_id"] == item["item_id"]
            if not same_item_id and wanted["product"] != item["product"]:
                continue
            expected, observed = set(wanted["specs"]), set(item["specs"])
            if not same_sku and expected - observed and observed - expected:
                continue
            if not _same_product(wanted, item) or item["quantity"] is None or item["unit_price_cents"] is None:
                raise HandError("cart_item_unconfirmed", "可能属于本单的购物车行缺少对应的规格、编号、数量或单价。")
            rows.append(item)
        if len(rows) > 1:
            raise HandError("ambiguous_item", "购物车有多个相同商品规格行。")
        if not rows:
            return 0
        if rows[0]["unit_price_cents"] != wanted["unit_price_cents"]:
            raise HandError("price_changed", "购物车单价与所选商品单价不一致。")
        return rows[0]["quantity"]

    def _add_result(self, op, line, before, observed, state, reason=None):
        result = dict(operation_id=op, state=state, line=line, before_quantity=before,
                      observed_quantity=observed)
        if reason:
            result["observation"] = reason
        return result

    def _badge_add_result(self, op, line, state, before=None, after=None, reason=None):
        result = dict(operation_id=op, state=state, line=line, source="cart_badge")
        if before is not None:
            result["cart_badge_before"] = before
        if after is not None:
            result["cart_badge_after"] = after
        if reason:
            result["observation"] = reason
        return result

    def _finish_add(self, op, key, wanted, before, observed):
        if observed == wanted["quantity"]:
            self.receipts.observe(self._key(op, "add", key), "confirmed")
            with self.db:
                self.db.execute("UPDATE purchase_add SET confirmed_at=COALESCE(confirmed_at,?) "
                                "WHERE op=? AND product_key=?", (_now(), op, key))
            return self._add_result(op, wanted, before, observed, "confirmed")
        return self._add_result(op, wanted, before, observed, "unknown", "cart_delta_unconfirmed")

    def _read_additions(self, op, cart):
        results = []
        for entry in self.db.execute("SELECT * FROM purchase_add WHERE op=?", (op,)):
            key = entry["product_key"]
            state = self.receipts.status(self._key(op, "add", key))
            if state is None:
                # Preparation ended before the native dispatch boundary.
                continue
            line = json.loads(entry["line"])
            current = self._cart_quantity(cart, line)
            if entry["before_qty"] < 0:
                if current == line["quantity"]:
                    self.receipts.observe(self._key(op, "add", key), "confirmed")
                    with self.db:
                        self.db.execute("UPDATE purchase_add SET confirmed_at=COALESCE(confirmed_at,?) "
                                        "WHERE op=? AND product_key=?", (_now(), op, key))
                    results.append(self._badge_add_result(op, line, "confirmed", reason="final_cart"))
                else:
                    results.append(self._badge_add_result(op, line, "unknown",
                                                         reason="cart_quantity_pending"))
                continue
            if state == "confirmed":
                result = self._add_result(op, line, entry["before_qty"], current, state)
                if current != line["quantity"]:
                    result["observation"] = "cart_changed_since_add"
            else:
                result = self._finish_add(op, key, line, entry["before_qty"], current)
            results.append(result)
        return results

    def add(self, operation_id, line):
        op = operation_id
        wanted = _line(line, self.platform)
        search_query = _text(line["search_query"], "搜索词") if line.get("search_query") else None
        if search_query and len(search_query.encode("utf-16-le")) > 240:
            raise HandError("invalid_search_query", "搜索词最多为 120 个 UTF-16 单元。")
        key = _digest(_identity(wanted))
        receipt_key = self._key(op, "add", key)
        with self._ui():
            order = self._operation(op, create=True)
            continuous = self.platform == "hema" and getattr(self.adapter, "continuous_add", False)
            old = self.db.execute("SELECT * FROM purchase_add WHERE op=? AND product_key=?", (op, key)).fetchone()
            if old and old["line"] != _json(wanted):
                raise HandError("operation_conflict", "同一加购操作已绑定其他数量或价格。")
            if old and self.receipts.status(receipt_key) == "confirmed" and not continuous:
                result = self._add_result(op, wanted, old["before_qty"], wanted["quantity"], "confirmed")
                result["source"] = "saved_cart_receipt"
                return result
            if order["quote"]:
                raise HandError("preview_already_bound", "该操作已绑定订单预览。")
            if continuous:
                status = self.receipts.status(receipt_key)
                if old and status == "confirmed":
                    result = self._badge_add_result(op, wanted, "confirmed", reason="saved_cart_badge")
                    return result
                if old and status == "unknown":
                    return self._badge_add_result(op, wanted, "pending_cart_check", reason="do_not_replay")
                current_cart = getattr(self.adapter, "current_cart", lambda: None)()
                if current_cart is not None:
                    observed = self._cart_quantity(current_cart, wanted)
                    if observed > 0:
                        with self.db:
                            self.db.execute("INSERT OR REPLACE INTO purchase_add "
                                            "(op,product_key,line,before_qty,confirmed_at) VALUES (?,?,?,-1,?)",
                                            (op, key, _json(wanted), _now()))
                        if self.receipts.status(receipt_key) is None:
                            self._reserve(receipt_key)
                        self.receipts.observe(receipt_key, "confirmed")
                        return self._badge_add_result(op, wanted, "confirmed",
                                                     reason="already_in_current_cart")
                others = self.db.execute("SELECT a.* FROM purchase_add a JOIN purchase_order o ON a.op=o.id "
                                         "WHERE o.platform=? AND a.op<>? AND a.confirmed_at IS NULL",
                                         (self.platform, op)).fetchall()
                if any(_overlaps(json.loads(prior["line"]), wanted) and
                       self.receipts.status(self._key(prior["op"], "add", prior["product_key"])) == "unknown"
                       for prior in others):
                    raise HandError("previous_add_unknown", "同一规格有未核实的加购，只能在最终购物车核对。")
                with self.db:
                    self.db.execute("INSERT OR REPLACE INTO purchase_add (op,product_key,line,before_qty) "
                                    "VALUES (?,?,?,-1)", (op, key, _json(wanted)))
                try:
                    detail = dict(wanted)
                    if search_query:
                        detail["search_query"] = search_query
                    badge = self.adapter.add(detail, lambda: self._reserve(receipt_key))
                    if self.receipts.status(receipt_key) is None:
                        raise HandError("dispatch_unconfirmed", "没有加购动作回执。")
                except NotDispatched:
                    self.receipts.release_unposted(receipt_key)
                    raise
                except HandError as exc:
                    if not self.receipts.status(receipt_key):
                        raise
                    return self._badge_add_result(op, wanted, "unknown", reason=exc.code)
                before, after = badge.get("before_count"), badge.get("after_count")
                if type(before) is int and type(after) is int and after == before + 1:
                    # An aggregate badge is enough to continue browsing, never
                    # evidence that this particular SKU was added.
                    return self._badge_add_result(op, wanted, "pending_cart_check", before, after)
                if badge.get("transition") in {"catalog", "detail", "cart"}:
                    return self._badge_add_result(op, wanted, "pending_cart_check", before, after,
                                                  "returned_to_" + badge["transition"])
                return self._badge_add_result(op, wanted, "unknown", before, after,
                                              "cart_badge_unchanged")
            status = self.receipts.status(receipt_key)
            if old and status == "unknown" and hasattr(self.adapter, "continue_add"):
                try:
                    self.adapter.continue_add(wanted)
                except NotDispatched:
                    pass
                except HandError as exc:
                    return self._add_result(op, wanted, old["before_qty"], None,
                                            "unknown", exc.code)
            observed = self._cart_quantity(self._cart(), wanted)
            if old and status == "unknown":
                result = self._finish_add(op, key, wanted, old["before_qty"], observed)
                if result["state"] == "confirmed":
                    return result
                # Cart additions are reversible target-state changes. A fresh
                # cart below the target may continue under the same operation;
                # each CLI invocation still dispatches at most once. Submit/pay
                # stay at-most-once.
                if self.platform != "taobao" or observed >= wanted["quantity"]:
                    return result
                self.receipts.release_unposted(receipt_key)
                with self.db:
                    self.db.execute("UPDATE purchase_add SET before_qty=?,retry_count=retry_count+1 "
                                    "WHERE op=? AND product_key=?", (observed, op, key))
                old = self.db.execute("SELECT * FROM purchase_add WHERE op=? AND product_key=?",
                                      (op, key)).fetchone()
            # A different operation ID cannot repeat an unobserved add to this SKU.
            others = self.db.execute("SELECT a.* FROM purchase_add a JOIN purchase_order o ON a.op=o.id "
                                     "WHERE o.platform=? AND a.op<>? AND a.confirmed_at IS NULL",
                                     (self.platform, op)).fetchall()
            for prior in others:
                previous = json.loads(prior["line"])
                if not _overlaps(previous, wanted):
                    continue
                prior_key = self._key(prior["op"], "add", prior["product_key"])
                if self.receipts.status(prior_key) == "unknown":
                    if observed != previous["quantity"] or previous["unit_price_cents"] != wanted["unit_price_cents"]:
                        raise HandError("previous_add_unknown", "同一规格有未核实的加购，只能先读回购物车。")
                    self._finish_add(prior["op"], prior["product_key"], previous, prior["before_qty"], observed)
            if observed > wanted["quantity"]:
                raise HandError("cart_quantity_conflict", "购物车中的该规格件数已高于本单目标。")
            with self.db:
                if old:
                    self.db.execute("UPDATE purchase_add SET line=?,before_qty=?,confirmed_at=NULL "
                                    "WHERE op=? AND product_key=?", (_json(wanted), observed, op, key))
                else:
                    self.db.execute("INSERT INTO purchase_add (op,product_key,line,before_qty) "
                                    "VALUES (?,?,?,?)", (op, key, _json(wanted), observed))
            if observed < wanted["quantity"]:
                try:
                    detail = dict(wanted, quantity=wanted["quantity"] - observed)
                    if search_query:
                        detail["search_query"] = search_query
                    dispatched = self.adapter.add(detail, lambda: self._reserve(receipt_key))
                    if self.receipts.status(receipt_key) is None:
                        raise HandError("dispatch_unconfirmed", "没有加购动作回执。")
                except NotDispatched:
                    self.receipts.release_unposted(receipt_key)
                    raise
                except HandError as exc:
                    if not self.receipts.status(receipt_key):
                        raise
                    return self._add_result(op, wanted, observed, None, "unknown", exc.code)
                if self.platform == "taobao" and isinstance(dispatched, dict) and dispatched.get("defer_cart_check") is True:
                    return self._add_result(op, wanted, observed, None, "unknown", "post_click_surface_pending")
                try:
                    current = self._cart_quantity(self._cart(), wanted)
                except HandError as exc:
                    return self._add_result(op, wanted, observed, None, "unknown", exc.code)
            else:
                self._reserve(receipt_key)
                current = observed
            return self._finish_add(op, key, wanted, observed, current)

    def checkout(self, operation_id, lines, address_alias, delivery=None, *, use_current=False):
        op = operation_id
        lines = _lines(lines, self.platform)
        alias = _text(address_alias, "地址别名")
        delivery = "as_shown" if delivery is None else _text(delivery, "配送选择")
        if type(use_current) is not bool or (use_current and self.platform not in {"hema", "taobao"}):
            raise HandError("invalid_address_mode", "use_current 仅接受淘宝或盒马当前确认页的显式布尔值。")
        requested = dict(items=lines, address_alias=alias, delivery=delivery)
        if use_current:
            requested["use_current"] = True
        intent = _json(requested)
        with self._ui():
            row = self._operation(op, create=True)
            if row["intent"] and intent != row["intent"]:
                raise HandError("operation_conflict", "此 operation_id 已绑定另一组商品、地址或配送选择。")
            if self.receipts.status(self._key(op, "submit")):
                return self._observe_order(row)
            previous = json.loads(row["quote"]) if row["quote"] else None
            quote = None
            if use_current:
                if hasattr(self.adapter, "enter_current_confirmation"):
                    self.adapter.enter_current_confirmation(lines)
                raw, _ = self.adapter.current_confirmation(lines, alias, previous.get("address_ref") if previous else None)
                quote = _quote(raw, self.platform, delivery)
            elif previous:
                try:
                    quote = self._read_checkout(previous)
                except HandError as exc:
                    if exc.code != "checkout_page_required":
                        raise
            from_cart = quote is None
            if from_cart:
                cart = self._cart()
                additions = self._read_additions(op, cart)
                if any(a["state"] == "unknown" and a.get("source") != "cart_badge" for a in additions):
                    raise HandError("previous_add_unknown", "本操作仍有未核实的加购，请先核对购物车。")
                for line in lines:
                    observed = self._cart_quantity(cart, line)
                    if observed == 0 or (observed != line["quantity"] and not (
                            self.platform == "hema" and getattr(self.adapter, "continuous_add", False))):
                        raise HandError("cart_quantity_conflict", "购物车内目标规格件数与本单不符。")
                quote = _quote(self.adapter.checkout(lines, alias, delivery), self.platform, delivery)
            if (not _match_lines(lines, quote["items"]) or quote["address_alias"] != alias or
                    (previous and previous.get("address_ref") != quote.get("address_ref")) or
                    (delivery not in ("next_morning", "as_shown") and quote["delivery"] != delivery)):
                raise HandError("checkout_mismatch", "结算的商品、数量、地址或配送与本单不符。")
            if self.platform == "hema" and getattr(self.adapter, "continuous_add", False):
                for entry in self.db.execute("SELECT * FROM purchase_add WHERE op=? AND before_qty<0", (op,)):
                    line = json.loads(entry["line"])
                    if any(_identity(line) == _identity(current) for current in quote["items"]):
                        key = entry["product_key"]
                        self.receipts.observe(self._key(op, "add", key), "confirmed")
                        with self.db:
                            self.db.execute("UPDATE purchase_add SET confirmed_at=COALESCE(confirmed_at,?) "
                                            "WHERE op=? AND product_key=?", (_now(), op, key))
            self._unresolved(op, quote)
            if from_cart:
                # A verified basket -> checkout transition after payment also covers
                # items manually re-added by the buyer, without a journaled add.
                for old in self.db.execute("SELECT id,quote,detail FROM purchase_order WHERE platform=? "
                                           "AND id<>? AND order_ref IS NOT NULL", (self.platform, op)):
                    paid = (old["detail"] and json.loads(old["detail"]).get("paid") is True or
                            self.receipts.status(self._key(old["id"], "pay")) == "confirmed")
                    if paid and self._same_basket(json.loads(old["quote"])["items"], lines):
                        evidence = self._key(op, "cart_after_payment", old["id"])
                        self.receipts.reserve(evidence)
                        self.receipts.observe(evidence, "confirmed")
            key = _digest({k: v for k, v in quote.items() if k != "checkout_ref"})
            with self.db:
                self.db.execute("UPDATE purchase_order SET intent=?,quote=?,quote_key=? WHERE id=?",
                                (intent, _json(quote), key, op))
            result = dict(operation_id=op, state="previewed", quote=_public_quote(quote, delivery))
            if previous and previous != quote:
                result.update(refreshed=True, previous_total_cents=previous["total_cents"])
            return result

    def _read_checkout(self, quote):
        if quote.get("address_mode") == "use_current":
            raw, _ = self.adapter.current_confirmation(quote["items"], quote["address_alias"], quote["address_ref"])
            return _quote(raw, self.platform, quote.get("delivery_requested"))
        current = _quote(self.adapter.read_checkout(quote["address_alias"], address_ref=quote.get("address_ref")),
                         self.platform, quote.get("delivery_requested"))
        if "shipping" not in quote and not any(v is not None for v in current.get("shipping", {}).values()):
            current.pop("shipping", None)  # A preview from before shipping facts were recorded.
        return current

    def _other_attempt(self, row, quote):
        attempts = self.db.execute("SELECT * FROM purchase_order WHERE platform=? AND id<>? "
                                   "AND submitted_at IS NOT NULL", (self.platform, row["id"])).fetchall()
        for previous in attempts:
            state = self.receipts.status(self._key(previous["id"], "submit"))
            if state is None or state == "failed":
                continue
            old_quote = json.loads(previous["quote"])
            same_ref = quote.get("checkout_ref") and quote["checkout_ref"] == old_quote.get("checkout_ref")
            if same_ref:
                return previous["id"]
            same_dest = (old_quote["address_ref"] == quote["address_ref"] if
                         old_quote.get("address_ref") and quote.get("address_ref") else
                         old_quote["address_alias"] == quote["address_alias"])
            if not same_dest or not self._same_basket(old_quote["items"], quote["items"]):
                continue
            if self.receipts.status(self._key(row["id"], "cart_after_payment", previous["id"])) == "confirmed":
                continue
            if not previous["confirmed_at"]:
                return previous["id"]
            # With no distinguishable native checkout identity, a later order
            # needs positive evidence these items were added for a new basket.
            if (quote.get("checkout_ref") and old_quote.get("checkout_ref") and
                    quote["checkout_ref"] != old_quote["checkout_ref"]):
                continue
            fresh = [json.loads(a[0]) for a in self.db.execute(
                "SELECT line FROM purchase_add WHERE op=? AND confirmed_at>? AND before_qty=0",
                (row["id"], previous["confirmed_at"]))]
            if not _match_lines(fresh, quote["items"]):
                return previous["id"]
        return None

    def submit(self, operation_id):
        op = operation_id
        with self._ui():
            row = self._operation(op)
            if not row["quote"]:
                raise HandError("preview_required", "请先用此 operation_id 取得具体结算预览。")
            key = self._key(op, "submit")
            if self.receipts.status(key):
                return self._observe_order(row)
            quote = json.loads(row["quote"])
            self._unresolved(op, quote)
            if self._read_checkout(quote) != quote:
                raise HandError("quote_changed", "结算商品、地址、配送、总价或支付方式已变化。")
            previous = self._other_attempt(row, quote)
            if previous:
                raise HandError("checkout_already_attempted", "该结算已由 operation_id " + previous + " 尝试提交。")
            def reserve():
                with self.db:
                    self.db.execute("UPDATE purchase_order SET submitted_at=? WHERE id=?", (_now(), op))
                self._reserve(key)

            try:
                native_quote = (quote if quote.get("address_mode") == "use_current" else
                                {k: v for k, v in quote.items() if k not in ("delivery_date", "delivery_status", "delivery_requested")})
                dispatch = self.adapter.submit_once(native_quote, reserve)
            except NotDispatched:
                self.receipts.release_unposted(key)
                with self.db:
                    self.db.execute("UPDATE purchase_order SET submitted_at=NULL WHERE id=?", (op,))
                raise
            except HandError as exc:
                if not self.receipts.status(key):
                    raise
                if exc.code in ("verification_required", "authentication_required", "login_required"):
                    return dict(operation_id=op, state="unknown", observation=exc.code)
                observation = self._observe_order(self._operation(op))
                observation["dispatch_observation"] = exc.code
                return observation
            if not self.receipts.status(key):
                raise HandError("dispatch_unconfirmed", "没有原生提交动作回执。")
            if isinstance(dispatch, dict) and dispatch.get("order_ref"):
                ref = _text(dispatch["order_ref"], "订单回执标识")
                self._bind_ref(op, ref)
            return self._observe_order(self._operation(op))

    def _bind_ref(self, op, ref):
        try:
            with self.db:
                updated = self.db.execute("UPDATE purchase_order SET order_ref=? WHERE id=? AND "
                                          "(order_ref IS NULL OR order_ref=?)", (ref, op, ref))
                if not updated.rowcount:
                    raise HandError("receipt_already_bound", "操作与另一个订单回执已绑定。")
        except sqlite3.IntegrityError as exc:
            raise HandError("receipt_already_bound", "这个订单回执已绑定另一笔操作。") from exc

    def _read_order(self, row):
        quote = json.loads(row["quote"])
        detail = self.adapter.receipt(dict(quote, operation_id=row["id"], submitted_at=row["submitted_at"],
                                           order_ref=row["order_ref"]))
        if not isinstance(detail, dict) or not detail.get("order_ref"):
            return None
        ref = _text(detail["order_ref"], "订单标识")
        if row["order_ref"] is not None and row["order_ref"] != ref:
            return None
        checkout_ref = quote.get("checkout_ref")
        if checkout_ref and detail.get("checkout_ref") and checkout_ref != detail["checkout_ref"]:
            return None
        # A second person can create an identical order at a later time. Only
        # a native reference links a detached read-back to the attempted checkout.
        if row["order_ref"] != ref and not (checkout_ref and checkout_ref == detail.get("checkout_ref")):
            return None
        ordered = _date(detail.get("placed_at"))
        items = _lines(detail.get("items"), self.platform)
        total = _number(detail.get("total_cents"), "订单详情实付金额")
        if total != quote["total_cents"] or not _match_lines(quote["items"], items):
            return None
        for field in ("address_alias", "payment_method", "address_ref", "payment_ref"):
            if field.endswith("_ref") and not quote.get(field):
                continue
            if field not in detail:
                continue
            if detail.get(field) != quote.get(field):
                return None
        result = dict(order_ref=ref, status=_text(detail.get("status"), "订单状态"),
                      total_cents=quote["total_cents"], items=items)
        for fld in ("address_alias", "delivery", "payment_method"):
            if detail.get(fld):
                result[fld] = detail[fld]
        if ordered:
            result["placed_at"] = ordered.isoformat()
        if type(detail.get("paid")) is bool:
            result["paid"] = detail["paid"]
        return result

    def _observe_order(self, row):
        op = row["id"]
        previous = json.loads(row["detail"]) if row["detail"] else None
        failed = getattr(self.adapter, "submission_failure", None)
        submit_key = self._key(op, "submit")
        if (failed and row["order_ref"] is None and row["confirmed_at"] is None and
                self.receipts.status(submit_key) == "unknown"):
            failure = failed(json.loads(row["quote"]))
            if failure:
                # The exact native page states that no order was created, so
                # this dispatched attempt can be released and refreshed under
                # the same operation id without risking a duplicate order.
                self.receipts.release_unposted(submit_key)
                with self.db:
                    self.db.execute("UPDATE purchase_order SET submitted_at=NULL WHERE id=?", (op,))
                return dict(operation_id=op, state="failed",
                            observation=failure.get("reason", "submission_failed"), retryable=True)
        try:
            detail = self._read_order(row)
        except HandError as exc:
            observed = exc.code
            detail = None
        else:
            observed = "order_not_identified"
        if detail is None:
            cashier_read = getattr(self.adapter, "cashier_receipt", None)
            if cashier_read and observed not in {"authentication_required", "verification_required", "login_required", "unsupported_cashier"}:
                quote = json.loads(row["quote"])
                try:
                    cash = cashier_read(dict(quote, order_ref=row["order_ref"]))
                except HandError as exc:
                    cash, observed = None, exc.code
                if cash and (row["order_ref"] and row["order_ref"] == cash["order_ref"] or
                             quote.get("checkout_ref") and quote["checkout_ref"] == cash.get("checkout_ref")):
                    if (cash["total_cents"] == quote["total_cents"] and cash["payment_method"] == quote["payment_method"]
                            and (not quote.get("payment_ref") or quote["payment_ref"] == cash.get("payment_ref"))):
                        if cash.get("order_ref"):
                            if row["order_ref"] and row["order_ref"] != cash["order_ref"]:
                                raise HandError("payment_mismatch", "收银台所示订单已变化。")
                            self._bind_ref(op, cash["order_ref"])
                        with self.db:
                            self.db.execute("UPDATE purchase_order SET confirmed_at=COALESCE(confirmed_at,?) WHERE id=?",
                                            (_now(), op))
                        self.receipts.observe(self._key(op, "submit"), "confirmed")
                        if cash["state"] == "paid":
                            self.receipts.reserve(self._key(op, "pay"))
                            self.receipts.observe(self._key(op, "pay"), "confirmed")
                        return dict(operation_id=op, state="paid" if cash["state"] == "paid" else "awaiting_payment",
                                    order_ref=cash["order_ref"], total_cents=cash["total_cents"],
                                    payment_method=cash["payment_method"], source="cashier")
            result = dict(operation_id=op, state="confirmed" if previous else "unknown", observation=observed)
            if previous:
                result["last_detail"] = previous
            return result
        self._bind_ref(op, detail["order_ref"])
        with self.db:
            self.db.execute("UPDATE purchase_order SET detail=?, confirmed_at=COALESCE(confirmed_at,?) WHERE id=?",
                            (_json(detail), _now(), op))
        self.receipts.observe(self._key(op, "submit"), "confirmed")
        if detail.get("paid") is True:
            self.receipts.observe(self._key(op, "pay"), "confirmed")
        return dict(operation_id=op, state="confirmed", detail=detail)

    def _quick_payment(self, row, *, execute):
        op = row["id"]
        inspect = getattr(self.adapter, "quick_payment", None)
        key = self._key(op, "pay")
        if (self.platform != "hema" or not inspect or row["order_ref"] or not row["submitted_at"] or
                not row["quote"] or self.receipts.status(self._key(op, "submit")) != "unknown" or
                self.receipts.status(key)):
            return None
        quote = json.loads(row["quote"])
        if quote.get("payment_method") != "支付宝":
            return None
        proof = inspect(quote)
        if proof is None:
            return None
        if proof.get("total_cents") != quote["total_cents"] or not proof.get("signature") or not proof.get("window"):
            raise HandError("payment_mismatch", "免密页与该操作绑定的金额或窗口不符。")
        # The sheet lacks an order reference. A later submission or two still
        # unclaimed submissions for this amount would break the continuation.
        others = self.db.execute("SELECT * FROM purchase_order WHERE platform=? AND id<>? AND submitted_at IS NOT NULL",
                                 (self.platform, op))
        for other in others:
            if self.receipts.status(self._key(other["id"], "submit")) == "failed":
                continue
            if (other["submitted_at"] >= row["submitted_at"] or
                    not other["confirmed_at"] and json.loads(other["quote"])["total_cents"] == quote["total_cents"]):
                raise HandError("payment_mismatch", "该窗口不能唯一归属本次提交。")
        if not execute:
            return dict(operation_id=op, state="ready_to_pay", submit_receipt="unknown", order_ref=None,
                        total_cents=quote["total_cents"], payment_method="支付宝默认支付顺序",
                        source="hema_quick_pay")
        try:
            self.adapter.pay_quick_once(proof, lambda: self._reserve(key))
        except NotDispatched:
            self.receipts.release_unposted(key)
            raise
        except HandError as exc:
            if not self.receipts.status(key):
                raise
            return dict(operation_id=op, state="unknown", observation=exc.code)
        if not self.receipts.status(key):
            raise HandError("dispatch_unconfirmed", "没有原生付款动作回执。")
        try:
            result = self.adapter.quick_payment_result(proof, quote)
        except HandError as exc:
            return dict(operation_id=op, state="unknown", observation=exc.code)
        if not result:
            return dict(operation_id=op, state="unknown", observation="payment_not_identified")
        if result["order_ref"]:
            self._bind_ref(op, result["order_ref"])
        with self.db:
            self.db.execute("UPDATE purchase_order SET confirmed_at=COALESCE(confirmed_at,?) WHERE id=?", (_now(), op))
        self.receipts.observe(self._key(op, "submit"), "confirmed")
        if result["paid"]:
            self.receipts.observe(key, "confirmed")
        return dict(operation_id=op, state="paid" if result["paid"] else "unknown", submit_receipt="confirmed",
                    order_ref=result["order_ref"], total_cents=quote["total_cents"], source="hema_quick_pay")

    def receipt(self, operation_id):
        with self._ui():
            row = self._operation(operation_id)
            if self.receipts.status(self._key(operation_id, "submit")):
                if self.receipts.status(self._key(operation_id, "pay")) == "confirmed" and not row["detail"]:
                    if row["order_ref"]:
                        order = self._observe_order(row)
                        if order.get("detail"):
                            return order
                    return dict(operation_id=operation_id, state="paid", order_ref=row["order_ref"])
                quick = self._quick_payment(row, execute=False)
                if quick is not None:
                    return quick
                return self._observe_order(row)
            if row["quote"]:
                return dict(operation_id=operation_id, state="previewed", quote=_public_quote(json.loads(row["quote"]), json.loads(row["intent"])["delivery"]))
            cart = self._cart()
            additions = self._read_additions(operation_id, cart)
            return dict(operation_id=operation_id, state="cart_observed", additions=additions)

    def pay(self, operation_id):
        op = operation_id
        with self._ui():
            row = self._operation(op)
            if not self.receipts.status(self._key(op, "submit")):
                raise HandError("confirmed_order_required", "尚无该操作的原生提交回执。")
            key = self._key(op, "pay")
            if self.receipts.status(key) == "confirmed":
                return dict(operation_id=op, state="paid", order_ref=row["order_ref"])
            if self.receipts.status(key):
                observation = self._observe_order(row)
                return dict(operation_id=op, state="paid" if self.receipts.status(key) == "confirmed" else "unknown",
                            order=observation)
            quick = self._quick_payment(row, execute=True)
            if quick is not None:
                return quick
            if not row["order_ref"]:
                # The native result may have arrived after submit returned.
                observation = self._observe_order(row)
                row = self._operation(op)
                if not row["order_ref"] and observation.get("state") not in {"awaiting_payment","paid"}:
                    raise HandError(observation.get("observation") if observation.get("observation") in {
                        "authentication_required", "verification_required", "unsupported_cashier"} else "confirmed_order_required",
                                    "当前原生回执尚未与该次提交建立关联。")
            if (row["detail"] and json.loads(row["detail"]).get("paid") is True) or self.receipts.status(key) == "confirmed":
                return dict(operation_id=op, state="paid", order_ref=row["order_ref"])
            quote = json.loads(row["quote"])
            try:
                if row["order_ref"]:
                    payment = (self.adapter.read_payment(row["order_ref"], checkout_ref=quote["checkout_ref"])
                               if quote.get("checkout_ref") else self.adapter.read_payment(row["order_ref"]))
                else:
                    payment = self.adapter.cashier_receipt(quote)
            except HandError as exc:
                if exc.code != "payment_page_required":
                    raise
                observed = self._observe_order(row)
                if (observed.get("detail") or {}).get("paid") or self.receipts.status(key) == "confirmed":
                    return dict(operation_id=op, state="paid", order_ref=row["order_ref"])
                if not self._operation(op)["detail"]:
                    raise HandError("confirmed_order_required", "没有可导航的已核实待付详情。")
                nav_key = self._key(op, "cashier_navigation")
                if self.receipts.status(nav_key):
                    return dict(operation_id=op, state="unknown", observation="cashier_navigation_pending")
                try:
                    payment = self.adapter.open_cashier(row["order_ref"], lambda: self._reserve(nav_key),
                                                        checkout_ref=quote.get("checkout_ref"))
                except HandError as nav_error:
                    if self.receipts.status(nav_key):
                        return dict(operation_id=op, state="unknown", observation=nav_error.code)
                    raise
            if isinstance(payment, dict) and payment.get("state") == "authentication_required":
                raise HandError("authentication_required", "原生支付页正在等待本人认证。")
            if (not isinstance(payment, dict) or
                    not (row["order_ref"] and payment.get("order_ref") == row["order_ref"] or
                         quote.get("checkout_ref") and payment.get("checkout_ref") == quote["checkout_ref"]) or
                    (row["order_ref"] and payment.get("order_ref") and row["order_ref"] != payment["order_ref"]) or
                    (quote.get("checkout_ref") and payment.get("checkout_ref") and quote["checkout_ref"] != payment["checkout_ref"]) or
                    type(payment.get("total_cents")) is not int or payment["total_cents"] != quote["total_cents"] or
                    payment.get("payment_method") != quote["payment_method"] or
                    quote.get("payment_ref") and payment.get("payment_ref") != quote["payment_ref"]):
                raise HandError("payment_mismatch", "付款页的订单、金额或渠道没有与已核实订单一致。")
            state = payment.get("state")
            if state == "paid":
                self.receipts.reserve(key)
                self.receipts.observe(key, "confirmed")
                return dict(operation_id=op, state="paid", order_ref=row["order_ref"])
            if state != "payable":
                raise HandError("payment_unconfirmed", "当前页没有此订单的独立付款确认。")
            bound = dict(order_ref=payment.get("order_ref"), total_cents=quote["total_cents"],
                         payment_method=quote["payment_method"], state="payable")
            if payment.get("checkout_ref"):
                bound["checkout_ref"] = payment["checkout_ref"]
            if quote.get("payment_ref"):
                bound["payment_ref"] = quote["payment_ref"]
            try:
                self.adapter.pay_once(bound, lambda: self._reserve(key))
            except NotDispatched:
                self.receipts.release_unposted(key)
                raise
            except HandError as exc:
                if not self.receipts.status(key):
                    raise
                return dict(operation_id=op, state="unknown", observation=exc.code)
            if not self.receipts.status(key):
                raise HandError("dispatch_unconfirmed", "没有原生付款动作回执。")
            observation = self._observe_order(row)
            paid = self.receipts.status(key) == "confirmed"
            return dict(operation_id=op, state="paid" if paid else "unknown", order=observation)
