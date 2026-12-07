"""Read the signed-in Eleme mini-site through Chrome's macOS accessibility tree."""
from __future__ import annotations

import re
import subprocess
import time
from collections import defaultdict
from urllib.parse import parse_qs, urlsplit

from model import HandError
from native import FIELDS, Native, strings, unique, visible
from shop import MONEY, PRIVATE, inspect

HOME = "https://h5.ele.me/minisite/pages/index/index"
SEARCH_HINTS = ("搜索", "请输入商家", "搜商品", "搜店", "搜美食", "找美食")
SEARCH_OPENERS = {"搜索", "搜索商家和商品", "搜索商家或商品", "搜索商家、商品", "搜索商品",
                  "搜索框", "搜索店铺", "搜索商家", "搜索附近商家", "搜索附近门店", "搜美食", "搜索你想要的商品"}
RESULT_FILTERS = {"综合排序", "综合", "销量", "销量优先", "距离最近", "筛选", "好评优先"}
VERIFY = re.compile(r"滑动验证|访问验证|安全验证|拖动滑块|请完成验证|请先完成验证|访问被拦截|安全检测")
PRICE = re.compile(r"^[¥￥]\s*[0-9]+(?:\.[0-9]{1,2})?(?:起|/份)?$")
CARD = {"AXListItem", "AXRow", "AXLink", "AXGroup", "AXButton", "AXCell"}
OTHER_AMOUNT = re.compile(r"起送|运费|配送费|打包费|优惠券|店铺券|满减|原价|起送价")


def web_page(rows):
    """Keep only the selected top-level document; exclude all nested documents."""
    documents = [r for r in rows if r.get("role") == "AXWebArea" and r.get("box")]
    # A browser can expose cross-origin frames and a docked inspector.
    roots = [r for r in documents if not any(r["path"].startswith(p["path"] + ".")
                                               for p in documents)]
    if len(roots) != 1:
        raise HandError("web_tab_unconfirmed", "请将已登录的饿了么网页置于 Chrome 当前标签。")
    root = roots[0]
    url = root.get("url") or ""
    parts = urlsplit(url)
    if parts.hostname in ("verify.alibaba.com", "captcha.ele.me"):
        raise HandError("verification_required", "饿了么需要你在 Mac 的 Chrome 里完成验证，好了告诉我。")
    if parts.hostname in ("passport.ele.me", "login.taobao.com", "login.m.taobao.com"):
        raise HandError("login_required", "请在 Mac 的 Chrome 登录饿了么后继续。")
    if (parts.scheme != "https" or parts.netloc.lower() not in ("h5.ele.me", "h5.ele.me:443")):
        raise HandError("web_tab_unconfirmed", "当前标签没有可核实的闪购网页。")
    prefix = root["path"] + "."
    # The official homepage places its blocking challenge in a child frame.
    # Detect that document before removing iframes from the actionable page.
    for frame in documents:
        if not frame["path"].startswith(prefix) or not frame.get("hit"):
            continue
        target = urlsplit(frame.get("url") or "")
        platform_frame = (target.hostname or "").endswith(".ele.me")
        if platform_frame and (re.search(r"/_+tmd_+(?:/|$)", target.path, re.I)
                               or any("验证" in s for s in strings(frame))):
            raise HandError("verification_required", "饿了么需要你在 Mac 的 Chrome 里完成验证，好了告诉我。")
    nested = tuple(r["path"] + "." for r in documents if r is not root)
    page = [dict(r, webPath=root["path"], webURL=url) for r in rows
            if r["path"].startswith(prefix) and not (r["path"] + ".").startswith(nested)]
    if ("punish" in parts.path.lower() or "_____tmd_____" in url.lower()
            or any(visible(r) and any(VERIFY.search(s) for s in strings(r)) for r in [root] + page)):
        raise HandError("verification_required", "饿了么需要你在 Mac 的 Chrome 里完成验证，好了告诉我。")
    if "/login" in parts.path.lower() or any(visible(r) and any(
            s in {"请先登录", "请登录后继续", "手机号登录", "登录后查看更多"} for s in strings(r)) for r in page):
        raise HandError("login_required", "请在 Mac 的 Chrome 登录饿了么后继续。")
    return page


class Eleme(Native):
    """Drive only the consumer webpage, in the user's existing Chrome profile."""

    def __init__(self):
        self.platform = "eleme"
        self.app = "/Applications/Google Chrome.app"

    def snapshot(self):
        return web_page(super().snapshot())

    def search_page(self):
        # Use the current tab when it is on the merchant site. A different tab,
        # or a historical order tab, can remain open while search starts at home.
        try:
            page = self.open()
            path = urlsplit(page[0]["webURL"]).path.lower().rstrip("/") if page else ""
            if path == urlsplit(HOME).path or "search" in path:
                return page
        except HandError as exc:
            if exc.code != "web_tab_unconfirmed":
                raise
        try:
            subprocess.run(["/usr/bin/open", "-a", self.app, HOME],
                           capture_output=True, timeout=15, check=True)
        except (OSError, subprocess.SubprocessError) as exc:
            raise HandError("web_home_unavailable", "Chrome 无法打开闪购首页。") from exc
        end = time.monotonic() + 12
        while True:
            try:
                page = self.snapshot()
                if page and urlsplit(page[0]["webURL"]).path.rstrip("/") == urlsplit(HOME).path:
                    return page
            except HandError as exc:
                if exc.code not in ("web_tab_unconfirmed", "window_unavailable", "app_not_frontmost"):
                    raise
            if time.monotonic() >= end:
                raise HandError("web_home_unavailable", "Chrome 未显示可核实的闪购首页。")
            time.sleep(.3)


