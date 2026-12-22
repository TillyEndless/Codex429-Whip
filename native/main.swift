import AppKit
import ApplicationServices
import Foundation

let helperID = "local.codex429resume.helper"
let helperVersion = "0.1.1"
let dataDirectory = FileManager.default.homeDirectoryForCurrentUser
    .appendingPathComponent("Library/Application Support/Codex429Resume", isDirectory: true)

func attribute(_ element: AXUIElement, _ name: String) -> CFTypeRef? {
    var result: CFTypeRef?
    guard AXUIElementCopyAttributeValue(element, name as CFString, &result) == .success else { return nil }
    return result
}
func axElement(_ value: CFTypeRef?) -> AXUIElement? {
    guard let v = value, CFGetTypeID(v) == AXUIElementGetTypeID() else { return nil }
    return (v as! AXUIElement)
}

// One IPC per node instead of up to a dozen sequential requests. Unsupported
// attributes remain placeholders, so a missing optional attribute is harmless.
struct Attributes {
    static let names = [kAXRoleAttribute, kAXSubroleAttribute, kAXPositionAttribute,
        kAXSizeAttribute, kAXValueAttribute, kAXTitleAttribute, kAXDescriptionAttribute,
        kAXHelpAttribute, kAXEnabledAttribute, kAXChildrenAttribute, kAXIdentifierAttribute]
    let values: [Any]
    init?(_ element: AXUIElement) {
        var raw: CFArray?
        guard AXUIElementCopyMultipleAttributeValues(element, Self.names as CFArray,
            AXCopyMultipleAttributeOptions(rawValue: 0), &raw) == .success,
            let v = raw as? [Any], v.count == Self.names.count else { return nil }
        values = v
    }
    func text(_ i: Int) -> String { values[i] as? String ?? "" }
    var children: [AXUIElement] { values[9] as? [AXUIElement] ?? [] }
    var rect: CGRect? {
        let p = values[2] as CFTypeRef, s = values[3] as CFTypeRef
        guard CFGetTypeID(p) == AXValueGetTypeID(), CFGetTypeID(s) == AXValueGetTypeID() else { return nil }
        var point = CGPoint.zero, size = CGSize.zero
        guard AXValueGetValue(p as! AXValue, .cgPoint, &point),
            AXValueGetValue(s as! AXValue, .cgSize, &size), size.width > 0, size.height > 0 else { return nil }
        return CGRect(origin: point, size: size)
    }
}

struct Candidate { let observation: Observation; let button: AXUIElement }
struct ScanReport {
    var candidate: Candidate?
    var reason = "no_focused_window"
    var complete = false
    var nodes = 0
    var errors = 0
    var buttons = 0
    var accessibilityOptIn = false
}

func scan(_ app: NSRunningApplication, settings: Settings, screens: [CGRect]) -> ScanReport {
    var report = ScanReport()
    let root = AXUIElementCreateApplication(app.processIdentifier)
    AXUIElementSetMessagingTimeout(root, 0.25)
    // Electron documents this opt-in for third-party assistive software. macOS
    // Accessibility consent is still required; this does not grant permission.
    report.accessibilityOptIn = AXUIElementSetAttributeValue(root,
        "AXManualAccessibility" as CFString, kCFBooleanTrue) == .success
    guard let window = axElement(attribute(root, kAXFocusedWindowAttribute)),
          let windowAttributes = Attributes(window), let windowBounds = windowAttributes.rect else { return report }
    guard attribute(window, kAXMinimizedAttribute) as? Bool != true,
          attribute(window, kAXModalAttribute) as? Bool != true else {
        report.reason = "window_unavailable"; return report
    }
    // Window titles and AX button instances can change during a React render.
    let identity = "\(app.processIdentifier):\(CFHash(window))"
    var stack: [(AXUIElement, Int)] = [(window, 0)]
    var visited = Set<CFHashCode>(), errors = Set<String>()
    var buttons: [(AXUIElement, String)] = []
    var incompleteTree = false
    let labels = Set(settings.resumeLabels.map { $0.lowercased() })
    let start = ProcessInfo.processInfo.systemUptime
    while let (node, depth) = stack.popLast() {
        report.nodes = visited.count; report.errors = errors.count; report.buttons = buttons.count
        guard visited.count < 20000 else { report.reason = "node_limit"; return report }
        guard ProcessInfo.processInfo.systemUptime - start < 8 else { report.reason = "scan_timeout"; return report }
        guard visited.insert(CFHash(node)).inserted else { continue }
        guard depth < 120 else { incompleteTree = true; continue }
        guard let values = Attributes(node) else { incompleteTree = true; continue }
        let role = values.text(0)
        if [kAXTextAreaRole, kAXTextFieldRole, kAXMenuRole, kAXMenuBarRole].contains(role)
            || values.text(1) == kAXDialogSubrole { continue }
        let visible = values.rect.map { r in windowBounds.intersects(r) && screens.contains { $0.intersects(r) } } ?? false
        if visible && [kAXStaticTextRole, kAXGroupRole].contains(role) {
            for i in [4, 5, 6] {
                let text = values.text(i)
                if text.utf8.count <= 4096, let message = RateLimit.message(text) { errors.insert(message) }
            }
        }
        if visible && role == kAXButtonRole && values.values[8] as? Bool == true {
            let names = [5, 6, 7].map { values.text($0).trimmingCharacters(in: .whitespacesAndNewlines) }
            if let name = names.first(where: { labels.contains($0.lowercased()) }) {
                let stableID = values.text(10) + ":" + name.lowercased()
                buttons.append((node, stableID))
            }
        }
        if role != kAXButtonRole { stack.append(contentsOf: values.children.reversed().map { ($0, depth + 1) }) }
    }
    report.nodes = visited.count; report.errors = errors.count; report.buttons = buttons.count
    guard !incompleteTree else { report.reason = "incomplete_tree"; return report }
    report.complete = true
    guard errors.count == 1 else {
        report.reason = errors.isEmpty ? "no_429_banner" : "ambiguous_429_banners"; return report
    }
    guard buttons.count == 1 else {
        report.reason = buttons.isEmpty ? "no_recovery_button" : "ambiguous_recovery_buttons"; return report
    }
    report.reason = "ready"
    report.candidate = Candidate(observation: Observation(window: identity, error: errors.first!,
        button: buttons[0].1), button: buttons[0].0)
    return report
}

