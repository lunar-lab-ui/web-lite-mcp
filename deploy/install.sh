#!/usr/bin/env bash
# web-lite-mcp — install or update on a Debian/Ubuntu server with systemd and nginx.
#     sudo bash deploy/install.sh web.example.com
# Only touches its own files. Safe to run again.
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "请用 sudo 运行"; exit 1; }
DOMAIN="${1:-}"
[[ "$DOMAIN" =~ ^([a-z0-9-]+\.)+[a-z]{2,}$ ]] || { echo "用法：install.sh web.example.com"; exit 1; }
SRC="$(cd "$(dirname "$0")/.." && pwd)"
SITE=/etc/nginx/sites-available/$DOMAIN
LINK=/etc/nginx/sites-enabled/$DOMAIN
CERT=/etc/letsencrypt/live/$DOMAIN/fullchain.pem
say() { printf '\n\033[1m== %s\033[0m\n' "$*"; }
units() { systemctl list-units --type=service --state=running --no-legend --plain | awk '{print $1}' | grep -Ev '^(web-lite-mcp|user@|certbot|apt-|packagekit)' | sort; }

say "1/6 检查"
if ss -ltnH 'sport = :8795' | grep -q . && ! systemctl is-active -q web-lite-mcp; then echo "8795 端口被别的程序占着，停止"; exit 1; fi
if [ -e "$SITE" ] && ! grep -q web-lite-mcp-acme "$SITE"; then echo "$SITE 已经存在，而且不是这个服务的，停止"; exit 1; fi
for c in nginx certbot curl; do command -v "$c" >/dev/null || { echo "缺 $c，请先安装"; exit 1; }; done
nginx -t
before=$(units)

say "2/6 账号、目录、代码"
dpkg -s python3-venv >/dev/null 2>&1 || { echo "缺 python3-venv，停止"; exit 1; }
id web-lite-mcp >/dev/null 2>&1 || useradd --system --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin web-lite-mcp
install -d -o root -g root -m 0755 /opt/web-lite-mcp
install -d -o root -g root -m 0700 /etc/web-lite-mcp
install -d -o root -g www-data -m 0750 /var/lib/web-lite-mcp-acme
rm -rf /opt/web-lite-mcp/app.new
install -d /opt/web-lite-mcp/app.new
cp -r "$SRC/web_lite_mcp" "$SRC/requirements.txt" /opt/web-lite-mcp/app.new/
chown -R root:root /opt/web-lite-mcp/app.new
[ -x /opt/web-lite-mcp/venv/bin/python ] || python3 -m venv /opt/web-lite-mcp/venv
/opt/web-lite-mcp/venv/bin/pip install -q --only-binary :all: -r /opt/web-lite-mcp/app.new/requirements.txt
# This first run also downloads the tokenizer vocabulary into the app folder.
(cd /opt/web-lite-mcp/app.new && /opt/web-lite-mcp/venv/bin/python -c 'import trafilatura; from web_lite_mcp import server, tokens; assert tokens.count("你好") > 0')
chmod -R a+rX,go-w /opt/web-lite-mcp/app.new
rm -rf /opt/web-lite-mcp/app
mv /opt/web-lite-mcp/app.new /opt/web-lite-mcp/app

say "3/6 配置"
if [ ! -f /etc/web-lite-mcp/env ]; then
  # This machine's own addresses are refused too, so a page cannot lead back to it.
  own=$( { hostname -I | tr ' ' '\n'; getent ahosts "$DOMAIN" | awk '{print $1}'; } | grep . | sort -u | paste -sd, - || true)
  printf '# 用 web-lite-mcp-cli 改令牌和 Key\nWEBLITE_DENY_IPS=%s\n' "$own" > /etc/web-lite-mcp/env
fi
chmod 0600 /etc/web-lite-mcp/env
install -o root -g root -m 0755 "$SRC/deploy/web-lite-mcp-cli" /usr/local/bin/web-lite-mcp-cli

say "4/6 后台服务"
install -o root -g root -m 0644 "$SRC/deploy/web-lite-mcp.service" /etc/systemd/system/web-lite-mcp.service
systemctl daemon-reload
systemctl enable -q web-lite-mcp
systemctl restart web-lite-mcp
for _ in $(seq 1 30); do curl -fsS http://127.0.0.1:8795/health >/dev/null 2>&1 && break; sleep 0.5; done
curl -fsS http://127.0.0.1:8795/health; echo

say "5/6 nginx 与 HTTPS"
write_site() {
  [ -f "$SITE" ] && cp -a "$SITE" "$SITE.prev"
  sed "s/@DOMAIN@/$DOMAIN/g" "$SRC/deploy/nginx-http.conf" > "$SITE"
  if [ -f "$CERT" ]; then { echo; sed "s/@DOMAIN@/$DOMAIN/g" "$SRC/deploy/nginx-https.conf"; } >> "$SITE"; fi
  chmod 0644 "$SITE"
  ln -sf "$SITE" "$LINK"
  if ! nginx -t; then
    echo "!! nginx 检查没通过，撤回这个站点，其他站点不受影响"
    if [ -f "$SITE.prev" ]; then mv "$SITE.prev" "$SITE"; else rm -f "$LINK" "$SITE"; fi
    nginx -t; exit 1
  fi
  rm -f "$SITE.prev"
  systemctl reload nginx
}
write_site
if [ ! -f "$CERT" ]; then
  if getent ahosts "$DOMAIN" >/dev/null; then
    # certbot asks for an e-mail address and its terms itself.
    certbot certonly --webroot -w /var/lib/web-lite-mcp-acme -d "$DOMAIN" --keep-until-expiring --deploy-hook "systemctl reload nginx"
    write_site
  else
    echo "!! $DOMAIN 还没有 DNS 记录。生效后再运行一次本脚本。"
  fi
fi

say "6/6 其他服务"
after=$(units)
if [ "$before" = "$after" ]; then echo "和安装前一样，都在运行"; else echo "!! 有变化："; diff <(echo "$before") <(echo "$after") || true; fi
grep -q '^WEBLITE_TOKEN_SHA256=' /etc/web-lite-mcp/env || echo "还没有令牌，所以现在谁都连不上。下一步：sudo web-lite-mcp-cli new-token"
