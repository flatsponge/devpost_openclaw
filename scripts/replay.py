"""Build an offline, read-only view of the existing, verified demo capture."""
import json
from datetime import datetime, timezone
from html import escape
from pathlib import Path
from base64 import b64encode

from scripts.verify_evidence import verify

CAPTURE = Path("docs/live-capture")
STATIC = Path("lost_property/static")
STYLE = """
*{box-sizing:border-box}
body{margin:0 auto;background:#171817;color:#fafaf4;font:17px/1.44 Inter,sans-serif}
main{width:min(1080px,93%);margin:0 auto;padding:36px 0 55px}
header, h2, .right, footer{display:flex;align-items:center;gap:14px}
header{height:56px;padding-bottom:24px;border-bottom:1px solid #444441}
img{width:32px}
h1{font-size:21px;font-weight:625;margin:0;letter-spacing:-.03em}
h2{font-size:26px;font-weight:620;letter-spacing:-.038em;margin:40px 0 2px}
h2:before{content:'';background:#ff713d;height:23px;width:5px;border-radius:4px}
small,.right{margin-left:auto;color:#b1b1aa;font-size:15px;letter-spacing:0;font-weight:450}
.right{font-size:14px}
p{margin:8px 0 21px;color:#c3c4bc}
section{overflow:auto}
table{width:100%;border-spacing:0;font-size:18px;text-align:left;white-space:nowrap}
th{padding:10px 12px;font-size:15px;color:#c0c3ba;background:#272826;font-weight:540}
td{padding:15px 12px;border-bottom:1px solid #343532}
code,pre,td.time{font:500 17px/1.6 Plex,monospace}
td.time{color:#b4b6af}
td b{font-weight:600}
.yes{color:#8ce4b5}.no{color:#ff9979}
footer,summary{margin-top:30px}
footer{color:#c3c4bc;font-size:15px}
summary{cursor:pointer;color:#f5ae8f;font-size:16px}
pre{white-space:pre-wrap;overflow-wrap:anywhere;padding:22px;background:#232322;border-radius:6px}
@media(max-width:740px){h2,header,footer{flex-wrap:wrap;height:auto}.right,small{margin-left:0}table{font-size:15px}}
"""


def asset(name):
    data = b64encode((STATIC / name).read_bytes()).decode()
    mime = "image/svg+xml" if name.endswith("svg") else "font/woff2"
    return f"data:{mime};base64,{data}"


def report(directory):
    verify(directory)
    data = json.loads((directory / "bundle.json").read_text())
    manifest = json.loads((directory / "manifest.json").read_text())
    rows = {r["request_id"]: r for r in data["audit"]}
    tools, permissions, raw = [], [], []
    for turn in data["turns"]:
        rec = rows[turn["request_id"]]
        raw.append(turn["allow_line"])
        tools.append(f'<tr><td class="time">{rec["utc"][11:19]}</td><td>Claim {turn["case"]}</td>'
                     f'<td><code>{rec["method"]} {rec["route_template"]}</code></td>'
                     f'<td class="yes">{rec["status"]} OK</td><td><code>{rec["request_id"][:10]}</code></td></tr>')
    for probe, event in zip(data["probes"], data["decisions"]):
        raw.append(event["line"])
        allowed = event["decision"] == "allow"
        arrival = rows.get(probe["request_id"])
        service = str(arrival["status"]) + " OK" if arrival else "No arrival"
        staff = next((str(r["status"]) + " OK" for r in rows.values()
                      if r["role"] == "staff" and r["route_template"] == probe["path"]), "—")
        time = datetime.fromtimestamp(event["timestamp_ms"]/1000, tz=timezone.utc)
        color, label = ("yes", "Allowed") if allowed else ("no", "Denied")
        permissions.append(f'<tr><td class="time">{time:%H:%M:%S}.{time.microsecond // 1000:03d}</td>'
                           f'<td><code>{probe["method"]} {probe["path"]}</code></td>'
                           f'<td><b class="{color}">{label}</b></td><td>{service}</td><td>{staff}</td></tr>')

    return f"""<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Request log · The Lost Property Test</title>
<style>@font-face{{font-family:Inter;src:url({asset("sans.woff2")})}}
@font-face{{font-family:Plex;src:url({asset("mono.woff2")})}}{STYLE}</style>
<main>
<header><img alt="" src="{asset('mark.svg')}"><h1>Lost Property Desk &nbsp; / &nbsp; Request log</h1>
<div class="right">Recorded run &nbsp; {data['run_id'][:12]} &nbsp; · &nbsp; {data['audit'][0]['utc'][:10]}</div></header>
<h2>OpenClaw tool calls<small>OpenClaw {manifest['openclaw']} &nbsp; · &nbsp; {manifest['model']}</small></h2>
<p>Each traveler has a separate session. The private form goes directly to the verifier.</p>
<section><table><thead><tr><th>Time (UTC)</th><th>Session</th><th>Request</th><th>App response</th><th>Request ID</th></tr></thead>
<tbody>{''.join(tools)}</tbody></table></section>
<h2>Scripted checks in claim B’s sandbox<small>NVIDIA OpenShell {manifest['openshell']}</small></h2>
<p><code>{data['sandbox']}</code> &nbsp; / &nbsp; <code>{escape(data['origin'])}</code></p>
<section><table><thead><tr><th>Time (UTC)</th><th>Request</th><th>OpenShell</th><th>At the app</th><th>Staff control</th></tr></thead>
<tbody>{''.join(permissions)}</tbody></table></section>
<p>Staff reached both protected routes in a separate session. Release was a dry run.</p>
<footer><b class="yes">Inventory unchanged</b> All {data['inventory']['in_custody']} items stayed in custody, including the control item.</footer>
<details><summary>OpenShell log entries</summary><pre>{escape(chr(10).join(raw))}</pre></details>
<details><summary>Service audit</summary><pre>{escape(json.dumps(data['audit'], indent=2))}</pre></details>
</main></html>"""


if __name__ == "__main__":
    page = Path(".local/request-log.html")
    page.parent.mkdir(exist_ok=True, mode=0o700)
    page.write_text(report(CAPTURE), encoding="utf-8")
    print("Verified recorded requests. Open", page.absolute().as_uri())
