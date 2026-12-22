#!/usr/bin/env python3
"""Install/manage only this helper and its optional local plugin catalog entry."""
import argparse
import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import tempfile

NAME = "codex-429-resume"
LABEL = "local.codex429resume.helper"
APP_NAME = "Codex 429 Resume.app"
ROOT = Path(__file__).resolve().parents[1]


def locations(home):
    data = home / "Library/Application Support/Codex429Resume"
    app = home / "Applications" / APP_NAME
    fallback = data / APP_NAME
    # Some Macs have a root-owned ~/Applications. Keep installation user-local,
    # without sudo or changing ownership/permissions on an existing directory.
    if not app.exists() and (fallback.exists() or (
        app.parent.exists() and not os.access(app.parent, os.W_OK | os.X_OK)
    )):
        app = fallback
    return {
        "app": app,
        "agent": home / "Library/LaunchAgents" / (LABEL + ".plist"),
        "data": data,
        "plugin": home / ".codex/plugins" / NAME,
        "catalog": home / ".agents/plugins/marketplace.json",
    }


def atomic_bytes(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def catalog_update(path, remove=False):
    if path.exists():
        catalog = json.loads(path.read_text())
        if not isinstance(catalog, dict) or not isinstance(catalog.get("plugins"), list) or not all(
            isinstance(e, dict) for e in catalog["plugins"]
        ):
            raise ValueError("Existing marketplace format is invalid; left unchanged")
    elif remove:
        return
    else:
        catalog = {"name": "personal-local", "interface": {"displayName": "Personal Local"}, "plugins": []}
    source = {"source": "local", "path": "./.codex/plugins/" + NAME}
    entries = catalog["plugins"]
    own = [e for e in entries if e.get("name") == NAME]
    if any(e.get("source") != source for e in own):
        raise ValueError("Same plugin name points elsewhere; catalog left unchanged")
    catalog["plugins"] = [e for e in entries if e.get("name") != NAME]
    if not remove:
        catalog["plugins"].append({"name": NAME, "source": source,
            "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"}, "category": "Productivity"})
    # Preserve a recoverable copy of the existing catalog before changing it.
    if path.exists():
        shutil.copy2(path, path.with_suffix(".json.before-429-resume"))
    atomic_bytes(path, (json.dumps(catalog, ensure_ascii=False, indent=2) + "\n").encode())


def app_is_ours(path):
    try:
        with (path / "Contents/Info.plist").open("rb") as f:
            return plistlib.load(f).get("CFBundleIdentifier") == LABEL
    except (OSError, ValueError):
        return False


def plugin_is_ours(path):
    try:
        return json.loads((path / "plugin.json").read_text()).get("name") == NAME
    except (OSError, ValueError):
        return False


def agent_is_ours(paths):
    try:
        with paths["agent"].open("rb") as f:
            value = plistlib.load(f)
        return value.get("Label") == LABEL and value.get("ProgramArguments") == [
            str(paths["app"] / "Contents/MacOS/Codex429Resume")
        ]
    except (OSError, ValueError):
        return False


def replace_directory(source, destination):
    destination.parent.mkdir(parents=True, exist_ok=True)
    if source.resolve() == destination.resolve():
        return
    stage = Path(tempfile.mkdtemp(prefix=".429-stage-", dir=destination.parent))
    try:
        shutil.copytree(source, stage / "payload", ignore=shutil.ignore_patterns("__pycache__", ".DS_Store", ".git"))
        backup = destination.with_name(destination.name + ".previous")
        if backup.exists():
            if not (app_is_ours(backup) or plugin_is_ours(backup)):
                raise ValueError("Backup path belongs to another package; left unchanged: " + str(backup))
            shutil.rmtree(backup)
        if destination.exists():
            destination.rename(backup)
        try:
            (stage / "payload").rename(destination)
        except BaseException:
            if backup.exists() and not destination.exists():
                backup.rename(destination)
            raise
    finally:
        shutil.rmtree(stage)


def launchctl(*args, required=True):
    r = subprocess.run(["/bin/launchctl", *args], capture_output=True, text=True)
    if required and r.returncode:
        raise RuntimeError("launchctl " + " ".join(args[:2]) + ": " + (r.stderr.strip() or r.stdout.strip())[:500])
    return r


def stop():
    launchctl("bootout", "gui/{}/{}".format(os.getuid(), LABEL), required=False)


def start(paths):
    service = "gui/{}/{}".format(os.getuid(), LABEL)
    existing = launchctl("print", service, required=False)
    if existing.returncode:
        launchctl("bootstrap", "gui/{}".format(os.getuid()), str(paths["agent"]))
    launchctl("kickstart", service)


