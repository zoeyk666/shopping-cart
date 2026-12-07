"""Hema's native search, product cards and selected sales unit."""
from __future__ import annotations

import re

from model import HandError
from native import FIELDS, strings, unique, visible

EDITOR = "search_main_text_field"
CARD_PRICE = re.compile(r"([¥￥]\s*\d+(?:\.\d{1,2})?)\s*每([^\s，,。]{1,8})")
DETAIL_PRICE = re.compile(r"价格\s*(\d+(?:\.\d{1,2})?)元[，,]\s*每([^\s，,。]{1,8})")
OPTION = re.compile(r"(已选中|可选)[,，]\s*([^,，]{1,80})\s*[,，]按钮")
PRIVATE = re.compile(r"收货|地址|联系人|手机号|电话|订单|1[3-9]\d{9}")


def labels(page):
    return {s for r in page if visible(r) for s in strings(r)}


def check_access(page):
    words = labels(page)
    if words & {"安全验证", "请完成验证", "滑动验证", "拖动滑块完成验证"}:
        raise HandError("verification_required", "盒马当前页面要求真人验证。")
    if words & {"请先登录", "手机验证码登录", "手机号登录", "请登录后继续"}:
        raise HandError("login_required", "盒马当前页面要求登录。")
    return page


def account_state(page):
    if any(visible(r) and r["role"] == "AXHeading" and "设置" in strings(r) for r in page):
        if any(visible(r) and r["role"] == "AXButton" and "退出当前账号" in strings(r) for r in page):
            return "signed_in"
    return "unconfirmed_on_current_page"


def result_field(page):
    words = labels(page)
    if not any(s.split("，")[0].split(",")[0] in {"综合", "销量", "价格", "筛选"} for s in words):
        return None
    fields = [r for r in page if (visible(r) or r.get("box")) and r.get("enabled", True)
              and r["role"] in FIELDS and (r.get("value") or r.get("desc"))]
    return fields[0] if len(fields) == 1 else None


def cards(page, query):
    field = result_field(page)
    if not field or not query:
        return []
    siblings = {}
    for row in page:
        if visible(row):
            siblings.setdefault(row["path"].rpartition(".")[0], []).append(row)
    found = []
    for group in siblings.values():
        if not any((r["role"] == "AXStaticText" and CARD_PRICE.fullmatch(s)) or
                   (r["role"] == "AXButton" and re.fullmatch(r"购物车[,，]\d+", s))
                   for r in group for s in strings(r)):
            continue
        titles = [(r, s.lstrip("\ufffc ").strip()) for r in group if r["role"] == "AXGenericElement"
                  for s in strings(r) if query in s and len(s) <= 160 and not PRIVATE.search(s)
                  and not re.search(r"[,，]按钮$|搜索栏$|购物车|加购", s)]
        if len(titles) == 1:
            row, title = titles[0]
            # The native list recycles title and price independently after changing the query.
            # Open the exact title to obtain the price and sales unit on the product page.
            found.append((row, dict(label=title, prices=[], path=row["path"])))
    return found


def editor(row):
    return (row.get("identifier") == EDITOR and row["role"] in FIELDS | {"AXStaticText"} and
            row.get("enabled", True) and (visible(row) or row.get("box") and row.get("focused")))


def _bar(row):
    return visible(row) and row["role"] in {"AXButton", "AXGenericElement"} and any(
        s.endswith((",搜索栏", "，搜索栏")) for s in strings(row))


def _action(page, pattern, *, text=False):
    roles = {"AXButton", "AXLink", "AXGenericElement", "AXRadioButton"}
    if text:
        roles.add("AXStaticText")
    matches = [r for r in page if visible(r) and r["role"] in roles
               and any(re.fullmatch(pattern, re.sub(r"[,，]\s*按钮$", "", s)) for s in strings(r))]
    if len(matches) > 1:
        raise HandError("ambiguous_control", "盒马导航入口不唯一。")
    return matches[0] if matches else None


_PAID = re.compile(r"支付成功\s*[:：]\s*[¥￥]\s*\d+(?:\.\d{1,2})?")


def _paid(page):
    # The iOS-on-Mac H5 flattens its result into AXStaticText (there is no AXWebArea).
    markers = [(r["path"], s) for r in page if visible(r) and r["role"] == "AXStaticText"
               for s in set(strings(r)) if _PAID.fullmatch(s)]
    return markers[0] if len(markers) == 1 and labels(page) & {"查看订单", "追加商品和该订单合并配送"} else None


def _recommendation_exit(page):
    titles = [r for r in page if visible(r) and r["role"] == "AXStaticText" and "推荐搭配" in strings(r)]
    if len(titles) != 1:
        return None
    parent = titles[0]["path"].rpartition(".")[0]
    exits = [r for r in page if visible(r) and r["role"] == "AXButton" and
             r["path"].rpartition(".")[0] == parent and "再逛逛" in strings(r)]
    return exits[0] if len(exits) == 1 else None


