"""Taobao desktop's official cart web area: merchant blocks, item rows and infinite loading."""
from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
import re

from market import ancestors, product_url
from model import HandError
from native import strings

TOTAL = re.compile(r"全部商品\s*[（(]\s*(\d+)\s*[)）]")
SPEC = re.compile(r"(?:颜色分类|颜色|尺码|尺寸|套餐类型|款式|规格分类|商品规格|规格)\s*[:：]\s*(.{1,100})")
MONEY = re.compile(r"\d+(?:\.\d{1,2})?")
PRIVATE = re.compile(r"收件人|收货地址|手机号|验证码|联系电话|1[3-9]\d{9}")
GENERIC_LINK = re.compile(r"图片|宝贝图片|商品图片|商品详情|宝贝详情|图片链接|商品链接|查看详情|打开详情")


def total_in(rows):
    counts = {int(match[1]) for r in rows for s in strings(r) if (match := TOTAL.fullmatch(s))}
    if len(counts) == 1:
        return counts.pop()
    return None


def known_value(row):
    labels = set(strings(row))
    return next(iter(labels)) if len(labels) == 1 else None


def row_price(block):
    by_parent = defaultdict(list)
    for r in block:
        if r["role"] == "AXStaticText":
            by_parent[r["path"].rpartition(".")[0]].append(known_value(r))
    values, tagged = set(), set()
    for texts in by_parent.values():
        for i, s in enumerate(texts):
            if not s:
                continue
            # The effective discounted price precedes the separately exposed
            # original-price annotation. Only consume the adjacent currency/value.
            if s in {"店铺优惠后", "平台加补后", "优惠后", "券后价", "现价", "单价", "商品单价"}:
                tail = texts[i + 1:i + 3]
                if len(tail) == 2 and tail[0] in {"￥", "¥"} and MONEY.fullmatch(tail[1] or ""):
                    tagged.add(int(Decimal(tail[1]) * 100))
            elif s in {"¥", "￥"} and i + 1 < len(texts) and MONEY.fullmatch(texts[i+1] or ""):
                values.add(int(Decimal(texts[i+1]) * 100))
            elif re.fullmatch(r"[¥￥]\s*\d+(?:\.\d{1,2})?", s):
                values.add(int(Decimal(s[1:].strip()) * 100))
    found = tagged or values
    return found.pop() if len(found) == 1 else None


def row_quantity(block):
    seen = set()
    for r in block:
        if r["role"] != "AXTextField" or not any("数量" in s for s in strings(r)):
            continue
        if re.fullmatch(r"[1-9]\d{0,5}", str(r.get("value", ""))):
            seen.add(int(r["value"]))
        for s in strings(r):
            m = re.fullmatch(r"(?:商品|购买)?数量[\s,:：，]*([1-9]\d{0,5})", s)
            if m:
                seen.add(int(m[1]))
    return seen.pop() if len(seen) == 1 else None


def selected(box):
    if box.get("value") in {"1", "0"}:
        return box["value"] == "1"
    if box.get("value") in {"2", "mixed", "indeterminate"}:
        return None
    return box.get("selected")


def line_from(block, links, box):
    ids, skus = set(), set()
    titles = set()
    for r, params in links:
        ids.update(v for v in params["id"] if re.fullmatch(r"\d+", v))
        skus.update(v for v in params.get("skuId", ()) if re.fullmatch(r"\d+", v))
        # The image link and text link have the same product URL. Only the latter
        # carries a text child repeating the actual product name.
        children = {s for z in block if z["role"] == "AXStaticText" and
                    z["path"].rpartition(".")[0] == r["path"] for s in strings(z)}
        titles.update(s for s in strings(r) if s in children and not GENERIC_LINK.fullmatch(s))
    if not titles:
        titles = {s for r, _ in links for s in strings(r) if len(s) >= 4 and
                  not GENERIC_LINK.fullmatch(s) and not PRIVATE.search(s)}
    if len(titles) != 1 or len(ids) != 1 or len(skus) > 1:
        raise HandError("cart_item_unconfirmed", "淘宝购物车商品行未能绑定一个标题和商品编号。")
    title = titles.pop()
    if len(title) > 240 or PRIVATE.search(title):
        raise HandError("cart_item_unconfirmed", "该购物车行的商品名不能安全读回。")
    choice = selected(box)
    specs = []
    for r in block:
        if r["role"] == "AXStaticText":
            for s in strings(r):
                m = SPEC.fullmatch(s)
                if m and not PRIVATE.search(m[1]):
                    specs.append(m[1].strip())
    return dict(product=title, item_id=ids.pop(), sku_id=next(iter(skus), None),
                specs=list(dict.fromkeys(specs)), unit_price_cents=row_price(block),
                quantity=row_quantity(block), selected=choice if type(choice) is bool else None)


def parse(rows):
    """Return (lines with selectors, proof, material containers, last link) for loaded item rows."""
    by_path = {r["path"]: r for r in rows}
    tree, children = defaultdict(list), defaultdict(list)
    links, boxes = defaultdict(list), defaultdict(list)
    ordered_links = []
    for r in rows:
        path = r["path"]
        children[path.rpartition(".")[0]].append(path)
        params = product_url(r) if r["role"] == "AXLink" else {}
        anchor = bool(params.get("id"))
        if anchor:
            ordered_links.append(r)
        for par in ancestors(path):
            tree[par].append(r)
            if anchor:
                links[par].append((r, params))
            if r["role"] == "AXCheckBox":
                boxes[par].append(r)
    roots = {}
    for anchor in ordered_links:
        last = None
        for path in ancestors(anchor["path"]):
            count = len(boxes[path])
            if count > 1:
                break
            if count == 1:
                last = path
        if last:
            roots[last] = boxes[last][0]
    entries, evidence, groups = [], [], {}
    for path, box in roots.items():
        block = tree[path]
        line = line_from(block, links[path], box)
        entries.append((line, dict(box, cart_row_path=path)))
        evidence.extend(r for r in block if r["role"] in {"AXLink", "AXCheckBox", "AXTextField", "AXStaticText"})
        # Only the item/merchant hierarchy is guarded: the unrelated banner and
        # cart recommendations do not participate in committing selected rows.
        parent = path.rpartition(".")[0]
        groups[parent] = children[parent]
        grand = parent.rpartition(".")[0]
        if grand in by_path:
            groups[grand] = children[grand]
    counts = [r for r in rows if any(TOTAL.fullmatch(s) for s in strings(r))]
    return entries, counts + evidence, [dict(path=p, child_paths=c) for p, c in groups.items()], (
        ordered_links[-1] if ordered_links else None)


def line_key(line):
    return line["item_id"], line.get("sku_id"), line["product"], tuple(sorted(line["specs"]))
