"""Read and select within the current shopping page. Raw address rows stay on the Mac."""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import hashlib
import re

from model import BasketScope, Destination, DestinationMode, HandError, Offer
from native import strings, visible

INTERACTIVE = {"AXButton", "AXLink", "AXStaticText", "AXHeading", "AXRadioButton",
               "AXCheckBox", "AXCell", "AXPopUpButton", "AXMenuItem", "AXGroup"}
UNSAFE = re.compile(r"下单|付款|支付|立即购买|立即抢购|加购|购物车|去结算|提交订单|"
                    r"管理地址|地址管理|编辑地址|新增地址|添加地址|删除地址|设为默认|设为常用")
PICKERS = {
    "delivery": ("选择配送地址", "选择收货地址", "选择地址"),
    "pickup": ("选择自提门店", "选择自提点", "选择自提门店/自提点"),
}
OPENERS = {
    "delivery": ("切换地址", "切换配送地址", "切换收货地址", "选择配送地址", "选择收货地址"),
    "pickup": ("切换自提门店", "选择自提门店", "选择自提点"),
}
HEADERS = {
    "delivery": ("配送至", "配送地址", "送至", "送到", "收货地址"),
    "pickup": ("当前自提门店", "自提门店", "自提点"),
}
DETAIL = ("商品详情", "商品规格", "选择商品规格", "规格详情", "规格选择")
SPEC_OPEN = ("选规格", "选择规格", "更换规格")
MONEY = re.compile(r"(?:[¥￥]\s*\d+(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?\s*元)")
PRIVATE = re.compile(r"收件|收货人|地址|订单号|联系电话|尾号|\d{3}\*{3,}|1[3-9]\d{9}")
SEP = r"[：:\s]+"
PRICE = ("商品单价", "当前规格价", "规格价", "商品售价", "单价")


def _labels(row):
    return [s.strip() for value in strings(row) for s in value.splitlines() if s.strip()]


def _transaction_action(row):
    labels = strings(row)
    if _menu_title(row):
        labels = [re.sub(r"(?:近期)?[\d.万千亿+]+人已下单", "", label) for label in labels]
    return (row.get("role") == "AXIncrementor" or any(UNSAFE.search(s) or
            s.strip() in {"+", "＋", "-", "−", "增加数量", "减少数量", "加一份", "减一份"}
            for s in labels))


def _usable(row):
    if not visible(row) or _transaction_action(row):
        return False
    return row.get("role") in INTERACTIVE or (
        row.get("role") == "AXGenericElement" and jd_listing_offer(row) is not None)


def _field(rows, names):
    """Yield explicit label/value pairs, including two adjacent AX values on one node."""
    prefixes = "|".join(map(re.escape, names))
    pattern = re.compile(rf"(?:{prefixes}){SEP}(.+)")
    for row in rows:
        labels = _labels(row)
        for index, label in enumerate(labels):
            match = pattern.fullmatch(label)
            if match:
                yield match[1].strip()
            elif label.rstrip("：:") in names and index + 1 < len(labels):
                yield labels[index + 1]


def _one(values):
    distinct = set(values)
    return distinct.pop() if len(distinct) == 1 else None


def _child(row, path):
    return row["path"] == path or row["path"].startswith(path + ".")


def _control(rows, match, code):
    action_paths = [r["path"] for r in rows if _transaction_action(r)]
    def separate_from_actions(row):
        path = row["path"]
        return not any(action == path or action.startswith(path + ".") or path.startswith(action + ".")
                       for action in action_paths)
    candidates = [r for r in rows if _usable(r) and match(r) and separate_from_actions(r)]
    # Several apps expose both a button label and its underlying text element.
    # Click the narrowest matching element; distinct rows remain ambiguous.
    leaves = [r for r in candidates if not any(other is not r and _child(other, r["path"])
                                                for other in candidates)]
    if len(leaves) != 1:
        raise HandError("ambiguous_control" if leaves else code, "当前页没有唯一对应的可操作控件。")
    return leaves[0]


def _named(row, names):
    return any(label in names for label in _labels(row))


def _picker(rows, mode):
    buttons = [r["path"] for r in rows if r.get("role") in {"AXButton", "AXLink", "AXPopUpButton"}]
    return any(r.get("role") in {"AXHeading", "AXStaticText", "AXSheet", "AXDialog", "AXWindow"}
               and _named(r, PICKERS[mode]) and not any(_child(r, path) for path in buttons)
               for r in rows)


