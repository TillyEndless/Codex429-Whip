import AppKit
import ApplicationServices
import Foundation

let helperID = "local.codex429resume.helper"
let dataDirectory = FileManager.default.homeDirectoryForCurrentUser
    .appendingPathComponent("Library/Application Support/Codex429Resume", isDirectory: true)

func attribute(_ element: AXUIElement, _ name: String) -> CFTypeRef? {
    var result: CFTypeRef?
    guard AXUIElementCopyAttributeValue(element, name as CFString, &result) == .success else { return nil }
    return result
}
func string(_ element: AXUIElement, _ name: String) -> String {
    attribute(element, name) as? String ?? ""
}
func element(_ value: CFTypeRef?) -> AXUIElement? {
    guard let v = value, CFGetTypeID(v) == AXUIElementGetTypeID() else { return nil }
    return (v as! AXUIElement)
}
func bounds(_ el: AXUIElement) -> CGRect? {
    guard let p = attribute(el, kAXPositionAttribute), CFGetTypeID(p) == AXValueGetTypeID(),
          let s = attribute(el, kAXSizeAttribute), CFGetTypeID(s) == AXValueGetTypeID() else { return nil }
    var point = CGPoint.zero, size = CGSize.zero
    guard AXValueGetValue(p as! AXValue, .cgPoint, &point),
          AXValueGetValue(s as! AXValue, .cgSize, &size), size.width > 0, size.height > 0 else { return nil }
    return CGRect(origin: point, size: size)
}

struct Candidate {
    let observation: Observation
    let button: AXUIElement
}

// Only the selected window, visible leaf elements, and exact recovery labels.
// No screenshots, OCR, clipboard, keyboard input, or coordinate-based clicking.
func scan(_ app: NSRunningApplication, settings: Settings) -> Candidate? {
    let root = AXUIElementCreateApplication(app.processIdentifier)
    AXUIElementSetMessagingTimeout(root, 0.25)
    guard let window = element(attribute(root, kAXFocusedWindowAttribute)),
          let windowBounds = bounds(window),
          attribute(window, kAXMinimizedAttribute) as? Bool != true,
          attribute(window, kAXModalAttribute) as? Bool != true else { return nil }
    let identity = "\(app.processIdentifier):\(CFHash(window)):\(string(window, kAXTitleAttribute))"
    var stack: [(AXUIElement, Int)] = [(window, 0)]
    var visited = Set<CFHashCode>(), errors = Set<String>()
    var buttons: [(AXUIElement, String)] = []
    let labels = Set(settings.resumeLabels.map { $0.lowercased() })
    let start = ProcessInfo.processInfo.systemUptime
    while let (node, depth) = stack.popLast() {
        // Fail closed on very large/unresponsive trees rather than inspect partial state.
        guard visited.count < 6000, ProcessInfo.processInfo.systemUptime - start < 1.5 else { return nil }
        guard visited.insert(CFHash(node)).inserted, depth < 70 else { continue }
        let role = string(node, kAXRoleAttribute)
        if [kAXTextAreaRole, kAXTextFieldRole, kAXMenuRole, kAXMenuBarRole].contains(role)
            || string(node, kAXSubroleAttribute) == kAXDialogSubrole { continue }
        let visible: Bool
        if let rect = bounds(node) {
            visible = windowBounds.intersects(rect) && NSScreen.screens.contains {
                // AX coordinates start at the top left of the primary screen.
                let primaryTop = NSScreen.screens.first?.frame.maxY ?? 0
                let f = $0.frame
                return CGRect(x: f.minX, y: primaryTop - f.maxY, width: f.width, height: f.height).intersects(rect)
            }
        } else { visible = false }
        if visible && role == kAXStaticTextRole {
            for name in [kAXValueAttribute, kAXTitleAttribute, kAXDescriptionAttribute] {
                if let message = RateLimit.message(string(node, name)) { errors.insert(message) }
            }
        }
        if visible && role == kAXButtonRole && attribute(node, kAXEnabledAttribute) as? Bool == true {
            let names = [kAXTitleAttribute, kAXDescriptionAttribute, kAXHelpAttribute].map {
                string(node, $0).trimmingCharacters(in: .whitespacesAndNewlines)
            }
            if let name = names.first(where: { labels.contains($0.lowercased()) }) {
                buttons.append((node, name))
            }
        }
        // Do not walk the contents of a button (its child text is not an error banner).
        if role != kAXButtonRole, let children = attribute(node, kAXChildrenAttribute) as? [AXUIElement] {
            stack.append(contentsOf: children.reversed().map { ($0, depth + 1) })
        }
    }
    // Ambiguous windows never trigger a recovery action.
    guard errors.count == 1, buttons.count == 1, let error = errors.first else { return nil }
    let (button, label) = buttons[0]
    return Candidate(observation: Observation(window: identity, error: error,
        button: "\(CFHash(button)):\(label)"), button: button)
}

