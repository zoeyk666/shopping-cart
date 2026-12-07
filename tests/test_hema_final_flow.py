"""Offline cart and confirmation samples; no Mac, credentials or ledger."""
from pathlib import Path
import tempfile
import unittest

from model import HandError
from purchase import Purchase
from purchase_ax import PurchaseAX
from test_hema_confirm import Confirmation, line, node as conf_node
from test_purchase_ax import Driver, checkout, hema_flat_cart, hema_product, node


APPLE = line("演示富士苹果4粒装 约680g", "约680g", "袋", 990)
APPLE["specs"] = ["4粒装", "约680g"]
TOAST = line("演示北海道吐司 210g 6片", "210g 6片", "袋", 650)


class BasketDriver(Driver):
    def __init__(self):
        super().__init__([])
        self.goods = [TOAST.copy(), TOAST.copy(), APPLE.copy()]
        self.selected = {0}
        self.blocked = True
        self.page = None
        self.ax_reveal_moves = False

    def snapshot(self):
        if self.page is not None:
            return self.page
        rows = hema_flat_cart()
        start = next(i for i,r in enumerate(rows) if r["path"] == "w.page.shop.product")
        end = next(i for i,r in enumerate(rows) if r["path"] == "w.page.shop.recs")
        entries = []
        for i, item in enumerate(self.goods):
            prefix = "w.page.shop.row"+str(i)
            for r in rows[start:end]:
                n = dict(r, path=r["path"].replace("w.page.shop.product", prefix))
                if n["path"].endswith(".name"): n["title"] = item["product"]
                if n["path"].endswith(".price"): n["title"] = f'￥{item["unit_price_cents"]/100:.2f}/{item["sales_unit"]}'
                if n["path"].endswith(".qty"): n.update(title="购买数量"+str(item["quantity"]), value=str(item["quantity"]))
                # Caption can remain stale after a row action; the global receipt still has to match.
                if n["path"].endswith(".check"): n.update(
                    title="商品选中按钮,"+("已选中" if i in self.selected and not any(a=="hema_cart_toggle" for a,_ in self.actions) else "未选中"),
                    hit=not(self.blocked and item["product"]==APPLE["product"]))
                entries.append(n)
        rows[start:end] = entries
        self.total = sum(self.goods[i]["unit_price_cents"]*self.goods[i]["quantity"] for i in self.selected)
        state = "未选中" if not self.selected else "已选中" if len(self.selected)==len(self.goods) else "部分选中"
        for r in rows:
            if r["path"] == "w.page.all": r["title"] = "全选按钮,"+state
            if r["path"] == "w.page.sum": r["title"] = f"合计:￥{self.total/100:.2f}"
        return rows

    open = snapshot

    def call(self, op, **req):
        assert req["expected_footer_cents"] == self.total
        if op == "hema_cart_scroll":
            assert req["expected_product"] == APPLE["product"] and req["scope_path"] == "w"
            assert req["ref"]["path"] == req["cart_row_path"]+".check"
            self.actions.append(("scroll", req["wheel"]))
            if self.ax_reveal_moves or req["wheel"]:
                self.blocked = False
            return
        assert op == "purchase_press" and req["proof"] and req["material_groups"]
        action, path = req["action"], req["ref"]["path"]
        self.actions.append((action,path))
        if action == "hema_cart_all":
            assert path == "w.page.all"
            self.selected = set() if self.selected==set(range(len(self.goods))) else set(range(len(self.goods)))
        elif action == "hema_cart_toggle":
            assert not self.blocked and path.endswith(".check")
            idx = int(req["cart_row_path"].split("row")[1])
            assert (req["expected_product"], req["expected_quantity"], req["expected_unit_price_cents"],
                    req["expected_sales_unit"]) == (self.goods[idx]["product"],self.goods[idx]["quantity"],
                    self.goods[idx]["unit_price_cents"], self.goods[idx]["sales_unit"])
            self.selected ^= {idx}
        elif action == "checkout":
            assert path == "w.page.next"
            assert [self.goods[i]["product"] for i in self.selected] == [APPLE["product"]]
            self.page = checkout()
        else:
            self.fail("no quantity change, submission or payment is allowed")

    def wait(self, observe, code, **kw):
        result = observe(self.snapshot())
        if not result:
            raise HandError(code, code)
        return result


