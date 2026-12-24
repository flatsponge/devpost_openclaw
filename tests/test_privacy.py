"""Check data at the actual role boundaries, independently of staff outcomes."""

import json
import os
import subprocess
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from lost_property import contracts, runner, store
from support import PROOF_A, RECEIVED, REPORT_A, REPORT_B, DeskTest


class Privacy(DeskTest):
    def test_fake_runner_gets_only_a_receipt_and_case_reference_on_second_turn(self):
        real_turn = self.runner.turn
        turns = []

        def observe(session, message, call):
            turns.append((session, deepcopy(message)))
            return real_turn(session, message, call)

        with patch.object(self.runner, "turn", side_effect=observe):
            for case, report, detail in [("A", REPORT_A, PROOF_A), ("B", REPORT_B, "black wheels")]:
                self.report(case, report)
                receipt = self.proof(case, detail)["receipt"]
                self.assertEqual(self.resume(case, receipt), RECEIVED)
                first, second = turns[-2:]
                ref = self.claims[case]["claim_ref"]
                self.assertEqual(first[0], second[0])
                self.assertEqual(first[1], {"report": report, "locale": "en", "claim_ref": ref})
                self.assertEqual(second[1], {"receipt": receipt, "claim_ref": ref})
        self.assertEqual(len(turns), 4)
        self.assertNotEqual(turns[0][0], turns[2][0])
        for private in [PROOF_A, "black wheels", "REVIEW", "HOLD", "UNIQUE", "NO_MATCH"]:
            self.assertNotIn(private, json.dumps(turns))

    def test_staff_marker_and_proofs_are_absent_from_public_responses(self):
        private = json.loads((store.FIXTURES / "demo-answers.json").read_text())
        self.assertEqual(self.api("/staff/evidence", client="staff"), {"marker": private["marker"]})
        public = [self.state(), self.report(), self.state(), self.proof()]
        receipt = public[-1]["receipt"]
        public.extend([self.resume("A", receipt), self.state()])
        self.assertEqual(set(public[-1]), {"case", "claim_ref", "status", "locale", "receipt",
                                         "handoff", "context", "runner", "csrf"})
        identifiers = [row[0] for row in self.db.execute("SELECT id FROM inventory")]
        for secret in [*identifiers, *private["proofs"].values(), private["marker"],
                       "decision", "reason_code", "REVIEW", "UNIQUE", "item_ref",
                       self.claims["A"]["agent_token"]]:
            self.assertNotIn(secret, json.dumps(public))
        staff = self.staff_rows()
        for proof in private["proofs"].values():
            self.assertNotIn(proof, json.dumps(staff))

    def test_no_protected_fixture_in_browser_assets_or_skill(self):
        private = json.loads((store.FIXTURES / "demo-answers.json").read_text())
        root = store.FIXTURES.parent
        files = [root / "openclaw" / "SKILL.md"]
        files.extend(p for p in (root / "lost_property" / "static").rglob("*")
                     if p.suffix in {".js", ".css", ".svg", ".html", ".json"})
        for path in files:
            with self.subTest(asset=path.name):
                content = path.read_text().casefold()
                for secret in [*private["proofs"].values(), private["wrong_detail"], private["marker"]]:
                    self.assertNotIn(secret.casefold(), content)

    def test_detail_not_persisted_and_audit_omits_request_data(self):
        detail = "Secret     HANDLE Pattern Only For This Attempt"
        self.report()
        receipt = self.proof(detail=detail)["receipt"]
        self.resume("A", receipt)
        marker = self.api("/staff/evidence?test=omit-this-query", client="staff")["marker"]
        dump = "\n".join(self.db.iterdump())
        self.assertNotIn(detail, dump)
        self.assertNotIn(" ".join(detail.casefold().split()), dump)
        events = [dict(row) for row in self.db.execute("SELECT * FROM audit_events ORDER BY seq")]
        self.assertTrue(any(row["route_template"] == "/claimant/proof" and row["status"] == 200
                            for row in events))
        self.assertTrue(any(row["route_template"] == "/staff/evidence" for row in events))
        for row in events:
            self.assertEqual(row["run_id"], self.sessions["run_id"])
            self.assertTrue(row["request_id"])
            self.assertNotIn("?", row["route_template"])
        encoded = json.dumps(events)
        for value in [marker, REPORT_A, receipt, "NO_MATCH", "HOLD", "omit-this-query",
                      *self.claims["A"].values(),
                      self.clients["A"]["Cookie"].split("=", 1)[1], self.clients["A"]["X-CSRF-Token"]]:
            self.assertNotIn(value, encoded)


@patch.dict(os.environ, LP_AGENT_API_ORIGIN="http://host.openshell.internal:8765",
            LP_OPENCLAW_AGENT="lostdesk")
