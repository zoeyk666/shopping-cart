"""Read a native Taobao or Hema product and its current selection on the Mac."""
from __future__ import annotations

import re
from urllib.parse import parse_qs, urlsplit

import hema
from model import HandError
from native import FIELDS, strings, unique, visible

DETAIL = {
    "taobao": {"宝贝详情", "商品详情", "宝贝规格", "选择商品规格", "商品规格"},
    "hema": {"商品详情", "商品信息", "商品规格", "选择规格"},
}
PICKER = {"选规格", "选择商品规格", "选择规格", "商品规格", "规格选择", "宝贝规格"}
ACTION = re.compile(r"^(?:加入(?:购物车|购物袋|收藏)|移入购物车|购物[车袋]|去?结算|立即购买|购买|"
                    r"(?:立即|确认|提交)?下单|提交订单(?:并支付)?|(?:确认|立即|去)?(?:付款|支付)|"
                    r"加购|收藏|取消收藏|领券|编辑地址|设为默认|删除|立即抢购)"
                    r"(?:[（(]\d+[)）]|\s*[¥￥]\s*\d+(?:\.\d{1,2})?)?(?:[,，]\s*按钮)?$")
ITEM = re.compile(r"(?:商品(?:编号|ID)|宝贝ID|itemId)\s*[:：=]\s*([0-9A-Za-z_-]{3,32})", re.I)
SKU = re.compile(r"(?:SKU(?:\s*ID|编号)?|规格编号|货品ID)\s*[:：=]\s*([0-9A-Za-z_-]{3,32})", re.I)
COUNT = re.compile(r"(?:购买数量|选购数量|数量)\s*[:：x×]?\s*([1-9]\d{0,5})")
PRICE = re.compile(r"(?:现价|单价|商品价格|售价|盒马会员价|价格)?\s*[:：]?\s*([￥¥]\s*\d+(?:\.\d{1,2})?)")
OPTION_ROLES = {"AXRadioButton", "AXCheckBox", "AXButton", "AXCell"}
QTY_LABELS = {"数量", "购买数量", "选购数量"}
TAOBAO_URLS = {("item.taobao.com", "/item.htm"), ("detail.tmall.com", "/item.htm"),
               ("h5.m.taobao.com", "/awp/core/detail.htm"), ("detail.m.tmall.com", "/item.htm")}


def lines(row):
    return {line.strip() for s in strings(row) for line in s.splitlines() if line.strip()}


def descendants(rows, path):
    prefix = path + "."
    return [r for r in rows if r["path"] == path or r["path"].startswith(prefix)]


def has_name(row, product):
    return product in lines(row) or ("商品名称：" + product) in lines(row)


def safe_press(driver, rows, row):
    # A centre-point click on a composite tile can land on an embedded buy button.
    if any(ACTION.search(label) for child in descendants(rows, row["path"]) for label in lines(child)):
        raise HandError("unsafe_control", "商品控件中包含另外的交易按钮，请打开商品详情后读取。")
    driver.press(row)


def ancestors(path):
    while path:
        yield path
        path = path.rpartition(".")[0]


def product_url(row):
    try:
        url = urlsplit(row.get("url") or "")
        if url.scheme in {"http", "https"} and (url.hostname, url.path) in TAOBAO_URLS:
            return parse_qs(url.query)
    except ValueError:
        pass
    return {}


def web_host(row):
    if row.get("role") != "AXWebArea":
        return None
    try:
        url = urlsplit(row.get("url") or "")
        return url.hostname if url.scheme == "https" else None
    except ValueError:
        return None


def require_public_page(rows):
    for r in rows:
        host = web_host(r)
        if host in {"login.taobao.com", "login.m.taobao.com"} and any(
                visible(child) and child.get("role") in FIELDS for child in descendants(rows, r["path"])):
            raise HandError("login_required", "请在这份淘宝桌面版完成登录后继续。")
        if host in {"punish.taobao.com", "sec.taobao.com"} and r.get("hit"):
            raise HandError("verification_required", "淘宝桌面版需要你完成平台验证。")


