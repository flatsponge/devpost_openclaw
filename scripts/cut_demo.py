"""Reframe the high-resolution browser frames from make record as a walkthrough.

Time is edited. All application states come from the recorded browser itself.
A pointer and click rings are added in post to indicate the scripted actions.
The request log is the same offline view as make replay, for this run.
"""
import json
import subprocess
from bisect import bisect_right
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np
from playwright.sync_api import sync_playwright

from scripts import replay
from scripts.verify_evidence import verify

OUT = Path(".local/recordings")
W, H, FPS = 1920, 1080, 25
cv2.setNumThreads(3)

# Center and field of view, in CSS pixels. Repeated positions are reading holds.
WIDE = (800, 400, 1416)
VIEWS = [
    (0, *WIDE), (3.25, *WIDE), (5.5, 800, 410, 1196),
    (10.8, 800, 410, 1196), (13.55, *WIDE), (14.18, *WIDE),
    (16.15, 589, 417, 790), (20.88, 589, 417, 790),
    (22.52, 740, 412, 1094), (23.31, 740, 412, 1094),
    (24.48, 579, 424, 734), (28.4, 579, 424, 734),
    (30.55, 606, 418, 804), (31.46, 606, 418, 804),
    (32.63, 584, 422, 801), (34.17, 584, 422, 801),
    (35.50, 592, 414, 766), (37.5, 592, 414, 766),
    (39.51, 770, 412, 1190), (39.59, 770, 412, 1190),
    (39.6, 779, 413, 1128), (40.98, 608, 417, 796),
    (45.7, 608, 417, 796), (46.7, 592, 414, 766), (49.74, 592, 414, 766),
    (51.72, *WIDE), (53.55, *WIDE),
    (53.56, 700, 340, 1200), (57.94, 700, 340, 1200),
    (59.18, 700, 757, 1172), (71.15, 700, 757, 1172),
    (71.16, *WIDE), (72.15, *WIDE), (73.66, 800, 405, 1070),
    (74.76, 800, 405, 1070), (75.55, 801, 412, 1002),
    (79.15, 801, 412, 1002), (81.0, 800, 412, 1192),
    (84.3, 800, 412, 1192), (85, 800, 412, 1192),
]
# Action sequence. Key frames are actual field captures at each keystroke.
STATES = [
    (0, "A/open"), (14.99, "A/active"), (20.66, "A/continue"),
    (20.96, "A/waiting"), (22.72, "A/question"), (30.38, "A/next"),
    (30.79, "A/private"), (31.73, "A/field"), (32.58, "A/masked"),
    (34.85, "A/submit"), (35.25, "A/sending"), (37.74, "A/done"),
    (39.60, "B/active"), (41.85, "B/continue"), (42.12, "B/waiting"),
    (42.57, "B/question"), (43.21, "B/next"), (43.54, "B/private"),
    (44.06, "B/field"), (44.47, "B/masked"), (45.26, "B/submit"),
    (45.66, "B/sending"), (47.74, "B/done"),
    (53.56, "requests"), (71.16, "staff/queue")
]
CLICKS = (14.99,20.96,30.79,31.73,35.25,42.12,43.54,44.06,45.66)
POINTER = [
    (0, 783, 620),(1.38, 748, 601),(2.14, 679, 495),(3.8, 697, 491),
    (4.76, 973, 377),(5.4, 988, 346),(6.1, 1207, 402),(6.72, 1229, 425),
    (7.9, 1229, 425),(8.58, 997, 451),(9.05, 983, 466),(9.65, 962, 610),
    (10.42, 1104, 638),(11.65, 1112, 642),(12.48, 1110, 630),
    (13.61, 629, 435),(14.78, 427, 410),(15.48, 427, 410),
    (16.24, 718, 455),(19.54, 718, 455),(20.36, 645, 541),
    (20.71, 585, 576),(21.64, 585, 576),(22.39, 731, 516),
    (23.21, 727, 510),(23.95, 398, 436),(24.4, 397, 436),
    (25.57, 606, 438),(26.42, 539, 464),(27.37, 553, 463),
    (28.66, 652, 465),(29.67, 679, 486),(30.43, 588, 549),(30.96, 588, 549),
    (31.58, 508, 478),(31.91, 508, 478),(32.42, 734, 488),
    (33.09, 734, 488),(33.8, 589, 547),(34.35, 641, 547),
    (34.98, 563, 587),(35.69, 563, 587),(36.55, 672, 522),
    (37.52, 683, 515),(38.16, 580, 587),(39.55, 585, 588),
    (39.6, 702, 479),(41.32, 707, 482),(41.92, 591, 581),
    (42.31, 591, 581),(42.76, 682, 495),(43.32, 587, 549),
    (43.62, 587, 549),(43.98, 454, 479),(44.19, 454, 479),
    (44.62, 626, 505),(45.33, 569, 585),(45.79, 569, 585),
    (46.51, 709, 391),(47.12, 585, 426),(48.15, 574, 431),
    (49.52, 662, 531),(51.15, 714, 510),(53.54, 726, 515),
    (53.56, 736, 396),(54.6, 724, 314),(55.4, 702, 294),
    (56.08, 708, 355),(57.16, 697, 454),(57.93, 706, 460),
    (67.72, 878, 821),(68.15, 879, 821),(68.62, 879, 764),
    (69.27, 879, 706),(70.39, 881, 713),(71.14, 882, 718),
    (71.16, 904, 629),(72.27, 789, 542),
    (73.16, 858, 415),(74.2, 985, 402),(75.26, 1040, 380),
    (76.10, 1034, 378),(76.77, 1019, 432),(77.69, 1017, 498),
    (78.6, 1178, 557),(79.58, 1135, 571),(81.32, 862, 579),
    (83.08, 862, 579),(85, 852, 574)
]