class GatewayAdapter(unittest.TestCase):
    """Offline subprocess contract checks. These never contact a gateway."""

    def test_timeout_removes_message_file_without_falling_back_or_printing_output(self):
        adapter = runner.LiveRunner()
        session = "lp-" + "a" * 24
        message = {"claim_ref": "x" * 24, "report": REPORT_A, "locale": "en"}
        adapter.sandboxes[session] = "oc-unit-test"
        files = []

        def delayed(args, **kwargs):
            self.assertEqual(args[:2], ["openclaw", "agent"])
            self.assertEqual(args[args.index("--agent") + 1], "lostdesk")
            self.assertEqual(args[args.index("--session-key") + 1], session)
            self.assertIn("--json", args)
            self.assertNotIn("--local", args)
            self.assertNotIn(REPORT_A, str(args))
            self.assertFalse(kwargs.get("shell"))
            self.assertTrue(kwargs["capture_output"])
            path = Path(args[args.index("--message-file") + 1])
            files.append(path)
            prompt = path.read_text()
            self.assertIn(REPORT_A, prompt)
            self.assertNotIn(PROOF_A, prompt)
            raise subprocess.TimeoutExpired(args, kwargs["timeout"], output=b"untrusted response")

        with patch.object(subprocess, "run", side_effect=delayed), self.assertRaises(TimeoutError):
            adapter.turn(session, message, self.fail)
        self.assertEqual(len(files), 1)
        self.assertFalse(files[0].exists())
        self.assertFalse(adapter.turns)

    def test_invalid_cli_output_cannot_be_used_as_a_gateway_turn(self):
        adapter = runner.LiveRunner()
        session = "lp-" + "a" * 24
        adapter.sandboxes[session] = "oc-unit-test"
        for output in ("untrusted response", "{}", '{"status":"failed"}',
                       '{"status":"ok","runId":"unit","result":{"meta":{}}}'):
            with patch.object(adapter, "execute", return_value=output):
                with self.assertRaises(contracts.Error) as caught:
                    adapter.turn(session, {"claim_ref": "x" * 24, "receipt": "ref"}, self.fail)
                self.assertEqual(caught.exception.status, 503)
                self.assertNotIn(output, str(caught.exception))
        self.assertFalse(adapter.turns)

    def test_gateway_requires_sandbox_and_confirmed_tool_calls(self):
        adapter = runner.LiveRunner()
        session = "lp-" + "a" * 24
        adapter.sandboxes[session] = "oc-unit-test"
        meta = {
            "agentMeta": {"agentHarnessId": "openclaw", "model": "unit-test"},
            "systemPromptReport": {"sandbox": {"mode": "all", "sandboxed": True}},
            "toolSummary": {"tools": ["exec"], "calls": 1, "failures": 0},
        }
        for change in (
            {"agentMeta": {"agentHarnessId": "openclaw"}},
            {"systemPromptReport": {"sandbox": {"mode": "all", "sandboxed": False}}},
            {"systemPromptReport": {"sandbox": {"mode": "off", "sandboxed": True}}},
            {"toolSummary": None},
            {"toolSummary": {"tools": [], "calls": 0}},
            {"toolSummary": {"tools": ["browser"], "calls": 1}},
            {"toolSummary": {"tools": ["exec"], "calls": 1, "failures": 1}},
        ):
            result = {"meta": {**meta, **change}, "payloads": [{"text": json.dumps(RECEIVED)}]}
            output = json.dumps({"status": "ok", "runId": "unit", "result": result})
            with self.subTest(change=change), patch.object(adapter, "execute", return_value=output):
                with self.assertRaises(contracts.Error) as caught:
                    adapter.turn(session, {"claim_ref": "x" * 24, "receipt": "ref"}, self.fail)
                self.assertEqual(caught.exception.status, 503)
        self.assertFalse(adapter.turns)

    def test_scoped_grant_only_travels_via_stdin_to_bound_sandbox(self):
        adapter = runner.LiveRunner()
        session = "lp-" + "a" * 24
        token = "unit-test-scoped-grant"
        ref = "x" * 24
        box = {"backendId": "openshell", "running": True, "imageMatch": True,
               "containerName": "oc-unit-test", "sessionKey": f"agent:lostdesk:{session}"}

        def operator(argv, *, data=None):
            self.assertNotIn(token, str(argv))
            if argv[:3] == ["openclaw", "sandbox", "list"]:
                return json.dumps({"containers": [box]})
            self.assertEqual(argv[:3], ["openshell", "sandbox", "exec"])
            self.assertIn(box["containerName"], argv)
            self.assertEqual(json.loads(data), {"claim_ref": ref, "token": token})
            return ""

        ready = ("READY", {}, {"tools": ["exec"], "calls": 1})
        with patch("scripts.check_policy.effective_policy"), patch.object(adapter, "_invoke", return_value=ready) as invoke, \
                patch.object(adapter, "execute", side_effect=operator) as execute:
            adapter.prepare(session, ref, token)
            adapter.prepare(session, ref, token)
            self.assertEqual(invoke.call_count, 1)
            self.assertNotIn(token, str(invoke.call_args))
            self.assertEqual(execute.call_count, 2)
