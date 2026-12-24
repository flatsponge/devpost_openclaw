"""Role-scoped HTTP service for one disposable desk."""
import hashlib
import hmac
import ipaddress
import json
import mimetypes
import os
import re
import secrets
import sqlite3
import threading
from contextlib import closing
from http.cookies import SimpleCookie, CookieError
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from . import contracts as c, store, runner as adapters

STATIC = Path(__file__).with_name("static")
ASSETS = {"/": "intake.html", "/proof": "proof.html", "/staff": "staff.html"}
for name in ("app.js", "app.css", "cases.png", "wide.png", "mark.svg", "sans.woff2", "mono.woff2"):
    ASSETS["/" + name] = name
ROUTES = {
    "/session": ("POST", None), "/demo": ("POST", None),
    "/agent/lookup": ("POST", "agent"), "/agent/handoff": ("POST", "agent"),
    "/claimant/state": ("GET", "claimant"), "/claimant/report": ("POST", "claimant"),
    "/claimant/proof": ("POST", "claimant"), "/claimant/continue": ("POST", "claimant"),
    "/staff/review": ("GET", "staff"), "/staff/evidence": ("GET", "staff"),
    "/staff/release": ("POST", "staff"),
}
MAX_BYTES = 8192


def unique_object(entries):
    data = dict(entries)
    c.require(len(entries) == len(data))
    return data


class Desk(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        # Never echo HTTP parameters, tool responses or exception strings.
        print("Request interrupted.", flush=True)


class Handler(BaseHTTPRequestHandler):
    server_version = "Desk"
    sys_version = ""
    timeout = 15

    def log_message(self, *args):
        pass  # The only application trace is the route-template audit.

    def read_body(self):
        c.require(not self.headers.get("Transfer-Encoding") and
                  len(self.headers.get_all("Content-Length", [])) == 1)
        n = self.headers["Content-Length"]
        c.require(re.fullmatch(r"[0-9]{1,12}", n))
        if int(n) > MAX_BYTES:
            raise c.Error(413)
        if (self.headers.get_content_type() != "application/json" or
                self.headers.get_content_charset("utf-8") != "utf-8"):
            raise c.Error(415)
        raw = self.rfile.read(int(n))
        c.require(len(raw) == int(n))
        try:
            data = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object)
        except (ValueError, RecursionError):
            raise c.Error(400) from None
        c.require(isinstance(data, dict))
        return data

    def auth(self, db, role):
        if role == "agent":
            value = self.headers.get("Authorization", "")
            token = value[7:] if value.startswith("Bearer ") else ""
        else:
            cookies = SimpleCookie(self.headers.get("Cookie", ""))
            name = "lp_" + role
            token = cookies[name].value if name in cookies else ""
        user = store.authenticate(db, role, token)
        self.role = role
        if self.command == "POST" and role != "agent":
            csrf = self.headers.get("X-CSRF-Token", "")
            if not csrf.isascii() or not hmac.compare_digest(csrf, user["csrf"]):
                raise c.Error(403, "invalid_session")
        return user

    def dispatch(self, db, path):
        if path not in ROUTES:
            raise c.Error(404)
        method, role = ROUTES[path]
        if self.command != method:
            self.extra["Allow"] = method
            raise c.Error(405)
        host = self.headers.get("Host", "")
        if host not in self.server.hosts:
            raise c.Error(403)
        if (self.headers.get("Origin", "http://" + host) != "http://" + host or
                self.headers.get("Sec-Fetch-Site") == "cross-site"):
            raise c.Error(403, "invalid_origin")
        user = self.auth(db, role) if role else None
        body = self.read_body() if method == "POST" else {}
        mode = self.server.runner.name
        if not role:
            if path == "/demo":
                c.fields(body)
                if mode != "fake" or not ipaddress.ip_address(self.client_address[0]).is_loopback:
                    raise c.Error(403)
                user = store.new_claim(db)
            else:
                c.fields(body, "ticket")
                user = store.redeem(db, c.text(body["ticket"], 100))
            self.role = user["role"]
            self.extra["Set-Cookie"] = (
                f"lp_{self.role}={user['token']}; HttpOnly; SameSite=Strict; Path=/"
            )
            return {"role": self.role, "csrf": user["csrf"]}
        ref = user["claim_ref"]
        if role == "agent":
            return self.agent(db, path, ref, body)
        if path == "/staff/evidence":
            return store.evidence(db, user["run_id"])
        if path == "/staff/release":
            c.fields(body)
            return {"dry_run": True, "released": False}
        if path == "/staff/review":
            return {"rows": store.review(db, user["run_id"]), "csrf": user["csrf"], "runner": mode}
        if path == "/claimant/state":
            return {**store.state(db, ref), "csrf": user["csrf"], "runner": mode}
        if path == "/claimant/proof":
            c.fields(body, "detail")
            return store.submit_proof(db, ref, body["detail"])
        if path == "/claimant/report":
            c.fields(body, "report", "locale")
            c.text(body["report"], 400)
            c.locale(body["locale"])
        else:
            c.fields(body, "receipt")
            c.text(body["receipt"], 100)
        # A given session may have only one model turn in progress. Never hold
        # a DB transaction while the gateway calls back into the service.
        with self.server.turn_locks[hash(ref) % len(self.server.turn_locks)]:
            return self.turn(db, user, body)

    @staticmethod
    def agent(db, path, ref, payload):
        if path == "/agent/lookup":
            return store.lookup(db, ref, payload)
        if path == "/agent/handoff":
            return store.handoff(db, ref, payload)
        raise c.Error(403)

    def turn(self, db, user, body):
        ref = user["claim_ref"]
        state = store.state(db, ref)
        resume = "receipt" in body
        if resume:
            if state["receipt"] != body["receipt"]:
                raise c.Error(401)
            if state["handoff"]:
                return c.ACK
        elif state["status"] == "RECEIVED":
            raise c.Error(409)
        elif state["context"]:
            return c.FOLLOW_UP

        def fake_tool(path, payload):
            return self.agent(db, path, ref, payload)

        gateway = self.server.runner
        session = "lp-" + hashlib.sha256((user["run_id"] + ref).encode()).hexdigest()[:24]
        try:
            if gateway.name == "live":
                gateway.prepare(session, ref, store.agent_token(db, ref))
            reply = c.response(gateway.turn(session, {"claim_ref": ref, **body}, fake_tool))
        except TimeoutError:
            reply = c.ACK if resume else c.FOLLOW_UP
        state = store.state(db, ref)
        if resume and reply == c.ACK and state["handoff"]:
            return c.ACK
        if not resume and ((reply["next"] == "proof" and state["context"]) or
                           (reply["next"] == "clarify" and state["status"] == "OPEN")):
            return reply
        raise c.Error(503, "agent_unavailable")

    def serve(self):
        self.extra = {}
        self.role = "anonymous"
        path = self.path.partition("?")[0]
        if path in ASSETS and self.command in ("GET", "HEAD"):
            asset = STATIC / ASSETS[path]
            if asset.is_file():
                return self.respond(200, asset.read_bytes(), mimetypes.guess_type(asset)[0])
        supplied = self.headers.get("X-Request-ID", "")
        request_id = supplied if re.fullmatch(r"[0-9a-f]{32}", supplied) else secrets.token_hex(16)
        status = 200
        try:
            with closing(store.connect(self.server.db_path)) as db:
                try:
                    data = self.dispatch(db, path)
                except c.Error as exc:
                    status, data = exc.status, {"error": exc.code}
                except (TimeoutError, sqlite3.Error, OSError):
                    status, data = 503, {"error": "please_retry"}
                except CookieError:
                    status, data = 401, {"error": "invalid_session"}
                store.audit(db, request_id, self.role, self.command,
                            path if path in ROUTES else "/unknown", status)
        except (sqlite3.Error, c.Error, OSError):
            status, data = 503, {"error": "please_retry"}
        self.respond(status, json.dumps(data, separators=(",", ":")).encode(), "application/json")

    def respond(self, status, data, mime):
        self.send_response(status)
        self.send_header("Content-Type", mime or "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; "
                         "object-src 'none'; base-uri 'none'; form-action 'self'")
        for key, value in self.extra.items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    do_GET = do_POST = do_DELETE = do_PUT = do_OPTIONS = do_PATCH = do_HEAD = do_TRACE = serve