def _surface(page):
    words = labels(check_access(page))
    if any(r.get("externalCashier") for r in page) or words & {
            "确认付款", "确认支付", "等待付款", "待付款", "收银台", "极速付款", "无需密码，极速完成付款"}:
        return "unknown"
    if "开启通知 优惠不错过" in words and "开启消息通知" in words and "暂不开启" in words:
        return "notifications"
    if {"推荐搭配", "再逛逛"} <= words:
        return "recommendations" if _recommendation_exit(page) else "unknown"
    if _paid(page):
        return "paid"
    checkout_title = any(r["role"] in {"AXHeading", "AXStaticText"} and visible(r) and
                         "确认订单" in strings(r) for r in page)
    if checkout_title and any(s == "商品金额" or re.fullmatch(r"提交订单(?:\s*[￥¥]\s*\d+(?:\.\d+)?)?", s)
                              for s in words):
        return "checkout"
    if ({"管理", "结算按钮"} <= words and any(s.startswith(("全选按钮,", "全选按钮，")) for s in words)
        or any(visible(r) and r["role"] in {"AXHeading", "AXStaticText"} and "购物车" in strings(r) for r in page)
           and any(s == "购物车商品" or s.startswith(("去结算(", "结算按钮")) for s in words)
        or any(re.fullmatch(r"购物车(?:还是|是)?(?:空空(?:如也|的)?|空的|为空|空了)", s) for s in words)
           and bool(words & {"去逛逛", "去逛一逛"})):
        return "cart"
    if checkout_title or any(_PAID.fullmatch(s) for s in words):
        return "unknown"
    if "分享" in words and any(DETAIL_PRICE.fullmatch(s) for s in words):
        return "detail"
    if any(editor(r) for r in page) or result_field(page) or any(_bar(r) for r in page):
        return "catalog"
    return "unknown"


def ensure_catalog(driver, page=None):
    """Navigate known shopping screens only. Return the existing verified search surface."""
    page = driver.open() if page is None else page
    visited = set()
    while (stage := _surface(page)) != "catalog":
        if stage == "unknown" or stage in visited:
            raise HandError("catalog_unconfirmed", "当前页未核实为可返回货架的盒马页面。")
        visited.add(stage)
        # A screen gets one navigation action; H5 has two distinct ways to leave.
        steps = {"notifications": [("暂不开启", False)], "paid": [("完成", True), ("返回", False)],
                 "checkout": [("返回", False)], "detail": [("返回", False)], "recommendations": [("再逛逛", False)],
                 "cart": [(r"首页(?:\s*标签\s*1[/／]\d+)?", False), ("返回", False),
                          ("去逛逛|去逛一逛", True)]}[stage]
        paid_marker = _paid(page) if stage == "paid" else None
        paid_window = next((r.get("hemaPaidWindow") for r in page if r["role"] == "AXWindow"), None)

        def still_paid(p):
            return (stage == "paid" and _surface(p) == "paid" and _paid(p) == paid_marker and
                    any(r.get("hemaPaidWindow") == paid_window for r in p if r["role"] == "AXWindow"))

        tried = []
        for pattern, allow_text in steps:
            control = _recommendation_exit(page) if stage == "recommendations" else _action(page, pattern, text=allow_text)
            if control is None:
                continue
            tried.append(pattern)
            try:
                driver.press(control)
            except HandError as exc:
                if stage != "paid" or exc.code != "node_not_visible":
                    raise
                page = driver.snapshot()
                if not still_paid(page):
                    raise
                continue

            def changed(p):
                nonlocal page
                page = p
                now = _surface(p)
                return p if now not in {stage, "unknown"} else None

            try:
                page = driver.wait(changed, "catalog_unconfirmed", seconds=1.5 if stage == "paid" else 5)
                break
            except HandError as exc:
                if exc.code != "catalog_unconfirmed" or not still_paid(page):
                    raise
        else:
            if stage != "paid" or tried != ["完成", "返回"] or not paid_window:
                raise HandError("catalog_unconfirmed", "未能从当前已识别页面返回盒马货架。")
            driver.call("hema_reopen_paid", window=paid_window, marker_path=paid_marker[0], marker=paid_marker[1])
            page = driver.wait(lambda p: p if _surface(p) not in {"unknown", "paid"} else None,
                               "catalog_unconfirmed", seconds=8)
    return page


