"""Shopping facts projected from current, hit-tested native controls."""
from __future__ import annotations

import re
from collections import Counter

import hema
from commerce import jd_listing_offer
from market import search_taobao, taobao_list
from native import FIELDS, strings, unique, visible

PRIVATE = re.compile(r"收件|收货|地址|订单|电话|尾号|外卖柜|配送至|寄送至|联系人|\d{3}\*{3,}|1[3-9]\d{9}")
MONEY = re.compile(r"[¥￥]\s*\d+(?:\.\d{1,2})?")
CONTROLS = ("外卖", "首页", "返回", "搜索", "搜索框", "搜一搜", "搜商品", "搜索商品",
            "搜索历史", "历史搜索", "搜索发现", "综合", "销量", "距离", "价格",
            "商品", "店铺", "门店", "选规格", "规格", "确定", "自提", "配送", "购物车")
SEARCH = {"jd": ("搜索", "搜索框", "搜一搜", "搜索商品", "搜索商家或商品", "搜索商家和商品"),
          "taobao": ("搜索", "搜索框", "搜宝贝", "搜索宝贝", "搜索商品", "搜索淘宝"),
          "hema": ("搜索", "搜索商品", "搜索框", "搜索盒马商品")}
FILTERS = {"综合", "综合排序", "销量", "距离", "筛选", "价格排序", "销量优先", "店铺", "商品"}
TRANSACTION = re.compile(r"支付|购买|结算|加入购物车|下单|加购")


def text(row):
    return "\n".join(dict.fromkeys(strings(row)))


def inspect(rows, query="", platform=None):
    if platform == "hema":
        hema.check_access(rows)
    controls = []
    for row in rows:
        labels = strings(row)
        markers = [w for w in CONTROLS if any(w in s for s in labels)]
        if not markers and row.get("role") not in FIELDS:
            continue
        controls.append(dict(path=row["path"], role=row.get("role"), hit=bool(row.get("hit")),
                             markers=markers, field=row.get("role") in FIELDS))
    report = dict(nodes=len(rows), roles=dict(Counter(r.get("role", "?") for r in rows)),
                  controls=controls[:100], matches=candidates(rows, query, platform) if query else [])
    if platform == "hema":
        report["account_status"] = hema.account_state(rows)
    return report


def candidates(rows, query, platform=None):
    if platform == "hema":
        return [item for _, item in hema.cards(rows, query)]
    if platform == "taobao" and query:
        return taobao_list(rows, query)
    active = [r for r in rows if visible(r)]
    if not query or not any(s in FILTERS for r in active for s in strings(r)):
        return []
    results = []
    seen = set()
    for row in active:
        if row.get("role") in FIELDS | {"AXWindow", "AXWebArea"}:
            continue
        for label in strings(row):
            if (query not in label or PRIVATE.search(label) or label in seen or
                    len(label) > 160 or re.search(r"历史|搜索|猜你|推荐词", label)):
                continue
            prices = list(dict.fromkeys(price for s in strings(row) for price in MONEY.findall(s)))
            # Only a commercial card qualifies. A live query chip can echo any query.
            if not prices and row.get("role") not in {"AXLink", "AXCell", "AXRow", "AXListItem"}:
                continue
            if any(re.search(r"运费|配送费|满减|满\d|红包|券", s) for s in strings(row)):
                prices = []
            result = dict(label=label, prices=prices, path=row["path"])
            if platform == "jd":
                offer = jd_listing_offer(row)
                if offer:
                    result.update(listing_offer=offer, prices=[offer["price"]])
            results.append(result)
            seen.add(label)
            break
    return results[:30]


def jd_product_page(page):
    labels = {s for r in page if visible(r) for s in strings(r)}
    if "商品" in labels and any(s.startswith("已选：") for s in labels):
        return "detail"
    if "自提" in labels and (any(s.startswith("点餐") for s in labels) or
                            any(s.startswith("外卖") and "已选中" in s for s in labels) and
                            any(re.search(r"[，,]已售\d", s) for s in labels)):
        return "menu"
    return None


