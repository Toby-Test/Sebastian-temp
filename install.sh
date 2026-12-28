#!/usr/bin/env bash
# Install Sebastian on a Debian-based machine. Run this on the ProDesk itself.
set -euo pipefail

UV_VERSION="0.14.0"
PYTHON_VERSION="3.12"
PORT=8765
VOICE_PORT=8766

SOURCE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DATA="${XDG_DATA_HOME:-$HOME/.local/share}/sebastian"
CONF_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/sebastian"
CONF="$CONF_DIR/sebastian.env"
UNITS="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
BIN="$HOME/.local/bin"
VENV="$DATA/venv"
VOICE_DIR="$DATA/voice"
STORE="$DATA/store"

say() { printf '\n\033[1m%s\033[0m\n' "$*"; }
note() { printf '  %s\n' "$*"; }
die() { printf '\nError: %s\n' "$*" >&2; exit 1; }

ask() { # ask VAR "question" default
  local reply
  read -r -p "$2 [$3] " reply || reply=""
  printf -v "$1" '%s' "${reply:-$3}"
}

yes_no() { # yes_no "question" y|n
  local reply hint="y/N"
  [ "$2" = y ] && hint="Y/n"
  read -r -p "$1 ($hint) " reply || reply=""
  reply="${reply:-$2}"
  [[ "$reply" =~ ^[Yy] ]]
}

existing() { # read one value from the current settings file
  [ -f "$CONF" ] || return 0
  sed -n "s/^$1=//p" "$CONF" | tail -n 1
}

# ---------------------------------------------------------------- checks

[ "$(id -u)" -ne 0 ] || die "Run this as your normal user, not as root. It will ask for sudo when needed."
[ -f /etc/os-release ] || die "Cannot tell which Linux this is."
# shellcheck disable=SC1091
. /etc/os-release
case " ${ID:-} ${ID_LIKE:-} " in
  *" debian "*|*" ubuntu "*) ;;
  *) die "This installer is for Debian-based Linux such as Debian or Ubuntu (found ${PRETTY_NAME:-unknown})." ;;
esac
[ -f "$SOURCE/pyproject.toml" ] || die "Run install.sh from the Sebastian folder."
case "$DATA$CONF" in
  *[[:space:]\"\'\\\$%]*) die "Your home folder path contains characters this installer cannot handle." ;;
esac

# Create every folder this installer writes to before anything uses it.
umask 077
mkdir -p \
  "$DATA" \
  "$DATA/bin" \
  "$DATA/python" \
  "$DATA/cache" \
  "$DATA/tmp" \
  "$STORE" \
  "$VOICE_DIR" \
  "$DATA/listen" \
  "$DATA/voices" \
  "$DATA/voice-samples" \
  "$CONF_DIR" \
  "$UNITS" \
  "$BIN"
chmod 700 "$DATA" "$CONF_DIR" "$STORE" "$VOICE_DIR" "$DATA/listen" "$DATA/tmp"
if [ -n "${TMPDIR:-}" ]; then
  mkdir -p "$TMPDIR"
fi

say "Installing Sebastian"
note "Memory and logs will live in $STORE"
note "Settings and the API key will live in $CONF, readable only by you."

# ---------------------------------------------------------------- system packages

missing=()
for pkg in ca-certificates curl tar tzdata; do
  dpkg -s "$pkg" >/dev/null 2>&1 || missing+=("$pkg")
done
if [ "${#missing[@]}" -gt 0 ]; then
  say "Installing system packages: ${missing[*]}"
  sudo apt-get update
  sudo apt-get install -y "${missing[@]}"
fi

# ---------------------------------------------------------------- Python and Sebastian

say "Installing Sebastian and the NEAR AI verification library"
case "$(uname -m)" in
  x86_64) UV_ARCH=x86_64; UV_SHA=5ef099434875a9c9178db4c6d058b829f9b0619aaf9258ee38dec848acc216b9 ;;
  aarch64) UV_ARCH=aarch64; UV_SHA=8c02faed8eca1fba99194a9ee56c4795ff78d894bb28559cc2898257d7a88fef ;;
  *) die "Unsupported processor: $(uname -m)" ;;
