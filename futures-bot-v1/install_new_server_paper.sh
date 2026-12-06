#!/usr/bin/env bash
# Install the perpetual engine as a separate PAPER-ONLY service on the new
# EVENT10 server. Never modifies or restarts the EVENT10 signal processes.
set -Eeuo pipefail
exec 2>&1
test "$(id -u)" -eq 0 || { echo FUTURES_INSTALL_ROOT_REQUIRED; exit 20; }
[[ "${APP_SHA:-}" =~ ^[0-9a-f]{40}$ ]] || { echo FUTURES_INVALID_APP_SHA; exit 21; }
test -f /etc/caddy/Caddyfile || { echo FUTURES_EVENT10_CADDY_NOT_FOUND; exit 22; }
grep -Fq 'prediction.47-237-135-203.sslip.io {' /etc/caddy/Caddyfile || {
  echo FUTURES_NEW_SERVER_HOST_NOT_FOUND; exit 23;
}
echo FUTURES_NEW_SERVER_PRECHECK_OK=true
echo FUTURES_SOURCE_SHA="$APP_SHA"

export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get -o DPkg::Lock::Timeout=300 install -y -qq python3-venv ca-certificates curl tar
echo FUTURES_RUNTIME_PACKAGES_READY=true

if ! id zl-futures >/dev/null 2>&1; then
  useradd --system --home-dir /var/lib/zl-futures-bot --shell /usr/sbin/nologin --no-create-home zl-futures
fi
install -d -m 0750 -o zl-futures -g zl-futures /var/lib/zl-futures-bot
install -d -m 0755 /opt/zl-futures-bot
STAGE="$(mktemp -d /tmp/zl-futures-new.XXXXXXXX)"
trap 'rm -rf "$STAGE"' EXIT

curl -fsSL --retry 3 --max-time 90 \
  "https://codeload.github.com/zhoujunejune/pikpakzl/tar.gz/$APP_SHA" \
  -o "$STAGE/source.tar.gz"
mkdir -p "$STAGE/futures-bot-v1"
tar -xzf "$STAGE/source.tar.gz" --strip-components=2 \
  --wildcards -C "$STAGE/futures-bot-v1" '*/futures-bot-v1/*'
test -s "$STAGE/futures-bot-v1/serve.py"
test -s "$STAGE/futures-bot-v1/preflight.py"
test -s "$STAGE/futures-bot-v1/dashboard.py"
# Refresh only the static /app assets. Do not restart either EVENT10 service.
mkdir -p "$STAGE/mobile-app"
tar -xzf "$STAGE/source.tar.gz" --strip-components=2 \
  --wildcards -C "$STAGE/mobile-app" '*/mobile-app/*'
for f in index.html app.js manifest.webmanifest sw.js icon.svg icon-192.png icon-512.png; do
  test -s "$STAGE/mobile-app/$f"
done
python3 - "$STAGE/mobile-app/index.html" "$STAGE/mobile-app/app.js" \
  "$STAGE/mobile-app/manifest.webmanifest" "$STAGE/mobile-app/version.json" "$APP_SHA" <<'PY'
from pathlib import Path
import json,re,sys
html=Path(sys.argv[1]).read_text()
js=Path(sys.argv[2])
manifest=json.loads(Path(sys.argv[3]).read_text())
sha=sys.argv[5]
assert re.fullmatch(r"[a-f0-9]{40}",sha)
content=js.read_text()
assert content.count("__ZL_APP_RELEASE_SHA__")==1
js.write_text(content.replace("__ZL_APP_RELEASE_SHA__",sha))
assert 'id="panel-perpetual"' in html and '30分钟 / 15分钟 / 5分钟 / 1分钟' in html
assert '控制连接正常' in js.read_text()
assert manifest.get("scope")=="/app/" and manifest.get("start_url")=="/app/#event10"
Path(sys.argv[4]).write_text(json.dumps(
    {"commit":sha,"updateType":"web","apkReinstallRequired":False},
    separators=(",",":")))
