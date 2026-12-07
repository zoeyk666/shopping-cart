import copy
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest

from model import HandError, NotDispatched
from purchase import Purchase


def item(title="示例杯", sku="blue", quantity=1):
    return dict(product=title, specs=["蓝色"], item_id="demo001", sku_id=sku,
                quantity=quantity, unit_price_cents=590)


class Shop:
    platform = "taobao"

    def __init__(self):
        self.items = []
        self.quote = None
        self.detail = None
        self.add_count = self.submit_count = self.pay_count = 0
        self.add_error = self.submit_error = self.pay_error = None
        self.payment_state = "payable"
        self.payment_ref = "channel-line"
        self.foreign_line = None
        self.direct_ref = None
        self.checkout_ref = None
        self.continue_pending = False
        self.continue_count = 0
        self.submission_failure_result = None

    def cart(self):
        return dict(items=copy.deepcopy(self.items))

    def add(self, line, before_dispatch):
        before_dispatch()
        if self.add_error == "not_sent":
            raise NotDispatched("stale_purchase", "")
        self.add_count += 1
        if self.add_error == "delayed":
            raise HandError("native_io_error", "")
        self.items.append(dict(line, selected=True))
        if self.add_error:
            raise HandError("native_io_error", "")

    def continue_add(self, line):
        if not self.continue_pending:
            raise NotDispatched("add_sheet_unconfirmed", "")
        self.continue_count += 1
        self.continue_pending = False
        self.items.append(dict(line, selected=True))
        return {"dispatched": True}

    def checkout(self, lines, alias, delivery):
        self.quote = dict(items=copy.deepcopy(lines), address_alias=alias, address_ref="place-hash",
                          delivery="次日08:00-09:00", total_cents=790, payment_method="银行卡",
                          payment_ref="channel-line")
        if self.foreign_line:
            self.quote["items"].append(self.foreign_line)
        if self.checkout_ref:
            self.quote["checkout_ref"] = self.checkout_ref
        return copy.deepcopy(self.quote)

    def read_checkout(self, alias, address_ref=None):
        assert self.quote["address_alias"] == alias
        return copy.deepcopy(self.quote)

    def submit_once(self, quote, before_dispatch):
        if self.submit_error == "preflight":
            raise HandError("authentication_required", "")
        assert self.read_checkout(quote["address_alias"]) == quote
        before_dispatch()
        if self.submit_error == "not_sent":
            raise NotDispatched("stale_purchase", "")
        self.submit_count += 1
        if self.submit_error == "crash":
            raise SystemExit("process lost immediately after click")
        if self.submit_error == "unknown":
            raise HandError("order_unconfirmed", "")
        return dict(order_ref=self.direct_ref) if self.direct_ref else None

    def receipt(self, quote):
        return copy.deepcopy(self.detail)

    def submission_failure(self, quote):
        return copy.deepcopy(self.submission_failure_result)

    def read_payment(self, ref):
        return dict(order_ref=ref, state=self.payment_state, total_cents=790,
                    payment_method="银行卡", payment_ref=self.payment_ref)

    def pay_once(self, payment, before_dispatch):
        assert payment["payment_ref"] == self.payment_ref
        before_dispatch()
        if self.pay_error == "not_sent":
            raise NotDispatched("stale_purchase", "")
        self.pay_count += 1
        if self.pay_error:
            raise HandError("authentication_required", "")

    def order(self, when=None, ref="order-A"):
        self.detail = dict(self.quote, order_ref=ref, status="待支付", paid=False)
        if when:
            self.detail["placed_at"] = when.isoformat()


class HumanHema(Shop):
    platform = "hema"
    continuous_add = True

    def __init__(self):
        super().__init__()
        self.cart_reads = 0

    def cart(self):
        self.cart_reads += 1
        return super().cart()

    def add(self, line, before_dispatch):
        before_dispatch()
        before = len(self.items)
        self.add_count += 1
        self.items.append(dict(line, selected=True))
        return {"before_count":before,"after_count":before + 1}


