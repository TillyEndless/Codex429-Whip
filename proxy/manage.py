#!/usr/bin/env python3
"""Install, inspect or roll back the local HTTP 429 retry proxy."""
import argparse
import copy
from dataclasses import asdict
import datetime
import http.client
import json
import os
from pathlib import Path
import plistlib
import re
import secrets
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
import tomllib
import urllib.parse

from whip_proxy import Settings, VERSION

NAME = "codex-429-resume"
LABEL = "local.codex429whip.proxy"
CLIENT_IDLE_MS = 86400000
PACKAGE = Path(__file__).resolve().parents[1]


def paths(home=None):
    home = Path.home() if home is None else Path(home)
    data = home / "Library/Application Support/Codex429Whip"
    return {"data": data, "settings": data/"proxy-settings.json", "state": data/"installation.json",
            "agent": home/"Library/LaunchAgents"/(LABEL+".plist"), "config": home/".codex/config.toml",
            "catalog": home/".agents/plugins/marketplace.json", "plugin": home/".codex/plugins"/NAME}


def atomic_write(path, data, mode=0o600):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".whip-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            os.fchmod(f.fileno(), mode)
            f.write(data); f.flush(); os.fsync(f.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name): os.unlink(name)


def write_json(path, value):
    atomic_write(path, (json.dumps(value, ensure_ascii=False, indent=2)+"\n").encode())


def table_path(line):
    if not re.match(r"^\s*\[[^\[]", line): return None
    try: value = tomllib.loads(line.rstrip()+"\n__whip_marker__=true\n")
    except tomllib.TOMLDecodeError: return None
    result = []
    while isinstance(value, dict):
        if "__whip_marker__" in value: return tuple(result)
        if len(value) != 1: return None
        key = next(iter(value)); result.append(key); value = value[key]
    return None


def edit_provider(text, provider, changes):
    """Change only specified scalar keys and verify all other parsed values."""
    original = tomllib.loads(text)
    expected = copy.deepcopy(original)
    target = expected["model_providers"][provider]
    for key, value in changes.items():
        if value is None: target.pop(key, None)
        else: target[key] = value
    lines = text.splitlines(keepends=True)
    start = next((i for i, line in enumerate(lines) if table_path(line) == ("model_providers", provider)), None)
    if start is None: raise ValueError("Provider needs its own TOML table; inline provider tables are unsupported")
    end = next((i for i in range(start+1, len(lines)) if re.match(r"^\s*\[", lines[i])), len(lines))
    section = lines[start+1:end]
    for key, value in changes.items():
        pattern = re.compile(r'^\s*(?:'+re.escape(key)+'|"'+re.escape(key)+r'"|\''+re.escape(key)+r"')\s*=")
        positions = [i for i, line in enumerate(section) if pattern.match(line)]
        if len(positions) > 1: raise ValueError("Duplicate provider key")
        if key in original["model_providers"][provider] and not positions:
            raise ValueError("Unsupported provider key formatting")
        replacement = key+" = "+json.dumps(value, ensure_ascii=False)+"\n" if value is not None else ""
        if positions: section[positions[0]] = replacement
        elif replacement:
            if section and not section[-1].endswith("\n"): section[-1] += "\n"
            section.append(replacement)
    updated = "".join(lines[:start+1]+section+lines[end:])
    if tomllib.loads(updated) != expected: raise ValueError("Config verification failed; nothing written")
    return updated


def active_provider(text):
    config = tomllib.loads(text)
    name = config.get("model_provider", "openai")
    provider = config.get("model_providers", {}).get(name, {})
    if not isinstance(provider.get("base_url"), str):
        raise ValueError("Requires an explicit model_providers.<id>.base_url")
    if provider.get("wire_api", "responses") != "responses":
        raise ValueError("This installer currently supports Responses providers only")
    if provider.get("supports_websockets") is not False:
        raise ValueError("Set supports_websockets=false for the selected provider before using this HTTP proxy")
    return name, provider


def launchctl(*args, required=True):
    r = subprocess.run(["/bin/launchctl", *args], capture_output=True, text=True)
    if required and r.returncode: raise RuntimeError("launchctl failed: "+" ".join(args[:1]))
    return r


def service_name(): return "gui/{}/{}".format(os.getuid(), LABEL)


def stop_service():
    if launchctl("print", service_name(), required=False).returncode == 0:
        launchctl("bootout", service_name())
        # bootout can return while the old job is still being removed. Starting
        # during that window can target the retiring job instead of loading one.
        deadline = time.monotonic() + 10
        while launchctl("print", service_name(), required=False).returncode == 0:
            if time.monotonic() >= deadline:
                raise RuntimeError("Previous proxy service is still stopping; retry later")
            time.sleep(0.1)


def start_service(p):
    launchctl("enable", service_name())
    if launchctl("print", service_name(), required=False).returncode:
        launchctl("bootstrap", "gui/{}".format(os.getuid()), str(p["agent"]))
    launchctl("kickstart", service_name())


