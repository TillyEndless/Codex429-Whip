---
name: codex-429-resume
description: Install, start, stop or remove the bundled macOS Codex 429 recovery helper when the user requests automatic recovery of paused Codex tasks.
---

Use the package root two directories above this skill directory. Read its
`README.md` before installation. The native helper runs independently of model
turns; this skill and model hooks cannot themselves resume an exhausted request.

When asked to install and enable it, run from the package root:

```sh
python3 scripts/manage.py install --register-plugin --start
python3 scripts/manage.py status
```

The bundle includes a universal macOS helper. Build with `scripts/build.sh` only
if the bundled application is missing or the user is changing its source.
The user must personally grant the helper Accessibility access in macOS Settings.
Do not grant permissions on their behalf or bypass an unavailable UI tool.

For management use `python3 scripts/manage.py start`, `stop`, `status`, or
`uninstall`. Uninstalling the plugin in Codex alone does not stop the separately
installed helper. For complete removal run the uninstall command first; then
remove any installed plugin cache through the plugin directory if needed.

The user authorizes continuing repeated, distinct 429 failures at five-second
intervals until they pause/quit the helper. Each particular error is acted on at
most once. Do not add model-driven retry loops, send messages to chats, stop a
running task, alter provider retry settings, or restart Codex. If no unambiguous
button is accessible, report the limitation. Do not represent installation or
successful AXPress dispatch as proof that real recovery worked.
