"""Choose a bounded Hema 8.13 basket; its per-row AX checked captions can be stale."""
from __future__ import annotations

import re
from collections import Counter
from decimal import Decimal

from model import HandError
from native import strings, visible

NOT_MOUNTED = {"quantity_unconfirmed", "price_unconfirmed", "cart_incomplete", "product_unconfirmed", "cart_item_unconfirmed"}
NO_VISUAL = {"visual_cart_screen_permission", "visual_cart_screen_unsupported"}


def fail(code):
    raise HandError(code, {
        "cart_changed": "核对期间购物车行、数量或报价已变化。",
        "cart_mismatch": "购物车未唯一读到本单商品、规格、销售单位和单价。",
        "cart_selection_unconfirmed": "购物车选择与原生合计未能对应，本次不进入结算。",
        "cart_selection_mismatch": "勾选后页脚稳定显示另一金额，与本单商品不符，已停在购物车。",
    }.get(code, "无法从盒马购物车确认所选商品。"))


def footer_state(footer):
    from purchase_ax import words

    def field(row, regex):
        values = {m[1] for s in words(row) if (m := re.fullmatch(regex, s))}
        if len(values) != 1:
            fail("cart_selection_unconfirmed")
        return values.pop()
    total = int(100 * Decimal(field(footer[1], r"合计\s*[:：]\s*[￥¥]\s*(\d+(?:\.\d{1,2})?)")))
    return total, field(footer[0], r"全选按钮[,，]\s*(未选中|已选中|部分选中)")


def wanted_rows(rows, footer, wanted):
    """Project only independent cart rows. Keep the original child sets for dispatch proof."""
    from purchase_ax import _HEMA_CART_PRICE, hema_cart_end, hema_flat_items, words

    titles = {w["product"] for w in wanted}
    headers, paths, priced = [], set(), set()
    for row in rows:
        if row is footer[0] or hema_cart_end(row):
            break
        path = row["path"].rpartition(".")[0]
        labels = words(row)
        if any(re.search(r"店铺.*按钮[,，]\s*(?:已选中|未选中)", s) for s in labels):
            headers.append(row)
        if any(_HEMA_CART_PRICE.fullmatch(s) for s in labels):
            priced.add(path)
        # The replacement offer in an unavailable row follows its original name/price.
        # Never turn its second title into an independent line.
        if path not in priced and any(s.lstrip("\ufffc ").strip() in titles for s in labels):
            paths.add(path)
    head_paths = {h["path"] for h in headers}
    projected = [r for r in rows if r["path"] in head_paths or r in footer or
                 r["path"].rpartition(".")[0] in paths or hema_cart_end(r)]
    parsed, proof, groups = hema_flat_items(projected, footer)
    for g in groups:
        g["child_paths"] = [r["path"] for r in rows if r["path"].rpartition(".")[0] == g["path"]]
    return parsed, proof, groups


class Basket:
    def __init__(self, ax, current, *, reset_only=False, wanted_only=None):
        from purchase_ax import hema_cart_footer, hema_flat_items

        self.root, rows, headings = current
        self.footer = hema_cart_footer(rows)
        self.reset_only = reset_only
        if len(self.footer) != 3:
            fail("cart_changed")
        if reset_only:
            if not any(visible(r) and "管理" in strings(r) and
                    r["path"].rpartition(".")[0] == self.footer[0]["path"].rpartition(".")[0] for r in rows):
                fail("cart_selection_unconfirmed")
            parsed, evidence, self.groups = hema_flat_items(rows, self.footer, for_global_reset=True)
        elif wanted_only is not None:
            parsed, evidence, self.groups = wanted_rows(rows, self.footer, wanted_only)
        else:
            _, parsed, evidence, self.groups = ax._cart_data(current)
        self.proof = headings + evidence
        if not parsed:
            fail("cart_changed")
        parent = self.footer[0]["path"].rpartition(".")[0]
        self.backs = [r for r in rows if r["role"] == "AXButton" and visible(r) and
                      r["path"].rpartition(".")[0] == parent and "返回" in strings(r)]
        self.total, self.all_state = footer_state(self.footer)
        self.rows = {t["cart_row_path"]: (line, t) for line, t in parsed}
        if len(self.rows) != len(parsed) or any(line["unit_price_cents"] <= 0 for line, _ in parsed):
            fail("cart_selection_unconfirmed")
        # Hema moves checked products to new AX paths. Compare the whole multiset
        # of row facts (including duplicate old rows), never cross-snapshot paths.
        self.row_facts = {p: (l["product"], tuple(sorted(l["specs"])), l["item_id"], l["sku_id"],
                             t["sales_unit"], l["unit_price_cents"], l["quantity"]) for p, (l, t) in self.rows.items()}
        self.facts = Counter(self.row_facts.values())
        self.maximum = sum(l["quantity"] * l["unit_price_cents"] for l, _ in self.rows.values())

    def targets(self, wanted):
        from purchase_ax import same_line

        paths = {}
        for w in wanted:
            matches = [p for p, (l, t) in self.rows.items()
                       if same_line(dict(w, quantity=l["quantity"]), l) and
                       (not w.get("sales_unit") or t["sales_unit"] == w["sales_unit"])]
            if not w.get("specs") or len(matches) != 1 or matches[0] in paths:
                fail("cart_mismatch")
            paths[matches[0]] = w
        if not paths:
            fail("cart_mismatch")
        return paths

    def fields(self, path):
        line, toggle = self.rows[path]
        return dict(cart_row_path=path, expected_product=line["product"], expected_quantity=line["quantity"],
                    expected_unit_price_cents=line["unit_price_cents"], expected_sales_unit=toggle["sales_unit"])