func log(_ event: String) {
    try? FileManager.default.createDirectory(at: dataDirectory, withIntermediateDirectories: true)
    let path = dataDirectory.appendingPathComponent("events.log")
    if let attrs = try? FileManager.default.attributesOfItem(atPath: path.path),
       let size = attrs[.size] as? NSNumber, size.intValue > 262144 {
        let previous = dataDirectory.appendingPathComponent("events.previous.log")
        try? FileManager.default.removeItem(at: previous)
        try? FileManager.default.moveItem(at: path, to: previous)
    }
    let bytes = Data("\(ISO8601DateFormatter().string(from: Date())) \(event)\n".utf8)
    if !FileManager.default.fileExists(atPath: path.path) { try? bytes.write(to: path); return }
    if let h = try? FileHandle(forWritingTo: path) {
        defer { try? h.close() }; h.seekToEndOfFile(); h.write(bytes)
    }
}

final class AppDelegate: NSObject, NSApplicationDelegate {
    var item: NSStatusItem!, status: NSMenuItem!, toggleItem: NSMenuItem!
    var enabled = true, scanning = false
    var timer: Timer?
    var settings = Settings()
    var policies: [pid_t: RetryPolicy] = [:]
    var pressCount = 0, generation = 0
    var lastReason = ""
    let worker = DispatchQueue(label: "local.codex429resume.scan", qos: .utility)