def search(driver, query, *, page=None):
    page = ensure_catalog(driver, page)

    def suggestions(p):
        # Once suggestions appear, the editor may lose focus/hit behind its
        # own text. Keep its on-screen native identifier as the form boundary.
        if not any(r.get("identifier") == EDITOR and r["role"] in FIELDS | {"AXStaticText"} and
                   r.get("enabled", True) and (visible(r) or r.get("box")) for r in p):
            return None
        hits = [r for r in p if visible(r) and r["role"] in {"AXButton", "AXGenericElement"}
                and any(s in {f"搜索{query}，按钮", f"搜索{query},按钮"} for s in strings(r))]
        if len(hits) > 1:
            raise HandError("ambiguous_control", "盒马的同词搜索建议不唯一。")
        return hits[0] if hits else None

    def ready(page):
        return any(editor(r) for r in check_access(page)) or suggestions(page) is not None

    previous_titles = None

    def submitted(p):
        nonlocal previous_titles
        field = result_field(check_access(p))
        if field and (field.get("value") or field.get("desc")) == query:
            items = [data for _, data in cards(p, query)]
            titles = [item["label"] for item in items]
            settled = bool(items) and titles == previous_titles
            previous_titles = titles
            return items if settled else None
        previous_titles = None

    old_field = result_field(page)
    if old_field and (old_field.get("value") or old_field.get("desc")) == query:
        # Already on this exact query: confirm the titles settle without reopening the editor.
        submitted(page)
        return driver.wait(submitted, "results_unconfirmed", seconds=15)
    if old_field and not visible(old_field):
        # A long query can extend the results field beyond its pointer hit area.
        driver.press(unique(page, lambda r: r["role"] == "AXButton" and "返回" in strings(r),
                            "盒马结果页搜索框未命中，返回入口不唯一。"))
        page = driver.wait(lambda p: p if ready(p) or any(s.endswith((",搜索栏", "，搜索栏"))
                                                          for s in labels(p)) else None, "search_field_unavailable")
    if not ready(page):
        def opener(p):
            field = result_field(p)
            if field:
                return field
            bars = [r for r in p if _bar(r)]
            if bars:
                bar = unique(bars, lambda r: True, "盒马首页显示多个搜索栏。")
                parent = bar["path"].rpartition(".")[0]
                submits = [r for r in p if visible(r) and r["role"] == "AXButton"
                           and r["path"].rpartition(".")[0] == parent and "搜索" in strings(r)]
                # In the two-control layout the bar is a rotating suggestion.
                # Its sibling submits that suggestion and exposes the editable results field.
                return unique(submits, lambda r: True, "盒马搜索按钮不唯一。") if submits else bar
            raise HandError("search_field_unavailable", "未定位盒马货架的搜索栏。")
        try:
            driver.press(opener(page))
        except HandError as error:
            if error.code != "stale_node":
                raise
            # The home search suggestion rotates. The bridge rejects an old label before pressing.
            driver.press(opener(check_access(driver.snapshot())))
        page = driver.wait(lambda p: p if ready(p) or result_field(p) else None, "search_field_unavailable")
        if not ready(page):
            field = result_field(page)
            if not visible(field):
                raise HandError("search_field_unavailable", "盒马结果页搜索框不可点。")
            driver.press(field)
            page = driver.wait(lambda p: p if ready(p) else None, "search_field_unavailable")
    suggestion = suggestions(page)
    if suggestion:
        driver.press(suggestion)
    else:
        fields = [r for r in page if editor(r)]
        if len(fields) != 1:
            raise HandError("search_field_unavailable", "盒马站内编辑框未唯一呈现。")
        try:
            driver.call("search", ref=fields[0], query=query)
        except HandError as exc:
            if exc.code != "query_unconfirmed":
                raise
            # The native AXValue read failed BEFORE Return. Hema may nevertheless show
            # the exact typed query as a tappable suggestion. Never submit a partial match.
            suggestion = driver.wait(lambda p: suggestions(check_access(p)), "query_unconfirmed", seconds=2)
            driver.press(suggestion)
    return driver.wait(submitted, "results_unconfirmed", seconds=15)


def product_area(page, product):
    check_access(page)
    if "分享" not in labels(page) or result_field(page):
        return []
    titles = [r for r in page if visible(r) and r["role"] == "AXGenericElement" and product in strings(r)]
    if len(titles) != 1:
        return []
    # The title and the displayed price are separate modules under the main product.
    title = titles[0]
    scope = title["path"].rsplit(".", 2)[0] + "."
    depth = title["path"].count(".")
    area = [r for r in page if visible(r) and r["path"].startswith(scope)]
    prices = {s for r in area if r["role"] == "AXGenericElement" and r["path"].count(".") == depth
              for s in strings(r) if DETAIL_PRICE.fullmatch(s)}
    if len(prices) != 1:
        return []
    return [r for r in area if not any(DETAIL_PRICE.fullmatch(s) for s in strings(r)) or
            (r["role"] == "AXGenericElement" and r["path"].count(".") == depth)]


def options(area, state):
    return [(r, match[2].strip()) for r in area if r["role"] in {"AXStaticText", "AXButton"}
            for s in strings(r) if (match := OPTION.fullmatch(s)) and match[1] == state]