assert "__ZL_APP_RELEASE_SHA__" not in js.read_text()
print("FUTURES_MOBILE_APP_BUNDLE_VALID=true")
PY
APP_DIR=/opt/zl-mobile-app
test -s "$APP_DIR/index.html" || { echo FUTURES_MOBILE_APP_ROUTE_NOT_INSTALLED; exit 34; }
for f in index.html app.js manifest.webmanifest sw.js icon.svg icon-192.png icon-512.png version.json; do
  install -o root -g root -m 0644 "$STAGE/mobile-app/$f" "$APP_DIR/$f"
done
echo FUTURES_MOBILE_APP_STATIC_UPDATED=true
echo FUTURES_SOURCE_ARCHIVE_EXTRACTED=true

# Replace code only. The durable state and control files live outside this tree.
rm -rf /opt/zl-futures-bot/src.new
install -d -m 0755 /opt/zl-futures-bot/src.new/futures-bot-v1
cp -a "$STAGE/futures-bot-v1/." /opt/zl-futures-bot/src.new/futures-bot-v1/
if test -d /opt/zl-futures-bot/src; then
  rm -rf /opt/zl-futures-bot/src.previous
  mv /opt/zl-futures-bot/src /opt/zl-futures-bot/src.previous
fi
mv /opt/zl-futures-bot/src.new /opt/zl-futures-bot/src
python3 -m venv /opt/zl-futures-bot/venv
/opt/zl-futures-bot/venv/bin/python -m pip install --disable-pip-version-check -q -r /opt/zl-futures-bot/src/futures-bot-v1/requirements.txt
/opt/zl-futures-bot/venv/bin/python -m compileall -q /opt/zl-futures-bot/src/futures-bot-v1
echo FUTURES_PYTHON_SOURCE_AND_DEPENDENCIES_OK=true

# Preserve paper journal and owner controls on redeploy; never create or enable
# the real-order switch. This service is intentionally MODE=paper.
if test ! -s /var/lib/zl-futures-bot/control.json; then
  cat >/var/lib/zl-futures-bot/control.json <<'JSON'
{"entry_enabled":true,"emergency_stop":false,"leverage":30,"risk_fraction":0.25,"max_margin_fraction":0.80}
JSON
  chown zl-futures:zl-futures /var/lib/zl-futures-bot/control.json
  chmod 0600 /var/lib/zl-futures-bot/control.json
fi
if test ! -s /var/lib/zl-futures-bot/live-control.json; then
  cat >/var/lib/zl-futures-bot/live-control.json <<'JSON'
{"enabled":false,"revision":0}
JSON
fi
# The directory or ledgers may have been created by an earlier failed root-run
# installation. Make every existing paper/live control and state file readable
# by the dedicated service account while keeping secrets/state private.
chown -R zl-futures:zl-futures /var/lib/zl-futures-bot
chmod 0750 /var/lib/zl-futures-bot
find /var/lib/zl-futures-bot -type d -exec chmod 0750 {} +
find /var/lib/zl-futures-bot -type f -exec chmod 0600 {} +
# Normalize only out-of-range paper sizing fields from any earlier version.
# Preserve entry_enabled and emergency_stop exactly; never clear a safety lock.
python3 - <<'PY'
import json
from pathlib import Path
p=Path('/var/lib/zl-futures-bot/control.json')
c=json.loads(p.read_text(encoding='utf-8'))
if type(c.get('entry_enabled')) is not bool or type(c.get('emergency_stop')) is not bool:
    c['entry_enabled']=False
    c['emergency_stop']=True
valid_leverages=(1,2,3,5,10,15,20,25,30)
if type(c.get('leverage')) is not int or c['leverage'] not in valid_leverages:
    c['leverage']=30
risk=c.get('risk_fraction')
if type(risk) not in (int,float) or isinstance(risk,bool) or abs(float(risk)-0.25)>1e-9:
    c['risk_fraction']=0.25
margin=c.get('max_margin_fraction')
if type(margin) not in (int,float) or isinstance(margin,bool) or not 0.02<=margin<=0.80:
    c['max_margin_fraction']=0.80
