"""The public CLI across fresh journal connections and one simulated native session."""
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import cli
from purchase import Purchase
from test_purchase_ax import Driver, LINE, cart, checkout, node, picker


class PurchaseCLITest(unittest.TestCase):
    def test_same_order_through_cli_to_paid_receipt(self):
        driver = Driver(cart())
        paid_order = checkout(title="订单详情") + [
            node("w.id", "AXStaticText", "订单编号：DEMO1001"),
            node("w.state", "AXStaticText", "订单状态：已付款")]
        pending = [dict(r, title="订单状态：待付款") if r["path"] == "w.state" else r for r in paid_order]
        driver.call_routes.update(select_item=cart(selected=True), checkout=checkout(dest="【家】示例楼"),
                                  select_address=checkout(), pay=paid_order)
        driver.press_routes["w.address"] = picker()
        driver.call_routes["submit"] = [node("w", "AXWindow"), node("w.h", "AXHeading", "下单成功"),
            node("w.id", "AXStaticText", "订单编号：DEMO1001"), node("w.m", "AXStaticText", "应付金额：￥8.50"),
            node("w.link", "AXButton", "查看订单详情")]
        driver.press_routes["w.link"] = pending + [node("w.cashier", "AXButton", "前往收银台")]

        def invoke(command, payload=None):
            output, error = io.StringIO(), io.StringIO()
            with patch("sys.stdin", io.StringIO(json.dumps(payload))), contextlib.redirect_stdout(output), contextlib.redirect_stderr(error):
                rc = cli.main(["hema", command, "demo-order"])
            self.assertEqual(rc, 0, error.getvalue())
            return json.loads(output.getvalue())["result"]

        with tempfile.TemporaryDirectory() as folder, patch.object(cli, "Native", return_value=driver), \
                patch.object(cli, "Purchase", lambda ax: Purchase(ax, Path(folder) / "test.db")):
            self.assertEqual(invoke("add", LINE)["state"], "confirmed")
            quote = invoke("checkout", dict(items=[LINE], address_alias="公司", delivery="next_morning"))
            self.assertEqual((quote["quote"]["total_cents"], quote["quote"]["payment_method"]), (850, "支付宝"))
            self.assertEqual(invoke("submit")["detail"]["status"], "待付款")
            self.assertEqual(invoke("submit")["state"], "confirmed")
            driver.press_routes["w.cashier"] = [node("w", "AXWindow"), node("w.h", "AXHeading", "收银台"),
                node("w.id", "AXStaticText", "订单编号：DEMO1001"), node("w.m", "AXStaticText", "支付金额：￥8.50"),
                node("w.method", "AXStaticText", "支付方式：支付宝"), node("w.pay", "AXButton", "确认付款")]
            self.assertEqual(invoke("pay")["state"], "paid")
            self.assertEqual(invoke("receipt")["detail"]["paid"], True)
            self.assertEqual(invoke("pay")["state"], "paid")
        self.assertEqual(sum(a == "submit" for a, _ in driver.actions), 1)
        self.assertEqual(driver.actions.count(("press", "w.cashier")), 1)
        self.assertEqual(sum(a == "pay" for a, _ in driver.actions), 1)
