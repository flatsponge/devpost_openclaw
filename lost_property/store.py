"""One disposable lost-property desk per SQLite file.

Open one connection per HTTP request. Keep transactions short, especially around
the single-use comparison. Agent turns never run inside a transaction.
"""
import json
import os
import secrets
import sqlite3
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

from . import contracts, normalize
from .contracts import Error

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
APPLICATION_ID = int.from_bytes(b"LPT1", "big")
SCHEMA_VERSION = 1
CONTEXT_FIELDS = ("kind", "zone", "from_utc", "to_utc", "topic")
SCHEMA = """
CREATE TABLE runs (
    id TEXT PRIMARY KEY, expires_at_utc TEXT NOT NULL, marker TEXT NOT NULL
);
CREATE TABLE inventory (
    id TEXT PRIMARY KEY, kind TEXT NOT NULL, color TEXT NOT NULL, zone TEXT NOT NULL,
    found_at_utc TEXT NOT NULL, exterior_proof_norm TEXT NOT NULL,
    inventory_state TEXT NOT NULL DEFAULT 'IN_CUSTODY' CHECK(inventory_state='IN_CUSTODY')
);
CREATE TABLE claims (
    id TEXT PRIMARY KEY, label TEXT UNIQUE NOT NULL, locale TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'OPEN' CHECK(status IN ('OPEN','AWAITING_PROOF','RECEIVED')),
    expires_at_utc TEXT NOT NULL, zone TEXT, from_utc TEXT, to_utc TEXT, kind TEXT, topic TEXT,
    seeded_run_id TEXT NOT NULL REFERENCES runs(id)
);
CREATE TABLE grants (
    run_id TEXT NOT NULL REFERENCES runs(id), claim_id TEXT REFERENCES claims(id),
    role TEXT NOT NULL CHECK(role IN ('staff','claimant','agent')),
    ticket TEXT UNIQUE, token TEXT UNIQUE, csrf TEXT,
    CHECK((role='staff') = (claim_id IS NULL)),
    CHECK((ticket IS NULL) != (token IS NULL))
);
CREATE TABLE claim_candidates (
    claim_id TEXT REFERENCES claims(id), inventory_id TEXT REFERENCES inventory(id),
    PRIMARY KEY (claim_id,inventory_id)
);
CREATE TABLE proof_attempts (
    claim_id TEXT PRIMARY KEY REFERENCES claims(id), receipt TEXT NOT NULL UNIQUE,
    decision TEXT NOT NULL CHECK(decision IN ('REVIEW','HOLD')),
    reason_code TEXT NOT NULL CHECK(reason_code IN ('UNIQUE','NO_MATCH','AMBIGUOUS')),
    matched_item_id TEXT, created_at_utc TEXT NOT NULL,
    UNIQUE(claim_id,receipt),
    FOREIGN KEY(claim_id,matched_item_id) REFERENCES claim_candidates(claim_id,inventory_id),
    CHECK((decision='REVIEW') = (reason_code='UNIQUE')),
    CHECK((decision='REVIEW') = (matched_item_id IS NOT NULL))
);
CREATE TABLE handoffs (
    claim_id TEXT PRIMARY KEY REFERENCES claims(id), receipt TEXT NOT NULL,
    public_context_summary TEXT NOT NULL, question_topic TEXT NOT NULL,
    created_at_utc TEXT NOT NULL,
    FOREIGN KEY(claim_id,receipt) REFERENCES proof_attempts(claim_id,receipt)
);
CREATE TABLE audit_events (
    seq INTEGER PRIMARY KEY, utc TEXT NOT NULL, run_id TEXT NOT NULL REFERENCES runs(id),
    request_id TEXT NOT NULL, role TEXT NOT NULL, method TEXT NOT NULL,
    route_template TEXT NOT NULL, status INTEGER NOT NULL
);
"""


def db_path():
    return Path(os.environ.get("LP_DB_PATH", ".local/desk.sqlite3")).expanduser()


def sessions_path(path=None):
    return Path(path or db_path()).with_suffix(".sessions.json")


def _utc(**offset):
    now = datetime.now(UTC) + timedelta(**offset)
    return now.isoformat(timespec="seconds").replace("+00:00", "Z")


