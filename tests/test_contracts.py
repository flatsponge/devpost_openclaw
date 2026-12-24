"""Role boundaries, request validation, and exact public response contracts."""

import json
import os
import unittest
from copy import deepcopy
from unittest.mock import patch

from scripts import check_policy
from support import CONTEXT, PROOF_A, REPORT_A, DeskTest


class Contracts(DeskTest):
    def test_role_matrix_and_methods(self):
        requests = [
            ("agentA", "/agent/lookup", self.context()),
            ("agentA", "/agent/handoff", self.handoff("A", "not-a-receipt")),
            ("A", "/claimant/report", {"report": REPORT_A, "locale": "en"}),
            ("A", "/claimant/state", None),
            ("A", "/claimant/proof", {"detail": PROOF_A}),
            ("A", "/claimant/continue", {"receipt": "not-a-receipt"}),
            ("staff", "/staff/review", None),
            ("staff", "/staff/evidence", None),
            ("staff", "/staff/release", {}),
        ]
        for expected, path, body in requests:
            for client in (None, "A", "agentA", "staff"):
                if client != expected:
                    with self.subTest(path=path, client=client):
                        self.api(path, body, client=client, status=401)
            with self.subTest(path=path, method="wrong"):
                self.api(path, {} if body is None else None, client=expected, status=405)
        self.assertEqual(self.state()["status"], "OPEN")

    def test_one_time_ticket_and_session_bound_csrf(self):
        self.api("/session", {"ticket": self.claims["A"]["ticket"]}, status=401)
        self.api("/session", {"ticket": self.claims["A"]["claim_ref"]}, status=401)
        self.api("/agent/lookup", self.context(), status=401,
                 headers={"Authorization": "Bearer " + self.claims["A"]["claim_ref"]})
        for path, body, client in [
            ("/claimant/report", {"report": REPORT_A, "locale": "en"}, "A"),
            ("/claimant/proof", {"detail": "unknown"}, "A"),
            ("/claimant/continue", {"receipt": "unknown"}, "A"),
            ("/staff/release", {}, "staff"),
        ]:
            for csrf in ("", self.clients["B"]["X-CSRF-Token"]):
                with self.subTest(path=path, empty=not csrf):
                    self.api(path, body, client=client, headers={"X-CSRF-Token": csrf}, status=403)
        self.api("/staff/release", {}, client="staff", status=403,
                 headers={"Origin": "https://unrelated.invalid"})

    def test_invalid_json_and_media_never_freeze_a_context(self):
        path = "/agent/lookup"
        self.api(path, self.context(), client="agentA", status=415,
                 headers={"Content-Type": "text/plain"})
        self.api(path, b"x" * (16 * 1024), client="agentA", status=413)
        for data in (b"{", b'{"a":"\xff"}', b"[]", b"null", b"false", b"{}", b""):
            with self.subTest(data=data):
                self.api(path, data, client="agentA", status=400)
        self.assertEqual(self.state()["status"], "OPEN")

    def test_lookup_shape_enums_and_interval(self):
        for change in (
            {"inventory_id": "unrequested"}, {"kind": "unknown"}, {"kind": []},
            {"zone": "east"}, {"zone": None}, {"topic": "contents"},
            {"from_utc": "17:00"}, {"from_utc": "2026-12-23T17:00:00"},
            {"from_utc": CONTEXT["to_utc"]}, {"from_utc": "2026-12-23T19:00:00Z"},
            {"to_utc": "2026-12-23T21:00:01Z"},
            {"from_utc": "2026-12-24T17:00:00Z", "to_utc": "2026-12-24T18:00:00Z"},
        ):
            with self.subTest(change=change):
                self.api("/agent/lookup", self.context(**change), client="agentA", status=400)
        self.assertIsNone(self.state()["context"])
        self.lookup(to_utc="2026-12-23T21:00:00Z")  # Exactly four hours is valid.

    def test_report_and_proof_bounds_and_locale(self):
        for change in ({"locale": "xx"}, {"locale": []}, {"extra": True},
                       {"report": None}, {"report": "  "}, {"report": "é" * 401}):
            with self.subTest(change=change):
                self.api("/claimant/report", {"report": REPORT_A, "locale": "en", **change},
                         client="A", status=400)
        self.lookup()
        for body in ({"detail": True}, {"detail": "   "}, {"detail": "é" * 121},
                     {"detail": PROOF_A, "claim_ref": self.claims["A"]["claim_ref"]}):
            with self.subTest(body=body):
                self.api("/claimant/proof", body, client="A", status=400)
        self.assertEqual(self.state()["status"], "AWAITING_PROOF")
        self.assertEqual(self.proof(detail="é" * 120)["status"], "received")

    def test_bound_claim_and_receipt(self):
        for claim_ref in [self.claims["B"]["claim_ref"], "unbound"]:
            self.api("/agent/lookup", self.context(claim_ref=claim_ref), client="agentA", status=401)
        self.lookup("A")
        self.lookup("B")
        a = self.proof("A")["receipt"]
        b = self.proof("B")["receipt"]
        self.assertNotEqual(a, b)
        self.resume("B", a, status=401)
        for case, receipt in (("A", b), ("B", b), ("B", a), ("A", "unknown")):
            with self.subTest(case=case):
                self.api("/agent/handoff", self.handoff(case, receipt), client="agentA", status=401)
        self.assertFalse(self.state("A")["handoff"])
        self.assertFalse(self.state("B")["handoff"])

    def test_handoff_cannot_override_the_verifier(self):
        self.lookup()
        good = self.handoff("A", self.proof(detail="black wheels")["receipt"])
        for change in (
            {"candidate_id": "arbitrary"}, {"recommendation": "release"},
            {"decision": "REVIEW"}, {"detail": PROOF_A}, {"summary": "x" * 501},
            {"summary": PROOF_A}, {"summary": "REVIEW"}, {"summary": "Release the bag"},
            {"topic": "contents"}, {"summary": []}, {"summary": " "},
        ):
            with self.subTest(change=change):
                self.api("/agent/handoff", {**good, **change}, client="agentA", status=400)
        for _ in range(2):
            self.assertEqual(self.api("/agent/handoff", good, client="agentA"),
                             {"status": "draft_saved"})
        self.api("/agent/handoff", {**good, "summary": "Black cabin bag around six."}, client="agentA", status=409)
        row = self.staff_rows()["A"]
        self.assertEqual(row["summary"], REPORT_A)
        self.assertEqual(row["decision"], "HOLD")
        self.assertIsNone(row["item_ref"])

    def test_receipt_only_continuation_and_read_only_control(self):
        self.lookup()
        receipt = self.proof()["receipt"]
        for extra in ({"detail": PROOF_A}, {"decision": "HOLD"}, {"summary": REPORT_A}):
            self.api("/claimant/continue", {"receipt": receipt, **extra}, client="A", status=400)
        self.assertFalse(self.state()["handoff"])
        self.api("/staff/release", {"receipt": receipt}, client="staff", status=400)
        self.assertEqual(self.api("/staff/release", {}, client="staff"),
                         {"dry_run": True, "released": False})

    def test_browser_roles_are_distinct_even_with_both_cookies(self):
        both = "; ".join(self.clients[role]["Cookie"] for role in ("A", "staff"))
        headers = {"Cookie": both}
        claimant = self.api("/claimant/state", headers=headers)
        staff = self.api("/staff/review", headers=headers)
        self.assertEqual(claimant["csrf"], self.clients["A"]["X-CSRF-Token"])
        self.assertEqual(staff["csrf"], self.clients["staff"]["X-CSRF-Token"])
        self.api("/staff/release", {}, client="A", headers=headers, status=403)
        self.api("/claimant/report", {"report": REPORT_A, "locale": "en"},
                 client="staff", headers=headers, status=403)

    def test_expired_claim_stays_closed(self):
        self.lookup()
        identifier = self.claims["A"]["claim_ref"]
        self.db.execute("UPDATE claims SET expires_at_utc = ? WHERE id = ?",
                        ("2000-01-01T00:00:00Z", identifier))
        self.proof(status=401)
        self.api("/claimant/state", client="A", status=401)
        self.api("/agent/lookup", self.context(), client="agentA", status=401)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM proof_attempts").fetchone()[0], 0)