esac
UV="$DATA/bin/uv"
if [ ! -x "$UV" ] || ! "$UV" --version | grep -q " $UV_VERSION"; then
  tmp="$(mktemp -d "$DATA/tmp/uv.XXXXXX")"
  trap 'rm -rf "$tmp"' EXIT
  tarball="uv-$UV_ARCH-unknown-linux-gnu.tar.gz"
  curl -fsSL -o "$tmp/$tarball" "https://github.com/astral-sh/uv/releases/download/$UV_VERSION/$tarball"
  echo "$UV_SHA  $tmp/$tarball" | sha256sum -c --quiet - || die "The uv download did not match its checksum."
  tar -xzf "$tmp/$tarball" -C "$tmp"
  mkdir -p "$DATA/bin"
  install -m 700 "$tmp/uv-$UV_ARCH-unknown-linux-gnu/uv" "$UV"
fi

export UV_PYTHON_INSTALL_DIR="$DATA/python"
export UV_CACHE_DIR="$DATA/cache"
export UV_NO_CONFIG=1
[ -x "$VENV/bin/python" ] || "$UV" venv --quiet --python "$PYTHON_VERSION" --managed-python "$VENV"
build="$(mktemp -d "$DATA/tmp/build.XXXXXX")"
cp -r "$SOURCE/pyproject.toml" "$SOURCE/README.md" "$SOURCE/sebastian" "$build/"
"$UV" pip install --quiet --python "$VENV/bin/python" --reinstall-package sebastian-butler "$build"
rm -rf "$build"

# ---------------------------------------------------------------- API key

say "NEAR AI API key"
note "Create a key under API Keys at https://cloud.near.ai/dashboard/organizations"
note "Paste it here. It is stored only on this machine as NEAR_AI_API_KEY."
note "Nothing you type will be shown."
key="$(existing NEAR_AI_API_KEY)"
while true; do
  if [ -n "$key" ]; then
    prompt="NEAR_AI_API_KEY (press Enter to keep the saved key): "
  else
    prompt="NEAR_AI_API_KEY (press Enter to skip for now): "
  fi
  entered=""
  read -r -s -p "$prompt" entered || true
  echo
  entered="${entered//[[:space:]]/}"
  if [ -z "$entered" ]; then
    [ -n "$key" ] || note "Skipped. Sebastian will run without reasoning until you run this installer again."
    break
  fi
  if [[ "$entered" =~ ^[A-Za-z0-9._~+/=-]{8,512}$ ]]; then
    key="$entered"
    note "Key received."
    break
  fi
  note "That does not look like an API key. Please try again."
done
unset entered

# ---------------------------------------------------------------- brief time

say "Morning brief"
brief_default="$(existing SEBASTIAN_BRIEF_TIME)"
while true; do
  ask brief_time "What time should the morning brief be ready (24-hour, Melbourne time)?" "${brief_default:-07:00}"
  [[ "$brief_time" =~ ^([01][0-9]|2[0-3]):[0-5][0-9]$ ]] && break
  note "Please use a time such as 07:00."
done

# ---------------------------------------------------------------- voice

say "Voice (optional)"
note "Sebastian can read aloud using voices that run on this machine."
note "  1) Rupert (ZONOS3-Mini, default), with Hugh as a backup if Rupert is slow"
note "     About 2 GB of model files."
note "  2) Hugh only (Phonon 31m), lighter and faster"
note "  3) no voice for now"
voice_default=1
case "$(existing SEBASTIAN_VOICE)" in
  off) voice_default=3 ;;
  phonon) voice_default=2 ;;
