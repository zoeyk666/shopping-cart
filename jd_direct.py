"""One JD detail-page purchase attempt per originating request. No cart replay."""
from __future__ import annotations

import json
import re
from datetime import timedelta

from commerce import jd_place_ref
from model import HandError
from native import strings, visible
from purchase import Purchase, _json, _now, _date
from purchase_ax import cents, field, native_time, order_ref


def _eta(labels):
    return next((m[1] for s in labels if
                 (m := re.fullmatch(r"预计\s*(\d{1,2}:\d{2})\s*送达(?:[（(].*?[）)])?", s))), None)


def _target(rows, q):
    live = [r for r in rows if visible(r)]
    buttons = [r for r in live if r.get("role") == "AXButton"]
    labels = {s for r in rows for s in strings(r)}
    place_refs = {jd_place_ref(m[1]) for r in buttons for s in strings(r)
                  if (m := re.fullmatch(
                      r"(.+?)[，,]\s*(?:京东秒送|商家自送)\s*约\s*\d+\s*分钟", s))}
    if (not isinstance(q, dict) or not all(isinstance(q.get(k), str) and q[k].strip()
            for k in ("product", "selected", "button", "destination_ref"))
            or not re.fullmatch(r"(?:补贴价|券后价)?\s*[¥￥]\s*\d+(?:\.\d{1,2})?\s*立即购买", q["button"])
            or not re.fullmatch(r"已选[：:].+[，,]\s*[1-9]\d*件", q["selected"])
            or place_refs != {q["destination_ref"]}
            or not any(s.lstrip("\ufffc ").strip() == q["product"] for r in live
                       if r.get("role") in {"AXStaticText", "AXGenericElement"} for s in strings(r))
            or not any(q["selected"] in strings(r) for r in buttons)
            or _eta(labels) or labels.intersection({"支付成功", "订单详情", "待付款", "收银台"})
            or any(s.startswith("已选中京东白条") for s in labels)):
        raise HandError("jd_detail_changed", "当前商品、规格、地点或页面与选定的单品不符，未点购买。")
    targets = [r for r in buttons if q["button"] in strings(r)]
    if len(targets) != 1:
        raise HandError("jd_button_changed", "当前报价或购买按钮已变化，未点购买。")
    return targets[0]


