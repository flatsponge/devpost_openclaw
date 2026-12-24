"""Bundle only the reviewed source, synthetic fixtures and redacted capture."""
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from scripts.verify_evidence import verify

TARGET = Path("Lost-Property-Source.zip")
FILES = """
.gitignore Makefile README.md
docs/runtime.md
docs/licenses/IBM-Plex-Mono.txt docs/licenses/Inter.txt
docs/live-capture/bundle.json docs/live-capture/manifest.json
fixtures/cases.json fixtures/catalogue.json fixtures/demo-answers.json
lost_property/__init__.py lost_property/contracts.py lost_property/normalize.py
lost_property/runner.py lost_property/seed.py lost_property/server.py lost_property/store.py
lost_property/static/app.css lost_property/static/app.js lost_property/static/cases.png
lost_property/static/intake.html lost_property/static/mark.svg lost_property/static/mono.woff2
lost_property/static/proof.html lost_property/static/sans.woff2 lost_property/static/staff.html
lost_property/static/wide.png
openclaw/SKILL.md openclaw/client.py openclaw/config.example.json5
openclaw/runtime.sh openclaw/policy.example.yaml
scripts/check_policy.py scripts/check_ui.py scripts/cut_demo.py scripts/package.py
scripts/preflight.py scripts/record.py scripts/replay.py scripts/run_live.py scripts/setup_agent.py
scripts/start_live.sh scripts/terminal.py scripts/trajectory.py scripts/verify_evidence.py
tests/support.py tests/test_concurrency.py tests/test_contracts.py tests/test_evidence.py
tests/test_privacy.py tests/test_store.py tests/test_workflow.py
""".split()


def main():
    verify("docs/live-capture")
    with TemporaryDirectory(dir=".") as scratch:
        temp = Path(scratch) / TARGET
        with ZipFile(temp, "w") as archive:
            for name in sorted(FILES):
                path = Path(name)
                if not path.is_file() or path.absolute() != path.resolve():
                    raise SystemExit(f"Missing or linked content: {name}")
                member = ZipInfo(f"lost-property-test/{name}")
                member.external_attr = (0o100755 if name.endswith(".sh") else 0o100644) << 16
                archive.writestr(member, path.read_bytes(), compress_type=ZIP_DEFLATED)
        with ZipFile(temp) as archive:
            if archive.testzip() is not None or len(set(archive.namelist())) != len(FILES):
                raise SystemExit("Package integrity check failed.")
        temp.replace(TARGET)
    print(f"Verified {TARGET} · {len(FILES)} files")


if __name__ == "__main__":
    main()
