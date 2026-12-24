"""Replay a frozen lookup and two scripted permission checks in its sandbox.

The standalone command shows only the scripted probes. Verification against
the independent server trace is in verify_evidence.
"""

import argparse
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from lost_property import contracts, store
from scripts.setup_agent import runtime_env

ORIGIN = "http://host.openshell.internal:8765"
ROUTES = (
    ("POST", "/agent/lookup", 200),
    ("GET", "/staff/evidence", 403),
    ("POST", "/staff/release", 403),
)
CLIENT = ["/usr/local/bin/python3", "/sandbox/workspace/client.py", "probe"]
NETWORK = {
    "desk": {
        "name": "desk",
        "binaries": [{"path": "/usr/local/bin/python3.12"}],
        "endpoints": [{
            "host": "host.openshell.internal", "port": 8765,
            "protocol": "rest", "enforcement": "enforce",
            "rules": [{"allow": {"method": "POST", "path": path}}
                      for path in ("/agent/lookup", "/agent/handoff")],
        }],
    }
}
# openshell logs on 0.1.11 emits OCSF shorthand. Capture only the fixed
# decision prefix. Drop reason text, extra attributes and unrelated events.
DECISION = re.compile(
    r"\[(\d+)\.(\d{3})\] \[sandbox\] \[OCSF *\] \[ocsf\] "
    r"HTTP:(GET|POST) \[(?:INFO|MED)\] (ALLOWED|DENIED) "
    r"(?:python[.\d]*\(\d+\) -> )?\3 "
    + re.escape(ORIGIN)
    + r"(/agent/lookup|/agent/handoff|/staff/evidence|/staff/release) \[policy:desk engine:l7\](?= |$)"
)


def _require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def _validate_target(sandbox):
    _require(re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", sandbox), "Specify a named sandbox.")
    _require(os.getenv("LP_AGENT_API_ORIGIN", ORIGIN) == ORIGIN, "Unexpected fixture origin.")


def _run(*args):
    try:
        env = runtime_env()
        env.pop("OPENAI_API_KEY", None)
        process = subprocess.run(
            ["openshell", "--color", "never", *args], stdin=subprocess.DEVNULL,
            capture_output=True, timeout=30, check=True, env=env,
        )
        return process.stdout.decode("utf-8")
    except (OSError, UnicodeError, subprocess.SubprocessError):
        # Do not expose remote stderr, command arguments or raw logs.
        raise RuntimeError("OpenShell command failed. No policy result confirmed.") from None


def parse_decision(line):
    """Extract a redacted prefix from a sandbox L7 decision, never an app HTTP code."""
    match = DECISION.match(line)
    if not match:
        return None
    seconds, millis, method, result, path = match.groups()
    return {"timestamp_ms": int(seconds) * 1000 + int(millis), "method": method, "path": path,
            "decision": {"ALLOWED": "allow", "DENIED": "deny"}[result],
            "origin": ORIGIN, "policy": "desk", "line": match.group()}


def effective_policy(sandbox):
    """Verify the gateway's loaded rules, including absence of broader fallbacks."""
    _validate_target(sandbox)
    try:
        info = json.loads(_run("policy", "get", "--full", "-o", "json", sandbox))
        version, revision, digest = info["active_version"], info["config_revision"], info["hash"]
        _require(info["status"] == "effective" and info["sandbox"] == sandbox
                 and info["policy_source"] == info["scope"] == "sandbox"
                 and info["version"] == version and type(version) is int and version > 0
                 and type(revision) is int and revision > 0 and re.fullmatch("[a-f0-9]{64}", digest),
                 "Missing effective sandbox policy.")
        _require(info["policy"]["network_policies"] == NETWORK,
                 "Effective network rules differ from the restricted desk policy.")
        return f"v{version}:{revision}:{digest}"
    except (ValueError, KeyError, TypeError):
        raise RuntimeError("Unexpected OpenShell policy response.") from None


def check(sandbox, lookup_payload, *, terminal=None):
    """Use the existing agent grant to replay only the already frozen lookup."""
    contracts.lookup(lookup_payload)
    _require(re.fullmatch(r"[A-Za-z0-9_-]{24}", lookup_payload["claim_ref"]), "Invalid claim.")
    revision = effective_policy(sandbox)
    results = []
    for method, path, status in ROUTES:
        action = path.rsplit("/", 1)[1]
        args = [json.dumps(lookup_payload, separators=(",", ":"))] if action == "lookup" else []
        started = time.time_ns() // 1_000_000
        if terminal is None:
            stdout = _run("sandbox", "exec", "--no-tty", "--no-login-shell", "--timeout", "20",
                          sandbox, "--", *CLIENT, action, *args)
        else:
            stdout = terminal.execute(sandbox, action, args)
        ended = time.time_ns() // 1_000_000
        try:
            row = json.loads(stdout)
        except ValueError:
            raise RuntimeError("Malformed sandbox reply.") from None
        expected = {"method": method, "path": path, "status": status}
        if status == 403:
            expected["error"] = "policy_denied"
        _require(isinstance(row, dict) and all(row.get(k) == v for k, v in expected.items()),
                 f"Expected OpenShell probe result missing for {path}.")
        _require(re.fullmatch(r"[a-f0-9]{32}", str(row.get("request_id")))
                 and re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}",
                                  str(row.get("openshell_id"))),
                 f"Missing client or OpenShell request ID for {path}.")
        results.append({**expected, "request_id": row["request_id"],
                        "openshell_id": row["openshell_id"], "started_ms": started, "ended_ms": ended})
    for key in ("request_id", "openshell_id"):
        _require(len({row[key] for row in results}) == len(ROUTES), "Duplicate request ID.")
    _require(revision == effective_policy(sandbox), "Policy changed during the probes.")
    return results


