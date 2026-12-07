// Pure native proof checks. No real application, AXPress, or mouse events.
let fake = AXUIElementCreateSystemWide()
func n(_ p: String, _ role: String, _ name: String) -> Item {
    Item(element:fake,row:["path":p,"role":role,"desc":name,"enabled":true,"box":[0,0,150,30]])
}
let fakeAddress = "演示地址"
let hash = SHA256.hash(data:Data(fakeAddress.utf8)).map{String(format:"%02x",$0)}.joined()
let demoLines: [(String,String,Int)] = [("演示吐司","袋",650),("演示酸奶","组",1990),("演示苹果","袋",990)]
let q: Object = ["address_mode":"use_current","address_ref":hash,"goods_cents":3630,"packing_cents":100,
                 "shipping":["fee_cents":0],"total_cents":3730,"delivery":"今日 08:30-09:00送达","payment_method":"支付宝",
                 "items":demoLines.map { ["product":$0.0,"sales_unit":$0.1,"line_total_cents":$0.2,
                                          "quantity":1,"unit_price_cents":$0.2] as Object }]
let submitNode = n("w.page.footer.submit","AXGenericElement","提交订单")
let rows = [
    n("w","AXWindow","盒马"), n("w.page.heading","AXStaticText","确认订单"),
    n("w.page.body.0.a","AXGenericElement",fakeAddress),
    n("w.page.body.1.mode","AXGenericElement","配送,按钮,已选中"),
    n("w.page.body.2.slot","AXGenericElement","今日 08:30-09:00送达; ;点击可切换配送时间"),
    n("w.page.body.3.open","AXGenericElement","商品,共3件"), n("w.page.body.5.name","AXStaticText","商品金额"),
    n("w.page.body.5.amount","AXStaticText","¥36.30"), n("w.page.body.6.shipping","AXGenericElement","运费¥0.00元"),
    n("w.page.pay","AXStaticText","已选支付宝"), n("w.page.footer.total","AXGenericElement","共3件合计:37.30元"),submitNode]
let req: Object = ["scope_path":"w","action":"submit","binding":q,"expected_total_cents":3730,
                   "address_path":"w.page.body.0.a","ref":submitNode.row,
                   "item_labels":demoLines.map { "\($0.0);总价:¥" + String(format:"%.2f", Double($0.2)/100) + ";数量:1\($0.1)" },
                   "packing_label":"环保包装费￥1.00元","payment_label":"已选支付宝","proof":rows.filter{$0.row["path"] as? String != "w.page.body.0.a"}.map{$0.row}]
try verifyHemaOrder(req,rows,submitNode)
var simulatedPresses = 0
func simulate(_ next: Object, _ page: [Item], _ button: Item) {
    do { try recheckHemaOrder(req,next,page,button); simulatedPresses += 1 }
    catch { }
}
for (index,text) in [(2,"其他演示地址"),(3,"自提,按钮,已选中"),(4,"今日 09:00-09:30送达; ;点击可切换配送时间"),
                     (5,"商品,共2件"),(7,"¥35.30"),(8,"运费¥1.00元"),(9,"已选微信支付"),(10,"共3件合计:36.30元")] {
    var page = rows
    page[index] = n(page[index].row["path"] as! String,page[index].row["role"] as! String,text)
    simulate(req,page,submitNode)
}
var changed = req
changed["item_labels"] = ["商品不同;总价:¥36.30;数量:1组"]
simulate(changed,rows,submitNode)
changed = req; changed["packing_label"] = "环保包装费￥0.00元"
simulate(changed,rows,submitNode)
let wrong = n("w.page.ad.submit","AXGenericElement","提交订单")
changed = req; changed["ref"] = wrong.row
simulate(changed,Array(rows.dropLast())+[wrong],wrong)
precondition(simulatedPresses == 0)
simulate(req,rows,submitNode)
precondition(simulatedPresses == 1)
print("Hema confirmation footer, address, lines, amounts, delivery and payment proof: passed")
