---
name: codex-429-resume
description: Install, inspect or disable the bundled macOS localhost HTTP 429 retry proxy when the user asks for request-level automatic retry.
---

Read README.md at the package root, two directories above this skill directory.
The current backend is proxy/; scripts/manage.py and the native app are legacy.
Use Python 3.11+ (check the interpreter; macOS system Python can be too old).
No Accessibility, screenshots, button automation or app restart is required.

When installation and startup are requested, from the package root run:

```sh
python3 proxy/manage.py install --register-plugin
python3 proxy/manage.py status
```

The installer starts and health-checks a loopback service before changing only
selected provider base_url and stream_idle_timeout_ms. It preserves model,
authentication and other configuration. It requires an explicit Responses
provider with supports_websockets=false; don't silently change providers or
protocol. Never print private config, local token URLs, auth values or bodies.

The user requests repeated HTTP 429 retry after at least five seconds, honoring
longer server delays until success or cancellation. Don't add outer model loops.
Other failures and partial streams are not retried. This cannot unpause an
already stopped chat. Do not send chat messages or restart the app to verify.
Report whether actual requests have reached the proxy separately from health.

Manage with proxy/manage.py status, disable, enable or uninstall. Disable restores
owned fields before stopping; unrelated later edits remain. Uninstall keeps
private backups/logs. Removing a plugin entry alone doesn't stop the service.
Do not run the old GUI helper alongside the proxy. Future/newly loaded client
configuration must be verified by actual request counters before claiming that
Codex uses the proxy.
