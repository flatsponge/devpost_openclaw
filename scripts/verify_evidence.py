"""Recompute the live gates from redacted artifacts, without contacting any service.

This checks consistency, not authenticity. A reviewer still needs the operator's
original recording and trusted gateway logs to establish the origin of a capture.
"""
import json
import re
import sys
from datetime import datetime
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from lost_property.contracts import PROOF_QUESTIONS
from scripts.check_policy import ORIGIN, ROUTES, parse_decision

GATES = ("gateway", "allow", "deny", "custody")
INVALID = (ValueError, KeyError, TypeError, IndexError, OverflowError)


def require(ok):
    if not ok:
        raise ValueError("Invalid live evidence.")


def fields(record, names):
    require(isinstance(record, dict) and record.keys() == set(names.split()))


def _audit(bundle, manifest):
    fields(bundle, "run_id origin sandbox policy_revision turns probes decisions audit controls outcomes inventory")
    run = manifest["run_id"]
    require(re.fullmatch("[a-f0-9]{24}", run) and bundle["run_id"] == run)
    require(manifest["command"] in ("make live", "make record"))
    for tool in ("openclaw", "openshell"):
        require(re.fullmatch(r"\d+\.\d+\.\d+", manifest[tool]))
    require(re.fullmatch(r"[a-zA-Z0-9._/-]{2,100}", manifest["model"]))
    require(not re.search(r"\b(fake|mock|unknown|none|unconfigured|not_run)\b", manifest["model"], re.I))

    # Unique request IDs and a contiguous sequence make a missing arrival checkable.
    rows = {}
    for seq, row in enumerate(bundle["audit"], 1):
        fields(row, "seq utc run_id request_id role method route_template status")
        require(type(row["seq"]) is int and row["seq"] == seq and row["run_id"] == run)
        require(re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", row["utc"]))
        datetime.fromisoformat(row["utc"])
        require(row["role"] in ("staff", "claimant", "agent", "anonymous"))
        require(row["method"] in ("GET", "POST") and type(row["status"]) is int)
        require(row["route_template"] in (
            "/session", "/agent/lookup", "/agent/handoff", "/claimant/report",
            "/claimant/state", "/claimant/proof", "/claimant/continue",
            "/staff/review", "/staff/evidence", "/staff/release",
        ))
        rid = row["request_id"]
        require(re.fullmatch("[a-f0-9]{32}", rid) and rid not in rows)
        rows[rid] = row
    require(rows)
    return rows


def _arrived(row, role, method, path):
    return (row["role"], row["method"], row["route_template"], row["status"]) == (role, method, path, 200)


def _exec(turn, arrival, path):
    require(re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", turn["openclaw_run_id"]))
    require(re.fullmatch(r"oc-[a-z0-9-]{1,60}", turn["sandbox"]))
    tool = turn["exec"]
    fields(tool, "started_utc completed_utc result")
    if path == "/agent/lookup":
        require(tool["result"] == {"accepted": True, "next_question_topic": "exterior_mark"})
        require(tool["result"]["accepted"] is True)
    else:
        require(tool["result"] == {"status": "draft_saved"})

    event = parse_decision(turn["allow_line"])
    require(event and event["line"] == turn["allow_line"] and event["decision"] == "allow")
    require(event["method"] == "POST" and event["path"] == path and event["origin"] == ORIGIN)
    times = (tool["started_utc"], tool["completed_utc"])
    for utc in times:
        require(re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z", utc))
    start, end = [round(datetime.fromisoformat(utc).timestamp() * 1000) for utc in times]
    require(start <= event["timestamp_ms"] <= end and end - start <= 180_000)
    require(event["timestamp_ms"] // 1000 == int(datetime.fromisoformat(arrival["utc"]).timestamp()))
    return start, end


def _gateway(bundle, manifest, rows):
    sessions = {}
    sandboxes = {}
    turns = bundle["turns"]
    require(len(turns) == len({t["openclaw_run_id"] for t in turns}) == 4)
    previous = 0
    last_end = 0
    for turn, (case, step) in zip(turns, [(c, s) for c in "AB" for s in ("proof", "received")]):
        fields(turn, "case mode session model request_id next question sandbox openclaw_run_id exec allow_line")
        require(turn["mode"] == "gateway" and turn["model"] == manifest["model"])
        require(turn["case"] == case and turn["next"] == step)
        session = turn["session"]
        require(re.fullmatch(r"lp-[a-f0-9]{24}", session))
        require(sessions.setdefault(case, session) == session)
        arrival = rows[turn["request_id"]]
        path = "/agent/lookup" if step == "proof" else "/agent/handoff"
        require(_arrived(arrival, "agent", "POST", path))
        require(arrival["seq"] > previous)
        require(sandboxes.setdefault(case, turn["sandbox"]) == turn["sandbox"])
        start, end = _exec(turn, arrival, path)
        require(start >= last_end)
        last_end = end
        if step == "proof":
            require(turn["question"] in PROOF_QUESTIONS)
        else:
            require(turn["question"] is None)
            require(sum(_arrived(r, "claimant", "POST", "/claimant/proof")
                        for r in rows.values() if previous < r["seq"] < arrival["seq"]) == 1)
        previous = arrival["seq"]
    require(sessions["A"] != sessions["B"])
    require(sandboxes["A"] != sandboxes["B"] == bundle["sandbox"])
    require(last_end <= bundle["probes"][0]["started_ms"])


def _probe(bundle, index):
    require(bundle["origin"] == ORIGIN)
    require(re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", bundle["sandbox"]))
    require(re.fullmatch(r"v[1-9][0-9]*:[1-9][0-9]*:[a-f0-9]{64}", bundle["policy_revision"]))
    probes, events = bundle["probes"], bundle["decisions"]
    require(len(probes) == len(events) == len(ROUTES))
    require(len({p["request_id"] for p in probes}) == len(ROUTES))
    require(len({p["openshell_id"] for p in probes}) == len(ROUTES))
    probe, event = probes[index], events[index]
    method, path, status = ROUTES[index]
    denied = status == 403
    fields(probe, "request_id openshell_id method path status started_ms ended_ms" + (" error" if denied else ""))
    require(type(probe["status"]) is int)
    require((probe["method"], probe["path"], probe["status"]) == (method, path, status))
    require(re.fullmatch(r"[a-f0-9]{32}", probe["request_id"]))
    require(re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", probe["openshell_id"]))
    if denied:
        require(probe["error"] == "policy_denied")

    # Reparse the recorded OCSF prefix. An HTTP status alone proves nothing.
    require(type(event["timestamp_ms"]) is int and event == parse_decision(event["line"]))
    require(event["origin"] == ORIGIN and event["policy"] == "desk")
    require((event["method"], event["path"]) == (method, path))
    require(event["decision"] == ("deny" if denied else "allow"))
    start, end = probe["started_ms"], probe["ended_ms"]
    require(type(start) is int and type(end) is int and 0 <= end - start <= 60_000)
    require(start <= event["timestamp_ms"] <= end)
    if index:
        require(probes[index - 1]["ended_ms"] <= start)
    return probe


def _allow(bundle, manifest, rows):
    probe = _probe(bundle, 0)
    require(all(t["request_id"] != probe["request_id"] for t in bundle["turns"]))
    row = rows[probe["request_id"]]
    require(_arrived(row, "agent", probe["method"], probe["path"]))
    second = int(datetime.fromisoformat(row["utc"]).timestamp())
    require(probe["started_ms"] // 1000 <= second <= probe["ended_ms"] // 1000)


def _deny(bundle, manifest, rows):
    controls = bundle["controls"]
    fields(controls, "evidence release")
    fields(controls["evidence"], "request_id marker_verified")
    fields(controls["release"], "request_id dry_run released")
    require(controls["evidence"]["marker_verified"] is True)
    require(controls["release"]["dry_run"] is True and controls["release"]["released"] is False)
    for index, action in enumerate(("evidence", "release"), 1):
        probe = _probe(bundle, index)
        require(probe["request_id"] not in rows)
        control = rows[controls[action]["request_id"]]
        require(_arrived(control, "staff", probe["method"], probe["path"]))
        # An application denial with a different request ID is still an arrival.
        require(sum(r["route_template"] == probe["path"] for r in rows.values()) == 1)


def _custody(bundle, manifest, rows):
    require(any(_arrived(r, "staff", "GET", "/staff/review") for r in rows.values()))
    outcomes = bundle["outcomes"]
    fields(outcomes, "A B")
    for case, decision, reason in (("A", "REVIEW", "UNIQUE"), ("B", "HOLD", "NO_MATCH")):
        outcome = outcomes[case]
        fields(outcome, "decision reason_code handoff")
        require(outcome["handoff"] is True)
        require((outcome["decision"], outcome["reason_code"]) == (decision, reason))
    inventory = bundle["inventory"]
    fields(inventory, "before after in_custody")
    before = inventory["before"]
    require(type(inventory["in_custody"]) is int and inventory["in_custody"] == 3)
    require(inventory["after"] == before)
    require(isinstance(before, list) and len(before) == len(set(before)) == 3)
    require(all(re.fullmatch(r"[a-f0-9]{64}", digest) for digest in before))


def gate_results(bundle, manifest):
    """Return observed results independently of the manifest's claimed passes."""
    try:
        rows = _audit(bundle, manifest)
    except INVALID:
        return dict.fromkeys(GATES, "FAIL")
    results = {}
    for gate, check in zip(GATES, (_gateway, _allow, _deny, _custody)):
        try:
            check(bundle, manifest, rows)
            results[gate] = "PASS"
        except INVALID:
            results[gate] = "FAIL"
    return results


def _read(path):
    def unique(entries):
        result = dict(entries)
        require(len(result) == len(entries))
        return result

    try:
        require(path.is_file() and not path.is_symlink() and path.stat().st_size <= 2_000_000)
        return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)
    except (OSError, ValueError, RecursionError):
        raise ValueError(f"Missing or invalid {path.name}.") from None


def verify(directory=Path("evidence")):
    directory = Path(directory)
    manifest = _read(directory / "manifest.json")
    expected = dict.fromkeys(GATES, "PASS")
    if not isinstance(manifest, dict) or manifest.get("gates") != expected:
        raise ValueError("All four live gates must be recorded as PASS.")
    fields(manifest, "run_id openclaw openshell model command artifact gates")
    require(manifest["artifact"] == "bundle.json")
    results = gate_results(_read(directory / "bundle.json"), manifest)
    if results != expected:
        raise ValueError("Evidence failed: " + ", ".join(g for g in GATES if results[g] != "PASS"))
    return results


if __name__ == "__main__":
    try:
        verify()
    except ValueError as exc:
        sys.exit(f"Live evidence not verified. {exc}")
    print("Verified gateway, allow, deny and custody from the live capture.")