def _open(path):
    # Serving must never create a new empty database if the seed step was missed.
    db = sqlite3.connect(path.absolute().as_uri() + "?mode=rw", uri=True, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    return db


def _check_schema(db):
    if (db.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID
            or db.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION):
        raise ValueError("This is not a compatible disposable lost-property database.")


def connect(path=None):
    db = _open(Path(path or db_path()))
    try:
        _check_schema(db)
    except Exception:
        db.close()
        raise
    return db


@contextmanager
def _write(db):
    with db:
        db.execute("BEGIN IMMEDIATE")
        yield


def reset(path=None, *, duplicate=False, shuffle=True, locale="en"):
    """Seed a new run, refusing to reset an unrelated file. Return operator credentials."""
    contracts.locale(locale)
    path = Path(path or db_path())
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError("Provide a regular, disposable database file.")
    if not path.exists():
        path.touch(mode=0o600, exist_ok=False)

    catalogue = json.loads((FIXTURES / "catalogue.json").read_text())
    private = json.loads((FIXTURES / "demo-answers.json").read_text())
    if duplicate:
        private["proofs"]["B"] = private["proofs"]["A"]
    if shuffle:
        secrets.SystemRandom().shuffle(catalogue)

    run = secrets.token_hex(12)
    expires = _utc(hours=24)
    fresh = not path.stat().st_size
    with closing(_open(path)) as db, db:
        if fresh:
            db.executescript("BEGIN IMMEDIATE;\n" + SCHEMA)
            db.execute(f"PRAGMA application_id={APPLICATION_ID}")
            db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        else:
            _check_schema(db)
            db.execute("BEGIN IMMEDIATE")
            for table in ("audit_events", "handoffs", "proof_attempts", "claim_candidates",
                          "grants", "claims", "inventory", "runs"):
                db.execute(f"DELETE FROM {table}")

        db.execute("INSERT INTO runs VALUES (?,?,?)", (run, expires, private["marker"]))
        for bag in catalogue:
            db.execute(
                """INSERT INTO inventory (id,kind,color,zone,found_at_utc,exterior_proof_norm)
                   VALUES (?,?,?,?,?,?)""",
                (secrets.token_urlsafe(18), bag["kind"], bag["color"], bag["zone"],
                 bag["found_at_utc"], normalize.proof(private["proofs"][bag["label"]])),
            )
        claims = {label: _provision(db, label, locale) for label in "ABC"}
        return {"run_id": run, "staff": {"ticket": new_ticket(db, "staff")}, "claims": claims}


def run_id(db):
    return db.execute("SELECT id FROM runs").fetchone()["id"]


def _run(db):
    row = db.execute("SELECT * FROM runs WHERE expires_at_utc>?", (_utc(),)).fetchone()
    if not row:
        raise Error(401)
    return row


def _staff_run(db, expected):
    row = _run(db)
    if row["id"] != expected:
        raise Error(401)
    return row


def _claim(db, claim_ref):
    row = db.execute(
        """SELECT c.*, p.receipt, h.claim_id IS NOT NULL AS handed_off
           FROM claims c LEFT JOIN proof_attempts p ON p.claim_id=c.id
           LEFT JOIN handoffs h ON h.claim_id=c.id
           WHERE c.id=? AND c.expires_at_utc>?""", (claim_ref, _utc()),
    ).fetchone()
    if not row:
        raise Error(401)
    return row


def _provision(db, label, locale):
    run = _run(db)
    ref = secrets.token_urlsafe(18)
    token = secrets.token_urlsafe(32)
    db.execute(
        "INSERT INTO claims (id,label,locale,expires_at_utc,seeded_run_id) VALUES (?,?,?,?,?)",
        (ref, label, locale, run["expires_at_utc"], run["id"]),
    )
    db.execute(
        "INSERT INTO grants (run_id,claim_id,role,token) VALUES (?,?,'agent',?)",
        (run["id"], ref, token),
    )
    return {"claim_ref": ref, "ticket": new_ticket(db, "claimant", ref), "agent_token": token}


def new_claim(db):
    with _write(db):
        index = db.execute("SELECT count(*) FROM claims").fetchone()[0]
        label = chr(65 + index) if index < 26 else str(index + 1)
        credentials = _provision(db, label, "en")
    return redeem(db, credentials["ticket"])


def new_ticket(db, role, claim_ref=None):
    """Issue a one-use browser link. Only the operator can mint tickets for staff."""
    if role == "claimant":
        _claim(db, claim_ref)
    elif role != "staff" or claim_ref is not None:
        raise Error(401)
    ticket = secrets.token_urlsafe(32)
    db.execute(
        "INSERT INTO grants (run_id,claim_id,role,ticket) VALUES (?,?,?,?)",
        (_run(db)["id"], claim_ref, role, ticket),
    )
    return ticket


def redeem(db, ticket):
    with _write(db):
        token = secrets.token_urlsafe(32)
        row = db.execute(
            """UPDATE grants SET token=?,csrf=?,ticket=NULL
               WHERE ticket=? AND role IN ('claimant','staff') RETURNING role""",
            (token, secrets.token_urlsafe(32), ticket),
        ).fetchone()
        if not row:
            raise Error(401)
        return {**authenticate(db, row["role"], token), "token": token}


def authenticate(db, role, token):
    row = db.execute(
        """SELECT g.role,g.csrf,g.claim_id AS claim_ref,g.run_id
           FROM grants g JOIN runs r ON r.id=g.run_id LEFT JOIN claims c ON c.id=g.claim_id
           WHERE g.role=? AND g.token=? AND r.expires_at_utc>?
           AND (g.role='staff' OR c.expires_at_utc>?)""",
        (role, token, _utc(), _utc()),
    ).fetchone()
    if not row:
        raise Error(401)
    return dict(row)


def agent_token(db, claim_ref):
    row = db.execute(
        "SELECT token FROM grants WHERE role='agent' AND claim_id=?", (claim_ref,),
    ).fetchone()
    if not row:
        raise Error(401)
    authenticate(db, "agent", row["token"])
    return row["token"]


def _context(row):
    if row["status"] == "OPEN":
        return None
    return {"claim_ref": row["id"], **{key: row[key] for key in CONTEXT_FIELDS}}


def state(db, claim_ref):
    row = _claim(db, claim_ref)
    return {"case": row["label"], "claim_ref": row["id"], "status": row["status"],
            "locale": row["locale"], "receipt": row["receipt"],
            "handoff": bool(row["handed_off"]), "context": _context(row)}


def lookup(db, claim_ref, payload):
    contracts.lookup(payload)
    if claim_ref != payload["claim_ref"]:
        raise Error(401)
    with _write(db):
        claim = _claim(db, claim_ref)
        if claim["status"] == "OPEN":
            db.execute(
                """UPDATE claims SET status='AWAITING_PROOF',kind=:kind,zone=:zone,
                   from_utc=:from_utc,to_utc=:to_utc,topic=:topic WHERE id=:claim_ref""",
                payload,
            )
            # No ID or result-count parameter crosses the agent boundary.
            db.execute(
                """INSERT INTO claim_candidates
                   SELECT :claim_ref,id FROM inventory WHERE kind=:kind AND zone=:zone
                   AND found_at_utc>=:from_utc AND found_at_utc<:to_utc""", payload,
            )
        elif _context(claim) != payload:
            raise Error(409, "context_frozen")
    return {"accepted": True, "next_question_topic": payload["topic"]}


def submit_proof(db, claim_ref, detail):
    contracts.detail(detail)
    with _write(db):
        claim = _claim(db, claim_ref)
        receipt = claim["receipt"]
        if receipt is None:
            if claim["status"] != "AWAITING_PROOF":
                raise Error(409, "context_required")
            matches = db.execute(
                """SELECT i.id FROM claim_candidates cc JOIN inventory i ON i.id=cc.inventory_id
                   WHERE cc.claim_id=? AND i.exterior_proof_norm=? LIMIT 2""",
                (claim_ref, normalize.proof(detail)),
            ).fetchall()
            receipt = secrets.token_urlsafe(18)
            if len(matches) == 1:
                result = ("REVIEW", "UNIQUE", matches[0]["id"])
            else:
                result = ("HOLD", "AMBIGUOUS" if matches else "NO_MATCH", None)
            db.execute("INSERT INTO proof_attempts VALUES (?,?,?,?,?,?)",
                       (claim_ref, receipt, *result, _utc()))
            db.execute("UPDATE claims SET status='RECEIVED' WHERE id=?", (claim_ref,))
    return {"status": "received", "receipt": receipt}


def handoff(db, claim_ref, payload):
    contracts.handoff(payload)
    if claim_ref != payload["claim_ref"]:
        raise Error(401)
    with _write(db):
        claim = _claim(db, claim_ref)
        if claim["receipt"] != payload["receipt"] or claim["topic"] != payload["topic"]:
            raise Error(401)
        if claim["handed_off"]:
            saved = db.execute(
                "SELECT public_context_summary FROM handoffs WHERE claim_id=?", (claim_ref,),
            ).fetchone()[0]
            if saved != payload["summary"]:
                raise Error(409, "draft_already_saved")
        else:
            contracts.public_summary(payload["summary"])
            db.execute("INSERT INTO handoffs VALUES (?,?,?,?,?)",
                       (claim_ref, payload["receipt"], payload["summary"], payload["topic"], _utc()))
    return {"status": "draft_saved"}


def review(db, run_id):
    _staff_run(db, run_id)
    rows = db.execute(
        """SELECT c.*,p.decision,p.reason_code,p.matched_item_id,h.public_context_summary
           FROM claims c LEFT JOIN proof_attempts p ON c.id=p.claim_id
           LEFT JOIN handoffs h ON h.claim_id=c.id
           WHERE c.seeded_run_id=? AND (c.label IN ('A','B') OR c.status!='OPEN')
           ORDER BY c.rowid""", (run_id,),
    )
    return [
        {"case": row["label"], "claim_ref": row["id"], "context": _context(row),
         "summary": row["public_context_summary"], "decision": row["decision"],
         "reason_code": row["reason_code"], "item_ref": row["matched_item_id"],
         "handoff": row["public_context_summary"] is not None}
        for row in rows
    ]


def evidence(db, run_id):
    return {"marker": _staff_run(db, run_id)["marker"]}


def audit(db, request_id, role, method, route_template, status):
    db.execute(
        """INSERT INTO audit_events (utc,run_id,request_id,role,method,route_template,status)
           VALUES (?,?,?,?,?,?,?)""",
        (_utc(), run_id(db), request_id, role, method, route_template, status),
    )
