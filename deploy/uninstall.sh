#!/usr/bin/env bash
# Take the service off the machine:  sudo bash uninstall.sh web.example.com
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "请用 sudo 运行"; exit 1; }
[[ "${1:-}" =~ ^([a-z0-9-]+\.)+[a-z]{2,}$ ]] || { echo "用法：uninstall.sh web.example.com"; exit 1; }
SITE=/etc/nginx/sites-available/$1
if [ -f "$SITE" ]; then
  grep -q web-lite-mcp-acme "$SITE" || { echo "$SITE 不是这个服务的，停止"; exit 1; }
  rm -f "/etc/nginx/sites-enabled/$1" "$SITE"
  nginx -t && systemctl reload nginx
fi
systemctl disable --now web-lite-mcp 2>/dev/null || true
rm -f /etc/systemd/system/web-lite-mcp.service /usr/local/bin/web-lite-mcp-cli
systemctl daemon-reload
rm -rf /opt/web-lite-mcp /etc/web-lite-mcp /var/lib/web-lite-mcp /var/lib/web-lite-mcp-acme
if [ -d "/etc/letsencrypt/live/$1" ]; then certbot delete --non-interactive --cert-name "$1"; fi
userdel web-lite-mcp 2>/dev/null || true
echo "已移除。DNS 记录请自己删。"
