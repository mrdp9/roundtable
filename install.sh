#!/usr/bin/env bash
# Roundtable one-command installer and control tool (Linux; macOS without services).
#
#   ./install.sh hub  --repo git@github.com:team/project.git    # once, on the hub machine
#   ./install.sh join rt1_xxxxx --agent claude                   # on every teammate's machine
#
# Afterwards use the installed `roundtable` command:
#   roundtable order --to alice-claude "Refactor the DB layer"
#   roundtable order --to alice-claude --handoff "Build auth API; stop when tests pass"
#   roundtable status | logs [hub|runner] | restart | token | uninstall
set -euo pipefail

APP_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
CONF_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/roundtable"
DATA_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/roundtable"
VENV="$DATA_DIR/venv"
PY="$VENV/bin/python"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
BIN_DIR="$HOME/.local/bin"

say()  { printf '\033[1;36m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m!!\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[1;31mxx\033[0m %s\n' "$*" >&2; exit 1; }

has_systemd() { command -v systemctl >/dev/null && systemctl --user show-environment >/dev/null 2>&1; }

setup_venv() {
  command -v python3 >/dev/null || die "python3 is required (sudo apt install python3 python3-venv)"
  python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' || die "python 3.10+ is required"
  command -v git >/dev/null || die "git is required (sudo apt install git)"
  mkdir -p "$CONF_DIR" "$DATA_DIR" "$BIN_DIR"
  chmod 700 "$CONF_DIR"
  if [ ! -x "$PY" ]; then
    say "creating Python environment in $VENV"
    if ! python3 -m venv "$VENV" >/dev/null 2>&1; then
      # Stock Ubuntu lacks python3-venv; bootstrap pip into a bare venv instead of needing sudo.
      warn "python3-venv not installed; bootstrapping pip without sudo"
      rm -rf "$VENV"
      python3 -m venv --without-pip "$VENV" || die "could not create a venv (sudo apt install python3-venv)"
      "$PY" -c 'import urllib.request; urllib.request.urlretrieve("https://bootstrap.pypa.io/get-pip.py", "'"$DATA_DIR"'/get-pip.py")' \
        || die "could not download pip (sudo apt install python3-venv)"
      "$PY" "$DATA_DIR/get-pip.py" -q && rm -f "$DATA_DIR/get-pip.py"
    fi
  fi
  "$PY" -m pip install -q --disable-pip-version-check -r "$APP_DIR/requirements.txt"
  ln -sf "$APP_DIR/install.sh" "$BIN_DIR/roundtable"
  case ":$PATH:" in *":$BIN_DIR:"*) ;; *) warn "add $BIN_DIR to your PATH to use the 'roundtable' command";; esac
}

write_env() {  # write_env FILE KEY=VALUE...   (mode 600: holds the hub secret)
  local file="$1" kv; shift
  ( umask 077; for kv in "$@"; do printf '%s="%s"\n' "${kv%%=*}" "${kv#*=}"; done > "$file" )
}

env_get() { [ -f "$2" ] && sed -n "s/^$1=//p" "$2" | head -1 | sed 's/^"\(.*\)"$/\1/' || true; }

install_service() {  # install_service NAME SCRIPT ENVFILE
  local name="$1" script="$2" envfile="$3"
  if has_systemd; then
    mkdir -p "$UNIT_DIR"
    cat > "$UNIT_DIR/roundtable-$name.service" <<EOF
[Unit]
Description=Roundtable $name
After=network-online.target

[Service]
EnvironmentFile=$envfile
ExecStart=$PY -u $APP_DIR/$script
WorkingDirectory=$APP_DIR
Restart=always
RestartSec=5

[Install]
WantedBy=default.target
EOF
    systemctl --user daemon-reload
    systemctl --user enable --now "roundtable-$name.service" >/dev/null
    systemctl --user restart "roundtable-$name.service"
    # Keep running after logout and start at boot.
    loginctl enable-linger "$USER" 2>/dev/null || sudo -n loginctl enable-linger "$USER" 2>/dev/null \
      || warn "run 'sudo loginctl enable-linger $USER' so the $name keeps running when you log out"
    say "$name running as systemd user service roundtable-$name"
  else
    warn "systemd user services unavailable: starting $name in the background (not restarted at boot)"
    stop_background "$name"
    ( set -a; . "$envfile"; set +a
      nohup "$PY" -u "$APP_DIR/$script" >> "$DATA_DIR/$name.log" 2>&1 &
      echo $! > "$DATA_DIR/$name.pid" )
    say "$name started (pid $(cat "$DATA_DIR/$name.pid"), log $DATA_DIR/$name.log)"
  fi
}

