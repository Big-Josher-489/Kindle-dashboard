#!/usr/bin/env bash
# Install / update the backend as a systemd *user* service (no root needed).
# Enables lingering so it also runs when you are not logged in (may prompt via polkit).
set -euo pipefail
cd "$(dirname "$0")/.."
[ -x .venv/bin/python ] || { python3 -m venv .venv && .venv/bin/pip install -q -r requirements.txt; }
mkdir -p ~/.config/systemd/user
[ -f config.toml ] || { echo "config.toml missing: cp config.example.toml config.toml and fill in the placeholders" >&2; exit 1; }
.venv/bin/python -c "from dashboard.config import load_config; load_config()"   # fails loudly on placeholders
# Unit file with this checkout's absolute path filled in.
sed "s#@PROJECT_DIR@#$(pwd)#g" deploy/kindle-dashboard.service > ~/.config/systemd/user/kindle-dashboard.service
systemctl --user daemon-reload
systemctl --user enable --now kindle-dashboard.service
systemctl --user restart kindle-dashboard.service
if [ "$(loginctl show-user "$USER" -p Linger --value 2>/dev/null)" != "yes" ]; then
  loginctl enable-linger "$USER" 2>/dev/null \
    && echo "lingering enabled (service runs without an active login)" \
    || echo "NOTE: could not enable lingering; run: sudo loginctl enable-linger $USER"
fi
sleep 2
systemctl --user --no-pager status kindle-dashboard.service | head -12