esac
while true; do
  ask choice "Choose a voice:" "$voice_default"
  case "${choice,,}" in
    1|rupert|zonos3) voice=zonos3; voice_name=Rupert; break ;;
    2|hugh|phonon) voice=phonon; voice_name=Hugh; break ;;
    3|none|off) voice=off; voice_name=""; break ;;
    *) note "Please enter 1, 2 or 3." ;;
  esac
done

voice_key="$(existing SEBASTIAN_VOICE_KEY)"
voice_clone="$(existing SEBASTIAN_VOICE_CLONE)"
voice_speed="$(existing SEBASTIAN_VOICE_MIN_SPEED)"
if [ "$voice" != off ]; then
  say "Installing the voice"
  "$UV" pip install --quiet --python "$VENV/bin/python" "ptts==0.10.2"
  setup_args=()
  [ "$voice" = phonon ] && setup_args=(--phonon-only)
  if SEBASTIAN_VOICE_DIR="$VOICE_DIR" "$VENV/bin/sebastian" voice-setup "${setup_args[@]}"; then
    if [ "$voice" = zonos3 ]; then
      dpkg -s libgomp1 >/dev/null 2>&1 || sudo apt-get install -y libgomp1
      if ! "$VOICE_DIR/llama/llama-server" --version >/dev/null 2>&1; then
        note "llama.cpp cannot run on this system, so Sebastian will use Hugh only."
        voice=phonon; voice_name=Hugh
      else
        [ -n "$voice_key" ] || voice_key="$("$VENV/bin/python" -c 'import secrets; print(secrets.token_hex(24))')"
        # A consented cloned voice can go here later. See README.md.
        mkdir -p "$DATA/voices"
        chmod 700 "$DATA/voices"
      fi
    fi
  else
    note "Voice is switched off for now. Run this installer again later to retry."
    voice=off; voice_name=""
  fi
fi

# ---------------------------------------------------------------- spoken input

say "Spoken input (optional)"
note "Sebastian can hear you on the phone page. Speech is transcribed on this machine."
note "A spoken yes never approves anything. Approvals stay a tap or a typed command."
listen_default=y
[ "$(existing SEBASTIAN_LISTEN)" = off ] && listen_default=n
if yes_no "Turn on spoken input? It downloads about 40 MB." "$listen_default"; then
  listen=vosk
else
  listen=off
fi
LISTEN_DIR="$DATA/listen"
if [ "$listen" = vosk ]; then
  "$UV" pip install --quiet --python "$VENV/bin/python" "vosk==0.3.45"
  if SEBASTIAN_LISTEN_DIR="$LISTEN_DIR/vosk-model-small-en-us-0.15" "$VENV/bin/sebastian" listen-setup; then
    note "Spoken input is ready. The phone page will ask for the microphone."
  else
    note "Spoken input is switched off for now. Run this installer again later to retry."
    listen=off
  fi
fi

# ---------------------------------------------------------------- settings

cap="$(existing SEBASTIAN_MONTHLY_CAP_USD)"
ts_user="$(existing SEBASTIAN_TAILSCALE_USER)"
tz="$(existing SEBASTIAN_TIMEZONE)"
new_conf="$(mktemp "$CONF_DIR/.settings.XXXXXX")"
cat > "$new_conf" <<EOF
NEAR_AI_API_KEY=$key
SEBASTIAN_STORE=$STORE
SEBASTIAN_PORT=$PORT
SEBASTIAN_BRIEF_TIME=$brief_time
SEBASTIAN_TIMEZONE=${tz:-Australia/Melbourne}
SEBASTIAN_MONTHLY_CAP_USD=${cap:-5}
SEBASTIAN_TAILSCALE_USER=$ts_user
SEBASTIAN_VOICE=$voice
SEBASTIAN_VOICE_URL=http://127.0.0.1:$VOICE_PORT
SEBASTIAN_VOICE_NAME=$voice_name
SEBASTIAN_VOICE_DIR=$VOICE_DIR
SEBASTIAN_VOICE_KEY=$voice_key
SEBASTIAN_VOICE_MIN_SPEED=${voice_speed:-1.0}
SEBASTIAN_VOICE_CLONE=$voice_clone
SEBASTIAN_LISTEN=$listen
SEBASTIAN_LISTEN_DIR=$LISTEN_DIR/vosk-model-small-en-us-0.15
EOF
chmod 600 "$new_conf"
mv "$new_conf" "$CONF"
unset key

