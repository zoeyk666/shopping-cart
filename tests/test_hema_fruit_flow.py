"""Offline AX fragments for a fixed fruit bag, its alternate sheet and its receipt."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from model import HandError, NotDispatched
from purchase import Purchase
from purchase_ax import PurchaseAX, fixed_pack, hema_add_sheet
from test_purchase_ax import Driver, hema_flat_cart, node


APPLE = "国产富士苹果4粒装 约680g"
OTHER = APPLE.replace("4粒装", "2粒装")
LINE = dict(product=APPLE, item_id=None, sku_id=None, specs=["4粒装", "约680g"],
            sales_unit="袋", unit_price_cents=990, quantity=1)


def detail(unit="袋", price="9.90"):
    return [node("w","AXWindow"), node("w.share","AXButton","分享"),
            node("w.main.name.0","AXGenericElement",APPLE),
            node("w.main.price.0","AXGenericElement",f"价格{price}元，每{unit}"),
            node("w.footer.add","AXButton","加入购物车"), node("w.top.cart","AXButton","1购物车")]


def results():
    rows = [node("w","AXWindow"), node("w.sort","AXButton","销量"),
            node("w.head.query","AXTextField",desc="富士苹果"), node("w.head.cart","AXButton","购物车，2")]
    for n,t in enumerate((OTHER, APPLE)):
        rows.extend([node(f"w.list.{n}.title","AXGenericElement","\ufffc " + t),
                     node(f"w.list.{n}.price","AXStaticText","¥9.9每袋")])
    return rows


def layer():
    return [node("w","AXWindow"), node("w.layer","AXGroup"), node("w.layer.title","AXStaticText","推荐搭配"),
            node("w.layer.next","AXButton","去购物车结算"), node("w.layer.stay","AXButton","再逛逛")]


def sheet(selection="4粒装 约680g"):
    return [node("w","AXWindow"), node("w.sheet","AXGroup"), node("w.sheet.title","AXStaticText",APPLE),
            node("w.sheet.price","AXStaticText","9.9元每袋"), node("w.sheet.sel","AXStaticText","已选："+selection+"，1袋"),
            node("w.sheet.minus","AXButton","减少数量"), node("w.sheet.plus","AXButton","增加数量"),
            node("w.sheet.add","AXButton","加入购物车")]


class FruitDriver(Driver):
    def __init__(self, post):
        super().__init__(detail())
        self.post = post
        self.press_routes["w.layer.stay"] = results()

    def commit_hema_detail_add(self, request, reserve):
        assert request["product"] == APPLE
        assert APPLE in [r.get("title") for r in request["proof"]]
        reserve()
        self.actions.append(("detail_add", request["ref"]["path"]))
        self.page = self.post

    def commit_hema_add(self, request, grant):
        grant()
        self.actions.append(("sheet_add", request["ref"]["path"]))
        self.page = layer()


class HemaFruitFlow(unittest.TestCase):
    def test_pick_exact_four_piece_card_before_direct_add(self):
        driver = FruitDriver(layer())
        driver.page = start = [node("w","AXWindow"),node("w.unknown","AXStaticText","返回后继续选购")]
        driver.press_routes["w.list.1.title"] = detail()
        def search(d, query, *, page):
            self.assertIs(d, driver)
            self.assertIs(page, start)
            self.assertEqual(query, "富士苹果")
            driver.page = results()
        with patch("hema.search", search):
            marks = PurchaseAX(driver).add(dict(LINE, search_query="富士苹果"),
                                           lambda: driver.actions.append(("reserve", 1)))
        self.assertEqual(driver.actions, [("press","w.list.1.title"), ("reserve",1), ("detail_add","w.footer.add"),
                                          ("press","w.layer.stay")])
        self.assertEqual(marks, dict(before_count=1, after_count=2))

    def test_sheet_is_a_different_verified_button_in_the_same_reservation(self):
        driver = FruitDriver(sheet())
        PurchaseAX(driver).add(LINE, lambda: driver.actions.append(("reserve", 1)))
        self.assertEqual(driver.actions, [("reserve",1), ("detail_add","w.footer.add"),
                                          ("sheet_add","w.sheet.add"), ("press","w.layer.stay")])
        for wrong in ("约680g", "2粒装 约680g", "其他品种4粒装 约680g"):
            with self.subTest(wrong=wrong), self.assertRaises(HandError):
                hema_add_sheet(sheet(wrong), LINE)

    def test_missing_count_wrong_bag_unit_or_wrong_price_cannot_add(self):
        for shown, chosen in ((detail(),dict(LINE,specs=["约680g"])), (detail("盒"),LINE),
                              (detail(price="9.99"),LINE)):
            driver = FruitDriver(layer())
            driver.page = shown
            with self.assertRaises(HandError):
                PurchaseAX(driver).add(chosen, self.fail)
            self.assertFalse(driver.actions)

    def test_final_cart_distinguishes_same_weight_different_piece_counts(self):
        for title, qty in ((APPLE, 1), (OTHER, 0)):
            rows = hema_flat_cart()
            for r in rows:
                if r["path"].endswith("product.name"):
                    r["title"] = title
                if r["path"].endswith("product.price"):
                    r["title"] = "￥9.90/袋"
            cart = PurchaseAX(Driver(rows)).cart()
            self.assertEqual(cart["items"][0]["specs"], fixed_pack(title))
            self.assertEqual(Purchase._cart_quantity(cart, LINE), qty)

    def test_no_repeat_if_detail_result_lost_or_only_sheet_press_proved_absent(self):
        class NotSent(FruitDriver):
            def commit_hema_add(self, request, grant):
                raise NotDispatched("stale_purchase", "规格层未派发")

        for driver in (FruitDriver([node("w","AXWindow")]), NotSent(sheet())):
            with tempfile.TemporaryDirectory() as tmp, Purchase(PurchaseAX(driver), Path(tmp)/"demo.db") as p:
                self.assertEqual(p.add("breakfast", LINE)["state"], "unknown")
                self.assertEqual(p.add("breakfast", LINE)["state"], "pending_cart_check")
                with self.assertRaises(HandError) as exc:
                    p.add("different-operation", LINE)
                self.assertEqual(exc.exception.code, "previous_add_unknown")
            self.assertEqual(driver.actions, [("detail_add","w.footer.add")])

    def test_two_control_recommendation_and_direct_cart_are_pending_even_without_badge_delta(self):
        mini = [r for r in layer() if r["path"] != "w.layer.next"]
        for post, restored, end in ((mini, hema_flat_cart(), "cart"), (mini, detail(), "detail"),
                                    (hema_flat_cart(), None, "cart"), (detail(), None, "detail")):
            driver = FruitDriver(post)
            if restored:
                driver.press_routes["w.layer.stay"] = restored
            with tempfile.TemporaryDirectory() as tmp, Purchase(PurchaseAX(driver), Path(tmp)/"demo.db") as p:
                result = p.add("breakfast", LINE)
                self.assertEqual((result["state"], result["observation"]),
                                 ("pending_cart_check", "returned_to_"+end))
                self.assertEqual(p.add("breakfast", LINE)["state"], "pending_cart_check")
            self.assertEqual(driver.actions, [("detail_add","w.footer.add")] +
                             ([("press","w.layer.stay")] if restored else []))

    def test_unrelated_or_ambiguous_close_never_pressed_and_unknown_page_never_accepted(self):
        mini = [r for r in layer() if r["path"] != "w.layer.next"]
        wrong_parent = [dict(r,path="w.ad.exit") if r["path"]=="w.layer.stay" else r for r in mini]
        for page in (wrong_parent, mini + [node("w.layer.extra","AXButton","再逛逛")],
                     [node("w","AXWindow"), node("w.button","AXButton","去购物车结算")]):
            driver = FruitDriver(page)
            with tempfile.TemporaryDirectory() as tmp, Purchase(PurchaseAX(driver), Path(tmp)/"demo.db") as p:
                self.assertEqual(p.add("breakfast", LINE)["state"], "unknown")
            self.assertEqual(driver.actions, [("detail_add","w.footer.add")])
