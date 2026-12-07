"""Transaction pages in the signed-in native Hema and Taobao clients."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import re
import time
from urllib.parse import parse_qs, urlsplit

import hema
import hema_basket
import hema_confirm
import market
import taobao_cart
from commerce import _input as selection_text
from model import HandError, NotDispatched
from native import FIELDS, strings, visible

PAGE_TITLES = {
    "cart": ("购物车", "我的购物车", "购物袋"),
    "checkout": ("确认订单", "填写订单", "订单确认", "确认订单信息", "结算页"),
    "address": ("选择收货地址", "选择地址", "选择配送地址"),
    "schedule": ("选择配送时间", "选择送达时间", "预约配送时段"),
    "order": ("订单详情", "交易详情"),
    "orders": ("我的订单", "全部订单", "订单列表", "已买到的宝贝"),
    "success": ("订单提交成功", "下单成功", "订单创建成功", "支付成功"),
    "payment": ("确认付款", "收银台", "支付宝收银台", "确认支付"),
}
TAOBAO_HOSTS = {
    "cart": {"cart.taobao.com", "cart.m.taobao.com"},
    "checkout": {"buy.taobao.com", "buy.tmall.com", "buy.m.tmall.com", "buy.m.taobao.com"},
    "address": {"buy.taobao.com", "buy.tmall.com", "buy.m.tmall.com", "buy.m.taobao.com",
                "member1.taobao.com", "memberprod.alipay.com"},
    "order": {"trade.taobao.com", "trade.tmall.com", "buyertrade.taobao.com", "trade.m.taobao.com",
              "detail.i56.taobao.com"},
    "payment": {"cashier.alipay.com", "excashier.alipay.com", "mclient.alipay.com"},
}
TAOBAO_HOSTS["success"] = TAOBAO_HOSTS["checkout"] | TAOBAO_HOSTS["order"] | TAOBAO_HOSTS["payment"]
TAOBAO_HOSTS["schedule"] = TAOBAO_HOSTS["checkout"]
TAOBAO_HOSTS["orders"] = TAOBAO_HOSTS["order"]
CONTROL_ROLES = {"AXButton", "AXLink", "AXCheckBox", "AXRadioButton", "AXCell", "AXStaticText", "AXGenericElement"}
PROOF_FIELDS = ("path", "role", "title", "desc", "value", "identifier", "url", "selected", "enabled",
                "checkoutAddressSelected", "taobaoCheckoutSubmit")
LIST_NAMES = {"购物车商品", "购物车列表", "购物袋商品", "商品清单", "商品列表", "商品明细", "订单商品", "订单明细"}
LIST_ROLES = {"AXList", "AXTable", "AXGroup", "AXScrollArea"}
ROW_ROLES = {"AXRow", "AXCell", "AXListItem", "AXGroup"}
SUBMIT = {"提交订单", "确认下单", "立即下单", "提交订单并支付", "提交并支付", "立即支付"}
PAY = {"立即付款", "确认付款", "立即支付", "确认支付"}
PRIVATE = re.compile(r"收件人|收货地址|手机号|验证码|联系电话|1[3-9]\d{9}")
CHALLENGE = re.compile(r"请输入.{0,6}(?:验证码|密码)|输入支付密码|短信验证码|刷脸验证|人脸识别验证|请完成验证|安全验证|滑动验证|拖动滑块|Face\s*ID|Touch\s*ID", re.I)
PAY_METHOD = re.compile(r"(支付宝余额|支付宝|余额宝|花呗|微信支付|Apple Pay|银联|银行卡|信用卡|储蓄卡|货到付款|盒马礼品卡|盒马支付|亲情卡)")
AMOUNT = re.compile(r"(?:[￥¥]\s*(\d+(?:\.\d{1,2})?)|(\d+(?:\.\d{1,2})?)\s*元)")
COUNT = re.compile(r"(?:[x×X]\s*)?([1-9]\d{0,5})(?:\s*件|\s*份)?")
SHANGHAI = timezone(timedelta(hours=8))


def fail(code, message):
    raise HandError(code, message)


def words(row):
    return tuple(dict.fromkeys(x.strip() for s in strings(row) for x in s.splitlines() if x.strip()))


def under(rows, path):
    return [r for r in rows if r["path"] == path or r["path"].startswith(path + ".")]


def separate(rows):
    """Collapse a button and its own AX text into the same control."""
    paths = {r["path"] for r in rows}
    return [r for r in rows if not any(p.startswith(r["path"] + ".") for p in paths)]


def control(rows, names, code="control_unavailable"):
    def matches(r):
        return any(re.sub(r"[,，]\s*按钮$", "", s) in names for s in words(r))
    found = [r for r in rows if visible(r) and r["role"] in CONTROL_ROLES and matches(r)]
    # Prefer the real button over its label; do not suppress a different sibling.
    buttons = [r for r in found if r["role"] in {"AXButton", "AXCheckBox", "AXRadioButton", "AXLink"}]
    found = separate(buttons + [r for r in found if r not in buttons and
                                not any(r["path"].startswith(b["path"] + ".") for b in buttons)])
    if len(found) != 1:
        fail("ambiguous_control" if found else code, "当前交易页没有唯一匹配的操作控件。")
    return found[0]


def fixed(rows):
    return {s for r in rows if visible(r) for s in words(r)}


def guard(rows):
    # The AX helper blocks the challenge before retrieving text-field values.
    if any(CHALLENGE.search(s) for r in rows if r.get("box") or visible(r)
           for s in (r.get("title", ""), r.get("desc", ""), r.get("placeholder", ""))):
        fail("authentication_required", "请由本人在原生界面完成身份验证。")
    if fixed(rows) & {"请先登录", "请登录后继续", "手机号登录"}:
        fail("login_required", "购物客户端需要登录。")
    return rows


def hema_empty_cart(rows):
    """Hema's empty cart has an empty-state message + browse link, with the cart tab below it."""
    active = [r for r in rows if visible(r)]
    tabs = [r for r in active if r["role"] in {"AXButton", "AXGenericElement", "AXRadioButton"} and
            any(re.match(r"^(?:已选中[,， ]*)?购物车\s*标签\s*\d", s) for s in words(r))]
    if len(tabs) > 1:
        return []
    for row in active:
        if row["role"] not in {"AXStaticText", "AXGenericElement"}:
            continue
        if not any(len(s) < 48 and "购物车" in s and re.search(r"空空|空的|为空|空了|还是空", s)
                   and "清空" not in s for s in words(row)):
            continue
        parent = row["path"].rpartition(".")[0]
        browse = [r for r in active if r["path"].rpartition(".")[0] == parent and
                  any(re.sub(r"[,，]\s*按钮$", "", s) in {"去逛逛", "去逛一逛"} for s in words(r))]
        if len(browse) == 1:
            return [row, browse[0]] + tabs
    return []


_HEMA_PRODUCT_TOGGLE = re.compile(r"商品选中按钮[,，]\s*(已选中|未选中)")
_HEMA_CART_PRICE = re.compile(r"([￥¥]\s*\d+(?:\.\d{1,2})?)\s*[/／]\s*([^\s，,。/]{1,8})")


def hema_cart_footer(rows):
    footer = [r for r in rows if visible(r) and any(re.fullmatch(r"全选按钮[,，]\s*(?:已选中|未选中|部分选中)", s)
                                                    for s in words(r))]
    if len(footer) != 1 or "管理" not in fixed(rows):
        return []
    parent = footer[0]["path"].rpartition(".")[0]
    peers = [r for r in rows if (visible(r) or r.get("box")) and r["path"].rpartition(".")[0] == parent]
    sums = [r for r in peers if any(re.fullmatch(r"合计\s*[:：]\s*[¥￥]\s*\d+(?:\.\d{1,2})?", s)
                                    for s in words(r))]
    buttons = [r for r in peers if "结算按钮" in words(r)]
    return footer + sums + buttons if len(sums) == len(buttons) == 1 else []


def hema_continue_browsing(rows):
    if {"推荐搭配", "再逛逛"}.isdisjoint(fixed(rows)):
        return None
    dismiss = hema._recommendation_exit(rows)
    if not dismiss:
        fail("cart_navigation_unconfirmed", "未能将推荐搭配和唯一的再逛逛按钮绑定在同一层。")
    return dismiss


def hema_detail_cart_badge(rows):
    if not ("分享" in fixed(rows) and any(hema.DETAIL_PRICE.fullmatch(s) for s in fixed(rows))):
        return None
    found = [r for r in rows if visible(r) and r["role"] in {"AXButton","AXGenericElement"} and
             any(re.fullmatch(r"\d+\s*购物车", s) for s in words(r))]
    if len(found) > 1:
        fail("cart_navigation_unconfirmed", "商品页购物车角标不唯一。")
    return found[0] if found else None


def hema_results_cart_badge(rows):
    field = hema.result_field(rows)
    if field:
        parent = field["path"].rpartition(".")[0]
        matches = [r for r in rows if visible(r) and r["role"] in CONTROL_ROLES
                   and r["path"].rpartition(".")[0] == parent
                   and any(re.fullmatch(r"购物车，\s*\d+", s) for s in words(r))]
        if len(matches) > 1:
            fail("cart_navigation_unconfirmed", "盒马结果页顶部购物车入口不唯一。")
        if matches:
            return matches[0]
    return None


def hema_cart_badge_count(rows):
    """Read Hema's small cart marker without opening the cart."""
    row = None
    if "分享" in fixed(rows) and any(hema.DETAIL_PRICE.fullmatch(s) for s in fixed(rows)):
        matches = [r for r in rows if visible(r) and r["role"] in CONTROL_ROLES and any(
            re.fullmatch(r"\d+\s*购物车", s) for s in words(r))]
        if len(matches) == 1:
            row = matches[0]
        elif matches:
            fail("cart_badge_unconfirmed", "商品页购物车角标不唯一。")
    else:
        row = hema_results_cart_badge(rows)
    if row is None:
        return None
    values = set()
    for s in words(row):
        m = re.fullmatch(r"(\d+)\s*购物车", s) or re.fullmatch(r"购物车[,，]\s*(\d+)", s)
        if m:
            values.add(int(m[1]))
    if len(values) != 1:
        fail("cart_badge_unconfirmed", "购物车角标没有唯一的数字。")
    return values.pop()


def hema_cart_end(row):
    return row["role"] in {"AXStaticText", "AXHeading"} and any(
        re.fullmatch(r"推荐\s*[,，]\s*RECOMMEND", s) or s in {"为你推荐", "猜你喜欢", "去凑单"}
        for s in words(row))


def hema_flat_items(rows, footer, *, for_global_reset=False):
    """Read only checkbox-led sale units, between a shop header and its recommendations."""
    entries, evidence, groups = [], list(footer), {}
    store = None
    for i, row in enumerate(rows):
        text = words(row)
        if row is footer[0] or hema_cart_end(row):
            break
        if any(re.search(r"店铺.*按钮[,，]\s*(?:已选中|未选中)", s) for s in text):
            store = row["path"].rsplit(".", 2)[0]
            continue
        state = next((m[1] for s in text if (m := _HEMA_PRODUCT_TOGGLE.fullmatch(s))), None)
        if state is None or store is None or not row["path"].startswith(store + "."):
            continue
        path = row["path"].rpartition(".")[0]
        peers = []
        for other in rows[i+1:]:
            if not other["path"].startswith(path + "."):
                break
            if other["path"].rpartition(".")[0] != path:
                continue
            if hema_cart_end(other) or any(_HEMA_PRODUCT_TOGGLE.fullmatch(s) for s in words(other)):
                break
            peers.append(other)
        # A temporarily unavailable old item can expose an embedded replacement
        # offer (another name AND price), but no purchasable quantity. Do not
        # treat the offer as a cart line or hide any selected/uncertain old item.
        availability = [r for r in peers if r["role"] in {"AXGenericElement","AXStaticText"} and
                        any(re.fullmatch(r"预计今日\s*(?:[01]?\d|2[0-3])[:：][0-5]\d\s*可售", s.strip()) for s in strings(r))]
        if availability:
            family = under(rows, path)
            toggles = [r for r in family if any(_HEMA_PRODUCT_TOGGLE.fullmatch(s) for s in words(r))]
            states = {m[1] for s in text if (m := _HEMA_PRODUCT_TOGGLE.fullmatch(s))}
            qty_controls = any(r["role"] in FIELDS or any(
                re.fullmatch(r"(?:购买数量.*|(?:增|减)(?:加|少)?(?:数量)?|[+＋\-−])(?:[,，]\s*按钮)?", s)
                for s in words(r)) for r in family)
            selected_or_conflicting = states != {"未选中"} or row.get("selected") is True or row.get("value") in ("1", 1)
            if (len(availability) != 1 or len(toggles) != 1 or qty_controls or
                    (selected_or_conflicting and not for_global_reset)):
                fail("cart_item_unconfirmed", "暂不可售商品仍有勾选、数量或其他不一致的行证据。")
            evidence.extend([row] + availability)
            for group in (store, path):
                groups[group] = [r["path"] for r in rows if r["path"].rpartition(".")[0] == group]
            continue
        if any(re.search(r"换购|凑单", s) for r in peers for s in words(r)):
            continue
        price_rows = [r for r in peers if any(_HEMA_CART_PRICE.fullmatch(s) for s in words(r))]
        if len(price_rows) != 1:
            fail("price_unconfirmed", "盒马商品行没有唯一的销售单价。")
        price_row = price_rows[0]
        title = only((s.lstrip("\ufffc ").strip() for r in peers[:peers.index(price_row)]
                      if r["role"] in {"AXGenericElement","AXStaticText"} for s in words(r)
                      if s and not PRIVATE.search(s)), "product_unconfirmed")
        amounts = {cents(m[1]) for s in words(price_row) if (m := _HEMA_CART_PRICE.fullmatch(s))}
        units = {m[2] for s in words(price_row) if (m := _HEMA_CART_PRICE.fullmatch(s))}
        counts = set()
        qty_fields = [r for r in peers if r["role"] == "AXTextField"]
        if len(qty_fields) != 1:
            fail("quantity_unconfirmed", "盒马商品行的选购数量框不唯一。")
        for s in words(qty_fields[0]):
            m = re.fullmatch(r"(?:购买数量\s*[:：]?\s*)?([1-9]\d*)", s)
            if m:
                counts.add(int(m[1]))
        if len(counts) != 1 or len(amounts) != 1 or len(units) != 1:
            fail("cart_item_unconfirmed", "盒马购物车行数量或单价读回不一致。")
        def quantity_control(labels):
            matches = [r for r in peers if r["role"] in CONTROL_ROLES and any(
                re.sub(r"[,，]\s*按钮$", "", s).replace(" ", "") in labels for s in words(r))]
            if len(matches) != 1:
                fail("quantity_unconfirmed", "盒马商品行的加减数量控件不唯一。")
            return matches[0]
        minus = quantity_control({"减少数量", "减数量", "减少", "减", "-", "−"})
        plus = quantity_control({"增加数量", "增数量", "增加", "增", "+", "＋"})
        item_id, sku_id = product_ids(peers)
        produce = re.search(r"(\d+\s*(?:粒|个|枚)装)\s+(约\s*\d+(?:\.\d+)?\s*(?:kg|g|千克|克))$", title, re.I)
        line = dict(product=title, item_id=item_id, sku_id=sku_id, specs=list(produce.groups()) if produce else fixed_pack(title),
                    quantity=counts.pop(), unit_price_cents=amounts.pop(), selected=(state == "已选中"))
        entries.append((line, dict(row, cart_row_path=path, quantity_minus=minus, quantity_plus=plus, sales_unit=units.pop())))
        evidence.extend([row, price_row, qty_fields[0], minus, plus] + peers[:peers.index(price_row)])
        for group in (store,path):
            groups[group] = [r["path"] for r in rows if r["path"].rpartition(".")[0] == group]
    if not entries:
        fail("cart_incomplete", "盒马非空购物车的商品行未核实。")
    return entries, evidence, [dict(path=k,child_paths=v) for k,v in groups.items()]