def inline_page(item=APPLE):
    d = Confirmation()
    path = "w.page.content.3.0"
    d.home = [r for r in d.home if not r["path"].endswith(".3.open")]
    d.home += [d.boxfee, conf_node(path, "AXGenericElement",
        f'{item["product"]};总价:¥{item["unit_price_cents"]/100:.2f};数量:1{item["sales_unit"]}')]
    for r in d.home:
        if r["path"].endswith(".5.v"): r["desc"] = "¥%.2f"%(item["unit_price_cents"]/100)
        if r["path"].endswith(".6.s"): r["desc"] = "运费¥6.00元"
        if r["path"].endswith(".footer.total"): r["desc"] = "共1件合计:%.2f元"%((item["unit_price_cents"]+700)/100)
    return d


class FinalFlow(unittest.TestCase):
    def test_initial_parseable_frame_missing_target_is_rechecked_before_action(self):
        class Mounting(BasketDriver):
            def open(self):
                rows = self.snapshot()
                return [r for r in rows if not r["path"].startswith("w.page.shop.row2")]
        d=Mounting()
        d.selected.clear()
        d.blocked=False
        PurchaseAX(d)._choose_items([APPLE])
        self.assertEqual(d.actions,[("hema_cart_toggle","w.page.shop.row2.check"),("checkout","w.page.next")])

    def test_partial_tree_normalizes_global_footer_then_waits_for_real_reloaded_rows(self):
        class Partial(BasketDriver):
            def __init__(self, persistent):
                super().__init__()
                self.goods = [APPLE.copy(),line("演示冰酪 400g","400g","盒",2690)]
                self.selected, self.blocked = {1}, False
                self.reopened, self.pending, self.persistent = False, 0, persistent
            def press(self, r):
                self.actions.append(("press",r["path"]))
                if r["path"]=="w.page.back":
                    assert self.total==0 and not self.reopened
                    self.page=hema_product(True)+[node("w.head.cart","AXButton","4购物车")]
                else:
                    assert r["path"]=="w.head.cart"
                    self.page, self.reopened, self.pending = None, True, 2
                    self.goods += [TOAST.copy(),line("演示蛋糕 300g","300g","盒",1990)]
            def snapshot(self):
                rows = super().snapshot()
                if self.page is not None: return rows
                if not self.reopened and self.selected:
                    # The global footer includes the hidden 6.50+19.90 as well.
                    self.total += 2640
                    next(r for r in rows if r["path"]=="w.page.sum")["title"]="合计:￥%.2f"%(self.total/100)
                if self.reopened and (self.pending or self.persistent):
                    if self.pending: self.pending-=1
                    return [r for r in rows if r["path"]!="w.page.shop.row0.qty"]
                return rows
            open=snapshot
            def wait(self, observe, code, **kw):
                for _ in range(5):
                    value = observe(self.snapshot())
                    if value: return value
                raise HandError(code,code)
        for persistent in (False,True):
            d=Partial(persistent)
            if persistent:
                with self.assertRaises(HandError):
                    PurchaseAX(d)._choose_items([APPLE])
            else:
                PurchaseAX(d)._choose_items([APPLE])
            self.assertEqual(d.actions[:4],[("hema_cart_all","w.page.all"),("hema_cart_all","w.page.all"),
                                            ("press","w.page.back"),("press","w.head.cart")])
            self.assertEqual(d.actions[4:],[] if persistent else [("hema_cart_toggle","w.page.shop.row0.check"),
                                                                  ("checkout","w.page.next")])

    def test_unavailable_old_row_with_embedded_apple_recommendation(self):
        class Inventory(BasketDriver):
            def snapshot(self):
                rows = super().snapshot()
                if self.page is not None: return rows
                prefix = "w.page.shop.old"
                pos = next(i for i,r in enumerate(rows) if r["path"]=="w.page.shop.row0")
                old = [node(prefix,"AXGroup"),node(prefix+".check","AXGenericElement","商品选中按钮,未选中"),
                    node(prefix+".name","AXGenericElement","演示老蛋糕 300g"),node(prefix+".p","AXGenericElement","￥19.9/盒"),
                    node(prefix+".when","AXStaticText","预计今日\r 20:00可售"),
                    node(prefix+".replacement","AXGenericElement","全红富士苹果4粒装 约1.1kg"),
                    node(prefix+".replacementPrice","AXGenericElement","￥29.90/盒")]
                if self.bad in ("selected","recovers","replacement_only"): old[1]["title"]="商品选中按钮,已选中"
                if self.bad=="available": old[4]["title"]="本周好物推荐"
                if self.bad=="qty": old.append(node(prefix+".q","AXTextField","购买数量1",value="1"))
                if self.bad=="plus": old.append(node(prefix+".plus","AXButton","增加, 按钮"))
                if self.bad=="conflict": old[1]["selected"]=True
                if self.bad=="recovers" and not getattr(self,"global_clear",False):
                    # The globally selected old 19.90 row is absent from the valid sale lines.
                    self.total += 1990
                    next(r for r in rows if r["path"]=="w.page.sum")["title"]="合计:￥%.2f"%(self.total/100)
                    next(r for r in rows if r["path"]=="w.page.all")["title"]="全选按钮,"+(
                        "已选中" if self.selected else "部分选中")
                return rows[:pos]+old+rows[pos:]
            open=snapshot
            def call(self,op,**req):
                old = bool(self.selected)
                super().call(op,**req)
                if self.bad=="recovers" and req.get("action")=="hema_cart_all" and old and not self.selected:
                    self.global_clear = True
            def press(self,ref):
                self.actions.append(("press",ref["path"]))
                if ref["path"]=="w.page.back":
                    assert self.total==0
                    self.page=hema_product(True)+[node("w.top.cart","AXButton","2购物车")]
                else:
                    assert ref["path"]=="w.top.cart"
                    self.page=None
                    if self.bad=="recovers": self.bad=None
        for bad in (None,"selected","available","qty","plus","conflict","recovers","replacement_only"):
            d=Inventory()
            d.goods=[APPLE.copy()]
            d.selected.clear()
            d.blocked=False
            d.bad=bad
            ax=PurchaseAX(d)
            with self.subTest(bad=bad):
                if bad is None:
                    self.assertEqual([i["product"] for i in ax.cart()["items"]],[APPLE["product"]])
                    ax._choose_items([APPLE])
                    self.assertEqual(d.actions,[("hema_cart_toggle","w.page.shop.row0.check"),("checkout","w.page.next")])
                elif bad=="recovers":
                    ax._choose_items([APPLE])
                    self.assertEqual(d.actions,[("hema_cart_all","w.page.all"),("hema_cart_all","w.page.all"),
                                      ("press","w.page.back"),("press","w.top.cart"),("hema_cart_toggle","w.page.shop.row0.check"),
                                      ("checkout","w.page.next")])
                else:
                    target = (line("全红富士苹果4粒装 约1.1kg","约1.1kg","盒",2990)
                              if bad=="replacement_only" else APPLE)
                    with self.assertRaises(HandError):
                        ax._choose_items([target])
                    self.assertEqual(d.actions, [("press","w.page.back"),("press","w.top.cart")]
                                     if bad in ("selected","conflict") else [])

    def test_contradictory_zero_reopens_same_cart_and_rebinds_once(self):
        class StaleMapping(BasketDriver):
            def __init__(self, failure=None):
                super().__init__()
                self.failure = failure
                self.blocked = False
                self.loaded_again = False
            def snapshot(self):
                rows = super().snapshot()
                if self.page is None and (not self.loaded_again or self.failure == "still_stale"):
                    next(r for r in rows if r["path"]=="w.page.shop.row1.check")["title"] = "商品选中按钮,已选中"
                return rows
            open = snapshot
            def press(self, ref):
                self.actions.append(("press",ref["path"]))
                if ref["path"]=="w.page.back":
                    assert self.total==0 and not self.loaded_again
                    self.page = hema_product(True) + [node("w.top.cart","AXButton","3购物车")]
                else:
                    assert self.page is not None and ref["path"]=="w.top.cart"
                    self.loaded_again, self.page = True, None
                    self.goods = [self.goods[2],self.goods[0],self.goods[1]]
                    if self.failure=="changed":
                        self.goods[1]["quantity"] = 2
        for failure in (None,"still_stale","changed"):
            d = StaleMapping(failure)
            with self.subTest(failure=failure):
                if failure is None:
                    PurchaseAX(d)._choose_items([APPLE])
                    self.assertEqual(d.actions[-2:],[("hema_cart_toggle","w.page.shop.row0.check"),("checkout","w.page.next")])
                else:
                    with self.assertRaises(HandError):
                        PurchaseAX(d)._choose_items([APPLE])
                    self.assertNotIn("hema_cart_toggle",[action for action,_ in d.actions])
                self.assertEqual([p for a,p in d.actions if a=="press"],["w.page.back","w.top.cart"])

    def test_exact_mixed_selection_goes_directly_to_preview(self):
        class Correct(BasketDriver):
            def snapshot(self):
                rows = super().snapshot()
                if self.page is None:
                    next(r for r in rows if r["path"]=="w.page.shop.row2.check")["title"]="商品选中按钮,已选中"
                return rows
            open = snapshot
        d = Correct()
        d.selected = {2}
        PurchaseAX(d)._choose_items([APPLE])
        self.assertEqual(d.actions,[("checkout","w.page.next")])

    def test_checkbox_repaint_then_read_exact_delta_or_fail_on_stable_conflict(self):
        class Repaint(BasketDriver):
            def __init__(self, outcome):
                super().__init__()
                self.outcome = outcome
                self.frames = []
                self.blocked = False
                self.selected = set()
                self.goods[0]["unit_price_cents"] = 1990
                self.reloaded = False
            def press(self, ref):
                self.actions.append(("press",ref["path"]))
                if ref["path"] == "w.page.back":
                    assert self.total == 0 and not self.reloaded
                    self.page = hema_product(True) + [node("w.top.cart","AXButton","3购物车")]
                else:
                    assert ref["path"]=="w.top.cart"
                    self.page, self.reloaded = None, True
                    self.goods.reverse()
            def call(self, op, **req):
                super().call(op, **req)
                if req.get("action") == "hema_cart_toggle":
                    blank = [node("w","AXWindow")]
                    footer_pending = blank + [node("w.title","AXHeading","购物车")]
                    self.frames = [blank, footer_pending]
                    if self.outcome != "right" and not (self.outcome=="fixed" and self.reloaded):
                        self.selected = {2 if self.reloaded else 0}  # Received ￥19.90 instead of the apple's ￥9.90.
                        self.frames.append(super().snapshot())
                        if self.outcome == "transient":
                            self.selected = {2}
            def wait(self, observe, code, **kw):
                for _ in range(7):
                    page = self.frames.pop(0) if self.frames else self.snapshot()
                    observed = observe(page)
                    if observed:
                        return observed
                raise HandError(code,code)
        for outcome in ("right","transient","fixed","wrong"):
            d = Repaint(outcome)
            with self.subTest(outcome=outcome):
                if outcome=="wrong":
                    with self.assertRaises(HandError) as error:
                        PurchaseAX(d)._choose_items([APPLE])
                    self.assertEqual(error.exception.code,"cart_selection_mismatch")
                    self.assertEqual([p for a,p in d.actions if a=="hema_cart_toggle"],
                                     ["w.page.shop.row2.check","w.page.shop.row0.check"])
                    self.assertEqual([a for a,p in d.actions].count("checkout"),0)
                    self.assertEqual([a for a,p in d.actions].count("press"),2)
                elif outcome=="fixed":
                    PurchaseAX(d)._choose_items([APPLE])
                    self.assertEqual([p for a,p in d.actions if a=="hema_cart_toggle"],
                                     ["w.page.shop.row2.check","w.page.shop.row0.check"])
                    self.assertEqual(d.actions[-1],("checkout","w.page.next"))
                else:
                    PurchaseAX(d)._choose_items([APPLE])
                    self.assertEqual(d.actions,[("hema_cart_toggle","w.page.shop.row2.check"),("checkout","w.page.next")])

    def test_reorders_after_reset_reveal_and_each_quantity_adjustment(self):
        class SortOnChange(BasketDriver):
            def rotate(self):
                self.goods = self.goods[1:] + self.goods[:1]
                self.selected = {(i-1) % len(self.goods) for i in self.selected}
            def call(self, op, **req):
                if req.get("action") == "hema_cart_quantity":
                    i = int(req["cart_row_path"].split("row")[1])
                    self.assert_bound(req, i)
                    self.goods[i]["quantity"] += req["step"]
                    self.actions.append(("quantity", i))
                else:
                    if op == "hema_cart_scroll":
                        self.assert_bound(req, int(req["cart_row_path"].split("row")[1]))
                    super().call(op, **req)
                if req.get("action") != "checkout":
                    self.rotate()
            def assert_bound(self,req,i):
                assert self.goods[i]["product"] == req["expected_product"] == APPLE["product"]
                assert self.goods[i]["quantity"] == req["expected_quantity"]
        d = SortOnChange()
        d.goods += [line("演示蛋糕 300g","300g","盒",1850)]
        d.goods[2]["quantity"] = 3
        PurchaseAX(d)._choose_items([APPLE])
        self.assertEqual([a for a in d.actions if a[0]=="quantity"],[("quantity",0),("quantity",3)])
        self.assertEqual([a[0] for a in d.actions], ["hema_cart_all","hema_cart_all","quantity","quantity",
                        "scroll","scroll","hema_cart_toggle","checkout"])
        self.assertEqual(sorted(i["quantity"] for i in d.goods),[1,1,1,1])
    def test_use_current_from_mixed_cart_to_inline_quote(self):
        class FullFlow(BasketDriver):
            def call(self, op, **req):
                super().call(op, **req)
                if req.get("action") == "checkout":
                    self.page = inline_page().home
        d = FullFlow()
        with tempfile.TemporaryDirectory() as directory, Purchase(PurchaseAX(d), Path(directory)/"state.db") as p:
            result = p.checkout("demo-apple", [APPLE], "公司", "as_shown", use_current=True)
            quote = result["quote"]
            self.assertEqual([i["product"] for i in quote["items"]], [APPLE["product"]])
            self.assertEqual(quote["total_cents"], 1690)
            self.assertEqual([a for a in d.actions if a[0]=="checkout"], [("checkout","w.page.next")])
            before = list(d.actions)
            p.checkout("demo-apple", [APPLE], "公司", "as_shown", use_current=True)
            self.assertEqual(d.actions, before)

    def test_mixed_duplicate_and_stale_flags_reset_then_only_bound_row(self):
        d = BasketDriver()
        # Collision: the old and intended subtotals are initially identical.
        d.goods[0]["unit_price_cents"] = d.goods[1]["unit_price_cents"] = 990
        PurchaseAX(d)._choose_items([APPLE])
        self.assertEqual(d.actions,[("hema_cart_all","w.page.all"),("hema_cart_all","w.page.all"),
            ("scroll",False),("scroll",True),("hema_cart_toggle","w.page.shop.row2.check"),
            ("checkout","w.page.next")])
        self.assertEqual([i["quantity"] for i in d.goods],[1,1,1])

    def test_zero_baseline_and_ambiguous_target(self):
        d = BasketDriver()
        d.selected.clear()
        d.blocked = False
        PurchaseAX(d)._choose_items([APPLE])
        self.assertEqual(d.actions,[("hema_cart_toggle","w.page.shop.row2.check"),("checkout","w.page.next")])
        for wrong in [TOAST, dict(APPLE, sales_unit="盒"), dict(APPLE,specs=["4粒装"]), dict(APPLE,unit_price_cents=980)]:
            d = BasketDriver()
            with self.assertRaises(HandError): PurchaseAX(d)._choose_items([wrong])
            self.assertFalse(d.actions)

    def test_missing_or_unexpected_ack_not_replayed(self):
        for broken in ["no_delta","row_swap","unrelated_quantity","lost_duplicate"]:
            class Wrong(BasketDriver):
                def call(self, op, **req):
                    super().call(op, **req)
                    if req.get("action") == "hema_cart_toggle":
                        if broken=="no_delta": self.selected.clear()
                        if broken=="row_swap": self.goods[1],self.goods[2] = self.goods[2],self.goods[1]
                        if broken=="unrelated_quantity": self.goods[0]["quantity"] = 3
                        if broken=="lost_duplicate":
                            self.goods.pop(0)
                            self.selected = {i-1 for i in self.selected}
            d = Wrong()
            d.selected.clear()
            d.blocked=False
            with self.subTest(broken=broken), self.assertRaises(HandError):
                PurchaseAX(d)._choose_items([APPLE])
            self.assertEqual(d.actions,[("hema_cart_toggle","w.page.shop.row2.check")])

    def test_inline_confirm_exact_item_costs_destination_and_no_taps(self):
        for item in (APPLE,TOAST):
            d = inline_page(item)
            heading = next(r for r in d.home if r["path"].endswith(".h"))
            heading.update(hit=False,role="AXGenericElement")
            ax = PurchaseAX(d)
            self.assertEqual(ax._wait_page("checkout")[0]["path"],"w")
            q, ctx = ax.current_confirmation([item], "公司")
            self.assertEqual((q["items"][0]["product"], q["items"][0]["quantity"], q["goods_cents"],
                q["shipping"]["fee_cents"], q["packing_cents"], q["total_cents"]),
                (item["product"], 1, item["unit_price_cents"],600,100,item["unit_price_cents"]+700))
            self.assertEqual(q["payment_method"],"支付宝")
            self.assertEqual(len(q["address_ref"]),64)
            self.assertEqual(d.clicks,[])
            self.assertIsNone(ctx["opener"])
            with self.assertRaises(HandError):
                PurchaseAX(d).current_confirmation([item], "公司", "not-the-bound-address")

    def test_inline_confirm_rejects_wrong_item_even_at_same_total(self):
        for broken in ["name","qty","unit","price","extra","location","total","fee","pack"]:
            d = inline_page()
            item = next(r for r in d.home if r["path"].endswith(".3.0"))
            if broken in {"name","qty","unit","price"}:
                x,y = {"name":("演示富士苹果","另一款梨"),"qty":("1袋","2袋"),"unit":("1袋","1盒"),"price":("9.90","9.80")}[broken]
                item["desc"] = item["desc"].replace(x,y)
            if broken=="extra": d.home.append(dict(item,path="w.page.content.3.1"))
            if broken=="location": item["path"] = "w.page.content.ad.1"
            if broken=="total": next(r for r in d.home if r["path"].endswith(".footer.total"))["desc"]="共1件合计:16.89元"
            if broken=="fee": next(r for r in d.home if r["path"].endswith(".6.s"))["desc"]="运费¥5.00元"
            if broken=="pack": d.boxfee["desc"] = "环保包装费￥0.90元"
            with self.subTest(broken=broken), self.assertRaises(HandError):
                PurchaseAX(d).current_confirmation([APPLE],"公司")
            self.assertFalse(d.clicks)
