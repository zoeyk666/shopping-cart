"""Hema's compact native confirmation screen and its read-only item sheet."""
from __future__ import annotations

import hashlib
import re
from decimal import Decimal

from model import HandError
from native import strings, visible

AMT = r"\d+(?:\.\d{1,2})?"
COUNT = re.compile(r"商品[,，]共\s*([1-9]\d*)\s*件")
FOOT = re.compile(r"共\s*([1-9]\d*)\s*件合计[:：]\s*(" + AMT + r")元")
SHIPPING = re.compile(r"运费\s*[¥￥](" + AMT + r")元?")
PACK = re.compile(r"环保包装费\s*[¥￥](" + AMT + r")元?")
ITEM = re.compile(r"([^;；]+)[;；]\s*总价[:：]\s*[¥￥](" + AMT + r")[;；]\s*数量[:：]\s*([1-9]\d*)([袋组盒件个包瓶桶份])")
SLOT = re.compile(
    r"((?:(?:今日|今天|明日|明天|次日|\d{1,2}月\d{1,2}日)\s*\d{1,2}[:：]\d{2}\s*[-–~至]\s*"
    r"\d{1,2}[:：]\d{2}送达)|(?:立即送达[（(]预计\d{1,2}[:：]\d{2}[）)]))(?:\s*[;；]\s*)+"
    r"点击可切换配送时间")
PAY = {"已选支付宝": "支付宝", "已选微信支付": "微信支付"}
MODE = {"配送,按钮,已选中", "配送，按钮，已选中"}


def money(value):
    return int(Decimal(value) * 100)


def inside(path, parent):
    return path == parent or path.startswith(parent + ".")


def one(matches, code):
    if len(matches) != 1:
        raise HandError(code, "盒马确认订单页的字段缺失或不唯一。")
    return matches[0]


def facts(rows, regex, role):
    return [(r, m) for r in rows if r["role"] == role and (visible(r) or r.get("box"))
            for s in dict.fromkeys(strings(r)) if (m := regex.fullmatch(s))]


def header(rows):
    return one([r for r in rows if (visible(r) or r.get("box")) and
                r["role"] in {"AXHeading", "AXStaticText", "AXGenericElement"} and
                "确认订单" in strings(r)], "checkout_page_required")


def compact_headings(rows):
    """Recognize the loaded compact preview even if its non-actionable title has no hit."""
    totals = facts(rows, FOOT, "AXGenericElement")
    if len(totals) != 1:
        return []
    footer = totals[0][0]["path"].rpartition(".")[0]
    submit = [r for r in rows if r["path"].rpartition(".")[0] == footer and
              r["role"] == "AXGenericElement" and (r.get("box") or visible(r)) and "提交订单" in strings(r)]
    if len(submit) != 1:
        return []
    try:
        return [header(rows)]
    except HandError:
        return []


def selected_payment(rows, content):
    found = []
    for r in rows:
        if r["role"] not in {"AXStaticText","AXGenericElement"} or not (visible(r) or r.get("box")):
            continue
        for text in dict.fromkeys(strings(r)):
            if text in PAY and r["path"].rpartition(".")[0] == content.rpartition(".")[0]:
                found.append((r, PAY[text], text))
            elif inside(r["path"], content):
                m = re.fullmatch(r"(支付宝|微信支付)[,，]按钮[,，]已选中", text)
                if m:
                    found.append((r, m[1], text))
    channels = {name for _,name,_ in found}
    if len(channels) > 1:
        raise HandError("payment_unconfirmed", "当前页有不同的已选支付渠道。")
    return found


