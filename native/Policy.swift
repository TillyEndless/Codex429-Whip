import Foundation

struct Settings: Codable {
    var delaySeconds: Double = 5
    var pollSeconds: Double = 1
    var bundleIDs = ["com.openai.codex", "com.openai.chat"]
    // Deliberately exclude generic Continue/Allow/Approve/Send buttons.
    var resumeLabels = ["Unpause", "Unpause task", "Resume", "Resume task", "Retry", "Try again",
                        "取消暂停", "恢复任务", "恢复", "重试"]

    func validate() throws {
        guard delaySeconds.isFinite, delaySeconds >= 5, delaySeconds <= 86400,
              pollSeconds.isFinite, pollSeconds >= 0.5, pollSeconds <= 60,
              !bundleIDs.isEmpty, !resumeLabels.isEmpty,
              bundleIDs.allSatisfy({ !$0.isEmpty }),
              resumeLabels.allSatisfy({ !$0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty })
        else { throw NSError(domain: "Settings", code: 1, userInfo: [NSLocalizedDescriptionKey: "Invalid settings.json"]) }
    }
}

struct Observation {
    let window: String
    let error: String
    let button: String
    var key: String { window + "\n" + error }
}

enum RateLimit {
    static func message(_ text: String) -> String? {
        let s = text.trimmingCharacters(in: .whitespacesAndNewlines)
        // Require the actual exhausted-retry banner, not any mention of 429.
        let pattern = #"(?i)^exceeded retry limit, last status:\s*429\s+Too Many Requests\b"#
        guard s.range(of: pattern, options: .regularExpression) != nil else { return nil }
        return s.replacingOccurrences(of: #"\s+"#, with: " ", options: .regularExpression)
    }
}

struct RetryPolicy {
    enum Decision: Equatable { case idle, waiting, press }
    let delay: Double
    private(set) var pending: Observation?
    private var due: Double = 0
    // Once per distinct error/request, including when the user resumes manually.
    // Retain for the helper lifetime so revisiting a historical error cannot retry it.
    private var consumed = Set<String>()

    init(delay: Double) { self.delay = delay }

    mutating func reset() {
        if let p = pending { consumed.insert(p.key) }
        pending = nil
    }

    mutating func observe(_ current: Observation?, now: Double) -> Decision {
        guard let o = current else { reset(); return .idle }
        guard !consumed.contains(o.key) else { pending = nil; return .idle }
        if pending?.key != o.key || pending?.button != o.button {
            reset()
            pending = o
            due = now + delay
            return .waiting
        }
        guard now >= due else { return .waiting }
        // Consume before attempting AXPress: a stale banner must not cause a loop.
        consumed.insert(o.key)
        pending = nil
        return .press
    }
}
