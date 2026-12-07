"""Fresh CLI processes use the same ledger; fixtures never call a shopping app."""
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import cli
from commerce import jd_place_ref
from jd_direct import JDDirect
from model import HandError
from native import Native


def node(label, role="AXStaticText"):
    return dict(desc=label, role=role, hit=True, path="w." + label)


Q = dict(product="试验拿铁", selected="已选：冰，1件", button="补贴价¥10.5 立即购买",
         destination_ref=jd_place_ref("示例楼"))
DETAIL = [node("\ufffc " + Q["product"], "AXGenericElement"), node(Q["selected"], "AXButton"),
          node("示例楼，京东秒送 约49分钟", "AXButton"), node(Q["button"], "AXButton")]
MIXED = DETAIL + [node("预计13:48送达（快14分钟）"), node("已选中京东白条"), node("¥11")]
SUCCESS = [node("支付成功"), node("查看订单", "AXButton"), node("白条付款¥9.48，共优惠¥0.02")]


class Fake:
    platform = "jd"
    def __init__(self):
        self.page, self.after, self.clicks = DETAIL, MIXED, 0
    def snapshot(self):
        return self.page
    def call(self, op, ref):
        assert op == "press" and ref == DETAIL[-1]
        self.clicks += 1
        self.page = self.after
        if hasattr(self, "error"):
            raise self.error
        return {"dispatched": True}


class JDOnce(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "orders.db"
        self.d = Fake()

    def run_cmd(self, cmd="buy", payload=Q):
        out = io.StringIO()
        with patch.object(cli, "Native", return_value=self.d), patch.object(cli, "JDDirect",
                lambda d: JDDirect(d, self.path)), patch("sys.stdin", io.StringIO(json.dumps(payload))), redirect_stdout(out):
            self.assertEqual(cli.main(["jd", cmd, "test-msg"]), 0)
        return json.loads(out.getvalue())["result"]

    def test_eta_then_restart_and_replay(self):
        result = self.run_cmd()
        self.assertEqual((result["state"], result["eta"]), ("unknown", "13:48"))
        self.d.page = DETAIL
        for cmd in ("buy", "receipt", "buy"):
            self.assertEqual(self.run_cmd(cmd, None)["state"], "unknown")
        self.assertEqual(self.d.clicks, 1)

    def test_crash_after_dispatch(self):
        self.d.error = RuntimeError("process interrupted")
        with self.assertRaises(RuntimeError):
            self.run_cmd()
        self.assertEqual(self.run_cmd()["state"], "unknown")
        self.assertEqual(self.d.clicks, 1)

    def test_direct_paid_survives_restart(self):
        self.d.after = SUCCESS
        result = self.run_cmd()
        self.assertEqual((result["state"], result["paid_cents"]), ("paid", 948))
        self.d.page = DETAIL
        self.assertEqual(self.run_cmd("receipt"), result)
        self.assertEqual(self.run_cmd(), result)
        self.assertEqual(self.d.clicks, 1)

    def test_merchant_delivery_detail_can_dispatch_once(self):
        self.d.page = DETAIL[:2] + [node("示例楼，商家自送 约49分钟", "AXButton")] + DETAIL[3:]
        result = self.run_cmd()
        self.assertEqual(result["state"], "unknown")
        self.assertEqual(self.d.clicks, 1)

    def test_pending_then_paid_same_order(self):
        self.run_cmd()
        when = datetime.now(timezone.utc).isoformat()
        self.d.page = [node("订单详情"), node("订单编号：TEST123"), node("配送至：示例楼"), node("试验拿铁"),
                       node(Q["selected"]), node("下单时间：" + when), node("订单状态：待付款")]
        self.assertEqual(self.run_cmd()["state"], "awaiting_payment")
        self.d.page[-1] = node("订单状态：已付款")
        self.assertEqual(self.run_cmd("receipt")["state"], "paid")
        self.assertEqual(self.d.clicks, 1)

    def test_old_order_or_wrong_destination_never_paid(self):
        self.run_cmd()
        for dest, age in (("别处", 0), ("示例楼", 86400)):
            when = (datetime.now(timezone.utc) - timedelta(seconds=age)).isoformat()
            self.d.page = [node("订单详情"), node("订单编号：TEST123"), node("配送至：" + dest),
                           node("试验拿铁"), node(Q["selected"]), node("下单时间：" + when), node("订单状态：已付款")]
            self.assertEqual(self.run_cmd("receipt")["state"], "unknown")

    def test_restart_at_home_opens_only_orders_and_reads_one_row(self):
        self.run_cmd()
        home = [node("首页", "AXButton"), node("我的订单", "AXButton")]
        listing = [node("全部订单"), dict(role="AXCell", path="w.row")]
        when = datetime.now(timezone.utc).isoformat()
        for i, label in enumerate(("试验拿铁", Q["selected"], "配送至：示例楼", "订单编号：TEST123",
                                   "下单时间：" + when, "订单状态：已付款")):
            listing.append(dict(node(label), path="w.row." + str(i)))
        self.d.page = home
        with patch.object(self.d, "press", create=True) as nav, patch.object(
                self.d, "wait", create=True, side_effect=lambda fn, code: fn(listing)):
            self.assertEqual(self.run_cmd()["state"], "paid")
            nav.assert_called_once_with(home[1])
        self.assertEqual(self.d.clicks, 1)

    def test_mismatch_or_existing_checkout_does_not_click(self):
        with JDDirect(self.d, self.path) as jd:
            for key in Q:
                with self.assertRaises(HandError):
                    jd.buy("test", io.StringIO(json.dumps(dict(Q, **{key:"wrong"}))))
            self.d.page = MIXED
            with self.assertRaises(HandError):
                jd.buy("test", io.StringIO(json.dumps(Q)))
        self.assertEqual(self.d.clicks, 0)

    def test_old_generic_button_route(self):
        d = Native("jd")
        with patch.object(d, "call") as raw:
            with self.assertRaisesRegex(HandError, "jd buy"):
                d.press(DETAIL[-1])
            raw.assert_not_called()
            d.press(node("返回", "AXButton"))
            raw.assert_called_once()