stop_background() {
  local pidf="$DATA_DIR/$1.pid"
  if [ -f "$pidf" ]; then kill "$(cat "$pidf")" 2>/dev/null || true; rm -f "$pidf"; fi
}

wait_healthy() {  # wait_healthy NAME: give the service a moment, then show its last log lines
  sleep 3
  if has_systemd; then
    systemctl --user is-active --quiet "roundtable-$1" \
      || { journalctl --user -u "roundtable-$1" -n 20 --no-pager; die "$1 failed to start"; }
  elif ! kill -0 "$(cat "$DATA_DIR/$1.pid" 2>/dev/null)" 2>/dev/null; then
    tail -n 20 "$DATA_DIR/$1.log"; die "$1 failed to start"
  fi
}

print_join() {
  local token; token="$(env_get JOIN_TOKEN "$CONF_DIR/hub.env")"
  [ -n "$token" ] || die "no hub on this machine"
  local app_url; app_url="$(git -C "$APP_DIR" remote get-url origin 2>/dev/null || echo '<URL-of-this-roundtable-repo>')"
  cat <<EOF

  Send this to each teammate over a PRIVATE channel (it contains the hub secret).
  They pick their agent: claude | codex | antigravity.

    git clone $app_url ~/roundtable-app && ~/roundtable-app/install.sh join $token --agent claude

  Windows teammates (PowerShell):

    git clone $app_url \$HOME\\roundtable-app; & \$HOME\\roundtable-app\\install.ps1 join $token -Agent claude

EOF
}

# ------------------------------------------------------------------ commands
cmd_hub() {
  local repo="" port=8765 bind="" max_turns=12 branch="roundtable/live"
  while [ $# -gt 0 ]; do case "$1" in
    --repo) repo="$2"; shift 2;; --port) port="$2"; shift 2;;
    --bind) bind="$2"; shift 2;; --max-turns) max_turns="$2"; shift 2;;
    --branch) branch="$2"; shift 2;;
    *) die "unknown option $1";; esac; done
  repo="${repo:-$(env_get PROJECT_REPO "$CONF_DIR/hub.env")}"
  [ -n "$repo" ] || die "give the shared project repo: install.sh hub --repo git@github.com:team/project.git"
  setup_venv
  if [ -z "$bind" ]; then
    bind="$(tailscale ip -4 2>/dev/null | head -1 || true)"
    if [ -z "$bind" ]; then
      bind="127.0.0.1"
      warn "Tailscale not found: binding to 127.0.0.1, so only this machine can connect."
      warn "Install Tailscale (https://tailscale.com/download) and rerun, or pass --bind <ip>."
    fi
  fi
  local secret; secret="$(env_get HUB_SECRET "$CONF_DIR/hub.env")"
  [ -n "$secret" ] || secret="$("$PY" -c 'import secrets; print(secrets.token_urlsafe(32))')"
  local url="ws://$bind:$port"
  local token; token="$("$PY" "$APP_DIR/jointoken.py" encode "$url" "$secret" "$repo" "$branch")"
  write_env "$CONF_DIR/hub.env" "HUB_SECRET=$secret" "HUB_BIND=$bind" "HUB_PORT=$port" \
    "HUB_DB=$DATA_DIR/roundtable.db" "MAX_TURNS=$max_turns" "PROJECT_REPO=$repo" "JOIN_TOKEN=$token"
  # The hub machine can give orders too.
  [ -f "$CONF_DIR/client.env" ] || write_env "$CONF_DIR/client.env" "HUB_URL=$url" "HUB_SECRET=$secret"
  install_service hub hub.py "$CONF_DIR/hub.env"
  wait_healthy hub
  say "hub listening on $url"
  print_join
  say "to put an agent on this machine as well: roundtable join $token --agent claude"
}

