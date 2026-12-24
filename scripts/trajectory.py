"""Join only the two recorded agent sessions to their OpenShell allow events.

Temporary exports contain prompts and receipts. Keep the directory private,
avoid printing subprocess output and copy only validated, public fields.
"""
import json
import re
import shlex
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path

from scripts.check_policy import parse_decision
from scripts.setup_agent import runtime_env

RESULTS = {
    "lookup": {"accepted": True, "next_question_topic": "exterior_mark"},
    "handoff": {"status": "draft_saved"},
}


def _require(ok):
    if not ok:
        raise RuntimeError("The gateway trajectory could not be tied to the recorded requests.")


def _one(items):
    values = list(items)
    _require(len(values) == 1)
    return values[0]


def _read(*argv):
    env = runtime_env()
    env.pop("OPENAI_API_KEY", None)
    process = subprocess.run(argv, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                             check=True, timeout=60)
    return process.stdout.decode("utf-8")


def _export(key):
    with tempfile.TemporaryDirectory(prefix="desk-trajectory-") as directory:
        export = json.loads(_read("openclaw", "sessions", "export-trajectory", "--agent", "lostdesk",
                                  "--session-key", key, "--workspace", directory, "--json"))
        events = (Path(export["outputDir"]) / "events.jsonl").resolve()
        _require(events.is_relative_to(Path(directory).resolve()))
        with events.open(encoding="utf-8") as file:
            return [e for line in file if (e := json.loads(line))["source"] == "runtime"
                    and e["sessionKey"] == key and e["sessionId"] == export["sessionId"]
                    and e["type"] in ("tool.call", "tool.result", "model.completed", "session.ended")]


def _metadata(turn, sandbox, events, decisions):
    action = "lookup" if turn["next"] == "proof" else "handoff"
    call = _one(e for e in events if e["type"] == "tool.call" and e["data"]["name"] == "exec"
                and shlex.split(e["data"]["args"]["command"])[:3] == ["python3", "client.py", action])
    run = call["runId"]
    _require(re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", run))
    matching = [e for e in events if e["runId"] == run]
    _require(len(matching) == 4 and all(e["modelId"] == turn["model"] for e in matching))
    _require(_one(e for e in matching if e["type"] == "session.ended")["data"]["status"] == "success")
    completed = _one(e for e in matching if e["type"] == "model.completed")
    reply = json.loads(_one(completed["data"]["assistantTexts"]))
    _require(reply == {"next": turn["next"], "question": turn["question"]})

    result = _one(e for e in matching if e["type"] == "tool.result")
    data = result["data"]
    _require(data["name"] == "exec" and data["toolCallId"] == call["data"]["toolCallId"]
             and data["success"] is True)
    details = data["result"]["details"]
    _require(details["status"] == "completed" and details["exitCode"] == 0)
    content = _one(data["result"]["content"])
    _require(content["type"] == "text")
    payload = json.loads(content["text"])
    _require(payload == RESULTS[action] and payload.get("accepted", True) is True)

    # The scripted lookup in the second sandbox occurs after these exec windows.
    for event in (call, result):
        _require(re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z", event["ts"]))
    start, end = [round(datetime.fromisoformat(e["ts"]).timestamp() * 1000) for e in (call, result)]
    event = _one(d for d in decisions if d["path"] == "/agent/" + action
                 and d["method"] == "POST" and start <= d["timestamp_ms"] <= end)
    _require(event["decision"] == "allow")
    return {**turn, "sandbox": sandbox, "openclaw_run_id": run, "allow_line": event["line"],
            "exec": {"started_utc": call["ts"], "completed_utc": result["ts"], "result": payload}}


def enrich(bundle):
    """Return a new bundle. Missing, ambiguous or mismatched traces stop capture."""
    try:
        containers = json.loads(_read("openclaw", "sandbox", "list", "--json"))["containers"]
        turns = bundle["turns"]
        _require(len(turns) == 4 and len({t["session"] for t in turns}) == 2)
        enriched = []
        for session in dict.fromkeys(t["session"] for t in turns):
            _require(re.fullmatch(r"lp-[a-f0-9]{24}", session))
            key = "agent:lostdesk:" + session
            sandbox = _one(c["containerName"] for c in containers
                           if c["sessionKey"].split(":workspace:")[0] == key
                           and c["backendId"] == "openshell" and c["running"] and c["imageMatch"])
            _require(re.fullmatch(r"oc-[a-z0-9-]{1,60}", sandbox))
            events = _export(key)
            logs = _read("openshell", "--color", "never", "logs", "--source", "sandbox",
                         "--since", "1h", "-n", "1000", sandbox)
            decisions = [d for line in logs.splitlines() if (d := parse_decision(line))]
            enriched.extend(_metadata(t, sandbox, events, decisions) for t in turns if t["session"] == session)
        _require(enriched[-1]["sandbox"] == bundle["sandbox"])
        return {**bundle, "turns": enriched}
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError, subprocess.SubprocessError):
        raise RuntimeError("Gateway trajectory export or OpenShell event lookup failed.") from None
