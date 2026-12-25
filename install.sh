#!/usr/bin/env bash
# Install the `roundtable` CLI (Linux, macOS). No sudo needed.
#
#   curl -fsSL https://raw.githubusercontent.com/mrdp9/roundtable/main/install.sh | bash
#
# Run it again to upgrade. Pin a release: ROUNDTABLE_REF=v0.3.0 (default: main).
# From a checkout, ./install.sh installs that checkout.
set -euo pipefail

REPO="${ROUNDTABLE_REPO:-mrdp9/roundtable}"
REF="${ROUNDTABLE_REF:-main}"
PREFIX="${XDG_DATA_HOME:-$HOME/.local/share}/roundtable-cli"
BIN="$HOME/.local/bin"

say()  { printf '\033[36m›\033[0m %s\n' "$*"; }
die()  { printf '\033[31m✗\033[0m %s\n' "$*" >&2; exit 1; }

here="${BASH_SOURCE[0]:-}"
if [ -n "$here" ] && [ -f "$(dirname "$here")/pyproject.toml" ]; then
  SRC="$(cd "$(dirname "$here")" && pwd)"
else
  SRC="${ROUNDTABLE_SRC:-https://github.com/$REPO/archive/$REF.tar.gz}"
fi

command -v git >/dev/null || die "git is required (Ubuntu: sudo apt install git)"
command -v python3 >/dev/null || die "Python 3.10+ is required (Ubuntu: sudo apt install python3)"
python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' || die "Python 3.10+ is required"

if [ ! -x "$PREFIX/venv/bin/python" ]; then
  say "creating $PREFIX"
  mkdir -p "$PREFIX"
  if ! python3 -m venv "$PREFIX/venv" >/dev/null 2>&1; then
    # Stock Ubuntu lacks python3-venv; bootstrap pip ourselves instead of needing sudo.
    rm -rf "$PREFIX/venv"
    python3 -m venv --without-pip "$PREFIX/venv" || die "cannot create a Python venv"
    "$PREFIX/venv/bin/python" - <<'EOF' || die "cannot install pip (try: sudo apt install python3-venv)"
import subprocess, sys, tempfile, urllib.request, os
p = os.path.join(tempfile.mkdtemp(), "get-pip.py")
urllib.request.urlretrieve("https://bootstrap.pypa.io/get-pip.py", p)
subprocess.check_call([sys.executable, p, "-q"])
EOF
  fi
fi

say "installing roundtable from $SRC"
"$PREFIX/venv/bin/python" -m pip install -q --disable-pip-version-check --upgrade --force-reinstall "$SRC"
mkdir -p "$BIN"
ln -sf "$PREFIX/venv/bin/roundtable" "$BIN/roundtable"

printf '\033[32m✓\033[0m %s\n\n' "$("$BIN/roundtable" --version) installed"
case ":$PATH:" in
  *":$BIN:"*) ;;
  *) echo "  Add it to your PATH:  echo 'export PATH=\"\$HOME/.local/bin:\$PATH\"' >> ~/.bashrc && exec \$SHELL"; echo;;
esac
cat <<'EOF'
  Start a team hub:   roundtable hub init
  Join a team:        roundtable join <invite code>
  Check this machine: roundtable doctor
  Upgraded? Restart:  roundtable restart
EOF