class CurrentTaobao(Shop):
    def enter_current_confirmation(self, items):
        self.entered = copy.deepcopy(items)

    def current_confirmation(self, items, alias, address_ref=None):
        self.quote = dict(items=copy.deepcopy(items), address_alias=alias, address_ref="home-address-hash",
                          address_mode="use_current", delivery="预计后天送达", total_cents=790,
                          payment_method="支付宝", payment_ref="alipay-line")
        if address_ref is not None and address_ref != self.quote["address_ref"]:
            raise HandError("destination_unconfirmed", "")
        return copy.deepcopy(self.quote), {}


class PurchaseTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "orders.db"
        self.shop = Shop()

    def open(self):
        return Purchase(self.shop, self.path)

    def test_add_lost_reply_reuses_cart_and_preserves_unrelated_items(self):
        original = dict(item("无关商品", "old-sku", 3), item_id="other-item", sku_id=None,
                        unit_price_cents=None, specs=[], selected=False)
        self.shop.items = [original.copy()]
        with self.open() as p:
            self.shop.add_error = "not_sent"
            with self.assertRaises(NotDispatched):
                p.add("one", item())
            self.shop.add_error = "delayed"
            self.assertEqual(p.add("one", item())["state"], "unknown")
        with self.open() as p:
            # A fresh cart still shows zero, so one same-operation retry may
            # converge this reversible cart state to quantity one.
            self.shop.add_error = None
            self.assertEqual(p.add("one", item())["state"], "confirmed")
            self.assertEqual(p.add("one", item())["state"], "confirmed")
            with self.assertRaises(HandError):
                p.add("one", item(quantity=2))
            self.assertEqual(self.shop.add_count, 2)
            self.assertEqual(p.cart()["items"][0], original)
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)

    def test_taobao_cart_retries_follow_target_state_and_submit_rules_are_unchanged(self):
        with self.open() as p:
            self.shop.add_error = "delayed"
            self.assertEqual(p.add("bounded", item())["state"], "unknown")
            self.assertEqual(p.add("bounded", item())["state"], "unknown")
            self.assertEqual(p.add("bounded", item())["state"], "unknown")
            self.assertEqual(p.add("bounded", item())["state"], "unknown")
            self.assertEqual(p.add("bounded", item())["state"], "unknown")
            self.assertEqual(p.add("bounded", item())["state"], "unknown")
            self.assertEqual(self.shop.add_count, 6)
            row = p.db.execute("SELECT retry_count FROM purchase_add WHERE op='bounded'").fetchone()
            self.assertEqual(row["retry_count"], 5)

    def test_taobao_unknown_continues_exact_confirmation_sheet_before_cart(self):
        with self.open() as p:
            self.shop.add_error = "delayed"
            self.assertEqual(p.add("sheet", item())["state"], "unknown")
            self.shop.continue_pending = True
            result = p.add("sheet", item())
            self.assertEqual(result["state"], "confirmed")
            self.assertEqual((self.shop.add_count, self.shop.continue_count), (1, 1))

    def test_exact_taobao_sku_tolerates_extra_cart_display_specs(self):
        wanted = item("演示收纳盒", "sku-exact")
        actual = dict(wanted, specs=["S", "蓝色[标准款]"], selected=False)
        self.assertEqual(Purchase._cart_quantity({"items": [actual]}, wanted), 1)

    def test_hema_adds_continuously_and_opens_cart_only_at_checkout(self):
        shop = HumanHema()
        first = dict(item("吐司", "toast"), item_id=None, sku_id=None, specs=["210g 6片"])
        second = dict(item("酸奶", "yogurt"), item_id=None, sku_id=None, specs=["100g*4"])
        with Purchase(shop, self.path) as purchase:
            noticed = purchase.add("breakfast", first)
            self.assertEqual((noticed["cart_badge_after"], noticed["state"]), (1, "pending_cart_check"))
            self.assertEqual(purchase.add("breakfast",first)["state"], "pending_cart_check")
            self.assertEqual(shop.add_count, 1)
            self.assertEqual(purchase.add("breakfast", second)["cart_badge_after"], 2)
            self.assertEqual(shop.cart_reads, 0)
            quote = purchase.checkout("breakfast", [first, second], "公司", "as_shown")
            self.assertEqual(shop.cart_reads, 1)
            self.assertEqual(len(quote["quote"]["items"]), 2)

    def test_taobao_can_bind_an_explicitly_verified_current_checkout_address(self):
        shop = CurrentTaobao()
        with Purchase(shop, self.path) as purchase:
            result = purchase.checkout("home", [item()], "家", "as_shown", use_current=True)
            self.assertEqual(result["state"], "previewed")
            self.assertEqual(result["quote"]["address_mode"], "use_current")
            self.assertEqual(result["quote"]["address_ref"], "home-address-hash")
            saved = purchase.db.execute("SELECT intent,quote FROM purchase_order WHERE id='home'").fetchone()
            self.assertIn('"use_current":true', saved["intent"])
            self.assertIn('"address_mode":"use_current"', saved["quote"])

    def test_explicit_native_submit_failure_releases_only_that_attempt(self):
        self.shop.items = [item()]
        with self.open() as purchase:
            purchase.checkout("expired", [item()], "家")
            self.shop.submit_error = "unknown"
            self.shop.submission_failure_result = {"reason": "expired_checkout"}
            result = purchase.submit("expired")
            self.assertEqual((result["state"], result["retryable"]), ("failed", True))
            row = purchase.db.execute("SELECT submitted_at FROM purchase_order WHERE id='expired'").fetchone()
            self.assertIsNone(row["submitted_at"])
            self.assertIsNone(purchase.receipts.status(purchase._key("expired", "submit")))
            self.shop.submit_error = None
            self.shop.submission_failure_result = None
            retry = purchase.submit("expired")
            self.assertEqual(retry["state"], "unknown")
            self.assertEqual(self.shop.submit_count, 2)

    def test_preview_and_submit_bind_all_order_facts_without_touching_extra_items(self):
        self.shop.items = [item()]
        with self.open() as p:
            self.shop.foreign_line = item("额外商品", "unrelated")
            with self.assertRaises(HandError) as e:
                p.checkout("A", [item()], "家")
            self.assertEqual(e.exception.code, "checkout_mismatch")
            self.shop.foreign_line = None
            q = p.checkout("A", [item()], "家")
            self.assertEqual(q["quote"]["total_cents"], 790)
            self.assertNotIn("payment_ref", q["quote"])
            self.assertNotIn("address_ref", q["quote"])
            with self.assertRaises(HandError):
                p.checkout("A", [item()], "另一地点")
            for key, different in (("payment_ref", "different-card"), ("address_ref", "different-place"),
                                   ("total_cents", 800), ("items", [item(quantity=2)]),
                                   ("delivery", "立即配送"), ("payment_method", "余额")):
                old = self.shop.quote[key]
                self.shop.quote[key] = different
                with self.subTest(key=key), self.assertRaises(HandError) as e:
                    p.submit("A")
                self.assertEqual(e.exception.code, "quote_changed")
                if key == "address_ref":
                    with self.assertRaises(HandError):
                        p.checkout("A", [item()], "家")
                self.shop.quote[key] = old
            self.shop.quote.update(total_cents=830, delivery="次日09:00-10:00")
            updated = p.checkout("A", [item()], "家")
            self.assertTrue(updated["refreshed"])
            self.assertEqual((updated["previous_total_cents"], updated["quote"]["total_cents"]), (790, 830))
            self.shop.submit_error = "preflight"
            with self.assertRaises(HandError) as e:
                p.submit("A")
            self.assertEqual(e.exception.code, "authentication_required")
            self.assertEqual(self.shop.submit_count, 0)
            self.shop.submit_error = "not_sent"
            with self.assertRaises(NotDispatched):
                p.submit("A")
            # A pre-click price/auth error has not consumed the one real click.
            self.shop.submit_error = "unknown"
            self.assertEqual(p.submit("A")["state"], "unknown")
            self.assertEqual(self.shop.submit_count, 1)

    def test_restart_concurrent_submit_alt_id_and_old_order_cannot_duplicate(self):
        self.shop.items = [item()]
        self.shop.checkout_ref = "same-checkout"
        with self.open() as p:
            p.checkout("A", [item()], "家")
            p.checkout("B", [item()], "家")
        self.shop.order(datetime.now(timezone.utc) - timedelta(days=1), ref="old")
        self.shop.detail.pop("checkout_ref")
        self.shop.submit_error = "crash"
        with self.open() as p, self.assertRaises(SystemExit):
            p.submit("A")

        def run(op):
            with self.open() as p:
                try:
                    return p.submit(op)["state"]
                except HandError as exc:
                    return exc.code

        with ThreadPoolExecutor(max_workers=3) as pool:
            self.assertEqual(list(pool.map(run, ["A", "B", "A"])),
                             ["unknown", "previous_order_unknown", "unknown"])
        self.assertEqual(self.shop.submit_count, 1)
        with self.open() as p:
            self.shop.order(datetime.now(timezone.utc), ref="manually-created")
            self.shop.detail.pop("checkout_ref")
            self.assertEqual(p.receipt("A")["state"], "unknown")
            with self.assertRaises(HandError) as e:
                p.pay("A")
            self.assertEqual(e.exception.code, "confirmed_order_required")
            self.shop.order(datetime.now(timezone.utc), ref="order-A")
            read = p.receipt("A")
            self.assertEqual((read["state"], read["detail"]["order_ref"]), ("confirmed", "order-A"))
            with self.assertRaises(HandError) as e:
                p.submit("B")
            self.assertEqual(e.exception.code, "checkout_already_attempted")
            self.assertEqual(self.shop.submit_count, 1)

    def test_separate_payment_is_bound_and_single_dispatch_after_uncertain_auth(self):
        self.shop.items = [item()]
        self.shop.direct_ref = "order-A"
        with self.open() as p:
            p.checkout("A", [item()], "家")
            self.shop.order(ref="order-A")
            self.assertEqual(p.submit("A")["state"], "confirmed")
            self.shop.payment_state = "authentication_required"
            with self.assertRaises(HandError) as e:
                p.pay("A")
            self.assertEqual(e.exception.code, "authentication_required")
            self.shop.payment_state = "payable"
            self.shop.payment_ref = "changed-card"
            with self.assertRaises(HandError) as e:
                p.pay("A")
            self.assertEqual(e.exception.code, "payment_mismatch")
            self.shop.payment_ref = "channel-line"
            self.shop.pay_error = "not_sent"
            with self.assertRaises(NotDispatched):
                p.pay("A")
            self.shop.pay_error = "after_click"
            self.assertEqual(p.pay("A")["state"], "unknown")
        with self.open() as p:
            self.assertEqual(p.pay("A")["state"], "unknown")
            self.shop.detail.update(paid=True, status="已付款")
            self.assertEqual(p.pay("A")["state"], "paid")
            self.assertEqual(self.shop.pay_count, 1)

    def test_two_selected_skus_share_operation_without_mutating_unrelated_row(self):
        other = dict(item("原车其他商品"), item_id=None, sku_id=None, specs=[],
                     unit_price_cents=None, selected=False)
        first = item("测试甲", "sku-a")
        second = dict(item("测试乙", "sku-b"), item_id="demo002")
        self.shop.items = [other.copy()]
        with self.open() as p:
            self.assertEqual(p.add("pair", first)["state"], "confirmed")
            # An incomplete *possible* match cannot be interpreted as zero in cart.
            self.shop.items.append(dict(second, product="同商品的截短标题", sku_id=None, specs=[], selected=False))
            with self.assertRaises(HandError) as e:
                p.add("pair", second)
            self.assertEqual(e.exception.code, "cart_item_unconfirmed")
            self.shop.items.pop()
            self.assertEqual(p.add("pair", second)["state"], "confirmed")
            checkout = p.checkout("pair", [first, second], "家")
            self.assertEqual(len(checkout["quote"]["items"]), 2)
            self.assertEqual(self.shop.items[0], other)
