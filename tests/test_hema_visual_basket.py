"""Redacted cross-layer tests; no apps, accounts or Mac helper are touched."""
import tempfile
import unittest
from pathlib import Path

from model import HandError
from purchase import Purchase
from purchase_ax import PurchaseAX
from test_hema_final_flow import APPLE, TOAST, BasketDriver, inline_page
from test_hema_confirm import line


class VisualCart(BasketDriver):
    supports_hema_visual_cart = True

    def __init__(self):
        super().__init__()
        self.goods = [dict(APPLE), dict(TOAST), line("旧商品 300g", "300g", "盒", 1990)]
        self.selected.clear()
        self.events = []
        self.bad_old = self.stale = True
        self.blocked = False
        self.unavailable = self.broken = self.same_price_replacement = None

    def snapshot(self):
        rows = super().snapshot()
        if self.page is None:
            if self.bad_old:
                # Unrelated AX row has both a missing quantity and an embedded recommendation.
                rows = [r for r in rows if r["path"] != "w.page.shop.row2.qty"]
                at = next(i for i,r in enumerate(rows) if r["path"] == "w.page.shop.row2.plus")
                label = dict(rows[at], path="w.page.shop.row2.replacement", title=APPLE["product"])
                rows.insert(at, label)
            if self.stale:
                next(r for r in rows if r["path"] == "w.page.shop.row0.check")["title"]="商品选中按钮,已选中"
        return rows

    open = snapshot

    def call(self, op, **kw):
        if op.startswith("hema_visual_cart_"):
            self.assert_visual_fields(kw)
            i = next(i for i,l in enumerate(self.goods) if l["product"] == kw["expected_product"])
            data = self.goods[i]
            selecting = op == "hema_visual_cart_toggle"
            was_selected = i in self.selected
            self.events.append((op, i, kw["expected_footer_cents"]))
            if self.broken == "denied" or (self.broken == "late_denied" and selecting):
                raise HandError("visual_cart_screen_permission", "no screen access")
            if self.unavailable == i:
                raise HandError("visual_cart_not_available", "预计今日 20:00 可售")
            if self.broken == "ambiguous" and not selecting:
                raise HandError("visual_cart_row_unconfirmed", "ambiguous")
            assert kw["expected_quantity"] == data["quantity"]
            assert kw["expected_specs"] == data["specs"]
            assert kw["expected_unit_price_cents"] == data["unit_price_cents"]
            assert kw["expected_sales_unit"] == data["sales_unit"]
            if selecting:
                assert not was_selected
                if self.broken == "wrong_sum":
                    self.selected.add(2)
                else:
                    self.selected.add(i)
                if self.broken == "lost":
                    raise HandError("native_io_error", "receipt lost")
            return dict(matched=True, selected=was_selected, dispatched=selecting and self.broken!="no_receipt",
                        quantity=7 if self.broken == "bad_quantity" else data["quantity"],
                        unit_price_cents=data["unit_price_cents"], sales_unit=data["sales_unit"],
                        footer_cents=self.total)
        if kw.get("action") == "hema_cart_all":
            self.events.append(("global", self.total))
            return super().call(op, **kw)
        if kw.get("action") == "hema_cart_quantity":
            i = int(kw["cart_row_path"].split("row")[-1])
            assert kw["expected_product"] == self.goods[i]["product"]
            assert kw["expected_quantity"] == self.goods[i]["quantity"]
            self.events.append(("quantity", i, kw["step"]))
            self.goods[i]["quantity"] += kw["step"]
            return
        if kw.get("action") == "checkout":
            assert self.total == kw["expected_footer_cents"]
            assert any(r["path"].endswith(".check") for r in kw["proof"])
            assert any(g["path"] == "w.page.shop" and "w.page.shop.row2" in g["child_paths"]
                       for g in kw["material_groups"])
            self.events.append(("checkout", self.total))
            self.page = inline_page(self.same_price_replacement or APPLE).home
            return
        # Valid only for a driver explicitly denied permission before mutation.
        assert self.broken == "denied"
        return super().call(op, **kw)

    def assert_visual_fields(self, kw):
        assert set(kw) == {"purchase","expected_specs","expected_product","expected_quantity",
                           "expected_sales_unit","expected_unit_price_cents","expected_footer_cents"}
        assert kw["purchase"] is True and kw["expected_footer_cents"] == self.total

    def wait(self, observe, code, **kw):
        for _ in range(3):
            if result := observe(self.snapshot()):
                return result
        raise HandError(code, code)