def page_scope(rows, platform, stage):
    # AX snapshots can transiently include shell metadata records while an
    # Electron page is changing. They are not accessibility nodes and must not
    # make a read-only cart check crash before the transaction ledger reserves.
    rows = [r for r in guard(rows) if isinstance(r, dict)
            and isinstance(r.get("path"), str) and isinstance(r.get("role"), str)]
    roots = [r for r in rows if r["role"] == "AXWindow"]
    docs = [r for r in rows if r["role"] == "AXWebArea"]
    external = any(r.get("externalCashier") for r in roots)
    if external and stage not in {"payment", "success"}:
        fail(stage + "_page_required", "当前是独立收银台。")
    if docs and (platform == "taobao" or external):
        roots = [r for r in docs if market.web_host(r) in TAOBAO_HOSTS[stage]]
    candidates = []
    for root in roots:
        area = under(rows, root["path"])
        frames = {r["path"] for r in area if r["role"] == "AXWebArea" and r is not root}
        area = [r for r in area if not any(r["path"] == f or r["path"].startswith(f + ".") for f in frames)]
        controls = {r["path"] for r in area if r["role"] in {"AXButton", "AXLink", "AXCheckBox", "AXRadioButton"}}
        headings = [r for r in area if visible(r) and r["role"] in {"AXHeading", "AXStaticText", "AXWindow", "AXToolbar"}
                    and any(s in PAGE_TITLES[stage] for s in words(r)) and
                    not controls.intersection(market.ancestors(r["path"]))]
        if not headings and platform == "hema" and stage == "cart":
            headings = hema_empty_cart(area) or hema_cart_footer(area)
        if not headings and platform == "hema" and stage == "checkout":
            headings = hema_confirm.compact_headings(area)
        if (not headings and platform == "taobao" and stage == "cart" and
                market.web_host(root) == "cart.taobao.com" and taobao_cart.total_in(area) is not None and
                any(visible(r) and r["role"] in {"AXStaticText", "AXCheckBox", "AXLink"} for r in area)):
            headings = [r for r in area if any(taobao_cart.TOTAL.fullmatch(s) for s in words(r))]
        if headings:
            candidates.append((root, area, headings))
    if len(candidates) != 1:
        if external and stage == "payment":
            fail("unsupported_cashier", "未识别独立收银台的付款界面。")
        fail(stage + "_page_required", "请打开该平台对应的原生交易页面。")
    return candidates[0]


def taobao_action_page(driver, item_id, quantity):
    """Return a fresh detail snapshot with the selected quantity materialized.

    Taobao virtualizes long detail pages. ``market.preview`` can verify quantity
    and then scroll to the price, leaving the quantity nodes outside the next
    snapshot even though the SKU did not change. Bring that exact field back
    before building the native proof used by the reserved cart action.
    """
    page = driver.snapshot()
    area = market.detail(page, "taobao", item_id)
    if not area or market.quantity_on(area) != quantity:
        market.reveal_field(driver, item_id)
        page = driver.snapshot()
    return page


def field(rows, names, required=True):
    """Read a named value on one control or its immediately adjacent sibling."""
    matches = []
    for i, r in enumerate(rows):
        if not visible(r):
            continue
        labels = words(r)
        for s in labels:
            for name in names:
                m = re.fullmatch(re.escape(name) + r"\s*[:：]\s*(.+)", s)
                if m:
                    matches.append((m[1].strip(), [r]))
                elif s.rstrip(":：") == name:
                    other = [v for v in labels if v != s and v not in names]
                    if len(other) == 1:
                        matches.append((other[0], [r]))
                    elif i + 1 < len(rows):
                        sibling = rows[i + 1]
                        if (visible(sibling) and sibling["path"].rpartition(".")[0] == r["path"].rpartition(".")[0]
                                and sibling["role"] in {"AXStaticText", "AXGenericElement", "AXTextField"}
                                and len(words(sibling)) == 1 and words(sibling)[0] not in {":", "："}):
                            matches.append((words(sibling)[0], [r, sibling]))
                        elif (visible(sibling) and set(words(sibling)) in ({":"}, {"："}) and
                              i + 2 < len(rows)):
                            value = rows[i + 2]
                            if (visible(value) and value["path"].rpartition(".")[0] == r["path"].rpartition(".")[0]
                                    and value["role"] in {"AXStaticText", "AXGenericElement", "AXTextField"}
                                    and len(words(value)) == 1):
                                matches.append((words(value)[0], [r, sibling, value]))
    if len({v for v, _ in matches}) == 1:
        return matches[0][0], [r for _, evidence in matches for r in evidence]
    if matches or required:
        fail("field_unconfirmed", "交易页面字段缺失或存在多个不同值。")
    return None, []


def cents(s):
    m = AMOUNT.fullmatch(s or "")
    if not m:
        fail("price_unconfirmed", "页面没有唯一明确的人民币金额。")
    try:
        return int(Decimal(m[1] or m[2]) * 100)
    except InvalidOperation:
        fail("price_unconfirmed", "金额未能读回。")


def digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def only(values, code):
    values = set(v for v in values if v)
    if len(values) != 1:
        fail(code, "商品、规格或数量没有唯一的页面证据。")
    return values.pop()


def product_ids(rows):
    item, sku = set(), set()
    for r in rows:
        params = market.product_url(r) if r["role"] == "AXLink" else {}
        item.update(v for v in params.get("id", ()) if re.fullmatch(r"\d+", v))
        sku.update(v for v in params.get("skuId", ()) if re.fullmatch(r"\d+", v))
        for s in words(r):
            for regex, target in ((market.ITEM, item), (market.SKU, sku)):
                m = regex.fullmatch(s)
                if m:
                    target.add(m[1])
    if len(item) > 1 or len(sku) > 1:
        fail("ambiguous_product", "商品行包含多个商品或规格编号。")
    return next(iter(item), None), next(iter(sku), None)


def checked(r):
    if r.get("value") in ("1", "0"):
        return r["value"] == "1"
    if r.get("value") in ("2", "mixed", "indeterminate"):
        return None
    labs = words(r)
    if any("未选中" in s for s in labs):
        return False
    if any("已选中" in s for s in labs) or r.get("selected") is True:
        return True
    if r["role"] in {"AXCheckBox", "AXRadioButton"} and r.get("selected") is False:
        return False
    return None


def item_row(rows, platform, cart):
    displayed = [r for r in rows if visible(r)]
    title, _ = field(displayed, ("商品名称", "商品名", "宝贝名称", "商品标题"), False)
    if not title:
        labels = {s.lstrip("\ufffc ").strip() for r in displayed
                  if (r["role"] == "AXLink" and market.product_url(r).get("id")) or r["role"] == "AXHeading"
                  for s in words(r) if not PRIVATE.search(s)}
        if not labels and platform == "hema":
            labels = {s.lstrip("\ufffc ").strip() for r in displayed if r["role"] == "AXGenericElement"
                      for s in words(r) if fixed_pack(s) and not PRIVATE.search(s) and
                      not re.search(r"已选|可选|规格[:：]|数量|购物车|加购|[,，]按钮", s)}
        title = only(labels, "product_unconfirmed")
    if PRIVATE.search(title) or len(title) > 240:
        fail("product_unconfirmed", "商品标题格式未核实。")
    specs_text, _ = field(displayed, ("商品规格", "已选规格", "规格", "已选", "规格型号"), False)
    specs = [s.strip() for s in re.split(r"[；;、，,]", specs_text or "") if s.strip()]
    if not specs:
        for heading in ("颜色分类", "颜色", "尺码", "款式", "容量", "净含量", "包装规格"):
            v, _ = field(displayed, (heading,), False)
            if v:
                specs.append(v)
    if platform == "hema" and fixed_pack(title) and (
            not specs or len(specs) == 1 and variant_title_matches(title, specs[0], [])):
        specs = fixed_pack(title)
    if (not specs and not cart) or any(PRIVATE.search(v) for v in specs):
        fail("spec_unconfirmed", "商品行的规格尚未读回。")
    number, _ = field(displayed, ("购买数量", "商品数量", "数量"), False)
    counts = [COUNT.fullmatch(number)[1]] if number and COUNT.fullmatch(number) else []
    counts += [s.lstrip("xX× ").strip() for r in displayed for s in words(r) if re.fullmatch(r"[xX×]\s*[1-9]\d{0,5}", s)]
    counts += [r["value"] for r in displayed if r["role"] in {"AXTextField", "AXStepper", "AXIncrementor"} and
               re.fullmatch(r"[1-9]\d{0,5}", str(r.get("value", "")))]
    quantity = int(only(counts, "quantity_unconfirmed"))
    unit, _ = field(displayed, ("商品单价", "单价", "销售单价", "售价"), False)
    if not unit:
        candidates = {s for r in displayed for s in words(r) if AMOUNT.fullmatch(s)}
        if platform == "hema":
            candidates.update(m[1] for r in displayed for s in words(r) if (m := hema.CARD_PRICE.fullmatch(s)))
            candidates.update(m[1] + "元" for r in displayed for s in words(r) if (m := hema.DETAIL_PRICE.fullmatch(s)))
        if len(candidates) == 1:
            unit = candidates.pop()
        elif not cart:
            fail("price_unconfirmed", "该商品行缺少唯一单价。")
    item_id, sku_id = product_ids(displayed)
    if platform == "taobao" and not cart and not (item_id and sku_id):
        fail("sku_unconfirmed", "淘宝交易行未提供可绑定的商品与 SKU 编号。")
    line = dict(product=title, item_id=item_id, sku_id=sku_id, specs=list(dict.fromkeys(specs)),
                quantity=quantity, unit_price_cents=cents(unit) if unit else None)
    toggle = None
    if cart:
        toggles = [r for r in displayed if r["role"] in {"AXCheckBox", "AXRadioButton"} and checked(r) is not None]
        if len(toggles) != 1:
            fail("selection_unconfirmed", "商品行的独立选择状态未核实。")
        toggle = toggles[0]
        line["selected"] = checked(toggle)
    return line, toggle


def fixed_pack(title):
    """A sales-unit suffix on the exact Hema title, e.g. '150g/袋'."""
    # Count and approximate weight identify different aspects of a fruit pack.
    # Preserve both as displayed: 2 pieces and 4 pieces can both weigh 680g.
    fruit = re.search(r"([1-9]\d*粒装)\s*(约?\s*\d+(?:\.\d+)?\s*(?:kg|g|千克|克))\s*$", title, re.I)
    if fruit:
        return [part.strip() for part in fruit.groups()]
    unit = r"\d+(?:\.\d+)?\s*(?:kg|g|千克|克|ml|L|毫升|升|枚|个|只|片|袋|盒|包)"
    m = re.search(r"(" + unit + r"(?:\s+" + unit + r")*(?:\s*[/／]\s*(?:袋|盒|包|瓶|桶|份|枚|个))?"
                  r"(?:\s*[x×*]\s*\d+\s*(?:袋|盒|包|枚|个)?)?)\s*$", title, re.I)
    return [m[1]] if m else []


def variant_title_matches(title, chosen, others):
    """Bind a truncated Hema flavour to the complete product title independently of size."""
    def key(value):
        value = re.sub(r"(?:…+|\.{3,})\s*$", "", value).strip()
        value = re.sub(r"^(?:安心|盒马烘焙)\s*", "", value)
        return "".join(value.split()).casefold()
    text = "".join(title.split()).casefold()
    label = key(chosen)
    if len(label) < 6 or label not in text:
        return False
    for other in others:
        alt = key(other)
        if not alt or alt in text or label.startswith(alt) or alt.startswith(label):
            return False
    return True


_SHEET_SELECTION = re.compile(r"已选\s*[:：]\s*(.+)[,，]\s*([1-9]\d*)\s*([袋盒份件个包瓶桶提组套箱])")
_SHEET_PRICE = re.compile(r"(?:价格\s*)?([1-9]\d*|0)(\.\d{1,2})?元[,，]?\s*每([^\s，,。]{1,8})")


def sheet_selection(row):
    return next((m for s in words(row) if (m := _SHEET_SELECTION.fullmatch(s))), None)


