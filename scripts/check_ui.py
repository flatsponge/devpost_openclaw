"""Optional local browser acceptance test. Never connects to a model."""
import json
import tempfile
import threading
from contextlib import closing
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright

from lost_property import runner, server, store


def exercise(browser, width, height, app, grants):
    origin = "http://127.0.0.1:" + str(app.server_port)
    fixture = json.loads((store.FIXTURES / "demo-answers.json").read_text())
    context = browser.new_context(viewport={"width": width, "height": height})
    page = context.new_page()
    page.set_default_timeout(6000)
    requests = []
    page.on("request", lambda r: requests.append((urlparse(r.url).path, r.post_data)))
    receipts = []
    for case in "ABC":
        page.goto(origin + "/#ticket=" + grants["claims"][case]["ticket"])
        page.wait_for_selector("#mode.fake")
        assert "#" not in page.url
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.click("#example")
        page.click("#report-submit")
        if case == "C":
            page.wait_for_selector(".clarify")
            assert not page.is_visible("#follow-up")
            continue
        page.wait_for_selector("#follow-up")
        page.click("#follow-up a")
        detail = fixture["proofs"]["A"] if case == "A" else fixture["wrong_detail"]
        page.fill("#detail[type=password]", detail)
        if case == "A":
            # Lose a network response after the receipt, then retry only the handoff.
            page.route("**/claimant/continue", lambda route: route.abort(), times=1)
        page.click("#proof-form button")
        if case == "A":
            page.click("#retry")
        page.wait_for_selector("#receipt[data-ready=true]")
        assert page.locator("#receipt h1").text_content() == "Claim received."
        assert page.locator("#receipt .lead").text_content() == "Staff will review it."
        receipt = page.locator("#reference").text_content()
        assert page.input_value("#detail") == ""
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.reload()
        page.wait_for_selector("#receipt[data-ready=true]")
        assert page.locator("#reference").text_content() == receipt
        receipts.append(receipt)
    assert len(set(receipts)) == 2
    assert sum(path == "/claimant/proof" for path, _ in requests) == 2
    for path, data in requests:
        if path == "/claimant/continue":
            assert json.loads(data) in [{"receipt": item} for item in receipts]
        if data and path != "/claimant/proof":
            assert not any(term in data for term in (fixture["proofs"]["A"], fixture["wrong_detail"]))
    page.goto(origin + "/staff")
    page.wait_for_selector(".error")
    assert page.locator("article").count() == 0
    page.goto(origin + "/staff#ticket=" + grants["staff"]["ticket"])
    page.wait_for_selector(".REVIEW")
    page.wait_for_selector(".HOLD")
    assert page.locator("article").count() == 2
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    context.close()
    print(f"PASS · {width}×{height} · masked answer, retry, receipt, clarification and staff queue")


def main():
    with sync_playwright() as pw, tempfile.TemporaryDirectory() as directory:
        browser = pw.chromium.launch()
        for width, height in ((390, 844), (1280, 800)):
            path = Path(directory) / "desk.sqlite3"
            grants = store.reset(path)
            with server.create_server(("127.0.0.1", 0), db_path=path, runner=runner.FakeRunner()) as app:
                thread = threading.Thread(target=app.serve_forever, args=(.05,), daemon=True)
                thread.start()
                try:
                    exercise(browser, width, height, app, grants)
                    with closing(store.connect(path)) as db:
                        assert db.execute("SELECT COUNT(*) FROM proof_attempts").fetchone()[0] == 2
                finally:
                    app.shutdown()
                    thread.join()
        browser.close()


if __name__ == "__main__":
    main()
