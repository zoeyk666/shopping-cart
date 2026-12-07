import unittest

from eleme import result_items, search_web, web_page
from model import HandError


def node(path, role, label="", **attrs):
    return dict(path=path, role=role, title=label, hit=True, box=[10, 10, 20, 20], **attrs)


HOME = "https://h5.ele.me/minisite/pages/index/index"
RESULTS = "https://h5.ele.me/minisite/pages/search-result/index"


def site(url, items):
    return [node("w.0", "AXTextField", "地址栏"), node("w.1", "AXWebArea", url=url)] + items


class FixtureBrowser:
    def __init__(self):
        self.home = site(HOME, [node("w.1.0", "AXLink", "搜索商家或商品")])
        self.form = site(HOME, [node("w.1.0", "AXTextField", placeholder="搜索商家或商品")])
        self.results = site(RESULTS, [
            node("w.1.0", "AXTextField", placeholder="搜索商家或商品", value="拿铁"),
            node("w.1.1", "AXButton", "综合排序"),
            node("w.1.2", "AXList"),
            node("w.1.2.0", "AXLink"), node("w.1.2.0.0", "AXStaticText", "燕麦拿铁"),
            node("w.1.2.0.1", "AXStaticText", "¥18"),
            node("w.1.2.1", "AXLink"), node("w.1.2.1.0", "AXStaticText", "香草拿铁"),
            node("w.1.2.1.1", "AXStaticText", "¥21"),
            node("w.1.2.2", "AXLink", url="https://h5.ele.me/minisite/pages/shop/index?shopId=1"),
            node("w.1.2.2.0", "AXHeading", "银杏咖啡店"),
            node("w.1.2.2.1", "AXStaticText", "月售200"), node("w.1.2.2.2", "AXStaticText", "￥15起送"),
            node("w.1.3", "AXWebArea", url="https://example.org/"),
            node("w.1.3.0", "AXLink", "跨域拿铁 ¥1"),
        ])
        self.current = self.home

    def search_page(self):
        return web_page(self.current)

    def press(self, ref):
        assert ref["role"] == "AXLink" and ref["webURL"] == HOME
        self.current = self.form

    def call(self, op, ref, query):
        assert op == "search" and ref["placeholder"] == "搜索商家或商品" and query == "拿铁"
        self.current = self.results

    def wait(self, observe, code, **kwargs):
        result = observe(web_page(self.current))
        if not result:
            raise HandError(code, code)
        return result


class ElemeTests(unittest.TestCase):
    def test_web_search_uses_only_rows_inside_document_and_local_card_prices(self):
        browser = FixtureBrowser()
        self.assertEqual(search_web(browser, "拿铁"), [
            {"kind": "store", "label": "银杏咖啡店", "prices": [], "path": "w.1.2.2"},
            {"kind": "product", "label": "燕麦拿铁", "prices": ["¥18"], "path": "w.1.2.0"},
            {"kind": "product", "label": "香草拿铁", "prices": ["¥21"], "path": "w.1.2.1"},
        ])
        self.assertEqual(result_items(web_page(browser.form), "拿铁"), [])
        self.assertNotIn("w.0", [r["path"] for r in web_page(browser.home)])

    def test_foreign_tab_and_challenge_do_not_dispatch(self):
        for page, expected in [
            (site("https://h5.ele.me.example.org/", []), "web_tab_unconfirmed"),
            (site(HOME, [node("w.1.0", "AXHeading", "请完成验证")]), "verification_required"),
            (site(HOME, [node("w.1.0", "AXStaticText", "搜索"),
                         node("w.1.1", "AXWebArea", "验证", url="https://waimai-guide.ele.me/_____tmd_____/")]),
             "verification_required"),
        ]:
            with self.subTest(expected=expected), self.assertRaises(HandError) as error:
                web_page(page)
            self.assertEqual(error.exception.code, expected)

    def test_old_result_page_is_not_returned_after_query_changes(self):
        browser = FixtureBrowser()
        browser.current = [dict(row) for row in browser.results]
        browser.current[2]["value"] = "咖啡"
        with self.assertRaises(HandError) as error:
            search_web(browser, "拿铁")
        self.assertEqual(error.exception.code, "results_unconfirmed")


if __name__ == "__main__":
    unittest.main()