def summary(rows):
    heading = header(rows)
    root = one([r for r in rows if r["role"] == "AXWindow"], "checkout_page_required")
    mode = one([r for r in rows if visible(r) and r["role"] == "AXGenericElement" and MODE.intersection(strings(r))],
               "destination_unconfirmed")
    content = mode["path"].rsplit(".", 2)[0]
    body = [r for r in rows if inside(r["path"], content)]
    mode_group = mode["path"].rpartition(".")[0]
    conflicting = any(re.search(r"(?:自提|到店取).*[,，]已选中$", s) for r in body if inside(r["path"], mode_group)
                      for s in strings(r))
    if conflicting or mode["path"].rsplit(".", 2)[0] != content or inside(mode["path"], content + ".0"):
        raise HandError("destination_unconfirmed", "配送模式未绑定当前地址区。")
    address = one([r for r in body if inside(r["path"], content + ".0") and r["role"] == "AXGenericElement"
                   and visible(r) and strings(r)], "destination_unconfirmed")
    address_text = one(list(dict.fromkeys(strings(address))), "destination_unconfirmed")
    if (len(address_text) < 4 or not re.search(r"\w", address_text) or
            re.fullmatch(r"(?:请先|请|尚未|未)?(?:选择|添加|填写|设置)(?:配送|收货)?地址", address_text)):
        raise HandError("destination_unconfirmed", "当前配送地点不能区分。")
    address_ref = hashlib.sha256(address_text.encode()).hexdigest()
    time_row, slot = one(facts(body, SLOT, "AXGenericElement"), "delivery_unconfirmed")
    total_row, total = one(facts(rows, FOOT, "AXGenericElement"), "total_unconfirmed")
    footer = total_row["path"].rpartition(".")[0]
    if not footer or footer == root["path"] or footer.rpartition(".")[0] != content.rpartition(".")[0]:
        raise HandError("final_control_unconfirmed", "缺少独立的确认订单页脚。")
    submit = one([r for r in rows if r["path"].rpartition(".")[0] == footer and r["role"] == "AXGenericElement"
                  and r.get("enabled", True) and (r.get("box") or visible(r)) and "提交订单" in strings(r)],
                 "final_control_unconfirmed")
    count = int(total[1])
    # 8.13: the single-item summary itself occupies the goods branch (.3).
    # A similar compound label in e.g. recommendations can never identify this order.
    branch = content + ".3"
    goods_area = [r for r in body if inside(r["path"], branch)]
    openers = facts(body, COUNT, "AXGenericElement")
    direct = [r for r in goods_area if any(re.search(r"[;；]\s*(?:总价|数量)[:：]", s) for s in strings(r))]
    inline = None
    if openers:
        opener, declared = one(openers, "items_unconfirmed")
        if not visible(opener) or direct or opener["path"].rsplit(".", 2)[0] != content:
            raise HandError("items_unconfirmed", "商品明细入口不可点或与其他明细冲突。")
        declared_count = int(declared[1])
        goods_proof = opener
    else:
        inline = one(direct, "items_unconfirmed")
        label = one(list(dict.fromkeys(strings(inline))), "items_unconfirmed")
        match = ITEM.fullmatch(label)
        if (not match or inline["path"].rpartition(".")[0] != branch or
                inline["role"] not in {"AXGenericElement", "AXStaticText"} or
                not (visible(inline) or inline.get("box"))):
            raise HandError("items_unconfirmed", "单商品明细未绑定当前订单商品区。")
        declared_count, opener, goods_proof = int(match[3]), None, inline
    if count != declared_count:
        raise HandError("items_unconfirmed", "商品入口与页脚件数不一致。")
    goods_label = one([r for r in body if visible(r) and r["role"] == "AXStaticText" and "商品金额" in strings(r)],
                      "total_unconfirmed")
    group = goods_label["path"].rpartition(".")[0]
    goods_row, goods = one(facts([r for r in body if r["path"].rpartition(".")[0] == group],
                                 re.compile(r"[¥￥](" + AMT + ")"), "AXStaticText"), "total_unconfirmed")
    ship_row, ship = one(facts(body, SHIPPING, "AXGenericElement"), "shipping_unconfirmed")
    payment = selected_payment(rows, content)
    binding = dict(address_ref=address_ref, delivery=slot[1], count=count, total_cents=money(total[2]),
                   goods_cents=money(goods[1]), fee_cents=money(ship[1]))
    proof = [heading, mode, goods_proof, time_row, goods_label, goods_row, ship_row, total_row]
    proof.extend(r for r, _, _ in payment)
    return binding, dict(root=root, content=content, button=submit, address_path=address["path"],
                         opener=opener, inline=inline, proof=proof, payment=payment)



