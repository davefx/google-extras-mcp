#!/usr/bin/env bash
# Run as root on the server, from a copy of this repository.
set -euo pipefail

SRC="$(cd "$(dirname "$0")/.." && pwd)"

apt-get update
apt-get install -y python3 python3-venv curl openssl

id google-extras-mcp &>/dev/null || useradd --system --home /var/lib/google-extras-mcp --shell /usr/sbin/nologin google-extras-mcp

install -d -m 0755 /opt/google-extras-mcp
python3 -m venv /opt/google-extras-mcp/venv
/opt/google-extras-mcp/venv/bin/pip install --upgrade pip
/opt/google-extras-mcp/venv/bin/pip install "$SRC"

install -d -m 0700 /etc/google-extras-mcp
if [[ ! -f /etc/google-extras-mcp/google-extras-mcp.env ]]; then
    install -m 0600 "$SRC/deploy/google-extras-mcp.env.example" /etc/google-extras-mcp/google-extras-mcp.env
    sed -i "s/^JWT_SIGNING_KEY=$/JWT_SIGNING_KEY=$(openssl rand -hex 32)/" /etc/google-extras-mcp/google-extras-mcp.env
    echo ">> Edit /etc/google-extras-mcp/google-extras-mcp.env, then: systemctl enable --now google-extras-mcp"
fi

install -m 0644 "$SRC/deploy/google-extras-mcp.service" /etc/systemd/system/google-extras-mcp.service
install -m 0644 "$SRC/deploy/google-extras-check.service" "$SRC/deploy/google-extras-check.timer" /etc/systemd/system/
systemctl daemon-reload
