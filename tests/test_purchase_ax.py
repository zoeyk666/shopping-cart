"""Redacted native page fragments. These tests never start a shopping client."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from model import HandError
from purchase import Purchase
from purchase_ax import (PurchaseAX, SUBMIT, digest, extract_items, final_button, fixed_pack, page_scope,
                         same_line, taobao_action_page, taobao_current_address,
                         taobao_checkout_items, taobao_checkout_total, taobao_delivery,
                         taobao_payment, variant_title_matches)


def node(path, role, text="", **attrs):
    return dict(path=path, role=role, title=text, hit=True, enabled=True, **attrs)


def item(p, product, quantity=1, checked=False, taobao=False):
    rows = [node(p, "AXCell"), node(p+".n", "AXStaticText", "商品名称：" + product),
            node(p+".s", "AXStaticText", "规格：210g 6片"), node(p+".q", "AXStaticText", "数量：" + str(quantity)),
            node(p+".p", "AXStaticText", "单价：￥6.50")]
    if checked is not None:
        rows.append(node(p+".c", "AXCheckBox", "商品勾选", value="1" if checked else "0"))
    if taobao:
        rows.append(node(p+".a", "AXLink", product,
                         url="https://item.taobao.com/item.htm?id=71000&skuId=52000"))
    return rows


NAME = "演示烘焙 吐司面包 210g 6片"
LINE = dict(product=NAME, item_id=None, sku_id=None, specs=["210g 6片"], quantity=1, unit_price_cents=650)


class PageScopeTests(unittest.TestCase):
    def test_transient_shell_metadata_does_not_crash_cart_read(self):
        rows = [
            {"snapshot": "transitioning"},
            node("w", "AXWindow"),
            node("w.title", "AXStaticText", "购物车"),
        ]
        root, scoped, headings = page_scope(rows, "hema", "cart")
        self.assertEqual(root["path"], "w")
        self.assertNotIn({"snapshot": "transitioning"}, scoped)
        self.assertEqual([row["path"] for row in headings], ["w.title"])

    def test_current_taobao_empty_cart_copy_is_a_complete_empty_basket(self):
        rows = [
            node("w", "AXWindow"),
            node("w.title", "AXStaticText", "购物车"),
            dict(node("w.empty", "AXStaticText", "您的购物车空空如也，去首页逛逛吧"), hit=False),
        ]
        self.assertEqual(extract_items(rows, "taobao", cart=True), ([], [], []))

    def test_taobao_action_reveals_quantity_after_preview_scrolled_to_price(self):
        def detail(quantity_hit):
            return [
                node("d", "AXWebArea", url="https://item.taobao.com/item.htm?id=71001&skuId=52001"),
                node("d.name", "AXStaticText", "演示收纳盒"),
                node("d.price.h", "AXStaticText", "店铺优惠后"),
                node("d.price.sign", "AXStaticText", "￥"),
                node("d.price.amount", "AXStaticText", "24"),
                node("d.qty", "AXGroup", "数量"),
                dict(node("d.qty.field", "AXTextField", value="1"), hit=quantity_hit),
            ]

        class RevealDriver:
            def __init__(self):
                self.page = detail(False)
                self.calls = []

            def snapshot(self):
                return self.page

            def call(self, op, **args):
                self.calls.append((op, args["item_id"]))
                self.page = detail(True)

        driver = RevealDriver()
        page = taobao_action_page(driver, "71001", 1)
        area = __import__("market").detail(page, "taobao", "71001")
        self.assertEqual(__import__("market").quantity_on(area), 1)
        self.assertEqual(driver.calls, [("reveal", "71001")])

    def test_taobao_current_checkout_binds_selected_default_home_without_exporting_address(self):
        rows = [
            node("d", "AXWebArea", url="https://buy.taobao.com/confirm"),
            node("d.address.h", "AXStaticText", "确认收货地址"),
            node("d.address.list", "AXGroup"),
            node("d.address.list.wrap", "AXGroup"),
            node("d.address.list.wrap.card", "AXGroup", checkoutAddressSelected=True),
            node("d.address.list.wrap.card.default", "AXStaticText", "默认"),
            node("d.address.list.wrap.card.region", "AXStaticText", "演示省 演示市 演示区"),
            node("d.address.list.wrap.card.detail", "AXStaticText", "演示路一号"),
            node("d.address.list.wrap.card.name", "AXStaticText", "演示收件人"),
            node("d.address.list.wrap.card.phone", "AXStaticText", "138****0000"),
        ]
        ref, proof, groups = taobao_current_address(rows, "家")
        self.assertEqual(ref, digest("演示省演示市演示区\x1f演示路一号\x1f演示收件人\x1f138****0000"))
        self.assertIn("checkoutAddressSelected", proof[0])
        self.assertEqual(groups[0]["path"], "d.address.list.wrap.card")
        self.assertEqual(taobao_current_address(rows, "家", ref)[0], ref)
        with self.assertRaises(HandError):
            taobao_current_address(rows, "家", "different")

    def test_taobao_exact_expired_checkout_modal_is_retryable_failure(self):
        page = [
            node("d", "AXWebArea", url="https://buy.tmall.com/order/confirm_order.htm"),
            node("d.modal", "AXGroup"),
            node("d.modal.title", "AXStaticText", "下单异常"),
            node("d.modal.body", "AXStaticText", "当前访问页面失效，可能您停留时间过长，请重新提交申请"),
            node("d.modal.back", "AXButton", "返回"),
        ]
        driver = Driver(page)
        driver.platform = "taobao"
        driver.press_routes["d.modal.back"] = [
            node("d", "AXWebArea", url="https://buy.tmall.com/order/confirm_order.htm")]
        ax = PurchaseAX(driver)
        self.assertEqual(ax.submission_failure({}), {"reason": "expired_checkout"})
        self.assertEqual(ax.dismiss_submission_failure(), {"dismissed": True, "reason": "expired_checkout"})
        self.assertIsNone(ax.submission_failure({}))

    def test_taobao_checkout_reads_native_delivery_and_selected_payment(self):
        rows = [
            node("d.delivery", "AXStaticText", "预计后天送达"),
            node("d.pay", "AXCheckBox", "支付宝", value="1"),
            node("d.friend", "AXCheckBox", "朋友代付", value="0"),
            node("d.0", "AXStaticText", "合计"),
            node("d.1", "AXStaticText", "￥"),
            node("d.2", "AXStaticText", "24"),
            node("d.3", "AXStaticText", "."),
            node("d.4", "AXStaticText", "00"),
        ]
        self.assertEqual(taobao_delivery(rows)[0], "预计后天送达")
        self.assertEqual(taobao_payment(rows)[0], "支付宝")
        self.assertEqual(taobao_checkout_total(rows, 2400)[0], "￥24.00")

    def test_taobao_checkout_uses_the_marked_submit_group_and_its_exact_amount(self):
        rows = [
            dict(node("d.0", "AXGroup", taobaoCheckoutSubmit=True, box=[0, 0, 100, 40]), hit=False),
            dict(node("d.0.0", "AXGroup"), hit=False),
            node("d.0.0.0", "AXStaticText", "立即支付"),
            node("d.0.0.1", "AXStaticText", "￥"),
            node("d.0.0.2", "AXStaticText", "24"),
        ]
        self.assertEqual(final_button(rows, SUBMIT, 2400)["path"], "d.0")
        with self.assertRaises(HandError):
            final_button(rows, SUBMIT, 2300)

    def test_taobao_current_checkout_binds_exact_product_row_and_discount_price(self):
        wanted = {"product": "演示收纳盒", "item_id": "71001",
                  "sku_id": "52001", "specs": ["蓝色 标准款"],
                  "quantity": 1, "unit_price_cents": 2400}
        rows = [
            node("d.summary", "AXGroup"),
            node("d.summary.prefix", "AXStaticText", "共"),
            node("d.summary.count", "AXGroup"),
            node("d.summary.count.value", "AXStaticText", "1"),
            node("d.summary.suffix", "AXStaticText", "件商品"),
            node("d.item", "AXGroup"),
            node("d.item.link", "AXLink", wanted["product"],
                 url="https://detail.tmall.com/item.htm?id=71001"),
            node("d.item.spec-head", "AXStaticText", "颜色分类"),
            node("d.item.spec-colon", "AXStaticText", ":"),
            node("d.item.spec", "AXStaticText", "蓝色[标准款]"),
            node("d.item.qty", "AXTextField", "数量1", value="1"),
            node("d.item.after", "AXStaticText", "优惠后"),
            node("d.item.yen", "AXStaticText", "￥"),
            node("d.item.price", "AXStaticText", "24"),
            node("d.item.oldyen", "AXStaticText", "￥"),
            node("d.item.oldprice", "AXStaticText", "35"),
        ]
        items, proof, groups = taobao_checkout_items(rows, [wanted])
        self.assertEqual(items[0][0], wanted)
        self.assertIn("d.item.price", {row["path"] for row in proof})
        self.assertEqual(groups[0]["path"], "d.item")


class TaobaoAddTests(unittest.TestCase):
    def test_exact_item_and_sku_bind_cart_despite_extra_display_specs(self):
        wanted = {"product": "演示收纳盒", "item_id": "item-1", "sku_id": "sku-1",
                  "specs": ["蓝色 标准款"], "quantity": 1, "unit_price_cents": 2400}
        observed = dict(wanted, specs=["S", "蓝色[标准款]"])
        self.assertTrue(same_line(wanted, observed))

    def test_reserves_then_uses_same_frame_semantic_add(self):
        line = {
            "product": "演示收纳盒", "item_id": "71001",
            "sku_id": "52001", "specs": ["蓝色 标准款"],
            "quantity": 1, "unit_price_cents": 2400,
        }

        class TaobaoDriver:
            platform = "taobao"
            detail_only = False
            purchase_mode = False

            def __init__(self):
                self.calls = []

            def snapshot(self):
                return []

            def call(self, op, **kwargs):
                self.calls.append((op, kwargs))
                return {"dispatched": True}

        receipt = {
            "verified": True, "item_id": line["item_id"], "sku_id": line["sku_id"],
            "specs": line["specs"], "quantity": 1,
            "price_labels": ["店铺优惠后 ￥24"],
        }
        driver, order = TaobaoDriver(), []
        with (patch.object(PurchaseAX, "_ensure_taobao_detail", return_value=[]),
              patch("purchase_ax.market.preview", return_value=receipt)):
            result = PurchaseAX(driver).add(line, lambda: order.append("reserved"))
        self.assertEqual(order, ["reserved"])
        self.assertEqual(result, {"dispatched": True, "defer_cart_check": True})
        self.assertEqual(driver.calls[0][0], "taobao_detail_add")
        self.assertEqual(driver.calls[0][1]["sku_id"], line["sku_id"])

        driver, order = TaobaoDriver(), []
        bad = dict(receipt, quantity=None, verified=False)
        with (patch.object(PurchaseAX, "_ensure_taobao_detail", return_value=[]),
              patch("purchase_ax.market.preview", return_value=bad), self.assertRaises(HandError)):
            PurchaseAX(driver).add(line, lambda: order.append("reserved"))
        self.assertEqual((order, driver.calls), ([], []))


def cart(selected=False, other=False):
    return ([node("w", "AXWindow"), node("w.h", "AXHeading", "购物车"), node("w.list", "AXList", "购物车商品")]
            + item("w.list.a", NAME, checked=selected) + item("w.list.b", "演示果干", checked=other)
            + [node("w.count", "AXStaticText", "共2种商品"), node("w.next", "AXButton", "去结算(1)")])


def checkout(total="￥8.50", dest="【公司】演示北楼", slot="明日08:00–09:00", title="确认订单"):
    return ([node("w", "AXWindow"), node("w.h", "AXHeading", title), node("w.list", "AXList", "商品明细")]
            + item("w.list.a", NAME, checked=None)
            + [node("w.count", "AXStaticText", "共1件"),
               node("w.dest", "AXStaticText", "配送至：" + dest), node("w.time", "AXStaticText", "配送时间：" + slot),
               node("w.money", "AXStaticText", "订单总额：" + total), node("w.method", "AXStaticText", "支付方式：支付宝"),
               node("w.address", "AXButton", "切换收货地址"), node("w.slot", "AXButton", "预约配送"),
               node("w.submit", "AXButton", "提交订单 " + total)])


def picker():
    return [node("w", "AXWindow"), node("w.h", "AXHeading", "选择收货地址"),
            node("w.list", "AXList"), node("w.list.a", "AXGroup"),
            node("w.list.a.radio", "AXRadioButton", "选择"), node("w.list.a.name", "AXStaticText", "公司"),
            node("w.list.a.place", "AXStaticText", "详细地址：演示北楼"), node("w.list.a.edit", "AXButton", "编辑"),
            node("w.list.a.delete", "AXButton", "删除")]


class Driver:
    platform = "hema"

    def __init__(self, page):
        self.page = page
        self.actions = []
        self.press_routes = {}
        self.call_routes = {}

    def snapshot(self):
        return self.page

    open = snapshot

    def press(self, row):
        self.actions.append(("press", row["path"]))
        self.page = self.press_routes[row["path"]]

    def call(self, op, **opts):
        assert op == "purchase_press"
        paths = [r["path"] for r in opts["proof"]]
        assert opts["scope_path"] in paths and opts["ref"]["path"] in paths
        if opts["action"] in {"submit", "checkout"}:
            expected_list = "w.page.shop" if opts["ref"]["path"] == "w.page.next" else "w.list"
            assert expected_list in {group["path"] for group in opts["material_groups"]}
        self.actions.append((opts["action"], opts["ref"]["path"]))
        self.page = self.call_routes[opts["action"]]

    def wait(self, observe, code, **kw):
        answer = observe(self.page)
        if not answer:
            raise HandError(code, code)
        return answer


def hema_flat_cart(quantity=1):
    # Public control shapes from 8.13.0. The location is deliberately replaced.
    return [node("w","AXWindow","盒马"), node("w.page","AXGroup"), node("w.page.back","AXButton","返回"),
            node("w.page.place","AXButton","【公司】演示地点"), node("w.page.frequent","AXButton","我常买"),
            node("w.page.manage","AXButton","管理"), node("w.page.shop","AXGroup"),
            node("w.page.shop.head","AXGroup"), node("w.page.shop.head.check","AXGenericElement","店铺选择按钮,已选中"),
            node("w.page.shop.offer","AXGroup"), node("w.page.shop.offer.h","AXStaticText","换购"),
            node("w.page.shop.offer.p","AXGenericElement","￥1/袋"), node("w.page.shop.product","AXGroup"),
            node("w.page.shop.product.check","AXGenericElement","商品选中按钮,已选中"),
            node("w.page.shop.product.name","AXGenericElement",NAME),
            node("w.page.shop.product.price","AXGenericElement","￥6.5/袋"),
            node("w.page.shop.product.minus","AXGenericElement","减少,按钮"),
            node("w.page.shop.product.qty","AXTextField","购买数量" + str(quantity),value=str(quantity)),
            node("w.page.shop.product.plus","AXGenericElement","增加, 按钮"),
            node("w.page.shop.recs","AXStaticText","推荐,RECOMMEND"), node("w.page.shop.rec","AXGroup"),
            node("w.page.shop.rec.check","AXGenericElement","商品选中按钮,已选中"),
            node("w.page.shop.rec.title","AXGenericElement","演示推荐品 50g"),
            node("w.page.shop.rec.price","AXGenericElement","￥3/袋"), node("w.page.extra","AXStaticText","去凑单"),
            node("w.page.all","AXGenericElement","全选按钮,已选中"),
            node("w.page.sum","AXStaticText","合计: ¥" + str(6.5 * quantity)),
            node("w.page.fees","AXButton","明细"), node("w.page.member","AXGenericElement","X会员免运费￥6 | 包装费￥1"),
            node("w.page.next","AXGenericElement","结算按钮")]


def hema_product(hit=False):
    return [node("w","AXWindow"), node("w.share","AXButton","分享"),
            node("w.product.title.0","AXGenericElement",NAME), node("w.product.price.0","AXGenericElement","价格6.5元，每袋"),
            dict(node("w.footer.add","AXButton","加入购物车",box=[0,500,100,40]),hit=hit)]


def hema_sheet(n=1):
    return [node("w","AXWindow"), node("w.sheet","AXGroup"), node("w.sheet.name","AXStaticText",NAME),
            node("w.sheet.price","AXStaticText","6.5元每袋"),
            node("w.sheet.option","AXStaticText",f"已选：吐司面包 210g，{n}袋"),
            node("w.sheet.minus","AXButton","减少数量"), node("w.sheet.plus","AXButton","增加数量"),
            node("w.sheet.final","AXButton","加入购物车")]


class NativePurchaseTests(unittest.TestCase):
    def test_cart_unknown_or_unrelated_rows_never_change(self):
        empty = [node("w", "AXWindow"), node("w.body.hint", "AXStaticText", "购物车空空的"),
                 node("w.body.go", "AXButton", "去逛逛"), node("w.tab", "AXGenericElement", "购物车 标签4/5")]
        self.assertEqual(PurchaseAX(Driver(empty)).cart(), {"complete": True, "items": []})
        driver = Driver(cart(other=True))
        ax = PurchaseAX(driver)
        self.assertEqual(len(ax.cart()["items"]), 2)
        with self.assertRaises(HandError) as caught:
            ax.checkout([LINE], "公司", "next_morning")
        self.assertEqual(caught.exception.code, "unrelated_selected")
        self.assertEqual(driver.actions, [])
        driver.page[-2]["title"] = "共3种商品"
        with self.assertRaises(HandError) as caught:
            ax.cart()
        self.assertEqual(caught.exception.code, "cart_incomplete")

    def test_hema_fixed_pack_add_binds_visible_detail_and_explicit_unit_price(self):
        page = [node("w", "AXWindow"), node("w.share", "AXButton", "分享"),
                node("w.product.title.0", "AXGenericElement", NAME),
                node("w.product.price.0", "AXGenericElement", "价格6.5元，每袋"),
                node("w.footer.add", "AXButton", "加入购物车")]
        driver = Driver(page)
        ax = PurchaseAX(driver)
        reserved = []
        driver.call_routes["add"] = []
        with self.assertRaises(HandError):
            ax.add(dict(LINE, unit_price_cents=600), lambda: reserved.append(1))
        self.assertEqual(reserved, [])
        _, opener, _, _ = ax._detail(LINE)
        self.assertEqual(opener["path"], "w.footer.add")
        self.assertEqual((reserved, driver.actions), ([], []))
        title = "盒马烘焙 芝麻全麦原味演示餐包 210g 6片"
        actual = "安心芝麻全麦原味演示餐 …"
        self.assertTrue(variant_title_matches(title, actual, ["盒马烘焙 A2β-香草燕麦…"]))
        self.assertFalse(variant_title_matches(title, actual, ["芝麻全麦原味演示餐包…"]))
        self.assertFalse(variant_title_matches(title, "安心原味…", []))
        driver.page = [dict(r, title=title) if r.get("title") == NAME else r for r in page] + [
            node("w.product.choice.0.name", "AXStaticText", "已选中," + actual + ",按钮"),
            node("w.product.choice.1.name", "AXStaticText", "可选,盒马烘焙 A2β-香草燕麦…,按钮")]
        root, add_button, proof, groups = ax._detail(dict(LINE, product=title))
        self.assertEqual(add_button["path"], "w.footer.add")
        self.assertTrue(any("A2β" in r.get("title", "") for r in proof))

    def test_hema_813_flat_cart_and_toolbar(self):
        for page in (hema_flat_cart(), [node("w","AXWindow"), node("w.bar","AXButton","购物车，1"), node("w.filter","AXButton","销量"), node("w.query","AXTextField",desc="吐司"),
                                        node("w.card","AXGroup"), node("w.card.plus","AXButton","购物车,0")]):
            driver = Driver(page)
            driver.press_routes["w.bar"] = hema_flat_cart()
            result = PurchaseAX(driver).cart()
            self.assertEqual(result, {"complete": True, "items": [dict(LINE, selected=True)]})
            self.assertEqual(driver.actions, [] if page[1]["path"] == "w.page" else [("press","w.bar")])
        broken = [dict(r,value="2") if r["path"].endswith(".qty") else r for r in hema_flat_cart()]
        with self.assertRaises(HandError):
            PurchaseAX(Driver(broken)).cart()
        driver = Driver(hema_flat_cart())
        with tempfile.TemporaryDirectory() as tmp, Purchase(PurchaseAX(driver), Path(tmp) / "demo.db") as purchase:
            existing = purchase.add("already-present", LINE)
        self.assertEqual((existing["state"], existing["source"], existing["observation"]),
                         ("confirmed", "cart_badge", "already_in_current_cart"))
        self.assertEqual(driver.actions, [])

    def test_hema_cart_recommend_separator(self):
        for label in ("推荐,RECOMMEND", "推荐，RECOMMEND"):
            with self.subTest(label=label):
                page = hema_flat_cart()
                for r in page:
                    if r["path"] == "w.page.shop.recs":
                        r["title"] = label
                start = next(i for i,r in enumerate(page) if r["path"] == "w.page.shop.product")
                page.insert(start, node("w.page.shop.copy","AXStaticText","本周商品推荐"))
                end = next(i for i,r in enumerate(page) if r["path"] == "w.page.extra")
                page.insert(end, node("w.page.shop.rec.qty","AXTextField","购买数量1",value="1"))
                self.assertEqual(PurchaseAX(Driver(page)).cart()["items"], [dict(LINE, selected=True)])

    def test_hema_recommendation_back_to_cart(self):
        layer = [node("w","AXWindow"), dict(node("w.cart","AXButton","购物车"),hit=False),
                 node("w.sheet","AXGroup"), node("w.sheet.title","AXStaticText","推荐搭配"),
                 node("w.sheet.goods","AXGenericElement","演示推荐品"),
                 node("w.sheet.stay","AXButton","再逛逛"), node("w.sheet.buy","AXButton","去购物车结算")]
        results = [node("w","AXWindow"), node("w.head.field","AXTextField",desc="吐司"),
                   node("w.head.cart","AXButton","购物车，1"), node("w.sort","AXButton","销量"),
                   node("w.goods.plus","AXButton","购物车，1")]
        d = Driver(layer)
        d.press_routes = {"w.sheet.stay": results, "w.head.cart": hema_flat_cart()}
        self.assertEqual(PurchaseAX(d).cart(), {"complete": True, "items": [dict(LINE, selected=True)]})
        self.assertEqual(d.actions, [("press","w.sheet.stay"), ("press","w.head.cart")])
        for restored, next_key in [(hema_product(True)+[node("w.top.cart","AXButton","2购物车")], "w.top.cart"),
                                   (hema_flat_cart(), None)]:
            d = Driver(layer)
            d.press_routes["w.sheet.stay"] = restored
            if next_key:
                d.press_routes[next_key] = hema_flat_cart()
            ax = PurchaseAX(d)
            self.assertEqual(ax.cart(), {"complete":True,"items":[dict(LINE,selected=True)]})
            self.assertEqual(ax._cart_from_detail, bool(next_key))
            self.assertEqual(d.actions, [("press","w.sheet.stay")] + ([("press",next_key)] if next_key else []))
        no_badge = Driver(layer)
        no_badge.press_routes["w.sheet.stay"] = [r for r in results if r["path"] != "w.head.cart"]
        with self.assertRaises(HandError):
            PurchaseAX(no_badge).cart()
        self.assertEqual(no_badge.actions, [("press", "w.sheet.stay")])
        two_controls = Driver([r for r in layer if r["path"] != "w.sheet.buy"])
        two_controls.press_routes = {"w.sheet.stay": results, "w.head.cart": hema_flat_cart()}
        self.assertEqual([i["product"] for i in PurchaseAX(two_controls).cart()["items"]], [NAME])
        self.assertEqual(two_controls.actions, [("press","w.sheet.stay"), ("press","w.head.cart")])
        for missing in ("w.sheet.title", "w.sheet.stay"):
            incomplete = Driver([r for r in layer if r["path"] != missing])
            with self.assertRaises(HandError):
                PurchaseAX(incomplete).cart()
            self.assertFalse(incomplete.actions)

    def test_hema_detail_counted_cart_badge_returns_to_product(self):
        detail = hema_product(True) + [node("w.top.cart", "AXButton", "1购物车")]
        driver = Driver(detail)
        driver.press_routes["w.top.cart"] = hema_flat_cart()
        driver.press_routes["w.page.back"] = detail
        ax = PurchaseAX(driver)
        ax._cart_page()
        self.assertTrue(ax._cart_from_detail)
        self.assertEqual(driver.actions, [("press", "w.top.cart")])

    def test_hema_exact_footer_to_checkout_preview(self):
        d = Driver(hema_flat_cart())
        d.call_routes["checkout"] = checkout(total="￥6.50")
        result = PurchaseAX(d).checkout([LINE], "公司", "as_shown")
        self.assertEqual((result["items"], result["total_cents"], result["address_alias"]), ([LINE], 650, "公司"))
        self.assertEqual(d.actions, [("checkout","w.page.next")])
        # Identical text outside a verified footer does not open checkout.
        d = Driver([r for r in hema_flat_cart() if r["path"] != "w.page.sum"])
        with self.assertRaises(HandError):
            PurchaseAX(d).checkout([LINE], "公司", "as_shown")
        self.assertFalse(d.actions)

    def test_hema_813_sheet_reservation(self):
        class SheetDriver(Driver):
            def commit_hema_detail_add(self, args, reserve):
                reserve()
                self.actions.append(("open_sheet", args["ref"]["path"]))
                self.page = sheet

            def commit_hema_add(self, args, reserve):
                # The real helper emits ready after verifying this same sheet.
                self.actions.append(("ready", args["ref"]["path"]))
                reserve()
                self.call("purchase_press", **args)

        for bad_field in (None, "name", "price", "option", "quantity", "duplicate", "no_sheet"):
            sheet = hema_sheet()
            if bad_field in {"name","price","option","quantity"}:
                key = "option" if bad_field == "quantity" else bad_field
                bad = {"name":"另一商品 210g 6片","price":"8元每袋","option":"已选：另一口味 210g，1袋",
                       "quantity":"已选：吐司面包 210g，3盒"}[bad_field]
                sheet = [dict(r,title=bad) if r["path"] == "w.sheet."+key else r for r in sheet]
            elif bad_field == "duplicate":
                sheet.append(node("w.sheet.other","AXButton","加入购物车"))
            elif bad_field == "no_sheet":
                sheet = hema_product(True)
            detail = hema_product() + [node("w.top.cart","AXButton","0购物车")]
            driver = SheetDriver(detail)
            driver.call_routes["add"] = [node("w","AXWindow"),node("w.head.field","AXTextField",desc="吐司"),
                                          node("w.head.cart","AXButton","购物车，1"),
                                          node("w.sort","AXButton","销量")]
            reserve = lambda: driver.actions.append(("reserve", "once"))
            if bad_field:
                with self.subTest(bad_field=bad_field), self.assertRaises(HandError):
                    PurchaseAX(driver).add(LINE, reserve)
                self.assertEqual(driver.actions, [("reserve","once"), ("open_sheet","w.footer.add")])
            else:
                result = PurchaseAX(driver).add(LINE, reserve)
                self.assertEqual(driver.actions,[("reserve","once"),("open_sheet","w.footer.add"),
                                                ("ready","w.sheet.final"),("add","w.sheet.final")])
                self.assertEqual(result, {"before_count":0,"after_count":1})

    def test_hema_final_cart_adjusts_quantity_once_before_checkout(self):
        driver = Driver(hema_flat_cart(quantity=2))
        driver.call_routes["hema_cart_quantity"] = hema_flat_cart(quantity=1)
        driver.call_routes["checkout"] = checkout(total="￥6.50")
        ax = PurchaseAX(driver)
        result = ax.checkout([LINE], "公司", "as_shown")
        self.assertEqual(result["items"], [LINE])
        self.assertEqual(driver.actions, [("hema_cart_quantity","w.page.shop.product.minus"),
                                          ("checkout","w.page.next")])
        driver = Driver(hema_flat_cart(quantity=1))
        driver.call_routes["hema_cart_quantity"] = hema_flat_cart(quantity=2)
        driver.call_routes["checkout"] = checkout(total="￥13.00")
        wanted = dict(LINE, quantity=2)
        PurchaseAX(driver)._choose_items([wanted])
        self.assertEqual(driver.actions, [("hema_cart_quantity","w.page.shop.product.plus"),
                                          ("checkout","w.page.next")])

    def test_checkout_saved_address_slot_and_one_final_action(self):
        driver = Driver(cart())
        ax = PurchaseAX(driver)
        driver.call_routes["select_item"] = cart(selected=True)
        driver.call_routes["checkout"] = checkout(dest="【家】演示小区", slot="最快配送")
        driver.press_routes["w.address"] = picker()
        driver.call_routes["select_address"] = checkout(slot="最快配送")
        driver.press_routes["w.slot"] = [
            node("w", "AXWindow"), node("w.sheet", "AXSheet"), node("w.sheet.h", "AXHeading", "选择配送时间"),
            node("w.sheet.n", "AXRadioButton", "明日08:00–09:00"), node("w.sheet.p", "AXRadioButton", "明日15:00–16:00")]
        driver.press_routes["w.sheet.n"] = checkout()
        quote = ax.checkout([LINE], "公司", "next_morning")
        self.assertEqual((quote["items"], quote["total_cents"], quote["delivery"], quote["payment_method"]),
                         ([LINE], 850, "明日08:00–09:00", "支付宝"))
        self.assertNotIn("演示北楼", str(quote))
        self.assertEqual(driver.actions, [("select_item", "w.list.a.c"), ("checkout", "w.next"), ("press", "w.address"),
                                          ("select_address", "w.list.a.radio"), ("press", "w.slot"), ("press", "w.sheet.n")])
        driver.page = checkout(total="￥8.70")
        reserve = []
        with self.assertRaises(HandError):
            ax.submit_once(quote, lambda: reserve.append("reserved"))
        self.assertEqual(reserve, [])
        driver.page = checkout()
        driver.call_routes["submit"] = [node("w", "AXWindow"), node("w.h", "AXHeading", "下单成功"),
                                        node("w.id", "AXStaticText", "订单编号：DEMO1001"),
                                        node("w.m", "AXStaticText", "应付金额：￥8.50")]
        response = ax.submit_once(quote, lambda: reserve.append("reserved"))
        self.assertEqual(reserve, ["reserved"])
        self.assertEqual(response, {"order_ref": digest("DEMO1001")})
        self.assertEqual(driver.actions[-1], ("submit", "w.submit"))

        # The actual delivery header must contain the day even when the
        # chooser expresses it as a separate tab.
        driver.page = checkout(slot="最快配送")
        listed = [node("w", "AXWindow"), node("w.sheet", "AXSheet"), node("w.sheet.h", "AXHeading", "选择配送时间"),
                  node("w.sheet.day", "AXTab", "明日"), node("w.sheet.now", "AXButton", "18:00–19:00")]
        driver.press_routes["w.slot"] = listed
        driver.press_routes["w.sheet.day"] = listed[:3] + [
            dict(listed[3], selected=True), node("w.sheet.early", "AXRadioButton", "07:30–08:30"),
            node("w.sheet.late", "AXRadioButton", "09:00–10:00")]
        driver.press_routes["w.sheet.early"] = checkout(slot="明日07:30–08:30")
        self.assertEqual(ax._delivery("公司", quote["address_ref"], "next_morning")["delivery"], "明日07:30–08:30")
        driver.page = checkout(slot="最快配送")
        driver.press_routes["w.sheet.early"] = checkout(slot="07:30–08:30")
        with self.assertRaises(HandError) as missing_day:
            ax._delivery("公司", quote["address_ref"], "next_morning")
        self.assertEqual(missing_day.exception.code, "delivery_unconfirmed")

    def test_original_order_or_auth_challenge_cannot_be_accepted_as_new(self):
        driver = Driver(checkout())
        ax = PurchaseAX(driver)
        quote = ax.read_checkout("公司")
        t = datetime.now(timezone.utc)
        quote["submitted_at"] = t.isoformat()
        driver.page = checkout(title="订单详情") + [
            node("w.id", "AXStaticText", "订单编号：DEMO1001"), node("w.st", "AXStaticText", "待付款"),
            node("w.at", "AXStaticText", "下单时间：" + (t - timedelta(minutes=5)).isoformat())]
        self.assertIsNone(ax.receipt(quote))
        driver.page[-1]["title"] = "下单时间：" + (t + timedelta(seconds=1)).isoformat()
        self.assertIsNone(ax.receipt(quote))
        ref = digest("DEMO1001")
        quote["order_ref"] = ref
        self.assertEqual(ax.receipt(quote)["paid"], False)
        driver.page = [node("w", "AXWindow"), node("w.h", "AXHeading", "收银台"),
                       node("w.id", "AXStaticText", "订单编号：DEMO1001"), node("w.a", "AXStaticText", "支付金额：￥8.50"),
                       node("w.m", "AXStaticText", "支付方式：支付宝"), node("w.submit", "AXButton", "确认付款")]
        payment = ax.read_payment(ref)
        driver.page.append(node("w.challenge", "AXStaticText", "请输入支付密码"))
        with self.assertRaises(HandError) as e:
            ax.pay_once(payment, self.fail)
        self.assertEqual(e.exception.code, "authentication_required")
        self.assertEqual(driver.actions, [])
        driver.page.pop()
        driver.call_routes["pay"] = []
        reserved = []
        ax.pay_once(payment, lambda: reserved.append(1))
        self.assertEqual((driver.actions, reserved), ([("pay", "w.submit")], [1]))

    def test_taobao_document_identity_and_hema_pack(self):
        self.assertEqual(fixed_pack(NAME), ["210g 6片"])
        checkout_rows = checkout()
        checkout_rows += [node("w.list.a.a", "AXLink", NAME, url="https://item.taobao.com/item.htm?id=71000&skuId=52000")]
        for r in checkout_rows:
            r["path"] = r["path"].replace("w", "w.doc", 1)
        checkout_rows[0] = node("w.doc", "AXWebArea", url="https://buy.taobao.com/auction/order/confirm_order.htm")
        driver = Driver([node("w", "AXWindow")] + checkout_rows)
        driver.platform = "taobao"
        ax = PurchaseAX(driver)
        quote = ax.read_checkout("公司")
        self.assertEqual((quote["items"][0]["item_id"], quote["items"][0]["sku_id"]), ("71000", "52000"))
        driver.page[1]["url"] = "https://example.org/checkout"
        with self.assertRaises(HandError) as caught:
            ax.read_checkout("公司")
        self.assertEqual(caught.exception.code, "checkout_page_required")

    def test_native_taobao_cart_groups_paginate_and_keep_partial_other_rows(self):
        def page(n):
            p = [node("w", "AXWindow"),
                 node("w.doc", "AXWebArea", "我的购物车", url="https://cart.taobao.com/"),
                 node("w.doc.count", "AXStaticText", "全部商品(3)"), node("w.doc.shops", "AXGroup")]
            for idx in range(n):
                shop = "w.doc.shops." + str(idx)
                row = shop + ".item"
                url = "https://item.taobao.com/item.htm?id=" + str(1000 + idx)
                if idx != 1:
                    url += "&skuId=" + str(2000 + idx)
                title = "演示商品 " + str(idx)
                p.extend([node(shop, "AXGroup"), node(shop+".all", "AXCheckBox", "店铺", value="0"),
                          node(row, "AXGroup"), node(row+".select", "AXCheckBox", value="0"),
                          node(row+".img", "AXLink", "商品图片", url=url), node(row+".a", "AXLink", title, url=url),
                          node(row+".a.t", "AXStaticText", title), node(row+".spec", "AXStaticText", "尺码：M"),
                          node(row+".qty", "AXTextField", "数量", value="1"),
                          node(row+".price.h", "AXStaticText", "店铺优惠后"), node(row+".price.sign", "AXStaticText", "￥"),
                          node(row+".price.amount", "AXStaticText", "19.80"),
                          node(row+".price.oh", "AXStaticText", "优惠前"), node(row+".price.os", "AXStaticText", "￥"),
                          node(row+".price.old", "AXStaticText", "25")])
            return p
        class ScrollingDriver(Driver):
            platform = "taobao"
            def call(self, op, **args):
                assert op == "purchase_cart_scroll" and args["direction"] == "reveal"
                self.actions.append("reveal")
                self.page = page(3)
        driver = ScrollingDriver(page(2))
        result = PurchaseAX(driver).cart()
        self.assertEqual(driver.actions, ["reveal"])
        self.assertEqual(len(result["items"]), 3)
        self.assertEqual(result["items"][1]["sku_id"], None)
        self.assertTrue(all(i["unit_price_cents"] == 1980 and not i["selected"] for i in result["items"]))


if __name__ == "__main__":
    unittest.main()