def field_rows(page):
    return [r for r in page if visible(r) and r.get("role") in FIELDS and (
        r["role"] == "AXSearchField" or any(h in s for s in strings(r) for h in SEARCH_HINTS))]


def store_results(labels, children, query, echoed):
    """Nearby stores can match a menu keyword even when their name doesn't."""
    stores = {}
    # Inspect the smallest actionable card first; its outer layout groups may
    # contain multiple stores. Only a detail link or delivery terms identify it.
    for card in reversed(labels):
        if card.get("role") not in CARD or not visible(card):
            continue
        path = card["path"]
        if any(key.startswith(path + ".") for key in stores):
            continue
        link = urlsplit(card.get("url") or "")
        has_shop_link = (link.hostname == "h5.ele.me" and "shop" in link.path.lower()
                         and any(key.lower() == "shopid" and values[0] for key, values in parse_qs(link.query).items()))
        descendants = children[path]
        if any(r.get("role") in FIELDS | {"AXListItem", "AXRow", "AXLink"} for r in descendants):
            continue
        words = [s for r in [card] + descendants for s in strings(r)]
        if any(s in RESULT_FILTERS for s in words):
            continue
        if not has_shop_link and not (any("月售" in s for s in words) and any(
                "起送" in s or "配送费" in s for s in words)):
            continue
        titles = [s for r in [card] + descendants for s in strings(r) if 2 <= len(s) <= 80
                  and not PRIVATE.search(s) and not re.search(r"[\n¥￥]|起送|月售|配送|公里|分钟|评分|好评|进店", s)]
        if titles:
            # Keep the store marked even when the previous keyword is still on
            # screen, so its starting amount cannot fall through as a menu price.
            name = titles[0]
            stores[path] = dict(kind="store", label=name, path=path, prices=[]) if echoed or query in name else None
    return stores


def result_items(page, query, *, before_submit=False):
    """Associate labels with prices only within an individual web result."""
    if not query or not page:
        return []
    live = [r for r in page if visible(r)]
    if not any(s in RESULT_FILTERS for r in live for s in strings(r)):
        return []
    echoed = any(s == query for r in live for s in strings(r))
    if not before_submit and not echoed and "search" not in urlsplit(page[0].get("webURL", "")).path.lower():
        return []
    by_path = {r["path"]: r for r in page}
    # Text children can be hit-tested by Chrome as the surrounding link. Use
    # geometrically visible descendants only within a hit-tested result card.
    labels = [r for r in page if r.get("box") or visible(r)]
    children = defaultdict(list)
    for row in labels:
        parent = row["path"].rpartition(".")[0]
        while parent:
            children[parent].append(row)
            parent = parent.rpartition(".")[0]
    stores = store_results(labels, children, query, echoed or before_submit)
    results = [entry for entry in reversed(list(stores.values())) if entry]
    seen = set()
    for title in labels:
        if any(title["path"] == path or title["path"].startswith(path + ".") for path in stores):
            continue
        if title.get("role") in FIELDS or title.get("role") not in CARD | {"AXStaticText", "AXHeading"}:
            continue
        names = [s for s in strings(title) if query in s and len(s) <= 125 and not PRIVATE.search(s)
                 and not any(x in s for x in ("搜索", "猜你", "推荐词", "历史", "配送至", "收货", "联系电话"))]
        if not names:
            continue
        name = names[0]
        path = title["path"]
        while path:
            card = by_path.get(path)
            if card and card.get("role") in CARD and visible(card):
                parts = children[path]
                nested = [r for r in parts if r.get("role") in {"AXListItem", "AXRow", "AXLink"}]
                # Parent lists and mixed multi-product cards may carry several
                # amounts. Leave those prices unassociated.
                if nested:
                    break
                card_labels = [s for r in parts for s in strings(r)]
                if any(s in RESULT_FILTERS for s in card_labels):
                    break
                prices = MONEY.findall(name)
                if OTHER_AMOUNT.search(name):
                    prices = []
                elif not prices and not any(OTHER_AMOUNT.search(s) for s in card_labels):
                    prices = [s for s in card_labels if PRICE.fullmatch(s)]
                    # Some HTML cards place the currency sign in its own span.
                    prices.extend(a + b for a, b in zip(card_labels, card_labels[1:])
                                  if a in ("￥", "¥") and re.fullmatch(r"[0-9]+(?:\.[0-9]{1,2})?", b))
                prices = list(dict.fromkeys(prices))
                if len(prices) == 1 or (not prices and card.get("role") in {"AXLink", "AXListItem", "AXRow"}):
                    if (path, name) not in seen:
                        results.append(dict(kind="product" if prices else "result", label=name, prices=prices, path=path))
                        seen.add((path, name))
                    break
                if len(prices) > 1:
                    break
            path = path.rpartition(".")[0]
    return results[:30]


def search_web(driver, query):
    page = driver.search_page()
    if not field_rows(page):
        opener = unique(page, lambda r: any(s in SEARCH_OPENERS for s in strings(r)),
                        "闪购首页未唯一定位商家或商品搜索入口。")
        driver.press(opener)
        page = driver.wait(lambda p: p if field_rows(p) else None, "search_field_unavailable")
    field = unique(field_rows(page), lambda r: True, "未唯一定位闪购站内搜索框。")
    prior = result_items(page, query, before_submit=True)
    current_query = field.get("value") == query
    driver.call("search", ref=field, query=query)

    def observed(updated):
        matches = result_items(updated, query)
        if matches == prior and not current_query:
            return None
        return matches

    return driver.wait(observed, "results_unconfirmed", seconds=12)


def inspect_web(driver, query=""):
    page = driver.open()
    report = inspect(page)
    if query:
        report["matches"] = result_items(page, query)
    return report
