// All native references here are inert placeholders: there are no AX reads or actions.
let dummy = AXUIElementCreateSystemWide()
let payElement = AXUIElementCreateApplication(424242)
func row(_ p: String, _ role: String, _ label: String = "", _ box: [Double] = [0,0,32,20],
         element: AXUIElement = dummy) -> Item {
    Item(element:element,row:["path":p,"role":role,"desc":label,"box":box,"enabled":true,
                              "testHit":true,"testAXPress":true])
}
func edit(_ page: [Item], _ p: String, _ update: (inout Object) -> Void) -> [Item] {
    precondition(page.contains { $0.row["path"] as? String == p })
    return page.map { i in
        guard i.row["path"] as? String == p else { return i }
        var r = i.row; update(&r); return Item(element:i.element,row:r)
    }
}
func surface(compact: Bool, banner: Bool = true) -> [Item] {
    let p = compact ? "w.0.1" : "w.0.0", start = compact ? 0 : 1
    func child(_ n: Int) -> String { p + "." + String(n + start) }
    var rows = [row("w","AXWindow","盒马"),row("w.0","AXGroup"),row(p,"AXGroup"),
        row(child(0),"AXButton","",[12,32,28,28]),
        row(child(1),"AXStaticText","更改付款方式",[160,78,90,20]),
        row(child(2),"AXGenericElement","支付金额37.30元",[60,110,135,24]),
        row(child(3),"AXStaticText","有积分抵1.00元可选",[70,148,120,18]),
        row(child(4),"AXStaticText","演示银行信用购(原花呗)",[37,183,180,22]),
        row(child(5),"AXStaticText","优先使用此方式，按支付顺序完成付款",[14,218,220,17]),
        row("w.4","AXStaticText","盒马")]
    if !compact && banner { rows.append(row(p + ".0","AXStaticText",hemaQuickBanner,[28,5,154,20])) }
    if compact {
        // Same lower hit/AXPress target as the reported layout: a 212 x 38
        // separate AXButton, 148 points below the amount. Its sole alias is generic.
        rows.append(row(child(6),"AXButton","",[22,251,212,38],element:payElement))
        rows = edit(rows,child(6)) { $0["userInputLabels"] = ["按钮"] }
        rows += [row("w.1","AXButton"),row("w.2","AXButton"),row("w.3","AXButton")]
    }
    return rows
}
let compact = surface(compact:true), extended = surface(compact:false)
let amountPath = "w.0.1.2", payPath = "w.0.1.6", backPath = "w.0.1.0"
let named = edit(compact,payPath) { $0["desc"] = "确认付款" }
let ownedCaption = compact + [row(payPath + ".0","AXStaticText","确认支付",[70,261,60,18])]
let extendedPay = row("w.0.0.7","AXButton","立即支付，按钮",[22,251,212,38],element:payElement)
typealias TitleReader = (Item) -> String?
func proof(_ page: [Item], cents: Int = 3730, reader: TitleReader = { _ in nil }) throws -> (button:Item,signature:String) {
    try hemaQuickProof(page,cents:cents,readUnnamedTitle:reader) { i in
        i.row["testHit"] as? Bool == true && i.row["testAXPress"] as? Bool == true
    }
}
// A single simulated dispatch only after both proof passes, just like the handshake.
func dispatch(_ page: [Item], fresh: [Item]? = nil, reader: TitleReader = { _ in nil }) -> Item? {
    guard let a = try? proof(page,reader:reader), let b = try? proof(fresh ?? page,reader:reader),
          a.signature == b.signature, CFEqual(a.button.element,b.button.element) else { return nil }
    return b.button
}
func rejects(_ page: [Item], _ code: String? = nil, cents: Int = 3730, reader: TitleReader = { _ in nil }) {
    do { _ = try proof(page,cents:cents,reader:reader); fatalError("unexpected accepted target") }
    catch let e as Failure { if let code { precondition(e.code == code, "unexpected \(e.code)") } }
    catch { fatalError("unexpected failure") }
}