class JDDirect(Purchase):
    platforms = ("jd",)

    def buy(self, op, source):
        with self._ui():
            row = self._operation(op, create=True)
            key = self._key(op, "submit")
            if self.receipts.status(key):
                return self._read(row)  # Even stale/replaced stdin cannot trigger another click.
            try:
                q = json.load(source)
            except (ValueError, UnicodeError) as exc:
                raise HandError("invalid_json", "请传入刚选好的京东商品详情。") from exc
            target = _target(self.adapter.snapshot(), q)
            intent = {k: q[k] for k in ("product", "selected", "button", "destination_ref")}
            with self.db:
                self.db.execute("UPDATE purchase_order SET intent=?, submitted_at=? WHERE id=?",
                                (_json(intent), _now(), op))
                self._reserve(key)  # durable before posting, including on timeout/process death
            row = self._operation(op)
            try:
                self.adapter.call("press", ref=target)
            except HandError:
                return self._read(row)
            return self._read(row, fresh=True)

    def receipt(self, op):
        with self._ui():
            return self._read(self._operation(op))

    def _read(self, row, fresh=False):
        op = row["id"]
        if row["detail"] and json.loads(row["detail"]).get("state") == "paid":
            return json.loads(row["detail"])
        if not self.receipts.status(self._key(op, "submit")):
            return dict(operation_id=op, state="not_attempted")
        q = json.loads(row["intent"])
        result = dict(operation_id=op, state="unknown", observation="order_not_identified")
        try:
            rows = self.adapter.snapshot()
            # Only follow an explicitly named read-only link. A payment button is never navigation.
            page_words = {s for r in rows if visible(r) for s in strings(r)}
            if not fresh and page_words.intersection({"支付成功", "下单成功"}) and not any(
                    s.endswith("立即购买") for s in page_words):
                links = [r for r in rows if visible(r) and r.get("role") in {"AXButton", "AXLink"}
                         and strings(r) == ["查看订单"]]
                if len(links) == 1:
                    self.adapter.press(links[0])
                    rows = self.adapter.wait(lambda p: p if any("订单详情" in strings(r)
                                             for r in p) else None, "order_not_identified")
            elif not fresh and "首页" in page_words and not page_words.intersection({"订单详情", "全部订单"}):
                links = [r for r in rows if visible(r) and r.get("role") in {"AXButton", "AXLink"}
                         and strings(r) in (["我的订单"], ["订单"])]
                if len(links) == 1:
                    self.adapter.press(links[0])
                    rows = self.adapter.wait(lambda p: p if any(set(strings(r)) & {"订单列表", "全部订单", "订单详情"}
                                                                for r in p) else None, "order_not_identified")
            labels = {s for r in rows for s in strings(r)}
            # The old detail footer can survive underneath a cashier. Never press it.
            eta = _eta(labels)
            if eta:
                result.update(observation="delivery_eta", eta=eta)
            live = {s for r in rows if visible(r) and r.get("role") != "AXGroup" for s in strings(r)}
            payment = {cents(m[1]) for s in live if
                       (m := re.fullmatch(r"(?:白条|钱包|微信|银行卡)?付款\s*([¥￥]\d+(?:\.\d{1,2})?)(?:，共优惠.*)?", s))}
            if (fresh and "支付成功" in live and "查看订单" in live and len(payment) == 1
                    and not any(s.endswith("立即购买") for s in live)):
                result.update(state="paid", observation="payment_success", paid_cents=payment.pop())
            else:
                if "订单详情" not in live and live.intersection({"订单列表", "全部订单"}):
                    # Never combine a product from one list row with a status from another.
                    cells = [r["path"] + "." for r in rows if r.get("role") in {"AXRow", "AXCell", "AXListItem"}]
                    candidates = [[r for r in rows if r["path"].startswith(prefix)] for prefix in cells]
                    candidates = [block for block in candidates if any(
                        visible(r) and q["product"] in strings(r) for r in block)]
                    if len(candidates) != 1:
                        return result
                    rows = candidates[0]
                    live = {s for r in rows if visible(r) and r.get("role") != "AXGroup" for s in strings(r)}
                elif "订单详情" not in live:
                    return result
                number, _ = field(rows, ("订单编号", "订单号"), False)
                placed, _ = field(rows, ("下单时间", "创建时间"), False)
                created, start = native_time(placed), _date(row["submitted_at"])
                status, _ = field(rows, ("订单状态", "支付状态"), False)
                place, _ = field(rows, ("配送至", "配送地址", "收货地址"), False)
                linked = number and row["order_ref"] == order_ref(number)
                spec, quantity = re.split(r"[，,](?=\s*[1-9]\d*件$)", q["selected"][3:])
                exact_selection = (q["selected"] in live or
                                   (spec in live and ("共" + quantity.strip()) in live))
                # On a detached read, do not claim an old payment screen or unrelated order.
                matches = (q["product"] in live and exact_selection and place and
                           jd_place_ref(place) == q["destination_ref"] and created and
                           start.replace(microsecond=0) <= created <= start + timedelta(minutes=2))
                if (number and (linked or matches)
                        and status in {"已付款", "支付成功", "待付款", "未付款"}):
                    self._bind_ref(op, order_ref(number))
                    result.update(state="paid" if status in {"已付款", "支付成功"} else "awaiting_payment",
                                  observation="matched_order_detail", order_ref=order_ref(number))
            if result["state"] == "paid":
                with self.db:
                    self.db.execute("UPDATE purchase_order SET detail=?,confirmed_at=? WHERE id=?",
                                    (_json(result), _now(), op))
                    self.receipts.observe(self._key(op, "submit"), "confirmed")
        except HandError as exc:
            result.update(state="unknown", observation=exc.code)
        return result
