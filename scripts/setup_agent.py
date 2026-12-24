"""Install the pinned plugin and stage the isolated, synthetic agent only."""
import argparse
import json
import os
import secrets
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOCAL = ROOT / ".local"
HOME = LOCAL / "claw"
STATE = HOME / ".openclaw"
CONFIG = STATE / "openclaw.json"
WORKSPACE = STATE / "workspace"
SOURCE = ROOT / "openclaw"
VERSION = "2026.12.19"


def runtime_env():
    env = {k: v for k, v in os.environ.items() if not k.startswith("OPENCLAW_")}
    env["OPENCLAW_HOME"] = str(HOME)
    env["PATH"] = os.pathsep.join((str(LOCAL / "cli/node_modules/.bin"),
                                  str(LOCAL / "runtime/bin"), env.get("PATH", "")))
    for name in ("config", "data", "state"):
        env["XDG_" + name.upper() + "_HOME"] = str(LOCAL / "shell" / name)
    return env


def prepare(use_openai):
    os.umask(0o077)
    for folder in (LOCAL, HOME, STATE, WORKSPACE):
        if folder.is_symlink():
            raise SystemExit("A disposable directory is a symbolic link. Choose a clean checkout.")
        folder.mkdir(exist_ok=True, mode=0o700)
    env = runtime_env()
    # No provider environment variable is needed for installation or validation.
    env.pop("OPENAI_API_KEY", None)
    if CONFIG.is_symlink():
        raise SystemExit("Refusing to overwrite a linked configuration.")
    installed = list(STATE.glob("npm/projects/*/node_modules/@openclaw/openshell-sandbox/package.json"))
    if not any(json.loads(path.read_text())["version"] == VERSION for path in installed):
        subprocess.run(["openclaw", "plugins", "install", "--accept-capabilities", "--pin",
                        "npm:@openclaw/openshell-sandbox@" + VERSION], check=True, env=env)
    config = json.loads((SOURCE / "config.example.json5").read_text())
    if use_openai:
        # Keep key resolution host-side in the OpenClaw Gateway.
        del config["models"]
        config["plugins"]["allow"].append("openai")
        defaults = config["agents"]["defaults"]
        defaults["model"]["primary"] = "openai/gpt-5.4-mini"
        defaults["models"] = {"openai/gpt-5.4-mini": {"agentRuntime": {"id": "openclaw"}}}
    config["gateway"]["auth"]["token"] = secrets.token_urlsafe(32)
    config["agents"]["defaults"]["workspace"] = str(WORKSPACE)
    for src, dst in [("SKILL.md", WORKSPACE / "AGENTS.md"),
                     ("client.py", WORKSPACE / "client.py"),
                     ("policy.example.yaml", STATE / "policy.yaml")]:
        if dst.is_symlink():
            raise SystemExit("Refusing linked runtime files.")
        shutil.copyfile(SOURCE / src, dst)
    CONFIG.write_text(json.dumps(config, indent=2) + "\n")
    CONFIG.chmod(0o600)
    subprocess.run(["openclaw", "config", "validate"], env=env, check=True)
    print("Prepared the disposable lostdesk agent. Start the Gateway with the same environment.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--openai", action="store_true", help="use metered OpenAI inference")
    prepare(parser.parse_args().openai)
