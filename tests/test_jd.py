import unittest

from model import HandError
from shop import search


class JDResults:
    platform = "jd"

    def __init__(self, echo):
        self.echo = echo

    def open(self):
        return [{"role": "AXTextField", "placeholder": "搜索店铺与商品", "hit": True}]

    def call(self, op, ref, query):
        assert op == "search" and ref["role"] == "AXTextField" and query == "拿铁"

    def wait(self, observe, code, **kwargs):
        page = [
            dict(path="w.1", hit=True, role="AXGenericElement", desc=self.echo + "，编辑框"),
            dict(path="w.2", hit=True, role="AXButton", title="综合排序"),
            dict(path="w.3", hit=True, role="AXGenericElement",
                 desc="3件单价约。经典拿铁 中杯(350ml) 冰。￥12。到手价"),
        ]
        result = observe(page)
        if not result:
            raise HandError(code, code)
        return result


class JDSearchTests(unittest.TestCase):
    def test_result_belongs_to_submitted_search_and_retains_price_condition(self):
        with self.assertRaises(HandError) as failed:
            search(JDResults("咖啡"), "拿铁")
        self.assertEqual(failed.exception.code, "results_unconfirmed")
        result = search(JDResults("拿铁"), "拿铁")
        self.assertEqual(len(result), 1)
        self.assertIn("3件单价约", result[0]["label"])
        self.assertEqual(result[0]["listing_offer"]["condition_quantity"], 3)
        self.assertEqual(result[0]["prices"], ["￥12"])

        class HomeSuggestion(JDResults):
            def open(self):
                self.step = 0
                return [dict(path="w.home", role="AXButton", title="搜索", hit=True)]

            def press(self, row):
                expected = ("w.home", "w.echo")
                assert row["path"] == expected[self.step]
                self.step += 1

            def call(self, op, ref, query):
                super().call(op, ref, query)
                self.step += 1

            def wait(self, observe, code, **kwargs):
                if self.step == 1:
                    return observe([dict(path="w.echo", role="AXGenericElement", desc="热词，编辑框", hit=True),
                                    dict(path="w.filter", role="AXButton", title="筛选", hit=True)])
                if self.step == 2:
                    return observe([dict(path="w.input", role="AXTextField", placeholder="搜索店铺", hit=True)])
                return super().wait(observe, code, **kwargs)

        self.assertEqual(search(HomeSuggestion("拿铁"), "拿铁"), result)
