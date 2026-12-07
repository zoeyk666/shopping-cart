import unittest

from market import preview, read_prices, result_control, taobao_list
from model import HandError


def node(path, role, title="", **kwargs):
    return dict(path=path, role=role, title=title, hit=True, **kwargs)


class Pages:
    def __init__(self, platform, pages):
        self.platform = platform
        self.pages = iter(pages)
        self.page = next(self.pages)
        self.pressed = []

    def open(self):
        return self.page

    def wait(self, observe, code):
        observed = observe(self.page)
        if not observed:
            raise HandError(code, "sample observation")
        return observed

    def press(self, row):
        self.pressed.append(row["path"])
        self.page = next(self.pages)


def taobao_detail(sku, selected, count):
    return [
        node("w.1", "AXWebArea", "宝贝详情",
             url="https://item.taobao.com/item.htm?id=900001&skuId=" + sku),
        node("w.1.0", "AXStaticText", "珐琅杯"),
        node("w.1.1", "AXGroup", "选择商品规格"),
        node("w.1.1.0", "AXRadioButton", "蓝色", selected=selected),
        node("w.1.1.1", "AXGroup", "数量"),
        node("w.1.1.1.0", "AXButton", "增加数量"),
        node("w.1.1.1.1", "AXTextField", value=str(count)),
        node("w.1.1.2", "AXStaticText", "现价 ￥18.50"),
        node("w.1.2", "AXButton", "加入购物车"),
    ]


class PreviewTests(unittest.TestCase):
    def test_multiword_search_binds_the_requested_official_item_link(self):
        query = "六个 金属 书夹"
        title = "金属简约书夹"
        url = "https://item.taobao.com/item.htm?id=700123"
        page = [node("w.doc", "AXWebArea", url="https://s.taobao.com/search"),
                node("w.doc.q", "AXTextField", value=query),
                node("w.doc.a", "AXLink", "图片", url=url),
                node("w.doc.b", "AXLink", title, url=url),
                node("w.doc.b.t", "AXStaticText", title)]
        self.assertEqual(taobao_list(page, query, "700123")[0]["item_id"], "700123")
        self.assertEqual(result_control(page, "taobao", "700123")["path"], "w.doc.b.t")
        self.assertFalse(taobao_list(page, "别的查询", "700123"))

    def test_taobao_exact_result_to_sku_and_quantity(self):
        found = [node("w.0", "AXLink", "珐琅杯", url="https://item.taobao.com/item.htm?id=900001")]
        driver = Pages("taobao", [found, taobao_detail("81234", False, 1),
                                  taobao_detail("81235", True, 1), taobao_detail("81235", True, 2)])
        output = preview(driver, "珐琅杯", ["蓝色"], 2)
        self.assertTrue(output["verified"])
        self.assertEqual((output["item_id"], output["sku_id"], output["quantity"]), ("900001", "81235", 2))
        self.assertEqual(driver.pressed, ["w.0", "w.1.1.0", "w.1.1.1.0"])

    def test_native_drawer_reveals_only_requested_variant_and_reads_separate_price(self):
        # This mirrors the desktop drawer's document, variant groups and
        # adjacent quantity group, with simplified public values.
        def drawer(sku, visible_choice):
            choice = node("w.2.1.0", "AXStaticText", "蓝色")
            choice["hit"] = visible_choice
            return [node("w", "AXWebArea", "商品详情", url="https://item.taobao.com/item.htm?id=900001&skuId=" + sku),
                    node("w.2.0.0", "AXStaticText", "颜色分类"), choice,
                    node("w.3.0", "AXStaticText", "数量"),
                    node("w.4.0", "AXTextField", value="1"),
                    node("w.5.0", "AXStaticText", "优惠后"), node("w.5.1", "AXStaticText", "￥"),
                    node("w.5.2", "AXStaticText", "18.50"), node("w.6", "AXStaticText", "¥1")]
        class Drawer(Pages):
            def snapshot(self):
                return self.page

            def call(self, op, ref, item_id, wheel):
                self.operation = (op, ref["path"], item_id)
                self.page = next(self.pages)
        driver = Drawer("taobao", [drawer("81234", False), drawer("81234", True), drawer("81235", True)])
        output = preview(driver, "900001", ["蓝色"])
        self.assertEqual(driver.operation, ("reveal", "w.2.1.0", "900001"))
        self.assertEqual(output["missing"], [])
        self.assertEqual((output["specs"], output["quantity"], output["price_labels"]), (["蓝色"], 1, ["优惠后 ￥18.50"]))

    def test_unchanged_sku_and_unknown_quantity_remain_unverified(self):
        before = taobao_detail("81234", False, 1)
        after = taobao_detail("81234", True, 1)
        after = [r for r in after if not r["path"].startswith("w.1.1.1")]
        output = preview(Pages("taobao", [before, after]), "珐琅杯", ["蓝色"], 2)
        self.assertEqual(set(output["missing"]), {"sku_id", "quantity"})
        self.assertIsNone(output["quantity"])

    def test_hema_separate_native_sample(self):
        hema = [
            node("w.2", "AXGroup", "商品信息"),
            node("w.2.0", "AXStaticText", "鲜牛奶"),
            node("w.2.1", "AXStaticText", "商品编号：HMA100"),
            node("w.2.2", "AXStaticText", "规格编号：MILK950"),
            node("w.2.3", "AXStaticText", "已选：950mL"),
            node("w.2.4", "AXStaticText", "购买数量：1"),
            node("w.2.5", "AXStaticText", "售价 ¥12.90"),
        ]
        driver = Pages("hema", [hema])
        output = preview(driver, "鲜牛奶", ["950mL"])
        self.assertEqual((output["price"], output["sku_id"], output["missing"]), ("¥12.90", "MILK950", []))
        self.assertEqual(driver.pressed, [])
        implicit = preview(Pages("hema", [hema]), "鲜牛奶")
        self.assertEqual(implicit["specs"], ["950mL"])
        # A coupon amount alongside an already chosen SKU is not an item price.
        self.assertEqual(read_prices([node("w.5", "AXStaticText", "¥1")]), [])
        price_group = [node("w.offer." + str(i), "AXStaticText", text) for i, text in enumerate(
            ["店铺优惠后", "￥", "21.5", "优惠前", "￥", "24.5"])]
        self.assertEqual(read_prices(price_group), ["店铺优惠后 ￥21.5"])
        header = [node("w", "AXGroup"),
                  node("w.0", "AXGroup"), node("w.0.0", "AXStaticText", "测试商品名称"),
                  node("w.1", "AXGroup"), node("w.1.0", "AXStaticText", "已售100+"),
                  node("w.2", "AXGroup"), node("w.2.0", "AXStaticText", "￥"),
                  node("w.2.1", "AXStaticText", "23.9"), node("w.3", "AXGroup"),
                  node("w.3.0", "AXStaticText", "颜色分类"), node("w.3.1", "AXStaticText", "数量")]
        self.assertEqual(read_prices(header), [])
        self.assertEqual(read_prices([dict(r, marketItem="900001") for r in header]), ["页面标价 ￥23.9"])


if __name__ == "__main__":
    unittest.main()