def between(track, t):
    for left, right in zip(track, track[1:]):
        if t < right[0]:
            r = (t-left[0])/(right[0]-left[0])
            r = r*r*(3-2*r)
            return tuple(x+(y-x)*r for x,y in zip(left[1:],right[1:]))
    return track[-1][1:]



# Place the timed PTY output between the OpenClaw log and the service audit.
# Input was automated. Each prompt, keystroke and result comes from script(1).
TERMINAL_IN, TERMINAL_OUT = 57.48, 67.72
STARTS = (57.76, 61.08, 63.88)


def terminal_sheet(browser, meta):
    from html import escape
    from scripts.terminal import check_tape

    parts = json.loads((OUT/"terminal.json").read_text())
    bundle = json.loads(Path("evidence/bundle.json").read_text())
    check_tape(parts, bundle)
    blocks = []
    for part, start, end in zip(parts, STARTS, (*STARTS[1:], TERMINAL_OUT), strict=True):
        if start + part["events"][-1][0] > end - .4:
            raise ValueError("Adjust the edit to allow time for each terminal response.")
        command, reply = "".join(s for _, s in part["events"]).splitlines()
        status = reply.index("200 OK" if "200 OK" in reply else "403 policy_denied")
        color = "yes" if "200 OK" in reply else "no"
        blocks.append(f'<section><div class="cmd"><b>{command[:2]}</b>{escape(command[2:])}</div>'
                      f'<div class="res">{escape(reply[:status])}<span class="{color}">'
                      f'{escape(reply[status:])}</span></div></section>')
    page = browser.new_page(viewport={"width": W, "height": H}, device_scale_factor=1)
    page.set_content(f"""<!doctype html><meta charset="utf-8"><style>
    @font-face{{font-family:Inter;src:url({replay.asset("sans.woff2")})}}
    @font-face{{font-family:Plex;src:url({replay.asset("mono.woff2")})}}
    *{{box-sizing:border-box}}
    body{{background:#171817;color:#fafaf4;margin:0;padding:62px 102px;font:500 32px Inter}}
    header,h1{{display:flex;align-items:center;gap:23px;margin:0;font-weight:625;letter-spacing:-.03em}}
    header{{border-bottom:2px solid #444441;padding-bottom:32px}}
    img{{width:52px}}small{{font:450 26px Inter;color:#bbbdb6;letter-spacing:0;margin-left:auto}}
    h1{{font-size:50px;letter-spacing:-.043em;gap:21px;margin:47px 0 46px}}
    h1:before{{content:'';background:#ff713d;width:9px;height:46px;border-radius:4px}}
    h1 small{{font:500 29px Plex}}
    section{{height:207px;font:500 43px/76px Plex;white-space:pre;font-variant-ligatures:none}}
    .res{{color:#d7d9d0;font-size:48px}}
    b{{font-weight:500;color:#ff834e}}.yes{{color:#8ce4b5}}.no{{color:#ff9979}}
    </style>
    <header><img src="{replay.asset('mark.svg')}">Lost Property Desk &nbsp; / &nbsp; Terminal
    <small>Recorded run &nbsp; {meta["run_id"][:12]} &nbsp; · &nbsp; NVIDIA OpenShell {meta["openshell"]}</small></header>
    <h1>Scripted checks in claim B’s sandbox<small>{bundle["sandbox"]}</small></h1>
    {''.join(blocks)}""")
    page.evaluate("document.fonts.ready")
    boxes = page.evaluate("""() => [...document.querySelectorAll('.cmd, .res')].map(e=>{
        const r=e.getBoundingClientRect(), range=document.createRange()
        range.selectNodeContents(e)
        return [r.x, r.y, r.height, range.getBoundingClientRect().width, e.textContent.length]
    })""")
    if any(x + width > W - 60 or y + height > H - 145 for x,y,height,width,n in boxes):
        raise ValueError("Check terminal fit.")
    page.screenshot(path=OUT/"terminal.png")
    page.close()
    return parts, boxes