def hema_add_sheet(page, wanted):
    """Bind the final button to its own sheet, not to the product behind it."""
    summaries = [r for r in page if visible(r) and sheet_selection(r)]
    if not summaries:
        return None
    if len(summaries) != 1:
        fail("spec_unconfirmed", "盒马弹层包含多个已选摘要。")
    summary = summaries[0]
    selected = sheet_selection(summary)
    for path in market.ancestors(summary["path"].rpartition(".")[0]):
        area = under(page, path)
        active = [r for r in area if visible(r)]
        buttons = [r for r in active if r["role"] == "AXButton" and "加入购物车" in words(r)]
        if not buttons:
            continue
        titles = [r for r in active if r["role"] in {"AXStaticText","AXGenericElement","AXHeading"} and
                  wanted["product"] in words(r)]
        prices = [(r,m) for r in active for s in words(r) if (m := _SHEET_PRICE.fullmatch(s))]
        if not titles or not prices:
            continue
        if len(buttons) != 1 or len(titles) != 1 or len(prices) != 1:
            fail("add_sheet_unconfirmed", "未能把唯一商品、单价和加购按钮绑定到同一规格弹层。")
        price_row, price = prices[0]
        if (cents(price[1] + (price[2] or "") + "元") != wanted["unit_price_cents"] or price[3] != selected[3]
                or wanted.get("sales_unit", price[3]) != price[3]):
            fail("price_unconfirmed", "盒马弹层的单价或计价单位与选购件数不匹配。")
        spec = selected[1].strip()
        requested = wanted["specs"]
        if sorted(re.split(r"\s*[,，、]\s*",spec)) != sorted(requested):
            # A fixed pack can display only the weight in its selection summary.
            # Match every displayed size and the remaining flavour against the exact title.
            packed = fixed_pack(wanted["product"])
            sizes = fixed_pack(spec)
            if (not packed or sorted(packed) != sorted(requested) or not sizes or
                    (sizes != packed if len(packed) > 1 else len(sizes) != 1 or
                     not all(x in packed[0].split() for x in sizes[0].split()))):
                fail("spec_unconfirmed", "规格弹层与目标销售包装不符。")
            # Strip the verified components from the end, leaving any flavour name.
            flavour = spec
            for size in reversed(sizes):
                flavour = flavour.rstrip().removesuffix(size)
            flavour = flavour.strip()
            if flavour:
                flavour = re.sub(r"^(?:安心|盒马烘焙)\s*", "", flavour)
                if not flavour or "".join(flavour.split()) not in "".join(wanted["product"].split()):
                    fail("spec_unconfirmed", "规格弹层选中的款式与商品全名不符。")
        minus = control(active, {"减少数量","减数量","减少","减","-","−"}, "quantity_unconfirmed")
        plus = control(active, {"增加数量","增数量","增加","增","+","＋"}, "quantity_unconfirmed")
        root = next((r for r in area if r["path"] == path), None)
        if root is None or (root["role"] == "AXWindow" and any(
                hema.DETAIL_PRICE.fullmatch(s) for r in active for s in words(r))):
            fail("add_sheet_unconfirmed", "弹层无法与背景详情区分。")
        item, sku = product_ids(active)
        if any(wanted.get(k) is not None and wanted[k] != obs for k,obs in (("item_id",item),("sku_id",sku))):
            fail("sku_unconfirmed", "规格弹层的商品或 SKU 编号不一致。")
        return dict(root=root, button=buttons[0], minus=minus, plus=plus, quantity=int(selected[2]),
                    proof=[titles[0],price_row,summary,minus,plus],
                    groups=[dict(path=path,child_paths=[r["path"] for r in area if
                                                       r["path"].rpartition(".")[0] == path])])
    return None


def section(rows, platform, cart):
    candidates = [r for r in rows if r["role"] in LIST_ROLES and
                  (set(words(r)) & LIST_NAMES or r.get("identifier") in {"cart-item-list", "order-item-list"})]
    if not candidates:
        # Webviews frequently expose the heading and the AXList as siblings.
        for i, r in enumerate(rows[:-1]):
            nxt = rows[i + 1]
            if (visible(r) and set(words(r)) & LIST_NAMES and nxt["role"] in LIST_ROLES and
                    r["path"].rpartition(".")[0] == nxt["path"].rpartition(".")[0]):
                candidates.append(nxt)
    if not candidates:
        # Native lists and web AXLists may have no accessible title. Their
        # direct rows still expose a product identity, count and row selectors.
        by_parent = {}
        for node in rows:
            by_parent.setdefault(node["path"].rpartition(".")[0], []).append(node)
        for root in rows:
            if root["role"] not in {"AXList", "AXTable", "AXGroup", "AXScrollArea"}:
                continue
            children = by_parent.get(root["path"], [])
            if not children or any(r["role"] not in ROW_ROLES for r in children):
                continue
            try:
                for child in children:
                    block = under(rows, child["path"])
                    if not any(r["path"] != child["path"] for r in block):
                        raise HandError("items_unconfirmed", "")
                    item_row(block, platform, cart)
            except HandError:
                continue
            candidates.append(root)
        # Skip wrapping groups; each identified immediate child must contain a
        # single cart/checkout row. Sibling lists remain ambiguous.
        candidates = separate(candidates)
    if len(candidates) != 1:
        fail("items_unconfirmed", "未找到该页面唯一的商品清单。")
    return candidates[0]


def extract_items(rows, platform, cart=False):
    if cart and platform == "hema":
        footer = hema_cart_footer(rows)
        if footer:
            return hema_flat_items(rows, footer)
    if cart and platform == "hema" and hema_empty_cart(rows):
        if not any(set(words(r)) & LIST_NAMES for r in rows):
            return [], [], []
    empty_copy = {s for r in rows if r.get("role") in {"AXStaticText", "AXHeading"}
                  for s in words(r)}
    if cart and empty_copy & {"购物车空空如也", "您的购物车空空如也，去首页逛逛吧",
                              "购物车还是空的", "购物车为空", "购物袋空空如也"}:
        if not any(set(words(r)) & LIST_NAMES for r in rows):
            return [], [], []
    box = section(rows, platform, cart)
    prefix = box["path"] + "."
    entries = [r for r in rows if r["path"].rpartition(".")[0] == box["path"]]
    result = []
    row_proof = [box]
    groups = [dict(path=box["path"], child_paths=[r["path"] for r in entries])]
    for entry in entries:
        if entry["role"] not in ROW_ROLES:
            if entry["role"] in {"AXHeading", "AXStaticText"} and set(words(entry)) <= LIST_NAMES:
                continue
            fail("items_unconfirmed", "商品清单中存在尚未识别的条目。")
        block = under(rows, entry["path"])
        line, toggle = item_row(block, platform, cart)
        if toggle is not None:
            toggle = dict(toggle, cart_row_path=entry["path"])
        result.append((line, toggle))
        row_proof.extend(r for r in block if r["path"].startswith(prefix) and
                         r["role"] in {"AXStaticText", "AXButton", "AXGenericElement", "AXLink",
                                       "AXTextField", "AXCheckBox", "AXRadioButton", "AXHeading"})
    if not result:
        fail("items_unconfirmed", "商品清单为空且缺少原生空车回执。")
    # Require agreement with the page total, since a virtualized list can omit
    # off-screen rows. The count is never inferred from the rows themselves.
    quantities, rows_count = set(), set()
    for r in rows:
        if not visible(r):
            continue
        for s in words(r):
            m = re.fullmatch(r"(?:共|合计|共计|商品总件数[：:]?)\s*(\d+)\s*件(?:商品)?", s)
            n = re.fullmatch(r"(?:共|共计)\s*(\d+)\s*(?:种|款|条)(?:商品)?", s)
            if m:
                quantities.add(int(m[1]))
            if n:
                rows_count.add(int(n[1]))
            if m or n:
                row_proof.append(r)
    if (not quantities and not rows_count or quantities and quantities != {sum(line["quantity"] for line, _ in result)}
            or rows_count and rows_count != {len(result)}):
        fail("cart_incomplete" if cart else "items_unconfirmed", "页面件数与已读取的全部商品行未能对应。")
    return result, row_proof, groups


def identity(line):
    return (line["product"], line.get("item_id"), line.get("sku_id"), tuple(sorted(line["specs"])),
            line["quantity"], line["unit_price_cents"])


def same_line(wanted, observed):
    exact_sku = (wanted.get("item_id") and wanted.get("sku_id") and
                 wanted["item_id"] == observed.get("item_id") and
                 wanted["sku_id"] == observed.get("sku_id"))
    return (wanted["product"] == observed["product"] and
            (exact_sku or sorted(wanted["specs"]) == sorted(observed["specs"]))
            and all(not wanted.get(k) or wanted[k] == observed.get(k) for k in ("item_id", "sku_id"))
            and all(wanted[k] == observed[k] for k in ("quantity", "unit_price_cents")))


def could_be_same(wanted, observed):
    if any(wanted.get(k) and observed.get(k) and wanted[k] != observed[k] for k in ("item_id", "sku_id")):
        return False
    if (wanted.get("item_id") and wanted.get("sku_id") and
            wanted["item_id"] == observed.get("item_id") and
            wanted["sku_id"] == observed.get("sku_id")):
        return wanted["product"] == observed["product"]
    return (wanted["product"] == observed["product"] and
            (not observed["specs"] or sorted(observed["specs"]) == sorted(wanted["specs"])))


def equal_lines(actual, expected):
    if len(actual) != len(expected):
        return False
    return (all(sum(same_line(w, r) for r in actual) == 1 for w in expected) and
            all(sum(same_line(w, r) for w in expected) == 1 for r in actual))


def payment_channel(text):
    if text and re.search(r"银行卡|借记卡|信用卡|储蓄卡|银行.{0,12}尾号", text):
        return "银行卡"
    if text and len(text) <= 80:
        options = PAY_METHOD.findall(text)
        if len(options) == 1:
            return options[0]
    fail("payment_unconfirmed", "当前选定的支付渠道未唯一读回。")


def clean_slot(value):
    if not value or len(value) > 64 or PRIVATE.search(value) or re.search(r"[\r\n]", value):
        fail("delivery_unconfirmed", "当前配送时间未能读回。")
    if not re.search(r"\d{1,2}[:：]\d{2}|\d[日号月天]|无需配送|快递|配送|送达|(?:今晚|今天|明天|明早|明晨|次日)送$|现货|发货|预计|工作日", value):
        fail("delivery_unconfirmed", "页面未提供可识别的配送承诺。")
    return value


def address_parts(raw, alias):
    clean = "".join(raw.split()).strip("：:")
    tagged = re.match(r"^(?:【([^】]+)】|\[([^\]]+)\])(.+)$", clean)
    if tagged:
        return tagged[3], tagged[1] or tagged[2]
    for separator in ("，", ",", "|"):
        if clean.startswith(alias + separator):
            return clean[len(alias + separator):], alias
    return clean, None


def address_identity(raw, alias, expected_ref=None):
    place, tag = address_parts(raw, alias)
    signature = digest(place)
    if place == alias or not place or tag and tag != alias or expected_ref and signature != expected_ref:
        fail("destination_unconfirmed", "当前配送地点与已核实的地点回读不同。")
    if not (tag == alias or expected_ref == signature):
        fail("destination_unconfirmed", "结算页配送地点与目标已存别名不匹配。")
    return signature


def order_ref(raw):
    if not raw or not re.fullmatch(r"[0-9A-Za-z-]{6,64}", raw):
        fail("order_unconfirmed", "原生订单编号未核实。")
    return digest(raw)


def shipping_facts(rows):
    """Only amounts and benefits explicitly displayed for this order."""
    fee, f = field(rows, ("运费", "配送费"), False)
    rebate, r = field(rows, ("运费减免", "配送费减免", "运费优惠", "配送费优惠"), False)
    uses, u = field(rows, ("免配权益剩余次数", "剩余免配次数", "免运费剩余次数", "本月剩余免配送次数"), False)
    status, a = field(rows, ("本单免配权益", "免配权益适用情况", "免运费权益适用情况", "免配权益"), False)
    count = re.fullmatch(r"(?:剩余)?\s*(\d+)\s*次?", uses or "")
    amount = 0 if fee in {"免运费", "免配送费", "免费"} else cents(fee) if fee else None
    deduction = cents(rebate.lstrip("-−－").strip()) if rebate else None
    applicable = status if status and re.fullmatch(
        r"(?:本单|本次)?(?:可用|不可用|适用|不适用|已使用|已抵扣|不可抵扣|未使用|已用完|已享免运费)", status) else None
    return dict(fee_cents=amount, reduction_cents=deduction,
                remaining_uses=int(count[1]) if count else None, applicability=applicable), f + r + u + a


