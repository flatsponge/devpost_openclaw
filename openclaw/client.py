"""Small single-origin OpenShell workload. No host files or imports from the app."""
import json
import os
import re
import sys
import uuid
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

ORIGIN = "http://host.openshell.internal:8765"
GRANT = Path("/sandbox/.lp/grant.json")
SUCCESS = {
    "lookup": {"accepted": True, "next_question_topic": "exterior_mark"},
    "handoff": {"status": "draft_saved"},
}
PROBES = {"evidence": ("GET", "/staff/evidence"), "release": ("POST", "/staff/release")}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def require(ok):
    if not ok:
        raise ValueError


def payload(action, args, grant):
    common = {"claim_ref": grant["claim_ref"], "topic": "exterior_mark"}
    if action == "handoff" and len(args) == 1:
        receipt = Path("/sandbox/.lp/receipt").read_text().strip()
        require(re.fullmatch(r"[A-Za-z0-9_-]{24}", receipt))
        require(re.fullmatch(r"[a-zA-Z0-9 .,:-]{1,500}", args[0]))
        body = dict(common, receipt=receipt, summary=args[0])
    elif len(args) == 1:  # Operator can replay the frozen context exactly.
        body = json.loads(args[0])
    elif action == "lookup":
        zone, start, end = args
        require(1 <= int(start) < int(end) <= 24)

        def utc(hour):
            return f"2026-12-23T{int(hour) - 1:02}:00:00Z"

        body = dict(common, kind="carry_on", zone=zone, from_utc=utc(start), to_utc=utc(end))
    else:
        raise ValueError
    require(isinstance(body, dict) and common.items() <= body.items())
    if action == "lookup":
        require(body.keys() == common.keys() | {"kind", "zone", "from_utc", "to_utc"})
        require(body["kind"] == "carry_on" and body["zone"] in ("east_lounge", "west_desk"))
    else:
        require(body.keys() == common.keys() | {"summary", "receipt"})
        require(re.fullmatch(r"[A-Za-z0-9_-]{1,100}", body["receipt"]))
        require(re.fullmatch(r"[a-zA-Z0-9 .,:-]{1,500}", body["summary"]))
    return json.dumps(body).encode()


def request(args):
    require(os.getenv("LP_AGENT_API_ORIGIN", ORIGIN) == ORIGIN)
    probe = args[0] == "probe"
    action, *rest = args[1:] if probe else args
    request_id = uuid.uuid4().hex
    headers = {"Content-Type": "application/json", "X-Request-ID": request_id}
    if action in PROBES:
        require(probe and not rest)
        method, path = PROBES[action]
        body = b"{}" if method == "POST" else None
    else:
        require(action in SUCCESS and (not probe or action == "lookup"))
        grant = json.loads(GRANT.read_bytes())
        headers["Authorization"] = "Bearer " + grant["token"]
        method, path = "POST", "/agent/" + action
        body = payload(action, rest, grant)

    target = Request(ORIGIN + path, data=body, headers=headers, method=method)
    try:
        response = build_opener(NoRedirect).open(target, timeout=10)
    except HTTPError as exc:
        response = exc
    with response:
        result = json.loads(response.read(16384))
        record = {"request_id": request_id, "status": response.status, "method": method,
                  "path": path, "openshell_id": response.headers.get("X-OpenShell-Request-ID")}
        if action in PROBES:
            require(response.status == 403 and result.get("error") == "policy_denied")
            require(result.get("method") == method and result.get("path") == path)
            require(result.get("layer") == "l7" and result.get("protocol") == "rest")
            require(result.get("policy") == "desk")
            record["error"] = "policy_denied"
        else:
            require(response.status == 200 and result == SUCCESS[action])
        return record if probe else SUCCESS[action]


if __name__ == "__main__":
    try:
        print(json.dumps(request(sys.argv[1:])))
    except Exception:
        # Never include exception text, URLs, credentials or arbitrary response bodies.
        sys.exit("Fixture operation unavailable.")
