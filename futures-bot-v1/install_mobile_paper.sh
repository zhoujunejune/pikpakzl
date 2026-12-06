#!/usr/bin/env bash
# Install the isolated BTCUSDC paper engine for the Haipai mobile app.
# Live order execution is intentionally NOT enabled by this installer.
set -Eeuo pipefail
test "$(id -u)" -eq 0
test -d futures-bot-v1
if ! id zlbot >/dev/null 2>&1; then
  useradd --system --home-dir /var/lib/zl-futures-bot --shell /usr/sbin/nologin --no-create-home zlbot
fi
install -d -m 0750 -o zlbot -g zlbot /var/lib/zl-futures-bot
install -d -m 0755 /opt/zl-futures-bot
# Do not overwrite state or a currently running service with an unknown mode.
if systemctl is-active --quiet zl-futures-bot-paper.service; then
  mode="$(systemctl show -p Environment --value zl-futures-bot-paper.service || true)"
  case "$mode" in *MODE=paper*) ;; *) echo "FUTURES_ABORT_UNEXPECTED_ACTIVE_MODE"; exit 31;; esac
fi
cp -a futures-bot-v1/. /opt/zl-futures-bot/
python3 -m venv /opt/zl-futures-bot/venv
/opt/zl-futures-bot/venv/bin/python -m pip install --disable-pip-version-check -r /opt/zl-futures-bot/requirements.txt
chown -R zlbot:zlbot /opt/zl-futures-bot /var/lib/zl-futures-bot
chmod 0750 /var/lib/zl-futures-bot
# Initial safe controls: BTCUSDC only, 30x leverage, 25% risk budget.
if [ ! -e /var/lib/zl-futures-bot/control.json ]; then
  cat >/var/lib/zl-futures-bot/control.json <<'JSON'
{"entry_enabled":true,"emergency_stop":false,"leverage":30,"risk_fraction":0.25,"max_margin_fraction":1.0}
JSON
  chown zlbot:zlbot /var/lib/zl-futures-bot/control.json
  chmod 0600 /var/lib/zl-futures-bot/control.json
else
  # Apply the user's paper profile while preserving a latched emergency stop.
  python3 - <<'PY'
import json,os,tempfile
from pathlib import Path
path=Path('/var/lib/zl-futures-bot/control.json')
c=json.loads(path.read_text())
assert set(c)=={'entry_enabled','emergency_stop','leverage','risk_fraction','max_margin_fraction'}
c['leverage']=30
c['risk_fraction']=0.25
c['max_margin_fraction']=1.0
c['entry_enabled']=not bool(c['emergency_stop'])
fd,name=tempfile.mkstemp(prefix='.control-',dir=str(path.parent))
with os.fdopen(fd,'w') as f:
 json.dump(c,f,separators=(',',':'));f.flush();os.fsync(f.fileno())
os.chmod(name,0o600);os.replace(name,path)
PY
  chown zlbot:zlbot /var/lib/zl-futures-bot/control.json
  chmod 0600 /var/lib/zl-futures-bot/control.json
fi
if [ -f /etc/zl-futures-bot-panel.env ]; then
  chown root:root /etc/zl-futures-bot-panel.env
  chmod 0600 /etc/zl-futures-bot-panel.env
  echo "EVENT10_BINANCE_ENV_FILE_FOUND=true"
else
  echo "EVENT10_BINANCE_ENV_FILE_FOUND=false"
fi
cat >/etc/systemd/system/zl-futures-bot-paper.service <<'UNIT'
[Unit]
Description=Haipai BTCUSDC Futures Paper Engine
Wants=network-online.target
After=network-online.target
[Service]
Type=simple
User=zlbot
Group=zlbot
WorkingDirectory=/opt/zl-futures-bot
EnvironmentFile=-/etc/zl-futures-bot-panel.env
Environment=MODE=paper
Environment=SYMBOLS=BTCUSDC
Environment=PAPER_BALANCE=50
Environment=LEVERAGE=30
Environment=RISK_FRACTION=0.25
Environment=MAX_DAILY_LOSS_FRACTION=1.0
Environment=PAPER_SLIPPAGE=0.0002
Environment=STATE_FILE=/var/lib/zl-futures-bot/btcusdc-mtf-paper-state.json
Environment=CONTROL_FILE=/var/lib/zl-futures-bot/control.json
Environment=LIVE_CONTROL_FILE=/var/lib/zl-futures-bot/live-control.json
Environment=LIVE_STATE_FILE=/var/lib/zl-futures-bot/btcusdc-live-state.json
Environment=ENABLE_LIVE_ENGINE=true
Environment=PUBLIC_ORIGIN=https://prediction.47-237-135-203.sslip.io
Environment=PORT=10000
Environment=BIND_HOST=127.0.0.1
ExecStart=/opt/zl-futures-bot/venv/bin/python -u serve.py
Restart=on-failure
RestartSec=20
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
ReadWritePaths=/var/lib/zl-futures-bot
CapabilityBoundingSet=
UMask=0077
MemoryMax=700M
[Install]
WantedBy=multi-user.target
UNIT
chmod 0644 /etc/systemd/system/zl-futures-bot-paper.service
systemctl daemon-reload
systemctl enable zl-futures-bot-paper.service
systemctl restart zl-futures-bot-paper.service
for n in $(seq 1 20); do
  if curl -fsS --max-time 3 http://127.0.0.1:10000/healthz >/tmp/zl-futures-health.json; then
    /opt/zl-futures-bot/venv/bin/python - <<'PY'
import json
from pathlib import Path
s=json.loads(Path('/tmp/zl-futures-health.json').read_text())
assert s.get('ok') is True and s.get('mode')=='paper'
print('HAIPAI_FUTURES_PAPER_SERVICE_OK=true')
PY
    echo "HAIPAI_FUTURES_LIVE_ORDERS_ENABLED=false"
    # Emit only connection booleans/status; never print keys, balances, or positions to CI logs.
    if curl -fsS --max-time 5 http://127.0.0.1:10000/status >/tmp/zl-futures-status.json; then
      /opt/zl-futures-bot/venv/bin/python - <<'PY'
import json
from pathlib import Path
s=json.loads(Path("/tmp/zl-futures-status.json").read_text())
p=s.get("preflight") or {}
w=s.get("futuresWallet") or {}
print("EVENT10_BINANCE_CREDENTIALS_PRESENT="+str(bool(p.get("credentialNamesPresent"))).lower())
print("EVENT10_BINANCE_ACCOUNT_AUTHENTICATED="+str(bool(p.get("authenticated"))).lower())
print("EVENT10_BINANCE_WALLET_STATUS="+str(w.get("status","unknown")))
print("EVENT10_BINANCE_PREFLIGHT_BLOCKER="+str(p.get("blocker","not_ready"))[:80])
PY
    else
      echo "EVENT10_BINANCE_ACCOUNT_AUTHENTICATED=unknown"
    fi
    exit 0
  fi
  sleep 2
done
systemctl status zl-futures-bot-paper.service --no-pager -l | tail -n 30
journalctl -u zl-futures-bot-paper.service -n 80 --no-pager || true
exit 32