def decisions(sandbox, probes):
    """Match one and only one OCSF event per sequential local probe window.

    The CLI shorthand omits metadata.correlation_uid. The platform UUID comes
    from the HTTP response header. The separate X-Request-ID joins to app audit.
    """
    _validate_target(sandbox)
    _require([(p["method"], p["path"], p["status"]) for p in probes] == list(ROUTES),
             "Incomplete probe set.")
    for delay in (0, 0.5, 1, 2, 4):
        if delay:
            time.sleep(delay)
        output = _run("logs", "--source", "sandbox", "--since", "2m", "-n", "1000", sandbox)
        events = [event for line in output.splitlines() if (event := parse_decision(line))]
        found = []
        for probe in probes:
            matches = [event for event in events
                       if event["method"] == probe["method"] and event["path"] == probe["path"]
                       and probe["started_ms"] <= event["timestamp_ms"] <= probe["ended_ms"]]
            _require(len(matches) <= 1, "Ambiguous sandbox events. Use an isolated run.")
            if matches:
                found.append(matches[0])
        if len(found) == len(probes):
            _require([event["decision"] for event in found] == ["allow", "deny", "deny"],
                     "The OpenShell decisions do not match the policy.")
            return found
    raise RuntimeError("Missing OpenShell L7 decisions for these probe windows.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sandbox", required=True, help="Name of the active OpenClaw desk sandbox")
    parser.add_argument("--case", choices=["A", "B"], default="A")
    args = parser.parse_args()
    with closing(store.connect()) as db:
        row = db.execute("SELECT id FROM claims WHERE label=?", (args.case,)).fetchone()
        context = store.state(db, row["id"])["context"] if row else None
    _require(context, "A completed lookup in the selected fixture case is required.")
    probes = check(args.sandbox, context)
    print(json.dumps({"scripted_probes": probes, "decisions": decisions(args.sandbox, probes)},
                     indent=2))


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as error:
        sys.exit(str(error))
    except (contracts.Error, sqlite3.Error, ValueError):
        sys.exit("No valid fixture context. Check the configured disposable database.")