def taobao_list(rows, query, target_id=None):
    require_public_page(rows)
    out = {}
    for doc in rows:
        if web_host(doc) != "s.taobao.com":
            continue
        area = descendants(rows, doc["path"])
        if not any(visible(r) and r.get("role") in FIELDS and r.get("value") == query for r in area):
            continue
        for row in area:
            if row.get("role") != "AXLink" or not visible(row):
                continue
            item_id = single(set(product_url(row).get("id", [])))
            if not item_id or not re.fullmatch(r"[1-9]\d{2,24}", item_id) or item_id in out:
                continue
            if target_id and item_id != target_id:
                continue
            # Taobao tokenizes a multi-word query; the result card need not repeat
            # the search terms in order. A previously chosen ID is an exact match.
            tokens = query.split()
            label = next((s for s in strings(row) if len(s) > 2 and
                          (target_id or any(t in s for t in tokens))), "")
            if not label or re.search(r"联系电话|收货地址|订单号|收件人|1[3-9]\d{9}", label):
                continue
            # The accessibility name is a composite of title, advertising copy,
            # prices and social counts. Return a short display label and a stable
            # product ID; selection never depends on reconstructing a truncated title.
            title = display_title(label)
            prices = {re.sub(r"\s+", "", p) for p in re.findall(r"[￥¥]\s*\d+(?:\s*\.\s*\d{1,2})?", label)}
            if re.search(r"运费|邮费|立减|满\d|抵扣", label):
                prices.clear()
            refer = next((word for word in ("优惠后", "券后", "折后", "预估到手") if word in label), "列表参考")
            out[item_id] = dict(label=title, item_id=item_id, prices=sorted(prices) if len(prices) == 1 else [],
                                price_context=refer)
            if len(out) == 24:
                return list(out.values())
    return list(out.values())


def search_taobao(driver, query, target_id=None):
    def toolbar(page):
        require_public_page(page)
        docs = [r for r in page if web_host(r) == "huodong.taobao.com" and any("搜索" in v for v in strings(r))]
        fields = [r for r in page if visible(r) and r.get("role") in FIELDS and any(
            r["path"].startswith(doc["path"] + ".") for doc in docs)]
        return fields[0] if len(fields) == 1 else None

    rows = driver.open()
    field = toolbar(rows) or driver.wait(toolbar, "search_field_unavailable")
    driver.call("search", ref=field, query=query)
    return driver.wait(lambda page: taobao_list(page, query, target_id), "results_unconfirmed", seconds=25)


VARIANT_HEADINGS = {"颜色分类", "款式", "尺码", "容量", "套餐类型", "口味"}


def product_document(rows, item_id):
    return single({r["path"] for r in rows if r.get("role") == "AXWebArea"
                   and product_url(r).get("id") == [item_id]
                   and any(visible(c) for c in descendants(rows, r["path"]))})


def detail_rows(rows, path):
    scope = descendants(rows, path)
    document = next(r for r in scope if r["path"] == path)
    item_id = single(set(product_url(document).get("id", [])))
    frames = [r["path"] for r in scope if r.get("role") == "AXWebArea" and r["path"] != path]
    scope = [r for r in scope if not any(r["path"] == f or r["path"].startswith(f + ".") for f in frames)]
    active_paths = {p for r in scope if visible(r) for p in ancestors(r["path"])}
    # Keep section labels as naming context for hit-tested option/quantity
    # controls even if the renderer does not return the label as a pointer hit.
    headings = VARIANT_HEADINGS | QTY_LABELS
    return [dict(r, marketItem=item_id) for r in scope if visible(r) or r["path"] == path or
            r["path"] in active_paths and r.get("role") == "AXGroup" or
            r.get("role") == "AXStaticText" and bool(lines(r) & headings)
            and r["path"].rsplit(".", 2)[0] in active_paths]


