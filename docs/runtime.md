# Reproducing the live runtime

The offline demo needs only Python. These steps reproduce the separate Linux
test environment. They install optional binaries, pull container images and
download approximately 1.3 GB of local model weights. Run them on a trusted
workstation, from a clean checkout, with a working rootless Podman user socket.
No change to the default OpenClaw profile or system service is required.

## Quick start for judges

On Linux x86_64 with the prerequisites listed below, run this from the checkout
root in a new terminal. It fetches the pinned tools, verifies the three release
files, rotates the isolated Gateway token, starts the services and runs preflight.

```bash
bash scripts/start_live.sh
```

When it reports ready, open a second terminal in the same folder. Port 8765
must be free. Stop the offline desk first.

```bash
source openclaw/runtime.sh
make live && make verify-evidence
```

The foreground supervisor handles Ctrl-C. It stops its three processes and
stops the Podman user socket only if it started that socket. Use
`bash scripts/start_live.sh --install-only` for preparation or
`bash scripts/start_live.sh --check` to recheck cached artifacts and config.
The checkout keeps the optional binaries in `.local/`. Podman uses the owner's
standard rootless container storage for images and sandbox data. The manual
steps below describe the same installation for operators who run the
components separately.

## Observed versions

| Component | Recorded here |
| --- | --- |
| Host | Linux x86_64, Omarchy 4.6.2, RTX 3070 |
| Application | CPython 3.14.10, SQLite 3.54.1 |
| OpenClaw CLI, Gateway and official OpenShell plugin | 2026.12.19, CLI build 52db31d |
| Node.js | 24.24.0 for the recorded run |
| OpenShell CLI, Gateway, Podman driver, prover | 0.1.11 |
| Podman and OpenSSH | 6.2.1, OpenSSH 10.6p2 |
| Workload | `docker.io/library/python:3.12-slim-bookworm`, interpreter `/usr/local/bin/python3.12` |
| Local model | `unsloth/Qwen3.5-2B-GGUF`, Q4_K_M, configured as `workstation/qwen3.5-2b` |
| Inference | llama.cpp b13681 (1d113fe07), Linux Vulkan x64, 32,768 tokens, reasoning off, temperature 0 |

Podman reported workload digest `sha256:139b4d7d7a59d354cc889099e972f4b3e1652b71ee03209024e74c76660d8ac7`.
The example uses a mutable image tag. Recheck the digest and executable path on
a new machine. The local model speaks the OpenAI-compatible Chat Completions
protocol on loopback. It requires no OpenAI account or key. The Gateway runs
the embedded OpenClaw agent on the host. OpenShell applies to the agent's
sandboxed commands. It does not isolate the Gateway or the inference process.

The Dec 24 run passed all four live checks. OpenClaw completed both lookup
and handoff turns in the two cases. OpenShell allowed the scripted lookup
and blocked both protected probes. The application trace agreed and the
staff queue showed one review and one hold. Inventory stayed in custody.
A second checkout using cached release files reproduced all four results.
The supervisor uses a temporary short path to its state directory to keep
Linux socket names within the length limit even in a deeply nested checkout.

Use `make verify-recording` to check the included manifest and bundle.
Use `make verify-evidence` after a new local capture.

An earlier pilot repeated a tool search. The final configuration disables
Tool Search and exposes `exec` directly. Small models can still retry or
return malformed output. These two examples do not establish an accuracy
rate, or a guarantee against inference through timing.

## Install the optional tools