required={'entry_enabled','emergency_stop','leverage','risk_fraction','max_margin_fraction'}
if set(c)!=required:
    c={**{'entry_enabled':False,'emergency_stop':True,
          'leverage':30,'risk_fraction':0.015,'max_margin_fraction':0.15},
       **{k:v for k,v in c.items() if k in required}}
tmp=p.with_suffix('.json.tmp')
tmp.write_text(json.dumps(c,separators=(',',':')),encoding='utf-8')
tmp.chmod(0o600)
tmp.replace(p)
print('FUTURES_PAPER_CONTROL_NORMALIZED=true')
print('FUTURES_PAPER_LEVERAGE='+str(c['leverage']))
print('FUTURES_PAPER_ENTRY_ENABLED='+str(c['entry_enabled']).lower())
print('FUTURES_PAPER_EMERGENCY_STOP='+str(c['emergency_stop']).lower())
# The paper profile is explicitly versioned; never silently keep the old 15m/5m/1m strategy.
c['leverage']=30
c['risk_fraction']=0.25
c['max_margin_fraction']=0.80
tmp=p.with_suffix('.json.tmp')
tmp.write_text(json.dumps(c,separators=(',',':')),encoding='utf-8')
tmp.chmod(0o600)
tmp.replace(p)
profile=Path('/var/lib/zl-futures-bot/btcusdc-scalp-profile-v1')
profile.write_text('BTCUSDC_MTF_30M_15M_5M_1M_CROSS_30X_FIXED_25PCT')
print('FUTURES_PROFILE_MIGRATED=BTCUSDC_MTF_30M_15M_5M_1M_CROSS_30X_FIXED_25PCT')

PY
chown -R zl-futures:zl-futures /var/lib/zl-futures-bot
chmod 0750 /var/lib/zl-futures-bot
chown -R root:root /opt/zl-futures-bot/src
chmod -R go-w /opt/zl-futures-bot/src

cat >/etc/systemd/system/zl-futures-bot-paper.service <<'EOF'
[Unit]
Description=ZL BTC/ETH USD(S)-M Perpetual Bot - isolated PAPER mode
StartLimitBurst=5
StartLimitIntervalSec=300
After=network-online.target
Wants=network-online.target
[Service]
Type=simple
User=zl-futures
Group=zl-futures
WorkingDirectory=/opt/zl-futures-bot/src
Environment=MODE=paper
Environment=PORT=13022
Environment=BIND_HOST=127.0.0.1
Environment=PUBLIC_ORIGIN=https://prediction.47-237-135-203.sslip.io
Environment=STATE_FILE=/var/lib/zl-futures-bot/futures-state.json
Environment=KILL_FILE=/var/lib/zl-futures-bot/KILL
Environment=CONTROL_FILE=/var/lib/zl-futures-bot/control.json
Environment=LIVE_CONTROL_FILE=/var/lib/zl-futures-bot/live-control.json
Environment=PAPER_BALANCE=50
Environment=SYMBOLS=BTCUSDC
Environment=LEVERAGE=30
Environment=RISK_FRACTION=0.25
Environment=MAX_MARGIN_FRACTION=0.80
Environment=MAX_DAILY_LOSS_FRACTION=0.08
Environment=PAPER_TAKER_FEE=0.0005
Environment=LOOP_SECONDS=30
ExecStart=/opt/zl-futures-bot/venv/bin/python -u futures-bot-v1/serve.py
Restart=on-failure
RestartSec=10
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
ReadWritePaths=/var/lib/zl-futures-bot
CapabilityBoundingSet=
UMask=0077
MemoryMax=400M
[Install]
WantedBy=multi-user.target
EOF
chmod 0644 /etc/systemd/system/zl-futures-bot-paper.service