READ, TOGGLE = "hema_visual_cart_row", "hema_visual_cart_toggle"


class VisualBasketTests(unittest.TestCase):
    def test_zero_ignores_bad_unrelated_row_and_never_reenters(self):
        d = VisualCart()
        with tempfile.TemporaryDirectory() as directory, Purchase(PurchaseAX(d), Path(directory)/"db") as p:
            quote = p.checkout("demo", [APPLE], "公司", "as_shown", use_current=True)["quote"]
        self.assertEqual((quote["goods_cents"],quote["total_cents"]), (990,1690))
        self.assertEqual(d.events, [(READ,0,0),(TOGGLE,0,0),("checkout",990)])
        self.assertFalse(d.actions)

    def test_entire_intent_preflight_before_any_reset_selection_or_quantity(self):
        for initial in (set(), {2}):
            for bad in (0, 1):
                d = VisualCart()
                d.selected, d.unavailable = initial.copy(), bad
                with self.subTest(initial=initial,bad=bad), self.assertRaises(HandError) as e:
                    PurchaseAX(d)._choose_items([dict(APPLE,quantity=2),TOAST])
                self.assertEqual((e.exception.code,str(e.exception)), ("visual_cart_not_available","预计今日 20:00 可售"))
                self.assertEqual(d.selected, initial)
                self.assertEqual([op for op,*_ in d.events], [READ]*(bad+1))
                self.assertEqual(d.actions, [])

    def test_normalizes_positive_cart_then_changes_exact_requested_quantity(self):
        d = VisualCart()
        d.selected = {2}
        PurchaseAX(d)._choose_items([dict(APPLE, quantity=2),TOAST])
        self.assertEqual(d.events, [(READ,0,1990),(READ,1,1990),("global",1990),("global",3630),
                                    ("quantity",0,1),(TOGGLE,0,0),(TOGGLE,1,1980),("checkout",2630)])
        self.assertEqual([l["quantity"] for l in d.goods], [2,1,1])

    def test_positive_partial_cart_may_label_select_all_unchecked(self):
        class Partial(VisualCart):
            def snapshot(self):
                rows = super().snapshot()
                if self.page is None and 0 < len(self.selected) < len(self.goods):
                    next(r for r in rows if r["path"] == "w.page.all")["title"] = "全选按钮,未选中"
                return rows
            open = snapshot

        d = Partial()
        d.selected = {2}
        PurchaseAX(d)._choose_items([APPLE])
        self.assertEqual(d.events, [(READ,0,1990),("global",1990),("global",3630),
                                    (TOGGLE,0,0),("checkout",990)])

    def test_preselected_physical_target_needs_no_second_click(self):
        d = VisualCart()
        d.selected = {0}
        PurchaseAX(d)._choose_items([APPLE])
        self.assertEqual(d.events, [(READ,0,990),("checkout",990)])

    def test_semantic_error_or_unknown_dispatch_must_not_use_ax_or_retry(self):
        for issue in ("ambiguous","bad_quantity","lost","no_receipt","wrong_sum","late_denied"):
            d = VisualCart()
            d.broken = issue
            with self.subTest(issue=issue), self.assertRaises(HandError):
                PurchaseAX(d)._choose_items([APPLE])
            self.assertEqual(d.events, [(READ,0,0)] + ([] if issue in ("ambiguous","bad_quantity") else [(TOGGLE,0,0)]))
            self.assertEqual(d.actions, [])

    def test_preflight_denied_keeps_prior_ax_flow(self):
        d = VisualCart()
        d.bad_old = d.stale = False
        d.broken = "denied"
        PurchaseAX(d)._choose_items([APPLE])
        self.assertEqual(d.events, [(READ,0,0),("checkout",990)])
        self.assertEqual(d.actions, [("hema_cart_toggle","w.page.shop.row0.check")])

    def test_equal_price_wrong_confirmation_is_not_a_matching_preview(self):
        d = VisualCart()
        d.same_price_replacement = line("演示替代葡萄 250g", "250g", "袋", 990)
        with tempfile.TemporaryDirectory() as directory, Purchase(PurchaseAX(d), Path(directory)/"db") as p:
            with self.assertRaises(HandError):
                p.checkout("other-demo", [APPLE], "公司", "as_shown", use_current=True)
        self.assertEqual(d.events, [(READ,0,0),(TOGGLE,0,0),("checkout",990)])


if __name__ == "__main__":
    unittest.main()
