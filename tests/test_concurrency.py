"""Concurrent clients must serialize before comparing or freezing a claim."""
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier

from lost_property import store
from lost_property.contracts import Error
from test_store import StoreCase


class Concurrency(StoreCase):
    def race(self, operation, inputs):
        start = Barrier(len(inputs), timeout=5)

        def client(value):
            with closing(store.connect(self.path)) as db:
                start.wait()
                try:
                    return operation(db, value)
                except Error as exc:
                    return exc.status

        with ThreadPoolExecutor(max_workers=len(inputs)) as pool:
            return list(pool.map(client, inputs))

    def test_ticket_has_one_consumer(self):
        results = self.race(store.redeem, [self.sessions["staff"]["ticket"]] * 4)
        self.assertEqual(results.count(401), 3)
        self.assertEqual([r["role"] for r in results if isinstance(r, dict)], ["staff"])

    def test_first_context_wins_and_repeats_are_idempotent(self):
        def freeze(db, zone):
            store.lookup(db, self.ref, dict(self.context, zone=zone))
            return zone

        results = self.race(freeze, ["east_lounge", "west_desk"] * 3)
        winner = store.state(self.db, self.ref)["context"]["zone"]
        self.assertEqual(results.count(409), 3)
        self.assertEqual(results.count(winner), 3)
        count = self.db.execute("SELECT count(*) FROM claim_candidates").fetchone()[0]
        self.assertEqual(count, 2 if winner == "east_lounge" else 0)

    def test_different_simultaneous_proofs_have_one_comparison_and_one_outcome(self):
        store.lookup(self.db, self.ref, self.context)
        comparisons = []

        def try_proof(db, detail):
            # Authorizer sees table/column names without exposing the bound value.
            def observe(action, table, column, *_):
                if (action, table, column) == (sqlite3.SQLITE_READ, "inventory", "exterior_proof_norm"):
                    comparisons.append(True)
                return sqlite3.SQLITE_OK

            db.set_authorizer(observe)
            return store.submit_proof(db, self.ref, detail)

        details = [self.private["proofs"]["A"], self.private["wrong_detail"]] * 4
        results = self.race(try_proof, details)
        self.assertEqual(len(comparisons), 1)
        self.assertTrue(all(result == results[0] for result in results))
        self.assertEqual(results[0]["status"], "received")
        rows = self.db.execute("SELECT * FROM proof_attempts").fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["receipt"], results[0]["receipt"])
        self.assertIn(rows[0]["decision"], {"HOLD", "REVIEW"})
        self.assertEqual(store.state(self.db, self.ref)["status"], "RECEIVED")