def packaging(rows, content):
    # Take the fee from the checkout's scrolling summary, never from recommendations or a cart badge.
    area = [r for r in rows if inside(r["path"], content)]
    matches = facts(area, PACK, "AXGenericElement") + facts(area, PACK, "AXStaticText")
    if not matches:
        return None
    _, match = one(matches, "shipping_unconfirmed")
    return money(match[1]), match[0]


def close_button(rows):
    return one([r for r in rows if visible(r) and r["role"] == "AXButton" and "close new" in strings(r)],
               "items_sheet_unconfirmed")


def parse_items(page, close, count, wanted, inline=None):
    scope = (inline if inline is not None else close)["path"].rpartition(".")[0]
    # Sheet rows share one list. An inline row has already been bound to the goods branch.
    by_name = {line["product"]: line for line in wanted}
    if len(by_name) != len(wanted) or count != sum(i["quantity"] for i in wanted):
        raise HandError("items_unconfirmed", "商品明细与请求的行数不一致。")
    seen, found, lists, receipts = set(), [], set(), []
    for r in page:
        if inline is not None:
            if r is not inline:
                continue
        elif r["role"] != "AXGenericElement" or not inside(r["path"], scope):
            continue
        for text in dict.fromkeys(strings(r)):
            if not re.search(r"[;；]\s*(?:总价|数量)[:：]", text):
                continue
            m = ITEM.fullmatch(text)
            if not m or not (visible(r) or inline is not None and r.get("box")):
                raise HandError("items_unconfirmed", "商品弹层含未能完整核对的明细。")
            name, amount, qty, unit = m.groups()
            name = name.strip()
            line = by_name.get(name)
            lists.add(r["path"][len(scope)+1:].split(".")[0])
            if (line is None or name in seen or line.get("item_id") or line.get("sku_id") or
                    unit != line.get("sales_unit") or int(qty) != line["quantity"] or
                    money(amount) != line["unit_price_cents"] * int(qty) or
                    not line.get("specs") or any("".join(s.split()) not in "".join(name.split()) for s in line["specs"])):
                raise HandError("checkout_mismatch", "弹层的商品、规格、销售单位、数量或行总价与本单不同。")
            seen.add(name)
            receipts.append(text)
            found.append(dict(line, line_total_cents=money(amount)))
    if seen != set(by_name) or len(lists) != 1 or sum(i["quantity"] for i in found) != count:
        raise HandError("items_unconfirmed", "商品弹层的完整明细与页脚件数不一致。")
    return sorted(found, key=lambda line: line["product"]), sorted(receipts)