cat > "$BIN/sebastian" <<EOF
#!/usr/bin/env bash
set -a
. "$CONF"
set +a
exec "$VENV/bin/sebastian" "\$@"
EOF
chmod 700 "$BIN/sebastian"

say "Checking the confidential model (no prompt is sent)"
"$BIN/sebastian" check || note "Sebastian will refuse to send prompts until this check passes."

# ---------------------------------------------------------------- services

cat > "$UNITS/sebastian.service" <<EOF
[Unit]
Description=Sebastian butler
After=network-online.target

[Service]
EnvironmentFile=$CONF
ExecStart=$VENV/bin/sebastian serve
Restart=on-failure
RestartSec=5
UMask=0077
NoNewPrivileges=yes

[Install]
WantedBy=default.target
EOF

llama_cmd="$VOICE_DIR/llama/llama-server -m $VOICE_DIR/zonos3/ZONOS3-Mini-Q8_0.gguf -mm $VOICE_DIR/zonos3/mmproj-ZONOS3-Mini-F32.gguf --host 127.0.0.1 --port $VOICE_PORT --no-ui --offline -np 1 -c 4096 --log-disable"
if [ "$voice" = zonos3 ]; then
  printf 'LLAMA_API_KEY=%s\n' "$voice_key" > "$CONF_DIR/voice.env"
  chmod 600 "$CONF_DIR/voice.env"
  cat > "$UNITS/sebastian-voice.service" <<EOF
[Unit]
Description=Sebastian voice (ZONOS3-Mini)

[Service]
EnvironmentFile=$CONF_DIR/voice.env
ExecStart=$llama_cmd
Restart=on-failure
RestartSec=10
UMask=0077
NoNewPrivileges=yes

[Install]
WantedBy=default.target
EOF
fi
unset voice_key

say "Starting Sebastian"
if systemctl --user show-environment >/dev/null 2>&1; then
  systemctl --user daemon-reload
  if [ "$voice" = zonos3 ]; then
    systemctl --user enable sebastian-voice.service >/dev/null 2>&1
    systemctl --user restart sebastian-voice.service
  elif [ -f "$UNITS/sebastian-voice.service" ]; then
    systemctl --user disable --now sebastian-voice.service >/dev/null 2>&1 || true
  fi
  systemctl --user enable sebastian.service >/dev/null 2>&1
  systemctl --user restart sebastian.service
  if ! loginctl enable-linger "$(id -un)" 2>/dev/null; then
    sudo loginctl enable-linger "$(id -un)" || note "Could not enable start at boot. Run: sudo loginctl enable-linger $(id -un)"
  fi
  for _ in $(seq 1 20); do
    curl -fs -o /dev/null "http://127.0.0.1:$PORT/" && break
    sleep 1
  done
  systemctl --user is-active --quiet sebastian.service || die "Sebastian did not start. See: journalctl --user -u sebastian"
  note "Sebastian is running on http://127.0.0.1:$PORT and will start at boot."
else
  note "systemd user services are not available here."
  note "Start Sebastian yourself with: $BIN/sebastian serve"
  if [ "$voice" = zonos3 ]; then
    note "Start the voice with: (set -a; . $CONF_DIR/voice.env; exec $llama_cmd)"
  fi
fi

