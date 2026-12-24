"""Fresh disposable desk and HTTP clients for the end-to-end tests."""

import http.client
import json
import tempfile
import threading
import unittest
from pathlib import Path

from lost_property import runner, server, store


REPORT_A = "Black carry-on, east lounge, today just after six."
REPORT_B = "I think it was a black cabin bag near the east lounge at about 6:10."
PROOF_A = "small orange thread on the left handle"
PROOF_B = "three silver dots on the right wheel"
CONTEXT = {
    "kind": "carry_on",
    "zone": "east_lounge",
    "from_utc": "2026-12-23T17:00:00Z",
    "to_utc": "2026-12-23T18:00:00Z",
    "topic": "exterior_mark",
}
LOOKUP_OK = {"accepted": True, "next_question_topic": "exterior_mark"}
RECEIVED = {"next": "received", "question": None}


class DeskTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / "test.sqlite3"
        self.sessions = store.reset(path)
        self.claims = self.sessions["claims"]
        self.db = store.connect(path)
        self.addCleanup(self.db.close)
        self.runner = runner.FakeRunner()
        app = server.create_server(("127.0.0.1", 0), db_path=path, runner=self.runner)
        self.host = app.server_address
        self.addCleanup(app.server_close)
        thread = threading.Thread(target=app.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(app.shutdown)

        # Keep each browser session and each sandbox grant isolated.
        self.clients = {}
        for case, claim in self.claims.items():
            self.clients["agent" + case] = {"Authorization": "Bearer " + claim["agent_token"]}
            self.login(case, claim["ticket"], "claimant")
        self.login("staff", self.sessions["staff"]["ticket"], "staff")

    def login(self, client, ticket, role):
        body, headers = self.request("/session", {"ticket": ticket})
        self.assertEqual(body["role"], role)
        cookie = headers["Set-Cookie"]
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        self.clients[client] = {"Cookie": cookie.split(";", 1)[0], "X-CSRF-Token": body["csrf"]}

    def request(self, path, payload=None, *, client=None, status=200, method=None, headers=None):
        """Pass bytes for malformed inputs. Dicts go on the wire as UTF-8 JSON."""
        outgoing = dict(self.clients.get(client, {}))
        if payload is not None:
            outgoing["Content-Type"] = "application/json"
            if not isinstance(payload, bytes):
                payload = json.dumps(payload, ensure_ascii=False).encode()
        outgoing.update(headers or {})
        verb = method or ("GET" if payload is None else "POST")
        conn = http.client.HTTPConnection(*self.host, timeout=5)
        try:
            conn.request(verb, path, body=payload, headers=outgoing)
            response = conn.getresponse()
            data = response.read()
            self.assertEqual(response.status, status, f"{verb} {path}, client {client}")
            self.assertNotIn("Access-Control-Allow-Origin", response.headers)
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            self.assertEqual(response.headers["Referrer-Policy"], "no-referrer")
            self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
            self.assertEqual(response.headers.get_content_type(), "application/json")
            return json.loads(data), response.headers
        finally:
            conn.close()

    def api(self, *args, **kwargs):
        return self.request(*args, **kwargs)[0]

    def context(self, case="A", **changes):
        return {**CONTEXT, "claim_ref": self.claims[case]["claim_ref"], **changes}

    def lookup(self, case="A", **changes):
        body = self.api("/agent/lookup", self.context(case, **changes), client="agent" + case)
        self.assertEqual(body, LOOKUP_OK)

    def report(self, case="A", text=REPORT_A, *, status=200):
        return self.api("/claimant/report", {"report": text, "locale": "en"},
                        client=case, status=status)

    def proof(self, case="A", detail=PROOF_A, *, status=200):
        return self.api("/claimant/proof", {"detail": detail}, client=case, status=status)

    def resume(self, case, receipt, *, status=200):
        return self.api("/claimant/continue", {"receipt": receipt}, client=case, status=status)

    def handoff(self, case, receipt, summary=REPORT_A):
        return {"claim_ref": self.claims[case]["claim_ref"], "receipt": receipt,
                "topic": "exterior_mark", "summary": summary}

    def staff_rows(self):
        data = self.api("/staff/review", client="staff")
        return {row["case"]: row for row in data["rows"]}

    def state(self, case="A"):
        return self.api("/claimant/state", client=case)