def choose(ax, current, wanted):
    from purchase_ax import hema_cart_footer

    refreshed = False
    recovering_initial = False

    def visual_request(w, quantity, unit, total):
        return dict(expected_product=w["product"], expected_specs=list(w["specs"]), expected_quantity=quantity,
                    expected_sales_unit=unit, expected_unit_price_cents=w["unit_price_cents"], expected_footer_cents=total)

    def visual_call(op, req):
        toggle = op == "hema_visual_cart_toggle"
        ans = ax.driver.call(op, purchase=True, **req)
        if (not isinstance(ans, dict) or ans.get("matched") is not True or type(ans.get("selected")) is not bool
                or (toggle and ans["selected"]) or ans.get("dispatched") is not toggle
                or type(ans.get("quantity")) is not int or ans["quantity"] != req["expected_quantity"]
                or type(ans.get("footer_cents")) is not int or ans["footer_cents"] != req["expected_footer_cents"]
                or type(ans.get("unit_price_cents")) is not int or ans["unit_price_cents"] != req["expected_unit_price_cents"]
                or ans.get("sales_unit") != req["expected_sales_unit"]):
            fail("cart_selection_unconfirmed")
        return ans["selected"]

    def preflight():
        """Check every wanted item's physical availability even before a positive cart is reset."""
        if not getattr(ax.driver, "supports_hema_visual_cart", False):
            return None, []
        footer = hema_cart_footer(current[1])
        if not footer or not wanted:
            fail("cart_selection_unconfirmed")
        total, all_state = footer_state(footer)
        try:
            scoped = Basket(ax, current, wanted_only=wanted)
            targets = scoped.targets(wanted)
            requests = [visual_request(w, scoped.rows[p][0]["quantity"], scoped.rows[p][1]["sales_unit"], total)
                        for p, w in targets.items()]
            parse_error = None
        except HandError as e:
            # Actual stock notices can be attached to the wrong AX row. Let the screen
            # establish availability before reporting an AX-only parse failure.
            if not all(w.get("sales_unit") for w in wanted):
                raise
            parse_error = e
            requests = [visual_request(w, w["quantity"], w["sales_unit"], total) for w in wanted]
        checked = []
        for req in requests:
            try:
                checked.append(visual_call("hema_visual_cart_row", req))
            except HandError as e:
                if not checked and e.code in NO_VISUAL:
                    return None, []  # Read-only op, no events issued, legacy path remains available.
                raise
        if parse_error is not None:
            raise parse_error
        # Hema can label Select All "unchecked" for a positive partial selection.
        if total == 0 and (any(checked) or all_state != "未选中"):
            fail("cart_selection_unconfirmed")
        return scoped, checked

    def press(action, ref, path=None, **kw):
        if b.reset_only and action != "hema_cart_all":
            fail("cart_selection_unconfirmed")
        req = ax._action_request(action, b.root, ref, b.proof, b.groups)
        req.update(expected_footer_cents=b.total, **kw)
        if path is not None:
            req.update(b.fields(path))
        ax.driver.call("purchase_press", **req)

    def read(page):
        from purchase_ax import hema_cart_footer
        try:
            current = ax._page("cart", page)
        except HandError as e:
            if e.code == "cart_page_required":
                return None  # During a rerender there may be only a window.
            raise
        if not hema_cart_footer(current[1]):
            return None  # Title/rows can appear before the native footer.
        try:
            return Basket(ax, current, reset_only=recovering_initial, wanted_only=wanted if visual else None)
        except HandError as e:
            if e.code in NOT_MOUNTED:
                return None  # A short read-only poll; no action/target can use an incomplete row.
            raise

    first, visually_checked = preflight()
    visual = first is not None
    try:
        b = first or Basket(ax, current)
        initial_targets = b.targets(wanted)
    except HandError as e:
        if e.code not in NOT_MOUNTED | {"cart_mismatch"}:
            raise
        latest = None
        def initial_page(page):
            nonlocal latest
            latest = page
            ready = read(page)
            if ready is None:
                return None
            try:
                return ready, ready.targets(wanted)
            except HandError as missing:
                if missing.code != "cart_mismatch":
                    raise
        try:
            b, initial_targets = ax.driver.wait(initial_page, "initial_cart_loading", seconds=4)
        except HandError as timeout:
            if timeout.code != "initial_cart_loading" or latest is None:
                raise
            latest = ax._page("cart", latest)
            try:
                b = Basket(ax, latest)
            except HandError as incomplete:
                if incomplete.code != "cart_item_unconfirmed":
                    raise
                # Read independent wanted rows strictly. Only a separate, not-yet-
                # available row with conflicting selection may be quarantined here.
                b = Basket(ax, latest, reset_only=True)
                recovering_initial = True
            initial_targets = b.targets(wanted)  # A replacement inside the quarantined row cannot match.

    def expect(predicate, code="cart_selection_unconfirmed", changes=None, seconds=7, expected_total=None, allow_more=False):
        expect_facts = b.facts.copy()
        conflicting_total = None
        if changes:
            old_row, quantity = changes
            expect_facts[old_row] -= 1
            if not expect_facts[old_row]:
                del expect_facts[old_row]
            expect_facts[old_row[:-1] + (quantity,)] += 1
        def check(page):
            nonlocal conflicting_total, b
            nb = read(page)
            if nb is None:
                conflicting_total = None
                return None
            if changes and nb.facts == b.facts:
                return None  # Original quantity still on screen.
            if nb.facts != expect_facts and not (allow_more and not (expect_facts - nb.facts)):
                fail("cart_changed")
            if expected_total is not None and nb.total not in {b.total, expected_total}:
                if conflicting_total == nb.total:
                    b = nb  # Recovery may use this *current* global footer, never the old row.
                    fail("cart_selection_mismatch")  # Two consecutive complete, otherwise unchanged snapshots.
                conflicting_total = nb.total
                return None
            conflicting_total = None
            return nb if predicate(nb) else None
        return ax.driver.wait(check, code, seconds=seconds)

    def row_control(state, path, key):
        t = state.rows[path][1]
        return t[key] if key else t

    def reveal(w, key=None):
        nonlocal b
        # Item centers underneath a fixed footer cannot be clicked. Scroll only via
        # the native row-bound helper, then read the *current* control and hit again.
        for step in range(7):
            path = next(iter(b.targets([w])))
            ref = row_control(b, path, key)
            if visible(ref):
                return path, ref
            total = b.total
            try:
                ax.driver.call("hema_cart_scroll", scope_path=b.root["path"], ref=ref, direction="reveal",
                               wheel=step > 0, expected_footer_cents=total, **b.fields(path))
            except HandError as e:
                if step or e.code != "scroll_unavailable":
                    raise
            def exposed(nb):
                if nb.total != total:
                    fail("cart_changed")
                return visible(row_control(nb, next(iter(nb.targets([w]))), key))
            try:
                b = expect(exposed, code="row_not_visible", seconds=1)
                page_path = next(iter(b.targets([w])))
                return page_path, row_control(b, page_path, key)
            except HandError as e:
                if e.code != "row_not_visible":
                    raise
                nb = expect(lambda s: True)
                if nb.total != total:
                    fail("cart_changed")
                b = nb
        fail("cart_selection_unconfirmed")

    def full(s): return s.all_state == "已选中" and s.total == s.maximum
    def empty(s): return s.all_state == "未选中" and s.total == 0
    def stale_zero(s): return empty(s) and any(l["selected"] for l,_ in s.rows.values())

    def reset_selection(allow_more=False):
        nonlocal b
        # A positive, explicitly all-selected *global* footer authorizes only
        # unchecking everything. A partial AX list cannot establish the full sum.
        def all_checked(s): return s.all_state == "已选中" and s.total > 0
        if not all_checked(b) and not empty(b):
            press("hema_cart_all", b.footer[0])
            b = expect(lambda s: all_checked(s) or empty(s), allow_more=allow_more)
        if all_checked(b):
            press("hema_cart_all", b.footer[0])
            b = expect(empty, allow_more=allow_more)

    def refresh_zero(allow_more=False):
        # A stale *AX element* may activate a different row even through AXPress.
        # Reload the list at most once, and only from a verified empty selection.
        from purchase_ax import guard, hema_cart_footer, hema_continue_browsing, hema_detail_cart_badge, hema_results_cart_badge
        nonlocal b, refreshed, recovering_initial
        if refreshed or not empty(b) or len(b.backs) != 1:
            fail("cart_selection_mismatch")
        refreshed = True
        ax.driver.press(b.backs[0])
        def verified_toolbar(rows):
            guard(rows)
            if hema_cart_footer(rows) or hema_continue_browsing(rows):
                return None
            detail = hema_detail_cart_badge(rows)
            results = hema_results_cart_badge(rows)
            if detail and results:
                fail("cart_navigation_unconfirmed")
            return detail or results
        nav = ax.driver.wait(verified_toolbar, "cart_navigation_unconfirmed")
        ax.driver.press(nav)
        recovering_initial = False  # Never reuse the quarantined read after restarting the list.
        b = expect(lambda s: True, code="cart_navigation_unconfirmed", allow_more=allow_more)
        if not empty(b) or stale_zero(b):
            fail("cart_selection_mismatch")
        b.targets(wanted)

    def preview():
        press("checkout", b.footer[-1])
        return ax._wait_page("checkout")  # Full identity/charges must still pass on the confirmation page.

    desired_total = sum(w["quantity"] * w["unit_price_cents"] for w in wanted)
    if recovering_initial:
        reset_selection(allow_more=True)
        refresh_zero(allow_more=True)
        initial_targets = b.targets(wanted)
    everything_wanted = len(wanted) == len(b.rows)
    explicit = {p for p,(l,_) in b.rows.items() if l["selected"]}
    explicit_sum = sum(b.rows[p][0]["unit_price_cents"] * b.rows[p][0]["quantity"] for p in explicit)
    partial = b.total > b.maximum or (b.all_state == "已选中" and b.total != b.maximum)
    inconsistent = partial or explicit_sum != b.total
    if visual:
        if (all(visually_checked) and b.total == desired_total and
                all(b.rows[p][0]["quantity"] == w["quantity"] for p,w in initial_targets.items())):
            return preview()
        reset_selection()
    elif (not inconsistent and explicit == set(initial_targets) and b.total == desired_total and
            all(b.rows[p][0]["quantity"] == w["quantity"] for p,w in initial_targets.items()) and
            (full(b) if everything_wanted else b.all_state != "已选中")):
        return preview()
    elif inconsistent or not everything_wanted or not full(b):
        reset_selection(allow_more=partial)
        if inconsistent or stale_zero(b):
            refresh_zero(allow_more=partial)
            everything_wanted = len(wanted) == len(b.rows)

    # Only the uniquely identified wanted rows may have their quantity changed.
    for w in wanted:
        while True:
            p = next(iter(b.targets([w])))
            old = b.rows[p][0]["quantity"]
            if old == w["quantity"]:
                break
            step = 1 if old < w["quantity"] else -1
            p, btn = reveal(w, "quantity_plus" if step > 0 else "quantity_minus")
            old_row = b.row_facts[p]
            press("hema_cart_quantity", btn, p, step=step)
            b = expect(lambda s: True, code="quantity_unconfirmed", changes=(old_row, old + step))

    if visual:
        if not empty(b):
            fail("cart_selection_unconfirmed")
        for w in wanted:
            p = next(iter(b.targets([w])))
            line, toggle = b.rows[p]
            if w["quantity"] != line["quantity"]:
                fail("cart_changed")
            subtotal = b.total + w["quantity"] * w["unit_price_cents"]
            req = visual_request(w, line["quantity"], toggle["sales_unit"], b.total)
            # The native op captures and rebinds this unchecked row immediately before posting.
            # An ambiguous result or missing receipt ends this invocation, never an AX retry.
            visual_call("hema_visual_cart_toggle", req)
            b = expect(lambda s: s.total == subtotal, expected_total=subtotal)
        if b.total != desired_total:
            fail("cart_selection_unconfirmed")
        return preview()

    # Whole-cart checkboxes are safe to normalize: at most two presses, both
    # bound to the same *global* footer. No goods/quantities are added or removed.
    # A non-zero equal-priced old line cannot masquerade as our target.
    if not (everything_wanted and full(b)):
        while True:
            reset_selection()
            if stale_zero(b):
                refresh_zero()
            subtotal = 0
            try:
                for w in wanted:
                    p, ref = reveal(w)
                    subtotal += w["quantity"] * w["unit_price_cents"]
                    press("hema_cart_toggle", ref, p)
                    b = expect(lambda s: s.total == subtotal, expected_total=subtotal)
                break
            except HandError as e:
                if e.code != "cart_selection_mismatch" or refreshed:
                    raise
                reset_selection()  # Never press the mis-mapped row again.
                refresh_zero()
    if b.total != desired_total:
        fail("cart_selection_unconfirmed")
    return preview()
