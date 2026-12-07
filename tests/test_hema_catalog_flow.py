"""Public UI shapes only; no native process, account, or network access."""
import unittest

import hema
from model import HandError


def row(path, role, label, **kw):
    return dict(path=path, role=role, title=label, hit=True, **kw)


BACK = row("w.nav.back", "AXButton", "返回")
HOME = [row("w.bar", "AXGenericElement", "演示推荐，搜索栏")]
EDITOR = [row("w.edit", "AXStaticText", "", identifier=hema.EDITOR, focused=True)]
CHECKOUT = [row("w.title", "AXStaticText", "确认订单"), row("w.fee", "AXStaticText", "商品金额"),
            row("w.foot", "AXGenericElement", "提交订单"), BACK]
CART = [row("w.manage", "AXButton", "管理"), row("w.all", "AXGenericElement", "全选按钮,部分选中"),
        row("w.end", "AXGenericElement", "结算按钮"), row("w.tabs.0", "AXButton", "首页 标签1/5"), BACK]
DETAIL = [row("w.share", "AXButton", "分享"), row("w.price", "AXGenericElement", "价格1元，每件"), BACK]
PAID = [row("w", "AXWindow", "盒马", hemaPaidWindow="sample-window"), BACK,
        row("w.d.done", "AXStaticText", "完成"), row("w.d.paid", "AXStaticText", "支付成功：¥1.00"),
        row("w.d.order", "AXLink", "查看订单")]
NOTICE = [*HOME, row("w.dialog.title", "AXStaticText", "开启通知 优惠不错过"),
          row("w.dialog.y", "AXButton", "开启消息通知"), row("w.dialog.n", "AXButton", "暂不开启")]


def results(q):
    return [row("w.filter", "AXButton", "销量"), row("w.input", "AXTextField", "", value=q),
            row("w.card.name", "AXGenericElement", "演示" + q), row("w.card.price", "AXStaticText", "¥1每件")]


class Driver:
    def __init__(self, page, routes=None, on_call=None):
        self.page = page
        self.routes = routes or {}
        self.on_call = on_call
        self.pressed = []
        self.calls = []

    def open(self):
        return self.page

    def snapshot(self):
        return self.page

    def press(self, control):
        key = control["path"]
        self.pressed.append(key)
        self.page = self.routes[key]

    def wait(self, observe, code, **kwargs):
        for _ in range(2):
            if value := observe(self.page):
                return value
        raise HandError(code, "fixture")

    def call(self, op, **args):
        self.calls.append(op)
        self.on_call(self, op, args)


class HemaCatalogFlowTests(unittest.TestCase):
    def test_checkout_back_to_recommendations_only_dismisses_same_panel(self):
        title = row("w.0.1.0.7", "AXStaticText", "推荐搭配")
        stay = row("w.0.1.0.12", "AXButton", "再逛逛")
        layer = [dict(BACK, hit=False), title, stay,
                 row("w.0.1.0.8", "AXLink", "演示搭配商品"), row("w.0.1.0.9", "AXButton", "加入购物车")]
        driver = Driver(CHECKOUT, {BACK["path"]: layer, stay["path"]: HOME})
        self.assertIs(hema.ensure_catalog(driver), HOME)
        self.assertEqual(driver.pressed, [BACK["path"], stay["path"]])
        # A different sheet's identically named control cannot dismiss this one.
        driver = Driver([*HOME, title, dict(stay, path="w.other.12")])
        with self.assertRaises(HandError):
            hema.ensure_catalog(driver)
        self.assertEqual(driver.pressed, [])

    def test_checkout_via_cart_and_detail_via_results(self):
        driver = Driver(CHECKOUT, {BACK["path"]: CART, "w.tabs.0": HOME})
        self.assertIs(hema.ensure_catalog(driver), HOME)
        self.assertEqual(driver.pressed, [BACK["path"], "w.tabs.0"])
        found = results("茶")
        driver = Driver(DETAIL, {BACK["path"]: found})
        self.assertEqual(hema.search(driver, "茶")[0]["label"], "演示茶")
        self.assertEqual(driver.pressed, [BACK["path"]])
        self.assertEqual(driver.calls, [])

    def test_paid_exit_shortest_or_one_normal_reopen_then_dismiss_notice(self):
        for done, back, expected in ((HOME, None, ["w.d.done"]),
                                     (PAID, HOME, ["w.d.done", BACK["path"]]),
                                     (PAID, PAID, ["w.d.done", BACK["path"], "w.dialog.n"])):
            with self.subTest(expected=expected):
                def reopen(d, op, args):
                    self.assertEqual((op, args), ("hema_reopen_paid", dict(
                        window="sample-window", marker_path="w.d.paid", marker="支付成功：¥1.00")))
                    d.page = NOTICE
                driver = Driver(PAID, {"w.d.done": done, BACK["path"]: back, "w.dialog.n": HOME}, reopen)
                self.assertIs(hema.ensure_catalog(driver), HOME)
                self.assertEqual(driver.pressed, expected)
                self.assertEqual(driver.calls, ["hema_reopen_paid"] if len(expected) == 3 else [])

    def test_unknown_challenge_and_payable_do_not_navigate(self):
        for page, code in (([BACK, row("w.done", "AXButton", "完成")], "catalog_unconfirmed"),
                           (NOTICE + [row("w.auth", "AXHeading", "请完成验证")], "verification_required"),
                           (PAID + [row("w.pay", "AXButton", "确认付款")], "catalog_unconfirmed"),
                           (CHECKOUT[:-1] + [BACK, row("w.second", "AXButton", "返回")], "ambiguous_control")):
            driver = Driver(page)
            with self.subTest(code=code), self.assertRaises(HandError) as err:
                hema.ensure_catalog(driver)
            self.assertEqual(err.exception.code, code)
            self.assertEqual(driver.pressed, [])
            self.assertEqual(driver.calls, [])

    def test_stuck_paid_exit_never_reopens_after_window_or_marker_change(self):
        for page in ([dict(r, hemaPaidWindow="changed") if r["role"] == "AXWindow" else r for r in PAID],
                     [dict(r, title="支付成功：¥2.00") if r["path"] == "w.d.paid" else r for r in PAID]):
            driver = Driver(PAID, {"w.d.done": page})
            with self.assertRaises(HandError):
                hema.ensure_catalog(driver)
            self.assertEqual(driver.pressed, ["w.d.done"])
            self.assertEqual(driver.calls, [])

    def test_missing_editor_value_uses_exact_visible_suggestion_only(self):
        suggestion = row("w.suggest", "AXGenericElement", "搜索演示茶，按钮")
        for label, ok in (("搜索演示茶，按钮", True), ("搜索茶，按钮", False), ("搜索演示茶包，按钮", False)):
            def type_without_return(d, op, args):
                self.assertEqual((op, args["query"], args["ref"]), ("search", "演示茶", EDITOR[0]))
                d.page = [dict(EDITOR[0], hit=False, focused=False, box=[0, 0, 100, 30]),
                          dict(suggestion, title=label)]
                raise HandError("query_unconfirmed", "fixture")
            driver = Driver(EDITOR, {"w.suggest": results("演示茶")}, type_without_return)
            if ok:
                self.assertEqual(hema.search(driver, "演示茶")[0]["label"], "演示演示茶")
                self.assertEqual(driver.pressed, ["w.suggest"])
            else:
                with self.assertRaises(HandError) as err:
                    hema.search(driver, "演示茶")
                self.assertEqual(err.exception.code, "query_unconfirmed")
                self.assertEqual(driver.pressed, [])