def _alias_row(row, alias):
    for s in _labels(row):
        if s in {alias, "[" + alias + "]", "【" + alias + "】", "标签：" + alias, "标签:" + alias}:
            return True
        if re.match(r"^(?:【" + re.escape(alias) + r"】|\[" + re.escape(alias) + r"\])\s*\S", s):
            return True
    return False


def _current(rows, mode, aliases):
    if _picker(rows, mode):
        return False
    stated = _fulfillment(rows)
    if stated is not None and stated != mode:
        return False
    return _one(_field(rows, HEADERS[mode])) in aliases


def _fulfillment(rows):
    value = _one(_field(rows, ("取送方式", "配送方式")))
    if value in {"自提", "到店自提", "门店自提"}:
        return "pickup"
    if value in {"配送", "外卖配送", "送货上门", "快递配送", "商家配送", "骑手配送"}:
        return "delivery"
    # The JD store menu exposes a pair of tabs with the active state in its label.
    seen, selected = set(), set()
    for row in rows:
        if row.get("role") not in {"AXButton", "AXRadioButton", "AXTab", "AXStaticText", "AXGenericElement"}:
            continue
        for label in _labels(row):
            parts = re.split(r"[，,。；;、\s]+", label.strip())
            if parts[0] not in {"外卖", "自提"}:
                continue
            route = "delivery" if parts[0] == "外卖" else "pickup"
            seen.add(route)
            if row.get("selected") is True or "已选中" in parts:
                selected.add(route)
    if seen == {"delivery", "pickup"}:
        return _one(selected)
    return None


def _checkout(rows):
    return any(_named(r, ("确认订单", "订单确认", "填写订单", "结算详情", "结算页"))
               and r.get("role") in {"AXHeading", "AXStaticText", "AXWindow"} for r in rows)


def _visible(rows):
    return [r for r in rows if r.get("hit")]


def _task_page(rows):
    if any(r.get("role") in {"AXHeading", "AXWindow", "AXStaticText"} and
           _named(r, ("订单详情", "订单列表", "地址簿管理", "管理收货地址", "编辑收货地址",
                      "修改订单地址", "新增收货地址", "付款详情"))
           for r in rows):
        raise HandError("task_page_required", "请打开当前购物任务的商品页或取送地址选择页。")


def _store(rows):
    return _one(s for s in _field(rows, ("当前门店", "销售门店", "所属门店", "门店名称", "店铺名称"))
                if len(s) <= 70 and not PRIVATE.search(s))


def _delivery_fee(rows):
    return _one(s for s in _field(rows, ("配送费", "运费", "配送费用"))
                if MONEY.fullmatch(s) or s in {"免费", "免运费", "免配送费"})


def _input(value):
    reserved = {"确定", "确认", "取消", "返回", "编辑", "新增", "删除", "保存",
                "管理", "默认", "设为默认", "结算", "提交", "清空"}
    if (not isinstance(value, str) or not value.strip() or len(value) > 120
            or UNSAFE.search(value) or value.strip() in reserved):
        raise HandError("invalid_selection", "请使用当前页面上的商品名、规格名或简短别名。")
    return value.strip()


def _mode(mode):
    try:
        return DestinationMode(mode)
    except ValueError as exc:
        raise HandError("invalid_mode", "取送方式应为 delivery 或 pickup。") from exc


def _place_label(row):
    labels = [s for s in _labels(row) if s not in {"0", "1", "已选中", "未选中"}]
    return _one(labels)


def jd_place_ref(place):
    return hashlib.sha256(place.strip().encode()).hexdigest()


def jd_address_header(rows, choices=()):
    """Return the JD home location button, keeping its private text on-device."""
    rows = _visible(rows)
    if not any(_named(r, ("首页",)) for r in rows) or _picker(rows, "delivery"):
        return None
    search = [r for r in rows if r.get("role") == "AXButton" and _named(r, ("搜索",))]
    if len(search) != 1:
        return None
    parent = search[0]["path"].rpartition(".")[0]
    header_buttons = [r for r in rows if r.get("role") == "AXButton" and
                      r["path"].rpartition(".")[0] == parent]
    siblings = [r for r in header_buttons if r is not search[0] and
                not _named(r, ("首页",)) and _place_label(r)]
    if choices:
        siblings = [r for r in siblings if jd_matching_address(r, choices) is not None]
    elif len(siblings) > 1:
        named = [r for r in siblings if re.search(r"外卖柜|收货地址|配送至", _place_label(r))]
        if not named and len(header_buttons) == 3 and header_buttons[-1] is search[0]:
            # JD displays just the abbreviated place on the button preceding search.
            # The subsequent picker with saved address radios confirms this navigation.
            location = header_buttons[-2]
            if location in siblings and not re.search(r"搜索|扫一扫|红包|优惠|领券|购物车|会员",
                                                       _place_label(location)):
                named = [location]
        siblings = named
    return siblings[0] if len(siblings) == 1 and _usable(siblings[0]) else None


