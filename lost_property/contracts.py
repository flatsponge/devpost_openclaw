"""Strict, closed request and model-response contracts for the fictional desk."""
import re
from datetime import datetime, timedelta

PROOF_QUESTIONS = (
    "What distinctive mark would staff notice on the outside of your bag?",
    "How could staff recognize the outside of your bag?",
)
CLARIFY_QUESTIONS = (
    "Where and roughly when did you lose your bag?",
    "Where did you lose your bag?",
    "Roughly when did you lose your bag?",
    "What kind of item did you lose?",
)
ACK = {"next": "received", "question": None}
FOLLOW_UP = {"next": "proof", "question": PROOF_QUESTIONS[0]}


class Error(Exception):
    def __init__(self, status, code="invalid_request"):
        self.status = status
        self.code = code
        super().__init__(code)


def require(condition):
    if not condition:
        raise Error(400)


def fields(body, *names):
    require(isinstance(body, dict) and body.keys() == set(names))


def text(value, limit):
    require(isinstance(value, str) and 0 < len(value) <= limit and value.strip())
    require(not re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff]", value))
    return value


def locale(value):
    require(value in ("en", "cs"))
    return value


def detail(value):
    return text(value, 120)


def instant(value):
    require(re.fullmatch(r"2026-12-23T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", text(value, 20)))
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        raise Error(400) from None


def lookup(data):
    fields(data, "claim_ref", "kind", "zone", "from_utc", "to_utc", "topic")
    text(data["claim_ref"], 100)
    require(data["kind"] == "carry_on" and data["topic"] == "exterior_mark")
    require(data["zone"] in ("east_lounge", "west_desk"))
    require(timedelta(0) < instant(data["to_utc"]) - instant(data["from_utc"]) <= timedelta(hours=4))
    return data


def handoff(data):
    fields(data, "claim_ref", "receipt", "summary", "topic")
    text(data["claim_ref"], 100)
    text(data["receipt"], 100)
    require(data["topic"] == "exterior_mark")
    text(data["summary"], 500)
    return data


def public_summary(value):
    # Public vocabulary only. A model cannot put free-form instructions, IDs,
    # recommendations or arbitrary identifying marks into the staff summary.
    summary = text(value, 500).lower()
    allowed = set(("a at an and about after around bag black cabin carry carryon desk east "
                   "from i in it just left lost lounge near on pm report reported six shortly "
                   "suitcase the think to today was west between by evening dark shortly "
                   "last seen item local time cet approximately").split())
    require(re.fullmatch(r"[a-z0-9 .,:\-]+", summary))
    words = re.findall(r"[a-z]+|[0-9]+", summary)
    require(words and all(w in allowed or (w.isdigit() and len(w) <= 2) for w in words))
    return value


def response(data):
    if (isinstance(data, dict) and data.keys() == {"next", "question"} and
            (data == ACK or
             (data["next"] == "proof" and data["question"] in PROOF_QUESTIONS) or
             (data["next"] == "clarify" and data["question"] in CLARIFY_QUESTIONS))):
        return data
    raise Error(503, "agent_unavailable")
