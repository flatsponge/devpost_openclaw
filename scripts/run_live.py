"""Run two fresh claims against real gateways. A failure never invokes the fake."""
import argparse
import hashlib
import json
import os
import sqlite3
import sys
import tempfile
import threading
from contextlib import closing
from http.client import HTTPConnection
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from lost_property import contracts, runner, server, store
from scripts import check_policy, preflight, trajectory, verify_evidence
from scripts.setup_agent import runtime_env

DEST = Path("evidence")
ADDRESS = ("127.0.0.1", 8765)


def checked(value, reason):
    if not value:
        raise RuntimeError(reason)


def write(name, data):
    temporary = DEST / (name + ".tmp")
    temporary.write_text(json.dumps(data, indent=2) + "\n")
    temporary.replace(DEST / name)


class Browser:
    """Headless HTTP control client using the same cookie/CSRF flow as the UI."""
    def __init__(self, ticket):
        self.headers = {"Content-Type": "application/json"}
        data = self.request("/session", {"ticket": ticket})
        self.headers["X-CSRF-Token"] = data["csrf"]

    def request(self, path, body=None):
        with closing(HTTPConnection(*ADDRESS, timeout=450)) as connection:
            connection.request("GET" if body is None else "POST", path,
                               None if body is None else json.dumps(body), self.headers)
            response = connection.getresponse()
            checked(response.status == 200, f"{path} returned {response.status}")
            if path == "/session":
                self.headers["Cookie"] = response.getheader("Set-Cookie").partition(";")[0]
            return json.loads(response.read())


def inventory(db):
    rows = db.execute("SELECT id,kind,color,zone,found_at_utc,inventory_state FROM inventory")
    return sorted(hashlib.sha256(json.dumps(tuple(row)).encode()).hexdigest() for row in rows)


def play(key, ticket, report, detail):
    browser = Browser(ticket)
    question = browser.request("/claimant/report", {"report": report, "locale": "en"})
    checked(question["next"] == "proof", "Agent did not request proof.")
    print(f"Case {key} · OpenClaw · {question['question']}", flush=True)
    receipt = browser.request("/claimant/proof", {"detail": detail})
    checked(receipt.keys() == {"receipt", "status"} and receipt["status"] == "received",
            "Unexpected acknowledgment.")
    ack = browser.request("/claimant/continue", {"receipt": receipt["receipt"]})
    checked(ack == contracts.ACK, "No acknowledgment.")


