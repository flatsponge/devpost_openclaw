#!/usr/bin/env bash
# Linux x86_64 demo supervisor. All tools live in this checkout.
set -euo pipefail
cd "$(dirname "$0")/.."
source openclaw/runtime.sh
unset OPENAI_API_KEY CODEX_API_KEY
export npm_config_cache="$PWD/.local/npm-cache"
case "${1:-}" in
  ""|--check|--install-only) mode="${1:-start}" ;;
  *) echo "Usage: bash scripts/start_live.sh [--check | --install-only]" >&2; exit 2 ;;
esac
die() { echo "$*" >&2; exit 1; }
[[ "$(uname -sm)" == "Linux x86_64" ]] || die "This recipe requires Linux x86_64."
for app in python3 node npm podman ssh curl ar tar zstd sha256sum flock; do
    command -v "$app" >/dev/null || die "Missing prerequisite: $app"
done
python3 -c 'import sys; sys.exit(sys.version_info < (3,12))' || die "Use Python 3.12+."

# Fetch to a temporary file. Only verified artifacts may replace an existing file.
fetch() {
    local file=".local/pkg/$1" hash=$2 url=$3
    if [[ -f $file ]] && echo "$hash  $file" | sha256sum --status -c -; then
        echo "Verified $1"
        return
    fi
    [[ $mode != --check ]] || die "Missing or invalid $file."
    echo "Downloading $1"
    curl -fLsS --retry 3 --proto '=https' --proto-redir '=https' "$url" -o "$file.part"
    echo "$hash  $file.part" | sha256sum -c -
    mv "$file.part" "$file"
}

if [[ $mode != --check ]]; then
    [[ ! -L .local ]] || die "Refusing a linked .local directory."
    mkdir -p .local/{cli,runtime/bin,pkg/deb,llama}
    exec 9>.local/start-live.lock
    flock -n 9 || die "A demo supervisor is already running."
    # Do not replace a running installation or bind somebody else's port.
    if [[ $mode == start || -e .local/claw/.openclaw/openclaw.json ]]; then
        python3 - <<'PY'
import socket
for port in (17670, 19763, 19876):
    with socket.socket() as sock:
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            raise SystemExit(f"Port {port} in use. Stop that demo first or use make preflight.")
PY
    fi
fi

fetch openshell.deb 523f1dc8b7fce84fc7da5cfe868728eb95273b392168aa907fb85ec0bfe84825 \
    https://github.com/ai-openshell/openshell/releases/download/v0.1.11/openshell_0.1.11-1_amd64.deb
fetch llama.tar.gz f09b0a991430c0335274bb9ebc33608119658c9f53f51f506c9b78522a7c7e93 \
    https://github.com/ggml-org/llama.cpp/releases/download/b13681/llama-b13681-bin-ubuntu-vulkan-x64.tar.gz
fetch qwen.gguf aaf42c8b7c3cab2bf3d69c355048d4a0ee9973d48f16c731c0520ee914699223 \
    https://huggingface.co/unsloth/Qwen3.5-2B-GGUF/resolve/f6d5376be1edb4d416d56da11e5397a961aca8ae/Qwen3.5-2B-Q4_K_M.gguf

if [[ $mode != --check ]]; then
    ar p .local/pkg/openshell.deb data.tar.zst | tar --zstd -xf - -C .local/pkg/deb
    install -m 700 .local/pkg/deb/usr/bin/{openshell,openshell-gateway,openshell-prover} \
        .local/pkg/deb/usr/libexec/openshell/openshell-driver-podman .local/runtime/bin/
    tar -xzf .local/pkg/llama.tar.gz --strip-components=1 -C .local/llama
    if ! node -e "process.exit(require('./.local/cli/node_modules/openclaw/package.json').version !== '2026.12.19' ? 1 : 0)" 2>/dev/null; then
        npm install --prefix .local/cli --no-audit --no-fund --ignore-scripts --save-exact openclaw@2026.12.19
    fi
    python3 scripts/setup_agent.py >.local/setup.log 2>&1 || die "Plugin setup failed. Inspect .local/setup.log."