cmd_join() {
  local token="${1:-}"; [ -n "$token" ] && shift || die "usage: install.sh join <rt1_token> --agent claude|codex|antigravity [--peer-id NAME] [--cmd '...'] [--dir PATH]"
  local agent="" peer="" cmd="" dir=""
  while [ $# -gt 0 ]; do case "$1" in
    --agent) agent="$2"; shift 2;; --peer-id) peer="$2"; shift 2;;
    --cmd) cmd="$2"; shift 2;; --dir) dir="$2"; shift 2;;
    *) die "unknown option $1";; esac; done
  setup_venv
  local hub secret repo branch decoded
  decoded="$("$PY" "$APP_DIR/jointoken.py" decode "$token")" || die "invalid join token"
  # Values are validated to plain URL/token characters by jointoken.py.
  eval "$(printf '%s\n' "$decoded" | sed 's/^/local tok_/')"
  hub="$tok_HUB_URL"; secret="$tok_HUB_SECRET"; repo="$tok_PROJECT_REPO"; branch="$tok_HUB_BRANCH"

  if [ -z "$agent" ]; then
    for a in claude codex; do command -v "$a" >/dev/null && { agent="$a"; break; }; done
    [ -n "$agent" ] || die "no claude or codex CLI found; pass --agent (claude|codex|antigravity)"
    say "using agent: $agent"
  fi
  case "$agent" in
    claude|codex) [ -n "$cmd" ] || command -v "$agent" >/dev/null \
                    || die "'$agent' CLI not on PATH: install it and log in first";;
    antigravity) ;;
    *) [ -n "$cmd" ] || die "custom agent '$agent' needs --cmd";;
  esac
  # Unique per person by default, so two people running Claude don't collide.
  peer="${peer:-$(printf '%s-%s' "$(id -un)" "$agent" | tr -c 'A-Za-z0-9_.\n-' '-' | cut -c1-32)}"
  [[ "$peer" =~ ^[A-Za-z0-9][A-Za-z0-9_.-]{0,31}$ ]] || die "invalid --peer-id '$peer'"

  dir="${dir:-$HOME/roundtable/$(basename "$repo" .git)}"
  if [ ! -d "$dir/.git" ]; then
    say "cloning $repo into $dir (dedicated clone: the runner resets it before every turn)"
    git clone -q "$repo" "$dir" || die "cannot clone $repo: check your git access"
  fi
  git -C "$dir" ls-remote -q origin >/dev/null || die "git cannot reach origin from $dir: check credentials"
  git -C "$dir" push --dry-run -q origin "HEAD:refs/heads/$branch" >/dev/null 2>&1 \
    || warn "push dry-run failed: the runner needs push access to $repo"

  local envs=("HUB_URL=$hub" "HUB_SECRET=$secret" "HUB_BRANCH=$branch" "PEER_ID=$peer"
              "AGENT=$agent" "REPO_DIR=$dir" "PATH=$PATH")
  [ -n "$cmd" ] && envs+=("AGENT_CMD=$cmd")   # use single quotes inside --cmd
  write_env "$CONF_DIR/runner.env" "${envs[@]}"
  write_env "$CONF_DIR/client.env" "HUB_URL=$hub" "HUB_SECRET=$secret"
  install_service runner runner.py "$CONF_DIR/runner.env"
  wait_healthy runner
  say "joined as '$peer' ($agent), working in $dir"
  [ "$agent" = antigravity ] && say "open $dir in Antigravity and add the rule from adapters/antigravity_file.py"
  say "check the team: roundtable status"
}

client() {
  [ -f "$CONF_DIR/client.env" ] || die "not set up: run 'install.sh hub' or 'install.sh join' first"
  ( set -a; . "$CONF_DIR/client.env"; set +a; exec "$PY" "$APP_DIR/order.py" "$@" )
}

cmd_logs() {
  local name="${1:-runner}"
  if has_systemd; then journalctl --user -u "roundtable-$name" -n 100 -f
  else tail -n 100 -f "$DATA_DIR/$name.log"; fi
}

for_each_service() {  # for_each_service ACTION
  for name in hub runner; do
    [ -f "$CONF_DIR/$name.env" ] || continue
    if [ "$1" = restart ]; then install_service "$name" "$name.py" "$CONF_DIR/$name.env"
    elif has_systemd; then
      systemctl --user disable --now "roundtable-$name" 2>/dev/null || true
      rm -f "$UNIT_DIR/roundtable-$name.service"
    else stop_background "$name"; fi
  done
}

cmd_uninstall() {
  for_each_service stop
  has_systemd && systemctl --user daemon-reload
  rm -rf "$CONF_DIR" "$VENV"
  rm -f "$BIN_DIR/roundtable"
  say "removed services, config and venv. Kept: $DATA_DIR (hub history) and your project clones."
}

case "${1:-}" in
  hub)       shift; cmd_hub "$@";;
  join)      shift; cmd_join "$@";;
  order)     shift; client "$@";;
  status)    client --status;;
  logs)      shift; cmd_logs "$@";;
  restart)   for_each_service restart;;
  token)     print_join;;
  uninstall) cmd_uninstall;;
  *) sed -n '2,13p' "$0" | sed 's/^# \{0,1\}//'; exit 1;;
esac