def jd_saved_rows(rows):
    """Read the currently loaded radio/contact/phone/tag rows of JD's saved-address picker."""
    if not any(visible(r) and r.get("role") == "AXStaticText" and _named(r, ("选择地址",)) for r in rows):
        return []
    parents = {r["path"].rpartition(".")[0] for r in rows if r.get("role") == "AXRadioButton"}
    if len(parents) != 1:
        return []
    parent, = parents
    choices = []
    current = None
    phone_seen = False
    for r in rows:
        if r["path"].rpartition(".")[0] != parent:
            continue
        role = r.get("role")
        if role == "AXRadioButton":
            current = dict(radio=r, place=_place_label(r), alias=None,
                           selected=r.get("selected") is True or r.get("value") in (True, 1, "1"))
            phone_seen = False
        elif role == "AXButton":
            current = None
        elif role == "AXStaticText" and current is not None:
            label = _place_label(r) or ""
            if (re.search(r"\d[\d\s-]*[＊*•]{2,}[\d\s-]*\d", label) or
                    re.fullmatch(r"(?:\+?86[ -]?)?1[3-9]\d{9}", label)):
                if not phone_seen:
                    choices.append(current)
                phone_seen = True
            elif phone_seen:
                if label and len(label) <= 24 and not PRIVATE.search(label) and not UNSAFE.search(label):
                    current["alias"] = label
                current = None
    return choices


JD_EXPAND = re.compile(r"展开(?:更多|全部|其他|其它|其余|剩余)(?:\d+个?)?(?:收货|配送)?地址")


def _jd_expand_labels(row):
    if row.get("role") not in {"AXButton", "AXLink", "AXStaticText"}:
        return []
    return [s for s in _labels(row) if re.fullmatch(r"展开[^。\n]{0,16}地址", s)
            and not re.search(r"附近|周边", s)]


def _jd_fold_shown(rows, opener_path=None):
    return any(visible(r) and r.get("role") in {"AXButton", "AXLink", "AXStaticText"} and
               any(re.fullmatch(r"收起(?:更多|全部|其他|其它|其余)?(?:配送|收货)?地址", s)
                   or (s == "收起" and r["path"] == opener_path)
                   for s in _labels(r)) for r in rows)


def jd_complete_saved_rows(driver, page=None):
    """Expand an explicitly collapsed picker before resolving aliases or abbreviated locations."""
    page = driver.snapshot() if page is None else page
    before = jd_saved_rows(page)
    if not before:
        raise HandError("destination_picker_unavailable", "京东当前已存地址列表尚未读回。")
    markers = [r for r in page if _jd_expand_labels(r)]
    if not markers or (_jd_fold_shown(page) and not any(visible(r) for r in markers)):
        return before
    if any(not all(JD_EXPAND.fullmatch(s) for s in _jd_expand_labels(r)) for r in markers):
        raise HandError("address_list_unconfirmed", "京东仍有折叠地址，展开入口尚未核实。")
    opener = _control(page, _jd_expand_labels, "address_list_unconfirmed")
    try:
        driver.press(opener)
    except HandError as exc:
        if exc.code != "stale_node":
            raise
        # The nearby panel can finish loading and renumber the saved-list control.
        # The bridge rejects a stale reference before dispatching the click.
        page = driver.snapshot()
        before = jd_saved_rows(page)
        if not before:
            raise
        opener = _control(page, lambda r: any(JD_EXPAND.fullmatch(s) for s in _jd_expand_labels(r)),
                          "address_list_unconfirmed")
        driver.press(opener)
    before_counts = Counter((c["place"], c["alias"]) for c in before)
    before_visible = Counter((c["place"], c["alias"]) for c in before if visible(c["radio"]))

    def expanded(rows):
        choices = jd_saved_rows(rows)
        fold_shown = _jd_fold_shown(rows, opener["path"])
        if any(_jd_expand_labels(r) and (visible(r) or not fold_shown) for r in rows):
            return None
        counts = Counter((c["place"], c["alias"]) for c in choices)
        on_screen = Counter((c["place"], c["alias"]) for c in choices if visible(c["radio"]))
        complete = any(visible(r) and _named(r, ("已显示全部地址", "已展示全部地址", "没有更多地址"))
                       for r in rows)
        if (before_counts - counts or not (len(choices) > len(before)
                or (fold_shown and (on_screen - before_visible or complete)))):
            return None
        return choices

    first = driver.wait(expanded, "address_list_unconfirmed")
    latest = expanded(driver.snapshot())
    if not latest or Counter((c["place"], c["alias"]) for c in latest) != Counter((c["place"], c["alias"]) for c in first):
        raise HandError("address_list_unconfirmed", "展开后的京东地址列表仍在变化。")
    return latest


