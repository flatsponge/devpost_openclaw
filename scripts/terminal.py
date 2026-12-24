"""Film the three scripted checks in real Bash PTYs for make record (Linux).

The only saved text is a fixed command echo and its sanitized response. The
raw reply goes back to check_policy for the usual ID and gateway log checks.
"""
import json
import os
from pathlib import Path
import select
import subprocess
import sys
import tempfile
import time

from scripts.check_policy import CLIENT, ROUTES
from scripts.setup_agent import runtime_env

COMMAND = 'openshell sandbox exec $target -- $probe '
SHELL = 'exec bash --noprofile --rcfile "$rc" --noediting -it -o pipefail'


def line(row):
    method, path, status = row["method"], row["path"], row["status"]
    if (method, path, status) not in ROUTES:
        raise ValueError
    reason = "OK" if status == 200 else row["error"]
    if status != 200 and reason != "policy_denied":
        raise ValueError
    return f'  {method:4}  {path:17}  {status} {reason}'


def command_for(action):
    if action not in ("lookup", "evidence", "release"):
        raise ValueError
    return COMMAND + action + (' "$query"' if action == "lookup" else '') + ' | show'


def check_tape(parts, bundle):
    """Refuse unrelated shell output, stale recordings or unexpected fields."""
    if len(parts) != len(ROUTES):
        raise ValueError("Incomplete terminal capture.")
    for part, probe in zip(parts, bundle["probes"], strict=True):
        if part["request_id"] != probe["request_id"]:
            raise ValueError("Terminal capture from a different run.")
        expected = '$ ' + command_for(probe["path"].split("/")[-1]) + '\r\n' + line(probe) + '\r\n'
        previous = 0
        for offset, _ in part["events"]:
            if not previous <= offset <= 31:
                raise ValueError("Invalid terminal timing.")
            previous = offset
        if ''.join(chunk for _, chunk in part["events"]) != expected:
            raise ValueError("Unexpected terminal output.")


def _film(env, command):
    # util-linux script allocates the controlling terminal and echoes real input.
    argv = ["script", "-q", "-e", "-E", "always", "-c", SHELL, "/dev/null"]
    events = []
    with subprocess.Popen(argv, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, bufsize=0) as proc:
        start = time.monotonic()

        def read(timeout):
            if select.select([proc.stdout], [], [], timeout)[0]:
                data = os.read(proc.stdout.fileno(), 4096)
                if not data:
                    return False
                events.append((round(time.monotonic()-start, 4), data.decode("ascii")))
            return True

        try:
            while not ''.join(text for _, text in events).endswith('$ '):
                if not read(.2) or time.monotonic()-start > 4:
                    raise RuntimeError("Terminal did not start.")
            for key in (command+'\n').encode("ascii"):
                proc.stdin.write(bytes([key]))
                read(.10)
                time.sleep(.025)
            while read(.25):
                if time.monotonic()-start > 30:
                    raise RuntimeError("Terminal probe timed out.")
            if proc.wait(timeout=3):
                raise RuntimeError("Terminal probe failed.")
        finally:
            if proc.poll() is None:
                proc.terminate()
    return events


class Terminal:
    def __init__(self):
        self.parts = []

    def execute(self, sandbox, action, args):
        # The sandbox name was validated and its effective policy checked by
        # check_policy before this call. No tokens or raw proof enter the PTY.
        base = runtime_env()
        env = {k: base[k] for k in ("PATH", "HOME", "XDG_DATA_HOME", "XDG_RUNTIME_DIR",
               "XDG_CONFIG_HOME", "XDG_STATE_HOME", "OPENSHELL_LOCAL_TLS_DIR") if k in base}
        try:
            with tempfile.TemporaryDirectory(prefix="desk-terminal-") as directory:
                rc, reply = Path(directory)/"bashrc", Path(directory)/"reply"
                rc.write_text('PS1="$ "\nshow() { python3 -m scripts.terminal; }\n')
                env.update(SHELL="/bin/bash", TERM="dumb", HISTFILE="/dev/null",
                           rc=str(rc), reply=str(reply), query=args[0] if args else "",
                           target="--no-tty --no-login-shell --timeout 20 " + sandbox,
                           probe=" ".join(CLIENT))
                events = _film(env, command_for(action))
                raw = reply.read_text()
                row = json.loads(raw)
                self.parts.append({"request_id": row["request_id"], "events": events})
                return raw
        except (OSError, KeyError, ValueError, subprocess.SubprocessError) as exc:
            raise RuntimeError("Terminal check did not produce a valid reply.") from exc

    def save(self, path, bundle):
        check_tape(self.parts, bundle)
        path.write_text(json.dumps(self.parts))


if __name__ == "__main__":
    try:
        response = json.load(sys.stdin)
        output = line(response)
        Path(os.environ["reply"]).write_text(json.dumps(response))
        print(output, flush=True)
    except (OSError, KeyError, ValueError, TypeError):
        sys.exit(1)