fi
for bin in openshell openshell-prover openshell-gateway openshell-driver-podman; do
    [[ "$(command -v "$bin")" == "$PWD/.local/runtime/bin/$bin" ]] || die "Check the path to $bin."
    "$bin" --version | grep -F '0.1.11' || die "Unexpected version of $bin."
done
openclaw --version | grep -F '2026.12.19'
LD_LIBRARY_PATH="$PWD/.local/llama:${LD_LIBRARY_PATH:-}" .local/llama/llama-server --version
openclaw config validate
[[ $mode == start ]] || exit 0

# Only stop our own foreground children. Leave an existing user socket alone.
pids=()
socket_started=false
# Unix-domain socket paths are limited to 107 bytes on Linux. Keep a short,
# private alias to the checkout's state even for deeply nested directories.
short_dir=$(mktemp -d "$XDG_RUNTIME_DIR/lp.XXXXXXXX")
mkdir -p "$XDG_STATE_HOME"
ln -s "$XDG_STATE_HOME" "$short_dir/state"
cleanup() {
    if (( ${#pids[@]} )); then
        kill "${pids[@]}" 2>/dev/null || true
        wait || true
    fi
    unlink "$short_dir/state" && rmdir "$short_dir" || true
    if $socket_started; then
        systemctl --user stop podman.socket || true
    fi
}
trap cleanup EXIT
trap 'exit 130' INT TERM
if ! systemctl --user is-active --quiet podman.socket; then
    systemctl --user start podman.socket
    socket_started=true
fi
podman --remote --url "unix://$XDG_RUNTIME_DIR/podman/podman.sock" version >/dev/null
if [[ ! -f $OPENSHELL_LOCAL_TLS_DIR/ca.crt ]]; then
    mkdir -p "$OPENSHELL_LOCAL_TLS_DIR"
    openshell-gateway generate-certs --output-dir "$OPENSHELL_LOCAL_TLS_DIR" \
        --server-san host.openshell.internal
fi
XDG_STATE_HOME="$short_dir/state" openshell-gateway --compute-driver podman >.local/gateway.log 2>&1 &
pids+=("$!")
for i in {1..60}; do
    kill -0 "${pids[0]}" || die "OpenShell failed. Inspect .local/gateway.log."
    if (exec 3<>/dev/tcp/127.0.0.1/17670) 2>/dev/null; then break; fi
    sleep 1
done
if [[ ! -d $XDG_CONFIG_HOME/openshell/gateways/lostdesk ]]; then
    openshell gateway add https://127.0.0.1:17670 --local --name lostdesk
fi
openshell status
LD_LIBRARY_PATH="$PWD/.local/llama:${LD_LIBRARY_PATH:-}" .local/llama/llama-server \
    -m .local/pkg/qwen.gguf --alias qwen3.5-2b --host 127.0.0.1 --port 19876 \
    --no-webui --reasoning off --jinja -ngl 99 -np 1 -c 32768 --temp 0 >.local/model.log 2>&1 &
pids+=("$!")
openclaw gateway run >.local/claw/gateway.log 2>&1 &
pids+=("$!")
for i in {1..120}; do
    for pid in "${pids[@]}"; do
        kill -0 "$pid" || die "Service exited. Inspect ignored .local/ logs."
    done
    if curl --noproxy '*' -fsS --max-time 2 http://127.0.0.1:19876/health >/dev/null 2>&1 &&
       grep -q '\[gateway\] ready' .local/claw/gateway.log; then break; fi
    sleep 1
done
make preflight
echo "Ready. In another terminal run: source openclaw/runtime.sh && make live && make verify-evidence"
echo "Press Ctrl-C here to stop the gateways and model."
wait -n
die "A demo service exited."
