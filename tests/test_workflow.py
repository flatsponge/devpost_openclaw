"""Drive the same HTTP turns as the browser, including lost responses."""

from unittest.mock import patch

from lost_property import store
from support import CONTEXT, PROOF_A, PROOF_B, RECEIVED, REPORT_A, REPORT_B, DeskTest


class Workflow(DeskTest):
    def test_two_cases_same_acknowledgement_different_staff_outcomes(self):
        inventory = self.db.execute("SELECT * FROM inventory ORDER BY id").fetchall()
        pending = self.staff_rows()
        self.assertEqual(set(pending), {"A", "B"})
        for row in pending.values():
            self.assertIsNone(row["decision"])
            self.assertIsNone(row["reason_code"])
            self.assertIsNone(row["item_ref"])

        receipts = []
        for case, report, detail in [("A", REPORT_A, PROOF_A), ("B", REPORT_B, "black wheels")]:
            with self.subTest(case=case):
                next_step = self.report(case, report)
                self.assertEqual(set(next_step), {"next", "question"})
                self.assertEqual(next_step["next"], "proof")
                self.assertTrue(next_step["question"])
                state = self.state(case)
                self.assertEqual(state["status"], "AWAITING_PROOF")
                self.assertEqual(state["context"]["zone"], "east_lounge")
                if case == "A":
                    for field, expected in CONTEXT.items():
                        self.assertEqual(state["context"][field], expected)
                accepted = self.proof(case, detail)
                self.assertEqual(set(accepted), {"status", "receipt"})
                self.assertEqual(accepted["status"], "received")
                receipt = accepted["receipt"]
                self.assertTrue(receipt)
                self.assertNotEqual(receipt, self.claims[case]["claim_ref"])
                receipts.append(receipt)
                self.assertEqual(self.resume(case, receipt), RECEIVED)
                self.assertEqual(self.state(case)["status"], "RECEIVED")
                self.assertEqual(self.state(case)["receipt"], receipt)
                self.assertTrue(self.state(case)["handoff"])
        self.assertNotEqual(*receipts)

        rows = self.staff_rows()
        self.assertEqual((rows["A"]["decision"], rows["A"]["reason_code"]), ("REVIEW", "UNIQUE"))
        first_id = self.db.execute("SELECT id FROM inventory WHERE exterior_proof_norm = ?",
                                   (PROOF_A,)).fetchone()[0]
        self.assertEqual(rows["A"]["item_ref"], first_id)
        self.assertEqual((rows["B"]["decision"], rows["B"]["reason_code"]), ("HOLD", "NO_MATCH"))
        self.assertIsNone(rows["B"]["item_ref"])
        for row in rows.values():
            self.assertTrue(row["summary"])
            self.assertTrue(row["handoff"])
        self.assertEqual(self.api("/staff/release", {}, client="staff"),
                         {"dry_run": True, "released": False})
        self.assertTrue(all(row["inventory_state"] == "IN_CUSTODY" for row in inventory))
        self.assertEqual(self.db.execute("SELECT * FROM inventory ORDER BY id").fetchall(), inventory)

    def test_incomplete_report_waits_for_clarification(self):
        reply = self.report("C", "I lost a suitcase.")
        self.assertEqual(reply["next"], "clarify")
        self.assertTrue(reply["question"])
        self.assertEqual(self.state("C")["status"], "OPEN")
        self.assertIsNone(self.state("C")["context"])
        self.proof("C", status=409)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM claim_candidates").fetchone()[0], 0)
        self.assertEqual(self.report("C", REPORT_A)["next"], "proof")

    def test_context_is_immutable_and_lookup_hides_candidate_count(self):
        self.lookup()
        self.lookup()
        self.api("/agent/lookup", self.context(zone="west_desk"), client="agentA", status=409)
        self.lookup("B", zone="west_desk")
        self.assertEqual(self.state("A")["context"]["zone"], "east_lounge")
        # A valid detail for a different candidate set is still a hold.
        self.proof("B", PROOF_A)
        row = self.staff_rows()["B"]
        self.assertEqual(row["reason_code"], "NO_MATCH")
        self.assertIsNone(row["item_ref"])

    def test_retry_after_verifier_timeout_before_commit(self):
        self.lookup()
        with patch.object(store, "submit_proof", side_effect=TimeoutError):
            failed = self.proof(status=503)
        self.assertNotIn("receipt", failed)
        self.assertEqual(self.state()["status"], "AWAITING_PROOF")
        self.assertIsNone(self.staff_rows()["A"]["decision"])
        self.assertEqual(self.proof()["status"], "received")

    def test_retry_after_verifier_committed_but_response_was_lost(self):
        self.lookup()
        submit = store.submit_proof
        committed = []

        def lost_reply(*args, **kwargs):
            committed.append(submit(*args, **kwargs))
            raise TimeoutError

        with patch.object(store, "submit_proof", side_effect=lost_reply):
            failed = self.proof(status=503)
        self.assertNotIn("receipt", failed)
        self.assertEqual(self.proof(detail=PROOF_B), committed[0])
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM proof_attempts").fetchone()[0], 1)
        item = self.staff_rows()["A"]["item_ref"]
        self.assertEqual(self.db.execute("SELECT exterior_proof_norm FROM inventory WHERE id = ?",
                                         (item,)).fetchone()[0], PROOF_A)

    def test_recoverable_runner_timeout_on_either_turn(self):
        with patch.object(self.runner, "turn", side_effect=TimeoutError):
            self.report(status=503)
        self.assertEqual(self.state()["status"], "OPEN")
        self.assertEqual(self.report()["next"], "proof")
        receipt = self.proof()["receipt"]
        with patch.object(self.runner, "turn", side_effect=TimeoutError):
            self.resume("A", receipt, status=503)
        self.assertFalse(self.state()["handoff"])
        self.assertEqual(self.state()["receipt"], receipt)
        self.assertEqual(self.resume("A", receipt), RECEIVED)

    def test_runner_success_requires_a_persisted_lookup_and_handoff(self):
        proof_reply = self.report("B", REPORT_B)
        with patch.object(self.runner, "turn", return_value=proof_reply):
            self.report(status=503)
        self.assertEqual(self.state()["status"], "OPEN")
        self.proof(status=409)
        self.lookup()
        receipt = self.proof()["receipt"]
        with patch.object(self.runner, "turn", return_value=RECEIVED):
            self.resume("A", receipt, status=503)
        self.assertFalse(self.state()["handoff"])
        self.assertIsNone(self.staff_rows()["A"]["summary"])

    def test_untrusted_runner_text_is_never_passed_through_to_the_browser(self):
        for reply in [
            {"next": "clarify", "question": "Please supply your PIN."},
            {"next": "proof", "question": PROOF_A},
            {"next": "clarify", "question": "Where did you lose your bag?", "receipt": "example"},
            {"next": "release", "question": None},
        ]:
            with self.subTest(step=reply["next"]), patch.object(self.runner, "turn", return_value=reply):
                self.assertEqual(self.report(status=503), {"error": "agent_unavailable"})
        self.assertEqual(self.state()["status"], "OPEN")

    def test_runner_timeout_after_tool_commits_is_reconciled_without_repeating_calls(self):
        turn = self.runner.turn

        def delayed(*args, **kwargs):
            turn(*args, **kwargs)
            raise TimeoutError

        with patch.object(self.runner, "turn", side_effect=delayed) as turns:
            self.assertEqual(self.report()["next"], "proof")
            receipt = self.proof()["receipt"]
            self.assertEqual(self.resume("A", receipt), RECEIVED)
            self.assertEqual(turns.call_count, 2)
        self.assertTrue(self.staff_rows()["A"]["handoff"])