def variant_rows(area, option):
    found = {}
    for heading in area:
        if heading.get("role") != "AXStaticText" or not lines(heading) & VARIANT_HEADINGS:
            continue
        # The desktop page places a labelled heading next to a group of choices.
        group = heading["path"].rsplit(".", 2)[0]
        for child in descendants(area, group):
            if child.get("role") in {"AXStaticText", "AXRadioButton", "AXButton"} and option in lines(child):
                found[child["path"]] = child
    return list(found.values())


def dismiss_split_help(driver, page):
    # The desktop client's first-run split-view guide covers SKU controls. Its
    # acknowledgement lives in a separate shell subtree from the product.
    guides = [r for r in page if r.get("splitHelp") == "view"]
    if len(guides) != 1:
        return page
    buttons = [r for r in descendants(page, guides[0]["path"]) if r.get("splitHelp") == "button"]
    if len(buttons) != 1:
        return page
    labels = [r for r in descendants(page, buttons[0]["path"]) if visible(r) and
              r.get("role") == "AXStaticText" and lines(r) & {"我知道了", "知道了", "我知道啦", "知道啦"}]
    if len(labels) == 1:
        driver.press(labels[0])
        return driver.wait(lambda rows: rows if not any(r.get("splitHelp") == "view" for r in rows) else None,
                           "split_help_unconfirmed")
    return page


def reveal_field(driver, item_id, option=None, price=False):
    # Re-read the public document and target before each movement. The first
    # request uses AXScrollToVisible; if the renderer ignores it, scroll once
    # more inside this product only and verify visibility again.
    page = dismiss_split_help(driver, driver.snapshot())
    for attempt in range(3):
        require_public_page(page)
        doc = product_document(page, item_id)
        if not doc:
            raise HandError("product_changed", "当前商品详情已切换。")
        raw = descendants(page, doc)
        displayed = detail_rows(page, doc)
        if price:
            if read_prices(displayed):
                return displayed
            target = [r for r in raw if r.get("role") == "AXStaticText" and lines(r) & PRICE_HEADINGS]
            if len(target) > 1:
                return displayed
        elif option is None:
            if quantity_on(displayed) is not None:
                return displayed
            target = [r for r in quantity_group(raw) if r.get("role") == "AXTextField" and
                      re.fullmatch(r"[1-9]\d{0,5}", r.get("value", ""))]
            if not target:
                target = [r for r in raw if r.get("role") == "AXStaticText" and QTY_LABELS & lines(r)]
        else:
            target = variant_rows(raw, option)
            if len(target) == 1 and visible(target[0]):
                return displayed
        if attempt == 2 or len(target) != 1:
            return displayed
        try:
            driver.call("reveal", ref=target[0], item_id=item_id, wheel=attempt == 1)
        except HandError as error:
            if error.code == "scroll_unavailable":
                return displayed
            raise
        page = driver.snapshot()
    return displayed


