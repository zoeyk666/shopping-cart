"""A synthetic unknown submission and a simulated native payment handshake."""
import json
from pathlib import Path
import tempfile
import unittest

from model import HandError, NotDispatched
from purchase import Purchase
from purchase_ax import PurchaseAX, order_ref
from test_purchase_ax import node


class Bridge:
    platform = "hema"

    def __init__(self):
        self.cents = 3730
        self.error = None
        self.fresh_signature = "demo-sheet"
        self.presses = self.ready = 0
        self.lost = False
        self.result = []
        self.current = []
        self.reserve_check = lambda: None

    def inspect_hema_quick(self, expected):
        if self.error or self.cents != expected:
            raise HandError(self.error or "quick_pay_mismatch", "fixture")
        return dict(total_cents=self.cents, window="demo-window", signature="demo-sheet")

    def commit_hema_quick(self, proof, reserve):
        self.ready += 1
        reserve()
        self.reserve_check()
        if proof["signature"] != self.fresh_signature:
            raise NotDispatched("stale_purchase", "")
        self.presses += 1
        self.current = self.result
        if self.lost:
            raise HandError("native_io_error", "")

    def snapshot(self):
        return self.current

    def press(self, row):
        raise AssertionError("the fixture has no navigable details or payment controls")

    def call(self, op, **params):
        assert op == "snapshot" and params == {"hema_result_window": "demo-window"}
        return self.snapshot()


def after_pay(heading="支付成功", amount="37.30", numbered=True):
    result = [node("w","AXWindow"), node("w.h","AXHeading",heading),
              node("w.s","AXStaticText","实付金额：￥" + amount)]
    if numbered:
        result.append(node("w.i","AXStaticText","订单编号：DEMO7300"))
    return result


class QuickTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = Bridge()
        self.p = Purchase(PurchaseAX(self.d), Path(tmp.name)/"db")
        self.addCleanup(self.p.db.close)
        self.p._operation("demo", create=True)
        quote = dict(items=[], total_cents=3730, payment_method="支付宝")
        with self.p.db:
            self.p.db.execute("UPDATE purchase_order SET quote=?,submitted_at=? WHERE id='demo'",
                              (json.dumps(quote),"2026-01-01T00:00:00+00:00"))
        self.p._reserve(self.p._key("demo","submit"))
        self.key = self.p._key("demo","pay")
        self.d.reserve_check = lambda: self.assertEqual(self.p.receipts.status(self.key), "unknown")

    def test_ready_and_single_success(self):
        ready = self.p.receipt("demo")
        self.assertEqual((ready["state"],ready["total_cents"],ready["payment_method"]),
                         ("ready_to_pay",3730,"支付宝默认支付顺序"))
        self.assertIsNone(self.p.receipts.status(self.key))
        self.d.result = after_pay()
        paid = self.p.pay("demo")
        self.assertEqual((paid["state"],paid["order_ref"]),("paid",order_ref("DEMO7300")))
        self.assertEqual(self.p.receipt("demo")["state"],"paid")
        self.assertEqual(self.p.pay("demo")["state"],"paid")
        self.assertEqual(self.d.presses,1)

    def test_direct_order_or_unnumbered_paid_result(self):
        self.d.result = after_pay("订单详情") + [node("w.st","AXStaticText","订单状态：已付款")]
        self.assertEqual(self.p.pay("demo")["order_ref"],order_ref("DEMO7300"))
        self.assertEqual(self.p.receipts.status(self.key),"confirmed")

    def test_unnumbered_result_proves_paid(self):
        self.d.result = after_pay(numbered=False)
        self.assertEqual((self.p.pay("demo")["state"],self.p._operation("demo")["order_ref"]),("paid",None))
        self.assertEqual(self.p.pay("demo")["state"],"paid")
        self.assertEqual(self.d.presses,1)

    def test_uncertain_response_is_read_only_across_reopen(self):
        self.d.result = after_pay()
        self.d.lost = True
        self.assertEqual(self.p.pay("demo")["state"],"unknown")
        with Purchase(PurchaseAX(self.d), self.p.path) as reopened:
            self.assertEqual(reopened.pay("demo")["state"],"unknown")
            self.assertEqual(reopened.receipt("demo")["state"],"unknown")
            self.assertIsNone(reopened._operation("demo")["order_ref"])
        self.assertEqual((self.d.ready,self.d.presses),(1,1))

    def test_wrong_amount_content_auth_or_position_never_dispatch(self):
        self.d.cents = 3830
        with self.assertRaises(HandError):
            self.p.pay("demo")
        self.d.cents = 3730
        for self.d.error in ("quick_pay_mismatch","authentication_required","final_control_unconfirmed",
                             "confirmation_caption_unavailable","quick_pay_page_required"):
            with self.assertRaises(HandError):
                self.p.pay("demo")
        self.assertIsNone(self.p.receipts.status(self.key))
        self.assertEqual((self.d.ready,self.d.presses),(0,0))

    def test_post_press_wrong_amount_cannot_bind(self):
        self.d.result = after_pay(amount="36.30")
        result = self.p.pay("demo")
        self.assertEqual(result["state"],"unknown")
        self.assertIsNone(self.p._operation("demo")["order_ref"])
        self.assertEqual(self.p.pay("demo")["state"],"unknown")
        self.assertEqual(self.d.presses,1)

    def test_change_after_reservation_has_no_dispatch(self):
        self.d.fresh_signature = "changed-sheet"
        with self.assertRaises(NotDispatched):
            self.p.pay("demo")
        self.assertIsNone(self.p.receipts.status(self.key))
        self.assertEqual((self.d.ready,self.d.presses), (1,0))

    def test_requires_this_unknown_submission_and_no_competing_continuation(self):
        with self.p.db:
            self.p.db.execute("INSERT INTO purchase_order(id,platform,submitted_at,quote) "
                              "SELECT 'other',platform,submitted_at,quote FROM purchase_order WHERE id='demo'")
        with self.assertRaisesRegex(HandError,"唯一"):
            self.p.pay("demo")
        with self.assertRaises(HandError):
            self.p.pay("other")
        with self.p.db:
            self.p.db.execute("UPDATE purchase_order SET submitted_at=NULL WHERE id='demo'")
        with self.assertRaises(HandError):
            self.p.pay("demo")
        self.assertEqual((self.d.ready,self.d.presses),(0,0))