Use Bash in the checkout root. [OpenShell's Podman driver](https://docs.nvidia.com/openshell/v0.1.11/how-it-works/sandboxes/runtimes)
uses a user socket. Docker group membership is unnecessary for this recipe.
The commands below use the original release files and verify their digests.
Have Node, npm, OpenSSH, Python 3.12+, Podman, curl, ar, GNU tar, zstd and
a compatible Vulkan driver available.

```bash
source openclaw/runtime.sh
mkdir -p .local/{cli,runtime/bin,pkg/deb,llama}
npm install --prefix .local/cli --no-audit --no-fund --ignore-scripts openclaw@2026.12.19

curl -fLsS https://github.com/ai-openshell/openshell/releases/download/v0.1.11/openshell_0.1.11-1_amd64.deb -o .local/pkg/openshell.deb
echo '523f1dc8b7fce84fc7da5cfe868728eb95273b392168aa907fb85ec0bfe84825  .local/pkg/openshell.deb' | sha256sum -c - &&
  ar p .local/pkg/openshell.deb data.tar.zst | tar --zstd -xf - -C .local/pkg/deb &&
  cp .local/pkg/deb/usr/bin/{openshell,openshell-gateway,openshell-prover} \
     .local/pkg/deb/usr/libexec/openshell/openshell-driver-podman .local/runtime/bin/

curl -fLsS https://github.com/ggml-org/llama.cpp/releases/download/b13681/llama-b13681-bin-ubuntu-vulkan-x64.tar.gz -o .local/pkg/llama.tar.gz
echo 'f09b0a991430c0335274bb9ebc33608119658c9f53f51f506c9b78522a7c7e93  .local/pkg/llama.tar.gz' | sha256sum -c - &&
  tar -xzf .local/pkg/llama.tar.gz --strip-components=1 -C .local/llama

curl -fLsS https://huggingface.co/unsloth/Qwen3.5-2B-GGUF/resolve/f6d5376be1edb4d416d56da11e5397a961aca8ae/Qwen3.5-2B-Q4_K_M.gguf -o .local/pkg/qwen.gguf
echo 'aaf42c8b7c3cab2bf3d69c355048d4a0ee9973d48f16c731c0520ee914699223  .local/pkg/qwen.gguf' | sha256sum -c -
```

Stop on any checksum error. The extracted Debian package provides the matching
Podman driver alongside the CLI. The Python SDK alone does not install these
executables.

## Start the services

Keep the three long-running commands in separate terminals. Each starts in
the checkout root. The environment file selects ignored project-local state.
It directs OpenShell to a separate XDG store. Keep private keys, model
transcripts, browser tickets and raw runtime logs in that store or elsewhere
under `.local/`. Never stage them in the agent workspace.

**Terminal 1** starts the OpenShell Gateway. Only generate the local mTLS
certificates once per disposable installation.

```bash
source openclaw/runtime.sh
systemctl --user start podman.socket
podman --remote --url "unix://$XDG_RUNTIME_DIR/podman/podman.sock" version
openshell-gateway generate-certs --output-dir "$OPENSHELL_LOCAL_TLS_DIR" \
  --server-san host.openshell.internal
openshell-gateway --compute-driver podman
```

**Terminal 2** starts the local inference server. Keep this uncredentialed
service on loopback and stop it after the run. The server may accept requests
from local applications and browser pages.

```bash
source openclaw/runtime.sh
export LD_LIBRARY_PATH="$PWD/.local/llama:${LD_LIBRARY_PATH:-}"
.local/llama/llama-server -m .local/pkg/qwen.gguf --alias qwen3.5-2b \
  --host 127.0.0.1 --port 19876 --no-webui --reasoning off --jinja \
  -ngl 99 -np 1 -c 32768 --temp 0
```

**Terminal 3** registers the local OpenShell Gateway and installs the
[official backend](https://docs.openclaw.ai/gateway/openshell). Registration
and setup are one-time steps. Run setup with the OpenClaw Gateway stopped.
It stages a fresh disposable configuration and rotates its local auth token.

```bash
source openclaw/runtime.sh
openshell gateway add https://127.0.0.1:17670 --local --name lostdesk
openshell status
python3 scripts/setup_agent.py
openclaw gateway run
```

The script pins `@openclaw/openshell-sandbox@2026.12.19`, validates the
configuration and places only the task instructions as `AGENTS.md` and
the client in the dedicated input workspace. The agent has no default skills.
The policy stays outside this workspace. The plugin seeds each remote workspace
once. Start a new session after changing the helper, task or policy.

An optional alternative for operators who already have paid API access is
`python3 scripts/setup_agent.py --openai`. It selects the embedded runtime with
[GPT-5.4 mini](https://developers.openai.com/api/docs/models/gpt-5.4-mini).
Skip terminal 2 in that case and inject `OPENAI_API_KEY` through the Gateway's
environment. The configuration stores no provider key. This sends public
context, tool output and receipt references to OpenAI and can incur charges.
This variant was not used for the local-model demo.

**Terminal 4** checks the configured runtime and runs the live scenarios.

```bash
source openclaw/runtime.sh
make preflight
make live
make verify-evidence
```

Preflight does not create sandboxes, run models or install software. The actual
[Gateway turns](https://docs.openclaw.ai/cli/agent) must then succeed. Check the
active session with `openclaw sandbox list --json`, `openclaw sandbox explain
--agent lostdesk --json` and `openshell policy get --full -o json SANDBOX`,
using the actual sandbox name. Keep raw diagnostic output private.

## What the boundary covers

- The setup turn asks OpenClaw to run the sandbox Python version check. In
  the intake turn the model selects the public zone and local hour range.
  The client converts local CET to UTC. The verifier returns an opaque
  receipt to the browser. The agent drafts the public summary and the
  client attaches the same receipt from a file delivered on stdin.
- A disposable, claim-bound bearer grant is supplied to the helper through
  the operator channel. It is not a staff credential. Sandbox code can read
  its own test grant. No fixture answer, staff token or database is mounted.
- The [REST policy](https://docs.nvidia.com/openshell/v0.1.11/how-it-works/policies/network-rules)
  permits only two POST paths on `host.openshell.internal:8765`. The client
  runs on the real Python interpreter specified by the policy. On this
  rootless Podman runtime the host alias reached the loopback-bound fixture
  service. Do not substitute sandbox loopback or bind the service publicly.
- The verifier checks the active rule set. Scripted requests test the same
  origin, independently of the model's choices. The HTTP response supplies
  the OpenShell request ID. The application records a separate opaque
  `X-Request-ID`. OpenShell 0.1.11 log summaries identify the method, path,
  policy and decision. The script correlates them in sequential time windows
  on the same host. A missing, ambiguous or ordinary HTTP error fails the check.
- Stop the demo servers after verifying the bundle. To retire just this
  agent's remote workspaces, first inspect the list, stop the OpenClaw
  Gateway, and use `openclaw sandbox recreate --agent lostdesk` with the
  same environment and OpenShell still running. This removes its remote
  files. Then stop the OpenShell Gateway and inference process.


## Recording a new run

Back up any previous local recordings and evidence first. The live supervisor must be ready in the first terminal. The optional recording tools need Bash, the `script` utility from util-linux, Python 3.12+, Chromium and FFmpeg with libx264.

```bash
python3 -m venv .local/browser
.local/browser/bin/python -m pip install playwright==1.66.1 opencv-python-headless==5.1.0.95 numpy==2.5.5
.local/browser/bin/python -m playwright install chromium --only-shell
source openclaw/runtime.sh
PATH="$PWD/.local/browser/bin:$PATH" make record
make verify-evidence
.local/browser/bin/python -m scripts.cut_demo
```

The editor builds a silent 85-second walkthrough in `.local/recordings/edited.mp4`. Check the timing against the new capture before adding any narration. The three scripted checks replay timed Bash output in a larger font. Each command runs with the second agent’s sandbox and the same Python client. The display filter shows the HTTP result but leaves out request IDs. Check the underlying events with the evidence verifier. Keep the unedited recordings, terminal capture, launcher and raw evidence private.
