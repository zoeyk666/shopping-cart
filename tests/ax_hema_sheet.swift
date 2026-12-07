// Swift-side phase checks on a synthetic tree. No UI actions or input events.
let stub = AXUIElementCreateSystemWide()
func r(_ path: String, _ role: String, _ text: String) -> Item {
    Item(element:stub,row:["path":path,"role":role,"desc":text,"box":[0.0,0.0,60.0,20.0],"enabled":true])
}
let product = "演示吐司 210g 6片"
let root = r("w","AXWindow","盒马")
let title = r("w.title","AXGenericElement",product)
let price = r("w.price","AXGenericElement","价格6.5元，每袋")
let footer = r("w.footer","AXButton","加入购物车")
let detail = [root,title,price,footer]
let detailRequest: Object = ["action":"add","scope_path":"w","product":product,"proof":detail.map{$0.row}]
let panel = r("w.panel","AXGroup","")
let chosen = r("w.panel.selected","AXStaticText","已选：吐司 210g，1袋")
let confirm = r("w.panel.add","AXButton","加入购物车")
let sheet = [panel,r("w.panel.p","AXStaticText","6.5元每袋"), r("w.panel.t","AXStaticText",product), chosen,confirm]
let sheetRequest: Object = ["action":"add","scope_path":"w.panel","product":product,"proof":sheet.map{$0.row}]
try verifyHemaAddPhase(detailRequest,detail,footer,opening:true)
try verifyHemaAddPhase(sheetRequest,detail+sheet,confirm,opening:false)
func rejected(_ request: Object, _ items: [Item], _ target: Item, _ opening: Bool) {
    do {try verifyHemaAddPhase(request,items,target,opening:opening);fatalError("wrong add phase")}
    catch let error as Failure {precondition(error.code == "add_sheet_unconfirmed")}
    catch {fatalError("unexpected error")}
}
rejected(detailRequest,detail,footer,false)
rejected(detailRequest,detail+sheet,footer,true)
rejected(sheetRequest,sheet+[r("w.panel.second","AXButton","加入购物车")],confirm,false)
print("Hema detail navigation / sheet mutation: passed")

// Only the nonempty Hema cart footer may expose this exact checkout label.
let manage = r("w.page.manage","AXButton","管理")
let selection = r("w.page.shop.p.check","AXGenericElement","商品选中按钮,已选中")
let all = r("w.page.all","AXGenericElement","全选按钮,已选中")
let sum = r("w.page.total","AXStaticText","合计: ¥6.5")
let enterCheckout = r("w.page.next","AXGenericElement","结算按钮")
let cartRows = [root,manage,selection,all,sum,enterCheckout]
func checkFooter(_ rows: [Item], _ ref: Item, _ shop: String) throws {
    let req: Object = ["action":"checkout","scope_path":"w","proof":rows.map { $0.row }]
    try verifyPurchase(req,rows,ref,shopID:shop)
}
try checkFooter(cartRows,enterCheckout,"com.wdk.hmxs")
let decoy = r("w.ad.next","AXGenericElement","结算按钮")
for (rows, ref, shop) in [(cartRows,enterCheckout,"com.taobao.desktop"),
                          ([root,manage,selection,all,enterCheckout],enterCheckout,"com.wdk.hmxs"),
                          (cartRows+[decoy],decoy,"com.wdk.hmxs")] {
    do {try checkFooter(rows,ref,shop); fatalError("unexpected checkout control")}
    catch let e as Failure {precondition(e.code == "checkout_control_unconfirmed")}
}
print("Hema verified cart footer -> checkout preview: passed")
