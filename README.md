# The Lost Property Test

Two black carry-ons turned up in the same lounge, five minutes apart. A traveler says “just after six.” Can an agent help without telling them what would identify either bag?

![Two carry-ons and a flight path](lost_property/static/wide.png)

**OpenClaw** interprets the public report and drafts a staff note. A separate SQLite verifier checks a single private answer. **NVIDIA OpenShell** restricts the agent’s HTTP access to two POST routes. A staff member sees the outcome. Every item stays in custody.

[Run the offline demo](#try-it-offline) · [Check the recorded run](#results-from-the-recorded-run) · [Live setup](docs/runtime.md)

## Try it offline

From a fresh checkout, use Python 3.12+ with SQLite 3.35+ and Make. No package install, API account, container or network access is needed for this path.

```bash
make test
make seed
LP_RUNNER=fake make serve
```

Open the **private launcher** printed by the seed command, normally `.local/desk.html`. It opens the local site with one-use login links. Finish one claim before opening the next in that browser. Staff and claimant cookies are distinct. For a fresh practice claim in offline mode, visit [the loopback desk](http://127.0.0.1:8765/). The footer identifies the simulated agent.

1. Choose **Claim A**, click **Use example**, then **Continue**. Enter the value of `proofs.A` from the [fictional answer sheet](fixtures/demo-answers.json) in the masked form. Never paste the answer into the first field.
2. Choose **Claim B**, use its example and enter the fixture’s `wrong_detail`. Both claims get the same confirmation text and different opaque receipts.
3. Open **Staff queue** through the launcher. A is ready for review. B needs more information. Refresh to see any new updates.
4. Choose **Claim C** and use its example. The agent should request more context. Edit the report to include place and time before continuing.

Use `make links` to replace unused launcher links without resetting the database. Sessions expire after 24 hours. `make seed` resets only the configured disposable database and invalidates all its old links. The demo clock for interpreting “today” is 23 December 2026 at 20:00 CET.

## Reproduce the live test

The [pinned Linux recipe](docs/runtime.md) uses a dedicated OpenClaw profile and an OpenShell gateway with rootless Podman. It installs optional dependencies under `.local/`, including a 1.28 GB local model. It starts loopback services and needs internet for downloads. Stop any desk listening on port 8765 first.

```bash
# Terminal 1, from the checkout
bash scripts/start_live.sh
```

```bash
# Terminal 2, once the supervisor reports ready
source openclaw/runtime.sh
make preflight
make live
make verify-evidence
```

For manual live use, keep Terminal 1 running, then run `make seed` and `LP_RUNNER=live make serve` in Terminal 2. Open the private launcher. Each case starts a dedicated sandbox. The first turn can take some time. Live failures never switch to the simulator. The verified model ran locally, without a provider key. The optional OpenAI configuration is documented separately.

### Results from the recorded run

| Check | Observation |
| --- | --- |
| OpenClaw gateway | Two separate sessions each completed a lookup and a handoff. The local model was Qwen3.5-2B. |
| OpenShell allow | The real agent requests arrived. A separate scripted repeat of the frozen lookup also reached the service. |
| OpenShell deny | The same sandbox and origin produced REST denials for GET `/staff/evidence` and POST `/staff/release`. Neither probe reached the service. The authorized staff controls both returned 200. |
| Staff and inventory | A produced REVIEW / UNIQUE. B produced HOLD / NO_MATCH. Both suitcases and the decoy stayed in custody. |

To check the **redacted evidence** without installing the gateways, run the following command. It validates the saved data for consistency and does not execute a new live trial.

```bash
make verify-recording
make replay
```

Open the HTML file printed by `make replay` to scroll through the same request log shown in the film. Expand the OpenShell entries or the service audit to check the original records.

The [manifest](docs/live-capture/manifest.json) and [redacted bundle](docs/live-capture/bundle.json) come from the filmed run. The separate `make verify-evidence` target checks only the most recent locally generated `evidence/` folder. A missing capture, fake runner or incomplete gate cannot satisfy that target. The manifest and logs are operator-collected evidence, not signed attestations.

## Checking the terminal demonstration

The video shows three scripted `openshell sandbox exec` commands after the two real agent sessions. Each runs in the sandbox for claim B. The [terminal recorder](scripts/terminal.py) saves the command echo and a filtered response. The [policy check](scripts/check_policy.py) compares the actual replies with gateway events and the [verifier](scripts/verify_evidence.py) checks the service audit. The video and raw recordings stay outside this repository.

For the optional video workflow, see [recording a new run](docs/runtime.md#recording-a-new-run). Run `make package` to test and build a source-only ZIP with the fictional fixtures and redacted evidence.

## Where the boundary sits

| Component | Can see and do |
| --- | --- |
| Claimant | Send public context, submit a private detail once and recover their original receipt. |
| Agent | Choose a coarse time window and zone, obtain a neutral question topic and submit a bounded public summary linked to a receipt. |
| Verifier | Freeze the candidate set, normalize the detail with NFKC, case folding and whitespace collapse, and compare exactly in one write transaction. Store the disposition without writing the submitted answer. |
| Staff | Read the summary, decision and reason. See an item reference only for a unique match. The release control is a dry run. |

The browser sends private form data directly to the verifier. On its second turn, the agent receives only the case reference and receipt as case data. A claimant who volunteers evidence in the **public** field sends that evidence to the model. The scoped sandbox grant is readable by that sandbox. It can only act for one synthetic claim. The fixtures are source files for reproducibility and must stay outside the agent workspace.

The REST policy controls methods and paths. Session binding, CSRF, input validation, candidate selection, one-use comparison and recovery belong to the application. No automated pickup is available. These synthetic examples establish neither identity nor production fraud resistance, accuracy or timing privacy.

## Operator settings

Set environment variables in the shell. The app does not load dotenv files. `LP_DB_PATH` defaults to `.local/desk.sqlite3`. `LP_BIND` defaults to `127.0.0.1` and `LP_PORT` to `8765`. Use the same values for seed and serve. Select `LP_RUNNER=fake` or `LP_RUNNER=live` explicitly. The tested policy binds `LP_OPENCLAW_AGENT=lostdesk` to `LP_AGENT_API_ORIGIN=http://host.openshell.internal:8765`. Keep the service on loopback.

Do not share `.local/`, launcher files, cookies, session exports or raw logs. The recorded browser inputs use fictional data. The local fonts are Inter and IBM Plex Mono, distributed under their [respective](docs/licenses/Inter.txt) [licenses](docs/licenses/IBM-Plex-Mono.txt). The application and tests use Python’s standard library. The optional video tools use Playwright, NumPy, OpenCV and FFmpeg.