def health(settings, timeout=2):
    conn = http.client.HTTPConnection("127.0.0.1", settings.port, timeout=timeout)
    try:
        conn.request("GET", settings.prefix+"/_health")
        response = conn.getresponse()
        value = json.loads(response.read(65536))
        if response.status != 200 or value.get("service") != "codex429-whip":
            raise ValueError("Unexpected local service")
        return value
    finally: conn.close()


def await_health(settings, timeout=12):
    deadline = time.monotonic()+timeout
    while time.monotonic() < deadline:
        try:
            value = health(settings)
            if value.get("version") == VERSION: return value
        except (OSError, ValueError, http.client.HTTPException): pass
        time.sleep(0.2)
    raise RuntimeError("Proxy did not pass its local health check; provider configuration was not changed")


def choose_port():
    with socket.socket() as s:
        try: s.bind(("127.0.0.1", 43129))
        except OSError: s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def read_state(p):
    value = json.loads(p["state"].read_text())
    if value.get("service") != "codex429-whip": raise ValueError("Installation ownership mismatch")
    return value


def catalog_value(p):
    value = json.loads(p["catalog"].read_text()) if p["catalog"].exists() else {
        "name": "personal-local", "interface": {"displayName": "Personal Local"}, "plugins": []}
    if not isinstance(value, dict) or not isinstance(value.get("plugins"), list):
        raise ValueError("Invalid existing local plugin catalog")
    source = {"source": "local", "path": "./.codex/plugins/"+NAME}
    for item in value["plugins"]:
        if not isinstance(item, dict) or (item.get("name") == NAME and item.get("source") != source):
            raise ValueError("Plugin catalog conflict; left unchanged")
    value["plugins"] = [x for x in value["plugins"] if x.get("name") != NAME]
    value["plugins"].append({"name": NAME, "source": source,
        "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"}, "category": "Productivity"})
    return value


def register_plugin(p):
    value = catalog_value(p)
    if p["plugin"].resolve() != PACKAGE.resolve():
        if p["plugin"].exists():
            manifest = json.loads((p["plugin"]/"plugin.json").read_text())
            if manifest.get("name") != NAME: raise ValueError("Plugin destination ownership mismatch")
        stage = Path(tempfile.mkdtemp(prefix=".whip-plugin-", dir=p["plugin"].parent))
        try:
            # Publish only current backend entry points; legacy GUI stays in Git history/source.
            for name in ["plugin.json", "README.md", "Install.command"]:
                shutil.copy2(PACKAGE/name, stage/name)
            for name in ["proxy", "skills", "docs"]:
                if (PACKAGE/name).exists():
                    shutil.copytree(PACKAGE/name, stage/name, ignore=shutil.ignore_patterns("__pycache__", ".DS_Store"))
            previous = p["plugin"].with_name(p["plugin"].name+".before-proxy")
            if previous.exists():
                stamp = str(time.time_ns()); previous = previous.with_name(previous.name+"-"+stamp)
            moved = p["plugin"].exists()
            if moved: p["plugin"].rename(previous)
            try: stage.rename(p["plugin"])
            except BaseException:
                if moved: previous.rename(p["plugin"])
                raise
        finally:
            if stage.exists(): shutil.rmtree(stage)
    if p["catalog"].exists():
        shutil.copy2(p["catalog"], p["catalog"].with_suffix(".json.before-whip-proxy"))
    write_json(p["catalog"], value)


