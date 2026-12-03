#!/usr/bin/env bash
# Deploys the landing page and form backend to the manage server.
# The SQLite data in /srv/ghostinfra/data is never touched.
set -euo pipefail

# Set these in your environment, e.g. in a git-ignored web/deploy/.env:
#   SSH_HOST=myserver SSH_KEY=~/.ssh/id_ed25519 ./web/deploy/deploy.sh
ENV_FILE="$(dirname "${BASH_SOURCE[0]}")/.env"
[ -f "$ENV_FILE" ] && . "$ENV_FILE"
: "${SSH_HOST:?set SSH_HOST to the server to deploy to}"
SSH_KEY="${SSH_KEY:-$HOME/.ssh/id_ed25519}"
SSH_USER="${SSH_USER:-root}"
REMOTE_ROOT="/srv/ghostinfra"

WEB_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SSH="ssh -i $SSH_KEY"
TARGET="${SSH_USER}@${SSH_HOST}"

echo "[1/4] Remote directories..."
$SSH "$TARGET" "mkdir -p ${REMOTE_ROOT}/frontend ${REMOTE_ROOT}/backend ${REMOTE_ROOT}/data /var/log/ghostinfra && chmod 700 ${REMOTE_ROOT}/data"

echo "[2/4] Sync frontend and backend..."
rsync -az --delete -e "$SSH" "$WEB_DIR/frontend/" "$TARGET:${REMOTE_ROOT}/frontend/"
rsync -az --delete --exclude "__pycache__" -e "$SSH" "$WEB_DIR/backend/" "$TARGET:${REMOTE_ROOT}/backend/"

echo "[3/4] systemd unit and nginx vhost..."
printf 'LEADS_NOTIFY_TO=%s\nLEADS_MAIL_FROM=%s\n' "${LEADS_NOTIFY_TO:-}" "${LEADS_MAIL_FROM:-ghostinfra@localhost}" \
  | $SSH "$TARGET" "umask 077 && cat > ${REMOTE_ROOT}/leads.env"
scp -q -i "$SSH_KEY" "$WEB_DIR/deploy/ghostinfra-backend.service" "$TARGET:/etc/systemd/system/ghostinfra-backend.service"
scp -q -i "$SSH_KEY" "$WEB_DIR/deploy/ghostinfra.smega.eu.conf" "$TARGET:/etc/nginx/conf.d/ghostinfra.smega.eu.conf"

echo "[4/4] Restart and check..."
$SSH "$TARGET" "bash -lc '
set -euo pipefail
rm -f /etc/nginx/conf.d/ghostinfra.smega.eu.conf.disabled
systemctl daemon-reload
systemctl enable ghostinfra-backend.service
systemctl restart ghostinfra-backend.service
nginx -t && systemctl reload nginx
sleep 1
curl -fsS http://127.0.0.1:8090/api/health && echo
'"
echo "Done: https://ghostinfra.smega.eu"
