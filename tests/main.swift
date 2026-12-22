import Foundation

var count = 0
func expect(_ condition: @autoclosure () -> Bool, _ name: String) {
    count += 1
    if !condition() { fputs("FAIL: \(name)\n", stderr); exit(1) }
}
func observation(_ request: String = "r1", _ window: String = "w1", _ button: String = "resume1") -> Observation {
    Observation(window: window, error: "exceeded retry limit, last status: 429 Too Many Requests, request id: \(request). Try again later.", button: button)
}
expect(RateLimit.message(observation().error) != nil, "recognize actual banner")
for s in ["429", "Please retry a 429 error", "exceeded retry limit, last status: 500 Internal Error", "quoted: " + observation().error] {
    expect(RateLimit.message(s) == nil, "ignore non-banner: \(s.prefix(30))")
}
var p = RetryPolicy(delay: 5)
expect(p.observe(observation(), now: 10) == .waiting, "new error starts wait")
expect(p.observe(observation(), now: 14.999) == .waiting, "no action before five seconds")
expect(p.observe(observation(), now: 15) == .press, "resume at five seconds")
expect(p.observe(observation(), now: 25) == .idle, "stale banner cannot click again")
expect(p.observe(nil, now: 26) == .idle, "empty state")
expect(p.observe(observation(), now: 27) == .idle, "revisiting error cannot retry again")
for i in 2...1002 {
    let t = Double(i * 10)
    expect(p.observe(observation("r\(i)"), now: t) == .waiting, "new request re-arms")
    expect(p.observe(observation("r\(i)"), now: t + 5) == .press, "repeated requests recover")
}
expect(p.observe(observation("manual"), now: 11000) == .waiting, "pending manual resume")
expect(p.observe(nil, now: 11001) == .idle, "disappearance cancels pending")
expect(p.observe(observation("manual"), now: 11010) == .idle, "manual pause after resume stays paused")
expect(p.observe(observation("switch", "w1"), now: 12000) == .waiting, "window one")
expect(p.observe(observation("switch", "w2"), now: 12004) == .waiting, "window switch resets timer")
expect(p.observe(observation("switch", "w2"), now: 12005) == .waiting, "cannot click early in another window")
expect(p.observe(observation("switch", "w2"), now: 12009) == .press, "new window full delay")
var invalid = Settings(); invalid.delaySeconds = -1
expect((try? invalid.validate()) == nil, "reject invalid configuration")
expect(!Settings().resumeLabels.contains("Continue"), "generic approval label excluded")
print("PASS: \(count) policy assertions (including 1,001 successive 429 recoveries)")