def detail(rows, platform, product):
    active = [r for r in rows if visible(r)]
    if platform == "taobao":
        require_public_page(rows)
        if re.fullmatch(r"[1-9]\d{2,24}", product):
            path = product_document(rows, product)
            if path:
                return detail_rows(rows, path)
            return None
    # An editable search field may still contain the product name.
    names = [r for r in active if has_name(r, product) and r.get("role") not in
             {"AXTextField", "AXSearchField", "AXTextArea", "AXWindow"}]
    if not names:
        return None
    name_parents = {p for r in names for p in ancestors(r["path"])}
    markers = DETAIL[platform]
    heading_parents = {p for r in active if r.get("role") in {"AXHeading", "AXStaticText"} and lines(r) & markers
                       for p in ancestors(r["path"])}
    groups = []
    for row in rows:
        path = row["path"]
        if path not in name_parents or row.get("role") not in {
                "AXGroup", "AXSheet", "AXDialog", "AXWebArea", "AXScrollArea", "AXWindow"}:
            continue
        doc = row.get("role") == "AXWebArea" and platform == "taobao" and bool(product_url(row).get("id"))
        if doc or lines(row) & markers or path in heading_parents:
            groups.append(row)
    if not groups:
        return None
    # If two unrelated detail containers have the same product name, neither
    # can supply a uniquely bound SKU. Nested groups belong to the same page.
    groups.sort(key=lambda r: r["path"].count("."), reverse=True)
    path = groups[0]["path"]
    parents = set(ancestors(path))
    if any(r["path"] not in parents for r in groups):
        raise HandError("ambiguous_product", "页面同时显示了多份同名商品详情。")
    area = descendants(active, path)
    # AXWebArea itself can be non-hit-testable while its children are visible.
    for row in rows:
        if (row.get("role") == "AXWebArea" and row["path"] in parents and product_url(row)
                and row not in area):
            area.append(row)
    return area


def observed_ids(area, platform, product):
    item_ids, sku_ids = set(), set()
    for row in area:
        for label in lines(row):
            for matcher, target in ((ITEM, item_ids), (SKU, sku_ids)):
                value = matcher.fullmatch(label)
                if value:
                    target.add(value[1])
        # Only trust a document URL or the link for this exact product. Links
        # elsewhere on the page may point to recommended products.
        if platform != "taobao" or (row.get("role") != "AXWebArea"
                                   and not (row.get("role") == "AXLink" and has_name(row, product))):
            continue
        params = product_url(row)
        for key, target in (("id", item_ids), ("skuId", sku_ids)):
            target.update(v for v in params.get(key, ()) if re.fullmatch(r"[1-9]\d{2,24}", v))
    return single(item_ids), single(sku_ids)


def single(values):
    return next(iter(values)) if len(values) == 1 else None


def selected_options(area):
    result = []
    for row in area:
        labels = strings(row)
        options = []
        if row.get("role") in {"AXRadioButton", "AXCheckBox"} and (row.get("selected") or row.get("value") == "1"):
            options = [row.get("title") or row.get("desc") or ""]
        for label in labels:
            match = re.fullmatch(r"(?:已选(?:择)?|当前规格)\s*[:：]\s*(.+)", label)
            if match:
                options.extend(s.strip(' “”"') for s in re.split(r"[,，、；;]", match[1]))
        for value in options:
            if value and len(value) <= 80 and not re.search(r"地址|订单|电话|收货|联系人|1[3-9]\d{9}", value):
                if value not in result:
                    result.append(value)
    for node in area:
        if not node.get("variantSelected"):
            continue
        for r in descendants(area, node["path"]):
            if not visible(r) or r.get("role") != "AXStaticText":
                continue
            for value in strings(r):
                if (2 <= len(value) <= 80 and value not in result and
                        not re.search(r"\d人|加购|热卖|新品|库存|购物车|收货|电话|地址", value)
                        and variant_rows(area, value)):
                    result.append(value)
    return result


def selected(area, option):
    if option in selected_options(area):
        return True
    choices = option_controls(area, option)
    paths = {p for r in choices for p in ancestors(r["path"]) if p.count(".") >= r["path"].count(".") - 3}
    return any(r["path"] in paths and (r.get("selected") or r.get("variantSelected")) for r in area)


def option_controls(area, option):
    groups = {r["path"] for r in area if lines(r) & PICKER and r.get("role") in
              {"AXGroup", "AXDialog", "AXSheet", "AXScrollArea"}}
    return variant_rows(area, option) or [r for r in area if option in lines(r) and r.get("role") in OPTION_ROLES
            and (r["role"] in {"AXRadioButton", "AXCheckBox"} or groups.intersection(ancestors(r["path"])))]


