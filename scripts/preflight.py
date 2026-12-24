"""Read-only checks for the disposable runtime. Never submit an inference request."""
import argparse
import json
import os
import platform
import re
import shutil
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection

if __package__:
    from .setup_agent import CONFIG, SOURCE, STATE, VERSION, WORKSPACE, runtime_env
else:
    from setup_agent import CONFIG, SOURCE, STATE, VERSION, WORKSPACE, runtime_env


def command(env, *args):
    try:
        return subprocess.run(args, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                              check=True, text=True, timeout=35).stdout
    except (OSError, UnicodeError, subprocess.SubprocessError):
        return ""


def as_object(data):
    try:
        obj = json.loads(data)
        return obj if isinstance(obj, dict) else {}
    except (ValueError, RecursionError):
        return {}


def version(output):
    match = re.search(r"\b(\d+\.\d+\.\d+)\b", output)
    return match[1] if match else "unavailable"


def model_listed(name):
    """Check only the fixed local inference endpoint. No redirects, proxies, or API keys."""
    conn = HTTPConnection("127.0.0.1", 19876, timeout=3)
    try:
        conn.request("GET", "/v1/models")
        response = conn.getresponse()
        data = as_object(response.read(65536))
        return response.status == 200 and any(isinstance(item, dict) and item.get("id") == name
                                             for item in data.get("data", []))
    except (OSError, ValueError):
        return False
    finally:
        conn.close()


def inspect_runtime():
    env = runtime_env()
    # Do not let even a version or status subprocess inherit the API key.
    has_key = bool(env.pop("OPENAI_API_KEY", None))
    commands = {
        "openclaw": ["openclaw", "--version"],
        "agent": ["openclaw", "agent", "--help"],
        "openshell": ["openshell", "--version"],
        "podman": ["podman", "--version"],
        "node": ["node", "--version"],
    }
    if CONFIG.is_file():
        commands.update({
            "rpc": ["openclaw", "gateway", "status", "--require-rpc", "--json"],
            "plugin": ["openclaw", "plugins", "inspect", "openshell", "--runtime", "--json"],
            "explain": ["openclaw", "sandbox", "explain", "--agent", "lostdesk", "--json"],
        })
    if (STATE.parent.parent / "shell/config/openshell").is_dir():
        commands.update({
            "status": ["openshell", "status", "-o", "json"],
            "info": ["openshell", "gateway", "info", "-o", "json"],
            "sandboxes": ["openshell", "sandbox", "list", "-o", "json"],
        })
    with ThreadPoolExecutor(5) as pool:
        tasks = {name: pool.submit(command, env, *argv) for name, argv in commands.items()}
        outputs = {name: task.result() for name, task in tasks.items()}

    config = as_object(CONFIG.read_bytes()) if CONFIG.is_file() else {}
    defaults = config.get("agents", {}).get("defaults", {})
    name = defaults.get("model", {}).get("primary")
    if name not in ("workstation/qwen3.5-2b", "openai/gpt-5.4-mini"):
        name = "unconfigured"
    plugin = as_object(outputs.get("plugin", "")).get("plugin", {})
    explain = as_object(outputs.get("explain", ""))
    sandbox = explain.get("sandbox", {})
    shell = as_object(outputs.get("status", ""))
    info = as_object(outputs.get("info", ""))
    sandboxes = as_object(outputs.get("sandboxes", ""))
    versions = {
        "python": platform.python_version(),
        "sqlite": sqlite3.sqlite_version,
        **{k: version(outputs[k]) for k in ("openclaw", "openshell", "podman")},
        "node": version(outputs["node"].lstrip("v")),
        "openshell_gateway": version(shell.get("version", "")),
        "openshell_plugin": version(plugin.get("version", "")),
    }
    expected_plugin = as_object((SOURCE / "config.example.json5").read_bytes())["plugins"]
    plugin_config = config.get("plugins", {}).get("entries", {}).get("openshell", {})
    policy = STATE / "policy.yaml"
    checks = {
        "python_3_12_or_later": sys.version_info >= (3, 12),
        "openssh_client": bool(shutil.which("ssh")),
        "agent_cli": versions["openclaw"] == VERSION and all(
            flag in outputs["agent"] for flag in ("--session-key", "--agent", "--message-file", "--json")),
        "gateway_rpc": as_object(outputs.get("rpc", "")).get("rpc", {}).get("ok") is True,
        "official_plugin": (plugin.get("id") == "openshell" and plugin.get("status") == "loaded"
                            and versions["openshell_plugin"] == VERSION),
        "workspace": all((WORKSPACE / dst).is_file()
                         and (WORKSPACE / dst).read_bytes() == (SOURCE / src).read_bytes()
                         for src, dst in (("SKILL.md", "AGENTS.md"), ("client.py", "client.py"))),
        "remote_policy": (plugin_config == expected_plugin["entries"]["openshell"] and
                          policy.is_file() and policy.read_bytes() == (SOURCE / "policy.example.yaml").read_bytes()),
        "isolated_exec": (sandbox.get("mode") == "all" and sandbox.get("backend") == "openshell"
                          and sandbox.get("scope") == "session" and sandbox.get("sessionIsSandboxed") is True
                          and explain.get("elevated", {}).get("enabled") is False
                          and config.get("tools", {}).get("allow") == ["exec"]
                          and config.get("tools", {}).get("exec", {}).get("host") == "sandbox"),
        "openshell_mtls": (versions["openshell"] == versions["openshell_gateway"] == "0.1.11"
                           and shell.get("status") == "connected"
                           and shell.get("authentication", {}).get("provider") == "mTLS transport"
                           and shell.get("authentication", {}).get("status") == "authenticated"),
        "compute_driver": (info.get("status") == "healthy" and bool(info.get("compute_drivers"))
                           and isinstance(sandboxes.get("sandboxes"), list)),
        "model_configured": (has_key if name.startswith("openai/") else
                             name.startswith("workstation/") and model_listed(name.split("/", 1)[1])),
        "agent": os.getenv("LP_OPENCLAW_AGENT", "lostdesk") == "lostdesk",
        "private_origin": os.getenv("LP_AGENT_API_ORIGIN", "http://host.openshell.internal:8765")
                          == "http://host.openshell.internal:8765",
    }
    return {"versions": versions, "checks": checks, "configured_model": name}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    result = inspect_runtime()
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        for name, value in result["versions"].items():
            print(f"{name:24} {value}")
        print(f"{'configured model':24} {result['configured_model']}\n")
        for name, ok in result["checks"].items():
            print(f"{'OK' if ok else 'MISSING':8} {name}")
        print("\nThis checks prerequisites only. A model listing or key does not prove a working turn.")
        print("See docs/runtime.md to configure the disposable gateways.")
    return 0 if all(result["checks"].values()) else 1


if __name__ == "__main__":
    sys.exit(main())
