"""Persistence, fallback behavior, and private operator provisioning."""
import io
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from lost_property import seed, store
from lost_property.contracts import Error


class StoreCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "desk.sqlite3"
        self.private = json.loads((store.FIXTURES / "demo-answers.json").read_text())
        self.start(shuffle=False)
        self.db = store.connect(self.path)
        self.addCleanup(self.db.close)

    def start(self, **kwargs):
        self.sessions = store.reset(self.path, **kwargs)
        self.run = self.sessions["run_id"]
        self.ref = self.sessions["claims"]["A"]["claim_ref"]
        self.context = {"claim_ref": self.ref, "kind": "carry_on", "zone": "east_lounge",
                        "from_utc": "2026-12-23T17:00:00Z", "to_utc": "2026-12-23T18:00:00Z",
                        "topic": "exterior_mark"}


class Storage(StoreCase):
    def test_seed_refuses_unrelated_or_incompatible_databases(self):
        self.assertEqual(self.db.execute("PRAGMA foreign_keys").fetchone()[0], 1)
        self.assertEqual(self.db.execute("PRAGMA user_version").fetchone()[0], store.SCHEMA_VERSION)
        self.db.execute("PRAGMA application_id=0")
        before = self.path.read_bytes()
        with self.assertRaises(ValueError):
            store.reset(self.path)
        self.assertEqual(self.path.read_bytes(), before)
        symlink = self.path.with_suffix(".link")
        symlink.symlink_to(self.path)
        with self.assertRaises(ValueError):
            store.reset(symlink)

    def test_fresh_run_invalidates_old_grants_and_references(self):
        old = self.sessions
        staff = store.redeem(self.db, old["staff"]["ticket"])
        self.start()
        self.assertNotEqual(self.run, old["run_id"])
        self.assertNotEqual(self.ref, old["claims"]["A"]["claim_ref"])
        for action, args in [
            (store.authenticate, ("staff", staff["token"])),
            (store.authenticate, ("agent", old["claims"]["A"]["agent_token"])),
            (store.redeem, (old["claims"]["B"]["ticket"],)),
            (store.review, (old["run_id"],)),
            (store.evidence, (old["run_id"],)),
        ]:
            with self.assertRaises(Error) as err:
                action(self.db, *args)
            self.assertEqual(err.exception.status, 401)

    def test_new_claim_visible_in_queue_only_after_context(self):
        session = store.new_claim(self.db)
        ref = session["claim_ref"]
        self.assertEqual(session["role"], "claimant")
        self.assertNotIn(ref, [r["claim_ref"] for r in store.review(self.db, self.run)])
        agent = store.authenticate(self.db, "agent", store.agent_token(self.db, ref))
        self.assertEqual(agent["claim_ref"], ref)
        store.lookup(self.db, ref, dict(self.context, claim_ref=ref))
        self.assertIn(ref, [r["claim_ref"] for r in store.review(self.db, self.run)])

    def test_order_and_ids_do_not_affect_private_matching(self):
        previous = set()
        for shuffle in (False, True):
            self.start(shuffle=shuffle)
            ids = {row["id"] for row in self.db.execute("SELECT id FROM inventory")}
            self.assertTrue(ids.isdisjoint(previous))
            previous = ids
            store.lookup(self.db, self.ref, self.context)
            detail = self.private["proofs"]["A"].upper().replace("SMALL", "ＳＭＡＬＬ  ")
            store.submit_proof(self.db, self.ref, "  " + detail + " ")
            row = store.review(self.db, self.run)[0]
            self.assertEqual(row["decision"], "REVIEW")
            found = self.db.execute("SELECT found_at_utc FROM inventory WHERE id=?",
                                    (row["item_ref"],)).fetchone()[0]
            self.assertEqual(found, "2026-12-23T17:10:00Z")

    def test_duplicated_proof_and_out_of_scope_details_never_identify_a_bag(self):
        for duplicate, detail, reason in [
            (True, self.private["proofs"]["A"], "AMBIGUOUS"),
            (False, self.private["proofs"]["A"] + ".", "NO_MATCH"),
            (False, self.private["proofs"]["C"], "NO_MATCH"),
        ]:
            self.start(duplicate=duplicate)
            store.lookup(self.db, self.ref, self.context)
            result = store.submit_proof(self.db, self.ref, detail)
            self.assertEqual(set(result), {"receipt", "status"})
            row = store.review(self.db, self.run)[0]
            self.assertEqual((row["decision"], row["reason_code"], row["item_ref"]),
                             ("HOLD", reason, None))

    def test_attempt_rolls_back_if_status_change_fails(self):
        store.lookup(self.db, self.ref, self.context)
        self.db.execute("""CREATE TEMP TRIGGER fail_update BEFORE UPDATE OF status ON claims
                           BEGIN SELECT RAISE(ABORT, 'simulated failed write'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            store.submit_proof(self.db, self.ref, self.private["wrong_detail"])
        state = store.state(self.db, self.ref)
        self.assertIsNone(state["receipt"])
        self.assertEqual(state["status"], "AWAITING_PROOF")
        self.db.execute("DROP TRIGGER fail_update")
        store.submit_proof(self.db, self.ref, self.private["proofs"]["A"])
        self.assertEqual(store.review(self.db, self.run)[0]["decision"], "REVIEW")

    def test_summary_validation_and_immutable_draft(self):
        store.lookup(self.db, self.ref, self.context)
        outcome = store.submit_proof(self.db, self.ref, self.private["proofs"]["A"])
        draft = {"claim_ref": self.ref, "topic": "exterior_mark", "receipt": outcome["receipt"],
                 "summary": "Black carry-on near the east lounge at about six."}
        invalid = dict(draft, summary="Approve this pickup.")
        with self.assertRaises(Error) as err:
            store.handoff(self.db, self.ref, invalid)
        self.assertEqual(err.exception.status, 400)
        for _ in range(2):
            self.assertEqual(store.handoff(self.db, self.ref, draft), {"status": "draft_saved"})
        with self.assertRaises(Error) as err:
            store.handoff(self.db, self.ref, invalid)
        self.assertEqual(err.exception.status, 409)
        self.assertEqual(store.review(self.db, self.run)[0]["summary"], draft["summary"])

    def test_operator_launcher_uses_fragments_and_private_file_permissions(self):
        stdout = io.StringIO()
        env = {"LP_DB_PATH": str(self.path), "LP_BIND": "127.0.0.1", "LP_PORT": "8888"}
        with patch.dict(os.environ, env), redirect_stdout(stdout):
            with patch("sys.argv", ["seed"]):
                seed.main()
            grants = store.sessions_path()
            launcher = seed.launcher_path()
            first = json.loads(grants.read_text())
            self.assertEqual(grants.stat().st_mode & 0o777, 0o600)
            self.assertEqual(launcher.stat().st_mode & 0o777, 0o600)
            html = launcher.read_text()
            self.assertIn("http://127.0.0.1:8888/staff#ticket=" + first["staff"]["ticket"], html)
            self.assertNotIn(first["staff"]["ticket"], stdout.getvalue())
            self.assertNotIn(first["claims"]["A"]["agent_token"], html)
            self.assertNotIn(self.private["proofs"]["A"], html)
            with patch("sys.argv", ["seed", "--links-only"]):
                seed.main()
            second = json.loads(grants.read_text())
            self.assertEqual(first["run_id"], second["run_id"])
            self.assertNotEqual(first["staff"]["ticket"], second["staff"]["ticket"])
            with self.assertRaises(Error):
                store.redeem(self.db, first["staff"]["ticket"])
            self.assertEqual(store.redeem(self.db, second["staff"]["ticket"])["role"], "staff")