def jd_matching_address(header, choices):
    """Resolve the reported place against all saved radios, including duplicate places."""
    if not header:
        return None
    name = _place_label(header)
    if not name or any(not c["place"] for c in choices):
        return None
    normalized = "".join(name.split())
    # The home label can omit the delivery instructions after the building name.
    # Require the entire displayed name and a unique saved row across all results.
    matches = [c for c in choices if
               normalized == "".join(c["place"].split()) or
               (len(normalized) >= 2 and "".join(c["place"].split()).endswith(normalized)) or
               (len(normalized) >= 4 and normalized in "".join(c["place"].split()))]
    return matches[0] if len(matches) == 1 else None


def jd_select_saved(driver, choice, choices):
    key = (choice.get("place"), choice.get("alias"))
    if not key[0] or sum((c["place"], c["alias"]) == key for c in choices) != 1:
        raise HandError("destination_unconfirmed", "无法辨认京东地址选项。")
    current_choices = jd_complete_saved_rows(driver)
    if key[1] is not None and sum(c["alias"] == key[1] for c in current_choices) > 1:
        raise HandError("ambiguous_control", "京东当前地址列表有多个相同别名。")
    matching = [c for c in current_choices if (c["place"], c["alias"]) == key]
    if len(matching) != 1 or not visible(matching[0]["radio"]):
        raise HandError("destination_unconfirmed", "京东地址选项变化或暂不可点。")
    # Detect duplicate full places before clicking: even an exact header could
    # not subsequently distinguish the intended saved row.
    fresh = matching[0]
    if jd_matching_address(fresh["radio"], current_choices) is not fresh:
        raise HandError("destination_unconfirmed", "当前选项的地点不能唯一读回。")
    driver.press(fresh["radio"])
    def confirmed(page):
        current = jd_matching_address(jd_address_header(page, current_choices), current_choices)
        return page if current is fresh else None
    driver.wait(confirmed, "destination_unconfirmed")
    page = driver.snapshot()
    if not confirmed(page):
        raise HandError("destination_unconfirmed", "地址切换后未能从京东首页再次核实。")
    return page


def switch_destination(driver, alias, mode="delivery", scope=None):
    alias = _input(alias)
    mode = _mode(mode)
    scope = scope if scope is not None else BasketScope()
    generation = scope.invalidate()
    expected = Destination(alias, mode)
    page = driver.open()
    rows = _visible(page)
    _task_page(rows)
    jd_delivery = getattr(driver, "platform", None) == "jd" and mode == DestinationMode.DELIVERY
    header = jd_address_header(page) if jd_delivery else None
    if not jd_delivery or (not header and not _picker(rows, mode)):
        return _switch_labeled_destination(driver, rows, expected, scope, generation)
    if header:
        driver.press(header)
        page = driver.wait(lambda p: p if jd_saved_rows(p) else None, "destination_picker_unavailable")
    choices = jd_complete_saved_rows(driver, page)
    matches = [c for c in choices if c["alias"] == alias]
    if len(matches) != 1:
        raise HandError("ambiguous_control" if matches else "destination_alias_missing",
                        "京东当前已存地址中没有唯一对应的别名。")
    rows = _visible(jd_select_saved(driver, matches[0], choices))
    scope.read_back(generation, expected, expected)
    result = _destination_result(rows, expected)
    header = jd_address_header(rows, choices)
    if header:
        result["destination_ref"] = jd_place_ref(_place_label(header))
    return result


