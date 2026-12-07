import unittest

from commerce import (jd_address_header, jd_listing_offer, jd_matching_address,
                      jd_saved_rows, jd_select_saved, preview, switch_destination)
from model import BasketScope, Destination, HandError, Offer


def row(path, label, role="AXStaticText", **attrs):
    return dict(path="w." + path, title=label, role=role, hit=True, **attrs)


class Pages:
    def __init__(self, pages, links):
        self.pages = pages
        self.links = links
        self.index = 0
        self.pressed = []

    def open(self):
        return self.snapshot()

    def snapshot(self):
        return self.pages[self.index]

    def press(self, node):
        self.pressed.append(node["path"])
        self.index = self.links[self.index, node["path"]]

    def wait(self, read, code, **kwargs):
        result = read(self.snapshot())
        if not result:
            raise HandError(code, "readback failed")
        return result


class CommerceTests(unittest.TestCase):
    def test_address_change_forgets_quote_and_requires_fresh_destination(self):
        old = [row("1", "配送至：家", "AXButton")]
        choices = [row("1", "选择配送地址", "AXHeading"), row("2", "公司", "AXButton")]
        new = [row("1", "配送至：公司", "AXButton"), row("2", "当前门店：新店"),
               row("3", "配送费：￥2")]
        scope = BasketScope()
        home = Destination("家")
        scope.read_back(0, home, home)
        scope.replace_offers(0, home, [Offer("拿铁", "￥9")])
        driver = Pages([old, choices, new], {(0, "w.1"): 1, (1, "w.2"): 2})
        result = switch_destination(driver, "公司", scope=scope)
        self.assertEqual((result["store"], result["shipping_fee"]), ("新店", "￥2"))
        self.assertFalse(result["checkout_verified"])
        self.assertEqual(scope.offers, ())
        with self.assertRaisesRegex(HandError, "不一致"):
            scope.replace_offers(0, home, [Offer("拿铁", "￥9")])

        # A dispatched tap followed by the old header must also invalidate all quotes.
        driver = Pages([new, [row("1", "选择配送地址", "AXHeading"), row("2", "家", "AXButton")]],
                       {(0, "w.1"): 1, (1, "w.2"): 0})
        with self.assertRaises(HandError) as error:
            switch_destination(driver, "家", scope=scope)
        self.assertEqual(error.exception.code, "destination_unconfirmed")
        self.assertIsNone(scope.destination)

        # JD home abbreviates the current place. The previously active address may have
        # no alias and no checked radio; restoring it must resolve the displayed suffix.
        old = [row("2", "首页"), row("4.0", "搜索", "AXButton"), row("4.1", "演示外卖柜", "AXButton"),
               row("4.2", "扫一扫", "AXButton")]
        new = [dict(r) for r in old]
        new[2]["title"] = "北翼"
        picker = [row("1", "选择地址"), row("2.0", "全部", "AXRadioButton", value="1"),
                  row("2.1", "示例园区南侧演示外卖柜", "AXRadioButton", value="0"),
                  row("2.2", "联系人甲"), row("2.3", "100****0000"), row("2.4", "修改", "AXButton"),
                  row("2.5", "家"), row("2.6", "示例园区北翼", "AXRadioButton", value="0"),
                  row("2.7", "联系人乙"), row("2.8", "139" + "0" * 8), row("2.9", "公司"),
                  row("2.10", "删除", "AXButton")]
        choices = jd_saved_rows(picker)
        original = jd_matching_address(jd_address_header(old), choices)
        self.assertEqual([item["alias"] for item in choices], [None, "公司"])
        self.assertIs(original, choices[0])
        self.assertFalse(original["selected"])
        driver = Pages([old, picker, new], {(0, "w.4.1"): 1, (1, "w.2.6"): 2,
                                           (2, "w.4.1"): 1, (1, "w.2.1"): 0})
        driver.platform = "jd"
        changed = switch_destination(driver, "公司")
        self.assertTrue(changed["task_page_verified"])
        self.assertNotIn("北翼", str(changed))
        self.assertEqual(driver.pressed, ["w.4.1", "w.2.6"])
        driver.press(jd_address_header(driver.snapshot(), choices))
        restored = jd_select_saved(driver, original, jd_saved_rows(driver.snapshot()))
        self.assertEqual(restored, old)
        self.assertEqual(driver.pressed[-1], "w.2.1")
        self.assertIsNone(jd_matching_address(new[2], choices + [dict(choices[0], place="另一园区北翼")]))
        abbreviation = dict(new[2], title="园区北翼")
        inside = [dict(choices[1], place="示例园区北翼楼下")]
        self.assertIs(jd_matching_address(abbreviation, inside), inside[0])
        self.assertIsNone(jd_matching_address(abbreviation, inside + [dict(inside[0], place="园区北翼二号楼")]))

        folded = picker + [row("2.11", "展开其他地址"), row("3.2", "展开更多附近地址")]
        expanded = picker + [row("2.11", "另一处", "AXRadioButton"), row("2.12", "联系人丙"),
                             row("2.13", "100****0002"), row("2.14", "公司"), row("2.15", "收起其他地址")]
        for before_dispatch in (False, True):
            driver = Pages([folded, expanded], {(0, "w.2.11"): 1})
            driver.platform = "jd"
            with self.assertRaises(HandError) as error:
                if before_dispatch:
                    jd_select_saved(driver, choices[1], choices)
                else:
                    switch_destination(driver, "公司")
            self.assertEqual(error.exception.code, "ambiguous_control")
            self.assertEqual(driver.pressed, ["w.2.11"])
        driver = Pages([folded], {(0, "w.2.11"): 0})
        driver.platform = "jd"
        with self.assertRaises(HandError) as error:
            switch_destination(driver, "公司")
        self.assertEqual(error.exception.code, "address_list_unconfirmed")
        self.assertEqual(driver.pressed, ["w.2.11"])
        driver = Pages([folded, picker + [row("2.11", "收起其他地址")]], {(0, "w.2.11"): 1})
        driver.platform = "jd"
        with self.assertRaises(HandError) as error:
            switch_destination(driver, "公司")
        self.assertEqual(error.exception.code, "address_list_unconfirmed")
        self.assertEqual(driver.pressed, ["w.2.11"])

    def test_duplicate_saved_alias_and_other_mode_do_not_confirm(self):
        choices = [row("1", "选择配送地址", "AXHeading"), row("2", "公司", "AXButton"),
                   row("3", "公司", "AXButton")]
        driver = Pages([choices], {})
        with self.assertRaises(HandError) as error:
            switch_destination(driver, "公司")
        self.assertEqual(error.exception.code, "ambiguous_control")
        self.assertEqual(driver.pressed, [])
        driver = Pages([[row("1", "自提门店：公司", "AXButton")]], {})
        with self.assertRaises(HandError) as error:
            switch_destination(driver, "公司", mode="delivery")
        self.assertEqual(error.exception.code, "destination_picker_unavailable")

    def test_preview_reads_selected_variant_and_ignores_recommendation_prices(self):
        product = "燕麦拿铁"
        detail = [row("1", "商品详情", "AXHeading"), row("2", product), row("3", "配送至：公司"),
                  row("4", "大杯", "AXRadioButton"), row("5", "库存：8杯"),
                  row("6", "商品数量：1"), row("7", "商品单价：￥12.5"), row("8", "猜你喜欢"),
                  row("9", "商品单价：￥8")]
        changed = [dict(r) for r in detail]
        changed[3]["selected"] = True
        changed[6]["title"] = "商品单价：￥15"
        scope = BasketScope()
        result = preview(Pages([detail, changed], {(0, "w.4"): 1}), product, ["大杯"],
                         quantity=1, destination="公司", scope=scope)
        self.assertEqual(result["displayed_price"], "￥15")
        self.assertEqual(scope.offers, (Offer(product, "￥15", "8杯"),))
        self.assertTrue(result["quantity_verified"])
        self.assertEqual(result["mode"], "delivery")
        self.assertFalse(result["checkout_verified"])
        self.assertIsNone(result["shipping_fee"])

    def test_jd_card_condition_is_separate_from_detail_price(self):
        variant = "经典拿铁 中杯(350ml) 冰 金奖深烘 原味糖 不额外加糖(不甜)"
        card = row("4.0", "3件单价约。" + variant + "。￥12。到手价", "AXGenericElement")
        listing = [card, row("4.1", "加购", "AXButton")]
        menu = [row("3.0", "经典拿铁，已售1000万+，100万+回头客推荐，“咖啡味浓郁”，近期1万+人已下单，20万+人给出好评"),
                row("3.1", "+", "AXButton"), row("4", "外卖，已选中", "AXButton"),
                row("5", "自提", "AXButton")]
        detail = [row("1", "商品", "AXButton"), row("2", "\ufffc 经典拿铁", "AXGenericElement"),
                  row("3", "12元，单件到手价", "AXGenericElement"), row("4", "¥17", "AXGenericElement"),
                  row("5", "已选：中杯(350ml)，冰，金奖深烘，原味糖，不额外加糖(不甜)，原萃浓缩，标准，1件", "AXButton")]
        for product in ("经典拿铁", variant):
            with self.subTest(product=product):
                driver = Pages([listing, menu, detail], {(0, "w.4.0"): 1, (1, "w.3.0"): 2})
                result = preview(driver, product)
                self.assertEqual(driver.pressed, ["w.4.0", "w.3.0"])
                self.assertEqual(result["listing_offer"]["condition_quantity"], 3)
                self.assertEqual(result["listing_offer"]["price"], "￥12")
                self.assertEqual((result["displayed_price"], result["price_label"]), ("12元", "单件到手价"))
                self.assertEqual(result["other_displayed_prices"], ["¥17"])
                self.assertTrue(result["quantity_verified"])
                self.assertIn("冰", result["selected_options"])
                self.assertEqual((result["mode"], result["mode_source"]), ("delivery", "menu"))
                self.assertIsNone(result["store"])
        direct = preview(Pages([detail], {}), "经典拿铁")
        self.assertIsNone(direct["mode"])
        self.assertIsNone(direct["listing_offer"])
        starting_price = [dict(r, title="10.9起，单件到手价") if r["path"] == "w.3" else r
                          for r in detail]
        self.assertEqual(preview(Pages([starting_price], {}), "经典拿铁")["displayed_price"], "10.9起")
        with self.assertRaises(HandError) as error:
            preview(Pages([listing + [dict(card, path="w.5.0")]], {}), "经典拿铁")
        self.assertEqual(error.exception.code, "ambiguous_control")
        for label, expected in [
            ("减10元。鲜奶拿铁 温热 不另外加糖。￥8。到手价", "减10元"),
            ("免运费。自提更酥脆。炸鸡 经典。￥21.9。到手价", "免运费。自提更酥脆"),
        ]:
            parsed = jd_listing_offer(dict(card, title=label))
            self.assertEqual(parsed["condition_text"], expected)
            self.assertIsNone(parsed["condition_quantity"])
        for action in (row("4.0.1", "加入购物车", "AXButton"), row("4", "立即购买", "AXButton")):
            driver = Pages([[card, action]], {})
            with self.assertRaises(HandError) as error:
                preview(driver, "经典拿铁")
            self.assertEqual(error.exception.code, "product_title_unavailable")
            self.assertEqual(driver.pressed, [])


if __name__ == "__main__":
    unittest.main()
