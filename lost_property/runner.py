"""Public-only runner adapters. Neither adapter is passed verifier data."""
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from datetime import datetime, timezone, timedelta

from . import contracts


class FakeRunner:
    """Small, explicit offline demonstration of the two allowed tools."""
    name = "fake"

    def __init__(self):
        self.summaries = {}

    def turn(self, session, message, call):
        ref = message["claim_ref"]
        if "receipt" in message:
            call("/agent/handoff", {
                **message, "topic": "exterior_mark",
                "summary": self.summaries.get(session, "Carry-on reported."),
            })
            return contracts.ACK
        report = message["report"].casefold()
        east = bool(re.search(r"east\s+lounge|východní", report))
        west = bool(re.search(r"west\s+desk", report))
        item = bool(re.search(r"carry[ -]?on|case|bag|luggage|kufr", report))
        time = re.search(r"\b([01]?\d|2[0-3])(?::[0-5]\d)?\s*(am|pm)?\b", report)
        hour = int(time[1]) if time else 18 if re.search(r"\bsix\b|šesté", report) else None
        if time and hour <= 12:
            if time[2] == "am":
                hour %= 12
            elif time[2] == "pm" or hour == 6:
                hour = hour % 12 + 12
        if re.search(r"yesterday|tomorrow|last week|\bor\b", report) or hour == 0:
            hour = None
        if not item or east == west or hour is None:
            index = 3 if not item else 0 if east == west and hour is None else 1 if east == west else 2
            return {"next": "clarify", "question": contracts.CLARIFY_QUESTIONS[index]}
        zone = "east_lounge" if east else "west_desk"
        start = datetime(2026, 12, 23, hour - 1, tzinfo=timezone.utc)
        call("/agent/lookup", {
            "claim_ref": ref, "kind": "carry_on", "zone": zone, "topic": "exterior_mark",
            "from_utc": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "to_utc": (start + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        })
        color = "Black " if "black" in report or "černý" in report else ""
        self.summaries[session] = f"{color}carry-on near the {zone.replace('_', ' ')} around {hour}:00 CET."
        return contracts.FOLLOW_UP


def _check(ok):
    if not ok:
        raise contracts.Error(503, "agent_unavailable")


INTAKE_TASK = """This turn is ONLY public intake. Read the report below. If you have the zone and time, use exec ONCE to run python3 client.py lookup ZONE START END (substitute the right zone and integer LOCAL hours on the 24-hour clock, e.g. 18 19 for 6 pm. The client handles time zone conversion). If time or zone is missing, respond with the clarification JSON from AGENTS.md.
After the lookup returns accepted immediately stop calling tools and output only this JSON:
{"next":"proof","question":"What distinctive mark would staff notice on the outside of your bag?"}
No other command is permitted in this turn. Here is the public report:
"""
RECEIPT_TASK = """This is ONLY the receipt turn. Choose a brief public summary of the earlier report. Use exec ONCE to run python3 client.py handoff 'SUMMARY' with the summary in single quotes. The client attaches the receipt automatically. Never type the receipt into exec. Once you get draft_saved, immediately stop calling tools and return only:
{"next":"received","question":null}
Here is the receipt:
"""


class LiveRunner:
    """OpenClaw gateway with one remote OpenShell workspace per claim."""

    name = "live"

    def __init__(self):
        self.agent = os.getenv("LP_OPENCLAW_AGENT", "lostdesk")
        self.origin = os.getenv("LP_AGENT_API_ORIGIN", "http://host.openshell.internal:8765")
        _check(self.origin == "http://host.openshell.internal:8765")
        _check(self.agent == "lostdesk")
        self.sandboxes = {}
        self.turns = []
        self.stage = "setup"

    @staticmethod
    def execute(args, *, data=None, timeout=60):
        try:
            from scripts.setup_agent import runtime_env
            env = runtime_env()
            env.pop("OPENAI_API_KEY", None)
            result = subprocess.run(args, input=data, capture_output=True, check=True, timeout=timeout, env=env)
            return result.stdout.decode("utf-8")
        except subprocess.TimeoutExpired:
            raise TimeoutError from None
        except (OSError, UnicodeError, subprocess.SubprocessError):
            raise contracts.Error(503, "agent_unavailable") from None

    def _invoke(self, session, message):
        self.stage = "gateway"
        with tempfile.TemporaryDirectory(prefix="desk-") as directory:
            path = Path(directory) / "message.txt"
            path.write_text(message, encoding="utf-8")
            output = self.execute([
                "openclaw", "agent", "--agent", self.agent, "--session-key", session,
                "--message-file", str(path), "--json", "--timeout", "180",
            ], timeout=210)
        self.stage = "gateway response"
        try:
            data = json.loads(output)
            _check(data["status"] == "ok" and data["runId"])
            result = data["result"]
            meta = result["meta"]
            agent = meta["agentMeta"]
            _check(agent["agentHarnessId"] == "openclaw")
            sandbox = meta["systemPromptReport"]["sandbox"]
            _check(sandbox["mode"] == "all" and sandbox["sandboxed"] is True)
            text = result["payloads"][-1]["text"]
            _check(isinstance(text, str) and len(text) <= 500)
            _check(isinstance(meta.get("toolSummary", {}), dict))
            _check(isinstance(agent.get("model"), str) and agent["model"])
            return text.strip(), agent, meta.get("toolSummary", {})
        except (KeyError, IndexError, ValueError, TypeError):
            raise contracts.Error(503, "invalid_gateway_response") from None

    def prepare(self, session, ref, token):
        if session in self.sandboxes:
            return
        _check(re.fullmatch(r"lp-[a-f0-9]{24}", session))
        # Make OpenClaw provision its own sandbox before sending a claim. The
        # model never receives this operator-supplied grant in the task prompt.
        result, _, tools = self._invoke(
            session, "Use exec once to run /usr/local/bin/python3 -V. Reply only READY.")
        self.stage = "sandbox setup"
        _check(result == "READY" and tools.get("tools") == ["exec"])
        try:
            boxes = json.loads(self.execute(["openclaw", "sandbox", "list", "--json"]))["containers"]
            key = f"agent:{self.agent}:{session}"
            matches = [box["containerName"] for box in boxes if box["backendId"] == "openshell"
                       and box["running"] and box["imageMatch"]
                       and box["sessionKey"].split(":workspace:")[0] == key]
            _check(len(matches) == 1 and re.fullmatch(r"oc-[a-z0-9-]+", matches[0]))
            sandbox = matches[0]
        except (KeyError, TypeError, ValueError):
            raise contracts.Error(503, "invalid_sandbox") from None
        from scripts.check_policy import effective_policy
        self.stage = "policy"
        try:
            effective_policy(sandbox)
        except RuntimeError:
            raise contracts.Error(503, "sandbox_policy_unconfirmed") from None
        self.stage = "grant"
        self.execute([
            "openshell", "sandbox", "exec", "-n", sandbox, "--no-login-shell", "--",
            "/bin/sh", "-c", "umask 077 && mkdir -p /sandbox/.lp && cat > /sandbox/.lp/grant.json",
        ], data=json.dumps({"claim_ref": ref, "token": token}).encode())
        self.sandboxes[session] = sandbox

    def turn(self, session, message, call):
        _check(session in self.sandboxes)
        if "receipt" in message:
            self.stage = "receipt binding"
            self.execute([
                "openshell", "sandbox", "exec", "-n", self.sandboxes[session],
                "--no-login-shell", "--", "/bin/sh", "-c",
                "umask 077 && cat > /sandbox/.lp/receipt",
            ], data=message["receipt"].encode())
        task = RECEIPT_TASK if "receipt" in message else INTAKE_TASK
        text, agent, tools = self._invoke(session, task + json.dumps(message, ensure_ascii=False))
        self.stage = "structured reply"
        try:
            reply = contracts.response(json.loads(text))
        except ValueError:
            # A small local model may preface its clarification with prose.
            # Discard that output. Request one clean response, with no tool use.
            _check("report" in message and not tools.get("calls"))
            text, agent, tools = self._invoke(session,
                'Repeat your clarification as a single JSON object with no prose. '
                'Do not call tools. Use exactly this format: '
                '{"next":"clarify","question":"Where and roughly when did you lose your bag?"}')
            try:
                reply = contracts.response(json.loads(text))
            except ValueError:
                raise contracts.Error(503, "invalid_gateway_response") from None
            _check(reply["next"] == "clarify")
        self.stage = "tool confirmation"
        if reply["next"] != "clarify":
            _check(tools.get("tools") == ["exec"] and tools.get("calls") == 1
                   and not tools.get("failures"))
        else:
            _check(not tools.get("calls"))
        self.turns.append({"mode": "gateway", "session": session, "model": agent["model"], **reply})
        self.stage = "complete"
        return reply
