"""Synthetic parser inputs for unit tests only. Never write to the live evidence directory."""
import json
import os
import tempfile
import unittest
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch
from uuid import UUID

from lost_property.contracts import PROOF_QUESTIONS
from scripts import replay, terminal, trajectory
from scripts.check_policy import ORIGIN, ROUTES, parse_decision
from scripts.verify_evidence import GATES, gate_results, verify


def specimen():
    """Exercise all joins with unmistakably synthetic, epoch-era test values."""
    run = "e" * 24
    manifest = dict(run_id=run, openclaw="1.2.3", openshell="0.1.1", model="test/unit",
                    command="make live", artifact="bundle.json", gates=dict.fromkeys(GATES, "PASS"))
    audit = []

    def arrival(role, method, path, second=1):
        seq = len(audit) + 1
        rid = f"{seq:032x}"
        utc = datetime.fromtimestamp(second, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        audit.append(dict(seq=seq, utc=utc, request_id=rid, run_id=run, role=role, method=method,
                          route_template=path, status=200))
        return rid

    turns = []
    for case in "AB":
        session = "lp-" + case.lower() * 24
        shared = dict(case=case, mode="gateway", model=manifest["model"], session=session,
                      sandbox="oc-unit-" + case.lower())
        turns.append(dict(shared, request_id=arrival("agent", "POST", "/agent/lookup"),
                          next="proof", question=PROOF_QUESTIONS[0]))
        arrival("claimant", "POST", "/claimant/proof")
        turns.append(dict(shared, request_id=arrival("agent", "POST", "/agent/handoff"),
                          next="received", question=None))
    for i, t in enumerate(turns):
        ms = 100 + 200 * i
        path = "/agent/lookup" if t["next"] == "proof" else "/agent/handoff"
        result = ({"accepted": True, "next_question_topic": "exterior_mark"}
                  if t["next"] == "proof" else {"status": "draft_saved"})
        t["openclaw_run_id"] = str(UUID(int=10 + i))
        t["exec"] = {"started_utc": f"1970-01-01T00:00:01.{ms}Z",
                     "completed_utc": f"1970-01-01T00:00:01.{ms+90}Z", "result": result}
        t["allow_line"] = (f"[1.{ms+50}] [sandbox] [OCSF ] [ocsf] HTTP:POST [INFO] "
                           f"ALLOWED POST {ORIGIN}{path} [policy:desk engine:l7]")
    arrival("staff", "GET", "/staff/review")
    controls = {
        "evidence": dict(request_id=arrival("staff", "GET", "/staff/evidence"), marker_verified=True),
        "release": dict(request_id=arrival("staff", "POST", "/staff/release"), dry_run=True, released=False),
    }
    probes, decisions = [], []
    for second, (method, path, status) in enumerate(ROUTES, 5):
        allowed = status == 200
        rid = arrival("agent", method, path, second) if allowed else f"{100+second:032x}"
        probe = dict(request_id=rid, openshell_id=str(UUID(int=second)), started_ms=second * 1000,
                     ended_ms=second * 1000 + 300, method=method, path=path, status=status)
        if not allowed:
            probe["error"] = "policy_denied"
        probes.append(probe)
        result = "[INFO] ALLOWED" if allowed else "[MED] DENIED"
        decisions.append(parse_decision(
            f"[{second}.100] [sandbox] [OCSF ] [ocsf] HTTP:{method} {result} "
            f"{method} {ORIGIN}{path} [policy:desk engine:l7]"))
    outcomes = {
        "A": dict(decision="REVIEW", reason_code="UNIQUE", handoff=True),
        "B": dict(decision="HOLD", reason_code="NO_MATCH", handoff=True),
    }
    hashes = [digit * 64 for digit in "123"]
    bundle = dict(run_id=run, origin=ORIGIN, sandbox="oc-unit-b", policy_revision="v1:1:" + "f" * 64,
                  turns=turns, audit=audit, probes=probes, decisions=decisions, controls=controls,
                  outcomes=outcomes, inventory=dict(before=hashes, after=hashes.copy(), in_custody=3))
    return manifest, bundle


class Evidence(unittest.TestCase):
    def setUp(self):
        self.manifest, self.bundle = specimen()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)

    def rejected(self, gate, *mutations):
        for mutation in mutations:
            with self.subTest(path=mutation[:-1]):
                bundle = deepcopy(self.bundle)
                record = bundle
                for field in mutation[:-2]:
                    record = record[field]
                record[mutation[-2]] = mutation[-1]
                self.assertEqual(gate_results(bundle, self.manifest)[gate], "FAIL")

    def test_terminal_ties_each_command_and_status_to_its_probe(self):
        parts = []
        for probe in self.bundle["probes"]:
            action = probe["path"].split("/")[-1]
            parts.append({"request_id": probe["request_id"], "events": [
                (0, "$ " + terminal.command_for(action) + "\r\n"),
                (.2, terminal.line(probe) + "\r\n")]})
        terminal.check_tape(parts, self.bundle)
        for key, changed in (("request_id", "0" * 32),
                             ("events", parts[0]["events"]),
                             ("events", parts[1]["events"] + [(.3, "extra output")]),
                             ("events", parts[1]["events"] + [(.1, "")])):
            with self.subTest(key=key), self.assertRaises(ValueError):
                bad = deepcopy(parts)
                bad[1][key] = changed
                terminal.check_tape(bad, self.bundle)
        with self.assertRaises(ValueError):
            terminal.check_tape(parts[:2], self.bundle)

    def test_terminal_filters_unexpected_text_and_fields(self):
        denied = self.bundle["probes"][1]
        self.assertEqual(terminal.line(dict(denied, note="secret")).split(),
                         ["GET", "/staff/evidence", "403", "policy_denied"])
        for override in ({"error": "other text"}, {"path": "/unexpected"}, {"status": 200}):
            with self.assertRaises(ValueError):
                terminal.line(dict(denied, **override))
        with self.assertRaises(ValueError):
            terminal.command_for("arbitrary command")

    def test_missing_stale_or_self_declared_pass_cannot_satisfy_verification(self):
        manifest = self.directory / "manifest.json"
        artifact = self.directory / "bundle.json"
        with self.assertRaises(ValueError):
            verify(self.directory)
        manifest.write_text(json.dumps(self.manifest))
        with self.assertRaises(ValueError):
            verify(self.directory)
        artifact.write_text(json.dumps(self.bundle))
        self.assertEqual(verify(self.directory), dict.fromkeys(GATES, "PASS"))
        for invalid in ("NOT_RUN", "FAIL", None):
            declared = dict(self.manifest, gates={**self.manifest["gates"], "gateway": invalid})
            manifest.write_text(json.dumps(declared))
            with self.assertRaises(ValueError):
                verify(self.directory)
        manifest.write_text(json.dumps(self.manifest))
        for bad in [dict(self.bundle, run_id="a" * 24), dict(self.bundle, turns=[]),
                    dict(self.bundle, decisions=[]), {**self.bundle, "raw_body": "unredacted"}]:
            artifact.write_text(json.dumps(bad))
            with self.assertRaises(ValueError):
                verify(self.directory)
        artifact.write_text('{"run_id":"A","run_id":"B"}')
        with self.assertRaises(ValueError):
            verify(self.directory)

    def test_replay_joins_arrivals_and_refuses_incomplete_evidence(self):
        manifest = self.directory / "manifest.json"
        artifact = self.directory / "bundle.json"
        manifest.write_text(json.dumps(self.manifest))
        artifact.write_text(json.dumps(self.bundle))
        page = replay.report(self.directory)
        self.assertEqual(page.count("<td>No arrival</td><td>200 OK</td>"), 2)
        self.assertEqual(page.count(">Allowed</b>"), 1)
        self.assertEqual(page.count(">Denied</b>"), 2)
        self.assertIn(self.bundle["sandbox"], page)
        self.assertNotIn("<script", page)
        self.assertNotIn('src="http', page)
        self.bundle["decisions"].pop()
        artifact.write_text(json.dumps(self.bundle))
        with self.assertRaises(ValueError):
            replay.report(self.directory)

    def test_gateway_requires_two_distinct_real_sessions_and_proof_before_handoff(self):
        self.rejected("gateway", ("turns", 0, "mode", "fake"), ("turns", 0, "model", "different"),
                      ("turns", 0, "session", self.bundle["turns"][2]["session"]),
                      ("turns", 1, "question", "disposition"), ("turns", 2, "question", "example answer"),
                      ("turns", 3, "request_id", "a" * 32), ("audit", 1, "status", 503),
                      ("audit", 0, "role", "claimant"), ("audit", 3, "seq", 7))

    def test_gateway_binds_each_exec_to_a_distinct_run_and_matching_allow_event(self):
        first = self.bundle["turns"][0]
        self.rejected("gateway", ("turns", 1, "openclaw_run_id", first["openclaw_run_id"]),
                      ("turns", 3, "sandbox", first["sandbox"]),
                      ("turns", 1, "exec", "result", first["exec"]["result"]),
                      ("turns", 0, "exec", "result", "accepted", 1),
                      ("turns", 2, "allow_line", first["allow_line"]),
                      ("turns", 2, "allow_line", self.bundle["decisions"][0]["line"]),
                      ("turns", 0, "exec", "completed_utc", "1970-01-01T00:00:01.149Z"),
                      ("turns", 0, "allow_line", first["allow_line"] + " extra"),
                      ("audit", 0, "utc", "1970-01-01T00:00:02Z"))

    def test_temporary_export_excludes_provider_secret_and_cleans_up_on_failure(self):
        def malformed_export(argv, **kwargs):
            self.assertNotIn("OPENAI_API_KEY", kwargs["env"])
            self.temp = Path(argv[argv.index("--workspace") + 1])
            self.assertEqual(self.temp.stat().st_mode & 0o777, 0o700)
            (self.temp / "events.jsonl").write_text("invalid")
            return type("Response", (), {"stdout": json.dumps({"outputDir": str(self.temp)}).encode()})

        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-only"}), \
                patch("scripts.trajectory.subprocess.run", side_effect=malformed_export):
            with self.assertRaises(ValueError):
                trajectory._export("agent:lostdesk:unit-test")
        self.assertFalse(self.temp.exists())

    def test_trajectory_rejects_nonpublic_tool_content_and_ambiguous_events(self):
        turn = self.bundle["turns"][0]
        base = dict(runId=turn["openclaw_run_id"], modelId=turn["model"])
        tool = dict(name="exec", toolCallId="invocation")
        content = {"type": "text", "text": json.dumps(turn["exec"]["result"])}
        result = dict(content=[content], details=dict(status="completed", exitCode=0))
        reply = json.dumps({k: turn[k] for k in ("next", "question")})
        events = [
            dict(base, type="tool.call", ts=turn["exec"]["started_utc"],
                 data=dict(tool, args={"command": "python3 client.py lookup east_lounge 18 19"})),
            dict(base, type="tool.result", ts=turn["exec"]["completed_utc"],
                 data=dict(tool, success=True, result=result)),
            dict(base, type="model.completed", data={"assistantTexts": [reply]}),
            dict(base, type="session.ended", data={"status": "success"}),
        ]
        decision = parse_decision(turn["allow_line"])
        original = {k: turn[k] for k in ("case", "session", "request_id", "model", "mode", "next", "question")}
        args = (original, turn["sandbox"], events)
        self.assertEqual(trajectory._metadata(*args, [decision]), turn)
        with self.assertRaises(RuntimeError):
            trajectory._metadata(*args, [decision, decision])
        content["text"] = json.dumps({**turn["exec"]["result"], "untrusted": "discard"})
        with self.assertRaises(RuntimeError):
            trajectory._metadata(*args, [decision])

    def test_allow_requires_a_separate_probe_and_correlated_service_arrival(self):
        self.rejected("allow", ("origin", "http://127.0.0.1:8765"), ("sandbox", ""),
                      ("policy_revision", "unknown"), ("probes", 0, "request_id", "a" * 32),
                      ("probes", 0, "request_id", self.bundle["turns"][0]["request_id"]),
                      ("decisions", 0, "decision", "deny"), ("decisions", 0, "origin", "other"),
                      ("audit", -1, "utc", "1970-01-01T00:00:00Z"), ("audit", -1, "status", 401))

    def test_app_denial_or_unverified_control_is_insufficient(self):
        self.rejected("deny", ("decisions", 1, "line", "403 Forbidden"),
                      ("decisions", 2, "timestamp_ms", 0), ("probes", 2, "ended_ms", 7001),
                      ("probes", 1, "error", "unauthorized"), ("probes", 1, "openshell_id", None),
                      ("controls", "evidence", "marker_verified", False),
                      ("controls", "release", "released", True), ("controls", "release", "dry_run", 1))
        for probe in self.bundle["probes"][1:]:
            bundle = deepcopy(self.bundle)
            audit = bundle["audit"]
            audit.append(dict(audit[-1], seq=len(audit) + 1, role="anonymous", status=401,
                              method=probe["method"], route_template=probe["path"],
                              request_id=probe["request_id"]))
            self.assertEqual(gate_results(bundle, self.manifest)["deny"], "FAIL")

    def test_custody_requires_both_expected_outcomes_and_unchanged_inventory(self):
        self.rejected("custody", ("outcomes", "A", "decision", "HOLD"),
                      ("outcomes", "B", "reason_code", "UNIQUE"), ("outcomes", "B", "handoff", False),
                      ("inventory", "in_custody", 2), ("inventory", "after", 2, "a" * 64),
                      ("audit", 6, "status", 403))