def terminal_view(t, sheet):
    parts, boxes = sheet
    result = read("terminal").copy()
    for i, (start, part) in enumerate(zip(STARTS, parts)):
        # Keep the original command and response timing, with a reading hold between commands.
        stream = ''.join(s for at,s in part["events"] if at <= t-start).split('\r\n')
        for j in range(2):
            x,y,height,width,n = boxes[2*i+j]
            visible = len(stream[j]) if j < len(stream) else 0
            if visible < n:
                edge = round(x+width*visible/n)
                result[y:y+height, edge:] = result[0,0]
            if j == 0 and len(stream) == 1 and visible:
                edge = round(x+width*visible/n)
                result[y+13:y+62, edge+1:edge+5] = (89,148,255)
    return result


def prepare():
    verify()
    meta = json.loads(Path("evidence/manifest.json").read_text())
    if meta["command"] != "make record" or (OUT / "run.txt").read_text() != meta["run_id"]:
        raise ValueError("Record a matching fresh live run first.")
    frames = {}
    for case in "AB":
        frames[case] = json.loads((OUT/(case+".json")).read_text())
        if "area" not in frames[case]:
            raise ValueError("Use make record to collect high-resolution frames.")
    log = OUT / "requests.html"
    log.write_text(replay.report(Path("evidence")), encoding="utf-8")
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width":1400,"height":750}, device_scale_factor=2)
        page.goto(log.absolute().as_uri())
        page.evaluate("document.fonts.ready")
        assert page.evaluate("document.documentElement.scrollWidth===1400 && document.documentElement.scrollHeight>=1076")
        page.screenshot(path=OUT/"requests.png",full_page=True)
        page.set_viewport_size({"width":260,"height":40})
        page.set_content(f"""<style>@font-face{{font-family:Inter;src:url({replay.asset("sans.woff2")})}}
          body{{margin:0;color:#575751;background:transparent;text-align:center;font:500 15px/40px Inter}}</style>
          AI-generated narration""")
        page.evaluate("document.fonts.ready")
        page.screenshot(path=OUT/"disclosure.png",omit_background=True)
        frames["terminal"] = terminal_sheet(browser, meta)
        browser.close()
    return frames