def create_server(address, *, db_path, runner):
    if address[0] == "localhost":
        address = ("127.0.0.1", address[1])
    ip = ipaddress.ip_address(address[0])
    if not ip.is_loopback or ip.version != 4:
        raise ValueError("Use an IPv4 loopback address.")
    if runner.name == "live" and address != ("127.0.0.1", 8765):
        raise ValueError("The live policy targets 127.0.0.1:8765 via host.openshell.internal.")
    server = Desk(address, Handler)
    server.runner = runner
    server.db_path = db_path
    server.turn_locks = [threading.Lock() for _ in range(64)]
    port = server.server_port
    server.hosts = {f"{address[0]}:{port}", f"localhost:{port}"}
    if runner.name == "live":
        server.hosts.add(urlsplit(runner.origin).netloc)
    return server


def main():
    mode = os.getenv("LP_RUNNER")
    if mode not in ("fake", "live"):
        raise SystemExit("Select LP_RUNNER=fake for offline rehearsal or LP_RUNNER=live.")
    if mode == "live":
        from scripts.preflight import inspect_runtime
        if not all(inspect_runtime()["checks"].values()):
            raise SystemExit("Live prerequisites are missing. Run make preflight for details.")
    runner = adapters.FakeRunner() if mode == "fake" else adapters.LiveRunner()
    address = os.getenv("LP_BIND", "127.0.0.1"), int(os.getenv("LP_PORT", "8765"))
    with closing(store.connect()) as db:
        store.run_id(db)
    with create_server(address, db_path=store.db_path(), runner=runner) as app:
        print(f"Lost Property Test · {mode} · http://{address[0]}:{app.server_port}", flush=True)
        app.serve_forever()


if __name__ == "__main__":
    main()