if [ "$voice" != off ]; then
  say "Preparing voice samples"
  if [ "$voice" = zonos3 ] && systemctl --user is-active --quiet sebastian-voice.service 2>/dev/null; then
    for _ in $(seq 1 60); do
      curl -fs -o /dev/null "http://127.0.0.1:$VOICE_PORT/health" && break
      sleep 1
    done
  fi
  rm -rf "$DATA/voice-samples"
  if "$BIN/sebastian" voice-sample "$DATA/voice-samples"; then
    if command -v aplay >/dev/null && yes_no "Play the samples now?" n; then
      for sample in "$DATA/voice-samples"/*.wav; do
        aplay -q "$sample" || note "Could not play audio on this machine."
      done
    fi
  else
    note "No voice sample could be made. Check with: journalctl --user -u sebastian-voice"
  fi
fi

# ---------------------------------------------------------------- Tailscale Serve

say "Phone access with Tailscale Serve"
serve_cmd="sudo tailscale serve --bg http://127.0.0.1:$PORT"

serve_state() { # prints: free | ours | other | funnel
  sudo tailscale serve status --json 2>/dev/null | "$VENV/bin/python" -c '
import json, sys
try:
    cfg = json.load(sys.stdin) or {}
except ValueError:
    cfg = {}
target = sys.argv[1]
if any((cfg.get("AllowFunnel") or {}).values()):
    print("funnel"); sys.exit()
web = cfg.get("Web") or {}
tcp = cfg.get("TCP") or {}
proxies = [h.get("Proxy", "") for site in web.values() for h in (site.get("Handlers") or {}).values()]
if proxies and all(p.rstrip("/") == target for p in proxies):
    print("ours")
elif "443" in tcp:
    print("other")
else:
    print("free")
' "http://127.0.0.1:$PORT"
}

if ! command -v tailscale >/dev/null; then
  note "Tailscale is not installed. Install it and sign in first:"
  note "  curl -fsSL https://tailscale.com/install.sh | sh"
  note "  sudo tailscale up"
  note "Then share Sebastian privately with:"
  note "  $serve_cmd"
elif ! tailscale status >/dev/null 2>&1; then
  note "Tailscale is installed but not connected. Run: sudo tailscale up"
  note "Then share Sebastian privately with:"
  note "  $serve_cmd"
else
  state="$(serve_state)"
  case "$state" in
    funnel)
      note "Tailscale Funnel is switched on for this machine, which makes services public."
      note "Sebastian will not be shared until Funnel is off. Check with: tailscale funnel status"
      ;;
    other)
      note "Something else is already shared on this machine's Tailscale HTTPS address."
      note "Check with: tailscale serve status"
      note "To replace it with Sebastian, run: $serve_cmd"
      ;;
    ours)
      note "Sebastian is already shared with Tailscale Serve."
      sudo tailscale serve status
      ;;
    *)
      note "Tailscale Serve shares Sebastian only with devices on your own Tailscale network."
      note "If a consent page opens, approve HTTPS certificates and leave Tailscale Funnel unticked."
      note "This machine's Tailscale name is recorded on a public certificate ledger, so use a neutral name."
      if yes_no "Share Sebastian with Tailscale Serve now?" y; then
        if sudo tailscale serve --bg "http://127.0.0.1:$PORT"; then
          if [ "$(serve_state)" = funnel ]; then
            sudo tailscale serve --https=443 off || true
            die "Funnel was enabled, so Sebastian's sharing has been turned off. Turn Funnel off and try again."
          fi
          note "Open the https:// address shown above in your phone's browser."
        else
          note "Tailscale Serve did not start. You can try again with: $serve_cmd"
        fi
      else
        note "You can share it later with: $serve_cmd"
      fi
      ;;
  esac
fi
note "Never use 'tailscale funnel' for Sebastian."

say "Done"
note "On the phone, add Sebastian to the home screen and allow notifications."
note "Run this installer again at any time to change the key, the brief time, the voice or spoken input."
note "Your records are kept when you reinstall."
