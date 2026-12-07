import unittest

from market import preview
from model import HandError
from shop import inspect, search


def node(path, role, label, **attrs):
    return dict(path=path, role=role, desc=label, hit=True, **attrs)


class HemaNativeTest(unittest.TestCase):
    def test_search_exact_title_and_selected_pack_on_real_page_shape(self):
        name = "盒马日日鲜 屋型鲜牛奶 950ml"
        home = [node("w.bar", "AXGenericElement", "酸奶,搜索栏"), node("w.submit", "AXButton", "搜索")]
        suggested = [node("w.sort", "AXButton", "销量"), node("w.suggested", "AXTextField", "酸奶")]
        form = [dict(node("w.edit", "AXStaticText", "", identifier="search_main_text_field"),
                     hit=False, focused=True, box=[10, 10, 150, 30])]
        results = [
            node("w.filter", "AXButton", "销量"), node("w.input", "AXTextField", "鲜牛奶"),
            node("w.list.0.name", "AXGenericElement", "\ufffc " + name),
            node("w.list.0.cart", "AXButton", "购物车,0"), node("w.list.0.price", "AXStaticText", "¥18.9每桶"),
        ]
        def detail_page(double):
            return [
                node("w.share", "AXButton", "分享"), node("w.head.name.0", "AXGenericElement", name),
                node("w.head.price.0", "AXGenericElement", "价格7.9元，每盒"),
                node("w.head.pack.0.0", "AXStaticText", ("可选" if double else "已选中") + ",950ml,按钮"),
                node("w.head.pack.1.0", "AXStaticText", ("已选中" if double else "可选") + ",950ml*2,按钮"),
                node("w.bottom.cart", "AXButton", "加入购物车"),
                node("w.recommend.price.0", "AXGenericElement", "价格1元，每袋"),
            ]

        class Driver:
            platform = "hema"
            page = home
            def open(self):
                return self.page
            def call(self, op, ref, query):
                assert (op, ref["path"], query) == ("search", "w.edit", "鲜牛奶")
                self.page = results
            def press(self, r):
                self.page = {"w.bar": form, "w.submit": suggested, "w.suggested": form, "w.list.0.name": detail_page(False),
                             "w.head.pack.1.0": detail_page(True)}[r["path"]]
            def wait(self, observe, code, **kwargs):
                for _ in range(2):
                    value = observe(self.page)
                    if value:
                        return value
                raise HandError(code, code)

        driver = Driver()
        matches = search(driver, "鲜牛奶")
        single_bar = Driver()
        single_bar.page = home[:1]
        self.assertEqual(search(single_bar, "鲜牛奶"), matches)
        self.assertEqual([(r["label"], r["prices"]) for r in matches], [(name, [])])
        receipt = preview(driver, name, ["950ml*2"])
        self.assertEqual(receipt["specs"], ["950ml*2"])
        self.assertEqual((receipt["pack_count"], receipt["quantity"]), (2, None))
        self.assertEqual((receipt["price"], receipt["price_unit"]), ("¥7.9", "每盒"))
        self.assertEqual(set(receipt["missing"]), {"item_id", "sku_id", "quantity"})
        self.assertFalse(receipt["verified"])

    def test_login_evidence_and_challenge(self):
        page = [node("w.a", "AXHeading", "设置"), node("w.b", "AXButton", "退出当前账号")]
        self.assertEqual(inspect(page, platform="hema")["account_status"], "signed_in")
        self.assertEqual(inspect(page[:1], platform="hema")["account_status"], "unconfirmed_on_current_page")
        with self.assertRaises(HandError) as err:
            inspect([node("w.1", "AXStaticText", "请完成验证")], platform="hema")
        self.assertEqual(err.exception.code, "verification_required")