def quantity_group(area):
    anchors = [r for r in area if QTY_LABELS & lines(r)]
    for anchor in anchors:
        path = anchor["path"]
        if anchor.get("role") not in {"AXGroup", "AXStepper", "AXIncrementor"}:
            path = path.rpartition(".")[0]
        parent, _, suffix = path.rpartition(".")
        sections = [path]
        # Taobao uses two sibling groups, first the “数量” label, then its stepper.
        if suffix.isdecimal():
            sections += [parent + "." + str(int(suffix) + offset) for offset in (1, 2)]
        sections.append(parent)
        for section in sections:
            group = descendants(area, section)
            if not group or len(group) > 20:
                continue
            if section != path and any(ACTION.search(s) for row in group for s in lines(row)):
                continue
            inputs = [r for r in group if r.get("role") in {"AXTextField", "AXIncrementor", "AXStepper"}
                      and any(s.isdecimal() for s in lines(r))]
            static = [r for r in group if section == path and r.get("role") == "AXStaticText"
                      and any(s.isdecimal() for s in lines(r))]
            if len(inputs) == 1 or not inputs and len(static) == 1:
                return group
    return []


def quantity_on(area):
    counts = {int(m[1]) for row in area for s in lines(row) if (m := COUNT.fullmatch(s))}
    counts.update(int(s) for row in quantity_group(area) for s in lines(row) if re.fullmatch(r"[1-9]\d{0,5}", s))
    return single(counts)


PRICE_HEADINGS = {"平台加补后", "店铺优惠后", "优惠后", "券后价", "商品价格", "现价", "售价", "到手价", "盒马会员价"}


def plain_taobao_prices(area):
    """Some product headers display a bare unit price directly after their sales count."""
    prices = set()
    for currency in area:
        if (not currency.get("marketItem") or currency["role"] != "AXStaticText" or not visible(currency)
                or not (lines(currency) & {"¥", "￥"})):
            continue
        price_group = currency["path"].rpartition(".")[0]
        summary = price_group.rpartition(".")[0]
        groups = [r for r in area if r["path"].rpartition(".")[0] == summary and r["role"] == "AXGroup"
                  and r.get("marketItem") == currency["marketItem"]]
        if len(groups) < 3 or groups[2]["path"] != price_group:
            continue
        if not any(r["role"] == "AXStaticText" and visible(r) and
                   any(re.match(r"已售\s*\d", s) for s in strings(r))
                   for r in descendants(area, groups[1]["path"])):
            continue
        headings = {s for r in descendants(area, summary) if r["role"] == "AXStaticText" for s in lines(r)}
        if not headings.intersection(QTY_LABELS) or not headings.intersection(VARIANT_HEADINGS):
            continue
        titles = [s for r in descendants(area, groups[0]["path"]) if visible(r) and r["role"] == "AXStaticText"
                  for s in strings(r) if len(s) >= 4 and not re.search(r"优惠券|红包|运费|[¥￥]", s)]
        values = [s for r in descendants(area, groups[2]["path"]) if visible(r) and r["role"] == "AXStaticText"
                  for s in dict.fromkeys(strings(r))]
        amount = "".join(values)
        if titles and re.fullmatch(r"[￥¥]\d+(?:\.\d{1,2})?", amount):
            prices.add("页面标价 " + amount)
    return prices