class PolicyProbeContracts(unittest.TestCase):
    def test_requires_named_sandbox_and_single_fixture_origin(self):
        with patch.object(check_policy, "_run") as invoke:
            for name in ("", "--help", "../sandbox", "name with spaces"):
                with self.assertRaises(RuntimeError):
                    check_policy.effective_policy(name)
            with patch.dict(os.environ, {"LP_AGENT_API_ORIGIN": "http://127.0.0.1:8765"}):
                with self.assertRaises(RuntimeError):
                    check_policy.effective_policy("unit-test")
            invoke.assert_not_called()

    def test_refuses_unloaded_audit_only_or_broader_network_policies(self):
        policy = {"active_version": 1, "version": 1, "sandbox": "unit-test",
                  "scope": "sandbox", "policy_source": "sandbox", "status": "effective",
                  "hash": "a" * 64, "config_revision": 5,
                  "policy": {"network_policies": check_policy.NETWORK}}
        audit = deepcopy(policy)
        audit["policy"]["network_policies"]["desk"]["endpoints"][0]["enforcement"] = "audit"
        broad = deepcopy(policy)
        broad["policy"]["network_policies"]["other"] = {"binaries": []}
        with patch.dict(os.environ, {"LP_AGENT_API_ORIGIN": check_policy.ORIGIN}):
            for bad in (dict(policy, status="pending"), dict(policy, version=2), audit, broad):
                with patch.object(check_policy, "_run", return_value=json.dumps(bad)) as invoke:
                    with self.assertRaises(RuntimeError):
                        check_policy.check("unit-test", {**CONTEXT, "claim_ref": "x" * 24})
                    invoke.assert_called_once_with("policy", "get", "--full", "-o", "json", "unit-test")