    func applicationDidFinishLaunching(_ notification: Notification) {
        if NSRunningApplication.runningApplications(withBundleIdentifier: helperID).count > 1 { NSApp.terminate(nil); return }
        item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        item.button?.title = "429 ↻"
        let menu = NSMenu()
        status = NSMenuItem(title: "正在启动", action: nil, keyEquivalent: ""); menu.addItem(status)
        menu.addItem(NSMenuItem.separator())
        toggleItem = NSMenuItem(title: "暂停自动恢复", action: #selector(toggle), keyEquivalent: "")
        toggleItem.target = self; menu.addItem(toggleItem)
        for (title, action) in [("授权辅助功能…", #selector(permission)),
                                ("打开设置文件夹", #selector(openSettings)), ("退出助手", #selector(quit))] {
            let m = NSMenuItem(title: title, action: action, keyEquivalent: ""); m.target = self; menu.addItem(m)
        }
        item.menu = menu
        let config = dataDirectory.appendingPathComponent("settings.json")
        do {
            if FileManager.default.fileExists(atPath: config.path) { settings = try JSONDecoder().decode(Settings.self, from: Data(contentsOf: config)) }
            try settings.validate()
        } catch {
            enabled = false; publish("invalid_settings", "配置无效，修正后重启助手"); return
        }
        log("started_v" + helperVersion)
        let t = Timer(timeInterval: settings.pollSeconds, repeats: true) { [weak self] _ in self?.tick() }
        RunLoop.main.add(t, forMode: .common); timer = t
        if !AXIsProcessTrusted() { permission() }
        tick()
    }
    func publish(_ reason: String, _ text: String, _ report: ScanReport? = nil) {
        status.title = text
        item.button?.toolTip = "Codex 429 Resume \(helperVersion) · \(text) · 已触发 \(pressCount) 次"
        if reason != lastReason { log(reason); lastReason = reason }
        var snapshot: [String: Any] = ["version": helperVersion, "updated_at": ISO8601DateFormatter().string(from: Date()),
            "enabled": enabled, "accessibility_trusted": AXIsProcessTrusted(), "reason": reason, "press_count": pressCount]
        if let r = report {
            snapshot["nodes"] = r.nodes; snapshot["errors"] = r.errors; snapshot["buttons"] = r.buttons
            snapshot["complete"] = r.complete; snapshot["electron_accessibility_opt_in"] = r.accessibilityOptIn
        }
        if let bytes = try? JSONSerialization.data(withJSONObject: snapshot, options: [.sortedKeys]) {
            try? bytes.write(to: dataDirectory.appendingPathComponent("status.json"), options: .atomic)
        }
    }
    func screenBounds() -> [CGRect] {
        let top = NSScreen.screens.first?.frame.maxY ?? 0
        return NSScreen.screens.map { CGRect(x: $0.frame.minX, y: top - $0.frame.maxY, width: $0.frame.width, height: $0.frame.height) }
    }
    func tick() {
        guard enabled else { return }
        guard AXIsProcessTrusted() else {
            generation += 1; policies.removeAll(); publish("permission_missing", "等待辅助功能授权"); return
        }
        guard !scanning else { return }
        let apps = NSWorkspace.shared.runningApplications.filter { settings.bundleIDs.contains($0.bundleIdentifier ?? "") }
        let live = Set(apps.map { $0.processIdentifier }); policies = policies.filter { live.contains($0.key) }
        guard !apps.isEmpty else { publish("no_target_app", "未找到 Codex / ChatGPT 进程"); return }
        scanning = true
        let epoch = generation, config = settings, screens = screenBounds()
        worker.async { [weak self] in
            let results = apps.map { ($0, scan($0, settings: config, screens: screens)) }
            DispatchQueue.main.async {
                guard let self = self else { return }; self.scanning = false
                guard self.enabled, self.generation == epoch else { return }
                // Prioritize a positive detection over another process's empty window.
                let sorted = results.sorted { $0.1.candidate != nil && $1.1.candidate == nil }
                var shown = false
                for (app, report) in sorted {
                    let pid = app.processIdentifier
                    var policy = self.policies[pid] ?? RetryPolicy(delay: config.delaySeconds)
                    let decision = policy.observe(report.candidate?.observation,
                        now: ProcessInfo.processInfo.systemUptime, complete: report.complete)
                    self.policies[pid] = policy
                    switch decision {
                    case .waiting:
                        if !shown { self.publish("waiting", "发现 429，等待至少 \(Int(config.delaySeconds)) 秒", report); shown = true }
                    case .press:
                        if let candidate = report.candidate {
                            self.validateAndPress(app, candidate, epoch: epoch, config: config, screens: screens)
                            return
                        }
                    case .idle:
                        if !shown {
                            let messages = ["scan_timeout": "扫描超时，尚未确认恢复按钮", "node_limit": "界面过大，尚未确认恢复按钮",
                                "incomplete_tree": "界面读取不完整，等待重试", "no_focused_window": "未读取到当前窗口",
                                "window_unavailable": "当前窗口已最小化或有弹窗", "no_429_banner": "已授权，未识别到 429 提示",
                                "no_recovery_button": "已识别 429，未找到恢复按钮", "ambiguous_429_banners": "检测到多个 429，未点击",
                                "ambiguous_recovery_buttons": "检测到多个恢复按钮，未点击", "ready": "此报错已处理，等待新的 429"]
                            self.publish(report.reason, messages[report.reason] ?? "等待可识别的恢复界面", report); shown = true
                        }
                    }
                }
            }
        }
    }
    func validateAndPress(_ app: NSRunningApplication, _ old: Candidate, epoch: Int, config: Settings, screens: [CGRect]) {
        // Never reuse a cached element. Keep revalidation off the menu-bar thread.
        scanning = true
        worker.async { [weak self] in
            let report = scan(app, settings: config, screens: screens)
            DispatchQueue.main.async {
                guard let self = self else { return }; self.scanning = false
                guard self.enabled, self.generation == epoch else { return }
                guard let fresh = report.candidate, old.observation.key == fresh.observation.key,
                      old.observation.button == fresh.observation.button else {
                    self.policies[app.processIdentifier]?.releaseUnattempted(old.observation)
                    self.publish("revalidation_changed", "界面发生变化，重新检查后计时", report); return
                }
                let result = AXUIElementPerformAction(fresh.button, kAXPressAction as CFString)
                if result == .success {
                    self.pressCount += 1; log("resume_AXPress_succeeded")
                    self.publish("press_dispatched", "已触发恢复，等待实际结果", report)
                } else {
                    log("resume_AXPress_failed_\(result.rawValue)")
                    self.publish("press_failed", "恢复动作失败：\(result.rawValue)", report)
                }
            }
        }
    }
    @objc func toggle() {
        enabled.toggle(); generation += 1
        for pid in Array(policies.keys) { policies[pid]?.reset() }
        toggleItem.title = enabled ? "暂停自动恢复" : "启用自动恢复"
        item.button?.title = enabled ? "429 ↻" : "429 ‖"
        if enabled { tick() } else { publish("disabled", "已暂停自动恢复") }
    }
    @objc func permission() {
        _ = AXIsProcessTrustedWithOptions([kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String: true] as CFDictionary)
    }
    @objc func openSettings() { NSWorkspace.shared.open(dataDirectory) }
    @objc func quit() { generation += 1; log("quit"); NSApp.terminate(nil) }
}

let application = NSApplication.shared
application.setActivationPolicy(.accessory)
let delegate = AppDelegate()
application.delegate = delegate
application.run()