def read_prices(area):
    labels = {s for row in area if visible(row) for s in lines(row)}
    found = {s for s in labels if PRICE.fullmatch(s) and not s.startswith(("￥", "¥"))}
    # Desktop Taobao renders "优惠后", the currency, and the number as
    # neighbouring text nodes. Other money values on the page include coupons.
    for anchor in area:
        heading = single(lines(anchor) & PRICE_HEADINGS)
        if not heading or not visible(anchor):
            continue
        group = descendants(area, anchor["path"].rpartition(".")[0])
        # A single price group may also contain “优惠前”, its currency and amount.
        # Read only the contiguous price tokens following this particular heading.
        tokens = []
        for row in group[group.index(anchor) + 1:]:
            if row["role"] != "AXStaticText":
                continue
            value = single(lines(row))
            if not visible(row) or not value or not re.fullmatch(r"[￥¥\d.\s]+", value):
                break
            tokens.append(value.strip())
        amount = "".join(tokens)
        if re.fullmatch(r"[￥¥]\d+(?:\.\d{1,2})?", amount):
            found.add(heading + " " + amount)
    return sorted(found or plain_taobao_prices(area))


def display_title(label):
    return re.split(r" (?:近[0-9]+天|入选|品牌新客|[¥￥]|[0-9]+人评价)", label, maxsplit=1)[0][:96]


def result_control(rows, platform, product):
    active = [r for r in rows if visible(r)]
    markers = {label for r in active for label in lines(r)}
    results_page = ("搜索结果" in markers or
                    any(r.get("role") in {"AXSearchField", "AXTextField"} for r in active)
                    and bool(markers & {"综合", "销量", "筛选"}))

    def is_product(row):
        if platform == "taobao" and row.get("role") == "AXLink" and product_url(row).get("id"):
            if product_url(row)["id"] == [product] or any(display_title(s) == product for s in strings(row)):
                return True
        if not has_name(row, product):
            return False
        if row.get("role") == "AXLink" and platform == "taobao" and product_url(row).get("id"):
            return True
        return results_page and row.get("role") in {"AXLink", "AXButton", "AXCell", "AXRow", "AXStaticText"}

    matches = [r for r in active if is_product(r)]
    if platform == "taobao" and re.fullmatch(r"[1-9]\d{2,24}", product):
        # The same official item can have both an image link and a separate
        # title link. A duplicate title is safe only inside the same exact
        # item's plain link, away from any nested interactive affordance.
        for link in matches:
            group = descendants(rows, link["path"])
            if any(child is not link and child["role"] in {"AXButton", "AXLink", "AXCheckBox"}
                   for child in group):
                continue
            names = [s for s in strings(link) if len(s) >= 4]
            for child in group:
                if visible(child) and child["role"] == "AXStaticText" and any(
                    len(s) >= 4 and not ACTION.search(s) and any(n.startswith(s) for n in names)
                    for s in strings(child)
                ):
                    return child
    # A link and its label can expose the same title. Click the innermost exact
    # title so the coordinate cannot hit a neighbouring action inside the tile.
    parent_paths = {p for r in matches for p in ancestors(r["path"].rpartition(".")[0])}
    return unique(matches, lambda r: r["path"] not in parent_paths, "搜索结果中没有唯一的完整商品名。")