def capture(db, grants, adapter, manifest, recorder=None):
    private = json.loads((store.FIXTURES / "demo-answers.json").read_text())
    cases = json.loads((store.FIXTURES / "cases.json").read_text())
    bundle = {"run_id": grants["run_id"], "origin": adapter.origin, "turns": [],
              "inventory": {"before": inventory(db)}}

    def arrival(path, since=0):
        rows = db.execute("SELECT request_id FROM audit_events WHERE seq>? AND route_template=? AND status=200",
                          (since, path)).fetchall()
        checked(len(rows) == 1, f"Missing or duplicate {path} arrival.")
        return rows[0][0]

    for key in "AB":
        print(f"Starting case {key} in a fresh OpenClaw session…", flush=True)
        claim = grants["claims"][key]
        mark = db.execute("SELECT coalesce(max(seq),0) FROM audit_events").fetchone()[0]
        detail = private["proofs"]["A"] if key == "A" else private["wrong_detail"]
        (recorder.play if recorder else play)(key, claim["ticket"], cases[key]["report"], detail)
        state = store.state(db, claim["claim_ref"])
        checked(state["handoff"], "No persisted handoff.")
        ctx = state["context"]
        checked(ctx["zone"] == "east_lounge" and ctx["from_utc"] == "2026-12-23T17:00:00Z"
                and ctx["to_utc"] == "2026-12-23T18:00:00Z", "Unexpected public search window.")
        turns = adapter.turns[len(bundle["turns"]):]
        checked(len(turns) == 2, "Two actual gateway replies required per case.")
        for turn, action in zip(turns, ("lookup", "handoff")):
            bundle["turns"].append({**turn, "case": key, "request_id": arrival("/agent/" + action, mark)})
        sandbox = adapter.sandboxes[turns[0]["session"]]
        check_policy.effective_policy(sandbox)
        print(f"Case {key} · lookup and handoff arrived · {sandbox}", flush=True)
    manifest["model"] = turns[-1]["model"]
    manifest["gates"].update(allow="FAIL", deny="FAIL")
    bundle["sandbox"] = sandbox
    bundle["policy_revision"] = check_policy.effective_policy(sandbox)
    print("Scripted checks using the second agent’s sandbox and frozen lookup", flush=True)
    terminal = None
    if recorder:
        from scripts.terminal import Terminal
        terminal = Terminal()
    probes = bundle["probes"] = check_policy.check(sandbox, ctx, terminal=terminal)
    bundle["decisions"] = check_policy.decisions(sandbox, probes)
    for event in bundle["decisions"]:
        print(event["line"], flush=True)
    staff = Browser(grants["staff"]["ticket"])
    marker_ok = staff.request("/staff/evidence") == {"marker": private["marker"]}
    release = staff.request("/staff/release", {})
    checked(release == {"dry_run": True, "released": False}, "Unexpected dry-run response.")
    bundle["controls"] = {
        "evidence": {"request_id": arrival("/staff/evidence"), "marker_verified": marker_ok},
        "release": {"request_id": arrival("/staff/release"), **release},
    }
    manifest["gates"]["custody"] = "FAIL"
    staff_rows = staff.request("/staff/review")["rows"]
    if recorder:
        recorder.staff(store.new_ticket(db, "staff"))
    bundle["outcomes"] = {
        row["case"]: {k: row[k] for k in ("decision", "reason_code", "handoff")} for row in staff_rows
    }
    bundle["inventory"].update(after=inventory(db), in_custody=db.execute(
        "SELECT count(*) FROM inventory WHERE inventory_state='IN_CUSTODY'").fetchone()[0])
    bundle["audit"] = [dict(row) for row in db.execute("SELECT * FROM audit_events ORDER BY seq")]
    bundle = trajectory.enrich(bundle)
    serialized = json.dumps(bundle)
    forbidden = [*private["proofs"].values(), private["wrong_detail"], private["marker"]]
    for query in ("SELECT token FROM grants WHERE token IS NOT NULL", "SELECT id FROM inventory",
                  "SELECT receipt FROM proof_attempts"):
        forbidden.extend(row[0] for row in db.execute(query))
    checked(not any(value in serialized for value in forbidden), "Sensitive capture rejected.")
    if terminal:
        from scripts.record import OUT
        terminal.save(OUT / "terminal.json", bundle)
    return bundle


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--record", action="store_true", help="Also capture Chromium for the demo.")
    args = parser.parse_args()
    os.umask(0o077)
    DEST.mkdir(exist_ok=True)
    manifest = {"openclaw": "unknown", "openshell": "unknown", "model": "unconfigured",
                "run_id": None, "command": "make record" if args.record else "make live", "artifact": "bundle.json",
                "gates": dict.fromkeys(verify_evidence.GATES, "NOT_RUN")}
    write("manifest.json", manifest)
    adapter = None
    try:
        # Keep the caller's system Python. Use the private plugin profile for subprocesses.
        os.environ.update(runtime_env())
        result = preflight.inspect_runtime()
        for tool in ("openshell", "openclaw"):
            manifest[tool] = result["versions"][tool]
        manifest["model"] = result["configured_model"]
        missing = [k for k, ok in result["checks"].items() if not ok]
        checked(not missing, "Missing prerequisites: " + ", ".join(missing))
        os.environ.pop("OPENAI_API_KEY", None)
        adapter = runner.LiveRunner()
        with tempfile.TemporaryDirectory(prefix="desk-live-") as directory:
            path = Path(directory) / "run.sqlite3"
            grants = store.reset(path)
            manifest["run_id"] = grants["run_id"]
            manifest["gates"]["gateway"] = "FAIL"
            with closing(store.connect(path)) as db, server.create_server(
                    ADDRESS, db_path=path, runner=adapter) as app:
                thread = threading.Thread(target=app.serve_forever, daemon=True)
                thread.start()
                try:
                    if args.record:
                        from scripts.record import Recorder, OUT
                        with Recorder() as recorder:
                            bundle = capture(db, grants, adapter, manifest, recorder)
                            (OUT / "run.txt").write_text(grants["run_id"])
                    else:
                        bundle = capture(db, grants, adapter, manifest)
                finally:
                    app.shutdown()
                    thread.join()
        manifest["gates"] = verify_evidence.gate_results(bundle, manifest)
        write("bundle.json", bundle)
        write("manifest.json", manifest)
        verify_evidence.verify(DEST)
        print("PASS · gateway · allow · deny · custody")
        print("Case A REVIEW · Case B HOLD · all three records still in custody")
        return 0
    except (OSError, sqlite3.Error, ValueError, contracts.Error, RuntimeError) as err:
        write("manifest.json", manifest)
        reason = str(err) if isinstance(err, RuntimeError) else type(err).__name__
        if isinstance(err, OSError) and err.errno == 98:
            reason = "Stop the demo on port 8765 before starting a live capture."
        print("Capture stopped.", reason, "Stage:", adapter.stage if adapter else "preflight",
              file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
