"""Sanitized Hema confirmation fixtures. No Mac application or real ledger is opened."""
from datetime import datetime, timezone, timedelta
from pathlib import Path
import tempfile
import unittest

from model import HandError, NotDispatched
from purchase import Purchase
from purchase_ax import PurchaseAX, next_morning


def node(p, role, s="", hit=True):
    return dict(path=p, role=role, desc=s, hit=hit, box=[0, 0, 100, 30], enabled=True)


def line(name, spec, unit, price):
    return dict(product=name, item_id=None, sku_id=None, specs=[spec], quantity=1,
                sales_unit=unit, unit_price_cents=price)


LINES = [line("演示吐司 210g 6片", "210g 6片", "袋", 650), line("演示酸奶 100g*4", "100g*4", "组", 1990),
         line("演示苹果4粒装 约680g", "约680g", "袋", 990)]


class Confirmation:
    platform = "hema"

    def __init__(self):
        self.home = [node("w","AXWindow","盒马"), node("w.page.h","AXStaticText","确认订单"),
            node("w.page.content","AXGroup"), node("w.page.content.0.a","AXGenericElement","演示园区演示楼"),
            node("w.page.content.1.m","AXGenericElement","配送,按钮,已选中"),
            node("w.page.content.2.t","AXGenericElement","今日 08:30-09:00送达; ;点击可切换配送时间"),
            node("w.page.content.3.open","AXGenericElement","商品,共3件"),
            node("w.page.content.ad","AXGenericElement","好物推荐"),
            node("w.page.content.ad.p","AXGenericElement","演示茶;总价:¥1.00;数量:1袋"),
            node("w.page.content.5.k","AXStaticText","商品金额"),node("w.page.content.5.v","AXStaticText","¥36.30"),
            node("w.page.content.6.s","AXGenericElement","运费¥0.00元"),
            node("w.page.pay","AXStaticText","已选支付宝"),
            node("w.page.footer.total","AXGenericElement","共3件合计:37.30元",False),
            node("w.page.footer.submit","AXGenericElement","提交订单",False)]
        self.boxfee = node("w.page.content.7.p","AXGenericElement","环保包装费￥1.00元")
        self.sheet = [node("w","AXWindow"),node("w.sheet.close","AXButton","close new")]
        for i, item in enumerate(LINES):
            self.sheet.append(node(f"w.sheet.list.{i}.line", "AXGenericElement",
                f'{item["product"]};总价:¥{item["unit_price_cents"]/100:.2f};数量:1{item["sales_unit"]}'))
        self.state = "home"
        self.clicks = []
        self.after_reserve = lambda: None
        self.reserves = self.presses = 0

    def snapshot(self):
        if self.state == "home":
            return self.home
        if self.state == "fees":
            return [r for r in self.home if r["path"] != "w.page.content.0.a"] + [self.boxfee] + getattr(self, "lower", [])
        return self.sheet

    def press(self, row):
        path = row["path"]
        self.clicks.append(path)
        self.state = {("home","w.page.content.3.open"):"sheet", ("sheet","w.sheet.close"):"home"}[self.state,path]

    def call(self, op, **args):
        assert op == "hema_checkout_scroll" and args["ref"]["path"] == "w.page.content"
        self.state = {"down":"fees","up":"home"}[args["direction"]]

    def wait(self, read, code, **kwargs):
        result = read(self.snapshot())
        if not result:
            raise HandError(code, code)
        return result

    def commit_hema_submit(self, request, reserve, fresh):
        assert self.state == "home" and request["ref"]["path"] == "w.page.footer.submit"
        reserve()
        self.reserves += 1
        self.after_reserve()
        try:
            checked = fresh()
            if checked["binding"] != request["binding"]:
                raise HandError("quote_changed", "")
        except HandError as e:
            raise NotDispatched(e.code, "no grant") from e
        assert self.state == "home"
        self.presses += 1  # simulated, never calls the native helper
        self.state = "done"


