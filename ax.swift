import AppKit
import ApplicationServices
import Foundation
import CryptoKit
import CoreText
#if canImport(ScreenCaptureKit) && canImport(Vision)
import ScreenCaptureKit
import Vision
#endif

typealias Object = [String: Any]

struct Failure: Error {
    let code: String
    let restockTime: String?
    init(_ code: String, restockTime:String? = nil) { self.code = code; self.restockTime = restockTime }
}

// nil for ordinary navigation; false is a native pre-click receipt for this invocation only.
var purchaseDispatched: Bool? = nil
func emitFailure(_ code: String, restockTime:String? = nil) {
    var result: Object = ["error": code]
    if let purchaseDispatched { result["dispatched"] = purchaseDispatched }
    if code == "visual_cart_not_available", let t = restockTime,
       t.range(of:#"^(?:[01]\d|2[0-3]):[0-5]\d$"#,options:.regularExpression) != nil { result["restock_time"] = t }
    emit(result)
}

func emit(_ object: Any) {
    let data = try! JSONSerialization.data(withJSONObject: object, options: [.sortedKeys])
    FileHandle.standardOutput.write(data)
    FileHandle.standardOutput.write(Data([10]))
}

func attr(_ element: AXUIElement, _ key: String) -> CFTypeRef? {
    var result: CFTypeRef?
    return AXUIElementCopyAttributeValue(element, key as CFString, &result) == .success ? result : nil
}

func bounds(_ element: AXUIElement) -> CGRect? {
    guard let p = attr(element, "AXPosition"), CFGetTypeID(p) == AXValueGetTypeID(),
          let s = attr(element, "AXSize"), CFGetTypeID(s) == AXValueGetTypeID() else { return nil }
    var origin = CGPoint.zero
    var size = CGSize.zero
    guard AXValueGetValue(p as! AXValue, .cgPoint, &origin),
          AXValueGetValue(s as! AXValue, .cgSize, &size), size.width > 0, size.height > 0 else { return nil }
    return CGRect(origin: origin, size: size)
}

func pageURL(_ element: AXUIElement) -> String? {
    let value = attr(element, "AXURL")
    return (value as? URL)?.absoluteString ?? (value as? String)
}

let authPattern = #"验证码|短信码|校验码|密码|人脸识别|滑动验证|拖动滑块|请完成验证|验证您的身份|Face\s*ID|Touch\s*ID|one[-_ ]?time[-_ ]?(code|password)|passcode|password|captcha|(?:sms|security|verification)[-_ ]?code|(?:^|[^a-z])(?:otp|pwd)(?:$|[^a-z])"#

func credentialLabel(_ s: String) -> Bool {
    s.range(of: authPattern, options: [.regularExpression, .caseInsensitive]) != nil
}

func challengePrompt(_ s: String) -> Bool {
    let label = s.trimmingCharacters(in: .whitespacesAndNewlines)
    // Payment pages can advertise passwordless checkout. The words “密码” and
    // “完成” in this sentence describe the absence of an authentication step.
    if label.range(of: #"(?:无需|无须|免)(?:输入)?密码|免密"#,
                   options: [.regularExpression, .caseInsensitive]) != nil { return false }
    if ["支付密码","交易密码","短信验证码","短信校验码","验证码","安全验证","人机验证",
        "人脸识别验证","滑动验证","Face ID","Touch ID"].contains(label) { return true }
    return credentialLabel(label) &&
        ["输入","发送","获取","完成","拖动","请使用","authenticate","verify","enter"].contains { label.lowercased().contains($0) }
}

func valueProperties(_ element: AXUIElement, row metadata: Object) -> Object {
    var row = metadata
    if let value = attr(element, "AXValue") {
        if let text = value as? String, !text.isEmpty {
            row["value"] = text
        } else if ["AXCheckBox", "AXRadioButton", "AXStepper", "AXIncrementor"].contains(row["role"] as? String ?? ""),
                  let number = value as? NSNumber {
            row["value"] = number.stringValue
        }
    }
    return row
}

func properties(_ element: AXUIElement, taobao: Bool, externalCashier: Bool = false) -> Object {
    var row: Object = [:]
    for (key, name) in [("AXRole", "role"), ("AXIdentifier", "identifier"),
                        ("AXPlaceholderValue", "placeholder")] {
        if let value = attr(element, key) as? String, !value.isEmpty { row[name] = value }
    }
    let field = ["AXSecureTextField","AXTextField","AXTextArea","AXComboBox","AXSearchField"].contains(row["role"] as? String ?? "")
    if attr(element, "AXSubrole") as? String == "AXSecureTextField" || row["role"] as? String == "AXSecureTextField" ||
        (field && ["identifier","placeholder"].contains { credentialLabel(row[$0] as? String ?? "") }) {
        // Do not request the title, description, contents or descendants of a credential field.
        return ["role": row["role"] ?? "AXTextField", "authInput": true]
    }
    if externalCashier && field { return ["role": row["role"]!, "unknownCashierInput": true] }
    // On an unidentified external screen read only structural navigation labels.
    // Ordinary text contents are fetched after the cashier has been recognized.
    if externalCashier && !["AXWindow","AXHeading","AXToolbar","AXButton","AXDialog","AXSheet","AXWebArea"].contains(row["role"] as? String ?? "") {
        return row
    }
    for (key, name) in [("AXTitle", "title"), ("AXDescription", "desc")] {
        if let value = attr(element, key) as? String, !value.isEmpty { row[name] = value }
    }
    if field && ["title","desc"].contains(where: { credentialLabel(row[$0] as? String ?? "") }) {
        return ["role": row["role"] ?? "AXTextField", "authInput": true]
    }
    for (key, name) in [("AXFocused", "focused"), ("AXSelected", "selected"), ("AXEnabled", "enabled")] {
        if let value = attr(element, key) as? Bool { row[name] = value }
    }
    if taobao, row["role"] as? String == "AXGroup", let classes = attr(element, "AXDOMClassList") as? [String] {
        if classes.contains(where: { $0.hasPrefix("valueItem--") }),
           classes.contains(where: { $0.range(of: #"(^|[-_])(is)?(selected|checked)([-_]|$)"#,
                                               options: [.regularExpression, .caseInsensitive]) != nil }) {
            row["variantSelected"] = true
        }
        // The desktop checkout exposes its chosen address only through this
        // renderer class; AXSelected stays false on every address card.
        if classes.contains(where: { $0.hasPrefix("listItemSelect--") }) {
            row["checkoutAddressSelected"] = true
        }
        if classes.contains(where: { $0.hasPrefix("btn--") }) {
            row["taobaoCheckoutSubmit"] = true
        }
        if classes.contains("split-mask-view") { row["splitHelp"] = "view" }
        if classes.contains("split-btn") { row["splitHelp"] = "button" }
    }
    if ["AXWebArea", "AXLink"].contains(row["role"] as? String ?? ""),
       let url = pageURL(element) {
        row["url"] = url
    }
    return row
}

struct Item {
    let element: AXUIElement
    let row: Object
}

func quantityContextPaths(_ labelPath: String) -> [String] {
    let parent = labelPath.split(separator: ".").dropLast()
    guard parent.count > 2, let last = parent.last, let index = Int(last) else { return [] }
    let prefix = parent.dropLast().joined(separator: ".")
    // Taobao currently places the stepper either directly beside the label or
    // after one decorative sibling. Keep both bounded siblings, matching the
    // Python-side quantity-group reader.
    return [parent.joined(separator: "."), prefix + "." + String(index + 1),
            prefix + "." + String(index + 2)]
}

func taobaoDetailAddTarget(_ request: Object, _ items: [Item]) throws -> Item {
    guard request["action"] as? String == "add",
          let itemID = request["item_id"] as? String, !itemID.isEmpty,
          let skuID = request["sku_id"] as? String, !skuID.isEmpty,
          let product = request["product"] as? String, !product.isEmpty,
          let specs = request["specs"] as? [String], !specs.isEmpty,
          let quantity = request["quantity"] as? Int, quantity > 0,
          let expectedCents = request["unit_price_cents"] as? Int, expectedCents >= 0
    else { throw Failure("invalid_request") }

    func exactURL(_ row: Object) -> Bool {
        guard row["role"] as? String == "AXWebArea", let raw = row["url"] as? String,
              let url = URLComponents(string: raw), url.scheme == "https",
              ["item.taobao.com", "detail.tmall.com"].contains(url.host ?? ""),
              url.path == "/item.htm" else { return false }
        let query = url.queryItems ?? []
        let ids = query.filter { $0.name == "id" }.compactMap(\.value)
        let skus = query.filter { ["skuId", "skuid"].contains($0.name) }.compactMap(\.value)
        return ids == [itemID] && skus == [skuID]
    }
    let docs = items.filter { exactURL($0.row) }
    guard docs.count == 1, let docPath = docs[0].row["path"] as? String else {
        throw Failure("sku_unconfirmed")
    }
    let nested = items.compactMap { item -> String? in
        guard item.row["role"] as? String == "AXWebArea", let path = item.row["path"] as? String,
              path != docPath, path.hasPrefix(docPath + ".") else { return nil }
        return path
    }
    let area = items.filter { item in
        guard let path = item.row["path"] as? String, inScope(path, docPath) else { return false }
        return !nested.contains { inScope(path, $0) }
    }
    guard area.contains(where: { orderLabels($0.row).contains(product) }) else {
        throw Failure("product_unconfirmed")
    }
    var material = area
    if request["require_confirmation_sheet"] as? Bool == true {
        let sheets = area.filter { item in
            item.row["box"] != nil && orderLabels(item.row).contains("确认商品信息")
        }
        guard sheets.count == 1 else { throw Failure("add_sheet_unconfirmed") }
        guard let headingPath = sheets[0].row["path"] as? String else { throw Failure("add_sheet_unconfirmed") }
        let parts = headingPath.split(separator: ".")
        guard parts.count > 2 else { throw Failure("add_sheet_unconfirmed") }
        let sheetPath = parts.dropLast(2).joined(separator: ".")
        material = area.filter { item in
            guard let path = item.row["path"] as? String else { return false }
            return inScope(path, sheetPath)
        }
    }
    for spec in specs where !material.contains(where: { orderLabels($0.row).contains(spec) }) {
        throw Failure("spec_unconfirmed")
    }

    let quantityNames = ["数量", "购买数量", "选购数量", "商品数量"]
    let quantityScopes = Set(material.flatMap { item -> [String] in
        guard let path = item.row["path"] as? String,
              orderLabels(item.row).contains(where: { quantityNames.contains($0) }) else { return [] }
        return quantityContextPaths(path)
    })
    let quantityFields = material.filter { item in
        guard item.row["role"] as? String == "AXTextField",
              item.row["value"] as? String == String(quantity),
              item.row["box"] != nil,
              let path = item.row["path"] as? String else { return false }
        return quantityScopes.contains { inScope(path, $0) }
    }
    guard quantityFields.count == 1 else { throw Failure("quantity_unconfirmed") }

    let priceHeadings = ["平台加补后", "店铺优惠后", "优惠后", "券后价", "商品价格", "现价", "售价", "到手价"]
    func amount(_ raw: String) -> Int? {
        let text = raw.replacingOccurrences(of: " ", with: "")
        guard text.range(of: #"^\d+(?:\.\d{1,2})?$"#, options: .regularExpression) != nil,
              let value = Decimal(string: text, locale: Locale(identifier: "en_US_POSIX")) else { return nil }
        return NSDecimalNumber(decimal: value * 100).intValue
    }
    let priceGroups = Set(material.compactMap { item -> String? in
        guard item.row["box"] != nil,
              orderLabels(item.row).contains(where: { priceHeadings.contains($0) }),
              let path = item.row["path"] as? String, let split = path.lastIndex(of: ".") else { return nil }
        let parent = String(path[..<split])
        let peers = material.filter { candidate in
            guard let p = candidate.row["path"] as? String else { return false }
            return inScope(p, parent)
        }
        let labels = peers.flatMap { orderLabels($0.row) }
        guard labels.contains("￥") || labels.contains("¥"),
              labels.contains(where: { amount($0) == expectedCents }) else { return nil }
        return parent
    })
    guard priceGroups.count == 1 else { throw Failure("price_unconfirmed") }

    let buttons = material.filter { item in
        item.row["role"] as? String == "AXButton" && item.row["enabled"] as? Bool != false &&
            item.row["box"] != nil && orderLabels(item.row).contains("加入购物车")
    }
    guard buttons.count == 1 else { throw Failure("add_unavailable") }
    return buttons[0]
}

func collect(_ window: AXUIElement, taobao: Bool, detailOnly: Bool, protectedShop: Bool, purchasing: Bool,
             externalCashier: Bool = false, quickPay: Bool = false, shelfRead: Bool = false) throws -> [Item] {
    let frame = bounds(window)
    let system = AXUIElementCreateSystemWide()
    var items: [Item] = []
    var seen = Set<AXUIElement>()
    var opaqueCashierInput = false
    func visit(_ element: AXUIElement, _ path: String, _ depth: Int) throws {
        if !seen.insert(element).inserted { return }
        guard depth <= 100, items.count < 12000 else { throw Failure("tree_too_large") }
        if attr(element, "AXHidden") as? Bool == true { return }
        var row = properties(element, taobao: taobao, externalCashier: externalCashier)
        if quickPay && (row["authInput"] as? Bool == true ||
            ["AXTextField","AXTextArea","AXSecureTextField","AXSearchField","AXComboBox"].contains(row["role"] as? String ?? "")) {
            throw Failure("authentication_required")
        }
        row["path"] = path
        if let rect = bounds(element) {
            let visible = frame?.intersection(rect) ?? rect
            if !visible.isEmpty && !visible.isNull {
                row["box"] = [Double(visible.minX), Double(visible.minY), Double(visible.width), Double(visible.height)]
            }
        }
        let sensitiveInput = row["authInput"] as? Bool == true
        if shelfRead && (sensitiveInput || ["AXDialog","AXSheet"].contains(row["role"] as? String ?? "") ||
            ["title","desc"].contains(where:{ challengePrompt(row[$0] as? String ?? "") })) {
            throw Failure("shelf_page_unconfirmed")
        }
        if row["unknownCashierInput"] as? Bool == true {
            if attr(element,"AXFocused") as? Bool == true ||
                (row["box"] as? [Double]).flatMap({hit(element,$0,system)}) != nil { opaqueCashierInput = true }
            return
        }
        let promptRoles = ["AXHeading","AXDialog","AXSheet","AXWindow","AXStaticText","AXWebArea","AXButton"]
        let prompt = promptRoles.contains(row["role"] as? String ?? "") &&
            ["title","desc","identifier"].contains { challengePrompt(row[$0] as? String ?? "") }
        let doc = row["role"] as? String == "AXWebArea" ? URLComponents(string: row["url"] as? String ?? "") : nil
        let challengeDoc = doc.map { ["punish.taobao.com","sec.taobao.com"].contains($0.host ?? "") ||
            $0.path.contains("_____tmd_____") || credentialLabel($0.path) } ?? false
        if quickPay && (challengeDoc || prompt) { throw Failure("authentication_required") }
        if sensitiveInput || (protectedShop && (challengeDoc || prompt)) {
            if protectedShop && (attr(element, "AXFocused") as? Bool == true ||
                (row["box"] as? [Double]).flatMap({hit(element,$0,system)}) != nil) {
                throw Failure("authentication_required")
            }
            return
        }
        items.append(Item(element: element, row: row))
        // In split view the inactive catalogue can add thousands of controls
        // to every readback. The product lives in a separate Electron WebArea.
        if detailOnly && row["role"] as? String == "AXWebArea",
           let raw = row["url"] as? String, let host = URLComponents(string: raw)?.host,
           ["s.taobao.com", "huodong.taobao.com"].contains(host) { return }
        for (index, child) in (attr(element, "AXChildren") as? [AXUIElement] ?? []).enumerated() {
            try visit(child, path + "." + String(index), depth + 1)
        }
    }
    try visit(window, "w", 0)
    if externalCashier {
        // Recognize the cashier from its structural labels before accessing AXValue.
        // A payment app can also be showing an unrelated account or identity screen.
        let identified = items.contains(where: { item in
            ["AXWindow","AXHeading","AXWebArea","AXToolbar"].contains(item.row["role"] as? String ?? "") &&
            ["title","desc"].contains(where: { ["收银台","支付宝收银台","确认付款","确认支付","支付成功"].contains(item.row[$0] as? String ?? "") }) &&
            (item.row["box"] as? [Double]).flatMap({hit(item.element,$0,system)}) != nil
        })
        try requireCashierSurface(identified: identified, opaqueInput: opaqueCashierInput)
        for i in items.indices {
            let item = items[i]
            let labels = properties(item.element, taobao: false)
            items[i] = Item(element: item.element, row: item.row.merging(labels) { _, new in new })
        }
    }
    if shelfRead {
        // The only editable value a shelf read needs is the results query. Establish a
        // public sort header first. Don't read generic inputs, account or quantity values.
        guard items.contains(where: { shelfSort($0) && vcBox($0) != nil }) else {
            throw Failure("shelf_page_unconfirmed")
        }
        let editors = items.indices.filter { shelfField(items[$0]) && vcBox(items[$0]) != nil }
        guard editors.count == 1 else { throw Failure("shelf_query_unconfirmed") }
        let i = editors[0], field = items[i]
        items[i] = Item(element:field.element,row:valueProperties(field.element,row:field.row))
        let cartParents=Set(items.filter(shAdd).map{hemaQuickParent(shPath($0))})
        for j in items.indices where shRole(items[j]) == "AXStaticText" && shLabels(items[j]).isEmpty &&
            cartParents.contains(hemaQuickParent(shPath(items[j]))) {
            let child=items[j]
            items[j]=Item(element:child.element,row:valueProperties(child.element,row:child.row))
        }
        return items
    }
    // Finish checking the window for native challenges before fetching any AXValue.
    for i in items.indices where items[i].row["role"] as? String == "AXStaticText" {
        let item = items[i]
        let row = valueProperties(item.element, row: item.row)
        if protectedShop,
           let value = row["value"] as? String, challengePrompt(value),
           let box = row["box"] as? [Double], hit(item.element, box, system) != nil {
            throw Failure("authentication_required")
        }
        items[i] = Item(element: item.element, row: row)
    }
    // Search toolbars and quantity steppers can expose a number or keyword in
    // an unnamed input. Establish their shopping context before requesting it.
    let quantityLabels = ["数量","购买数量","选购数量","商品数量"]
    var quantityGroups = Set<String>()
    var documents: [(String,String)] = []
    if purchasing {
        for item in items {
            guard let path = item.row["path"] as? String else { continue }
            if item.row["role"] as? String == "AXWebArea", let raw = item.row["url"] as? String {
                documents.append((path, URLComponents(string: raw)?.host ?? ""))
            }
            guard ["title","desc","value"].contains(where: { quantityLabels.contains(item.row[$0] as? String ?? "") }) else { continue }
            quantityGroups.formUnion(quantityContextPaths(path))
        }
        documents.sort { $0.0.count > $1.0.count }
    }
    return items.map { item in
        let role = item.row["role"] as? String ?? ""
        if role == "AXStaticText" { return item }
        if purchasing && ["AXTextField","AXTextArea","AXComboBox","AXSearchField"].contains(role) {
            // Only labelled shopping quantity controls need a value in a transaction.
            let path = item.row["path"] as! String
            let host = documents.first { inScope(path,$0.0) }?.1 ?? ""
            let toolbar = ["s.taobao.com","huodong.taobao.com"].contains(host)
            let quantity = ["title","desc","placeholder"].contains { quantityLabels.contains(item.row[$0] as? String ?? "") }
            if !toolbar && !quantity && !quantityGroups.contains(where: { inScope(path,$0) }) {
                return item
            }
        }
        return Item(element: item.element, row: valueProperties(item.element, row: item.row))
    }
}

func parentOf(_ parent: AXUIElement, _ child: AXUIElement) -> Bool {
    var current = child
    for _ in 0..<80 {
        if CFEqual(parent, current) { return true }
        guard let next = attr(current, "AXParent"), CFGetTypeID(next) == AXUIElementGetTypeID() else { break }
        current = next as! AXUIElement
    }
    return false
}

func directControlHit(_ element: AXUIElement, _ target: AXUIElement) -> Bool {
    var node = target
    for _ in 0..<80 {
        if CFEqual(element, node) { return true }
        if let role = attr(node, "AXRole") as? String,
           ["AXButton","AXLink","AXCheckBox","AXRadioButton","AXPopUpButton","AXTextField","AXStepper"].contains(role) {
            return false
        }
        guard let p = attr(node, "AXParent"), CFGetTypeID(p) == AXUIElementGetTypeID() else { return false }
        node = p as! AXUIElement
    }
    return false
}

func hit(_ element: AXUIElement, _ box: [Double], _ root: AXUIElement,
         forPress: Bool = false) -> CGPoint? {
    for (fx, fy) in [(0.5,0.5), (0.25,0.5), (0.75,0.5), (0.5,0.25)] {
        let p = CGPoint(x: box[0] + box[2]*fx, y: box[1] + box[3]*fy)
        var target: AXUIElement?
        if AXUIElementCopyElementAtPosition(root, Float(p.x), Float(p.y), &target) == .success,
           let target, (forPress ? directControlHit(element, target) : parentOf(element, target)) { return p }
    }
    return nil
}

func key(_ code: CGKeyCode, text: String? = nil, flags: CGEventFlags = []) throws {
    for down in [true, false] {
        guard let event = CGEvent(keyboardEventSource: nil, virtualKey: code, keyDown: down) else { throw Failure("keyboard_unavailable") }
        event.flags = flags
        if let text {
            let units = Array(text.utf16)
            event.keyboardSetUnicodeString(stringLength: units.count, unicodeString: units)
        }
        event.post(tap: .cghidEventTap)
        usleep(35000)
    }
}

func focusedField(_ element: AXUIElement, _ app: AXUIElement, _ system: AXUIElement,
                  allowGroup: Bool = true) -> Bool {
    // iOS-on-Mac can publish focus on the application while the system attribute is empty.
    guard let focused = attr(system, "AXFocusedUIElement") ?? attr(app, "AXFocusedUIElement"),
          CFGetTypeID(focused) == AXUIElementGetTypeID() else { return false }
    let target = focused as! AXUIElement
    if parentOf(element, target) { return true }
    return allowGroup && attr(element, "AXFocused") as? Bool == true &&
        attr(target, "AXRole") as? String == "AXGroup" && parentOf(target, element)
}

func click(_ point: CGPoint, beforeDown: () -> Void = {}) throws {
    for kind in [CGEventType.leftMouseDown, CGEventType.leftMouseUp] {
        guard let event = CGEvent(mouseEventSource: nil, mouseType: kind, mouseCursorPosition: point, mouseButton: .left) else { throw Failure("pointer_unavailable") }
        if kind == .leftMouseDown { beforeDown() }
        event.post(tap: .cghidEventTap)
        usleep(50000)
    }
}

func inScope(_ path: String, _ scope: String) -> Bool {
    path == scope || path.hasPrefix(scope + ".")
}

func exposeAddButton(_ item: Item, in window: AXUIElement) throws {
    let names = ["title","desc","value"].compactMap { item.row[$0] as? String }
    guard ["AXButton","AXLink"].contains(item.row["role"] as? String ?? ""),
          names.contains(where: { ["加入购物车","加入购物袋"].contains($0.replacingOccurrences(
            of: #"[,，]按钮$"#, with: "", options: .regularExpression)) })
    else { throw Failure("add_unavailable") }
    _ = AXUIElementPerformAction(item.element,"AXScrollToVisible" as CFString)
    guard let rect = bounds(item.element), let winRect = bounds(window) else { return }
    let target = CGPoint(x: rect.midX, y: rect.midY)
    // AX screen coordinates run downwards from the primary display's top edge.
    let desktopTop = CGDisplayBounds(CGMainDisplayID()).maxY
    let screens = NSScreen.screens.map { screen -> CGRect in
        let f = screen.visibleFrame
        return CGRect(x: f.minX, y: desktopTop - f.maxY, width: f.width, height: f.height)
    }
    if screens.contains(where: { $0.contains(target) }) { return }
    func overlap(_ frame: CGRect) -> CGFloat {
        let part = frame.intersection(winRect)
        return part.isNull ? 0 : part.width * part.height
    }
    guard let screen = screens.max(by: { overlap($0) < overlap($1) }) else { return }
    let margin = screen.insetBy(dx: 10, dy: 10)
    var origin = winRect.origin
    origin.x += min(max(target.x,margin.minX),margin.maxX) - target.x
    origin.y += min(max(target.y,margin.minY),margin.maxY) - target.y
    if winRect.width <= margin.width {
        origin.x = min(max(origin.x,margin.minX),margin.maxX-winRect.width)
    }
    if winRect.height <= margin.height {
        origin.y = min(max(origin.y,margin.minY),margin.maxY-winRect.height)
    }
    guard let value = AXValueCreate(.cgPoint,&origin),
          AXUIElementSetAttributeValue(window,"AXPosition" as CFString,value) == .success
    else { throw Failure("window_offscreen") }
}

func verifyPurchase(_ request: Object, _ items: [Item], _ target: Item, shopID: String? = nil) throws {
    guard let scope = request["scope_path"] as? String, let targetPath = target.row["path"] as? String,
          let action = request["action"] as? String, inScope(targetPath, scope),
          items.contains(where: { $0.row["path"] as? String == scope }),
          let proof = request["proof"] as? [Object],
          proof.contains(where: { $0["path"] as? String == targetPath }),
          proof.contains(where: { $0["path"] as? String != targetPath && $0["path"] as? String != scope })
    else { throw Failure("purchase_proof_required") }
    let byPath = Dictionary(uniqueKeysWithValues: items.map { ($0.row["path"] as! String, $0.row) })
    let keys = ["role","title","desc","value","identifier","url","selected","enabled",
                "checkoutAddressSelected","taobaoCheckoutSubmit"]
    for observed in proof {
        guard let path = observed["path"] as? String, inScope(path, scope), let row = byPath[path],
              observed["role"] != nil else { throw Failure("stale_purchase") }
        for key in keys {
            let expected = (observed[key] as? NSObject) ?? NSNull()
            let actual = (row[key] as? NSObject) ?? NSNull()
            if !actual.isEqual(expected) { throw Failure("stale_purchase") }
        }
    }
    for group in request["material_groups"] as? [Object] ?? [] {
        guard let path = group["path"] as? String, inScope(path, scope), byPath[path] != nil,
              let children = group["child_paths"] as? [String] else { throw Failure("stale_purchase") }
        let prefix = path + "."
        let current = byPath.keys.filter { $0.hasPrefix(prefix) && !$0.dropFirst(prefix.count).contains(".") }
        guard Set(children) == Set(current) else { throw Failure("stale_purchase") }
    }
    let labels = ["title","desc","value"].compactMap { target.row[$0] as? String }
    if ["hema_cart_all","hema_cart_toggle","hema_cart_quantity"].contains(action) {
        guard shopID == "com.wdk.hmxs" else { throw Failure("unsupported_platform") }
        try verifyHemaBasketTarget(request,items,target)
        return
    }
    if labels.contains("结算按钮") && action == "checkout" {
        guard shopID == "com.wdk.hmxs", byPath[scope]?["role"] as? String == "AXWindow",
              ["AXGenericElement","AXButton"].contains(target.row["role"] as? String ?? ""),
              let split = targetPath.lastIndex(of: ".") else { throw Failure("checkout_control_unconfirmed") }
        let parent = String(targetPath[..<split])
        func sibling(_ row: Object) -> Bool {
            guard let p = row["path"] as? String, let end = p.lastIndex(of: ".") else { return false }
            return p[..<end] == parent
        }
        func matches(_ row: Object, _ regex: String) -> Bool {
            ["title","desc","value"].compactMap { row[$0] as? String }.contains {
                $0.range(of: regex, options: .regularExpression) != nil
            }
        }
        let peers = items.map { $0.row }.filter { sibling($0) && $0["box"] != nil }
        let footerProof = proof.filter(sibling)
        guard peers.filter({ matches($0, "^结算按钮$") }).count == 1,
              peers.contains(where: { matches($0, "^管理$") }),
              footerProof.filter({ matches($0, #"^全选按钮[,，]\s*(已选中|未选中|部分选中)$"#) }).count == 1,
              footerProof.filter({ matches($0, #"^合计\s*[:：]\s*[¥￥]\s*\d+(\.\d{1,2})?$"#) }).count == 1,
              proof.contains(where: { matches($0, #"^商品选中按钮[,，]\s*(已选中|未选中)$"#) })
        else { throw Failure("checkout_control_unconfirmed") }
        if let cents = request["expected_footer_cents"] as? Int {
            guard hemaCartTotal(items) == cents else { throw Failure("stale_purchase") }
        } else if !proof.contains(where:{ matches($0, #"^商品选中按钮[,，]\s*已选中$"#) }) {
            throw Failure("checkout_control_unconfirmed")
        }
        return
    }
    if action == "select_item" {
        guard ["AXCheckBox","AXRadioButton"].contains(target.row["role"] as? String ?? ""),
              target.row["value"] as? String != "1", target.row["selected"] as? Bool != true,
              !labels.contains(where: { $0.contains("已选中") }),
              (target.row["value"] as? String == "0" || target.row["selected"] as? Bool == false ||
               labels.contains(where: { $0.contains("未选中") }))
        else { throw Failure("selection_unconfirmed") }
        return
    }
    if action == "select_address" {
        let role = target.row["role"] as? String ?? ""
        let named = labels.contains { ["选择","选择此地址","使用此地址"].contains($0.replacingOccurrences(of: #"[,，]按钮$"#, with: "", options: .regularExpression)) }
        guard (role == "AXRadioButton" || role == "AXCell" || (role == "AXButton" && named)),
              !labels.contains(where: { $0.range(of: "编辑|删除|修改|新增|设为默认", options: .regularExpression) != nil })
        else { throw Failure("destination_unconfirmed") }
        return
    }
    if action == "submit", target.row["taobaoCheckoutSubmit"] as? Bool == true {
        guard target.row["role"] as? String == "AXGroup",
              let expected = request["expected_total_cents"] as? Int else {
            throw Failure("purchase_action_unconfirmed")
        }
        let material = items.filter { inScope($0.row["path"] as? String ?? "",targetPath) }
        let tokens = material.flatMap { orderLabels($0.row) }
        guard tokens.filter({ $0 == "立即支付" }).count == 1 else {
            throw Failure("purchase_action_unconfirmed")
        }
        var amounts = [Int]()
        for i in tokens.indices where tokens[i] == "￥" || tokens[i] == "¥" {
            guard i + 1 < tokens.count, tokens[i + 1].range(of:#"^\d+(?:\.\d{1,2})?$"#,
                                                            options:.regularExpression) != nil else { continue }
            var number = tokens[i + 1]
            if i + 3 < tokens.count, tokens[i + 2] == ".",
               tokens[i + 3].range(of:#"^\d{1,2}$"#,options:.regularExpression) != nil {
                number += "." + tokens[i + 3]
            }
            if let decimal = Decimal(string:number,locale:Locale(identifier:"en_US_POSIX")) {
                amounts.append(NSDecimalNumber(decimal:decimal * 100).intValue)
            }
        }
        guard amounts == [expected] else { throw Failure("purchase_action_unconfirmed") }
        return
    }
    let patterns = [
        "add": "^加入购物[车袋]$",
        "checkout": "^(去结算|结算|确认结算)(?:\\s*[(（]\\d+[)）])?$",
        "submit": "^(提交订单并支付|提交并支付|提交订单|确认下单|立即下单|立即支付)",
        "pay": "^(立即付款|确认付款|立即支付|确认支付)"
    ]
    guard let pattern = patterns[action] else { throw Failure("purchase_action_unknown") }
    for label in labels {
        let text = label.replacingOccurrences(of: #"[,，]按钮$"#, with: "", options: .regularExpression)
                        .trimmingCharacters(in: .whitespacesAndNewlines)
        guard let match = text.range(of: pattern, options: .regularExpression) else { continue }
        let suffix = String(text[match.upperBound...]).trimmingCharacters(in: .whitespaces)
        if suffix.isEmpty { return }
        if ["submit","pay"].contains(action), let cents = request["expected_total_cents"] as? Int,
           suffix.range(of: #"^(?:[¥￥]\s*\d+(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?\s*元)$"#,
                        options: .regularExpression) != nil {
            let number = suffix.trimmingCharacters(in: CharacterSet(charactersIn: "￥¥元 ").union(.whitespaces))
            if let price = Decimal(string: number, locale: Locale(identifier:"en_US_POSIX")),
               price * 100 == Decimal(cents) { return }
        }
    }
    throw Failure("purchase_action_unconfirmed")
}

private func hemaCartFooter(_ items: [Item]) -> (parent:String, cents:Int)? {
    let totals = items.compactMap { item -> (String,Int)? in
        let row = item.row
        guard let path = row["path"] as? String, row["box"] != nil else { return nil }
        let amounts = Set(orderLabels(row).compactMap { s -> Int? in
            guard s.range(of:#"^合计\s*[:：]\s*[¥￥]\s*\d+(?:\.\d{1,2})?$"#,options:.regularExpression) != nil,
                  let currency = s.lastIndex(where:{ $0 == "¥" || $0 == "￥" }),
                  let d = Decimal(string:String(s.suffix(from:s.index(after:currency))).trimmingCharacters(in:.whitespaces),locale:Locale(identifier:"en_US_POSIX")) else { return nil }
            return NSDecimalNumber(decimal:d*100).intValue
        })
        guard amounts.count == 1 else { return nil }
        return (hemaQuickParent(path),amounts.first!)
    }
    guard totals.count == 1 else { return nil }
    let (p,c) = totals[0]
    let rows = items.filter { hemaQuickParent($0.row["path"] as? String ?? "") == p && $0.row["box"] != nil }
    guard rows.filter({orderLabels($0.row).contains("结算按钮")}).count == 1,
          rows.filter({orderLabels($0.row).contains(where:{$0.range(of:#"^全选按钮[,，]\s*(未选中|已选中|部分选中)$"#,options:.regularExpression) != nil})}).count == 1 else {return nil}
    return (p,c)
}
private func hemaCartTotal(_ items: [Item]) -> Int? { hemaCartFooter(items)?.cents }

func verifyHemaBasketTarget(_ request:Object,_ items:[Item],_ target:Item) throws {
    guard let footer = hemaCartFooter(items), let expected = request["expected_footer_cents"] as? Int,
          footer.cents == expected, let path = target.row["path"] as? String,
          target.row["enabled"] as? Bool != false,
          ["AXGenericElement","AXButton","AXCheckBox","AXTextField"].contains(target.row["role"] as? String ?? "") else {throw Failure("cart_changed")}
    let labels = orderLabels(target.row)
    if request["action"] as? String == "hema_cart_all" {
        guard hemaQuickParent(path) == footer.parent, labels.contains(where:{$0.range(of:#"^全选按钮[,，]\s*(未选中|已选中|部分选中)$"#,options:.regularExpression) != nil}) else {throw Failure("selection_unconfirmed")}
        return
    }
    guard let row = request["cart_row_path"] as? String, hemaQuickParent(path) == row,
          let product = request["expected_product"] as? String, !product.isEmpty,
          let qty = request["expected_quantity"] as? Int, qty > 0,
          let unit = request["expected_sales_unit"] as? String, !unit.isEmpty,
          let cents = request["expected_unit_price_cents"] as? Int else {throw Failure("cart_item_unconfirmed")}
    let peers = items.filter { hemaQuickParent($0.row["path"] as? String ?? "") == row }
    let toggles = peers.filter { orderLabels($0.row).contains(where:{$0.range(of:#"^商品选中按钮[,，]\s*(未选中|已选中)$"#, options:.regularExpression) != nil}) }
    let priceOK = peers.filter { item in orderLabels(item.row).contains { s in
        let parts = s.replacingOccurrences(of:"／",with:"/").components(separatedBy:"/")
        guard parts.count == 2, parts[1] == unit, parts[0].first == "￥" || parts[0].first == "¥",
              let n = Decimal(string:String(parts[0].dropFirst()),locale:Locale(identifier:"en_US_POSIX")) else {return false}
        return n * 100 == Decimal(cents)
    } }
    guard toggles.count == 1, priceOK.count == 1,
          peers.filter({orderLabels($0.row).contains(where:{$0.trimmingCharacters(in:CharacterSet(charactersIn:"\u{fffc} ")) == product})}).count == 1,
          peers.filter({$0.row["role"] as? String == "AXTextField" && orderLabels($0.row).contains(where:{$0 == String(qty) || $0 == "购买数量\(qty)"})}).count == 1 else {throw Failure("cart_item_unconfirmed")}
    if request["action"] as? String == "hema_cart_quantity" {
        let step = request["step"] as? Int
        let names = step == 1 ? ["增加","增加数量","+","＋"] : ["减少","减少数量","-","−"]
        guard step == 1 || (step == -1 && qty > 1), labels.contains(where:{names.contains($0.replacingOccurrences(of:#"[,，]\s*按钮$"#,with:"",options:.regularExpression))}) else {throw Failure("quantity_unconfirmed")}
    } else if request["op"] as? String != "hema_cart_scroll" {
        guard CFEqual(toggles[0].element,target.element) else {throw Failure("selection_unconfirmed")}
    }
}

func verifyHemaAddPhase(_ request: Object, _ items: [Item], _ target: Item, opening: Bool) throws {
    func labels(_ row: Object) -> [String] {
        ["title","desc","value"].compactMap { row[$0] as? String }
    }
    guard let scope = request["scope_path"] as? String, let proof = request["proof"] as? [Object],
          let product = request["product"] as? String, !product.isEmpty,
          proof.contains(where: { labels($0).contains(product) }),
          target.row["role"] as? String == "AXButton", target.row["enabled"] as? Bool != false,
          labels(target.row).contains("加入购物车") else { throw Failure("add_sheet_unconfirmed") }
    let summary = #"^已选\s*[:：].+[,，]\s*[1-9]\d*\s*[袋盒份件个包瓶桶提组套箱]$"#
    let area = items.filter { inScope($0.row["path"] as? String ?? "", scope) }
    let summaries = area.filter { labels($0.row).contains { $0.range(of:summary,options:.regularExpression) != nil } }
    let buttons = area.filter { $0.row["role"] as? String == "AXButton" && $0.row["box"] != nil &&
                                $0.row["enabled"] as? Bool != false && labels($0.row).contains("加入购物车") }
    if opening {
        guard scope == "w", summaries.isEmpty, buttons.count == 1,
              proof.contains(where: { labels($0).contains { $0.hasPrefix("价格") && $0.contains("元") } })
        else { throw Failure("add_sheet_unconfirmed") }
    } else {
        let quoted = proof.flatMap(labels)
        guard summaries.count == 1, buttons.count == 1,
              quoted.contains(where: { $0.range(of:summary,options:.regularExpression) != nil }),
              quoted.contains(where: { $0.range(of:#"^(?:价格\s*)?\d+(?:\.\d{1,2})?元[,，]?\s*每[^，,\s]+$"#,
                                                 options:.regularExpression) != nil })
        else { throw Failure("add_sheet_unconfirmed") }
    }
}

func requireCashierSurface(identified: Bool, opaqueInput: Bool) throws {
    guard identified && !opaqueInput else { throw Failure("unsupported_cashier") }
}

func recheckHemaOrder(_ initial: Object, _ fresh: Object, _ current: [Item], _ target: Item) throws {
    guard let bound = initial["binding"] as? NSDictionary, let reread = fresh["binding"] as? NSDictionary,
          bound.isEqual(reread), let first = initial["ref"] as? Object,
          let updated = fresh["ref"] as? Object, first["path"] as? String == updated["path"] as? String,
          target.row["path"] as? String == updated["path"] as? String else { throw Failure("stale_purchase") }
    try verifyHemaOrder(fresh,current,target)
}

func externalCashierRoute(front: String, shop: String, op: String, action: String?) throws -> Bool {
    let id = front.lowercased()
    if id == shop.lowercased() { return false }
    if ["securityagent", "coreauth", "authenticationservices"].contains(where: { id.contains($0) }) {
        throw Failure("authentication_required")
    }
    guard id.contains("alipay") else { return false }
    guard ["com.alipay.iphoneclient","com.alipay.alipay"].contains(id),
          op == "snapshot" || (op == "purchase_press" && action == "pay")
    else { throw Failure("unsupported_cashier") }
    return true
}

func orderLabels(_ row: Object) -> [String] {
    ["title","desc","value"].compactMap { (row[$0] as? String)?.trimmingCharacters(in:.whitespacesAndNewlines) }
}

func verifyHemaOrder(_ req: Object, _ items: [Item], _ target: Item) throws {
    try verifyPurchase(req,items,target,shopID:"com.wdk.hmxs")
    func parent(_ p: String) -> String { String(p.split(separator:".").dropLast().joined(separator:".")) }
    func path(_ row: Object) -> String { row["path"] as? String ?? "" }
    let rows = items.map { $0.row }
    guard let q = req["binding"] as? Object, req["action"] as? String == "submit",
          req["scope_path"] as? String == "w", q["address_mode"] as? String == "use_current",
          let total = q["total_cents"] as? Int, req["expected_total_cents"] as? Int == total,
          let goods = q["goods_cents"] as? Int, let packing = q["packing_cents"] as? Int,
          let shipping = q["shipping"] as? Object, let fee = shipping["fee_cents"] as? Int,
          total == goods + fee + packing, let lines = q["items"] as? [Object], !lines.isEmpty,
          let receipts = req["item_labels"] as? [String], receipts.count == lines.count,
          let packText = req["packing_label"] as? String, let slot = q["delivery"] as? String,
          let channel = q["payment_method"] as? String, channel == "支付宝",
          let paymentText = req["payment_label"] as? String,
          ["已选"+channel, channel+",按钮,已选中",channel+"，按钮，已选中"].contains(paymentText),
          rows.contains(where:{ ["AXStaticText","AXHeading"].contains($0["role"] as? String ?? "") && orderLabels($0).contains("确认订单") }),
          !rows.contains(where:{ $0["box"] != nil && orderLabels($0).contains("close new") })
    else { throw Failure("checkout_unconfirmed") }
    func currency(_ cents: Int) -> String {
        // AX may omit insignificant trailing zeroes but must keep the complete amount.
        let whole = cents / 100, fraction = cents % 100
        if fraction == 0 { return "\(whole)(?:\\.0{1,2})?" }
        if fraction % 10 == 0 { return "\(whole)\\.\(fraction/10)0?" }
        return String(format:"%d\\.%02d",whole,fraction)
    }
    func matches(_ row: Object, _ pat: String) -> Bool {
        orderLabels(row).contains { $0.range(of:pat,options:.regularExpression) != nil }
    }
    var sum = 0, count = 0
    var names = Set<String>()
    for line in lines {
        guard let name = line["product"] as? String, names.insert(name).inserted,
              let unit = line["sales_unit"] as? String, let qty = line["quantity"] as? Int, qty > 0,
              let unitPrice = line["unit_price_cents"] as? Int, let amount = line["line_total_cents"] as? Int,
              amount == qty * unitPrice else { throw Failure("checkout_mismatch") }
        let pattern = "^" + NSRegularExpression.escapedPattern(for:name) + #"[;；]\s*总价[:：]\s*[￥¥]"# +
            currency(amount) + #"[;；]\s*数量[:：]\s*"# + String(qty) + NSRegularExpression.escapedPattern(for:unit) + "$"
        guard receipts.filter({ $0.range(of:pattern,options:.regularExpression) != nil }).count == 1
        else { throw Failure("checkout_mismatch") }
        sum += amount; count += qty
    }
    guard sum == goods, count == lines.count,
          packText.range(of:"^环保包装费\\s*[￥¥]"+currency(packing)+"元?$",options:.regularExpression) != nil
    else { throw Failure("total_unconfirmed") }
    let candidates = rows.filter { $0["role"] as? String == "AXGenericElement" && $0["box"] != nil && orderLabels($0).contains("提交订单") }
    guard candidates.count == 1, path(candidates[0]) == path(target.row),
          target.row["enabled"] as? Bool != false, target.row["box"] != nil else { throw Failure("final_control_unconfirmed") }
    let footer = parent(path(target.row))
    let modes = rows.filter { $0["role"] as? String == "AXGenericElement" && $0["box"] != nil &&
        !Set(orderLabels($0)).isDisjoint(with:["配送,按钮,已选中","配送，按钮，已选中"]) }
    guard modes.count == 1 else { throw Failure("destination_unconfirmed") }
    guard !rows.contains(where: { parent(path($0)) == parent(path(modes[0])) &&
        matches($0, #"^.*(?:自提|到店取).*[,，]已选中$"#) }) else { throw Failure("destination_unconfirmed") }
    let content = parent(parent(path(modes[0])))
    let addressBranch = content + ".0"
    let addresses = rows.filter { $0["role"] as? String == "AXGenericElement" && $0["box"] != nil &&
        inScope(path($0),addressBranch) && !orderLabels($0).isEmpty }
    guard addresses.count == 1, path(addresses[0]) == req["address_path"] as? String,
          !inScope(path(modes[0]), addressBranch), Set(orderLabels(addresses[0])).count == 1,
          let place = orderLabels(addresses[0]).first, !place.isEmpty,
          SHA256.hash(data:Data(place.utf8)).map({String(format:"%02x",$0)}).joined() == q["address_ref"] as? String
    else { throw Failure("destination_unconfirmed") }
    let body = rows.filter { inScope(path($0),content) && $0["box"] != nil }
    let goodsLabels = body.filter { $0["role"] as? String == "AXStaticText" && orderLabels($0).contains("商品金额") }
    let peers = rows.filter { parent(path($0)) == footer && $0["box"] != nil }
    let declared = rows.filter { parent(path($0)) == parent(footer) && $0["box"] != nil &&
        !Set(orderLabels($0)).isDisjoint(with:["已选支付宝","已选微信支付"]) }
    guard !body.contains(where:{matches($0, #"^微信支付[,，]按钮[,，]已选中$"#)})
    else { throw Failure("payment_unconfirmed") }
    let currentPackaging = body.filter { matches($0,#"^环保包装费\s*[￥¥]"#) }
    guard currentPackaging.isEmpty || (currentPackaging.count == 1 && orderLabels(currentPackaging[0]).contains(packText))
    else { throw Failure("total_unconfirmed") }
    guard parent(footer) == parent(content), footer != content, goodsLabels.count == 1,
          body.filter({matches($0,#"^运费\s*[¥￥]"#)}).count == 1,
          body.filter({matches($0,#"^商品[,，]共\s*\d+\s*件$"#)}).count == 1,
          body.filter({matches($0,#"点击可切换配送时间$"#)}).count == 1,
          peers.filter({matches($0,#"^共\s*\d+\s*件合计[:：]"#)}).count == 1,
          body.filter({parent(path($0)) == parent(path(goodsLabels[0])) && matches($0,"^[¥￥]"+currency(goods)+"$")}).count == 1,
          body.filter({matches($0,"^运费\\s*[¥￥]"+currency(fee)+"元?$")}).count == 1,
          body.filter({matches($0,"^商品[,，]共\\s*\(count)\\s*件$")}).count == 1,
          body.filter({matches($0,"^"+NSRegularExpression.escapedPattern(for:slot)+#"(?:\s*[;；]\s*)+点击可切换配送时间$"#)}).count == 1,
          declared.allSatisfy({ orderLabels($0).contains("已选"+channel) }),
          peers.filter({matches($0,"^共\\s*\(count)\\s*件合计[:：]\\s*"+currency(total)+"元$")}).count == 1
    else { throw Failure("quote_changed") }
}

let hemaQuickBanner = "无需密码，极速完成付款"
let hemaQuickPriority = "优先使用此方式，按支付顺序完成付款"
let hemaQuickConfirmTitles: Set<String> = ["确认付款","确认支付","立即付款","立即支付","极速付款"]
let hemaQuickNavigation: Set<String> = ["返回","关闭","取消","更改付款方式"]

func hemaQuickWords(_ r: Object) -> Set<String> {
    Set(orderLabels(r).map { $0.replacingOccurrences(of:#"[,，]\s*按钮$"#,with:"",options:.regularExpression) }.filter { !$0.isEmpty })
}
func hemaQuickParent(_ p: String) -> String { p.split(separator:".").dropLast().joined(separator:".") }
func hemaQuickPanels(_ items: [Item]) -> Set<String> {
    let buttons = Set(items.filter { $0.row["role"] as? String == "AXButton" }.compactMap { $0.row["path"] as? String })
    return Set(items.compactMap { i -> String? in
        guard let p = i.row["path"] as? String, ["AXStaticText","AXButton"].contains(i.row["role"] as? String ?? ""),
              hemaQuickWords(i.row).contains("更改付款方式") else { return nil }
        let owner = hemaQuickParent(p)
        return buttons.contains(owner) ? hemaQuickParent(owner) : owner
    })
}

// Ordinary press may navigate by an explicitly named cashier button, never pay.
func hemaQuickPressProtected(_ items: [Item], target: Item) -> Bool {
    func amount(_ s: String) -> Bool { s.range(of:#"^支付金额[0-9]+(?:\.[0-9]{1,2})?元$"#, options:.regularExpression) != nil }
    if orderLabels(target.row).contains(where:amount) { return true }
    let labels = items.flatMap { orderLabels($0.row) }
    guard labels.contains(hemaQuickPriority) || labels.contains(hemaQuickBanner) ||
          (labels.contains(where:{ $0.hasPrefix("更改付款方式") }) && labels.contains(where:amount)) else { return false }
    guard target.row["role"] as? String == "AXButton", let p = target.row["path"] as? String,
          hemaQuickPanels(items) == [hemaQuickParent(p)] else { return true }
    var words = hemaQuickWords(target.row)
    for i in items {
        guard let child = i.row["path"] as? String, child != p, inScope(child,p) else { continue }
        guard hemaQuickParent(child) == p, i.row["role"] as? String == "AXStaticText" else { return true }
        words.formUnion(hemaQuickWords(i.row))
    }
    if words == ["取消"], labels.contains(where:{ $0.contains("取消订单") }) { return true }
    return words.count != 1 || words.isDisjoint(with:hemaQuickNavigation)
}

// The amount verifies the quote only. A commit needs a separate AXButton with
// its own explicit name (or a text caption owned directly by that button).
func hemaQuickProof(_ items: [Item], cents: Int, readUnnamedTitle: (Item) -> String? = { _ in nil },
                    canPress: (Item) -> Bool) throws -> (button: Item, signature: String) {
    func path(_ i: Item) -> String { i.row["path"] as? String ?? "" }
    let parent = hemaQuickParent
    func frame(_ r: Object) -> CGRect? {
        guard r["hidden"] as? Bool != true, let b = r["box"] as? [Double], b.count == 4,
              b.allSatisfy({ $0.isFinite }), b[2] > 0, b[3] > 0 else { return nil }
        return CGRect(x:b[0],y:b[1],width:b[2],height:b[3])
    }
    for item in items {
        let r = item.row
        if r["authInput"] as? Bool == true ||
            ["AXTextField","AXTextArea","AXSecureTextField","AXSearchField","AXComboBox"].contains(r["role"] as? String ?? "") ||
            orderLabels(r).contains(where: { $0 != hemaQuickBanner && credentialLabel($0) }) { throw Failure("authentication_required") }
    }
    let panels = hemaQuickPanels(items)
    guard cents > 0, !panels.isEmpty else { throw Failure("quick_pay_page_required") }
    guard panels.count == 1, let panel = panels.first else { throw Failure("quick_pay_mismatch") }
    let wrapper = parent(panel)
    guard parent(wrapper) == "w" else { throw Failure("quick_pay_mismatch") }
    let amount = "支付金额\(cents/100)." + String(format:"%02d",cents%100) + "元"
    let buttons = items.filter { parent(path($0)) == panel && $0.row["role"] as? String == "AXButton" }
    let buttonPaths = Set(buttons.map(path))
    var names: [String:Set<String>] = [:]
    var structure = Set<String>(), seen = Set<String>(), fields = Set<String>(), layout: [String] = []
    var quoteBox: CGRect?
    for item in items {
        let r = item.row, p = path(item), owner = parent(p), role = r["role"] as? String ?? ""
        let labels = Set(orderLabels(r).filter { !$0.isEmpty })
        guard !p.isEmpty, seen.insert(p).inserted else { throw Failure("quick_pay_mismatch") }
        let state = [p,role,r["identifier"] as? String ?? "",String(describing:r["selected"] as? Bool),
                     String(describing:r["enabled"] as? Bool)] + labels.sorted()
        layout.append(state.joined(separator:"|"))
        if p == "w", role == "AXWindow", labels == ["盒马"] { structure.insert(p); continue }
        if owner == "w", (role == "AXStaticText" && labels == ["盒马"] || role == "AXButton" && labels.isEmpty) { continue }
        if role == "AXGroup", labels.isEmpty, p == panel || !inScope(p,panel) {
            if p == panel || p == wrapper {
                guard r["hidden"] as? Bool != true, r["enabled"] as? Bool != false else { throw Failure("quick_pay_mismatch") }
            }
            structure.insert(p); continue
        }
        if buttonPaths.contains(p) || (buttonPaths.contains(owner) && role == "AXStaticText") {
            if !labels.isEmpty {
                let words = hemaQuickWords(r)
                guard frame(r) != nil, r["enabled"] as? Bool != false, words.count == 1,
                      let word = words.first, hemaQuickConfirmTitles.contains(word) || hemaQuickNavigation.contains(word)
                else { throw Failure("final_control_unconfirmed") }
                names[buttonPaths.contains(p) ? p : owner,default:[]].insert(word)
            }
            continue
        }
        guard owner == panel, labels.count == 1, let word = labels.first, let rect = frame(r), r["enabled"] as? Bool != false
        else { throw Failure("quick_pay_mismatch") }
        let field: String
        if role == "AXGenericElement", word == amount { field = "amount"; quoteBox = rect }
        else if role == "AXStaticText" {
            switch word {
            case hemaQuickBanner: field = "banner"
            case "更改付款方式": field = "change"
            case hemaQuickPriority: field = "priority"
            default:
                if word.range(of:#"^有积分抵[0-9]+\.[0-9]{2}元可选$"#,options:.regularExpression) != nil { field = "points" }
                else if word.range(of:#"^[\p{Han}]{2,16}银行信用购\(原花呗\)$"#,options:.regularExpression) != nil { field = "instrument" }
                else { throw Failure("quick_pay_mismatch") }
            }
        } else { throw Failure("quick_pay_mismatch") }
        guard fields.insert(field).inserted else { throw Failure("quick_pay_mismatch") }
    }
    guard names.values.allSatisfy({ $0.count == 1 }) else { throw Failure("final_control_unconfirmed") }
    if names.values.contains(["更改付款方式"]) { fields.insert("change") }
    guard structure.isSuperset(of:["w",wrapper,panel]), fields.isSuperset(of:["change","amount","points","instrument","priority"]),
          let quoteBox
    else { throw Failure("quick_pay_mismatch") }
    var confirmations = names.filter { !$0.value.isDisjoint(with:hemaQuickConfirmTitles) }
    // Optional read-only evidence must be the actual title of this particular
    // button in the current window. Unknown stays nil, including the generic
    // Voice Control alias “按钮”. Never infer a title from a box or AXPress.
    let peers = items.filter { parent(path($0)) == panel }
    for button in buttons where names[path(button)] == nil && button.row["enabled"] as? Bool == true {
        guard let rect = frame(button.row), rect.minY >= quoteBox.maxY,
              peers.allSatisfy({ peer in
                  if path(peer) == path(button) { return true }
                  guard let other = frame(peer.row) else { return false }
                  return rect.intersection(other).isEmpty
              }), canPress(button) else { continue }
        if let title = readUnnamedTitle(button), hemaQuickConfirmTitles.contains(title) {
            confirmations[path(button)] = [title]
            layout.append("resolved-button-title|" + path(button) + "|" + title)
        }
    }
    guard confirmations.count == 1, let key = confirmations.first?.key,
          let target = buttons.first(where:{path($0) == key}), frame(target.row) != nil, target.row["enabled"] as? Bool == true,
          let box = target.row["box"] as? [Double], canPress(target) else { throw Failure("final_control_unconfirmed") }
    // Bind the chosen control and its position for the re-read after reservation;
    // geometry can invalidate a proof, never identify a payment button.
    let text = (layout.sorted() + [key,box.map { String($0) }.joined(separator:",")]).joined(separator:"\n")
    return (target,SHA256.hash(data:Data(text.utf8)).map{String(format:"%02x",$0)}.joined())
}

func hemaQuickWindow(_ app: NSRunningApplication, _ root: AXUIElement, _ window: AXUIElement) throws -> String {
    guard app.isActive, app.bundleIdentifier == "com.wdk.hmxs",
          let focused = attr(root,"AXFocusedWindow"), CFEqual(focused,window),
          let frame = bounds(window),
          let entries = CGWindowListCopyWindowInfo([.optionOnScreenOnly,.excludeDesktopElements],kCGNullWindowID) as? [Object]
    else { throw Failure("app_not_frontmost") }
    let ids = entries.compactMap { entry -> Int? in
        guard entry[kCGWindowOwnerPID as String] as? Int32 == app.processIdentifier,
              entry[kCGWindowLayer as String] as? Int == 0, let raw = entry[kCGWindowBounds as String] as? [String:Any],
              let rect = CGRect(dictionaryRepresentation:raw as CFDictionary), rect.equalTo(frame) else { return nil }
        return entry[kCGWindowNumber as String] as? Int
    }
    guard ids.count == 1 else { throw Failure("window_unavailable") }
    return "\(app.processIdentifier):\(ids[0])"
}

// The paid H5 in the iOS-on-Mac client exposes text and links without a WebArea.
// An exact amount-bearing success marker, a separate order link and both actual
// navigation controls are required before offering a normal Quit-and-reopen.
func hemaPaidExitMarker(_ rows:[Object]) -> (String,String)? {
    let active = rows.filter { $0["hit"] as? Bool == true && $0["enabled"] as? Bool != false }
    let words = Set(active.flatMap { orderLabels($0) })
    guard words.isDisjoint(with:["确认付款","确认支付","等待付款","待付款","收银台","极速付款","无需密码，极速完成付款"]),
          !words.isDisjoint(with:["查看订单","追加商品和该订单合并配送"]),
          active.filter({ ["AXButton","AXStaticText","AXLink","AXGenericElement"].contains($0["role"] as? String ?? "") &&
              orderLabels($0).contains("完成") }).count == 1,
          active.filter({ $0["role"] as? String == "AXButton" && orderLabels($0).contains("返回") }).count == 1
    else { return nil }
    var markers:[(String,String)] = []
    for row in active where row["role"] as? String == "AXStaticText" {
        guard let path = row["path"] as? String else { continue }
        for s in Set(orderLabels(row)) where s.range(of:#"^支付成功\s*[:：]\s*[¥￥]\s*\d+(?:\.\d{1,2})?$"#,
                                                     options:.regularExpression) != nil { markers.append((path,s)) }
    }
    return markers.count == 1 ? markers[0] : nil
}

// An unnamed button is never identified by its coordinates. On a Mac that
// already allows screen reads, read its visible caption using on-device Vision.
// ScreenCaptureKit includes only Hema's own window and samples only the button.
// No permission prompt, screen image on disk, network, or input event.
func hemaCaptionCrop(button: CGRect, window: CGRect, display: CGRect) -> CGRect? {
    guard !button.isEmpty, window.contains(button), display.contains(button),
          button.height < window.height / 3, button.width * button.height < window.width * window.height / 4
    else { return nil }
    return button.offsetBy(dx: -display.minX, dy: -display.minY)
}

#if canImport(ScreenCaptureKit) && canImport(Vision)
func hemaReadPayCaption(_ image: CGImage) -> String? {
    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .accurate
    request.recognitionLanguages = ["zh-Hans","en-US"]
    request.usesLanguageCorrection = false
    guard (try? VNImageRequestHandler(cgImage:image, options:[:]).perform([request])) != nil,
          let lines = request.results, lines.count == 1,
          let text = lines[0].topCandidates(1).first, text.confidence >= 0.8 else { return nil }
    let word = text.string.filter { !$0.isWhitespace }
    return hemaQuickConfirmTitles.contains(word) ? word : nil
}

private final class HemaCropResult: @unchecked Sendable {
    let done = DispatchSemaphore(value:0)
    var image: CGImage?
}
#endif

func hemaVisibleButtonTitle(_ item: Item, in window: AXUIElement, app: NSRunningApplication) -> String? {
#if canImport(ScreenCaptureKit) && canImport(Vision)
    guard #available(macOS 14.0,*), CGPreflightScreenCaptureAccess(),
          app.bundleIdentifier == "com.wdk.hmxs", item.row["role"] as? String == "AXButton",
          item.row["enabled"] as? Bool == true, let area = bounds(item.element),
          let frame = bounds(window), hemaCaptionCrop(button:area, window:frame, display:frame) != nil else { return nil }
    let root = AXUIElementCreateApplication(app.processIdentifier)
    guard let ref = try? hemaQuickWindow(app,root,window),
          let id = ref.split(separator:":").last.flatMap({UInt32($0)}),
          let entries = CGWindowListCopyWindowInfo(.optionIncludingWindow,id) as? [Object],
          let entry = entries.first, (entry[kCGWindowSharingState as String] as? Int ?? 0) > 0 else { return nil }
    let rect = [area.minX,area.minY,area.width,area.height].map { Double($0) }
    func stillHere() -> Bool {
        (try? hemaQuickWindow(app,root,window)) == ref && bounds(item.element) == area &&
            hit(item.element,rect,AXUIElementCreateSystemWide(),forPress:true) != nil
    }
    guard stillHere() else { return nil }
    let result = HemaCropResult(), deadline = DispatchTime.now() + 4
    let pid = app.processIdentifier
    SCShareableContent.getExcludingDesktopWindows(true, onScreenWindowsOnly:true) { content, error in
        guard error == nil, let content, DispatchTime.now() < deadline,
              let target = content.windows.first(where:{ $0.windowID == id && $0.owningApplication?.processID == pid }),
              target.frame == frame else { result.done.signal(); return }
        let displays = content.displays.filter { $0.frame.contains(area) }
        guard displays.count == 1, let display = displays.first,
              let crop = hemaCaptionCrop(button:area,window:frame,display:display.frame) else { result.done.signal(); return }
        let filter = SCContentFilter(display:display, including:[target])
        let config = SCStreamConfiguration()
        config.sourceRect = crop
        let scale = max(CGFloat(2),CGFloat(filter.pointPixelScale))
        config.width = Int(ceil(crop.width * scale)); config.height = Int(ceil(crop.height * scale))
        config.showsCursor = false; config.capturesAudio = false
        if #available(macOS 14.2,*) { config.includeChildWindows = false; filter.includeMenuBar = false }
        SCScreenshotManager.captureImage(contentFilter:filter,configuration:config) { image,error in
            if error == nil { result.image = image }
            result.done.signal()
        }
    }
    guard result.done.wait(timeout:deadline) == .success, let image = result.image,
          stillHere(), let caption = hemaReadPayCaption(image), stillHere() else { return nil }
    return caption
#else
    return nil
#endif
}

// The AX list can recycle a product's accessibility node before its screen cell
// moves. Never use an AX product title/position or AXPress to aim this action.
// All screen coordinates here use Quartz global points (top-left, incl. multiple displays).
private func vcKey(_ value:String) -> String {
    value.precomposedStringWithCompatibilityMapping.filter { !$0.isWhitespace }.lowercased()
        .replacingOccurrences(of:"約",with:"约")
}
private func vcBox(_ item:Item) -> CGRect? {
    guard let a = item.row["box"] as? [Double], a.count == 4, a.allSatisfy({$0.isFinite}),
          a[2] > 0, a[3] > 0 else { return nil }
    return CGRect(x:a[0],y:a[1],width:a[2],height:a[3])
}
// AX frames use fractional points; intersection() may lose a few ULPs when
// reconstructing a width at a large global X. Never tolerate a displaced pixel.
private func vcSameRect(_ a:CGRect?,_ b:CGRect) -> Bool {
    guard let a else {return false}
    return abs(a.minX-b.minX) <= 0.01 && abs(a.minY-b.minY) <= 0.01 &&
           abs(a.maxX-b.maxX) <= 0.01 && abs(a.maxY-b.maxY) <= 0.01
}
private func vcLabels(_ item:Item) -> [String] { orderLabels(item.row).map(vcKey) }
private func vcMatch(_ s:String,_ regex:String) -> Bool { s.range(of:regex,options:.regularExpression) != nil }
private func vcPackSpecs(_ text:String) -> [String] {
    // Same fixed-unit suffix shapes exposed by Hema cart rows. A substring
    // ("80g" in "680g"), partial fruit pack, or duplicate spec is not proof.
    let label = text.precomposedStringWithCompatibilityMapping.lowercased().replacingOccurrences(of:"約",with:"约")
    let weight = #"\d+(?:\.\d+)?\s*(?:kg|g|千克|克)"#
    let unit = #"\d+(?:\.\d+)?\s*(?:kg|g|千克|克|ml|l|毫升|升|枚|个|只|片|袋|盒|包)"#
    let patterns = [#"(?<![\d.])([1-9]\d*\s*(?:粒|个|枚)装)\s*(约?\s*"# + weight + #")\s*$"#,
                    #"(?<![\d.])("# + unit + #"(?:\s+"# + unit + #")*(?:\s*/\s*(?:袋|盒|包|瓶|桶|份|枚|个))?(?:\s*[x×*]\s*\d+\s*(?:袋|盒|包|枚|个)?)?)\s*$"#]
    for pattern in patterns {
        guard let re = try? NSRegularExpression(pattern:pattern),
              let m = re.firstMatch(in:label,range:NSRange(label.startIndex...,in:label)) else {continue}
        return (1..<m.numberOfRanges).compactMap { Range(m.range(at:$0),in:label).map({vcKey(String(label[$0]))}) }
    }
    return []
}
private struct VCCartWant {
    let product:String, unit:String, specs:[String], cents:Int, quantity:Int, footer:Int
    init(_ r:Object) throws {
        guard let name = r["expected_product"] as? String, (2...160).contains(name.count),
              let unit = r["expected_sales_unit"] as? String, (1...8).contains(unit.count),
              let specs = r["expected_specs"] as? [String], (1...12).contains(specs.count),
              specs.allSatisfy({ !vcKey($0).isEmpty && $0.count <= 80 }),
              specs.map(vcKey).sorted() == vcPackSpecs(name).sorted(),
              let cents = r["expected_unit_price_cents"] as? Int, cents > 0,
              let q = r["expected_quantity"] as? Int, (1...9999).contains(q),
              let footer = r["expected_footer_cents"] as? Int, footer >= 0
        else { throw Failure("visual_cart_request_unconfirmed") }
        self.product = vcKey(name); self.unit = vcKey(unit); self.specs = specs.map(vcKey)
        self.cents = cents; self.quantity = q; self.footer = footer
    }
}
private func vcPrice(_ raw:String) -> (Int,String)? {
    let s = vcKey(raw), parts = s.components(separatedBy:"/")
    guard parts.count <= 2, vcMatch(parts[0],#"^¥[0-9]{1,7}(?:\.[0-9]{1,2})?$"#),
          let n = Decimal(string:String(parts[0].dropFirst()),locale:Locale(identifier:"en_US_POSIX"))
    else { return nil }
    return (NSDecimalNumber(decimal:n*100).intValue, parts.count == 2 ? parts[1] : "")
}
private func vcBanned(_ s:String) -> Bool {
    vcMatch(s,"推荐|广告|换购|凑单|缺货|失效|无货|售罄|售完|下架|选相似|找相似|不可售|暂不售|预计.*可售|到货通知|替换|猜你喜欢")
}
private struct VCCartArea {
    let region:CGRect, column:CGRect, store:Item, footer:Item
    let footerBox:CGRect, eligibility:String?
    let checkoutScope:[Item]
}
private func vcCartArea(_ items:[Item],_ w:VCCartWant,window:CGRect) throws -> VCCartArea {
    func path(_ item:Item)->String { item.row["path"] as? String ?? "" }
    let byParent = Dictionary(grouping:items,by:{hemaQuickParent(path($0))})
    guard let f = hemaCartFooter(items), f.cents == w.footer,
          let peers = byParent[f.parent],
          let manage = peers.first(where:{vcLabels($0).contains("管理")}), let mg = vcBox(manage),
          let total = peers.first(where:{vcLabels($0).contains(where:{$0.hasPrefix("合计:")})}),
          let fb = vcBox(total),
          let endY = peers.filter({vcLabels($0).contains(where:{$0.hasPrefix("全选按钮,") || $0 == "结算按钮" || $0.hasPrefix("合计:")})}).compactMap(vcBox).map(\.minY).min(),
          mg.maxY < endY else { throw Failure("visual_cart_footer_unconfirmed") }
    var storeKey:String?, storeStart:CGFloat?, eligible:[String] = [], checks:[CGRect] = [], checkItems:[Item] = []
    var eligibility:String?
    var endOfGoods = endY
    for i in items {
        let labels = vcLabels(i), p = path(i)
        if labels.contains(where:{$0 == "推荐,recommend" || ["为你推荐","猜你喜欢","去凑单"].contains($0)}) {
            if let b = vcBox(i), b.minY > mg.maxY { endOfGoods = min(endOfGoods,b.minY) }
            break
        }
        if hemaQuickParent(p) == f.parent && labels.contains(where:{$0.hasPrefix("全选按钮,")}) { break }
        if labels.contains(where:{vcMatch($0,#"(?:^|,)店铺[^,]*按钮,(?:已选中|未选中|部分选中)$"#)}) {
            let scope = hemaQuickParent(hemaQuickParent(p))
            guard storeKey == nil, !scope.isEmpty else { throw Failure("visual_cart_store_unconfirmed") }
            storeKey = scope; storeStart = vcBox(i)?.minY; continue
        }
        guard let k = storeKey, inScope(p,k), labels.contains(where:{vcMatch($0,#"^商品选中按钮,(?:未选中|已选中)$"#)}) else { continue }
        let parent = hemaQuickParent(p), family = byParent[parent] ?? []
        checkItems.append(i)
        if let box = vcBox(i), box.maxY > mg.maxY, box.minY < endY {
            checks.append(box)
        }
        guard !family.contains(where:{vcLabels($0).contains(where:vcBanned)}),
              family.filter({vcLabels($0).contains(where:{vcMatch($0,#"^商品选中按钮,"#)})}).count == 1,
              family.contains(where:{vcLabels($0).contains(where:{vcMatch($0,#"^(?:增加|增加数量|\+),?按钮$"#)})}),
              family.contains(where:{vcLabels($0).contains(where:{vcMatch($0,#"^(?:减少|减少数量|-),?按钮$"#)})}),
              family.filter({vcLabels($0).map({$0.trimmingCharacters(in:CharacterSet(charactersIn:"\u{fffc}"))}).contains(w.product)}).count == 1 else { continue }
        eligible.append(parent)
        let ps = family.flatMap({Set(vcLabels($0)).compactMap(vcPrice)})
        guard ps.count == 1, ps[0].0 == w.cents, ps[0].1 == w.unit else { eligibility = "visual_cart_price_unconfirmed"; continue }
        let q = family.filter({$0.row["role"] as? String == "AXTextField"})
        guard q.count == 1 else { eligibility = "visual_cart_quantity_unconfirmed"; continue }
        let numbers = Set(vcLabels(q[0]).compactMap { s -> Int? in
            guard vcMatch(s,#"^(?:购买数量[:：]?)?[1-9]\d*$"#) else { return nil }
            return Int(s.filter(\.isNumber))
        })
        guard numbers.count == 1 else { eligibility = "visual_cart_quantity_unconfirmed"; continue }
        if numbers.first != w.quantity { eligibility = "visual_cart_quantity_mismatch" }
    }
    if eligible.count != 1 { eligibility = "visual_cart_item_not_unique" }
    guard let k = storeKey, let store = items.first(where:{path($0) == k}), let headerY = storeStart
    else { throw Failure("visual_cart_store_unconfirmed") }
    guard let first = checks.first, first.width > 0, checks.allSatisfy({abs($0.minX-first.minX) <= 2 && abs($0.width-first.width) <= 2}),
          let storeRect = vcBox(store) else { throw Failure("visual_cart_column_unconfirmed") }
    let top = max(window.minY,storeRect.minY,mg.maxY,headerY), bottom = min(endOfGoods,storeRect.maxY,window.maxY)
    let left = max(first.minX,window.minX,storeRect.minX), right = min(storeRect.maxX,window.maxX)
    guard bottom > top, right-left > 3*first.width, first.maxX < right else { throw Failure("visual_cart_list_not_visible") }
    let region = CGRect(x:left,y:top,width:right-left,height:bottom-top)
    // Only the store/list viewport below the fixed address/title and above the
    // stationary footer. No AX product's reported Y constrains the visual search.
    for peer in peers where peer.row["role"] as? String == "AXButton" && vcLabels(peer).contains(where:{
        vcMatch($0,"【|收货地址|配送至|切换地址|配送地址|新增地址")
    }) {
        if let b = vcBox(peer), region.intersects(b) { throw Failure("visual_cart_crop_unconfirmed") }
    }
    return VCCartArea(region:region,column:CGRect(x:first.minX,y:top,width:first.width,height:bottom-top),
                      store:store,footer:total,footerBox:fb,eligibility:eligibility,checkoutScope:checkItems)
}

private struct VCWord {
    let text:String, rect:CGRect, confidence:Float
}
private struct VCRing {
    let center:CGPoint, diameter:CGFloat, selected:Bool
}
private func vcLocate(_ words:[VCWord],_ rings:[VCRing],column:CGRect,w:VCCartWant,eligibility:String? = nil) throws -> VCRing {
    // Read the visible words independently from the AX node order/vertical boxes.
    let goods = words.filter { $0.rect.minX > column.maxX && !$0.rect.isEmpty }
    let names = goods.filter { vcKey($0.text) == w.product }
    guard names.count == 1 else { throw Failure(names.isEmpty ? "visual_cart_name_not_seen" : "visual_cart_name_not_unique") }
    guard names[0].confidence >= 0.25 else { throw Failure("visual_cart_name_confidence") }
    let n = names[0].rect
    let priceLane = goods.filter { word in
        let r = word.rect
        return abs(n.minX-r.minX) < max(n.height,r.height)*1.8 &&
            r.midY > n.midY && r.minY-n.maxY < column.width*2.5 && vcPrice(word.text) != nil
    }
    guard priceLane.count == 1, let p = priceLane.first, p.confidence >= 0.25,
          let am = vcPrice(p.text), am.0 == w.cents, am.1 == w.unit
    else { throw Failure("visual_cart_visible_price_unconfirmed") }
    let span = p.rect.maxY-n.minY
    let row = words.filter { $0.rect.minX >= column.maxX && $0.rect.maxY >= n.minY &&
        $0.rect.minY <= p.rect.maxY && $0.confidence >= 0.15 }
    let thumb = row.filter { $0.rect.maxX < n.minX + n.height*0.30 }
    // Native stock overlays can wrap across two lines. A clock alone is never
    // evidence: bind the marker and time to the SAME thumbnail as the exact SKU.
    let estimate = thumb.filter { vcKey($0.text).contains("预计今日") }
    var times = Set<String>()
    for label in estimate {
        for s in thumb where s.rect.midY >= label.rect.midY-label.rect.height/2 &&
             s.rect.minY <= label.rect.maxY+label.rect.height && abs(s.rect.midX-label.rect.midX) <= label.rect.width {
            let str = vcKey(s.text)
            if let range = str.range(of:#"(?<!\d)(?:[01]\d|2[0-3]):[0-5]\d(?!\d)"#,options:.regularExpression) {
                times.insert(String(str[range]))
            }
        }
    }
    if times.count == 1 || row.contains(where:{vcMatch(vcKey($0.text),"不可售|暂不售|售罄|已售完|无货|失效|已下架")}) {
        throw Failure("visual_cart_not_available",restockTime:times.count == 1 ? times.first : nil)
    }
    guard estimate.isEmpty else { throw Failure("visual_cart_availability_unconfirmed") }
    if let e = eligibility { throw Failure(e) }
    guard names[0].confidence >= 0.45 else { throw Failure("visual_cart_name_confidence") }
    let negatives = words.filter { vcBanned(vcKey($0.text)) }
    if negatives.contains(where:{ let s = vcKey($0.text), r = $0.rect
        let section = ["猜你喜欢","为你推荐","推荐","广告","推荐,recommend","失效商品","不可售商品"].contains(s)
        return (section && r.minY <= p.rect.maxY) ||
            (r.maxY > n.minY - n.height && r.minY < p.rect.maxY + p.rect.height/2)
    }) { throw Failure("visual_cart_excluded_area") }
    // A price from the *next* product cannot complete an earlier title.
    if goods.contains(where:{ word in
        word.rect.midY > n.maxY && word.rect.midY < p.rect.minY &&
            abs(word.rect.minX-n.minX) < n.height*1.5 && word.rect.width >= n.width*0.65 &&
            vcKey(word.text) != w.product
    }) { throw Failure("visual_cart_row_separation_unconfirmed") }
    let candidates = rings.filter { circle in
        let y = circle.center.y
        return column.contains(circle.center) && y >= n.midY && y <= p.rect.midY &&
            abs(y - (n.minY + p.rect.maxY)/2) <= max(circle.diameter,span*0.34)
    }
    guard candidates.count == 1 else { throw Failure("visual_cart_empty_checkbox_unconfirmed") }
    // A replacement offer or disabled item has no active quantity stepper.
    // Demand its visible quantity explicitly, to the right of this very price.
    let quantities = row.filter { $0.rect.minX > p.rect.maxX && abs($0.rect.midY-p.rect.midY) <= p.rect.height &&
         vcMatch(vcKey($0.text),#"^[−﹣–-]?[1-9][0-9]{0,3}\+?$"#) }
    guard quantities.count == 1, let q = Int(vcKey(quantities[0].text).filter(\.isNumber)),
          q == w.quantity else { throw Failure("visual_cart_visible_quantity_unconfirmed") }
    return candidates[0]
}

#if canImport(ScreenCaptureKit) && canImport(Vision)
private func vcOCR(_ image:CGImage,region:CGRect) throws -> [VCWord] {
    let r = VNRecognizeTextRequest()
    r.recognitionLevel = .accurate; r.recognitionLanguages = ["zh-Hans","en-US"]
    r.usesLanguageCorrection = false
    do { try VNImageRequestHandler(cgImage:image,options:[:]).perform([r]) }
    catch { throw Failure("visual_cart_ocr_failed") }
    return (r.results ?? []).compactMap { line in
        guard let candidate = line.topCandidates(1).first else { return nil }
        let b = line.boundingBox
        let rect = CGRect(x:region.minX+b.minX*region.width,y:region.minY+(1-b.maxY)*region.height,
                          width:b.width*region.width,height:b.height*region.height)
        return VCWord(text:candidate.string,rect:rect,confidence:candidate.confidence)
    }
}

// In the AX-supplied horizontal checkbox column only, detect an actual circular
// neutral outline with a clear white interior. Never synthesize a clickable
// point from row height, the AX checkbox Y, a filled badge, or a blank patch.
private func vcRings(_ image:CGImage,region:CGRect,column:CGRect) -> [VCRing] {
    let sx = CGFloat(image.width)/region.width, sy = CGFloat(image.height)/region.height
    let a = column.intersection(region)
    guard !a.isNull, a.width > 0, abs(sx/sy-1) < 0.025 else { return [] }
    let l = max(0,Int(ceil((a.minX-region.minX)*sx))), r = min(image.width,Int(floor((a.maxX-region.minX)*sx)))
    let h = image.height, w = r-l
    guard (8...512).contains(w), (8...8192).contains(h),
          let strip = image.cropping(to:CGRect(x:l,y:0,width:w,height:h)) else {return []}
    var rgba = [UInt8](repeating:0,count:w*h*4), binary = [UInt8](repeating:0,count:w*h)
    let ok = rgba.withUnsafeMutableBytes { bytes -> Bool in
        let info = CGImageAlphaInfo.premultipliedLast.rawValue | CGBitmapInfo.byteOrder32Big.rawValue
        guard let ctx = CGContext(data:bytes.baseAddress,width:w,height:h,bitsPerComponent:8,bytesPerRow:w*4,
                                  space:CGColorSpaceCreateDeviceRGB(),bitmapInfo:info) else { return false }
        ctx.draw(strip,in:CGRect(x:0,y:0,width:w,height:h)); return true
    }
    guard ok else { return [] }
    func neutral(_ i:Int,_ low:Int,_ high:Int)->Bool {
        let j = 4*i, lowValue = min(rgba[j],rgba[j+1],rgba[j+2]), highValue = max(rgba[j],rgba[j+1],rgba[j+2])
        return highValue-lowValue <= 24 && Int(lowValue) >= low && Int(highValue) <= high && rgba[j+3] >= 245
    }
    for i in binary.indices {
        if neutral(i,55,244) { binary[i] = 1; continue }
        let j = 4*i, rr = Int(rgba[j]), gg = Int(rgba[j+1]), bb = Int(rgba[j+2])
        // Only the blue/cyan Hema selection color, never a disabled gray disk.
        if bb > 115 && gg > 70 && bb-rr >= 48 && gg-rr >= 25 && rgba[j+3] >= 245 { binary[i] = 2 }
    }
    var found:[VCRing] = []
    for start in binary.indices where binary[start] != 0 {
        let kind = binary[start]
        var queue = [start], pos = 0, x0 = w, x1 = -1, y0 = h, y1 = -1
        binary[start] = 0
        while pos < queue.count {
            let i = queue[pos], y = i/w, x = i%w; pos += 1
            x0 = min(x0,x); x1 = max(x1,x); y0 = min(y0,y); y1 = max(y1,y)
            for yy in max(0,y-1)...min(h-1,y+1) { for xx in max(0,x-1)...min(w-1,x+1) {
                let z = yy*w+xx
                if binary[z] == kind { binary[z] = 0; queue.append(z) }
            } }
        }
        let dx = Double(x1-x0+1), dy = Double(y1-y0+1), cx = Double(x0+x1)/2, cy = Double(y0+y1)/2
        guard x0 > 0, x1 < w-1, y0 > 0, y1 < h-1, min(dx,dy) >= max(7,Double(w)*0.20),
              max(dx,dy) <= Double(w)*0.92, (0.84...1.19).contains(dx/dy) else {continue}
        let density = Double(queue.count)/(dx*dy)
        let center = CGPoint(x:region.minX+(CGFloat(l)+cx+0.5)/sx,y:region.minY+(cy+0.5)/sy)
        let diameter = (dx/sx+dy/sy)/2
        if kind == 2 {
            // A filled disk must contain the sloping two arms of a white tick.
            // A blue circle/plus/minus in a sidebar is not a checked box.
            guard (0.49...0.83).contains(density) else {continue}
            var bins = [[Double]](repeating:[],count:5), radial = 0
            for i in queue where hypot(2*(Double(i%w)-cx)/dx,2*(Double(i/w)-cy)/dy) <= 1.10 { radial += 1 }
            guard Double(radial)/Double(queue.count) > 0.98 else {continue}
            for yy in y0...y1 { for xx in x0...x1 {
                let u = (Double(xx)-cx)/dx, v = (Double(yy)-cy)/dy
                if abs(u) < 0.28 && abs(v) < 0.25 && neutral(yy*w+xx,216,255) {
                    bins[min(4,max(0,Int((u+0.28)*5/0.56)))].append(v)
                }
            } }
            guard bins.allSatisfy({!$0.isEmpty}) else {continue}
            let mean = bins.map { $0.reduce(0,+)/Double($0.count) }
            if mean[1] > mean[0]+0.02 && mean[1] > mean[4]+0.12 && mean[2] > mean[3] && mean[3] > mean[4] {
                found.append(VCRing(center:center,diameter:diameter,selected:true))
            }
            continue
        }
        guard density < 0.55 else {continue}
        var sectors = Set<Int>(), perimeter = 0
        for i in queue {
            let vx = 2*(Double(i%w)-cx)/dx, vy = 2*(Double(i/w)-cy)/dy, rr = hypot(vx,vy)
            if (0.65...1.13).contains(rr) {
                sectors.insert(Int(floor((atan2(vy,vx)+Double.pi)*16/(2*Double.pi)))%16)
                perimeter += 1
            }
        }
        guard sectors.count == 16, Double(perimeter)/Double(queue.count) >= 0.93 else {continue}
        var white = true
        for yy in y0...y1 { for xx in x0...x1 {
            if hypot(2*(Double(xx)-cx)/dx,2*(Double(yy)-cy)/dy) < 0.53 && !neutral(yy*w+xx,245,255) { white = false }
        } }
        if white { found.append(VCRing(center:center,diameter:diameter,selected:false)) }
    }
    return found
}

@available(macOS 14.2,*)
private func vcCapture(_ region:CGRect,_ frame:CGRect,pid:pid_t,id:CGWindowID,stillCart:@escaping () -> Bool) throws -> CGImage {
    guard CGPreflightScreenCaptureAccess() else { throw Failure("visual_cart_screen_permission") }
    let entries = CGWindowListCopyWindowInfo(.optionIncludingWindow,id) as? [Object]
    guard let entry = entries?.first, entry[kCGWindowNumber as String] as? UInt32 == id,
          entry[kCGWindowOwnerPID as String] as? Int32 == pid, (entry[kCGWindowSharingState as String] as? Int ?? 0) > 0
    else { throw Failure("visual_cart_window_unshareable") }
    let result = HemaCropResult(), deadline = DispatchTime.now() + 5
    SCShareableContent.getExcludingDesktopWindows(true,onScreenWindowsOnly:true) { content,error in
        guard error == nil, let c = content, DispatchTime.now() < deadline,
              let target = c.windows.first(where:{$0.windowID == id && $0.owningApplication?.processID == pid}),
              vcSameRect(target.frame,frame), frame.contains(region), c.displays.filter({$0.frame.contains(region)}).count == 1,
              let display = c.displays.first(where:{$0.frame.contains(region)}) else {result.done.signal(); return}
        let cfg = SCStreamConfiguration(), filter = SCContentFilter(display:display,including:[target])
        filter.includeMenuBar = false; cfg.includeChildWindows = false
        cfg.showsCursor = false; cfg.capturesAudio = false
        cfg.sourceRect = region.offsetBy(dx:-display.frame.minX,dy:-display.frame.minY)
        cfg.width = Int(floor(region.width)); cfg.height = Int(floor(region.height))
        cfg.scalesToFit = true; cfg.destinationRect = CGRect(x:0,y:0,width:cfg.width,height:cfg.height)
        guard DispatchTime.now() < deadline, stillCart() else {result.done.signal(); return}
        SCScreenshotManager.captureImage(contentFilter:filter,configuration:cfg) { img,err in
            if err == nil, DispatchTime.now() < deadline, stillCart() { result.image = img }
            result.done.signal()
        }
    }
    guard result.done.wait(timeout:deadline) == .success, let image = result.image,
          image.width == Int(floor(region.width)), image.height == Int(floor(region.height)) else {
        throw Failure("visual_cart_capture_unavailable")
    }
    return image
}
#endif

private func vcOperate(_ request:Object,items:[Item],window:AXUIElement,app:NSRunningApplication,root:AXUIElement,toggle:Bool) throws {
#if canImport(ScreenCaptureKit) && canImport(Vision)
    guard #available(macOS 14.2,*) else { throw Failure("visual_cart_screen_unsupported") }
    guard CGPreflightScreenCaptureAccess() else { throw Failure("visual_cart_screen_permission") }
    let w = try VCCartWant(request), sys = AXUIElementCreateSystemWide()
    let ref = try hemaQuickWindow(app,root,window)
    guard let id = ref.split(separator:":").last.flatMap({UInt32($0)}), let frame = bounds(window) else {throw Failure("window_unavailable")}
    func current() -> Bool {
        (try? hemaQuickWindow(app,root,window)) == ref && vcSameRect(bounds(window),frame)
    }
    func footerHere(_ a:VCCartArea) -> Bool {
        guard current(), vcSameRect(bounds(a.footer.element),a.footerBox) else {return false}
        var hit:AXUIElement?
        guard AXUIElementCopyElementAtPosition(sys,Float(a.footerBox.midX),Float(a.footerBox.midY),&hit) == .success,
              let hit, parentOf(window,hit) else {return false}
        let live = ["AXTitle","AXDescription","AXValue"].compactMap {attr(a.footer.element,$0) as? String}
        return live.contains { raw in
            let t = vcKey(raw)
            return t.hasPrefix("合计:") && vcPrice(String(t.dropFirst(3))).map({$0.0 == w.footer && $0.1.isEmpty}) == true
        }
    }
    func evidence(_ rows:[Item]) throws -> (VCCartArea,VCRing) {
        let a = try vcCartArea(rows,w,window:frame)
        guard footerHere(a) else { throw Failure("visual_cart_footer_unconfirmed") }
        let img = try vcCapture(a.region,frame,pid:app.processIdentifier,id:id,stillCart:{footerHere(a)})
        guard footerHere(a) else { throw Failure("visual_cart_changed") }
        let words = try vcOCR(img,region:a.region)
        let ring = try vcLocate(words,vcRings(img,region:a.region,column:a.column),column:a.column,w:w,eligibility:a.eligibility)
        return (a,ring)
    }
    func pointStillCart(_ a:VCCartArea,_ r:VCRing) -> Bool {
        guard footerHere(a), a.region.contains(r.center), a.column.contains(r.center) else {return false}
        var target:AXUIElement?
        guard AXUIElementCopyElementAtPosition(sys,Float(r.center.x),Float(r.center.y),&target) == .success,
              let target, parentOf(a.store.element,target) else {return false}
        // A stale checkbox may name the wrong SKU; only the visual SKU identifies
        // the item. Still require a product checkbox, not an overlay or other action.
        return a.checkoutScope.contains { directControlHit($0.element,target) && attr($0.element,"AXEnabled") as? Bool != false }
    }
    let (a,r) = try evidence(items)
    guard pointStillCart(a,r) else { throw Failure("visual_cart_hit_unconfirmed") }
    if toggle {
        guard !r.selected else { throw Failure("visual_cart_already_selected") }
        let rows = try collect(window,taobao:false,detailOnly:false,protectedShop:true,purchasing:true)
        let (b,s) = try evidence(rows)
        guard vcSameRect(a.region,b.region), vcSameRect(a.column,b.column), !s.selected, s.center == r.center,
              pointStillCart(b,s) else { throw Failure("visual_cart_changed") }
        try click(s.center) { purchaseDispatched = true }
    }
    emit(["matched":true,"selected":r.selected,"unit_price_cents":w.cents,"sales_unit":w.unit,
          "quantity":w.quantity,"footer_cents":w.footer,"dispatched":toggle] as Object)
#else
    throw Failure("visual_cart_screen_unsupported")
#endif
}

// Public Hema search shelf only. All boxes are in Quartz screen points. A
// source can only be a requested product card; no "whole window then crop".
private func shPath(_ i:Item)->String { i.row["path"] as? String ?? "" }
private func shRole(_ i:Item)->String { i.row["role"] as? String ?? "" }
private func shLabels(_ i:Item)->Set<String> {
    Set(orderLabels(i.row).map { $0.trimmingCharacters(in:CharacterSet(charactersIn:"\u{fffc} ").union(.whitespacesAndNewlines)) }.filter{!$0.isEmpty})
}
private func shelfField(_ i:Item)->Bool { ["AXTextField","AXSearchField"].contains(shRole(i)) }
private func shelfSort(_ i:Item)->Bool {
    ["AXButton","AXRadioButton","AXGenericElement"].contains(shRole(i)) && shLabels(i).contains {
        ["销量","综合","价格","筛选"].contains($0.components(separatedBy:CharacterSet(charactersIn:",，")).first ?? "")
    }
}
private func shPrice(_ i:Item)->Bool {
    shRole(i) == "AXStaticText" && shLabels(i).contains { vcMatch($0,#"^[￥¥]\s*\d+(?:\.\d{1,2})?\s*每[^，,\s]{1,8}$"#) }
}
private func shAdd(_ i:Item)->Bool {
    shRole(i) == "AXButton" && shLabels(i).contains { vcMatch($0,#"^购物车[,，]\s*\d+$"#) }
}
private func shPublic(_ s:String,limit:Int)->Bool {
    !s.isEmpty && s.count <= limit && s == s.trimmingCharacters(in:.whitespacesAndNewlines) &&
    s.unicodeScalars.allSatisfy { !CharacterSet.controlCharacters.contains($0) } &&
    !vcMatch(s,"收货|地址|联系人|手机号|电话|订单|验证码|密码|1[3-9][0-9]{9}")
}
private struct ShelfRequest {
    let query:String, products:[String]
    init(_ r:Object) throws {
        guard let q = r["query"] as? String, shPublic(q,limit:80), let p = r["products"] as? [String],
              (1...3).contains(p.count), p.allSatisfy({shPublic($0,limit:160) && $0.count >= 2}),
              Set(p.map(vcKey)).count == p.count else { throw Failure("shelf_invalid_request") }
        query=q; products=p
    }
}
private struct ShelfCard {
    let owner:Item, name:Item, price:Item, add:Item
    let box:CGRect, nameBox:CGRect
}
private struct ShelfTile {
    let card:ShelfCard, picture:CGRect, caption:CGRect, source:CGRect, rivals:[String]
    // UIKit may route a bare photo directly to this *exact* grid AXGroup.
    // Never present for a real AXImage, and never substitute an outer scroll/window.
    let bareGrid:Item?
}
private func shelfPhotoHit<E>(_ hit:E,card:E,bareGrid:E?,owned:(E,E)->Bool,same:(E,E)->Bool)->Bool {
    owned(card,hit) || bareGrid.map{same($0,hit)} == true
}
private struct ShelfPlan {
    let field:Item, sort:Item, tiles:[ShelfTile]
}
private func shelfPlan(_ items:[Item],_ req:ShelfRequest,window:CGRect) throws -> ShelfPlan {
    let cells = items.filter { vcBox($0) != nil && $0.row["enabled"] as? Bool != false }
    let groups = Dictionary(grouping:cells,by:{hemaQuickParent(shPath($0))})
    let paths = Dictionary(grouping:cells,by:shPath)
    guard !cells.contains(where:{ ["AXDialog","AXSheet","AXSecureTextField"].contains(shRole($0)) ||
        !shLabels($0).isDisjoint(with:["确认订单","提交订单","收银台","请先登录","手机号登录","结算按钮","管理收货地址","安全验证","请完成验证"]) })
    else { throw Failure("shelf_page_unconfirmed") }
    let fields = cells.filter(shelfField)
    guard fields.count == 1, let field = fields.first, shLabels(field).contains(req.query), let fb = vcBox(field),
          let sort = groups[hemaQuickParent(shPath(field))]?.first(where: { shelfSort($0) &&
              (vcBox($0)?.minY ?? -1) >= fb.minY }), let sb = vcBox(sort)
    else { throw Failure("shelf_query_unconfirmed") }
    func prove(_ title:Item)->ShelfCard? {
        let k = hemaQuickParent(shPath(title))
        guard let family = groups[k], paths[k]?.count == 1, let owner = paths[k]?.first,
              ["AXGroup","AXCell","AXListItem"].contains(shRole(owner)),
              let b = vcBox(owner), let n = vcBox(title), n.minY >= max(fb.maxY,sb.maxY), b.contains(n),
              b.width >= 45, b.width < window.width*0.95, b.height <= b.width*3.4,
              b.minY >= max(fb.maxY,sb.maxY), window.contains(b),
              family.filter(shPrice).count == 1, let p = family.first(where:shPrice), let pb=vcBox(p),
              family.filter(shAdd).count == 1, let a = family.first(where:shAdd), let ab=vcBox(a),
              b.contains(pb), b.contains(ab), pb.midY > n.maxY, ab.midY > n.maxY,
              pb.midX < ab.midX, abs(pb.midY-ab.midY) <= max(pb.height,ab.height),
              n.height >= 7, n.height < b.width*0.45, n.width >= b.width*0.33 else { return nil }
        return ShelfCard(owner:owner,name:title,price:p,add:a,box:b,nameBox:n)
    }
    // The verified UIKit bare-photo layout is a two-column grid: the upper
    // square in EACH real AXGroup is the photo and the title sits below. No
    // offsets from screen/header/list origins. A same-row sibling confirms scale.
    let names = cells.filter { shRole($0) == "AXGenericElement" && !shLabels($0).isEmpty }
    let catalog = names.compactMap(prove)
    var tiles:[ShelfTile] = []
    for product in req.products {
        let hitNames = names.filter { shLabels($0).contains(product) }
        guard hitNames.count == 1, let title=hitNames.first, let c=prove(title) else {throw Failure("shelf_product_unconfirmed")}
        let b=c.box, n=c.nameBox, k=shPath(c.owner)
        let images = cells.filter { shRole($0) == "AXImage" && inScope(shPath($0),k) &&
            vcBox($0).map { r in b.contains(r) && min(r.width,r.height) >= b.width*0.27 &&
                (0.7...1.43).contains(r.width/r.height) && !r.intersects(n) &&
                (r.maxY <= n.minY+0.1 || r.maxX <= n.minX+0.1) } == true }
        let picture:CGRect, bareGrid:Item?
        if images.count == 1, let img = images.first.flatMap(vcBox) { picture=img; bareGrid=nil }
        else {
            // An ambiguous AX image is never replaced by an inferred square.
            guard images.isEmpty, b.width/window.width > 0.35, b.width/window.width < 0.51,
                  (1.035...1.18).contains((n.minY-b.minY)/b.width),
                  n.minX >= b.minX && n.minX-b.minX < b.width*0.16,
                  n.width >= b.width*0.68 else {throw Failure("shelf_picture_unbound")}
            let peers = catalog.filter { peer in
                let p=peer.box
                return shPath(peer.owner) != k && hemaQuickParent(shPath(peer.owner)) == hemaQuickParent(k) &&
                       abs(p.minY-b.minY) <= 2 && abs(p.width-b.width) <= 2 && !p.intersects(b) &&
                       abs(p.midX-b.midX) >= b.width && abs(p.midX-b.midX) <= b.width*1.20 &&
                       abs((peer.nameBox.minY-p.minY)-(n.minY-b.minY)) <= 3
            }
            let gridKey=hemaQuickParent(k)
            guard Set(peers.map {shPath($0.owner)}).count == 1,
                  let nodes=paths[gridKey], nodes.count==1, let grid=nodes.first,
                  shRole(grid) == "AXGroup", let gb=vcBox(grid), gb.contains(b) else {throw Failure("shelf_grid_unconfirmed")}
            bareGrid=grid
            let inset=max(1,ceil(b.width*0.012))
            picture=CGRect(x:b.minX+inset,y:b.minY+inset,width:b.width-2*inset,height:b.width-2*inset)
        }
        // Quantize inwards so not even a fractional pixel can include another
        // card, heading or price. A small extra caption margin is for local OCR.
        func inward(_ r:CGRect)->CGRect { CGRect(x:ceil(r.minX),y:ceil(r.minY),width:floor(r.maxX)-ceil(r.minX),height:floor(r.maxY)-ceil(r.minY)) }
        let img=inward(picture), cap=inward(n.insetBy(dx:-1,dy:-1).intersection(b)), src=img.union(cap)
        guard min(img.width,img.height) >= 36, max(img.width,img.height) <= 512,
              b.contains(src), !cap.intersects(img), src.width*src.height <= img.width*img.height*1.43+cap.width*cap.height,
              let priceBox=vcBox(c.price), let addBox=vcBox(c.add), !src.intersects(priceBox), !src.intersects(addBox),
              !tiles.contains(where:{$0.source.intersects(src)}) else {throw Failure("shelf_picture_unbound")}
        // A native popover can live in this *same window*. ScreenCaptureKit's
        // window filter alone cannot remove it. No unrelated labelled control
        // may cover this photo/caption, even a small one between hit probes.
        for overlay in items {
            let path=shPath(overlay)
            guard !inScope(k,path), let r=vcBox(overlay), r.intersects(src) else {continue}
            let words=shLabels(overlay)
            if !inScope(path,k) {
                if !words.isEmpty || ["AXButton","AXImage","AXTextField","AXTextArea","AXDialog","AXSheet"].contains(shRole(overlay)) {
                    throw Failure("shelf_obscured")
                }
            } else if words.contains(where:{!shPublic($0,limit:200)}) || shelfField(overlay) {
                throw Failure("shelf_obscured")
            }
        }
        // Include even partially clipped peer titles: they may still be SKU
        // rivals despite not qualifying for a safe image of their own.
        let rivals=names.filter { i in
            let scope=hemaQuickParent(shPath(i))
            return scope != k && hemaQuickParent(scope) == hemaQuickParent(k) &&
                   (groups[scope]?.contains(where:shAdd) == true || groups[scope]?.contains(where:shPrice) == true)
        }.flatMap{shLabels($0)}
        tiles.append(ShelfTile(card:c,picture:img,caption:cap,source:src,rivals:rivals,bareGrid:bareGrid))
    }
    return ShelfPlan(field:field,sort:sort,tiles:tiles)
}

// OCR is a second, independent SKU signal, never permission to select/purchase.
// For a damaged OCR line, require all printed pack sizes, a SKU-exclusive
// contiguous CJK fragment, and broad sequence agreement with the full AX name.
private func shelfCaptionOK(_ words:[VCWord],name:String,rivals:[String],query:String)->Bool {
    func key(_ t:String)->String { vcKey(t).filter{$0.isLetter || $0.isNumber || ".*×".contains($0)} }
    let ordered=words.filter{$0.confidence >= 0.15}.sorted {
        if abs($0.rect.midY-$1.rect.midY) > min($0.rect.height,$1.rect.height)*0.55 {return $0.rect.midY < $1.rect.midY}
        return $0.rect.minX < $1.rect.minX
    }
    let seen=key(ordered.map(\.text).joined()), expected=key(name), other=rivals.map(key)
    guard !seen.isEmpty, !other.contains(expected) else {return false}
    if seen == expected {return true}
    func specs(_ t:String)->[String] {
        let re=try! NSRegularExpression(pattern:#"\d+(?:\.\d+)?(?:kg|ml|g|l|千克|毫升|克|升|片|枚|粒|盒|包|个|袋)(?:[x×*]\d+)?"#)
        return re.matches(in:t,range:NSRange(t.startIndex...,in:t)).compactMap{Range($0.range,in:t).map{String(t[$0])}}
    }
    let pack=specs(expected)
    guard !pack.isEmpty, specs(seen)==pack, expected.count <= 200, seen.count <= 240 else {return false}
    func han(_ c:Character)->Bool { c.unicodeScalars.count==1 && (0x3400...0x9fff).contains(c.unicodeScalars.first!.value) }
    let chars=Array(expected), read=Array(seen), common=[key(query),"盒马日日鲜","盒马自有品牌","精选商品","独立包装"]
    guard chars.count >= 2, (0..<(chars.count-1)).contains(where:{ j in
        guard han(chars[j]), han(chars[j+1]) else {return false}
        let term=String(chars[j...j+1])
        return seen.contains(term) && !(other+common).contains(where:{$0.contains(term)})
    }) else {return false}
    var last=[Int](repeating:0,count:read.count+1)
    for ch in chars {
        var next=last
        for j in read.indices {next[j+1]=ch==read[j] ? last[j]+1 : max(last[j+1],next[j])}
        last=next
    }
    return Double(last.last!)/Double(max(chars.count,read.count)) >= 0.66
}

#if canImport(ScreenCaptureKit) && canImport(Vision)
private func shelfRaster(_ width:Int,_ height:Int)->CGContext? {
    CGContext(data:nil,width:width,height:height,bitsPerComponent:8,bytesPerRow:width*4,
        space:CGColorSpaceCreateDeviceRGB(),bitmapInfo:CGImageAlphaInfo.premultipliedLast.rawValue | CGBitmapInfo.byteOrder32Big.rawValue)
}
private func shelfSignature(_ img:CGImage)->[UInt8]? {
    // Reject unloaded solid/transparent placeholders, text-only empty cards,
    // or a tiny badge on an otherwise blank tile. Examine the photo body only.
    let m=24
    guard let ctx=shelfRaster(m,m), let core=img.cropping(to:CGRect(x:0,y:0,width:img.width,height:max(1,img.height*4/5))) else{return nil}
    let box=CGRect(x:0,y:0,width:m,height:m)
    ctx.setFillColor(gray:1,alpha:1); ctx.fill(box); ctx.interpolationQuality = .medium; ctx.draw(core,in:box)
    guard let data=ctx.data else{return nil}
    let bytes=data.assumingMemoryBound(to:UInt8.self)
    var sig:[UInt8]=[], bins=Set<Int>(), textured=Set<Int>(), chroma=0
    for y in 0..<m {for x in 0..<m {
        let j=4*(y*m+x), r=Int(bytes[j]), g=Int(bytes[j+1]), b=Int(bytes[j+2])
        sig += [bytes[j],bytes[j+1],bytes[j+2]]
        bins.insert((r/24)*121+(g/24)*11+b/24)
        if max(r,max(g,b))-min(r,min(g,b)) > 18 {chroma += 1}
        if x>0 && y>0 {
            let delta=(0..<3).reduce(0){$0+abs(Int(bytes[j+$1])-Int(bytes[j-4+$1]))+abs(Int(bytes[j+$1])-Int(bytes[j-4*m+$1]))}
            if delta > 60 {textured.insert((y/(m/3))*3+x/(m/3))}
        }
    }}
    return bins.count >= 10 && textured.count >= 4 && chroma >= 12 ? sig : nil
}
private func shelfSimilar(_ x:[UInt8],_ y:[UInt8])->Bool {
    x.count == y.count && zip(x,y).reduce(0) { $0+abs(Int($1.0)-Int($1.1)) } < x.count*3
}
private func shelfSheet(_ imgs:[CGImage], products:[String]) throws -> Object {
    guard (1...3).contains(imgs.count), imgs.count==products.count else {throw Failure("shelf_invalid_request")}
    let side=min(256,imgs.map{max($0.width,$0.height)}.max()!), width=side*imgs.count, height=side+20
    guard let ctx=shelfRaster(width,height) else {throw Failure("shelf_image_unavailable")}
    ctx.setFillColor(gray:1,alpha:1); ctx.fill(CGRect(x:0,y:0,width:width,height:height))
    ctx.interpolationQuality = .high
    let font=CTFontCreateWithName("Helvetica-Bold" as CFString,13,nil)
    for (j,img) in imgs.enumerated() {
        let scale=min(1,CGFloat(side)/CGFloat(max(img.width,img.height)))
        let w=floor(CGFloat(img.width)*scale), h=floor(CGFloat(img.height)*scale)
        ctx.draw(img,in:CGRect(x:CGFloat(j*side)+floor((CGFloat(side)-w)/2),y:20+floor((CGFloat(side)-h)/2),width:w,height:h))
        let label=NSAttributedString(string:String(j+1),attributes:[
            NSAttributedString.Key(kCTFontAttributeName as String):font,
            NSAttributedString.Key(kCTForegroundColorAttributeName as String):CGColor(gray:0.12,alpha:1)])
        let line=CTLineCreateWithAttributedString(label)
        let tw=CTLineGetTypographicBounds(line,nil,nil,nil)
        ctx.textPosition=CGPoint(x:CGFloat(j*side)+floor((CGFloat(side)-CGFloat(tw))/2),y:4)
        CTLineDraw(line,ctx)
    }
    guard let result=ctx.makeImage(), let jpeg=NSBitmapImageRep(cgImage:result).representation(using:.jpeg,properties:[.compressionFactor:0.82]),
          jpeg.count <= 256*1024 else {throw Failure("shelf_image_unavailable")}
    return ["mime":"image/jpeg","jpeg_b64":jpeg.base64EncodedString(),"width":width,"height":height,"tile_count":imgs.count,"products":products]
}
#endif
private func shelfOperate(_ request:Object,window:AXUIElement,app:NSRunningApplication,root:AXUIElement) throws {
#if canImport(ScreenCaptureKit) && canImport(Vision)
    guard #available(macOS 14.2,*) else {throw Failure("shelf_screen_unsupported")}
    let req=try ShelfRequest(request)
    guard CGPreflightScreenCaptureAccess() else {throw Failure("shelf_screen_permission")}
    let ref=try hemaQuickWindow(app,root,window), sys=AXUIElementCreateSystemWide()
    guard let id=ref.split(separator:":").last.flatMap({UInt32($0)}), let frame=bounds(window) else {throw Failure("window_unavailable")}
    func read() throws -> ShelfPlan {
        let rows=try collect(window,taobao:false,detailOnly:false,protectedShop:true,purchasing:false,shelfRead:true)
        return try shelfPlan(rows,req,window:frame)
    }
    let plan=try read()
    func live(_ i:Item,_ expect:String?=nil)->Bool {
        guard let b=vcBox(i), vcSameRect(bounds(i.element),b), attr(i.element,"AXHidden") as? Bool != true,
              parentOf(window,i.element) else {return false}
        if let expect {
            return ["AXDescription","AXTitle","AXValue"].contains { key in
                guard let s=attr(i.element,key) as? String else {return false}
                return shLabels(Item(element:i.element,row:["desc":s])).contains(expect)
            }
        }
        return true
    }
    func pointIn(_ point:CGPoint,_ owner:Item,bareGrid:Item?=nil)->Bool {
        var node:AXUIElement?
        return AXUIElementCopyElementAtPosition(sys,Float(point.x),Float(point.y),&node) == .success &&
               node.map{shelfPhotoHit($0,card:owner.element,bareGrid:bareGrid?.element,owned:parentOf,same:{CFEqual($0,$1)})} == true
    }
    func here(_ tile:ShelfTile,_ name:String)->Bool {
        let c=tile.card, pic=tile.picture
        guard (try? hemaQuickWindow(app,root,window)) == ref, vcSameRect(bounds(window),frame),
              live(plan.field,req.query), live(plan.sort), live(c.owner), live(c.name,name), live(c.price), live(c.add),
              let sortBox=vcBox(plan.sort), pointIn(CGPoint(x:sortBox.midX,y:sortBox.midY),plan.sort),
              let txtBox=c.name.row["box"] as? [Double], hit(c.name.element,txtBox,sys) != nil else {return false}
        if let grid=tile.bareGrid {
            guard let parent=attr(c.owner.element,"AXParent"), CFEqual(parent,grid.element),
                  parentOf(window,grid.element), bounds(grid.element)?.contains(tile.source) == true else {return false}
        }
        for (fx,fy) in [(0.20,0.22),(0.80,0.22),(0.5,0.5),(0.20,0.78),(0.80,0.78)] {
            if !pointIn(CGPoint(x:pic.minX+pic.width*fx,y:pic.minY+pic.height*fy),c.owner,bareGrid:tile.bareGrid) {return false}
        }
        return true
    }
    var images:[CGImage]=[], signatures:[[UInt8]]=[]
    for (j,t) in plan.tiles.enumerated() {
        let name=req.products[j]
        guard here(t,name) else {throw Failure("shelf_changed")}
        // One narrow same-frame photo + PUBLIC caption ROI ties the visible
        // text to these very bytes. The caption never enters the JPEG response.
        let pixels:CGImage
        do { pixels=try vcCapture(t.source,frame,pid:app.processIdentifier,id:id,stillCart:{here(t,name)}) }
        catch {throw Failure("shelf_capture_unavailable")}
        func crop(_ r:CGRect)->CGImage? { pixels.cropping(to:r.offsetBy(dx:-t.source.minX,dy:-t.source.minY)) }
        guard let pic=crop(t.picture), let cap=crop(t.caption), let enlarged=shelfRaster(cap.width*3,cap.height*3) else {
            throw Failure("shelf_image_unavailable")
        }
        enlarged.interpolationQuality = .high
        enlarged.draw(cap,in:CGRect(x:0,y:0,width:cap.width*3,height:cap.height*3))
        guard let ocr=enlarged.makeImage(), let lines=try? vcOCR(ocr,region:t.caption),
              shelfCaptionOK(lines,name:name,rivals:t.rivals,query:req.query) else {throw Failure("shelf_caption_unconfirmed")}
        guard let sig=shelfSignature(pic), !signatures.contains(where:{shelfSimilar($0,sig)}) else {throw Failure("shelf_picture_unconfirmed")}
        signatures.append(sig); images.append(pic)
    }
    // Re-resolve from scratch after the last image; if a cell moved/recycled
    // during the batch, nothing from this invocation is emitted.
    let fresh=try read()
    guard CFEqual(fresh.field.element,plan.field.element), CFEqual(fresh.sort.element,plan.sort.element),
          zip(fresh.tiles,plan.tiles).enumerated().allSatisfy({ j,pair in
            let (n,o)=pair
            return shPath(n.card.owner)==shPath(o.card.owner) && CFEqual(n.card.owner.element,o.card.owner.element) &&
                CFEqual(n.card.name.element,o.card.name.element) && vcSameRect(n.picture,o.picture) &&
                vcSameRect(n.caption,o.caption) && here(n,req.products[j])
          }) else {throw Failure("shelf_changed")}
    emit(try shelfSheet(images,products:req.products))
#else
    throw Failure("shelf_screen_unsupported")
#endif
}

func run() throws {
    // Explicit interactive setup only. Neither option reads pixels or starts a recording.
    let args = Array(CommandLine.arguments.dropFirst())
    if args == ["--screen-read-status"] || args == ["--request-screen-read"] {
        let alreadyAllowed = CGPreflightScreenCaptureAccess()
        let ask = !alreadyAllowed && args == ["--request-screen-read"]
        let granted = ask ? CGRequestScreenCaptureAccess() : alreadyAllowed
        emit(["requested": ask, "granted": granted])
        return
    }
    let sheetCommit = CommandLine.arguments.dropFirst().first == "--hema-sheet-commit"
    let orderCommit = CommandLine.arguments.dropFirst().first == "--hema-order-commit"
    let quickCommit = CommandLine.arguments.dropFirst().first == "--hema-quick-pay"
    let input = (sheetCommit || orderCommit || quickCommit) ? Data((readLine() ?? "").utf8) : FileHandle.standardInput.readDataToEndOfFile()
    guard let request = try JSONSerialization.jsonObject(with: input) as? Object,
          let path = request["app"] as? String, let op = request["op"] as? String else { throw Failure("invalid_request") }
    let visualCart = ["hema_visual_cart_row","hema_visual_cart_toggle"].contains(op)
    if ["purchase_press", "taobao_detail_add"].contains(op) || visualCart { purchaseDispatched = false }
    let url = URL(fileURLWithPath: path)
    guard FileManager.default.fileExists(atPath: path) else { throw Failure("app_not_installed") }
    var bundle = Bundle(url: url)?.bundleIdentifier
    if bundle == nil {
        let wrapper = url.appendingPathComponent("Wrapper")
        if let nested = (try? FileManager.default.contentsOfDirectory(at: wrapper, includingPropertiesForKeys: nil))?.first(where: { $0.pathExtension == "app" }) {
            bundle = Bundle(url: nested)?.bundleIdentifier
        }
    }
    guard let id = bundle else { throw Failure("bundle_unavailable") }
    let purchasing = request["purchase"] as? Bool == true || ["purchase_press", "taobao_detail_add"].contains(op)
    if op == "hema_shelf_thumbnails" {
        guard !purchasing, id == "com.wdk.hmxs", !sheetCommit, !orderCommit, !quickCommit else {throw Failure("shelf_page_unconfirmed")}
    }
    let front = NSWorkspace.shared.frontmostApplication
    let external = purchasing ? try externalCashierRoute(front: front?.bundleIdentifier ?? "", shop: id,
                                                          op: op, action: request["action"] as? String) : false
    guard AXIsProcessTrusted() else { throw Failure("accessibility_unavailable") }
    if op == "open" {
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/usr/bin/open")
        proc.arguments = ["-a", path]
        try proc.run()
        proc.waitUntilExit()
        guard proc.terminationStatus == 0 else { throw Failure("launch_failed") }
        emit(["bundle": id]); return
    }
    guard let running = external ? front : NSRunningApplication.runningApplications(withBundleIdentifier: id).first(where: { $0.isActive }),
          running.isActive else { throw Failure("app_not_frontmost") }
    let root = AXUIElementCreateApplication(running.processIdentifier)
    let taobao = !external && ["com.taobao.desktop", "com.taobao.pcdesktop"].contains(id)
    if id == "com.google.Chrome" || taobao {
        // Chrome and Taobao's Electron shell expose renderer controls on request.
        AXUIElementSetAttributeValue(root, "AXManualAccessibility" as CFString, kCFBooleanTrue)
    }
    var win: AXUIElement?
    if let focused = attr(root, "AXFocusedWindow") { win = (focused as! AXUIElement) }
    if win == nil { win = (attr(root, "AXWindows") as? [AXUIElement])?.first }
    if !external, id == "com.taobao.desktop", win.flatMap(bounds) == nil {
        // Electron sometimes focuses a zero-sized helper window after open -a.
        let visibleWindows = (attr(root, "AXWindows") as? [AXUIElement] ?? []).filter {
            bounds($0) != nil && attr($0, "AXMinimized") as? Bool != true
        }
        guard visibleWindows.count == 1, let main = visibleWindows.first, op == "snapshot" else {
            throw Failure("window_unavailable")
        }
        guard AXUIElementPerformAction(main, "AXRaise" as CFString) == .success else {
            throw Failure("window_unavailable")
        }
        win = main
    }
    guard let window = win else { throw Failure("window_unavailable") }
    if op == "hema_shelf_thumbnails" {
        try shelfOperate(request,window:window,app:running,root:root)
        return
    }
    if visualCart {
        guard purchasing, !external, id == "com.wdk.hmxs", !sheetCommit, !quickCommit, !orderCommit else {
            throw Failure("cart_page_required")
        }
        guard CGPreflightScreenCaptureAccess() else { throw Failure("visual_cart_screen_permission") }
        _ = try hemaQuickWindow(running,root,window)
        let rows = try collect(window,taobao:false,detailOnly:false,protectedShop:true,purchasing:true)
        try vcOperate(request,items:rows,window:window,app:running,root:root,toggle:op == "hema_visual_cart_toggle")
        return
    }
    let quickInspect = op == "hema_quick_inspect"
    let quick = quickInspect || quickCommit
    if quick || request["hema_result_window"] != nil {
        guard purchasing, !external, id == "com.wdk.hmxs" else { throw Failure("quick_pay_page_required") }
        if let expected = request["hema_result_window"] as? String {
            guard op == "snapshot", try hemaQuickWindow(running,root,window) == expected else { throw Failure("stale_purchase") }
        }
    }
    let items = try collect(window, taobao: taobao, detailOnly: taobao && request["detailOnly"] as? Bool == true,
                            protectedShop: external || taobao || id == "com.wdk.hmxs", purchasing: purchasing,
                            externalCashier: external, quickPay: quick || request["hema_result_window"] != nil)
    let system = AXUIElementCreateSystemWide()
    if quick {
        guard let cents = request["expected_total_cents"] as? Int else { throw Failure("invalid_request") }
        func validated(_ list: [Item]) throws -> (Item,String) {
            var captionUnavailable = false
            do { return try hemaQuickProof(list,cents:cents,readUnnamedTitle:{ button in
                if !CGPreflightScreenCaptureAccess() { captionUnavailable = true; return nil }
                return hemaVisibleButtonTitle(button,in:window,app:running)
            }) { button in
                var names: CFArray?
                guard attr(button.element,"AXRole") as? String == "AXButton", attr(button.element,"AXEnabled") as? Bool == true,
                      attr(button.element,"AXHidden") as? Bool != true, let box = button.row["box"] as? [Double],
                      AXUIElementCopyActionNames(button.element,&names) == .success,
                      (names as? [String] ?? []).contains("AXPress") else { return false }
                return hit(button.element,box,system,forPress:true) != nil
            } } catch let e as Failure {
                if e.code == "final_control_unconfirmed" && captionUnavailable {
                    throw Failure("confirmation_caption_unavailable")
                }
                throw e
            }
        }
        let (button,signature) = try validated(items)
        let windowRef = try hemaQuickWindow(running,root,window)
        if quickInspect { emit(["signature":signature,"window":windowRef,"total_cents":cents]); return }
        guard op == "purchase_press", request["action"] as? String == "pay",
              request["window"] as? String == windowRef, request["signature"] as? String == signature
        else { throw Failure("quick_pay_mismatch") }
        emit(["ready":"hema_quick_axpress"])
        guard readLine() == "reserved" else { throw Failure("not_reserved") }
        let fresh = try collect(window,taobao:false,detailOnly:false,protectedShop:true,purchasing:true,quickPay:true)
        let (current,sig) = try validated(fresh)
        guard sig == signature, CFEqual(current.element,button.element),
              try hemaQuickWindow(running,root,window) == windowRef else { throw Failure("stale_purchase") }
        purchaseDispatched = true
        guard AXUIElementPerformAction(current.element,"AXPress" as CFString) == .success else { throw Failure("dispatch_unconfirmed") }
        emit(["dispatched":true]); return
    }
    if op == "snapshot" || op == "hema_reopen_paid" {
        if let expected = request["hema_result_window"] as? String,
           try hemaQuickWindow(running,root,window) != expected { throw Failure("stale_purchase") }
        var rows = items.map { item -> Object in
            var row = item.row
            if external && row["role"] as? String == "AXWindow" { row["externalCashier"] = true }
            if let box = row["box"] as? [Double], ["title","desc","value","placeholder"].contains(where: { row[$0] != nil }) || ["AXTextField","AXTextArea","AXSearchField"].contains(row["role"] as? String ?? "") {
                row["hit"] = hit(item.element, box, system) != nil
            }
            return row
        }
        // Common snapshots do not enumerate windows or compute paid-page proof.
        let maybePaid = id == "com.wdk.hmxs" && !external && rows.contains { r in
            r["role"] as? String == "AXStaticText" && orderLabels(r).contains(where:{ $0.hasPrefix("支付成功") }) }
        if op == "hema_reopen_paid" {
            guard maybePaid, let marker = hemaPaidExitMarker(rows), marker.0 == request["marker_path"] as? String,
                  marker.1 == request["marker"] as? String,
                  let expected = request["window"] as? String, try hemaQuickWindow(running,root,window) == expected,
                  running.isActive, running.terminate() else { throw Failure("paid_reopen_unconfirmed") }
            let deadline = Date().addingTimeInterval(5)
            while !running.isTerminated && Date() < deadline {
                RunLoop.current.run(until: Date().addingTimeInterval(0.05))
            }
            guard running.isTerminated else { throw Failure("paid_reopen_unconfirmed") } // never force-quit
            let launch = Process()
            launch.executableURL = URL(fileURLWithPath:"/usr/bin/open")
            launch.arguments = ["-a",path]
            try launch.run()
            launch.waitUntilExit()
            guard launch.terminationStatus == 0 else { throw Failure("launch_failed") }
            emit(["reopened":true]); return
        }
        if maybePaid, hemaPaidExitMarker(rows) != nil,
           let i = rows.firstIndex(where: { $0["role"] as? String == "AXWindow" }),
           let key = try? hemaQuickWindow(running,root,window) { rows[i]["hemaPaidWindow"] = key }
        emit(rows)
        return
    }
    if op == "taobao_detail_add" {
        guard purchasing, taobao, !external, running.isActive else { throw Failure("unsupported_platform") }
        let button = try taobaoDetailAddTarget(request, items)
        guard let rect = button.row["box"] as? [Double],
              let point = hit(button.element, rect, system, forPress: true),
              let frontWindow = attr(root, "AXFocusedWindow"), CFEqual(window, frontWindow)
        else { throw Failure("stale_purchase") }
        var actions: CFArray?
        if AXUIElementCopyActionNames(button.element, &actions) == .success,
           (actions as? [String] ?? []).contains("AXPress") {
            purchaseDispatched = true
            guard AXUIElementPerformAction(button.element, "AXPress" as CFString) == .success
            else { throw Failure("dispatch_unconfirmed") }
        } else {
            purchaseDispatched = true
            try click(point)
        }
        // Let the product page finish its local add-to-cart handler before the
        // caller navigates to the cart for target-state reconciliation.
        usleep(750000)
        emit(["dispatched": true]); return
    }
    guard let ref = request["ref"] as? Object, let pathKey = ref["path"] as? String,
          let item = items.first(where: { $0.row["path"] as? String == pathKey }) else { throw Failure("stale_node") }
    if !external, id == "com.wdk.hmxs", op == "press" || op == "purchase_press",
       hemaQuickPressProtected(items,target:item) {
        throw Failure("quick_pay_reservation_required")
    }
    for name in ["role", "title", "value", "desc", "placeholder", "identifier", "url"] {
        guard item.row[name] as? String == ref[name] as? String else { throw Failure("stale_node") }
    }
    if op == "open_hema_add_sheet" {
        // The identically labelled detail footer can add one bag immediately.
        // No ordinary navigation call may press it; its ledger must be reserved.
        purchaseDispatched = false
        guard purchasing, id == "com.wdk.hmxs", !external, running.isActive,
              request["action"] as? String == "add", sheetCommit else { throw Failure("sheet_reservation_required") }
        try verifyPurchase(request, items, item)
        try verifyHemaAddPhase(request, items, item, opening: true)
        emit(["ready":"hema_detail_add"])
        guard readLine() == "reserved" else { throw Failure("not_reserved") }
        let fresh = try collect(window, taobao:false, detailOnly:false, protectedShop:true, purchasing:true)
        guard let button = fresh.first(where: { $0.row["path"] as? String == pathKey }),
              CFEqual(button.element, item.element) else { throw Failure("stale_purchase") }
        try verifyPurchase(request, fresh, button)
        try verifyHemaAddPhase(request, fresh, button, opening: true)
        guard running.isActive, let frontWindow = attr(root,"AXFocusedWindow"), CFEqual(window,frontWindow)
        else { throw Failure("app_not_frontmost") }
        if let rect = button.row["box"] as? [Double], let point = hit(button.element,rect,system,forPress:true) {
            try click(point) { purchaseDispatched = true }
        } else {
            // Some UIKit footers have a native action but no hittable mouse point.
            var actions:CFArray?
            guard AXUIElementCopyActionNames(button.element,&actions) == .success,
                  (actions as? [String] ?? []).contains("AXPress") else { throw Failure("add_unavailable") }
            purchaseDispatched = true
            guard AXUIElementPerformAction(button.element,"AXPress" as CFString) == .success
            else { throw Failure("dispatch_unconfirmed") }
        }
        emit(["dispatched":true]); return
    }
    if op == "hema_cart_scroll" {
        guard purchasing, !external, running.isActive, id == "com.wdk.hmxs", request["direction"] as? String == "reveal",
              request["scope_path"] as? String == "w" else {throw Failure("cart_page_required")}
        try verifyHemaBasketTarget(request,items,item)
        if request["wheel"] as? Bool != true && AXUIElementPerformAction(item.element,"AXScrollToVisible" as CFString) == .success {
            emit(["navigation":true]); return
        }
        guard let row = request["cart_row_path"] as? String, let ancestor = items.first(where:{$0.row["path"] as? String == hemaQuickParent(row)}),
              let visibleBox = ancestor.row["box"] as? [Double], let pt = hit(ancestor.element,visibleBox,system),
              let dest = bounds(item.element), let wf = bounds(window),
              let wheel = CGEvent(scrollWheelEvent2Source:nil,units:.pixel,wheelCount:1,
                                  wheel1:Int32(max(-220,min(220,wf.midY - dest.midY))),wheel2:0,wheel3:0) else {throw Failure("scroll_unavailable")}
        wheel.location = pt; wheel.post(tap:.cghidEventTap); emit(["navigation":true]); return
    }
    if op == "hema_checkout_scroll" {
        let pagePath = pathKey.split(separator: ".").dropLast().joined(separator: ".")
        guard id == "com.wdk.hmxs", purchasing, !external, running.isActive,
              item.row["role"] as? String == "AXGroup",
              items.contains(where:{orderLabels($0.row).contains("确认订单")}),
              items.contains(where:{ candidate in
                guard let p = candidate.row["path"] as? String, !inScope(p,pathKey),
                      p.split(separator: ".").dropLast(2).joined(separator: ".") == pagePath else {return false}
                return orderLabels(candidate.row).contains("提交订单")
              }),
              let dir = request["direction"] as? String, ["up","down"].contains(dir)
        else { throw Failure("checkout_page_required") }
        if dir == "up" {
            guard AXUIElementPerformAction(item.element,"AXScrollUpByPage" as CFString) == .success
            else { throw Failure("scroll_unavailable") }
        } else {
            // A full page can jump past a lazily rendered fee row in the 288x545 window.
            guard let frame = item.row["box"] as? [Double], let point = hit(item.element,frame,system),
                  let wheel = CGEvent(scrollWheelEvent2Source:nil,units:.pixel,wheelCount:1,
                                      wheel1:-Int32(min(frame[3]/4,115)),wheel2:0,wheel3:0)
            else { throw Failure("scroll_unavailable") }
            wheel.location = point; wheel.post(tap:.cghidEventTap)
        }
        emit(["scrolled":true]); return
    }
    if id == "com.wdk.hmxs" && !external && item.row["role"] as? String == "AXGenericElement" &&
        orderLabels(item.row).contains("提交订单") {
        guard purchasing, op == "purchase_press", orderCommit,
              request["binding"] is NSDictionary else { throw Failure("order_reservation_required") }
        try verifyHemaOrder(request,items,item)
        var actions:CFArray?
        guard AXUIElementCopyActionNames(item.element,&actions) == .success,
              (actions as? [String] ?? []).contains("AXPress") else { throw Failure("final_control_unconfirmed") }
        emit(["ready":"hema_order_axpress"])
        guard let line = readLine(), let fresh = try JSONSerialization.jsonObject(with:Data(line.utf8)) as? Object,
              running.isActive, let activeWindow = attr(root,"AXFocusedWindow"), CFEqual(window,activeWindow),
              let finalRef = fresh["ref"] as? Object, finalRef["path"] as? String == pathKey
        else { throw Failure("stale_purchase") }
        let latest = try collect(window,taobao:false,detailOnly:false,protectedShop:true,purchasing:true)
        guard let button = latest.first(where:{$0.row["path"] as? String == pathKey})
        else { throw Failure("final_control_unconfirmed") }
        try recheckHemaOrder(request,fresh,latest,button)
        guard running.isActive, let still = attr(root,"AXFocusedWindow"), CFEqual(still,window)
        else { throw Failure("app_not_frontmost") }
        purchaseDispatched = true
        guard AXUIElementPerformAction(button.element, "AXPress" as CFString) == .success
        else { throw Failure("dispatch_unconfirmed") }
        emit(["dispatched":true]); return
    }
    if orderCommit { throw Failure("final_control_unconfirmed") }
    if op == "purchase_cart_scroll" {
        guard purchasing, taobao, running.isActive, let path = request["scope_path"] as? String,
              let doc = items.first(where: { $0.row["path"] as? String == path }),
              doc.row["role"] as? String == "AXWebArea", let raw = pageURL(doc.element),
              let url = URLComponents(string: raw), url.scheme == "https",
              ["cart.taobao.com","cart.m.taobao.com"].contains(url.host ?? ""),
              inScope(pathKey,path), parentOf(doc.element,item.element),
              !items.contains(where: { other in
                  guard other.row["role"] as? String == "AXWebArea", let child = other.row["path"] as? String else {return false}
                  return child.hasPrefix(path + ".") && inScope(pathKey,child)
              }), let direction = request["direction"] as? String else { throw Failure("cart_page_required") }
        if direction == "reveal" {
            guard AXUIElementPerformAction(item.element,"AXScrollToVisible" as CFString) == .success
            else { throw Failure("scroll_unavailable") }
        } else {
            guard ["up","down"].contains(direction), let frame = doc.row["box"] as? [Double],
                  let point = hit(doc.element,frame,system),
                  let wheel = CGEvent(scrollWheelEvent2Source: nil, units: .pixel, wheelCount: 1,
                                      wheel1: Int32(min(frame[3]*0.8,850)) * (direction == "up" ? 1 : -1),
                                      wheel2: 0, wheel3: 0) else { throw Failure("scroll_unavailable") }
            wheel.location = point
            wheel.post(tap: .cghidEventTap)
        }
        emit(["scrolled":true]); return
    }
    if op == "expose_action" {
        guard purchasing, taobao || id == "com.wdk.hmxs", running.isActive else { throw Failure("unsupported_platform") }
        try exposeAddButton(item, in: window)
        emit(["exposed":true])
        return
    }
    if op == "reveal" || op == "quantity" || ref["marketItem"] != nil {
        guard taobao, running.isActive,
              let expected = (request["item_id"] ?? ref["marketItem"]) as? String,
              let doc = items.first(where: { candidate in
                  guard candidate.row["role"] as? String == "AXWebArea",
                        let path = candidate.row["path"] as? String, pathKey.hasPrefix(path + "."),
                        let raw = pageURL(candidate.element), let url = URLComponents(string: raw),
                        url.scheme == "https", ["item.taobao.com","detail.tmall.com"].contains(url.host ?? ""),
                        url.path == "/item.htm" else { return false }
                  return url.queryItems?.filter({ $0.name == "id" }).map({ $0.value }) == [expected]
              }), let docPath = doc.row["path"] as? String,
              !items.contains(where: { other in
                  guard other.row["role"] as? String == "AXWebArea",
                        let nested = other.row["path"] as? String else { return false }
                  return nested.hasPrefix(docPath + ".") && pathKey.hasPrefix(nested + ".")
              }), parentOf(doc.element, item.element) else { throw Failure("stale_node") }
        if op == "reveal" {
            if request["wheel"] as? Bool != true &&
                AXUIElementPerformAction(item.element, "AXScrollToVisible" as CFString) == .success {
                emit(["dispatched":true]); return
            }
            guard let frame = doc.row["box"] as? [Double], let dest = bounds(item.element),
                  let point = hit(doc.element, frame, system),
                  let wheel = CGEvent(scrollWheelEvent2Source: nil, units: .pixel, wheelCount: 1,
                                      wheel1: Int32(max(-640, min(640, point.y - dest.midY))), wheel2: 0, wheel3: 0)
            else { throw Failure("scroll_unavailable") }
            wheel.location = point
            wheel.post(tap: .cghidEventTap)
            emit(["dispatched":true]); return
        }
    }
    if id == "com.google.Chrome" {
        guard let webPath = ref["webPath"] as? String, let webURL = ref["webURL"] as? String,
              let url = URLComponents(string: webURL), url.scheme == "https",
              url.host?.lowercased() == "h5.ele.me", (url.port ?? 443) == 443,
              url.user == nil, url.password == nil,
              pathKey.hasPrefix(webPath + "."),
              let web = items.first(where: { $0.row["path"] as? String == webPath }),
              web.row["role"] as? String == "AXWebArea",
              !items.contains(where: { other in
                  guard other.row["role"] as? String == "AXWebArea",
                        let otherPath = other.row["path"] as? String else { return false }
                  return otherPath != webPath && pathKey.hasPrefix(otherPath + ".")
              }),
              pageURL(web.element) == webURL, parentOf(web.element, item.element)
        else { throw Failure("stale_node") }
    }
    guard running.isActive, item.row["enabled"] as? Bool != false,
          let box = item.row["box"] as? [Double] else { throw Failure("node_not_visible") }
    let point = hit(item.element, box, system, forPress: op == "press" || op == "purchase_press")
    let hemaEditor = id == "com.wdk.hmxs" && item.row["role"] as? String == "AXStaticText" &&
        item.row["identifier"] as? String == "search_main_text_field"
    // Hema's empty editor can own keyboard focus beneath its placeholder label.
    guard point != nil || (op == "search" && hemaEditor && item.row["focused"] as? Bool == true &&
                           focusedField(item.element, root, system, allowGroup: false))
    else { throw Failure("node_not_visible") }
    switch op {
    case "purchase_press":
        guard taobao || id == "com.wdk.hmxs" || (external && request["action"] as? String == "pay") else { throw Failure("unsupported_platform") }
        try verifyPurchase(request, items, item, shopID: external ? nil : id)
        if id == "com.wdk.hmxs" && request["action"] as? String == "add" {
            guard sheetCommit && !external else { throw Failure("sheet_reservation_required") }
            try verifyHemaAddPhase(request, items, item, opening: false)
            emit(["ready":"hema_sheet_mouse_down"])
            guard readLine() == "reserved" else { throw Failure("not_reserved") }
            // The ledger has committed. Check the live sheet again, including its
            // price, selection, quantity and hit point, before posting mouseDown.
            let current = try collect(window, taobao:false, detailOnly:false, protectedShop:true, purchasing:true)
            guard let final = current.first(where: { $0.row["path"] as? String == pathKey }),
                  CFEqual(final.element, item.element) else { throw Failure("stale_purchase") }
            try verifyPurchase(request, current, final)
            try verifyHemaAddPhase(request, current, final, opening: false)
            guard running.isActive, let win = attr(root,"AXFocusedWindow"), CFEqual(win,window),
                  let rect = final.row["box"] as? [Double], let point = hit(final.element,rect,system,forPress:true)
            else { throw Failure("stale_purchase") }
            try click(point) { purchaseDispatched = true }
            emit(["dispatched":true]); return
        }
        guard running.isActive, let current = attr(root, "AXFocusedWindow"), CFEqual(current, window),
              let freshPoint = hit(item.element, box, system, forPress: true) else { throw Failure("stale_purchase") }
        if id == "com.wdk.hmxs", ["hema_cart_toggle", "hema_cart_quantity"].contains(request["action"] as? String ?? "") {
            // Recycled table cells can disagree with CG coordinates even when
            // the AX hit test agrees. Act on the bound element, never its old point.
            var names: CFArray?
            guard AXUIElementCopyActionNames(item.element,&names) == .success,
                  (names as? [String] ?? []).contains("AXPress") else {throw Failure("selection_unconfirmed")}
            purchaseDispatched = true
            guard AXUIElementPerformAction(item.element,"AXPress" as CFString) == .success else {throw Failure("dispatch_unconfirmed")}
            emit(["dispatched":true]); return
        }
        try click(freshPoint) { purchaseDispatched = true }
    case "press":
        guard let point else { throw Failure("node_not_visible") }
        try click(point)
    case "quantity":
        guard taobao, ref["marketItem"] != nil, item.row["role"] as? String == "AXTextField",
              attr(item.element, "AXSubrole") as? String != "AXSecureTextField",
              let old = item.row["value"] as? String, Int(old) != nil,
              let number = request["quantity"] as? Int, (1...999999).contains(number)
        else { throw Failure("quantity_field_required") }
        guard AXUIElementSetAttributeValue(item.element, "AXValue" as CFString, String(number) as CFString) == .success
        else { throw Failure("quantity_read_only") }
    case "search":
        guard hemaEditor || ["AXTextField","AXTextArea","AXSearchField","AXComboBox"].contains(item.row["role"] as? String ?? ""),
              attr(item.element, "AXSubrole") as? String != "AXSecureTextField",
              let query = request["query"] as? String, !query.isEmpty && query.utf16.count <= 120 else { throw Failure("search_field_required") }
        if !focusedField(item.element, root, system, allowGroup: false) {
            guard let point else { throw Failure("field_not_focused") }
            try click(point)
            for _ in 0..<12 {
                usleep(60000)
                if focusedField(item.element, root, system) { break }
            }
        }
        guard running.isActive, focusedField(item.element, root, system) else { throw Failure("field_not_focused") }
        try key(0, flags: .maskCommand)
        try key(0, text: query)
        usleep(250000)
        if (id == "com.jd.waimai" || (id == "com.wdk.hmxs" && item.row["identifier"] as? String == "search_main_text_field")),
           attr(item.element, "AXValue") as? String != query,
           running.isActive, focusedField(item.element, root, system) {
            // Some shopping views publish their UIKit text field through a focus group.
            // Use the field's writable AX value when CGEvent typing left the placeholder.
            var writable: DarwinBoolean = false
            if AXUIElementIsAttributeSettable(item.element, "AXValue" as CFString, &writable) == .success,
               writable.boolValue {
                _ = AXUIElementSetAttributeValue(item.element, "AXValue" as CFString, query as CFString)
                usleep(200000)
            }
        }
        guard attr(item.element, "AXValue") as? String == query, running.isActive,
              focusedField(item.element, root, system) else { throw Failure("query_unconfirmed") }
        try key(36)
    default: throw Failure("unknown_operation")
    }
    emit(["dispatched":true])
}

#if !SHOPPING_HAND_TEST
do { try run() }
catch let error as Failure { emitFailure(error.code,restockTime:error.restockTime); exit(2) }
catch { emitFailure("native_io_error"); exit(2) }
#endif