func log(_ event: String) {
    // Event names only: never persist chat text or request IDs.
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
        defer { try? h.close() }
        h.seekToEndOfFile(); h.write(bytes)
    }
}

final class AppDelegate: NSObject, NSApplicationDelegate {
    var item: NSStatusItem!
    var status: NSMenuItem!
    var toggleItem: NSMenuItem!
    var enabled = true
    var timer: Timer?
    var settings = Settings()
    var policies: [pid_t: RetryPolicy] = [:]
    var pressCount = 0
    var lastStatus = ""

    func applicationDidFinishLaunching(_ notification: Notification) {
        // NSRunningApplication finds duplicate app instances without reading target UI.
        if NSRunningApplication.runningApplications(withBundleIdentifier: helperID).count > 1 {
            NSApp.terminate(nil); return
        }
        item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        item.button?.title = "429 ↻"
        let menu = NSMenu()
        status = NSMenuItem(title: "正在启动", action: nil, keyEquivalent: ""); menu.addItem(status)
        menu.addItem(NSMenuItem.separator())
        toggleItem = NSMenuItem(title: "暂停自动恢复", action: #selector(toggle), keyEquivalent: "")
        toggleItem.target = self; menu.addItem(toggleItem)
        for (title, action) in [("授权辅助功能…", #selector(permission)),
                                ("打开设置文件夹", #selector(openSettings)),
                                ("退出助手", #selector(quit))] {
            let m = NSMenuItem(title: title, action: action, keyEquivalent: ""); m.target = self; menu.addItem(m)
        }
        item.menu = menu
        let config = dataDirectory.appendingPathComponent("settings.json")
        do {
            if FileManager.default.fileExists(atPath: config.path) {
                settings = try JSONDecoder().decode(Settings.self, from: Data(contentsOf: config))
            }
            try settings.validate()
        } catch {
            enabled = false; show("配置无效，修正后重启助手"); log("invalid_settings"); return
        }
        log("started")
        timer = Timer.scheduledTimer(withTimeInterval: settings.pollSeconds, repeats: true) { [weak self] _ in self?.tick() }
        if !AXIsProcessTrusted() { permission() }
        tick()
    }
    func show(_ text: String) {
        status.title = text
        if text != lastStatus { lastStatus = text }
        item.button?.toolTip = "Codex 429 Resume · \(text) · 已触发 \(pressCount) 次"
    }
    func tick() {
        guard enabled else { return }
        guard AXIsProcessTrusted() else { policies.removeAll(); show("等待辅助功能授权"); return }
        let apps = NSWorkspace.shared.runningApplications.filter { settings.bundleIDs.contains($0.bundleIdentifier ?? "") }
        let live = Set(apps.map { $0.processIdentifier })
        policies = policies.filter { live.contains($0.key) }
        var waiting = false
        for app in apps {
            let pid = app.processIdentifier
            var policy = policies[pid] ?? RetryPolicy(delay: settings.delaySeconds)
            let candidate = scan(app, settings: settings)
            switch policy.observe(candidate?.observation, now: ProcessInfo.processInfo.systemUptime) {
            case .waiting: waiting = true
            case .press:
                // Re-read immediately before acting. No cached element is ever clicked.
                if let old = candidate, let fresh = scan(app, settings: settings),
                   old.observation.key == fresh.observation.key,
                   old.observation.button == fresh.observation.button {
                    let result = AXUIElementPerformAction(fresh.button, kAXPressAction as CFString)
                    if result == .success { pressCount += 1; log("resume_AXPress_succeeded") }
                    else { log("resume_AXPress_failed_\(result.rawValue)") }
                } else { log("resume_cancelled_state_changed") }
            case .idle: break
            }
            policies[pid] = policy
        }
        show(waiting ? "发现 429，等待 \(Int(settings.delaySeconds)) 秒" : "监测中 · 已触发 \(pressCount) 次")
    }
    @objc func toggle() {
        enabled.toggle()
        for pid in Array(policies.keys) { policies[pid]?.reset() }
        toggleItem.title = enabled ? "暂停自动恢复" : "启用自动恢复"
        item.button?.title = enabled ? "429 ↻" : "429 ‖"
        if enabled { tick() } else { show("已暂停自动恢复") }
        log(enabled ? "enabled" : "disabled")
    }
    @objc func permission() {
        let options = [kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String: true] as CFDictionary
        _ = AXIsProcessTrustedWithOptions(options)
    }
    @objc func openSettings() { NSWorkspace.shared.open(dataDirectory) }
    @objc func quit() { log("quit"); NSApp.terminate(nil) }
}

let application = NSApplication.shared
application.setActivationPolicy(.accessory)
let delegate = AppDelegate()
application.delegate = delegate
application.run()