def _switch_labeled_destination(driver, rows, expected, scope, generation):
    alias, mode = expected.label, expected.mode
    labels = {alias}
    if not _current(rows, mode, labels):
        if not _picker(rows, mode):
            opener = _control(rows, lambda r: _named(r, OPENERS[mode]) or
                              (r["role"] in {"AXButton", "AXLink", "AXPopUpButton"} and
                               any(_field([r], HEADERS[mode]))), "destination_picker_unavailable")
            driver.press(opener)
            rows = driver.wait(lambda page: _visible(page) if _picker(_visible(page), mode) else None,
                               "destination_picker_unavailable")
        choice = _control(rows, lambda r: _alias_row(r, alias), "destination_alias_missing")
        # Some pickers show a tag but their task header echoes only the street/store.
        # Compare it in process and expose only the caller-supplied alias.
        labels.update(_field([choice], ("详细地址", "配送地址", "门店名称", "自提点名称")))
        driver.press(choice)
        rows = driver.wait(lambda page: _visible(page) if _current(_visible(page), mode, labels) else None,
                           "destination_unconfirmed")
    # A second read handles overlays closing, redirects and intervening UI changes.
    rows = _visible(driver.snapshot())
    observed = expected if _current(rows, mode, labels) else None
    scope.read_back(generation, expected, observed)
    return _destination_result(rows, expected)


def _destination_result(rows, expected):
    return dict(alias=expected.label, mode=expected.mode.value, task_page_verified=True,
                checkout_verified=_checkout(rows), store=_store(rows), offers=[],
                shipping_fee=_delivery_fee(rows) if expected.mode == DestinationMode.DELIVERY else None)


def jd_listing_offer(row):
    """A JD search card describes the product, price and purchase conditions together."""
    if (row.get("role") not in {"AXButton", "AXGenericElement"} or not visible(row)
            or any(UNSAFE.search(label) for label in strings(row))):
        return None
    for label in strings(row):
        parts = [p.strip() for p in label.rstrip("。").rsplit("。", 3)]
        if len(parts) not in (3, 4) or not MONEY.fullmatch(parts[-2]):
            continue
        if parts[-1] not in {"到手价", "券后价", "折后价", "预估到手价"}:
            continue
        condition = parts[0] if len(parts) == 4 else None
        quantities = [int(m[1]) for clause in (condition or "").split("。")
                      if (m := re.fullmatch(r"(\d+)件单价约", clause.strip()))]
        description = parts[-3]
        if not description or PRIVATE.search(label):
            continue
        return dict(product_description=description, price=parts[-2], price_label=parts[-1],
                    condition_text=condition, condition_quantity=_one(quantities))
    return None


def _listing_matches(offer, product):
    name = offer["product_description"]
    return name == product or name.split(maxsplit=1)[0] == product


def _menu_title(row):
    if row.get("role") != "AXStaticText":
        return None
    for label in strings(row):
        match = re.match(r"^([^，,。\n]{1,100})[，,]已售[\d.万千亿+]+(?=[，,。\s]|$)", label)
        if match:
            return match[1].strip()
    return None


def _jd_selected_values(row):
    if row.get("role") == "AXButton":
        summary = _one(_field([row], ("已选",)))
        if summary:
            return [s.strip() for s in re.split(r"[,，、]", summary) if s.strip()]
    return []


def _jd_detail(rows, product):
    return (any(r.get("role") == "AXGenericElement" and
                any(s.startswith("\ufffc") and s.lstrip("\ufffc ").strip() == product for s in _labels(r))
                for r in rows)
            and any(r.get("role") == "AXButton" and _named(r, ("商品",)) for r in rows)
            and any(_jd_selected_values(r) for r in rows))


def _jd_detail_price(area):
    offers = set()
    unlabelled = []
    for row in area:
        if row.get("role") != "AXGenericElement":
            continue
        for label in _labels(row):
            match = re.fullmatch(r"(\d+(?:\.\d{1,2})?(?:元起?|起))[，,]\s*(单件到手价)", label)
            if match:
                offers.add(match.groups())
            elif MONEY.fullmatch(label) and label not in unlabelled:
                unlabelled.append(label)
    return _one(offers), unlabelled


def _spec_opener(row):
    return _named(row, SPEC_OPEN) or bool(_jd_selected_values(row))