def read(driver, snapshot, wanted, alias, expected_ref=None):
    page = snapshot()
    base, ctx = summary(page)
    if expected_ref is not None and base["address_ref"] != expected_ref:
        raise HandError("destination_unconfirmed", "当前地址与预览绑定的地点不同。")

    def reread(p):
        current, latest = summary(p)
        if base != current:
            raise HandError("quote_changed", "展开或滚动过程中订单事实发生变化。")
        return latest

    content = one([r for r in page if r["path"] == ctx["content"]], "checkout_page_required")
    methods = set()
    pack = None
    def collect_charges(p):
        nonlocal pack
        observed = packaging(p, ctx["content"])
        if pack and observed and pack[0] != observed[0]:
            raise HandError("quote_changed", "环保包装费已变化。")
        pack = observed or pack
        methods.update((method, label) for _, method, label in selected_payment(p, ctx["content"]))
        if len({method for method, _ in methods}) > 1:
            raise HandError("payment_unconfirmed", "滚动期间已选支付渠道发生变化。")

    collect_charges(page)
    if ctx["inline"] is not None:
        items, receipts = parse_items(page, None, base["count"], wanted, ctx["inline"])
    else:
        driver.press(ctx["opener"])
        sheet = driver.wait(lambda p: p if any(visible(r) and r["role"] == "AXButton" and
                                              "close new" in strings(r) for r in p) else None, "items_sheet_unconfirmed")
        close = close_button(sheet)
        try:
            items, receipts = parse_items(sheet, close, base["count"], wanted)
        finally:
            driver.press(close_button(snapshot()))
        ctx = driver.wait(lambda p: summary_if_restored(p, base), "checkout_page_required")
        collect_charges(snapshot())
    was_inline = ctx["inline"] is not None
    if not pack or not methods:
        steps = 0
        try:
            for _ in range(6):
                driver.call("hema_checkout_scroll", ref=content, direction="down")
                steps += 1
                def fee_view(p):
                    header(p)
                    _, m = one(facts(p, FOOT, "AXGenericElement"), "total_unconfirmed")
                    if (money(m[2]), int(m[1])) != (base["total_cents"], base["count"]):
                        raise HandError("quote_changed", "滚动时订单页脚已变化。")
                    collect_charges(p)
                    return bool(pack and methods)
                try:
                    driver.wait(fee_view, "charges_not_visible", seconds=1.5)
                    break
                except HandError as error:
                    if error.code != "charges_not_visible":
                        raise
            if pack is None or not methods:
                raise HandError("charges_unconfirmed", "环保包装费或已选支付渠道未能从确认页独立读回。")
        finally:
            for _ in range(steps):
                driver.call("hema_checkout_scroll", ref=content, direction="up")
                try:
                    ctx = driver.wait(lambda p: summary_if_restored(p, base), "still_scrolled", seconds=1.5)
                    break
                except HandError as error:
                    if error.code != "still_scrolled":
                        raise
    restored = snapshot()
    ctx = reread(restored)
    if was_inline != (ctx["inline"] is not None):
        raise HandError("quote_changed", "确认页商品明细的呈现已变化。")
    if was_inline and parse_items([ctx["inline"]], None, base["count"], wanted, ctx["inline"]) != (items, receipts):
        raise HandError("quote_changed", "返回后单商品明细已变化。")
    collect_charges(restored)
    pack_amount, packing_label = pack
    if base["goods_cents"] + base["fee_cents"] + pack_amount != base["total_cents"]:
        raise HandError("total_unconfirmed", "商品金额、运费和环保包装费与页脚合计不符。")
    if sum(i["line_total_cents"] for i in items) != base["goods_cents"]:
        raise HandError("total_unconfirmed", "逐行商品金额之和与商品金额栏不一致。")
    method, payment_label = sorted(methods)[0]
    if method != "支付宝":
        raise HandError("payment_unconfirmed", "当前确认页的已选渠道与本单支付宝不符。")
    quote = {k:v for k,v in base.items() if k not in ("fee_cents", "count")}
    quote.update(items=items, address_mode="use_current", address_alias=alias, packing_cents=pack_amount,
                 shipping=dict(fee_cents=base["fee_cents"],reduction_cents=None,
                               remaining_uses=None,applicability=None), payment_method=method,
                 payment_ref=hashlib.sha256(method.encode()).hexdigest())
    ctx.update(item_labels=receipts, packing_label=packing_label, payment_label=payment_label)
    return quote, ctx


def summary_if_restored(page, base):
    if any(visible(r) and "close new" in strings(r) for r in page):
        return None
    try:
        current, ctx = summary(page)
    except HandError:
        return None
    if current != base:
        raise HandError("quote_changed", "返回确认页后的地址、配送、商品件数或金额已变化。")
    return ctx