def search(driver, query):
    if driver.platform == "hema":
        return hema.search(driver, query)
    if driver.platform == "taobao":
        return search_taobao(driver, query)
    rows = driver.open()
    if driver.platform == "jd":
        # Search the JD catalogue when resuming from a previous product or store.
        visited = set()
        while (stage := jd_product_page(rows)) and stage not in visited:
            visited.add(stage)
            back = unique(rows, lambda r: r["role"] in {"AXButton", "AXStaticText"} and any(
                s in {"返回", "返回，按钮", "MenuIconBack Black"} for s in strings(r)),
                          "请从商品详情或门店页返回京东搜索页。")
            driver.press(back)
            rows = driver.wait(lambda p: p if len(p) > 1 and jd_product_page(p) != stage and
                               any(visible(r) and any(s in {"搜索", "自提", "综合排序", "筛选"} for s in strings(r))
                                   for r in p) else None, "catalog_unconfirmed")
    names = SEARCH[driver.platform]

    def search_hint(row):
        return (row.get("role") == "AXSearchField" or
                "search" in row.get("identifier", "").lower() or
                any(n in s for s in strings(row) for n in names))

    def fields(page, opened=False):
        editable = [r for r in page if visible(r) and r.get("role") in FIELDS]
        named = [r for r in editable if search_hint(r)]
        if named:
            return named
        if opened and len(editable) == 1 and editable[0].get("focused"):
            return editable
        return []

    def result_box(page):
        if driver.platform != "jd" or not any(s in {"综合排序", "筛选"} for r in page
                                             if visible(r) for s in strings(r)):
            return []
        return [r for r in page if visible(r) and r["role"] == "AXGenericElement"
                and any(re.search(r"[,，、]\s*编辑框$", s) for s in strings(r))]

    editable = fields(rows)
    if not editable:
        def is_opener(row):
            if TRANSACTION.search(text(row)):
                return False
            return row.get("role") in {"AXButton", "AXLink", "AXStaticText", "AXGroup"} and any(
                s in names for s in strings(row))

        boxes = result_box(rows)
        if not boxes:
            opener = unique(rows, is_opener, "未唯一定位搜索入口。请打开首页或站内搜索框。")
            driver.press(opener)
            # A JD home search button can open results for the displayed suggestion.
            # That results page has a separate edit control to enter a custom query.
            landing = driver.wait(lambda p: p if fields(p, opened=True) or result_box(p) else None,
                                  "search_field_unavailable")
            editable = fields(landing, opened=True)
            boxes = result_box(landing)
        if not editable:
            driver.press(unique(boxes, lambda r: True, "未唯一定位结果页搜索框。"))
            editable = driver.wait(lambda p: fields(p, opened=True), "search_field_unavailable")
    field = unique(editable, lambda r: True, "未唯一定位可编辑的搜索框。")
    previous = candidates(rows, query, driver.platform)
    same_query = field.get("value") == query or any(
        re.fullmatch(re.escape(query) + r"\s*[,，、]\s*编辑框", s) for r in result_box(rows) for s in strings(r))
    driver.call("search", ref=field, query=query)

    def confirmed(page):
        if driver.platform == "jd":
            # The receipt for a submitted search is on the results page itself.
            # When the overlay closes the old list can briefly remain hit-testable.
            echoed = any(
                visible(r) and
                (r.get("role") in FIELDS and r.get("value") == query or
                 r.get("role") == "AXGenericElement" and any(
                     re.fullmatch(re.escape(query) + r"\s*[,，、]\s*编辑框", s) for s in strings(r)))
                for r in page)
            if not echoed:
                return None
        current = candidates(page, query, driver.platform)
        if current and (same_query or not previous or
                        [r["label"] for r in current] != [r["label"] for r in previous]):
            return current
        return None

    return driver.wait(confirmed, "results_unconfirmed", seconds=12)