def _product_row(row, product):
    if (_named(row, (product,)) or _menu_title(row) == product
            or product in _field([row], ("商品名", "商品名称"))):
        return True
    card = jd_listing_offer(row)
    if card and _listing_matches(card, product):
        return True
    return any(s.startswith(product) and re.fullmatch(r"\s*[,，|·]?\s*[¥￥]\s*\d+(?:\.\d{1,2})?",
                                                      s[len(product):]) for s in _labels(row))


def _areas(rows, product):
    # A spec sheet may overlay a results page containing a second copy of the title.
    sheets = [r["path"] for r in rows if r.get("role") in {"AXSheet", "AXDialog", "AXPopover"}]
    for path in sorted(sheets, key=len, reverse=True):
        nested = [r for r in rows if _child(r, path)]
        if any(_product_row(r, product) for r in nested):
            return nested
    for index, row in enumerate(rows):
        if _named(row, ("猜你喜欢", "相关推荐", "看了又看", "推荐商品", "为你推荐")):
            rows = rows[:index]
            break
    if _jd_detail(rows, product):
        return rows
    if any(_menu_title(r) == product for r in rows):
        return []
    if any(_product_row(r, product) for r in rows) and any(_named(r, DETAIL) for r in rows):
        return rows
    return []


def _related_opener(rows, product):
    target = _control(rows, lambda r: _product_row(r, product), "product_title_unavailable")
    if jd_listing_offer(target) or _menu_title(target):
        return target
    # Prefer a picker in the same product card. A spec button from an adjacent
    # product or a distant window ancestor is not a reference to this product.
    path = target["path"].rpartition(".")[0]
    if path and "." in path:
        siblings = [r for r in rows if _child(r, path)]
        if any(_usable(r) and _named(r, SPEC_OPEN) for r in siblings):
            return _control(siblings, lambda r: _named(r, SPEC_OPEN), "spec_picker_unavailable")
    return target


def _option(row, option):
    return _named(row, (option, option + "，已选", "已选，" + option,
                        option + "，已选中", option + "（已选）"))


def _selected(rows, option):
    for row in rows:
        if not _option(row, option):
            continue
        if row.get("selected") is True or row.get("checked") is True:
            return True
        if row.get("role") in {"AXRadioButton", "AXCheckBox"} and row.get("value") in (1, "1", True):
            return True
        if any(s in {"已选", "已选中", option + "，已选", "已选，" + option, option + "，已选中",
                     option + "（已选）"} for s in _labels(row)):
            return True
    for value in _field(rows, ("已选择", "已选规格", "已选")):
        if option == value or option in re.split(r"[,，、/；;\s]+", value):
            return True
    return False


def _select_options(driver, rows, product, options):
    _task_page(rows)
    area = _areas(rows, product)
    listing_offer = None
    menu = {}
    if not area:
        opener = _related_opener(rows, product)
        if _menu_title(opener) == product:
            menu = dict(mode=_fulfillment(rows), store=_store(rows))
        listing_offer = jd_listing_offer(opener)
        if listing_offer:
            product = listing_offer["product_description"].split(maxsplit=1)[0]
        driver.press(opener)
        if listing_offer:
            previous_menu_title = None
            def detail_or_menu(page):
                nonlocal previous_menu_title
                page = _visible(page)
                if _areas(page, product):
                    return page
                titles = [r for r in page if _menu_title(r) == product]
                if len(titles) == 1:
                    title = titles[0]
                    position = (title["path"], tuple(title.get("box", ())))
                    settled = not title.get("box") or position == previous_menu_title
                    previous_menu_title = position
                    return page if settled else None
                return None
            page = driver.wait(detail_or_menu, "product_detail_unconfirmed", seconds=18)
            if not _areas(page, product):
                title = _control(page, lambda r: _menu_title(r) == product, "product_title_unavailable")
                menu = dict(mode=_fulfillment(page), store=_store(page))
                driver.press(title)
        area = driver.wait(lambda p: _areas(_visible(p), product), "product_detail_unconfirmed", seconds=18)
    if options and not all(any(_usable(r) and _option(r, o) for r in area) or _selected(area, o)
                           for o in options) and any(_spec_opener(r) for r in area):
        driver.press(_control(area, _spec_opener, "spec_picker_unavailable"))
        area = driver.wait(lambda p: _option_area(p, product, options[0]), "spec_picker_unavailable")
    for option in options:
        if _selected(area, option):
            continue
        choice = _control(area, lambda r: _option(r, option), "spec_option_unavailable")
        driver.press(choice)
        area = driver.wait(lambda p: _confirmed_area(p, product, option), "spec_unconfirmed")
    rows = _visible(driver.snapshot())
    area = _areas(rows, product)
    if not area or not all(_selected(area, o) for o in options):
        raise HandError("spec_unconfirmed", "商品及全部规格未能在同一页面读回。")
    return rows, area, product, listing_offer, menu


