"""Provision private links for the operator. Never serve the launcher over HTTP."""

import argparse
import ipaddress
import json
import os
import sqlite3
import tempfile
from contextlib import closing
from html import escape
from pathlib import Path

from . import store
from .contracts import Error


def launcher_path(path=None):
    path = Path(path or store.db_path())
    return path.with_suffix(".html" if path == Path(".local/desk.sqlite3") else ".launcher.html")


def _refresh(path):
    with closing(store.connect(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        # Rotate only unredeemed launcher tickets. Existing browser sessions remain valid.
        db.execute("""DELETE FROM grants WHERE ticket IS NOT NULL AND
                      (role='staff' OR claim_id IN (
                          SELECT id FROM claims WHERE label IN ('A','B','C')
                      ))""")
        claims = {}
        for label, ref in db.execute("SELECT label,id FROM claims WHERE label IN ('A','B','C')"):
            claims[label] = {"claim_ref": ref, "ticket": store.new_ticket(db, "claimant", ref),
                             "agent_token": store.agent_token(db, ref)}
        return {"run_id": store.run_id(db), "staff": {"ticket": store.new_ticket(db, "staff")},
                "claims": claims}


def _origin():
    host = os.getenv("LP_BIND", "127.0.0.1")
    if host != "localhost":
        ip = ipaddress.ip_address(host)
        if not ip.is_loopback or ip.version != 4:
            raise ValueError("Use IPv4 loopback.")
    port = int(os.getenv("LP_PORT", "8765"))
    if not 1 <= port <= 65535:
        raise ValueError("Invalid port.")
    return f"http://{host}:{port}"


def _launcher(sessions, origin):
    cases = json.loads((store.FIXTURES / "cases.json").read_text())
    links = []
    for label in "ABC":
        ticket = sessions["claims"][label]["ticket"]
        report = escape(cases[label]["report"])
        links.append(f'<a href="{origin}/#ticket={ticket}"><b>{label}</b>'
                     f'<span><strong>Claim {label}</strong>{report}</span><i>↗</i></a>')
    staff = sessions["staff"]["ticket"]
    return f"""<!doctype html>
<!-- Lost Property private launcher -->
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer"><base target="_blank">
<title>Operator links · The Lost Property Test</title>
<style>
* {{box-sizing:border-box}}
body {{margin:0 auto; max-width:44rem; padding:clamp(2rem,7vw,5rem) 1.25rem;
       background:#f7f5ef; color:#211f1a; font:16px/1.5 system-ui,sans-serif}}
small,b,i {{font:700 .8rem/1.5 ui-monospace,monospace; letter-spacing:.06em}}
small {{color:#ae3a02}}
h1 {{font-size:clamp(2rem,6vw,3rem); margin:.35em 0; line-height:1.04; letter-spacing:-.05em}}
nav {{margin:2rem 0; border-top:2px solid}}
a {{display:flex; align-items:center; gap:1rem; text-decoration:none; padding:1.25rem 0;
    border-bottom:1px solid #c9c6bf; color:inherit}}
a:hover,a:focus-visible {{color:#953202}}
a:focus-visible {{outline:3px solid #ed520a; outline-offset:3px}}
strong {{display:block}}
b {{background:#ff6324; width:2.2rem; line-height:2.2rem; flex:none; text-align:center; border-radius:50%}}
a:last-child b {{color:white; background:#211f1a}}
i {{margin-left:auto; font-size:1.3rem}}
footer {{font-size:.875rem; color:#544f47}}
</style>
<body>
<small>PRIVATE &nbsp;/&nbsp; DEMO OPERATOR</small>
<h1>The Lost Property Test</h1>
<p>Choose a fictional report to try. Finish one claim before opening the next in this browser.
The staff queue can stay open alongside a claim.</p>
<nav>
{chr(10).join(links)}
<a href="{origin}/staff#ticket={staff}"><b>S</b><span><strong>Staff queue</strong>Review the desk’s decisions</span><i>↗</i></a>
</nav>
<footer>These links work once. Each run lasts 24 hours. Keep this file private.
Run <code>python3 -m lost_property.seed --links-only</code> to refresh links within the same run.</footer>
</body></html>
"""


def _save(path, contents):
    # The temporary file starts with user-only permissions before any grants are written.
    f = tempfile.NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", delete=False)
    try:
        with f:
            f.write(contents)
        os.replace(f.name, path)
    finally:
        Path(f.name).unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--links-only", action="store_true", help="Keep cases and issue fresh links.")
    args = parser.parse_args()
    path = store.db_path()
    launcher = launcher_path(path)
    grants = store.sessions_path(path)
    try:
        origin = _origin()
        if launcher.exists() and not launcher.read_text().startswith(
                "<!doctype html>\n<!-- Lost Property private launcher -->"):
            parser.error("Refusing to overwrite an unrelated HTML file.")
        if grants.exists() and set(json.loads(grants.read_text())) != {"run_id", "staff", "claims"}:
            parser.error("Refusing to overwrite an unrelated JSON file.")
        sessions = _refresh(path) if args.links_only else store.reset(path)
        _save(grants, json.dumps(sessions, indent=2) + "\n")
        _save(launcher, _launcher(sessions, origin))
    except Error:
        parser.error("Run or claim expired. Run make seed for a new disposable desk.")
    except (OSError, sqlite3.Error, ValueError):
        parser.error("Check LP_DB_PATH, file ownership, LP_BIND and LP_PORT. Use make seed first.")
    print("Private operator links (open after starting the server):", launcher.absolute().as_uri())


if __name__ == "__main__":
    main()