def hema_preview(driver, page, product, specs, quantity):
    area = hema.product_area(page, product)
    if not area and hema.result_field(page):
        titles = [r for r, card in hema.cards(page, product) if card["label"] == product]
        title = unique(titles, lambda r: True, "盒马结果中未唯一定位完整商品名。")
        safe_press(driver, page, title)
        area = driver.wait(lambda p: hema.product_area(p, product), "detail_unconfirmed")
    if not area:
        return None
    for spec in specs:
        if not any(s == spec for state in ("已选中", "可选") for _, s in hema.options(area, state)):
            area = driver.wait(lambda p: a if (a := hema.product_area(p, product)) and any(
                s == spec for state in ("已选中", "可选") for _, s in hema.options(a, state)) else None,
                "variant_picker_unavailable")
        if spec in [s for _, s in hema.options(area, "已选中")]:
            continue
        choices = [r for r, s in hema.options(area, "可选") if s == spec]
        safe_press(driver, area, unique(choices, lambda r: True, "未唯一定位本品的可选规格。"))
        area = driver.wait(lambda p: a if (a := hema.product_area(p, product)) and
                           spec in [s for _, s in hema.options(a, "已选中")] else None, "variant_unconfirmed")
    area = driver.wait(lambda p: hema.product_area(p, product), "detail_unconfirmed")
    selected_specs = list(dict.fromkeys(s for _, s in hema.options(area, "已选中")))
    price_label, = {s for r in area for s in strings(r) if hema.DETAIL_PRICE.fullmatch(s)}
    price = hema.DETAIL_PRICE.fullmatch(price_label)
    pack_count = single({int(m[1]) for s in selected_specs if (m := re.search(r"[*×x]\s*([1-9]\d*)$", s))})
    count = quantity_on(area)
    item_id, sku_id = observed_ids(area, "hema", product)
    missing = [k for k, ok in (("item_id", item_id), ("sku_id", sku_id),
                              ("specs", selected_specs and all(s in selected_specs for s in specs)),
                              ("quantity", count == quantity)) if not ok]
    return dict(product=product, item_id=item_id, sku_id=sku_id, specs=selected_specs,
                requested_specs=list(specs), quantity=count, requested_quantity=quantity,
                pack_count=pack_count, price="¥" + price[1], price_unit="每" + price[2],
                price_labels=[price_label], verified=not missing, missing=missing)