class HemaConfirmTests(unittest.TestCase):
    def test_use_current_preview_and_only_one_simulated_press(self):
        d = Confirmation()
        with tempfile.TemporaryDirectory() as tmp, Purchase(PurchaseAX(d), Path(tmp)/"db") as p:
            result = p.checkout("demo", LINES, "公司", "next_morning", use_current=True)
            q = result["quote"]
            self.assertEqual((q["address_mode"],len(q["address_ref"]),q["goods_cents"],q["shipping"]["fee_cents"],
                              q["packing_cents"],q["total_cents"],q["payment_method"]),
                             ("use_current",64,3630,0,100,3730,"支付宝"))
            self.assertEqual(sorted(i["line_total_cents"] for i in q["items"]), [650,990,1990])
            self.assertNotIn("演示园区", str(q))
            self.assertEqual(d.clicks, ["w.page.content.3.open","w.sheet.close"])
            self.assertFalse(d.presses)
            self.assertEqual(p.submit("demo")["state"], "unknown")
            self.assertEqual(p.submit("demo")["state"], "unknown")
            self.assertEqual((d.reserves,d.presses), (1,1))
            self.assertNotIn("演示园区", p._operation("demo")["quote"])

    def test_requires_explicit_mode_and_does_not_select_addresses(self):
        d = Confirmation()
        with tempfile.TemporaryDirectory() as tmp, Purchase(PurchaseAX(d),Path(tmp)/"db") as p:
            with self.assertRaises(HandError):
                p.checkout("demo", LINES, "公司", use_current="true")
            self.assertFalse(d.clicks)
        d.home.append(node("w.page.content.1.conflict","AXGenericElement","自提,按钮,已选中"))
        with self.assertRaises(HandError):
            PurchaseAX(d).current_confirmation(LINES,"公司")
        self.assertFalse(d.clicks)

    def test_wrong_scope_and_changed_facts_never_submit(self):
        for field in ("footer","address","mode","slot","count","name","unit","qty","price","goods","fee","packing","total","method"):
            with self.subTest(field=field):
                d = Confirmation()
                ax = PurchaseAX(d)
                q, _ = ax.current_confirmation(LINES,"公司")
                def change():
                    if field == "footer":
                        d.home[-1]["path"] = "w.page.ad.submit"
                    elif field == "packing":
                        d.boxfee["desc"] = "环保包装费￥0.00元"
                    elif field in {"name","unit","qty","price"}:
                        old,new = {"name":("吐司","另一款"),"unit":("1袋","1盒"),"qty":("1袋","2袋"),
                                   "price":("6.50","6.00")}[field]
                        d.sheet[2]["desc"] = d.sheet[2]["desc"].replace(old,new)
                    else:
                        suffix,val = {"address":("0.a","另一个演示地点"),"mode":("1.m","自提,按钮,已选中"),
                            "slot":("2.t","今日 09:00-09:30送达; ;点击可切换配送时间"),"count":("3.open","商品,共4件"),
                            "goods":("5.v","¥37.30"),"fee":("6.s","运费¥1.00元"),"total":("footer.total","共3件合计:36.30元"),
                            "method":("page.pay","已选微信支付")}[field]
                        next(r for r in d.home if r["path"].endswith(suffix))["desc"] = val
                d.after_reserve = change
                with self.assertRaises(HandError):
                    ax.submit_once(q, lambda: None)
                self.assertEqual(d.presses,0)
                self.assertEqual(d.state,"home")
        d = Confirmation()
        d.home.append(node("w.page.content.0.other","AXGenericElement","另一个演示地点"))
        with self.assertRaises(HandError):
            PurchaseAX(d).current_confirmation(LINES,"公司")

    def test_today_morning_has_not_started(self):
        zone = timezone(timedelta(hours=8))
        label = "今日 08:30-09:00送达"
        self.assertTrue(next_morning(label, datetime(2026,11,30,0,30,tzinfo=zone)))
        self.assertFalse(next_morning(label, datetime(2026,11,30,8,30,tzinfo=zone)))
        self.assertFalse(next_morning("今日 15:30-16:00送达", datetime(2026,11,30,0,30,tzinfo=zone)))

    def test_immediate_delivery_label_is_a_current_quote(self):
        d = Confirmation()
        row = next(r for r in d.home if r["path"] == "w.page.content.2.t")
        row["desc"] = "立即送达（预计09:21）; ;点击可切换配送时间"
        quote, _ = PurchaseAX(d).current_confirmation(LINES, "公司")
        self.assertEqual(quote["delivery"], "立即送达（预计09:21）")

    def test_scrolled_payment_must_be_selected_and_fee_must_be_explicit(self):
        d = Confirmation()
        d.home = [r for r in d.home if r["path"] != "w.page.pay"]
        d.lower = [node("w.page.content.8.m","AXGenericElement","支付宝,按钮,已选中")]
        ax = PurchaseAX(d)
        self.assertEqual(ax.current_confirmation(LINES,"公司")[0]["payment_method"], "支付宝")
        d.boxfee["desc"] = "运费¥0.00元"
        with self.assertRaises(HandError):
            ax.current_confirmation(LINES,"公司")
        self.assertEqual((d.state,d.presses), ("home",0))