def install(p, register=False):
    original_text = p["config"].read_text()
    provider, current = active_provider(original_text)
    if register: catalog_value(p)  # Validate before starting/changing anything.
    if p["state"].exists():
        state = read_state(p); settings = Settings.load(p["settings"])
        if state["provider"] != provider or current["base_url"] not in {state["original_base_url"], settings.base_url}:
            raise ValueError("Provider changed since installation; disable the old proxy first")
    else:
        if p["data"].exists() and any(p["data"].iterdir()):
            raise ValueError("Data directory already contains unrelated files")
        settings = Settings(upstream=current["base_url"], token=secrets.token_urlsafe(32), port=choose_port(),
                            read_timeout=current.get("stream_idle_timeout_ms", 300000)/1000,
                            data_dir=str(p["data"])).validate()
        # Validate TOML changes before creating any persistent installation files.
        edit_provider(original_text, provider, {"base_url": settings.base_url,
            "stream_idle_timeout_ms": max(CLIENT_IDLE_MS, current.get("stream_idle_timeout_ms", 0))})
        p["data"].mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(p["data"], 0o700)
        write_json(p["settings"], asdict(settings))
        settings = Settings.load(p["settings"])
        state = {"service": "codex429-whip", "version": VERSION, "provider": provider,
                 "original_base_url": current["base_url"],
                 "original_stream_idle_timeout_ms": current.get("stream_idle_timeout_ms"),
                 "created_at": datetime.datetime.now(datetime.timezone.utc).isoformat()}
        atomic_write(p["data"]/"config.toml.before-proxy", original_text.encode())
        write_json(p["state"], state)
    updated = edit_provider(original_text, provider, {
        "base_url": settings.base_url, "stream_idle_timeout_ms": max(CLIENT_IDLE_MS, current.get("stream_idle_timeout_ms", 0))})
    stop_service()
    for name in ["whip_proxy.py", "manage.py"]:
        atomic_write(p["data"]/name, Path(__file__).with_name(name).read_bytes())
    environment = {"PYTHONUNBUFFERED": "1"}
    for key in ["HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "all_proxy", "no_proxy"]:
        if key in os.environ: environment[key] = os.environ[key]
    agent = {"Label": LABEL,
        "ProgramArguments": [sys.executable, str(p["data"]/"whip_proxy.py"), "--config", str(p["settings"])],
        "RunAtLoad": True, "KeepAlive": {"SuccessfulExit": False}, "ThrottleInterval": 30,
        "ProcessType": "Background", "EnvironmentVariables": environment,
        "StandardErrorPath": str(p["data"]/"proxy-startup.log")}
    atomic_write(p["agent"], plistlib.dumps(agent))
    try:
        start_service(p); await_health(settings)
        if p["config"].read_text() != original_text:
            raise ValueError("Codex config changed during installation; left unchanged")
        if register:
            p["plugin"].parent.mkdir(parents=True, exist_ok=True)
            register_plugin(p)
        atomic_write(p["config"], updated.encode(), stat.S_IMODE(p["config"].stat().st_mode))
        write_json(p["state"], {**state, "version": VERSION})
    except BaseException:
        stop_service()
        # If the final config write succeeded but a later metadata write failed,
        # restore only our fields while retaining concurrent unrelated edits.
        if p["config"].exists():
            text = p["config"].read_text()
            parsed = tomllib.loads(text).get("model_providers", {}).get(provider, {})
            if parsed.get("base_url") == settings.base_url:
                changes = {"base_url": state["original_base_url"]}
                if parsed.get("stream_idle_timeout_ms") == CLIENT_IDLE_MS:
                    changes["stream_idle_timeout_ms"] = state["original_stream_idle_timeout_ms"]
                restored = edit_provider(text, provider, changes)
                atomic_write(p["config"], restored.encode(), stat.S_IMODE(p["config"].stat().st_mode))
        raise
    return settings


def disable(p, remove=False):
    state = read_state(p); settings = Settings.load(p["settings"])
    text = p["config"].read_text(); parsed = tomllib.loads(text)
    provider = parsed.get("model_providers", {}).get(state["provider"], {})
    if provider.get("base_url") == settings.base_url:
        changes = {"base_url": state["original_base_url"]}
        if provider.get("stream_idle_timeout_ms") == CLIENT_IDLE_MS:
            changes["stream_idle_timeout_ms"] = state["original_stream_idle_timeout_ms"]
        restored = edit_provider(text, state["provider"], changes)
        atomic_write(p["config"], restored.encode(), stat.S_IMODE(p["config"].stat().st_mode))
    stop_service()
    launchctl("disable", service_name())
    if remove: p["agent"].unlink(missing_ok=True)


def status(p):
    if not p["state"].exists():
        print("installed=false"); return
    state = read_state(p); settings = Settings.load(p["settings"])
    config = tomllib.loads(p["config"].read_text())
    provider = config.get("model_providers", {}).get(state["provider"], {})
    print("installed=true")
    print("provider="+state["provider"])
    print("config_routed="+str(provider.get("base_url") == settings.base_url).lower())
    print("local_listener=127.0.0.1:"+str(settings.port))
    print("retry_seconds="+str(settings.retry_seconds))
    try:
        value = health(settings)
        print("healthy=true"); print(json.dumps(value, sort_keys=True))
    except (OSError, ValueError, http.client.HTTPException): print("healthy=false")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("command", choices=["install", "enable", "disable", "start", "stop", "status", "uninstall"])
    p.add_argument("--register-plugin", action="store_true")
    args = p.parse_args()
    if sys.platform != "darwin": p.error("Automatic installation currently requires macOS")
    value = paths()
    if args.command in {"install", "enable", "start"}:
        install(value, register=args.register_plugin)
        print("本机代理已启动并通过健康检查；仅修改了选定提供方的 base_url 和客户端等待超时。")
        print("模型及鉴权配置保持不变。新会话加载新配置后生效；不会解除已暂停的对话。")
        print("首次真实 Codex 请求仍需验证；status 可查看代理实际收到的请求计数。")
    elif args.command in {"disable", "stop", "uninstall"}:
        disable(value, remove=args.command == "uninstall")
        print("已恢复代理配置中由本工具修改的字段，并停止自启服务；日志和备份保留。")
    else: status(value)


if __name__ == "__main__":
    try: main()
    except (OSError, ValueError, KeyError, RuntimeError) as e:
        # Do not render parser contents or URLs that can include secrets.
        if isinstance(e, tomllib.TOMLDecodeError): sys.exit("ERROR: Existing TOML could not be parsed; left unchanged")
        if isinstance(e, OSError):
            sys.exit("ERROR: Local installation or service I/O failed (errno={})".format(e.errno))
        if isinstance(e, json.JSONDecodeError):
            sys.exit("ERROR: Invalid installation metadata")
        sys.exit("ERROR: "+str(e))