def preview(driver, product, specs=(), quantity=1):
    """Open the unique product if necessary, then project a detail-page preview."""
    platform = driver.platform
    if platform not in DETAIL:
        raise HandError("unsupported_platform", "该预览适用于淘宝商城和盒马。")
    product = product.strip()
    specs = tuple(dict.fromkeys(s.strip() for s in specs))
    if (not product or ACTION.fullmatch(product) or not isinstance(quantity, int) or not 1 <= quantity <= 999999
            or any(not s or ACTION.search(s) for s in specs)):
        raise HandError("invalid_selection", "请提供完整的商品名、规格值和正整数数量。")
    rows = driver.open()
    if platform == "hema":
        receipt = hema_preview(driver, rows, product, specs, quantity)
        if receipt is not None:
            return receipt
    if platform == "taobao":
        rows = dismiss_split_help(driver, rows)
    area = detail(rows, platform, product)
    if not area:
        item = result_control(rows, platform, product)
        if platform == "taobao" and not has_name(item, product) and product_url(item).get("id"):
            product = single(set(product_url(item)["id"])) or product
        safe_press(driver, rows, item)
        area = driver.wait(lambda page: detail(page, platform, product), "detail_unconfirmed")
    product_id, _ = observed_ids(area, platform, product)
    real_doc = platform == "taobao" and any(r.get("role") == "AXWebArea" and
               product_url(r).get("id") == [product] for r in area)
    if real_doc:
        driver.detail_only = True

    def same_detail(page):
        current = detail(page, platform, product)
        if current and product_id:
            new_id, _ = observed_ids(current, platform, product)
            if new_id and new_id != product_id:
                raise HandError("product_changed", "页面的商品编号已变化，请重新读取。")
        return current

    # Variants are clicked only within a detail page tied to this product.
    stale_skus = set()
    clicked = {}
    for option in specs:
        if real_doc and not selected(area, option) and not option_controls(area, option):
            area = reveal_field(driver, product, option)
        if selected(area, option):
            continue
        if not option_controls(area, option) and not any(lines(r) & PICKER or r.get("role") in {"AXRadioButton", "AXCheckBox"} for r in area):
            raise HandError("variant_picker_unavailable", "商品详情尚未显示规格选择区。")
        if not option_controls(area, option):
            opener = unique(area, lambda r: bool(lines(r) & {"选择规格", "选择商品规格", "选规格"})
                            and r.get("role") == "AXButton", "详情中未找到规格选项或唯一的选择入口。")
            safe_press(driver, area, opener)
            area = driver.wait(lambda p: a if (a := same_detail(p)) and option_controls(a, option) else None,
                               "variant_picker_unavailable")
        choice = unique(option_controls(area, option), lambda r: True, "规格值未能唯一匹配。")
        _, previous_sku = observed_ids(area, platform, product)
        if previous_sku:
            stale_skus.add(previous_sku)
        safe_press(driver, area, choice)
        def changed(page):
            current = same_detail(page)
            if not current:
                return None
            current_sku = observed_ids(current, platform, product)[1]
            if selected(current, option) or (real_doc and previous_sku and current_sku and current_sku != previous_sku):
                clicked[option] = current_sku
                return current
            return None
        area = driver.wait(changed, "variant_unconfirmed")

    if real_doc and quantity_on(area) is None:
        area = reveal_field(driver, product)
    current_count = quantity_on(area)
    if real_doc and current_count is not None and current_count != quantity:
        fields = [r for r in quantity_group(area) if r.get("role") == "AXTextField"
                  and visible(r) and r.get("value") == str(current_count)]
        if len(fields) == 1:
            try:
                driver.call("quantity", ref=fields[0], quantity=quantity)
            except HandError as error:
                if error.code != "quantity_read_only":
                    raise
                area = driver.wait(same_detail, "detail_unconfirmed")
            else:
                area = driver.wait(lambda p: a if (a := same_detail(p)) and quantity_on(a) == quantity
                                   else None, "quantity_unconfirmed")
            current_count = quantity_on(area)
    while current_count is not None and current_count != quantity:
        up = current_count < quantity
        labels = ({"增加数量", "加一件", "+", "＋"} if up else {"减少数量", "减一件", "-", "−", "－"})
        step = unique(quantity_group(area), lambda r: r.get("role") == "AXButton" and bool(lines(r) & labels),
                      "规格页未显示唯一的数量调整按钮。")
        safe_press(driver, area, step)
        expected = current_count + (1 if up else -1)
        area = driver.wait(lambda p: a if (a := same_detail(p)) and quantity_on(a) == expected else None,
                           "quantity_unconfirmed")
        current_count = expected
    area = driver.wait(same_detail, "detail_unconfirmed")
    item_id, sku_id = observed_ids(area, platform, product)
    if sku_id in stale_skus:
        sku_id = None
    variants = ([s for s in specs if selected(area, s) or sku_id and clicked.get(s) == sku_id]
                if specs else selected_options(area))
    count = quantity_on(area)
    price_labels = read_prices(area)
    if not price_labels and real_doc and sku_id:
        price_area = reveal_field(driver, product, price=True)
        if observed_ids(price_area, platform, product) != (item_id, sku_id):
            raise HandError("product_changed", "读取报价时商品或规格发生变化。")
        price_labels = read_prices(price_area)
        if not price_labels:
            # The desktop drawer finishes its scroll animation asynchronously.
            # A matching SKU may appear one snapshot before its price is hit-testable.
            def refreshed_prices(page):
                current = same_detail(page)
                if not current:
                    return None
                if observed_ids(current, platform, product) != (item_id, sku_id):
                    raise HandError("product_changed", "等待读取价格时商品或规格发生变化。")
                return read_prices(current)
            try:
                price_labels = driver.wait(refreshed_prices, "price_unconfirmed", seconds=4)
            except HandError as error:
                if error.code != "price_unconfirmed":
                    raise
    price = single({re.search(r"[￥¥]\s*\d+(?:\.\d{1,2})?", s)[0] for s in price_labels})
    missing = [name for name, ok in (("item_id", item_id), ("sku_id", sku_id), ("specs", bool(variants) and all(s in variants for s in specs)),
                                      ("quantity", count == quantity), ("price", price)) if not ok]
    return dict(product=product, item_id=item_id, sku_id=sku_id, specs=variants, requested_specs=list(specs),
                quantity=count, requested_quantity=quantity, price=price, price_labels=price_labels,
                verified=not missing, missing=missing)