def order_total(rows, shipping=None, item_subtotal=None):
    payable, proof = field(rows, ("应付总额","应付金额","实付款","实付金额","合计付款","实付总额","结算合计"), False)
    order, order_rows = field(rows, ("订单总额","订单总价","订单金额"), False)
    goods, goods_rows = field(rows, ("商品总额","商品金额","商品合计","商品小计"), False)
    if shipping is None:
        shipping, _ = shipping_facts(rows)
    footer_amounts = set()
    for button in rows:
        if not visible(button) or button["role"] not in CONTROL_ROLES or not any(
                any(s.startswith(n) for n in SUBMIT | PAY | {"去付款","去支付","前往收银台"}) for s in words(button)):
            continue
        parent = button["path"].rpartition(".")[0]
        # A footer may be flattened into the window. In that case only direct
        # siblings belong to it, not shop subtotals nested in the item list.
        scope = (under(rows, parent) if "." in parent else
                 [r for r in rows if r["path"].rpartition(".")[0] == parent])
        value, evidence = field(scope, ("合计","结算合计","合计金额"), False)
        if value:
            footer_amounts.add(cents(value))
            proof.extend(evidence)
    if payable:
        footer_amounts.add(cents(payable))
    if len(footer_amounts) > 1:
        fail("total_unconfirmed", "应付金额与结算栏合计不一致。")
    final = next(iter(footer_amounts), None)
    order_cents = cents(order) if order else None
    goods_cents = cents(goods) if goods else None
    fee, reduction = shipping["fee_cents"], shipping["reduction_cents"]
    if reduction is not None and fee is not None and reduction > fee:
        fail("total_unconfirmed", "运费减免超过页面明示的运费。")
    packing, packing_rows = field(rows, ("包装费","打包费"), False)
    discount, discount_rows = field(rows, ("商品优惠","订单优惠"), False)
    net = ((fee or 0) - (reduction or 0) + (cents(packing) if packing else 0)
           - (cents(discount.lstrip("-−－").strip()) if discount else 0))
    proof.extend(packing_rows + discount_rows)
    if final is None:
        # With no payable label a subtotal alone cannot establish a payable total.
        if order_cents is None or (goods_cents == order_cents and net) or (
                goods_cents is not None and goods_cents + net != order_cents):
            fail("total_unconfirmed", "页面没有可核对的最终应付金额。")
        final = order_cents
    subtotal = goods_cents if goods_cents is not None else item_subtotal
    if subtotal is not None and (fee is not None or reduction is not None or packing or discount):
        if subtotal + net != final:
            fail("total_unconfirmed", "商品金额、明示费用减免与最终合计不能相互核对。")
    if order_cents is not None and order_cents != final:
        if order_cents + net != final or goods_cents not in (None, order_cents):
            fail("total_unconfirmed", "订单金额与结算总额的差额无法由明示费用解释。")
    return "￥" + format(Decimal(final) / 100, ".2f"), proof + order_rows + goods_rows


def detail_link_ref(row):
    if row["role"] != "AXLink":
        return None
    try:
        url = urlsplit(row.get("url") or "")
        if (url.scheme != "https" or url.hostname not in TAOBAO_HOSTS["order"] or
                "detail" not in url.path.lower() or url.username or url.password):
            return None
        params = parse_qs(url.query)
        ids = {v for key in ("bizOrderId", "biz_order_id", "tradeId", "orderId") for v in params.get(key, ())
               if re.fullmatch(r"[0-9A-Za-z-]{6,64}", v)}
        return digest(ids.pop()) if len(ids) == 1 else None
    except ValueError:
        return None


def is_tomorrow(value):
    tomorrow = datetime.now(SHANGHAI).date() + timedelta(days=1)
    return (any(word in value for word in ("明天", "明日", "次日", "明晨")) or tomorrow.isoformat() in value or
            bool(re.search(rf"(?<!\d)0?{tomorrow.month}月0?{tomorrow.day}[日号]", value)))


def times(value):
    return [(int(h), int(m)) for h, m in re.findall(r"(\d{1,2})[:：](\d{2})", value)]


def morning(value):
    stamps = times(value)
    return bool(stamps and 5 <= stamps[0][0] < 12 and all(0 <= m < 60 for _, m in stamps)
                and (len(stamps) == 1 or stamps[-1] <= (12, 0)))


def next_morning(value, now=None):
    if re.search(r"已满|约满|不可选|不可约|售罄", value):
        return False
    if times(value):
        local = (now or datetime.now(SHANGHAI)).astimezone(SHANGHAI)
        if re.match(r"^(?:今日|今天)\s*", value):
            return morning(value) and times(value)[0] > (local.hour, local.minute)
        return is_tomorrow(value) and morning(value)
    return bool(re.fullmatch(r"(?:预计)?(?:明早|明晨|明天上午|明日上午|次日上午)(?:配送|送达|送)?", value))


def taobao_current_address(rows, alias, expected_ref=None):
    """Bind the selected desktop checkout address without exporting its text.

    Taobao's current desktop checkout keeps AXSelected false and exposes the
    chosen card through a renderer class that the native helper maps to
    ``checkoutAddressSelected``.  The initial home binding also requires the
    selected card to be the account's unique default address.
    """
    selected = [r for r in rows if r.get("checkoutAddressSelected") is True and
                r.get("role") == "AXGroup" and isinstance(r.get("path"), str)]
    if len(selected) != 1:
        fail("destination_unconfirmed", "当前确认页没有唯一的已选收货地址。")
    card = selected[0]
    wrap = card["path"].rpartition(".")[0]
    listing = wrap.rpartition(".")[0]
    section = listing.rpartition(".")[0]
    if not any(r["path"].startswith(section + ".") and "确认收货地址" in words(r) for r in rows):
        fail("destination_unconfirmed", "已选地址没有绑定到确认收货地址区域。")
    card_rows = under(rows, card["path"])
    values = []
    for row in card_rows:
        if row["role"] not in {"AXStaticText", "AXHeading"}:
            continue
        values.extend(s for s in words(row) if s and s not in values)
    tags = {s for s in values if s in {"默认", alias, "【" + alias + "】", "[" + alias + "]"}}
    material = ["".join(s.split()) for s in values if s not in tags]
    if len(material) < 3 or len(material) > 6 or any(PRIVATE.search(s) and "验证码" in s for s in material):
        fail("destination_unconfirmed", "已选地址的地点记录未能完整核对。")
    signature = digest("\x1f".join(material))
    if expected_ref and signature != expected_ref:
        fail("destination_unconfirmed", "当前收货地址与已核实地址不同。")
    if not expected_ref and not (alias in tags or alias == "家" and "默认" in tags):
        fail("destination_unconfirmed", "当前已选地址未能绑定到目标别名。")
    evidence = [card] + [r for r in card_rows if r["role"] in {"AXStaticText", "AXHeading"}]
    children = [r["path"] for r in rows if r["path"].rpartition(".")[0] == card["path"]]
    return signature, evidence, [dict(path=card["path"], child_paths=children)]


def _path_index(path):
    try:
        return tuple(int(part) for part in path.split(".")[1:])
    except ValueError:
        return tuple()


def _direct_currency_pairs(rows, parent):
    direct = sorted((r for r in rows if r["path"].rpartition(".")[0] == parent),
                    key=lambda r: _path_index(r["path"]))
    pairs = []
    for index, row in enumerate(direct[:-1]):
        if set(words(row)) not in ({"￥"}, {"¥"}):
            continue
        amount = only((s for s in words(direct[index + 1]) if re.fullmatch(r"\d+(?:\.\d{1,2})?", s)),
                      "price_unconfirmed")
        amount_rows = [direct[index + 1]]
        if (index + 3 < len(direct) and set(words(direct[index + 2])) == {"."} and
                len(words(direct[index + 3])) == 1 and re.fullmatch(r"\d{1,2}", words(direct[index + 3])[0])):
            amount += "." + words(direct[index + 3])[0]
            amount_rows.extend(direct[index + 2:index + 4])
        pairs.append((cents(words(row)[0] + amount), row, amount_rows, direct[:index]))
    return pairs


def taobao_checkout_items(rows, expected):
    """Read exact desktop checkout rows from their product links and row-local facts."""
    result, evidence, groups, scopes = [], [], [], set()
    for wanted in expected:
        links = []
        for row in rows:
            if not visible(row) or row["role"] != "AXLink" or wanted["product"] not in words(row):
                continue
            ids = market.product_url(row)
            if (wanted.get("item_id") in ids.get("id", ()) and
                    (not ids.get("skuId") or wanted.get("sku_id") in ids.get("skuId", ()) )):
                links.append(row)
        if len(links) != 1:
            fail("items_unconfirmed", "淘宝确认页的目标商品与 SKU 未唯一匹配。")
        link = links[0]
        scope = link["path"].rpartition(".")[0]
        if scope in scopes:
            fail("items_unconfirmed", "淘宝确认页的商品行无法彼此区分。")
        scopes.add(scope)
        block = under(rows, scope)
        direct = [r for r in block if r["path"].rpartition(".")[0] == scope]
        spec_rows, observed_specs = [], []
        for heading in ("商品规格", "已选规格", "规格", "规格型号", "颜色分类", "颜色",
                        "尺码", "款式", "容量", "净含量", "包装规格"):
            value, proof = field(block, (heading,), False)
            if value:
                observed_specs.append(heading + "：" + value)
                spec_rows.extend(proof)
        combined = re.sub(r"[\s\[\]【】()（）:：,，;；]", "", "".join(observed_specs)).casefold()
        if not observed_specs or any(re.sub(r"[\s\[\]【】()（）:：,，;；]", "", spec).casefold() not in combined
                                     for spec in wanted["specs"]):
            fail("spec_unconfirmed", "淘宝确认页的商品规格与目标 SKU 不一致。")
        quantity_rows = [r for r in block if visible(r) and r["role"] in {"AXTextField", "AXStepper", "AXIncrementor"}
                         and re.fullmatch(r"[1-9]\d{0,5}", str(r.get("value", "")))]
        quantities = {int(r["value"]) for r in quantity_rows}
        if quantities != {wanted["quantity"]} or len(quantity_rows) != 1:
            fail("quantity_unconfirmed", "淘宝确认页的商品数量与目标数量不一致。")
        prices = _direct_currency_pairs(block, scope)
        discounted = [pair for pair in prices if pair[3] and any("优惠后" in s for s in words(pair[3][-1]))]
        current = discounted if discounted else prices if len(prices) == 1 else []
        if len(current) != 1 or current[0][0] != wanted["unit_price_cents"]:
            fail("price_unconfirmed", "淘宝确认页的商品单价与目标报价不一致。")
        price, sign, amount_rows, _ = current[0]
        item_id, sku_id = product_ids([link])
        if sku_id is None:
            # Checkout drops skuId from its product link; the exact selected
            # specification above carries the cart-bound SKU across this page.
            sku_id = wanted.get("sku_id")
        result.append((dict(product=wanted["product"], item_id=item_id, sku_id=sku_id,
                            specs=list(wanted["specs"]), quantity=wanted["quantity"],
                            unit_price_cents=price), None))
        proof = [link] + spec_rows + quantity_rows + [sign] + amount_rows
        evidence.extend(proof)
        groups.append(dict(path=scope, child_paths=[r["path"] for r in direct]))
    counts = set()
    for row in rows:
        if not visible(row):
            continue
        for value in words(row):
            match = re.search(r"(?:^|\s)共\s*(\d+)\s*件(?:商品)?(?:$|\s)", value)
            if match:
                counts.add(int(match[1]))
                evidence.append(row)
            if value == "件商品":
                parent = row["path"].rpartition(".")[0]
                direct = sorted((r for r in rows if r["path"].rpartition(".")[0] == parent),
                                key=lambda r: _path_index(r["path"]))
                index = direct.index(row)
                if index >= 2 and set(words(direct[index - 2])) == {"共"}:
                    number_rows = under(rows, direct[index - 1]["path"])
                    number = only((s for current in number_rows for s in words(current)
                                   if re.fullmatch(r"[1-9]\d*", s)),
                                  "items_unconfirmed")
                    counts.add(int(number))
                    evidence.extend(direct[index - 2:index + 1] + number_rows)
    if counts != {sum(line["quantity"] for line, _ in result)}:
        fail("items_unconfirmed", "淘宝确认页件数与目标商品行不一致。")
    return result, evidence, groups


def taobao_delivery(rows):
    found = []
    for row in rows:
        if not visible(row) or row["role"] not in {"AXStaticText", "AXHeading"}:
            continue
        for value in words(row):
            if re.fullmatch(r"预计(?:今天|明天|后天|今日|明日|后日|次日|\d{1,2}月\d{1,2}[日号]).{0,12}(?:送达|发货)", value):
                found.append((value, row))
    values = {value for value, _ in found}
    if len(values) != 1:
        fail("delivery_unconfirmed", "淘宝确认页没有唯一的配送承诺。")
    value = values.pop()
    return value, [row for current, row in found if current == value]


def taobao_payment(rows):
    selected = [r for r in rows if visible(r) and r["role"] in {"AXCheckBox", "AXRadioButton"}
                and r.get("value") in {"1", 1} and any(PAY_METHOD.fullmatch(s) for s in words(r))]
    if len(selected) != 1:
        fail("payment_unconfirmed", "淘宝确认页没有唯一的已选支付渠道。")
    value = only((s for s in words(selected[0]) if PAY_METHOD.fullmatch(s)), "payment_unconfirmed")
    return value, selected


def taobao_checkout_total(rows, item_subtotal):
    labels = [r for r in rows if visible(r) and r["role"] in {"AXStaticText", "AXHeading"}
              and "合计" in words(r)]
    if len(labels) != 1:
        fail("total_unconfirmed", "淘宝确认页没有唯一的最终合计。")
    label = labels[0]
    parent = label["path"].rpartition(".")[0]
    direct = sorted((r for r in rows if r["path"].rpartition(".")[0] == parent),
                    key=lambda r: _path_index(r["path"]))
    index = direct.index(label)
    pairs = [pair for pair in _direct_currency_pairs(rows, parent)
             if _path_index(pair[1]["path"]) > _path_index(label["path"])]
    if len(pairs) != 1:
        fail("total_unconfirmed", "淘宝确认页的最终合计未能唯一读回。")
    total, sign, amount_rows, _ = pairs[0]
    if total != item_subtotal:
        fail("total_unconfirmed", "淘宝确认页合计与商品实付金额不一致。")
    return "￥" + format(Decimal(total) / 100, ".2f"), [label, sign] + amount_rows


