"""Optional Chromium screen capture. Run only on a fresh synthetic live run."""
import json
import time
from pathlib import Path

OUT = Path(".local/recordings")
ORIGIN = "http://127.0.0.1:8765"


class Recorder:
    def __enter__(self):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            raise RuntimeError("The optional recording environment requires Playwright.") from None
        OUT.mkdir(exist_ok=True, parents=True)
        self.pw = sync_playwright().start()
        self.browser = self.pw.chromium.launch()
        return self

    def __exit__(self, *exc):
        self.browser.close()
        self.pw.stop()

    def open(self, ticket, staff=False):
        size = {"width": 1600, "height": 800}
        self.context = self.browser.new_context(viewport=size, record_video_dir=OUT,
                                                record_video_size=size, device_scale_factor=2)
        self.page = page = self.context.new_page()
        self.start = time.monotonic()
        self.marks = {}
        page.set_default_timeout(120_000)
        page.goto(ORIGIN + ("/staff" if staff else "/") + "#ticket=" + ticket)
        page.wait_for_selector("#mode.live")
        page.evaluate("document.fonts.ready")
        return page

    def mark(self, label):
        self.marks[label] = round(time.monotonic() - self.start, 3)

    def frame(self, name, clip=None):
        # Grab native-resolution frames alongside the complete WebM. Retain the
        # on-screen field only. Do not export DOM state, cookies or HTTP traffic.
        self.page.screenshot(path=self.folder / (name + ".png"), clip=clip)

    def save(self, case):
        self.mark("end")
        video = self.page.video
        self.context.close()
        video.path().replace(OUT / (case + ".webm"))
        (OUT / (case + ".json")).write_text(json.dumps(self.marks, indent=2))

    def play(self, key, ticket, report, detail):
        page = self.open(ticket)
        self.folder = OUT / key
        self.folder.mkdir(exist_ok=True)
        self.mark("intake")
        page.wait_for_timeout(500)
        self.frame("open")
        page.click("#report")
        box = page.locator("#report").bounding_box()
        # Include the focus outline and character counter in the native crop.
        rect = dict(x=int(box["x"])-7, y=int(box["y"])-7,
                    width=int(box["width"])+14, height=int(box["height"])+14)
        self.frame("active")
        for index, character in enumerate(report, 1):
            page.keyboard.insert_text(character)
            self.frame(f"key-{index:03}", clip=rect)
        self.marks.update(area=rect, characters=len(report))
        page.hover("#report-submit")
        self.frame("continue")
        page.wait_for_timeout(500)
        self.mark("send")
        page.click("#report-submit")
        self.frame("waiting")
        page.wait_for_selector("#follow-up")
        self.mark("follow")
        print(f"Case {key} · OpenClaw ·", page.locator("#question").text_content(), flush=True)
        page.mouse.move(890,450)
        self.frame("question")
        page.wait_for_timeout(1700)
        page.hover("#follow-up a")
        self.frame("next")
        page.click("#follow-up a")
        page.wait_for_selector("#detail[type=password]")
        page.evaluate("document.fonts.ready")
        self.mark("private")
        page.mouse.move(805,600)
        self.frame("private")
        page.wait_for_timeout(750)
        page.click("#detail")
        self.frame("field")
        # Fill the masked control in one operation. Never expose a typed character.
        page.locator("#detail").fill(detail)
        page.wait_for_timeout(550)
        self.frame("masked")
        page.hover("#proof-form button")
        self.frame("submit")
        self.mark("submit")
        page.click("#proof-form button")
        page.wait_for_selector("#receipt")
        self.mark("receipt")
        self.frame("sending")
        page.wait_for_selector("#receipt[data-ready=true]")
        self.mark("delivered")
        self.frame("done")
        page.wait_for_timeout(1800)
        self.save(key)

    def staff(self, ticket):
        page = self.open(ticket, True)
        page.wait_for_selector("#rows .REVIEW")
        page.wait_for_selector("#rows .HOLD")
        self.mark("queue")
        self.folder = OUT / "staff"
        self.folder.mkdir(exist_ok=True)
        self.frame("queue")
        page.wait_for_timeout(7500)
        self.save("staff")
