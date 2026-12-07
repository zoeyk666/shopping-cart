"""Review regressions. All pages, amounts, channels and dispatches are synthetic."""
from pathlib import Path
import tempfile
import unittest

from market import preview, safe_press
from model import HandError
from purchase import Purchase
from purchase_ax import PurchaseAX, digest, shipping_facts
from test_purchase import Shop, item
from test_purchase_ax import Driver, LINE, cart, checkout, node, picker
from test_market import Pages, taobao_detail


def fee_page(fee="￥2", reduction=None, footer="￥8.50", benefit=None):
    p = [r for r in checkout(total="￥6.50") if r["path"] != "w.submit"]
    p += [node("w.goods", "AXStaticText", "商品金额：￥6.50"),
          node("w.ship", "AXStaticText", "运费：" + fee), node("w.footer", "AXGroup"),
          node("w.footer.sum", "AXStaticText", "合计：" + footer),
          node("w.footer.send", "AXButton", "提交订单")]
    if reduction is not None:
        p.append(node("w.discount", "AXStaticText", "运费减免：" + reduction))
    if benefit:
        p.extend([node("w.left", "AXStaticText", "免配权益剩余次数：2次"),
                  node("w.use", "AXStaticText", "本单免配权益：可用")])
    return p


def cashier(total="￥8.50", order="DEMO1001", flow=None):
    rows = [node("w", "AXWindow"), node("w.h", "AXHeading", "收银台"),
            node("w.id", "AXStaticText", "商户订单号：" + order),
            node("w.sum", "AXStaticText", "支付金额：" + total),
            node("w.method", "AXStaticText", "支付方式：支付宝"), node("w.pay", "AXButton", "确认付款")]
    if flow:
        rows.append(node("w.flow", "AXStaticText", "结算流水号：" + flow))
    return rows


def order_page(flow=None, paid=False):
    page = checkout(title="订单详情", slot="预计今晚送达") + [
        node("w.id", "AXStaticText", "订单编号：DEMO1001"),
        node("w.status", "AXStaticText", "订单状态：" + ("已付款" if paid else "待付款")),
        node("w.go", "AXButton", "前往收银台")]
    if flow:
        page.append(node("w.flow", "AXStaticText", "结算流水号：" + flow))
    return page