# Add the authenticated /perpetual/ path without changing EVENT10's routes.
python3 - <<'PY'
from pathlib import Path
p=Path('/etc/caddy/Caddyfile')
s=p.read_text()
if 'handle_path /perpetual/* {' not in s:
    marker='  handle / {\n    reverse_proxy 127.0.0.1:13020\n  }'
    if marker not in s:
        raise SystemExit('FUTURES_CADDY_EVENT10_FALLBACK_NOT_FOUND')
    route='''  handle /perpetual {
    redir /perpetual/ 308
  }
  handle_path /perpetual/* {
    reverse_proxy 127.0.0.1:13022
  }
'''
    s=s.replace(marker,route+marker,1)
p.write_text(s)
PY
caddy validate --config /etc/caddy/Caddyfile
systemctl daemon-reload
systemctl enable zl-futures-bot-paper.service >/dev/null
systemctl restart zl-futures-bot-paper.service
systemctl reload caddy
echo FUTURES_SERVICE_RESTARTED=true
echo FUTURES_CONTROL_API_ORIGIN=https://prediction.47-237-135-203.sslip.io
echo EVENT10_SERVICES_NOT_RESTARTED=true

ready=0
for attempt in $(seq 1 40); do
  if curl -fsS --connect-timeout 2 --max-time 4 http://127.0.0.1:13022/healthz -o "$STAGE/health.json" 2>/dev/null; then
    ready=1
    break
  fi
  sleep 1
done
test "$ready" = 1 || {
  journalctl -u zl-futures-bot-paper.service -n 40 --no-pager -o cat
  echo FUTURES_LOCAL_HEALTH_FAILED
  exit 31
}
curl -fsS --max-time 8 http://127.0.0.1:13022/status -o "$STAGE/status.json"
if ! python3 - "$STAGE/status.json" <<'PY'
import json,sys
s=json.load(open(sys.argv[1]))
print('FUTURES_STATUS_KEYS='+','.join(sorted(s.keys())))
for key in ('mode','liveTradingEnabled','configuredSymbols','workerRunning','workerError','error','halted'):
    print('FUTURES_STATUS_'+key.upper()+'='+str(s.get(key)))
print('FUTURES_MARKET_STATUS='+str((s.get('marketHealth') or {}).get('status')))
print('FUTURES_MARKET_LAST_ERROR='+str((s.get('marketHealth') or {}).get('lastRequestError')))
print('FUTURES_LATEST_QUOTES_ERROR='+str((s.get('latestPrices') or {}).get('error')))
print('FUTURES_WALLET_STATUS='+str((s.get('futuresWallet') or {}).get('status')))
print('FUTURES_ACCOUNT_VIEW='+str((s.get('preflight') or {}).get('accountView')))
print('FUTURES_PREFLIGHT_BLOCKER='+str((s.get('preflight') or {}).get('blocker')))
print('FUTURES_CONTROL='+str(s.get('control')))
assert s.get('mode')=='paper',s.get('mode')
assert s.get('liveTradingEnabled') is False,s.get('liveTradingEnabled')
assert s.get('configuredSymbols')==['BTCUSDC']
assert isinstance(s.get('workerRunning'),bool)
c=s.get('control') or {}
assert c.get('emergency_stop') is False
assert c.get('entry_enabled') is True
blocker=(s.get('preflight') or {}).get('blocker')
assert blocker not in ('existing_positions_or_hedge_mode','existing_account_positions'),blocker
print('FUTURES_LOCAL_HEALTH_OK=true')
print('FUTURES_MODE=paper')
print('FUTURES_LIVE_ORDER_SWITCH=false')
print('FUTURES_WORKER_RUNNING='+str(s.get('workerRunning')).lower())
print('FUTURES_SYMBOLS=BTCUSDC')
PY
then
  echo FUTURES_SERVICE_STATUS_DIAGNOSTICS_BEGIN
  systemctl is-active zl-futures-bot-paper.service || true
  journalctl -u zl-futures-bot-paper.service --since "8 minutes ago" --no-pager -o cat | tail -n 35 || true
  echo FUTURES_SERVICE_STATUS_DIAGNOSTICS_END
  exit 32
fi
echo FUTURES_NEW_SERVER_INSTALL_COMPLETE=true