def public_quote(rows, platform, alias, address_ref=None, address_mode=None, expected_items=None):
    if platform == "taobao" and address_mode == "use_current":
        if not expected_items:
            fail("items_unconfirmed", "当前淘宝确认页缺少目标商品意图。")
        items, evidence, groups = taobao_checkout_items(rows, expected_items)
    else:
        items, evidence, groups = extract_items(rows, platform)
    if platform == "taobao" and address_mode == "use_current":
        dest_ref, a, address_groups = taobao_current_address(rows, alias, address_ref)
        groups += address_groups
    else:
        dest, a = field(rows, ("配送至", "送至", "收货地址", "配送地址"))
        dest_ref = address_identity(dest, alias, address_ref)
    delivery, d = field(rows, ("配送时间", "送达时间", "预计送达", "预计发货", "发货时间", "配送承诺"), False)
    if delivery is None and platform == "taobao":
        delivery, d = taobao_delivery(rows)
    method, m = field(rows, ("支付方式", "付款方式", "付款渠道"), False)
    if method is None and platform == "taobao":
        method, m = taobao_payment(rows)
    shipping, fees = shipping_facts(rows)
    item_subtotal = sum(i["unit_price_cents"] * i["quantity"] for i, _ in items)
    if platform == "taobao" and address_mode == "use_current":
        total, t = taobao_checkout_total(rows, item_subtotal)
    else:
        total, t = order_total(rows, shipping, item_subtotal)
    checkout_id, c = field(rows, ("结算流水号", "结算编号"), False)
    quote = dict(items=[line for line, _ in items], address_alias=alias, address_ref=dest_ref,
                 delivery=clean_slot(delivery), total_cents=cents(total), payment_method=payment_channel(method),
                 payment_ref=digest(method))
    if address_mode == "use_current":
        quote["address_mode"] = "use_current"
    if platform == "hema":
        quote["shipping"] = shipping
    if checkout_id:
        quote["checkout_ref"] = order_ref(checkout_id)
    return quote, evidence + a + d + m + t + c + fees, groups


def checkout_button(rows, counts, platform=None):
    if platform == "hema":
        footer = hema_cart_footer(rows)
        if footer and footer[-1]["role"] in {"AXGenericElement", "AXButton"} and any(
                visible(r) and any(_HEMA_PRODUCT_TOGGLE.fullmatch(s) for s in words(r)) for r in rows):
            return footer[-1]
    found = []
    for r in rows:
        if visible(r) and r["role"] in CONTROL_ROLES:
            for s in words(r):
                m = re.fullmatch(r"(去结算|确认结算|结算)(?:\s*[（(](\d+)[)）])?(?:[,，]\s*按钮)?", s)
                if m and (m[2] is None or int(m[2]) in counts):
                    found.append(r)
                    break
    if len(separate(found)) != 1:
        fail("checkout_control_unconfirmed", "没有唯一的购物车结算入口。")
    return separate(found)[0]


def final_button(rows, names, amount):
    found = []
    for r in rows:
        if not visible(r) or r["role"] not in CONTROL_ROLES:
            continue
        for label in words(r):
            if r["role"] not in {"AXButton", "AXLink"} and not re.search(r"[,，]\s*按钮$", label):
                continue
            s = re.sub(r"[,，]\s*按钮$", "", label)
            for name in names:
                if s == name or (s.startswith(name) and AMOUNT.fullmatch(s[len(name):].strip())
                                 and cents(s[len(name):].strip()) == amount):
                    found.append(r)
                    break
            if r in found:
                break
    if len(separate(found)) != 1:
        marked = []
        for group in rows:
            if group.get("taobaoCheckoutSubmit") is not True or group["role"] != "AXGroup" or "box" not in group:
                continue
            block = under(rows, group["path"])
            actions = [r for r in block if visible(r) and r["role"] in {"AXStaticText", "AXHeading"}
                       and any(s in names for s in words(r))]
            parents = {r["path"].rpartition(".")[0] for r in block}
            prices = [pair[0] for parent in parents for pair in _direct_currency_pairs(block, parent)]
            if len(actions) == 1 and prices == [amount]:
                marked.append(group)
        found = marked
    if len(separate(found)) != 1:
        fail("final_control_unconfirmed", "没有唯一且金额一致的最终操作控件。")
    return separate(found)[0]


def native_time(raw):
    if not raw or not re.search(r"\d{1,2}:\d{2}", raw):
        return None
    try:
        t = datetime.fromisoformat(raw.replace("/", "-").replace("Z", "+00:00"))
    except ValueError:
        return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=SHANGHAI)
    return t


def order_status(rows):
    known = {"待付款", "等待买家付款", "未付款", "支付成功", "已付款", "待发货", "商家已接单", "待收货",
             "已发货", "配送中", "已完成", "交易成功", "交易关闭", "已取消", "订单已取消"}
    value, _ = field(rows, ("订单状态", "交易状态"), False)
    if value in known:
        return value
    return only(fixed(rows) & known, "order_status_unconfirmed")