class ReviewTests(unittest.TestCase):
    def test_monthly_free_delivery_count(self):
        rows = [node("w.benefit", "AXStaticText", "本月剩余免配送次数：2")]
        self.assertEqual(shipping_facts(rows)[0]["remaining_uses"], 2)

    def test_final_footer_not_subtotal_and_conflict_never_clicks(self):
        d = Driver(fee_page())
        ax = PurchaseAX(d)
        q = ax.read_checkout("公司")
        d.call_routes["submit"] = []
        with self.assertRaises(HandError):
            ax.submit_once(dict(q, total_cents=650), self.fail)
        self.assertFalse(d.actions)
        ax.submit_once(q, lambda: None)
        self.assertEqual((q["total_cents"], d.actions), (850, [("submit", "w.footer.send")]))
        d.page, d.actions = fee_page(footer="￥7.40"), []
        with self.assertRaises(HandError):
            ax.submit_once(q, self.fail)
        self.assertEqual(d.actions, [])
        d.page = [r for r in fee_page(footer="￥6.50") if r["path"] != "w.goods"]
        with self.assertRaises(HandError):
            ax.submit_once(q, self.fail)
        self.assertFalse(d.actions)

    def test_shipping_observations_and_equal_net_amount(self):
        d = Driver(fee_page(fee="￥2", reduction="-￥2", footer="￥6.50", benefit=True))
        ax = PurchaseAX(d)
        q = ax.read_checkout("公司")
        self.assertEqual(q["total_cents"], 650)
        self.assertEqual(q["shipping"], dict(fee_cents=200, reduction_cents=200, remaining_uses=2, applicability="可用"))
        d.page = fee_page(fee="￥3", reduction="￥3", footer="￥6.50")
        with self.assertRaises(HandError):
            ax.submit_once(q, self.fail)
        self.assertEqual(d.actions, [])
        d.page = checkout()
        self.assertTrue(all(v is None for v in ax.read_checkout("公司")["shipping"].values()))

    def test_matching_saved_destination_and_visible_delivery_fallback(self):
        d = Driver(cart(selected=True))
        page = [r for r in checkout(slot="今晚送") if r["path"] not in ("w.address","w.slot")]
        d.call_routes["checkout"] = page
        ax = PurchaseAX(d)
        q = ax.checkout([LINE], "公司", "next_morning")
        self.assertEqual((q["delivery_requested"], q["delivery_status"], q["delivery"]),
                         ("next_morning", "fallback", "今晚送"))
        self.assertEqual(d.actions, [("checkout", "w.next")])
        for dest in ("公司", "【公司】公司", "【公司】***"):
            bad = [r for r in checkout(dest=dest) if r["path"] != "w.address"]
            with self.assertRaises(HandError):
                ax._address(ax._page("checkout", bad), "公司")
        ambiguous = page + [node("w.other", "AXStaticText", "配送至：【公司】另一个示例地点")]
        with self.assertRaises(HandError):
            ax._address(ax._page("checkout", ambiguous), "公司")
        another_card = page + [node("w.alias","AXCell","【公司】另一示例楼")]
        with self.assertRaises(HandError):
            ax._address(ax._page("checkout", another_card), "公司")

    def test_product_and_variant_are_not_action_verbs(self):
        title = "可折叠购物车"
        listing = [node("w.0","AXLink",title,url="https://item.taobao.com/item.htm?id=900001")]
        def detail(selected, sku):
            rows = taobao_detail(sku, selected, 1)
            for r in rows:
                if r.get("title") == "珐琅杯": r["title"] = title
                if r.get("title") == "蓝色": r["title"] = "收藏款"
            return rows
        d = Pages("taobao", [listing, detail(False,"81234"), detail(True,"81235")])
        self.assertEqual(preview(d,title,["收藏款"])["sku_id"],"81235")
        with self.assertRaises(HandError):
            safe_press(d, listing+[node("w.0.buy","AXButton","加入购物车")], listing[0])

    def test_direct_cashier_and_late_order_with_revised_eta(self):
        d = Driver(cart(selected=True))
        flow = "CHECK1001"
        d.call_routes["checkout"] = checkout()+[node("w.flow","AXStaticText","结算流水号："+flow)]
        d.press_routes["w.address"] = picker()
        d.call_routes["select_address"] = d.call_routes["checkout"]
        target = cashier(flow=flow)
        target[0]["externalCashier"] = True
        d.call_routes["submit"] = target
        d.call_routes["pay"] = order_page(flow, paid=True)
        with tempfile.TemporaryDirectory() as tmp, Purchase(PurchaseAX(d),Path(tmp)/"db") as p:
            p.checkout("demo",[LINE],"公司")
            sub = p.submit("demo")
            self.assertEqual(sub.get("order_ref", (sub.get("detail") or {}).get("order_ref")), digest("DEMO1001"))
            self.assertEqual(p.pay("demo")["state"], "paid")
            self.assertEqual(p.receipt("demo")["detail"]["delivery"], "预计今晚送达")
            self.assertEqual(p.pay("demo")["state"], "paid")
        self.assertEqual([a for a,_ in d.actions if a in ("pay","submit")], ["submit","pay"])

    def test_late_checkout_ref_recovers_at_pay_without_an_extra_submit(self):
        class Delayed(Driver):
            # A response queue is attached to submit. No fake navigation to a
            # payment screen is performed by the payment command or by the test.
            def call(self, op, **opts):
                super().call(op, **opts)
                if opts["action"] == "submit":
                    self.responses = iter([cashier(flow="WRONG1002"), cashier(flow="CHECK1002")])
            def deliver_response(self):
                self.page = next(self.responses)
        d = Delayed(cart(selected=True))
        flow = "CHECK1002"
        d.call_routes["checkout"] = checkout()+[node("w.flow","AXStaticText","结算流水号："+flow)]
        d.press_routes["w.address"] = picker()
        d.call_routes["select_address"] = d.call_routes["checkout"]
        d.call_routes["submit"] = []  # native response has not arrived yet
        d.call_routes["pay"] = order_page(flow, paid=True)
        with tempfile.TemporaryDirectory() as tmp, Purchase(PurchaseAX(d),Path(tmp)/"db") as p:
            p.checkout("demo",[LINE],"公司")
            self.assertEqual(p.submit("demo")["state"], "unknown")
            d.deliver_response()
            with self.assertRaises(HandError): p.pay("demo")
            d.deliver_response()
            self.assertEqual(p.pay("demo")["state"],"paid")
        self.assertEqual(sum(a=="submit" for a,_ in d.actions),1)
        self.assertEqual(sum(a=="pay" for a,_ in d.actions),1)

    def test_cashier_with_checkout_flow_only_and_uncertain_payment(self):
        class Interrupted(Driver):
            def call(self, op, **opts):
                super().call(op, **opts)
                if opts["action"] == "pay":
                    raise HandError("native_io_error", "response lost after dispatch")
        d = Interrupted(cart(selected=True))
        flow = "CHECK1003"
        d.call_routes["checkout"] = checkout()+[node("w.flow","AXStaticText","结算流水号："+flow)]
        d.call_routes["submit"] = [r for r in cashier(flow=flow) if r["path"] != "w.id"]
        paid = order_page(flow, paid=True)
        d.call_routes["pay"] = paid
        with tempfile.TemporaryDirectory() as tmp, Purchase(PurchaseAX(d),Path(tmp)/"db") as p:
            p.checkout("demo",[LINE],"公司")
            self.assertEqual(p.submit("demo")["state"],"awaiting_payment")
            self.assertEqual(p.pay("demo")["state"],"unknown")
            self.assertEqual(p.pay("demo")["state"],"paid")
        self.assertEqual(sum(a=="pay" for a,_ in d.actions),1)

    def test_unrecognized_external_page_and_wrong_payment_never_dispatch(self):
        for page in ([node("w","AXWindow",externalCashier=True),node("w.h","AXHeading","活动")],
                     cashier(total="￥9.99"), cashier(order="OTHER001"),
                     [r if r["path"] != "w.method" else dict(r, title="支付方式：微信支付") for r in cashier()],
                     cashier()+[node("w.challenge","AXHeading","请完成验证")]):
            d = Driver(page)
            bound = dict(order_ref=digest("DEMO1001"),total_cents=850,payment_method="支付宝",
                         payment_ref=digest("支付宝"),state="payable")
            with self.assertRaises(HandError):
                PurchaseAX(d).pay_once(bound,self.fail)
            self.assertFalse(d.actions)

    def test_new_cart_after_paid_order_is_required_without_fresh_native_flow(self):
        s = Shop()
        s.items = [item()]
        s.direct_ref = "paid-first"
        with tempfile.TemporaryDirectory() as tmp, Purchase(s, Path(tmp) / "db") as p:
            p.checkout("first", [item()], "家")
            p.checkout("stale", [item()], "家")
            s.order(ref=s.direct_ref)
            s.detail.update(paid=True, status="已付款")
            self.assertTrue(p.submit("first")["detail"]["paid"])
            with self.assertRaises(HandError) as blocked:
                p.submit("stale")
            self.assertEqual(blocked.exception.code, "checkout_already_attempted")
            s.items = []  # previous order removed the line; buyer adds it again
            s.items.append(item())
            p.checkout("new", [item()], "家")
            s.direct_ref = "paid-second"
            s.order(ref=s.direct_ref)
            self.assertEqual(p.submit("new")["state"], "confirmed")
            self.assertEqual(s.submit_count, 2)

    def test_unknown_at_other_address_and_manual_repurchase(self):
        class Destinations(Shop):
            def checkout(self, lines, alias, delivery):
                super().checkout(lines, alias, delivery)
                self.quote["address_ref"] = digest("地点-" + alias)
                return self.quote.copy()
        s = Destinations()
        s.items = [item()]
        with tempfile.TemporaryDirectory() as tmp, Purchase(s,Path(tmp)/"db") as p:
            s.checkout_ref = "checkout-A"
            p.checkout("A", [item()], "家")
            s.submit_error = "unknown"
            self.assertEqual(p.submit("A")["state"],"unknown")
            s.checkout_ref = "checkout-B"
            p.checkout("B", [item()], "公司")
            s.direct_ref, s.submit_error = "order-B", None
            s.order(ref="order-B")
            s.detail.update(paid=True,status="已付款")
            self.assertEqual(p.submit("B")["detail"]["paid"],True)
            s.checkout_ref = None
            s.items = [item()]  # a manually populated new cart, no journaled add
            p.checkout("C", [item()], "公司")
            s.direct_ref = "order-C"
            s.order(ref="order-C")
            self.assertEqual(p.submit("C")["state"],"confirmed")
            self.assertEqual(p.submit("C")["state"],"confirmed")
            self.assertEqual(s.submit_count,3)