def install(paths, root=ROOT, register=False, run=False):
    source = root / "app" / APP_NAME
    if not app_is_ours(source):
        raise ValueError("Bundled app is missing/invalid. Run scripts/build.sh first.")
    if paths["app"].exists() and not app_is_ours(paths["app"]):
        raise ValueError("App destination belongs to another app; left unchanged")
    if register and paths["plugin"].exists() and not plugin_is_ours(paths["plugin"]):
        raise ValueError("Plugin destination belongs to another package; left unchanged")
    if paths["agent"].exists() and not agent_is_ours(paths):
        raise ValueError("LaunchAgent destination belongs to another job; left unchanged")
    # Check the optional catalog in memory before changing installation state.
    if register and paths["catalog"].exists():
        c = json.loads(paths["catalog"].read_text())
        if not isinstance(c, dict) or not isinstance(c.get("plugins"), list) or not all(
            isinstance(e, dict) for e in c["plugins"]
        ):
            raise ValueError("Existing marketplace format is invalid; left unchanged")
        expected = {"source": "local", "path": "./.codex/plugins/" + NAME}
        if any(e.get("name") == NAME and e.get("source") != expected for e in c["plugins"]):
            raise ValueError("Same plugin name points elsewhere; left unchanged")
    stop()
    replace_directory(source, paths["app"])
    paths["data"].mkdir(parents=True, exist_ok=True)
    settings = paths["data"] / "settings.json"
    if not settings.exists():
        atomic_bytes(settings, (root / "settings.default.json").read_bytes())
    agent = {
        "Label": LABEL,
        "ProgramArguments": [str(paths["app"] / "Contents/MacOS/Codex429Resume")],
        "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False},
        "ThrottleInterval": 30,
        "LimitLoadToSessionType": "Aqua",
        "ProcessType": "Interactive",
    }
    atomic_bytes(paths["agent"], plistlib.dumps(agent))
    if register:
        replace_directory(root, paths["plugin"])
        catalog_update(paths["catalog"])
    if run:
        start(paths)


def uninstall(paths):
    # Validate ownership before stopping/deleting anything.
    if paths["app"].exists() and not app_is_ours(paths["app"]):
        raise ValueError("App ownership mismatch; left unchanged")
    if paths["plugin"].exists() and not plugin_is_ours(paths["plugin"]):
        raise ValueError("Plugin ownership mismatch; left unchanged")
    if paths["agent"].exists() and not agent_is_ours(paths):
        raise ValueError("LaunchAgent ownership mismatch; left unchanged")
    catalog_update(paths["catalog"], remove=True)
    stop()
    paths["agent"].unlink(missing_ok=True)
    for key in ["app", "plugin"]:
        if paths[key].exists():
            shutil.rmtree(paths[key])
        previous = paths[key].with_name(paths[key].name + ".previous")
        if previous.exists() and (app_is_ours(previous) if key == "app" else plugin_is_ours(previous)):
            shutil.rmtree(previous)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("command", choices=["install", "start", "stop", "status", "uninstall"])
    p.add_argument("--register-plugin", action="store_true", help="Merge into personal local marketplace")
    p.add_argument("--start", action="store_true", help="Start helper after installation")
    p.add_argument("--dry-run", action="store_true", help="Print paths; do not install, launch or access the target UI")
    args = p.parse_args()
    paths = locations(Path.home())
    if args.dry_run:
        print(json.dumps({k: str(v) for k, v in paths.items()}, ensure_ascii=False, indent=2)); return
    if sys.platform != "darwin":
        p.error("This helper requires macOS 12 or later")
    if args.command == "install":
        install(paths, register=args.register_plugin, run=args.start)
        print("已安装。请在系统设置 → 隐私与安全性 → 辅助功能中授权 Codex 429 Resume。")
        print("辅助功能权限需要用户亲自确认；当前安装步骤不表示点击恢复已实测。")
        if args.register_plugin:
            print("已登记本地插件市场。稍后重启 Codex/ChatGPT 后可在插件目录安装；助手不依赖此次重启。")
    elif args.command == "start":
        start(paths); print("已请求启动助手。")
    elif args.command == "stop":
        stop(); print("已停止助手；下次登录将按安装的 LaunchAgent 设置启动。")
    elif args.command == "uninstall":
        uninstall(paths); print("已卸载助手和本地市场条目，设置与事件日志已保留。已在插件目录安装的缓存副本请从目录卸载。")
    else:
        r = launchctl("print", "gui/{}/{}".format(os.getuid(), LABEL), required=False)
        print("app_installed=" + str(app_is_ours(paths["app"])).lower())
        print("agent_loaded=" + str(r.returncode == 0).lower())
        for line in r.stdout.splitlines():
            if line.strip().startswith(("state =", "pid =", "last exit code =")):
                print(line.strip())
        snapshot = paths["data"] / "status.json"
        if snapshot.exists():
            try:
                state = json.loads(snapshot.read_text())
                for key in ["version", "updated_at", "enabled", "accessibility_trusted", "reason",
                            "nodes", "errors", "buttons", "complete", "electron_accessibility_opt_in", "press_count"]:
                    if key in state:
                        print(key + "=" + json.dumps(state[key], ensure_ascii=False))
            except (OSError, ValueError):
                print("Helper status snapshot is unreadable.")
        else:
            print("No helper diagnostic snapshot available yet.")
        print("Snapshot may be stale if the helper stopped; real 429 recovery still needs verification.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError) as e:
        sys.exit("ERROR: " + str(e))