def select_options(driver, product, options):
    """Open the identified item's detail/sheet, select options, and verify them together."""
    product = _input(product)
    options = list(dict.fromkeys(_input(s) for s in options))
    _, area, _, _, _ = _select_options(driver, _visible(driver.open()), product, options)
    return area


def _option_area(rows, product, option):
    area = _areas(_visible(rows), product)
    return area if any(_option(r, option) for r in area) else None


def _confirmed_area(rows, product, option):
    area = _areas(_visible(rows), product)
    return area if _selected(area, option) else None


def _displayed_price(area, product):
    priced = {s for s in _field(area, PRICE) if MONEY.fullmatch(s)}
    if priced:
        return _one(priced)
    # A single explicit currency on the title node is item-bound. Unqualified
    # prices elsewhere may refer to packaging, an offer threshold or another item.
    prices = []
    for row in area:
        if not _product_row(row, product):
            continue
        for label in _labels(row):
            if MONEY.fullmatch(label):
                prices.append(label)
            elif label.startswith(product):
                amount = label[len(product):].lstrip(" ,，|·")
                if MONEY.fullmatch(amount):
                    prices.append(amount)
    return _one(prices)


def preview(driver, product, options=(), quantity=1, destination=None, mode="delivery", scope=None):
    product = _input(product)
    options = list(dict.fromkeys(_input(s) for s in options))
    if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity < 1:
        raise HandError("invalid_quantity", "预览数量须为正整数。")
    mode = _mode(mode)
    scope = scope if scope is not None else BasketScope()
    generation = scope.generation
    expected = Destination(_input(destination), mode) if destination else scope.destination
    rows, area, product, listing_offer, menu = _select_options(driver, _visible(driver.open()), product, options)
    if expected is not None:
        if not _current(rows, expected.mode, {expected.label}):
            if generation == scope.generation:
                scope.invalidate()
            raise HandError("destination_unconfirmed", "报价页无法核实当前目的地。")
        scope.read_back(generation, expected, expected)
    amount = _displayed_price(area, product)
    price_label = None
    other_prices = []
    if _jd_detail(area, product):
        detail_offer, other_prices = _jd_detail_price(area)
        if detail_offer:
            amount, price_label = detail_offer
    stock = _one(s for s in _field(area, ("商品库存", "库存", "库存状态"))
                 if re.fullmatch(r"(?:有货|无货|缺货|售罄|已售罄|充足|紧张|\d+\s*(?:件|份|杯)?)", s))
    observed_qty = _one(int(s) for s in _field(area, ("数量", "商品数量", "购买数量")) if s.isdecimal())
    selected_values = _one(tuple(values) for r in area if (values := _jd_selected_values(r)))
    if selected_values and re.fullmatch(r"[1-9]\d*件", selected_values[-1]):
        observed_qty = int(selected_values[-1][:-1])
        selected_values = selected_values[:-1]
    offer = Offer(product, amount, stock) if amount else None
    if expected is not None:
        scope.replace_offers(generation, expected, [offer] if offer else [])
    detail_mode = expected.mode.value if expected else _fulfillment(rows)
    detail_store = _store(area)
    reported_mode = detail_mode or menu.get("mode")
    store = detail_store or menu.get("store")
    return dict(product=product, listing_offer=listing_offer, options=options, selected_options=selected_values,
                requested_quantity=quantity, observed_quantity=observed_qty,
                quantity_verified=observed_qty == quantity, displayed_price=amount, price_label=price_label,
                other_displayed_prices=other_prices, stock=stock,
                mode=reported_mode, mode_source="detail" if detail_mode else "menu" if reported_mode else None,
                store=store, store_source="detail" if detail_store else "menu" if store else None,
                shipping_fee=_delivery_fee(area) if reported_mode == "delivery" else None,
                destination_verified=bool(expected), checkout_verified=bool(expected) and _checkout(rows),
                destination_alias=expected.label if expected else None,
                observed_at=datetime.now(timezone.utc).isoformat())