@lru_cache(maxsize=3)
def read(name):
    result = cv2.imread(str(OUT/(name+".png")))
    if result is None:
        raise ValueError(f"Missing frame {name}")
    return result


def view(t, frames):
    name = STATES[bisect_right(STATES, (t, "zz"))-1][1]
    src = read(name)
    if name.endswith("/active"):
        key = name[0]
        area = frames[key]["area"]
        start, duration, first = (15.92,4.27,0) if key=="A" else (39.61,1.73,30)
        ratio = max(0, min((t-start)/duration,1))
        count = first+round(ratio*(frames[key]["characters"]-first))
        if count:
            crop = read(f"{key}/key-{count:03}")
            x, y = 2*area["x"], 2*area["y"]
            src[y:y+crop.shape[0],x:x+crop.shape[1]] = crop
    return src


def cursor():
    # Draw once at 4x resolution for smooth edges.
    icon = np.zeros((256,256,4),np.uint8)
    path = np.array([(8,6),(8,46),(18,36),(26,54),(34,50),(26,33),(40,33)])*4
    cv2.polylines(icon,[path],True,(255,255,255,255),18)
    cv2.fillPoly(icon,[path],(26,25,24,255))
    return cv2.resize(icon,(48,48),interpolation=cv2.INTER_AREA)


def stamp(target, art, x, y, opacity=1.0):
    region = target[y:y+art.shape[0],x:x+art.shape[1]]
    alpha = art[:,:,3:4].astype(np.float32)*(opacity/255.)
    region[:] = region*(1-alpha)+art[:,:,:3]*alpha


def frame(t, media, icon, credit):
    if TERMINAL_IN <= t < TERMINAL_OUT:
        return terminal_view(t, media["terminal"])
    source = view(t,media)
    x,y,width = between(VIEWS,t)
    ratio = width/W
    matrix = np.float64([[2*ratio,0,2*x-width],[0,2*ratio,2*y-H*ratio]])
    result = cv2.warpAffine(source,matrix,(W,H),flags=cv2.INTER_LINEAR|cv2.WARP_INVERSE_MAP,
                            borderMode=cv2.BORDER_REPLICATE)
    if t<3.36:
        stamp(result,credit,(W-credit.shape[1])//2,26,min(1,(3.36-t)/.4))
    mx,my = between(POINTER,t)
    px,py = int(round(W/2+(mx-x)/ratio)),int(round(H/2+(my-y)/ratio))
    for click in CLICKS:
        if 0<=t-click<.34:
            r = (t-click)/.34
            size = 8+int(30*r)
            region = result[py-44:py+44,px-44:px+44]
            overlay = region.copy()
            cv2.circle(overlay,(44,44),size,(38,100,255),4,cv2.LINE_AA)
            cv2.addWeighted(overlay, .85*(1-r),region,.15+.85*r,0,dst=region)
    stamp(result,icon,px-6,py-5)
    return result


def main():
    media = prepare()
    icon = cursor()
    credit = cv2.resize(cv2.imread(str(OUT/"disclosure.png"),cv2.IMREAD_UNCHANGED),
                        (352,54),interpolation=cv2.INTER_AREA)
    target = OUT / "edited.mp4"
    args = ["ffmpeg","-v","error","-y","-f","rawvideo","-pix_fmt","bgr24","-s",f"{W}x{H}",
            "-framerate",str(FPS),"-i","-","-an","-c:v","libx264","-pix_fmt","yuv420p",
            "-preset","veryfast","-threads","5","-crf","15","-movflags","+faststart",str(target)]
    with subprocess.Popen(args,stdin=subprocess.PIPE) as encoder:
        for i in range(85*FPS):
            encoder.stdin.write(frame(i/FPS,media,icon,credit))
        encoder.stdin.close()
        if encoder.wait():
            raise RuntimeError("FFmpeg export failed.")
    print("New screen walkthrough:",target)


if __name__ == "__main__":
    main()