// Historical pages still match the amount and context, but neither supplied a payment title.
rejects(extended,"final_control_unconfirmed"); rejects(surface(compact:false,banner:false),"final_control_unconfirmed")
rejects(compact,"final_control_unconfirmed")
precondition(dispatch(compact) == nil && dispatch(extended) == nil)
let chosen = dispatch(named)!
precondition(chosen.row["path"] as? String == payPath && CFEqual(chosen.element,payElement) && !CFEqual(chosen.element,dummy))
precondition(dispatch(ownedCaption)?.row["path"] as? String == payPath)
let rapid = edit(compact,payPath) { $0["desc"] = "极速付款" }
precondition(dispatch(rapid)?.row["path"] as? String == payPath)
precondition(dispatch(compact,reader:{ _ in "极速付款" })?.row["path"] as? String == payPath)
rejects(edit(compact,amountPath) { $0["title"] = "极速付款" })
rejects(edit(compact,payPath) { $0["desc"] = "开通极速付款" })
for nav in ["返回","关闭","取消","更改付款方式"] {
    let navOnly = edit(compact,backPath) { $0["desc"] = nav }
    rejects(navOnly,"final_control_unconfirmed")
    let both = edit(named,backPath) { $0["desc"] = nav }
    precondition(dispatch(both)?.row["path"] as? String == payPath)
    precondition(!hemaQuickPressProtected(both,target:both.first { $0.row["path"] as? String == backPath }!))
    precondition(hemaQuickPressProtected(both,target:chosen))
}
let actionChange = edit(named,"w.0.1.1") { $0["role"] = "AXButton"; $0["desc"] = "更改付款方式，按钮" }
precondition(dispatch(actionChange)?.row["path"] as? String == payPath)
for unsafe in ["取消订单","返回并付款","确认支付设置"] {
    let page = edit(named,backPath) { $0["desc"] = unsafe }
    rejects(page)
    precondition(hemaQuickPressProtected(page,target:page.first { $0.row["path"] as? String == backPath }!))
}
let conflict = edit(named,backPath) { $0["title"] = "返回"; $0["desc"] = "确认付款" }
rejects(conflict,"final_control_unconfirmed")
precondition(hemaQuickPressProtected(conflict,target:conflict.first { $0.row["path"] as? String == backPath }!))
for forms in [extended,surface(compact:false,banner:false)] {
    precondition(dispatch(forms + [extendedPay])?.row["path"] as? String == "w.0.0.7")
}
// Neither the amount (even with AXPress), text inside it, sibling text, nor a window button can confirm.
rejects(edit(compact,amountPath) { $0["title"] = "确认付款" })
rejects(compact + [row(amountPath + ".0","AXButton","确认付款")])
rejects(compact + [row("w.0.1.7","AXStaticText","确认付款")])
rejects(edit(compact,"w.2") { $0["desc"] = "确认付款" })
rejects(edit(compact,payPath) { $0["desc"] = "确认支付设置" })
rejects(edit(named,payPath) { $0["title"] = "更改支付设置" })
rejects(named + [row("w.0.1.19","AXButton","确认支付")],"final_control_unconfirmed")
rejects(named + [row("w.0.1.8","AXGenericElement","支付金额37.30元")])
rejects(named + [row("w.7","AXHeading","付款失败")])
rejects(edit(named,"w.0.1.5") { $0["desc"] = "立即申请信用购" })
rejects(named,"quick_pay_mismatch",cents:3630)
for (p,r,t) in [("w.pin","AXSecureTextField",""),("w.otp","AXTextField",""),
                ("w.auth","AXStaticText","支付密码"),("w.sms","AXGenericElement","请获取验证码")] {
    rejects(named + [row(p,r,t)],"authentication_required")
}
let disabledEdits: [(inout Object) -> Void] = [
    { $0["hidden"] = true },{ _ = $0.removeValue(forKey:"box") },{ $0["enabled"] = false },
    { _ = $0.removeValue(forKey:"enabled") },{ $0["testHit"] = false },{ $0["testAXPress"] = false }
]
for change in disabledEdits { rejects(edit(named,payPath,change),"final_control_unconfirmed") }
let moved = edit(named,payPath) { $0["path"] = "w.0.1.9" }
precondition(dispatch(moved)?.row["path"] as? String == "w.0.1.9") // index is not identity
for fresh in [compact,moved,edit(named,payPath) { $0["box"] = [22.0,269.0,212.0,38.0] },
              edit(named,backPath) { $0["selected"] = true },
              edit(named,"w.0.1.3") { $0["desc"] = "有积分抵2.00元可选" },
              edit(named,"w.0.1.4") { $0["desc"] = "其他银行信用购(原花呗)" }] {
    precondition(dispatch(named,fresh:fresh) == nil)
}
// A mock title reader can return an exact caption for the hit button only. The
// real default returns nil. No title query for the amount, upper button, or an overlap.
var requested = Set<String>()
let exact: TitleReader = { i in requested.insert(i.row["path"] as! String); return "确认支付" }
precondition(dispatch(compact,reader:exact)?.row["path"] as? String == payPath && requested == [payPath])
rejects(compact,"final_control_unconfirmed",reader:{ _ in "按钮" })
rejects(compact,"final_control_unconfirmed",reader:{ _ in "确认支付设置" })
requested.removeAll()
rejects(edit(compact,payPath) { $0["box"] = [60.0,110.0,135.0,24.0] },"final_control_unconfirmed",reader:exact)
rejects(edit(compact,payPath) { $0["box"] = [40.0,183.0,130.0,22.0] },"final_control_unconfirmed",reader:exact)
precondition(requested.isEmpty)
rejects(compact + [row("w.0.1.10","AXButton","",[22,306,212,38])],"final_control_unconfirmed",reader:exact)
for i in compact where [amountPath,payPath,backPath].contains(i.row["path"] as! String) {
    precondition(hemaQuickPressProtected(compact,target:i))
}
precondition(!hemaQuickPressProtected([row("w","AXWindow","盒马")],target:extendedPay))
print("Hema quick pay: independent confirmation identity, anonymous/amount non-dispatch and stale/auth checks passed")