class PurchaseAX:
    continuous_add = True

    def __init__(self, driver):
        self.driver = driver
        self.platform = driver.platform
        if self.platform not in {"taobao", "hema"}:
            fail("platform_unsupported", "交易操作支持盒马和淘宝。")
        self.driver.purchase_mode = True

    def _open(self):
        return guard(self.driver.open())

    def _snapshot(self):
        return guard(self.driver.snapshot())

    def _page(self, stage, page=None):
        return page_scope(self._snapshot() if page is None else page, self.platform, stage)

    def _wait_page(self, stage):
        def observed(rows):
            try:
                return self._page(stage, rows)
            except HandError as exc:
                if exc.code != stage + "_page_required":
                    raise
        return self.driver.wait(observed, stage + "_page_required", seconds=15)

    def _submission_failure(self, page=None):
        if self.platform != "taobao":
            return None
        rows = self._snapshot() if page is None else guard(page)
        roots = [r for r in rows if r.get("role") == "AXWebArea" and
                 market.web_host(r) in TAOBAO_HOSTS["checkout"]]
        found = []
        for root in roots:
            area = under(rows, root["path"])
            frames = {r["path"] for r in area if r["role"] == "AXWebArea" and r is not root}
            area = [r for r in area if not any(r["path"] == frame or r["path"].startswith(frame + ".")
                                               for frame in frames)]
            title = [r for r in area if visible(r) and "下单异常" in words(r)]
            body = [r for r in area if visible(r) and
                    "当前访问页面失效，可能您停留时间过长，请重新提交申请" in words(r)]
            back = [r for r in area if visible(r) and r["role"] == "AXButton" and "返回" in words(r)]
            if len(title) == len(body) == len(back) == 1:
                found.append(dict(root=root, title=title[0], body=body[0], button=back[0]))
        return found[0] if len(found) == 1 else None

    def submission_failure(self, quote):
        return {"reason": "expired_checkout"} if self._submission_failure() else None

    def dismiss_submission_failure(self):
        failure = self._submission_failure()
        if not failure:
            fail("submission_failure_missing", "当前没有可恢复的淘宝下单失效弹层。")
        self.driver.press(failure["button"])
        def cleared(page):
            return page if self._submission_failure(page) is None else None
        self.driver.wait(cleared, "submission_failure_not_dismissed")
        return {"dismissed": True, "reason": "expired_checkout"}

    @staticmethod
    def _action_request(action, root, button, evidence, groups):
        rows = {r["path"]: r for r in [root, button] + evidence}
        proof = [{k: r[k] for k in PROOF_FIELDS if k in r} for r in rows.values()]
        return dict(action=action, ref=button, scope_path=root["path"], proof=proof, material_groups=groups)

    def _dispatch(self, action, root, button, evidence, groups, before_dispatch=None, amount=None):
        data = self._action_request(action, root, button, evidence, groups)
        if before_dispatch is not None:
            before_dispatch()
        if amount is not None:
            data["expected_total_cents"] = amount
        self.driver.call("purchase_press", **data)

    def _cart_page(self):
        page = self._open()
        dismiss = hema_continue_browsing(page) if self.platform == "hema" else None
        if dismiss:
            self.driver.press(dismiss)
            def restored(rows):
                guard(rows)
                if hema_continue_browsing(rows) is not None:
                    return None
                try:
                    return "cart", self._page("cart", rows)
                except HandError as e:
                    if e.code != "cart_page_required":
                        raise
                detail = hema_detail_cart_badge(rows)
                results = hema_results_cart_badge(rows)
                if detail and results:
                    fail("cart_navigation_unconfirmed", "推荐层关闭后出现两个购物车入口。")
                if detail or results:
                    return ("detail", detail) if detail else ("results", results)
            origin, target = self.driver.wait(restored, "cart_navigation_unconfirmed")
            self._cart_from_detail = origin == "detail"
            if origin == "cart":
                return target
            self.driver.press(target)
            return self._wait_page("cart")
        try:
            return self._page("cart", page)
        except HandError as exc:
            if exc.code != "cart_page_required":
                raise
        # Use an app toolbar/tab, never the per-product "购物车,0" or add button.
        nav = [r for r in page if visible(r) and r["role"] in CONTROL_ROLES and any(
            s in {"购物车", "购物袋", "我的购物车"} or re.fullmatch(r"购物车\s*标签\s*\d.[0-9]", s)
            for s in words(r))]
        if not nav and self.platform == "hema":
            badge = hema_results_cart_badge(page)
            nav = [badge] if badge else []
        if not nav and self.platform == "hema":
            badge = hema_detail_cart_badge(page)
            nav = [badge] if badge else []
        if len(separate(nav)) != 1:
            fail("cart_navigation_unconfirmed", "请在原生 App 打开购物车。")
        self._cart_from_detail = ((self.platform == "hema" and "分享" in fixed(page) and any(
            hema.DETAIL_PRICE.fullmatch(s) for s in fixed(page))) or
            (self.platform == "taobao" and any(r["role"] == "AXWebArea" and market.product_url(r) for r in page)))
        self.driver.press(separate(nav)[0])
        return self._wait_page("cart")

    def cart(self):
        _, items, _, _ = self._cart_data(self._cart_page())
        return {"complete": True, "items": [line for line, _ in items]}

    def current_cart(self):
        """Read a cart only when it is already open; never navigate there."""
        try:
            _, items, _, _ = self._cart_data(self._page("cart", self._snapshot()))
        except HandError as exc:
            if exc.code == "cart_page_required":
                return None
            raise
        return {"complete": True, "items": [line for line, _ in items]}

    def _cart_data(self, current):
        root, rows, headings = current
        expected = taobao_cart.total_in(rows) if self.platform == "taobao" else None
        if expected is None:
            items, proof, groups = extract_items(rows, self.platform, cart=True)
            return current, items, proof, groups
        if expected == 0:
            if any(market.product_url(r).get("id") and r["role"] == "AXLink"
                   for r in rows if r.get("hit")) and any(r["role"] == "AXCheckBox" and
                        not any("全选" in s for s in words(r)) for r in rows):
                fail("cart_incomplete", "购物车的零商品计数与已载入行不一致。")
            return current, [], headings, []
        all_lines = {}
        stalled = 0
        while True:
            loaded, proof, groups, last = taobao_cart.parse(rows)
            if len(loaded) == expected:
                return (root, rows, headings), loaded, proof, groups
            previous = len(all_lines)
            fresh = {}
            for line, toggle in loaded:
                key = taobao_cart.line_key(line)
                if key in fresh or key in all_lines and all_lines[key] != line:
                    fail("cart_changed", "淘宝分页时发现同一商品行重复或状态变化。")
                fresh[key] = toggle
                all_lines[key] = line
            if len(all_lines) > expected:
                fail("cart_changed", "淘宝购物车计数已变化。")
            if len(all_lines) == expected:
                return ((root, rows, headings), [(line, fresh.get(k)) for k, line in all_lines.items()],
                        proof, groups)
            if last is None:
                fail("cart_incomplete", "淘宝购物车已载入的行不足以核实全部商品。")
            stalled = stalled + 1 if len(all_lines) == previous else 0
            if stalled > 2:
                fail("cart_incomplete", "淘宝尚未载入全部商品，当前只读结果不足以交易。")
            self.driver.call("purchase_cart_scroll", scope_path=root["path"], ref=last if not stalled else root,
                             direction="reveal" if not stalled else "down")
            def progress(p):
                newer = self._page("cart", p)
                if taobao_cart.total_in(newer[1]) != expected:
                    fail("cart_changed", "读取过程中购物车总行数已变化。")
                newly, _, _, _ = taobao_cart.parse(newer[1])
                if len(newly) == expected or any(taobao_cart.line_key(line) not in all_lines for line, _ in newly):
                    return newer
                return None
            try:
                root, rows, headings = self.driver.wait(progress, "cart_loading", seconds=5)
            except HandError as exc:
                if exc.code != "cart_loading":
                    raise
                root, rows, headings = self._page("cart")
                if taobao_cart.total_in(rows) != expected:
                    fail("cart_changed", "淘宝购物车计数已变化。")

    def _detail(self, wanted):
        page = self._open()
        name = wanted["product"]
        key = wanted["item_id"] if self.platform == "taobao" else name
        if self.platform == "taobao" and not key:
            fail("item_unconfirmed", "淘宝加购须绑定商品编号与 SKU。")
        def area_on(p):
            guard(p)
            return market.detail(p, "taobao", key) if self.platform == "taobao" else hema.product_area(p, name)

        if self.platform == "taobao" and not area_on(page) and getattr(self, "_cart_from_detail", False):
            try:
                _, cart_rows, _ = self._page("cart", page)
            except HandError as exc:
                if exc.code != "cart_page_required":
                    raise
            else:
                backs = [r for r in cart_rows if visible(r) and r["role"] == "AXButton" and "返回" in words(r)]
                if len(backs) == 1:
                    self.driver.press(backs[0])
                    try:
                        page = self.driver.wait(lambda p: p if area_on(p) else None, "return_to_detail", seconds=4)
                    except HandError as exc:
                        if exc.code != "return_to_detail":
                            raise
                        page = self._snapshot()
        if not area_on(page):
            query = wanted.get("search_query") or name
            if self.platform == "taobao":
                market.search_taobao(self.driver, query, target_id=key)
            else:
                hema.search(self.driver, query, page=page)
        mutable_specs = wanted["specs"]
        if self.platform == "hema":
            packed = fixed_pack(name)
            if sorted(packed) == sorted(mutable_specs):
                # Fixed pack facts live in the exact title, not in a clickable picker.
                mutable_specs = []
            elif len(packed) > 1:
                fail("spec_unconfirmed", "目标规格必须同时核实粒数和袋装重量。")
        market.preview(self.driver, key, mutable_specs, wanted["quantity"])
        page = (taobao_action_page(self.driver, key, wanted["quantity"])
                if self.platform == "taobao" else self._snapshot())
        return self._bound_detail(wanted, page, can_expose=True)

    def _ensure_taobao_detail(self, wanted):
        """Return from the cart opened by preflight to the exact product."""
        page = self._open()
        key = wanted["item_id"]
        if market.detail(page, "taobao", key):
            return page
        if getattr(self, "_cart_from_detail", False):
            try:
                _, cart_rows, _ = self._page("cart", page)
            except HandError as exc:
                if exc.code != "cart_page_required":
                    raise
            else:
                backs = [r for r in cart_rows if visible(r) and r["role"] == "AXButton"
                         and "返回" in words(r)]
                if len(backs) == 1:
                    self.driver.press(backs[0])
                    try:
                        return self.driver.wait(
                            lambda p: p if market.detail(p, "taobao", key) else None,
                            "return_to_detail", seconds=4)
                    except HandError as exc:
                        if exc.code != "return_to_detail":
                            raise
        query = wanted.get("search_query") or wanted["product"]
        market.search_taobao(self.driver, query, target_id=key)
        return self._snapshot()

    def _bound_detail(self, wanted, page, can_expose):
        name = wanted["product"]
        key = wanted["item_id"] if self.platform == "taobao" else name
        guard(page)
        area = market.detail(page, "taobao", key) if self.platform == "taobao" else hema.product_area(page, name)
        if not area:
            fail("detail_unconfirmed", "加购前指定商品的详情已变化。")
        groups = []
        if self.platform == "taobao":
            item, sku = market.observed_ids(area, "taobao", key)
            if item != wanted["item_id"] or sku != wanted["sku_id"]:
                fail("sku_unconfirmed", "淘宝详情的商品编号或 SKU 已变化。")
            if market.quantity_on(area) != wanted["quantity"]:
                fail("quantity_unconfirmed", "商品页数量未核实。")
            selected = list(wanted["specs"])
            if not selected or not all(market.selected(area, option) for option in selected):
                fail("spec_unconfirmed", "详情页的已选规格和目标不一致。")
            if not any(market.has_name(r, name) for r in area):
                fail("product_unconfirmed", "淘宝详情页标题未能与目标商品全名对应。")
            prices = {cents(m[0]) for s in market.read_prices(area)
                      for m in [re.search(r"[￥¥]\s*\d+(?:\.\d{1,2})?", s)] if m}
            path = market.product_document(page, key)
            root = next((r for r in page if r["path"] == path), None)
            if not root:
                fail("detail_unconfirmed", "淘宝商品文档未确认。")
            scope = under(page, path)
        else:
            item, sku = market.observed_ids(area, "hema", name)
            if any(wanted[k] and wanted[k] != v for k, v in (("item_id", item), ("sku_id", sku))):
                fail("sku_unconfirmed", "盒马详情标识与目标不符。")
            selected = [s for _, s in hema.options(area, "已选中")]
            title_row = next(r for r in area if r["role"] == "AXGenericElement" and name in strings(r))
            content_path = title_row["path"].rsplit(".", 2)[0]
            full_content = under(page, content_path)
            alternatives = hema.options(full_content, "可选")
            # A clipped variant can still exist elsewhere in the same picker. Material
            # children and option labels participate in the last native recheck.
            picker_roots = {r["path"].rsplit(".", 2)[0] for r, _ in
                            hema.options(full_content, "已选中") + alternatives}
            for path in picker_roots | {content_path}:
                groups.append(dict(path=path, child_paths=[r["path"] for r in page
                                   if r["path"].rpartition(".")[0] == path]))
            if (not alternatives and not selected or len(selected) == 1 and
                    variant_title_matches(name, selected[0], [s for _, s in alternatives])):
                selected = fixed_pack(name)
            if sorted(selected) != sorted(wanted["specs"]):
                fail("spec_unconfirmed", "盒马当前销售包装与所选规格不符。")
            if any(re.search(r"[*×x]\s*(?:[2-9]|[1-9]\d+)\s*$", s) for s in selected):
                if not any(re.fullmatch(r"价格\s*\d+(?:\.\d{1,2})?元[，,]\s*每(?:组|套|提|箱)", s)
                           for r in area for s in words(r)):
                    fail("price_unconfirmed", "多包装规格仅提供组成单位的价格，加购前需核实整组单价。")
            offers = {(cents(m[1] + "元"), m[2]) for r in area for s in words(r)
                      if (m := hema.DETAIL_PRICE.fullmatch(s))}
            if wanted.get("sales_unit") and {unit for _, unit in offers} != {wanted["sales_unit"]}:
                fail("price_unconfirmed", "盒马详情单价的销售单位与目标不符。")
            prices = {price for price, _ in offers}
            roots = [r for r in page if r["role"] == "AXWindow"]
            if len(roots) != 1:
                fail("detail_unconfirmed", "盒马当前商品窗口不唯一。")
            root, scope = roots[0], page
        if prices != {wanted["unit_price_cents"]}:
            fail("price_changed", "详情单价与所选商品报价不一致。")
        names = {"加入购物车", "加入购物袋"}
        if self.platform == "hema":
            # The detail footer may add immediately OR open a specification sheet.
            if any(sheet_selection(r) is not None for r in page):
                fail("sheet_already_open", "盒马规格弹层已存在，不能再次激活详情入口。")
            if "推荐搭配" in fixed(page):
                fail("add_transition_unconfirmed", "推荐搭配层遮住了当前详情。")
            buttons = [r for r in scope if r["role"] == "AXButton" and r.get("enabled", True) and
                       (r.get("box") or visible(r)) and "加入购物车" in words(r)]
            if len(buttons) != 1:
                fail("add_unavailable", "盒马详情没有唯一的加入购物车按钮。")
            button = buttons[0]
        else:
            button = control(scope, names, "add_unavailable")
        evidence = [r for r in area if visible(r) and (r["role"] in FIELDS or
                    any(name in s or any(v in s for v in selected) or AMOUNT.search(s)
                        or s.startswith(("购买数量", "数量", "已选", "商品编号", "SKU")) for s in words(r)))]
        if self.platform == "hema":
            evidence.extend(r for r in full_content if any(hema.OPTION.fullmatch(s) for s in words(r)))
        return root, button, evidence, groups

    def add(self, line, before_dispatch):
        if self.platform == "taobao":
            self._ensure_taobao_detail(line)
            receipt = market.preview(self.driver, line["item_id"], (), line["quantity"])
            match = (receipt.get("verified") is True and receipt.get("item_id") == line["item_id"]
                     and receipt.get("sku_id") == line["sku_id"]
                     and sorted(receipt.get("specs") or []) == sorted(line["specs"])
                     and receipt.get("quantity") == line["quantity"]
                     and {cents(m[0]) for s in receipt.get("price_labels") or []
                          for m in [re.search(r"[￥¥]\s*\d+(?:\.\d{1,2})?", s)] if m}
                     == {line["unit_price_cents"]})
            if not match:
                fail("detail_unconfirmed", "淘宝加购前的商品、SKU、规格、数量或价格已变化。")
            before_dispatch()
            result = self.driver.call(
                "taobao_detail_add", action="add", product=line["product"],
                item_id=line["item_id"], sku_id=line["sku_id"], specs=line["specs"],
                quantity=line["quantity"], unit_price_cents=line["unit_price_cents"])
            time.sleep(.4)
            # Keep the product surface in place. Some Taobao items open a
            # second SKU confirmation layer; inspect it before navigating away
            # to reconcile the cart.
            self._snapshot()
            return dict(result, defer_cart_check=True)
        root, button, proof, groups = self._detail(line)
        current = self._snapshot()
        before = hema_cart_badge_count(current)
        request = self._action_request("add", root, button, proof, groups)
        request["product"] = line["product"]
        self.driver.commit_hema_detail_add(request, before_dispatch)

        def resumed(page, *, allow_unchanged=False):
            stage = hema._surface(page)
            if stage == "cart":
                self._page("cart", page)  # Page recognition only. No selection or checkout.
                return "cart", None
            if stage == "catalog" and (allow_unchanged or hema.result_field(page)):
                return "catalog", hema_cart_badge_count(page)
            if stage == "detail" and hema.product_area(page, line["product"]):
                count = hema_cart_badge_count(page)
                if allow_unchanged or (before is not None and count is not None and count != before):
                    return "detail", count
            return None

        def transition(page, allow_sheet):
            guard(page)
            if not {"推荐搭配", "再逛逛"}.isdisjoint(fixed(page)):
                dismiss = hema._recommendation_exit(page)
                return ("dismiss", dismiss) if dismiss and not any(
                    sheet_selection(r) for r in page if visible(r)) else None
            if any(sheet_selection(r) for r in page if visible(r)):
                if not allow_sheet:
                    return None
                sheet = hema_add_sheet(page, line)
                return ("sheet", sheet) if sheet else None
            return resumed(page)

        def wait_transition(allow_sheet):
            last = []
            def observe(page):
                nonlocal last
                last = page
                return transition(page, allow_sheet)
            try:
                return self.driver.wait(observe, "add_transition_unconfirmed", seconds=3)
            except HandError as exc:
                # A still-recognizable exact detail may keep its old numeric badge.
                # Allow time for a delayed picker; never use an unknown/partial overlay
                # as a receipt or issue another press. Only the cart can confirm the SKU.
                if (exc.code == "add_transition_unconfirmed" and before is not None and
                    {"推荐搭配", "再逛逛"}.isdisjoint(fixed(last)) and
                    not any(sheet_selection(r) for r in last if visible(r)) and
                    resumed(last, allow_unchanged=True) == ("detail", before)):
                    return "detail", before
                raise
        kind, value = wait_transition(True)
        if kind == "sheet":
            sheet = value
            # The confirmed sheet belongs to the already reserved detail action.
            # Add one sale unit; final cart +/- handles any larger requested quantity.
            def loaded(page):
                return hema_add_sheet(guard(page), line)
            while sheet["quantity"] > 1:
                expected = sheet["quantity"] - 1
                self.driver.press(sheet["minus"])
                sheet = self.driver.wait(lambda p: s if (s := loaded(p)) and s["quantity"] == expected
                                         else None, "quantity_unconfirmed")
            sheet = loaded(self._snapshot())
            if not sheet or sheet["quantity"] != 1:
                fail("quantity_unconfirmed", "盒马规格弹层的最终份数已改变。")
            request = self._action_request("add", sheet["root"], sheet["button"], sheet["proof"], sheet["groups"])
            request["product"] = line["product"]
            try:
                self.driver.commit_hema_add(request, lambda: None)  # same durable reservation
            except NotDispatched as exc:
                # Only the sheet press was proved absent. Never release the detail press.
                raise HandError(exc.code, str(exc)) from exc
            kind, value = wait_transition(False)
        if kind == "dismiss":
            self.driver.press(value)
            def closed(page):
                guard(page)
                if {"推荐搭配", "再逛逛"}.isdisjoint(fixed(page)) and not any(
                        sheet_selection(r) for r in page if visible(r)):
                    return resumed(page, allow_unchanged=True)
            kind, value = self.driver.wait(closed, "add_transition_unconfirmed", seconds=3)
        after = value
        if before is not None and after is not None and after not in {before, before + 1}:
            fail("cart_badge_changed", "加购后购物车角标发生了意外变化。")
        # Counts describe the transition; only the final cart identifies the added pack.
        receipt = dict(before_count=before, after_count=after)
        if before is None or after is None or after == before:
            receipt["transition"] = kind
        return receipt

    def continue_add(self, line):
        if self.platform != "taobao":
            raise NotDispatched("add_sheet_unconfirmed", "")
        return self.driver.call(
            "taobao_detail_add", action="add", product=line["product"],
            item_id=line["item_id"], sku_id=line["sku_id"], specs=line["specs"],
            quantity=line["quantity"], unit_price_cents=line["unit_price_cents"],
            require_confirmation_sheet=True)

    def _choose_items(self, wanted):
        current = self._cart_page()
        if self.platform == "hema" and hema_cart_footer(current[1]):
            return hema_basket.choose(self, current, wanted)
        while True:
            (root, rows, headings), parsed, evidence, groups = self._cart_data(current)
            targets = []
            adjustment = None
            for line, toggle in parsed:
                if type(line.get("selected")) is not bool:
                    fail("selection_unconfirmed", "有购物车行的勾选状态无法确认，保持原状。")
                possible = [w for w in wanted if could_be_same(w, line)]
                if len(possible) > 1:
                    fail("ambiguous_item", "购物车有多个目标可能对应同一商品行。")
                if possible and line["unit_price_cents"] != possible[0]["unit_price_cents"]:
                    fail("price_changed", "购物车单价与所选商品单价不一致。")
                same = [w for w in possible if same_line(w, line)]
                if same:
                    targets.append((line, toggle))
                elif possible:
                    if (self.platform != "hema" or toggle is None or
                            not all(isinstance(toggle.get(k), dict) for k in ("quantity_minus", "quantity_plus"))):
                        fail("cart_item_unconfirmed", "购物车同款行的数量尚未能在当前页调整。")
                    adjustment = (line, toggle, possible[0])
                    break
                elif line["selected"]:
                    fail("unrelated_selected", "购物车已有其他勾选商品，保持原状并停止结算。")
            if adjustment:
                line, toggle, wanted_line = adjustment
                step = 1 if line["quantity"] < wanted_line["quantity"] else -1
                expected = line["quantity"] + step
                self.driver.press(toggle["quantity_plus"] if step > 0 else toggle["quantity_minus"])
                def changed(page):
                    current = self._page("cart", page)
                    observed, _, _ = extract_items(current[1], self.platform, True)
                    matching = [r for r, _ in observed if could_be_same(wanted_line, r)]
                    return current if len(matching) == 1 and matching[0]["quantity"] == expected else None
                current = self.driver.wait(changed, "quantity_unconfirmed")
                continue
            if not equal_lines([r for r, _ in targets], wanted):
                fail("cart_mismatch", "购物车已选择的目标规格、数量或报价有变化。")
            other_scopes = {t["cart_row_path"] for line, t in parsed if t and
                            not any(same_line(w, line) for w in wanted)}
            # Unselected items only contribute row identity/checkbox state.
            # An ad, coupon countdown or price on another item is not part of this charge.
            evidence = [r for r in evidence if r["role"] in {"AXCheckBox", "AXRadioButton"} or
                        not other_scopes.intersection(market.ancestors(r["path"]))]
            pending = [(line, toggle) for line, toggle in targets if not line["selected"]]
            if not pending:
                count = sum(line["quantity"] for line in wanted)
                # For a virtualized document, all targets and the platform selected
                # count must be concurrently available before entering checkout.
                if any(toggle is None for _, toggle in parsed):
                    if (any(t is None for _, t in targets) or not any(
                            re.fullmatch(r"已选(?:择)?(?:商品)?\s*" + str(count) + r"\s*件(?:商品)?", s)
                            for s in fixed(rows))):
                        fail("cart_selection_unconfirmed", "请将本单已选条目呈现在同一购物车区域以核对。")
                self._dispatch("checkout", root, checkout_button(rows, {count, len(wanted)}, self.platform),
                               headings + evidence, groups)
                return self._wait_page("checkout")
            line, toggle = pending[0]
            if toggle is None or not visible(toggle):
                if self.platform != "taobao" or not toggle:
                    fail("cart_selection_unconfirmed", "该商品勾选框尚未出现在可操作购物车区域。")
                self.driver.call("purchase_cart_scroll", scope_path=root["path"], ref=toggle, direction="reveal")
                def exposed(p):
                    updated = self._page("cart", p)
                    found, _, _, _ = taobao_cart.parse(updated[1])
                    return updated if any(same_line(line, r) and visible(t) for r, t in found) else None
                current = self.driver.wait(exposed, "cart_selection_unconfirmed")
                continue
            self._dispatch("select_item", root, toggle, headings + evidence, groups)
            def selected(page):
                current = self._page("cart", page)
                if self.platform == "taobao" and taobao_cart.total_in(current[1]) is not None:
                    observed, _, _, _ = taobao_cart.parse(current[1])
                else:
                    observed, _, _ = extract_items(current[1], self.platform, True)
                return current if any(identity(r) == identity(line) and r["selected"] for r, _ in observed) else None
            current = self.driver.wait(selected, "cart_selection_unconfirmed")

    def _address(self, checkout, alias):
        root, rows, headings = checkout
        try:
            current, _ = field(rows, ("配送至","送至","收货地址","配送地址"), False)
        except HandError as exc:
            if exc.code != "field_unconfirmed":
                raise
            current = None  # Multiple visible destinations need the saved-address picker.
        if current:
            place, tag = address_parts(current, alias)
            # A checkout can show several saved cards. Distinct places bearing
            # this tag, or multiple separate alias-only rows, still need the picker.
            tagged = {address_parts(s, alias)[0] for r in rows if visible(r) for s in words(r)
                      if address_parts(s, alias)[1] == alias}
            aliases = separate([r for r in rows if visible(r) and
                                set(words(r)) & {alias, "【" + alias + "】", "[" + alias + "]"}])
            if (tag == alias and re.search(r"\w", place) and place not in {alias, "已隐藏"} and
                    not (tagged - {place}) and len(aliases) <= 1 and
                    not any("重名" in s or "同名地址" in s for s in fixed(rows))):
                return address_identity(current, alias)
        openers = {"选择收货地址", "切换收货地址", "切换地址", "选择地址", "更换收货地址"}
        if fixed(rows) & openers:
            nav = control(rows, openers, "destination_picker_unavailable")
        else:
            candidates = [r for r in rows if visible(r) and r["role"] in {"AXButton", "AXLink"}
                          and any(re.match(r"^(?:配送至|送至|收货地址|配送地址)\s*[:：]", s) for s in words(r))]
            if len(candidates) != 1:
                fail("destination_picker_unavailable", "未找到当前购物任务的已存地址选择入口。")
            nav = candidates[0]
        self.driver.press(nav)
        picker_root, choices, picker_head = self._wait_page("address")
        expand = [r for r in choices if visible(r) and set(words(r)) & {
            "展开全部地址", "查看全部地址", "展开其他收货地址", "展开更多收货地址"}]
        if expand:
            opener = control(choices, {"展开全部地址", "查看全部地址", "展开其他收货地址", "展开更多收货地址"})
            self.driver.press(opener)
            def complete(page):
                _, current, _ = self._page("address", page)
                return current if not (fixed(current) & {"展开全部地址", "查看全部地址", "展开其他收货地址",
                                                         "展开更多收货地址"}) else None
            choices = self.driver.wait(complete, "address_list_unconfirmed")
            picker_root, choices, picker_head = self._page("address")
        aliases = [r for r in choices if set(words(r)) & {alias, "【" + alias + "】", "[" + alias + "]",
                                                        "标签：" + alias, "标签:" + alias}]
        if len(separate(aliases)) != 1:
            fail("ambiguous_control" if aliases else "destination_alias_missing", "该已存地址别名未唯一匹配。")
        label = separate(aliases)[0]
        path = label["path"]
        row = []
        for prefix in market.ancestors(path):
            block = under(choices, prefix)
            if any(r["role"] in {"AXList", "AXTable", "AXWindow", "AXWebArea"} and r["path"] == prefix for r in block):
                break
            address, _ = field(block, ("详细地址", "地址", "配送地址", "收货地址"), False)
            radios = [r for r in block if visible(r) and (r["role"] in {"AXRadioButton", "AXCell"} or
                      r["role"] == "AXButton" and set(words(r)) & {"选择", "使用此地址", "选择此地址"})
                      and not any(re.search(r"编辑|删除|管理|新增|默认|设为", s) for s in words(r))]
            if address and len(radios) == 1:
                row = radios
                break
        if not row:
            fail("destination_unconfirmed", "地址标签未能绑定到同一条可选地点记录。")
        evidence = picker_head + [r for r in choices if r["role"] in {
            "AXRadioButton", "AXStaticText", "AXHeading", "AXCell"} and any(
                s == alias or alias in s or address in s for s in words(r))]
        # An added address can introduce another copy of the same saved alias.
        container = next((r for r in choices if r["role"] in {"AXList", "AXTable"} and
                          row[0]["path"].startswith(r["path"] + ".")), None)
        groups = []
        if container:
            groups.append(dict(path=container["path"], child_paths=[r["path"] for r in choices
                               if r["path"].rpartition(".")[0] == container["path"]]))
        self._dispatch("select_address", picker_root, row[0], evidence, groups)
        _, current, _ = self._wait_page("checkout")
        raw, _ = field(current, ("配送至", "送至", "收货地址", "配送地址"))
        expected = digest("".join(address.split()))
        return address_identity(raw, alias, expected)

    def _delivery(self, alias, address_ref, requested):
        if requested not in (None, "as_shown", "next_morning"):
            clean_slot(requested)
            if re.search(r"提交|清空|编辑|删除|确认付款|立即购买|取消订单|去支付", requested):
                fail("delivery_unconfirmed", "请求的配送时段不是明确的配送选项。")
        _, rows, _ = self._page("checkout")
        current, _ = field(rows, ("配送时间", "送达时间", "预计送达", "预计发货", "发货时间", "配送承诺"), False)
        if requested in (None, "as_shown", current) or (
                requested == "next_morning" and current and next_morning(current)):
            return self.read_checkout(alias, address_ref)
        openers = {"选择配送时间", "预约配送", "修改配送时间", "预约时间", "切换配送时间"}
        if not (fixed(rows) & openers):
            if requested == "next_morning":
                return self.read_checkout(alias, address_ref)
            fail("delivery_unavailable", "当前订单没有可选的配送时间入口。")
        self.driver.press(control(rows, openers))
        _, scoped, _ = self._wait_page("schedule")

        def panel(scoped):
            sheets = [r for r in scoped if r["role"] in {"AXSheet", "AXDialog"} and
                      fixed(under(scoped, r["path"])) & set(PAGE_TITLES["schedule"])]
            if len(sheets) > 1:
                fail("delivery_picker_unconfirmed", "多个配送面板重叠。")
            return under(scoped, sheets[0]["path"]) if sheets else scoped

        area = panel(scoped)
        day_selected = False
        if requested == "next_morning" and not any(next_morning(s) for s in fixed(area)):
            days = [r for r in area if visible(r) and r["role"] in {"AXButton", "AXRadioButton", "AXTab"}
                    and any(is_tomorrow(s) and not times(s) for s in words(r))]
            if len(separate(days)) == 1:
                day = separate(days)[0]
                if checked(day) is not True:
                    self.driver.press(day)
                    def observed_day(p):
                        _, raw, _ = self._page("schedule", p)
                        updated = panel(raw)
                        return updated if any(visible(r) and checked(r) is True and
                                              any(is_tomorrow(s) and not times(s) for s in words(r))
                                              for r in updated) else None
                    area = self.driver.wait(observed_day, "delivery_date_unconfirmed")
                day_selected = True
        slots = []
        for r in area:
            if not visible(r) or r["role"] not in {"AXButton", "AXRadioButton", "AXCell", "AXStaticText"}:
                continue
            for s in words(r):
                if re.search(r"已满|约满|不可选|不可约|售罄", s):
                    continue
                just_time = re.fullmatch(r"\d{1,2}[:：]\d{2}(?:\s*[-~～–至]\s*\d{1,2}[:：]\d{2})?", s)
                if s == requested or (requested == "next_morning" and
                        (next_morning(s) or day_selected and just_time and morning(s))):
                    slots.append(s)
        if not slots:
            if requested != "next_morning":
                fail("delivery_unavailable", "当前没有该配送时段。")
            self.driver.press(control(area, {"取消", "返回", "关闭"}))
            self._wait_page("checkout")
            fallback = self.read_checkout(alias, address_ref)
            if current is not None and fallback["delivery"] != current:
                fail("delivery_unconfirmed", "退出时段选择后原配送承诺已变化。")
            return fallback
        slot = min(slots, key=lambda s: times(s) or [(0, 0)])
        self.driver.press(control(area, {slot}))
        page = self._snapshot()
        try:
            _, pending, _ = self._page("schedule", page)
        except HandError as exc:
            if exc.code != "schedule_page_required":
                raise
        else:
            self.driver.press(control(panel(pending), {"确定", "确认配送时间"}))
        self._wait_page("checkout")
        verified = self.read_checkout(alias, address_ref)
        label = verified["delivery"]
        verified_slot = (next_morning(label) and times(label) == times(slot)
                         if requested == "next_morning" else label == slot)
        if not verified_slot:
            fail("delivery_unconfirmed", "所选配送承诺尚未在结算页读回。")
        return verified

    def checkout(self, lines, alias, delivery):
        alias = selection_text(alias)
        page = self._choose_items(lines)
        ref = self._address(page, alias)
        result = self._delivery(alias, ref, delivery)
        if delivery == "next_morning":
            result.update(delivery_requested=delivery,
                          delivery_status="matched" if next_morning(result["delivery"]) else "fallback")
        if not equal_lines(result["items"], lines):
            fail("checkout_mismatch", "订单明细与目标购物车行不符。")
        return result

    def read_checkout(self, alias, address_ref=None):
        _, area, _ = self._page("checkout")
        return public_quote(area, self.platform, alias, address_ref)[0]

    def enter_current_confirmation(self, items):
        # Already there: let the parser validate the actual items; do not
        # navigate away from a mismatched or partially loaded confirmation.
        page = self._snapshot()
        if any("确认订单" in words(r) for r in page):
            return
        self._choose_items(items)

    def current_confirmation(self, items, alias, address_ref=None):
        if self.platform == "hema":
            return hema_confirm.read(self.driver, self._snapshot, items, alias, address_ref)
        if self.platform == "taobao":
            _, area, _ = self._page("checkout")
            current, proof, groups = public_quote(area, self.platform, alias, address_ref,
                                                   address_mode="use_current", expected_items=items)
            if not equal_lines(current["items"], items):
                fail("checkout_mismatch", "订单明细与目标购物车行不符。")
            return current, dict(proof=proof, material_groups=groups)
        fail("platform_unsupported", "当前地址模式只用于淘宝或盒马确认订单页。")

    def _dispatch_standard_order(self, quote, before_dispatch):
        before = self._snapshot()
        root, area, headings = self._page("checkout", before)
        current, proof, groups = public_quote(area, self.platform, quote["address_alias"], quote.get("address_ref"),
                                              quote.get("address_mode"), expected_items=quote.get("items"))
        if not self.same_quote(quote, current):
            fail("quote_changed", "订单预览中的商品、地址、时段、总价或付款方式已变化。")
        for stage in ("success", "order", "payment"):
            try:
                self._page(stage, before)
            except HandError as exc:
                if exc.code != stage + "_page_required":
                    raise
            else:
                fail("checkout_unconfirmed", "当前窗口还显示已有订单或成功回执。")
        button = final_button(area, SUBMIT, current["total_cents"])
        if button.get("taobaoCheckoutSubmit") is True:
            material = under(area, button["path"])
            proof += [r for r in material if r is not button and r["role"] in {
                "AXStaticText", "AXHeading", "AXGenericElement", "AXGroup"}]
            groups.append(dict(path=button["path"], child_paths=[r["path"] for r in area
                               if r["path"].rpartition(".")[0] == button["path"]]))
        self._dispatch("submit", root, button, headings + proof, groups, before_dispatch, current["total_cents"])
        return current

    def submit_once(self, quote, before_dispatch):
        if self.platform == "hema" and quote.get("address_mode") == "use_current":
            def checked_request():
                current, ctx = self.current_confirmation(quote["items"], quote["address_alias"], quote["address_ref"])
                if not self.same_quote(quote, current):
                    fail("quote_changed", "盒马当前地址、时段、明细、费用或渠道已变化。")
                if quote.get("delivery_date"):
                    local = datetime.now(SHANGHAI).date()
                    if current["delivery"].startswith(("今日", "今天")) and quote["delivery_date"] != local.isoformat():
                        fail("delivery_unconfirmed", "当前送达日期已变化。")
                if quote.get("delivery_requested") == "next_morning":
                    status = "matched" if next_morning(current["delivery"]) else "fallback"
                    if status != quote.get("delivery_status"):
                        fail("delivery_unconfirmed", "预览的早晨送达时段已变化。")
                request = self._action_request("submit", ctx["root"], ctx["button"], ctx["proof"], [])
                request.update(binding=current, address_path=ctx["address_path"], item_labels=ctx["item_labels"],
                               packing_label=ctx["packing_label"], payment_label=ctx["payment_label"], expected_total_cents=current["total_cents"])
                return request
            first = checked_request()
            current = first["binding"]
            self.driver.commit_hema_submit(first, before_dispatch, checked_request)
        else:
            current = self._dispatch_standard_order(quote, before_dispatch)
        def just_created(page):
            payment = self.cashier_receipt(current, page, direct=True)
            if payment:
                return {"order_ref": payment["order_ref"], "checkout_ref": payment.get("checkout_ref")}
            try:
                _, success, _ = self._page("success", page)
            except HandError as exc:
                if exc.code != "success_page_required":
                    raise
                try:
                    _, success, _ = self._page("order", page)
                except HandError as other:
                    if other.code != "order_page_required":
                        raise
                    return None
                # The post-submit ETA may already differ. Establish this direct
                # handoff from the immutable lines, money and channel instead.
                lines, _, _ = extract_items(success, self.platform)
                actual = [line for line, _ in lines]
                if not equal_lines(current["items"], actual):
                    return None
                flow, _ = field(success, ("结算流水号","结算编号"), False)
                if flow and current.get("checkout_ref") and order_ref(flow) != current["checkout_ref"]:
                    return None
                method, _ = field(success, ("支付方式","付款方式","付款渠道"))
                if payment_channel(method) != current["payment_method"] or (
                        current.get("payment_ref") and digest(method) != current["payment_ref"]):
                    return None
                dest, _ = field(success, ("配送至","送至","配送地址","收货地址"), False)
                if dest:
                    address_identity(dest, current["address_alias"], current.get("address_ref"))
                amount, _ = order_total(success, item_subtotal=sum(i["unit_price_cents"] * i["quantity"] for i in actual))
            else:
                flow, _ = field(success, ("结算流水号", "结算编号"), False)
                channel, _ = field(success, ("支付方式", "付款渠道", "付款方式"), False)
                if flow and current.get("checkout_ref") and order_ref(flow) != current["checkout_ref"]:
                    return None
                if channel and (payment_channel(channel) != current["payment_method"] or
                                current.get("payment_ref") and digest(channel) != current["payment_ref"]):
                    return None
                amount, _ = order_total(success)
            number, _ = field(success, ("订单编号", "订单号", "交易订单号"), False)
            if number and amount and cents(amount) == current["total_cents"]:
                return dict(order_ref=order_ref(number))
            return None
        try:
            return self.driver.wait(just_created, "receipt_pending", seconds=3)
        except HandError as exc:
            if exc.code != "receipt_pending":
                raise
            return None

    @staticmethod
    def same_quote(wanted, current):
        keys = ("address_alias", "address_ref", "delivery", "payment_method", "payment_ref", "total_cents", "checkout_ref", "address_mode", "goods_cents", "packing_cents")
        def known_shipping(quote):
            return {k: v for k, v in (quote.get("shipping") or {}).items() if v is not None}
        return (equal_lines(wanted["items"], current["items"]) and known_shipping(wanted) == known_shipping(current)
                and all(wanted.get(k) == current.get(k) for k in keys))

    def receipt(self, quote):
        page = self._snapshot()
        success_flow = None
        try:
            _, rows, _ = self._page("order", page)
        except HandError as exc:
            if exc.code != "order_page_required":
                raise
            # The success screen's detail button is read-only. Never use a pay button as navigation.
            try:
                _, success, _ = self._page("success", page)
            except HandError as other:
                if other.code != "success_page_required":
                    raise
                try:
                    _, listed, _ = self._page("orders", page)
                except HandError as listing:
                    if listing.code != "orders_page_required":
                        raise
                    return None
                ref = quote.get("order_ref")
                targets = [r for r in listed if ref and visible(r) and detail_link_ref(r) == ref]
                if not targets:
                    containers = [r for r in listed if r["role"] in {"AXListItem", "AXRow", "AXCell"}]
                    for container in containers:
                        block = under(listed, container["path"])
                        num, _ = field(block, ("订单号", "订单编号", "交易订单号"), False)
                        checkout, _ = field(block, ("结算编号", "结算流水号"), False)
                        if ((ref and num and order_ref(num) == ref) or
                                (quote.get("checkout_ref") and checkout and order_ref(checkout) == quote["checkout_ref"])):
                            targets.append(control(block, {"订单详情", "查看详情", "查看订单详情"}))
                if len(separate(targets)) != 1:
                    return None
                self.driver.press(separate(targets)[0])
            else:
                flow, _ = field(success, ("结算流水号", "结算编号"), False)
                number, _ = field(success, ("订单编号", "订单号", "商户订单号"), False)
                if flow and quote.get("checkout_ref") == order_ref(flow) and number:
                    success_flow = (order_ref(flow), order_ref(number))
                self.driver.press(control(success, {"查看订单详情", "查看订单"}, "order_page_required"))
            _, rows, _ = self._wait_page("order")
        raw_id, _ = field(rows, ("订单编号", "订单号", "交易订单号"))
        ref = order_ref(raw_id)
        if quote.get("order_ref") and quote["order_ref"] != ref:
            return None
        raw_time, _ = field(rows, ("下单时间", "创建时间", "订单创建时间"), False)
        created = native_time(raw_time)
        checkout_id, _ = field(rows, ("结算流水号", "结算编号"), False)
        checkout_ref = order_ref(checkout_id) if checkout_id else None
        if quote.get("checkout_ref") and checkout_ref and quote["checkout_ref"] != checkout_ref:
            return None
        linked = ref == quote.get("order_ref") or bool(quote.get("checkout_ref") and
                                                       quote["checkout_ref"] == checkout_ref)
        if not linked and success_flow is not None and success_flow == (quote.get("checkout_ref"), ref):
            checkout_ref, linked = success_flow[0], True
        if not linked:
            return None
        items, _, _ = extract_items(rows, self.platform)
        actual = [line for line, _ in items]
        total, _ = order_total(rows, item_subtotal=sum(i["unit_price_cents"] * i["quantity"] for i in actual))
        if not equal_lines(quote["items"], actual) or cents(total) != quote["total_cents"]:
            return None
        status = order_status(rows)
        detail = dict(items=actual, total_cents=cents(total), order_ref=ref, status=status)
        if checkout_ref:
            detail["checkout_ref"] = checkout_ref
        dest, _ = field(rows, ("配送至", "送至", "配送地址", "收货地址"), not linked)
        delivery, _ = field(rows, ("配送时间", "送达时间", "预计送达", "预计发货", "发货时间", "配送承诺"), not linked)
        method, _ = field(rows, ("付款方式", "支付方式", "付款渠道"), not linked)
        if dest:
            got = address_identity(dest, quote["address_alias"], quote.get("address_ref"))
            if quote.get("address_ref") and got != quote["address_ref"]:
                return None
            detail.update(address_alias=quote["address_alias"], address_ref=got)
        if delivery:
            detail["delivery"] = clean_slot(delivery)
        if method:
            if payment_channel(method) != quote["payment_method"] or quote.get("payment_ref") and digest(method) != quote["payment_ref"]:
                return None
            detail.update(payment_method=payment_channel(method), payment_ref=digest(method))
        if created:
            detail["placed_at"] = created.isoformat()
        if status in {"支付成功", "已付款", "交易成功"}:
            detail["paid"] = True
        elif status in {"待付款", "等待买家付款", "未付款"}:
            detail["paid"] = False
        return detail

    def _payment(self, ref=None, page=None, expected_flow=None):
        page = self._snapshot() if page is None else page
        try:
            root, area, heading = self._page("payment", page)
        except HandError as exc:
            if exc.code not in {"payment_page_required", "unsupported_cashier"} or "支付成功" not in fixed(page):
                raise
            root, area, heading = self._page("success", page)
            if not any("支付成功" in words(h) for h in heading):
                raise exc
            # An ordinary order-success receipt can omit the payment channel.
            if field(area, ("支付方式","付款方式","付款渠道"), False)[0] is None:
                raise exc
        raw_id, i = field(area, ("商户订单号", "订单编号", "订单号"), False)
        observed_ref = order_ref(raw_id) if raw_id else None
        flow, f = field(area, ("结算流水号", "结算编号"), False)
        observed_flow = order_ref(flow) if flow else None
        if not observed_ref and not (observed_flow and expected_flow == observed_flow):
            fail("payment_mismatch", "收银台未显示关联的订单或结算流水。")
        if ((ref and observed_ref and ref != observed_ref) or
                (expected_flow and observed_flow and expected_flow != observed_flow)):
            fail("payment_mismatch", "当前原生付款页不属于该订单。")
        total, t = field(area, ("待付金额", "支付金额", "付款金额", "应付金额", "实付金额"))
        method, m = field(area, ("支付方式", "付款方式", "付款渠道"))
        amount = cents(total)
        state = "paid" if "支付成功" in fixed(area) else "payable"
        if state == "payable":
            final_button(area, PAY, amount)
        result = dict(order_ref=observed_ref, total_cents=amount, payment_method=payment_channel(method),
                      payment_ref=digest(method), state=state)
        if flow:
            result["checkout_ref"] = order_ref(flow)
        return result, root, area, heading + i + t + m + f

    def cashier_receipt(self, quote, page=None, direct=False):
        """A new cashier seen in submit's own transition, or a linked later receipt."""
        try:
            payment, _, area, _ = self._payment(quote.get("order_ref"), page, quote.get("checkout_ref"))
        except HandError as exc:
            if exc.code in {"payment_page_required", "payment_mismatch"}:
                return None
            raise
        flow = payment.get("checkout_ref")
        if flow and quote.get("checkout_ref") and quote["checkout_ref"] != flow:
            return None
        if not direct and not (payment["order_ref"] and quote.get("order_ref") == payment["order_ref"] or
                               flow and flow == quote.get("checkout_ref")):
            return None
        if (payment["total_cents"] != quote["total_cents"] or payment["payment_method"] != quote["payment_method"]
                or quote.get("payment_ref") and payment["payment_ref"] != quote["payment_ref"]):
            return None
        if any(set(words(r)) & LIST_NAMES for r in area):
            lines, _, _ = extract_items(area, self.platform)
            if not equal_lines(quote["items"], [line for line, _ in lines]):
                return None
        return payment

    def read_payment(self, order_ref, checkout_ref=None):
        return self._payment(order_ref, expected_flow=checkout_ref)[0]

    def quick_payment(self, quote):
        inspect = getattr(self.driver, "inspect_hema_quick", None)
        if self.platform != "hema" or inspect is None:
            return None
        try:
            return inspect(quote["total_cents"])
        except HandError as exc:
            if exc.code in {"quick_pay_page_required", "app_not_frontmost", "unsupported_cashier"}:
                return None
            raise

    def pay_quick_once(self, proof, reserve):
        self.driver.commit_hema_quick(proof, reserve)

    def quick_payment_result(self, proof, quote):
        # Only the immediate transition of our acknowledged press in its original
        # foreground window can supply a new order number or an unnumbered receipt.
        end = time.monotonic() + 3
        while True:
            page = self.driver.call("snapshot", hema_result_window=proof["window"])
            views = []
            for stage in ("order", "success"):
                try:
                    _, area, headings = self._page(stage, page)
                except HandError as exc:
                    if exc.code != stage + "_page_required":
                        raise
                else:
                    if stage == "order" or any("支付成功" in words(h) for h in headings):
                        views.append((stage, area))
            if views:
                if len(views) != 1:
                    return None
                stage, area = views[0]
                amount, _ = field(area, ("实付金额", "支付金额", "付款金额", "实付款", "订单总额"), False)
                ref, _ = field(area, ("商户订单号", "订单编号", "订单号", "交易订单号"), False)
                flow, _ = field(area, ("结算流水号", "结算编号"), False)
                if (not amount or cents(amount) != quote["total_cents"] or
                        flow and quote.get("checkout_ref") and order_ref(flow) != quote["checkout_ref"]):
                    return None
                status = order_status(area)
                paid = status in {"支付成功", "已付款", "交易成功"}
                if (stage == "success" and not paid) or (not ref and not paid):
                    return None
                return dict(order_ref=order_ref(ref) if ref else None, paid=paid)
            if time.monotonic() >= end:
                return None
            time.sleep(.2)

    def open_cashier(self, ref, before_navigation, checkout_ref=None):
        _, rows, _ = self._page("order")
        number, _ = field(rows, ("订单编号","订单号","交易订单号"))
        if order_ref(number) != ref or order_status(rows) not in {"待付款","等待买家付款","未付款"}:
            fail("payment_mismatch", "当前详情不是已绑定的待付款订单。")
        # Navigation and a final payment authorization are distinct native actions.
        link = control(rows, {"前往收银台","打开收银台","进入收银台","去付款","去支付"}, "cashier_navigation_unconfirmed")
        before_navigation()
        self.driver.press(link)
        return self.driver.wait(lambda p: self._payment(ref, p, checkout_ref)[0] if self._cashier_page(p) else None,
                                "cashier_navigation_unconfirmed")

    def _cashier_page(self, page):
        try:
            return self._page("payment", page)
        except HandError as exc:
            if exc.code != "payment_page_required":
                raise
            return None

    def pay_once(self, payment, before_dispatch):
        current, root, rows, proof = self._payment(payment.get("order_ref"), expected_flow=payment.get("checkout_ref"))
        if any(current.get(k) != v for k, v in payment.items()) or current["state"] != "payable":
            fail("payment_mismatch", "原生付款页的金额、渠道或订单已变化。")
        self._dispatch("pay", root, final_button(rows, PAY, current["total_cents"]),
                       proof, [], before_dispatch, current["total_cents"])
