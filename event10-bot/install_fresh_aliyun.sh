#!/usr/bin/env bash
set -Eeuo pipefail
exec 2>&1
test "$(id -u)" -eq 0
[[ "${APP_SHA:-}" =~ ^[0-9a-f]{40}$ ]]
[[ "${#PANEL_HASH}" -eq 60 ]] || { echo EVENT10_PANEL_HASH_LENGTH_INVALID; exit 2; }
echo EVENT10_PRECHECKS_OK=true
HOST="prediction.47-237-135-203.sslip.io"
BASE="https://${HOST}"
STAGE="$(mktemp -d /tmp/zl-event10-fresh.XXXXXXXX)"

echo EVENT10_TARGET_HOST="$HOST"
echo EVENT10_SOURCE_SHA="$APP_SHA"

export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y ca-certificates curl gnupg python3
echo EVENT10_BASE_PACKAGES_READY=true
# Install the official signed Node.js 22 LTS binary (avoid third-party apt setup scripts).
apt-get install -y xz-utils
arch="$(uname -m)"
case "$arch" in
  x86_64) node_arch="x64" ;;
  aarch64) node_arch="arm64" ;;
  *) echo EVENT10_UNSUPPORTED_ARCH="$arch"; exit 22 ;;
esac
node_version="22.23.5"
node_file="node-v${node_version}-linux-${node_arch}.tar.xz"
curl -fsSL --retry 3 --max-time 120 "https://nodejs.org/dist/v${node_version}/${node_file}" -o "$STAGE/${node_file}"
curl -fsSL --retry 3 --max-time 60 "https://nodejs.org/dist/v${node_version}/SHASUMS256.txt" -o "$STAGE/SHASUMS256.txt"
grep " ${node_file}$" "$STAGE/SHASUMS256.txt" | (cd "$STAGE" && sha256sum -c -)
tar -xJf "$STAGE/${node_file}" -C /opt
ln -sfn "/opt/node-v${node_version}-linux-${node_arch}" /opt/zl-node22
ln -sfn /opt/zl-node22/bin/node /usr/local/bin/node
ln -sfn /opt/zl-node22/bin/node /usr/bin/node
node --version | grep -E '^v22\\.'
echo EVENT10_NODE_VERSION_OK=true

# Caddy supplies HTTPS and Basic Auth. No other bots or reverse proxies are touched.
install -d -m 0755 /etc/apt/keyrings
curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/gpg.key | gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt -o /etc/apt/sources.list.d/caddy-stable.list
apt-get update -y
apt-get install -y caddy
echo EVENT10_CADDY_INSTALLED=true

if ! id zl-event10 >/dev/null 2>&1;then
  useradd --system --home-dir /nonexistent --shell /usr/sbin/nologin zl-event10
fi
install -d -o root -g zl-event10 -m 0750 /opt/zl-event10
install -d -o zl-event10 -g zl-event10 -m 0750 /var/lib/zl-event10 /var/lib/zl-event10-stream

FILES="server.mjs manual-engine.mjs pure-signal.mjs pure-signal-v19.mjs multi-timeframe-trend.mjs v7-reversal-review.mjs panel.html readonly-candles.mjs microstructure-signals.mjs market-enrichment.mjs price-structure.mjs chinese-display.mjs trade-stream-collector.mjs server.test.mjs v23-reversal-quality.test.mjs v7-reversal-review.test.mjs alert-watch.test.mjs microstructure-signals.test.mjs market-enrichment.test.mjs decision-review.test.mjs compact-evidence.test.mjs price-structure.test.mjs trade-stream-collector.test.mjs ui-layout.test.mjs chinese-display.test.mjs"
for f in $FILES;do
  curl -fsSL --retry 3 --max-time 35 "https://raw.githubusercontent.com/zhoujunejune/pikpakzl/$APP_SHA/event10-bot/$f" -o "$STAGE/$f"
  install -o root -g zl-event10 -m 0640 "$STAGE/$f" "/opt/zl-event10/$f"
done

NODE=/usr/bin/node
for f in server.mjs manual-engine.mjs pure-signal.mjs pure-signal-v19.mjs multi-timeframe-trend.mjs readonly-candles.mjs microstructure-signals.mjs market-enrichment.mjs price-structure.mjs chinese-display.mjs trade-stream-collector.mjs;do
  "$NODE" --check "/opt/zl-event10/$f"
done
"$NODE" --test /opt/zl-event10/v23-reversal-quality.test.mjs /opt/zl-event10/alert-watch.test.mjs /opt/zl-event10/microstructure-signals.test.mjs
echo EVENT10_CODE_AND_TESTS_OK=true

cat >/etc/systemd/system/zl-event10-signal.service <<'EOF'
[Unit]
Description=Haipai BTC 10-minute Event Contract Signal Engine (rule-only)
After=network-online.target
Wants=network-online.target
[Service]
Type=simple
User=zl-event10
Group=zl-event10
Environment=NODE_ENV=production
Environment=EVENT10_PORT=13020
Environment=EVENT10_STATE_FILE=/var/lib/zl-event10/manual-sessions-v2.json
Environment=EVENT10_ALERT_RECEIPTS_FILE=/var/lib/zl-event10/alert-receipts-v1.ndjson
ExecStart=/usr/bin/node /opt/zl-event10/server.mjs
Restart=always
RestartSec=3
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
ReadWritePaths=/var/lib/zl-event10
[Install]
WantedBy=multi-user.target
EOF

cat >/etc/systemd/system/zl-event10-trade-stream.service <<'EOF'
[Unit]
Description=Haipai EVENT10 Binance USD-M public aggregate trade recorder
After=network-online.target
Wants=network-online.target
[Service]
Type=simple
User=zl-event10
Group=zl-event10
Environment=EVENT10_STREAM_PORT=13021
Environment=EVENT10_STREAM_STATE=/var/lib/zl-event10-stream
ExecStart=/usr/bin/node --experimental-websocket /opt/zl-event10/trade-stream-collector.mjs
Restart=always
RestartSec=3
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
ReadWritePaths=/var/lib/zl-event10-stream
[Install]
WantedBy=multi-user.target
EOF

cat >/etc/caddy/Caddyfile <<EOF
${HOST} {
  encode zstd gzip
  basic_auth {
    zl ${PANEL_HASH}
  }
  handle_path /event10/* {
    reverse_proxy 127.0.0.1:13020
  }
  handle /api/* {
    reverse_proxy 127.0.0.1:13020
  }
  handle /healthz {
    reverse_proxy 127.0.0.1:13020
  }
  handle / {
    reverse_proxy 127.0.0.1:13020
  }
}
EOF
caddy validate --config /etc/caddy/Caddyfile
systemctl daemon-reload
systemctl enable --now zl-event10-signal.service zl-event10-trade-stream.service caddy.service
systemctl restart zl-event10-signal.service zl-event10-trade-stream.service
systemctl reload caddy

ready=0
for i in $(seq 1 40);do
  if curl -fsS --max-time 3 http://127.0.0.1:13020/healthz -o "$STAGE/health.json" 2>/dev/null;then ready=1;break;fi
  sleep 1
done
test "$ready" = 1 || { journalctl -u zl-event10-signal -n 40 --no-pager -o cat; exit 41; }

python3 - "$STAGE/health.json" <<'PY'
import json,sys
d=json.load(open(sys.argv[1]))
assert d.get("ok") is True, d
print("EVENT10_LOCAL_HEALTH_OK=true")
PY
curl -fsS --max-time 5 http://127.0.0.1:13020/api/status -o "$STAGE/status.json"
python3 - "$STAGE/status.json" <<'PY'
import json,sys
s=json.load(open(sys.argv[1]))
assert s.get("autoTradingEnabled") is False
assert s.get("executionAvailable") is False
assert s.get("modelCalls")==0
assert s.get("thinkingMode")=="disabled"
assert s.get("decisionReviewVersion")=="EVENT10_MIDRANGE_REBOUND_CALIBRATION_V40_20261115"
assert s.get("autoSignalEnabled") is True
print("EVENT10_RULE_ONLY_RUNTIME_OK=true")
print("EVENT10_STRATEGY_VERSION="+str(s.get("decisionReviewVersion")))
print("EVENT10_AUTO_SIGNAL_ENABLED="+str(s.get("autoSignalEnabled")))
print("EVENT10_REAL_TRADING_DISABLED=true")
PY

stream_ready=0
for i in $(seq 1 40);do
  if curl -fsS --max-time 3 http://127.0.0.1:13021/api/health -o "$STAGE/stream.json" 2>/dev/null;then
    if python3 - "$STAGE/stream.json" <<'PY'
import json,sys
d=json.load(open(sys.argv[1]))
raise SystemExit(0 if d.get("connected") is True and int(d.get("totalSinceProcessStart") or 0)>=2 else 1)
PY
    then stream_ready=1;break;fi
  fi
  sleep 1
done
test "$stream_ready" = 1 || { journalctl -u zl-event10-trade-stream -n 40 --no-pager -o cat; exit 51; }
echo EVENT10_PUBLIC_TRADE_STREAM_CONNECTED=true

# Confirm Caddy route and authentication challenge locally; external TLS is verified by Actions.
code=$(curl -k -sS --max-time 8 -o /dev/null -w '%{http_code}' --resolve "$HOST:443:127.0.0.1" "https://$HOST/event10/")
test "$code" = 401 || { echo EVENT10_AUTH_ROUTE_BAD_STATUS="$code"; exit 61; }
echo EVENT10_AUTH_ROUTE_READY=true
echo EVENT10_FRESH_INSTALL_COMPLETE=true
rm -rf "$STAGE"
*|'$2b
HOST="prediction.47-237-135-203.sslip.io"
BASE="https://${HOST}"
STAGE="$(mktemp -d /tmp/zl-event10-fresh.XXXXXXXX)"
trap 'rm -rf "$STAGE"' EXIT

echo EVENT10_TARGET_HOST="$HOST"
echo EVENT10_SOURCE_SHA="$APP_SHA"

export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y ca-certificates curl gnupg python3
# Node.js 22 LTS for built-in fetch, AbortSignal.timeout and WebSocket support.
curl -fsSL https://deb.nodesource.com/setup_22.x | bash -
apt-get install -y nodejs
node --version | grep -E '^v22\.'

# Caddy supplies HTTPS and Basic Auth. No other bots or reverse proxies are touched.
install -d -m 0755 /etc/apt/keyrings
curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/gpg.key | gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt -o /etc/apt/sources.list.d/caddy-stable.list
apt-get update -y
apt-get install -y caddy

if ! id zl-event10 >/dev/null 2>&1;then
  useradd --system --home-dir /nonexistent --shell /usr/sbin/nologin zl-event10
fi
install -d -o root -g zl-event10 -m 0750 /opt/zl-event10
install -d -o zl-event10 -g zl-event10 -m 0750 /var/lib/zl-event10 /var/lib/zl-event10-stream

FILES="server.mjs manual-engine.mjs pure-signal.mjs pure-signal-v19.mjs multi-timeframe-trend.mjs v7-reversal-review.mjs panel.html readonly-candles.mjs microstructure-signals.mjs market-enrichment.mjs price-structure.mjs chinese-display.mjs trade-stream-collector.mjs server.test.mjs v23-reversal-quality.test.mjs v7-reversal-review.test.mjs alert-watch.test.mjs microstructure-signals.test.mjs market-enrichment.test.mjs decision-review.test.mjs compact-evidence.test.mjs price-structure.test.mjs trade-stream-collector.test.mjs ui-layout.test.mjs chinese-display.test.mjs"
for f in $FILES;do
  curl -fsSL --retry 3 --max-time 35 "https://raw.githubusercontent.com/zhoujunejune/pikpakzl/$APP_SHA/event10-bot/$f" -o "$STAGE/$f"
  install -o root -g zl-event10 -m 0640 "$STAGE/$f" "/opt/zl-event10/$f"
done

NODE=/usr/bin/node
for f in server.mjs manual-engine.mjs pure-signal.mjs pure-signal-v19.mjs multi-timeframe-trend.mjs readonly-candles.mjs microstructure-signals.mjs market-enrichment.mjs price-structure.mjs chinese-display.mjs trade-stream-collector.mjs;do
  "$NODE" --check "/opt/zl-event10/$f"
done
"$NODE" --test /opt/zl-event10/v23-reversal-quality.test.mjs /opt/zl-event10/alert-watch.test.mjs /opt/zl-event10/microstructure-signals.test.mjs
echo EVENT10_CODE_AND_TESTS_OK=true

cat >/etc/systemd/system/zl-event10-signal.service <<'EOF'
[Unit]
Description=Haipai BTC 10-minute Event Contract Signal Engine (rule-only)
After=network-online.target
Wants=network-online.target
[Service]
Type=simple
User=zl-event10
Group=zl-event10
Environment=NODE_ENV=production
Environment=EVENT10_PORT=13020
Environment=EVENT10_STATE_FILE=/var/lib/zl-event10/manual-sessions-v2.json
Environment=EVENT10_ALERT_RECEIPTS_FILE=/var/lib/zl-event10/alert-receipts-v1.ndjson
ExecStart=/usr/bin/node /opt/zl-event10/server.mjs
Restart=always
RestartSec=3
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
ReadWritePaths=/var/lib/zl-event10
[Install]
WantedBy=multi-user.target
EOF

cat >/etc/systemd/system/zl-event10-trade-stream.service <<'EOF'
[Unit]
Description=Haipai EVENT10 Binance USD-M public aggregate trade recorder
After=network-online.target
Wants=network-online.target
[Service]
Type=simple
User=zl-event10
Group=zl-event10
Environment=EVENT10_STREAM_PORT=13021
Environment=EVENT10_STREAM_STATE=/var/lib/zl-event10-stream
ExecStart=/usr/bin/node --experimental-websocket /opt/zl-event10/trade-stream-collector.mjs
Restart=always
RestartSec=3
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
ReadWritePaths=/var/lib/zl-event10-stream
[Install]
WantedBy=multi-user.target
EOF

cat >/etc/caddy/Caddyfile <<EOF
${HOST} {
  encode zstd gzip
  basic_auth {
    zl ${PANEL_HASH}
  }
  handle_path /event10/* {
    reverse_proxy 127.0.0.1:13020
  }
  handle /api/* {
    reverse_proxy 127.0.0.1:13020
  }
  handle /healthz {
    reverse_proxy 127.0.0.1:13020
  }
  handle / {
    reverse_proxy 127.0.0.1:13020
  }
}
EOF
caddy validate --config /etc/caddy/Caddyfile
systemctl daemon-reload
systemctl enable --now zl-event10-signal.service zl-event10-trade-stream.service caddy.service
systemctl restart zl-event10-signal.service zl-event10-trade-stream.service
systemctl reload caddy

ready=0
for i in $(seq 1 40);do
  if curl -fsS --max-time 3 http://127.0.0.1:13020/healthz -o "$STAGE/health.json" 2>/dev/null;then ready=1;break;fi
  sleep 1
done
test "$ready" = 1 || { journalctl -u zl-event10-signal -n 40 --no-pager -o cat; exit 41; }

python3 - "$STAGE/health.json" <<'PY'
import json,sys
d=json.load(open(sys.argv[1]))
assert d.get("ok") is True, d
print("EVENT10_LOCAL_HEALTH_OK=true")
PY
curl -fsS --max-time 5 http://127.0.0.1:13020/api/status -o "$STAGE/status.json"
python3 - "$STAGE/status.json" <<'PY'
import json,sys
s=json.load(open(sys.argv[1]))
assert s.get("autoTradingEnabled") is False
assert s.get("executionAvailable") is False
assert s.get("modelCalls")==0
assert s.get("thinkingMode")=="disabled"
assert s.get("decisionReviewVersion")=="EVENT10_MIDRANGE_REBOUND_CALIBRATION_V40_20261115"
assert s.get("autoSignalEnabled") is True
print("EVENT10_RULE_ONLY_RUNTIME_OK=true")
print("EVENT10_STRATEGY_VERSION="+str(s.get("decisionReviewVersion")))
print("EVENT10_AUTO_SIGNAL_ENABLED="+str(s.get("autoSignalEnabled")))
print("EVENT10_REAL_TRADING_DISABLED=true")
PY

stream_ready=0
for i in $(seq 1 40);do
  if curl -fsS --max-time 3 http://127.0.0.1:13021/api/health -o "$STAGE/stream.json" 2>/dev/null;then
    if python3 - "$STAGE/stream.json" <<'PY'
import json,sys
d=json.load(open(sys.argv[1]))
raise SystemExit(0 if d.get("connected") is True and int(d.get("totalSinceProcessStart") or 0)>=2 else 1)
PY
    then stream_ready=1;break;fi
  fi
  sleep 1
done
test "$stream_ready" = 1 || { journalctl -u zl-event10-trade-stream -n 40 --no-pager -o cat; exit 51; }
echo EVENT10_PUBLIC_TRADE_STREAM_CONNECTED=true

# Confirm Caddy route and authentication challenge locally; external TLS is verified by Actions.
code=$(curl -k -sS --max-time 8 -o /dev/null -w '%{http_code}' --resolve "$HOST:443:127.0.0.1" "https://$HOST/event10/")
test "$code" = 401 || { echo EVENT10_AUTH_ROUTE_BAD_STATUS="$code"; exit 61; }
echo EVENT10_AUTH_ROUTE_READY=true
echo EVENT10_FRESH_INSTALL_COMPLETE=true
*|'$2y
HOST="prediction.47-237-135-203.sslip.io"
BASE="https://${HOST}"
STAGE="$(mktemp -d /tmp/zl-event10-fresh.XXXXXXXX)"
trap 'rm -rf "$STAGE"' EXIT

echo EVENT10_TARGET_HOST="$HOST"
echo EVENT10_SOURCE_SHA="$APP_SHA"

export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y ca-certificates curl gnupg python3
# Node.js 22 LTS for built-in fetch, AbortSignal.timeout and WebSocket support.
curl -fsSL https://deb.nodesource.com/setup_22.x | bash -
apt-get install -y nodejs
node --version | grep -E '^v22\.'

# Caddy supplies HTTPS and Basic Auth. No other bots or reverse proxies are touched.
install -d -m 0755 /etc/apt/keyrings
curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/gpg.key | gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt -o /etc/apt/sources.list.d/caddy-stable.list
apt-get update -y
apt-get install -y caddy

if ! id zl-event10 >/dev/null 2>&1;then
  useradd --system --home-dir /nonexistent --shell /usr/sbin/nologin zl-event10
fi
install -d -o root -g zl-event10 -m 0750 /opt/zl-event10
install -d -o zl-event10 -g zl-event10 -m 0750 /var/lib/zl-event10 /var/lib/zl-event10-stream

FILES="server.mjs manual-engine.mjs pure-signal.mjs pure-signal-v19.mjs multi-timeframe-trend.mjs v7-reversal-review.mjs panel.html readonly-candles.mjs microstructure-signals.mjs market-enrichment.mjs price-structure.mjs chinese-display.mjs trade-stream-collector.mjs server.test.mjs v23-reversal-quality.test.mjs v7-reversal-review.test.mjs alert-watch.test.mjs microstructure-signals.test.mjs market-enrichment.test.mjs decision-review.test.mjs compact-evidence.test.mjs price-structure.test.mjs trade-stream-collector.test.mjs ui-layout.test.mjs chinese-display.test.mjs"
for f in $FILES;do
  curl -fsSL --retry 3 --max-time 35 "https://raw.githubusercontent.com/zhoujunejune/pikpakzl/$APP_SHA/event10-bot/$f" -o "$STAGE/$f"
  install -o root -g zl-event10 -m 0640 "$STAGE/$f" "/opt/zl-event10/$f"
done

NODE=/usr/bin/node
for f in server.mjs manual-engine.mjs pure-signal.mjs pure-signal-v19.mjs multi-timeframe-trend.mjs readonly-candles.mjs microstructure-signals.mjs market-enrichment.mjs price-structure.mjs chinese-display.mjs trade-stream-collector.mjs;do
  "$NODE" --check "/opt/zl-event10/$f"
done
"$NODE" --test /opt/zl-event10/v23-reversal-quality.test.mjs /opt/zl-event10/alert-watch.test.mjs /opt/zl-event10/microstructure-signals.test.mjs
echo EVENT10_CODE_AND_TESTS_OK=true

cat >/etc/systemd/system/zl-event10-signal.service <<'EOF'
[Unit]
Description=Haipai BTC 10-minute Event Contract Signal Engine (rule-only)
After=network-online.target
Wants=network-online.target
[Service]
Type=simple
User=zl-event10
Group=zl-event10
Environment=NODE_ENV=production
Environment=EVENT10_PORT=13020
Environment=EVENT10_STATE_FILE=/var/lib/zl-event10/manual-sessions-v2.json
Environment=EVENT10_ALERT_RECEIPTS_FILE=/var/lib/zl-event10/alert-receipts-v1.ndjson
ExecStart=/usr/bin/node /opt/zl-event10/server.mjs
Restart=always
RestartSec=3
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
ReadWritePaths=/var/lib/zl-event10
[Install]
WantedBy=multi-user.target
EOF

cat >/etc/systemd/system/zl-event10-trade-stream.service <<'EOF'
[Unit]
Description=Haipai EVENT10 Binance USD-M public aggregate trade recorder
After=network-online.target
Wants=network-online.target
[Service]
Type=simple
User=zl-event10
Group=zl-event10
Environment=EVENT10_STREAM_PORT=13021
Environment=EVENT10_STREAM_STATE=/var/lib/zl-event10-stream
ExecStart=/usr/bin/node --experimental-websocket /opt/zl-event10/trade-stream-collector.mjs
Restart=always
RestartSec=3
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
ReadWritePaths=/var/lib/zl-event10-stream
[Install]
WantedBy=multi-user.target
EOF

cat >/etc/caddy/Caddyfile <<EOF
${HOST} {
  encode zstd gzip
  basic_auth {
    zl ${PANEL_HASH}
  }
  handle_path /event10/* {
    reverse_proxy 127.0.0.1:13020
  }
  handle /api/* {
    reverse_proxy 127.0.0.1:13020
  }
  handle /healthz {
    reverse_proxy 127.0.0.1:13020
  }
  handle / {
    reverse_proxy 127.0.0.1:13020
  }
}
EOF
caddy validate --config /etc/caddy/Caddyfile
systemctl daemon-reload
systemctl enable --now zl-event10-signal.service zl-event10-trade-stream.service caddy.service
systemctl restart zl-event10-signal.service zl-event10-trade-stream.service
systemctl reload caddy

ready=0
for i in $(seq 1 40);do
  if curl -fsS --max-time 3 http://127.0.0.1:13020/healthz -o "$STAGE/health.json" 2>/dev/null;then ready=1;break;fi
  sleep 1
done
test "$ready" = 1 || { journalctl -u zl-event10-signal -n 40 --no-pager -o cat; exit 41; }

python3 - "$STAGE/health.json" <<'PY'
import json,sys
d=json.load(open(sys.argv[1]))
assert d.get("ok") is True, d
print("EVENT10_LOCAL_HEALTH_OK=true")
PY
curl -fsS --max-time 5 http://127.0.0.1:13020/api/status -o "$STAGE/status.json"
python3 - "$STAGE/status.json" <<'PY'
import json,sys
s=json.load(open(sys.argv[1]))
assert s.get("autoTradingEnabled") is False
assert s.get("executionAvailable") is False
assert s.get("modelCalls")==0
assert s.get("thinkingMode")=="disabled"
assert s.get("decisionReviewVersion")=="EVENT10_MIDRANGE_REBOUND_CALIBRATION_V40_20261115"
assert s.get("autoSignalEnabled") is True
print("EVENT10_RULE_ONLY_RUNTIME_OK=true")
print("EVENT10_STRATEGY_VERSION="+str(s.get("decisionReviewVersion")))
print("EVENT10_AUTO_SIGNAL_ENABLED="+str(s.get("autoSignalEnabled")))
print("EVENT10_REAL_TRADING_DISABLED=true")
PY

stream_ready=0
for i in $(seq 1 40);do
  if curl -fsS --max-time 3 http://127.0.0.1:13021/api/health -o "$STAGE/stream.json" 2>/dev/null;then
    if python3 - "$STAGE/stream.json" <<'PY'
import json,sys
d=json.load(open(sys.argv[1]))
raise SystemExit(0 if d.get("connected") is True and int(d.get("totalSinceProcessStart") or 0)>=2 else 1)
PY
    then stream_ready=1;break;fi
  fi
  sleep 1
done
test "$stream_ready" = 1 || { journalctl -u zl-event10-trade-stream -n 40 --no-pager -o cat; exit 51; }
echo EVENT10_PUBLIC_TRADE_STREAM_CONNECTED=true

# Confirm Caddy route and authentication challenge locally; external TLS is verified by Actions.
code=$(curl -k -sS --max-time 8 -o /dev/null -w '%{http_code}' --resolve "$HOST:443:127.0.0.1" "https://$HOST/event10/")
test "$code" = 401 || { echo EVENT10_AUTH_ROUTE_BAD_STATUS="$code"; exit 61; }
echo EVENT10_AUTH_ROUTE_READY=true
echo EVENT10_FRESH_INSTALL_COMPLETE=true
*) ;;
  *) echo EVENT10_PANEL_HASH_FORMAT_INVALID; exit 2 ;;
esac
[[ "${#PANEL_HASH}" -eq 60 ]] || { echo EVENT10_PANEL_HASH_LENGTH_INVALID; exit 2; }
echo EVENT10_PRECHECKS_OK=true
HOST="prediction.47-237-135-203.sslip.io"
BASE="https://${HOST}"
STAGE="$(mktemp -d /tmp/zl-event10-fresh.XXXXXXXX)"
trap 'rm -rf "$STAGE"' EXIT

echo EVENT10_TARGET_HOST="$HOST"
echo EVENT10_SOURCE_SHA="$APP_SHA"

export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y ca-certificates curl gnupg python3
# Node.js 22 LTS for built-in fetch, AbortSignal.timeout and WebSocket support.
curl -fsSL https://deb.nodesource.com/setup_22.x | bash -
apt-get install -y nodejs
node --version | grep -E '^v22\.'

# Caddy supplies HTTPS and Basic Auth. No other bots or reverse proxies are touched.
install -d -m 0755 /etc/apt/keyrings
curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/gpg.key | gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt -o /etc/apt/sources.list.d/caddy-stable.list
apt-get update -y
apt-get install -y caddy

if ! id zl-event10 >/dev/null 2>&1;then
  useradd --system --home-dir /nonexistent --shell /usr/sbin/nologin zl-event10
fi
install -d -o root -g zl-event10 -m 0750 /opt/zl-event10
install -d -o zl-event10 -g zl-event10 -m 0750 /var/lib/zl-event10 /var/lib/zl-event10-stream

FILES="server.mjs manual-engine.mjs pure-signal.mjs pure-signal-v19.mjs multi-timeframe-trend.mjs v7-reversal-review.mjs panel.html readonly-candles.mjs microstructure-signals.mjs market-enrichment.mjs price-structure.mjs chinese-display.mjs trade-stream-collector.mjs server.test.mjs v23-reversal-quality.test.mjs v7-reversal-review.test.mjs alert-watch.test.mjs microstructure-signals.test.mjs market-enrichment.test.mjs decision-review.test.mjs compact-evidence.test.mjs price-structure.test.mjs trade-stream-collector.test.mjs ui-layout.test.mjs chinese-display.test.mjs"
for f in $FILES;do
  curl -fsSL --retry 3 --max-time 35 "https://raw.githubusercontent.com/zhoujunejune/pikpakzl/$APP_SHA/event10-bot/$f" -o "$STAGE/$f"
  install -o root -g zl-event10 -m 0640 "$STAGE/$f" "/opt/zl-event10/$f"
done

NODE=/usr/bin/node
for f in server.mjs manual-engine.mjs pure-signal.mjs pure-signal-v19.mjs multi-timeframe-trend.mjs readonly-candles.mjs microstructure-signals.mjs market-enrichment.mjs price-structure.mjs chinese-display.mjs trade-stream-collector.mjs;do
  "$NODE" --check "/opt/zl-event10/$f"
done
"$NODE" --test /opt/zl-event10/v23-reversal-quality.test.mjs /opt/zl-event10/alert-watch.test.mjs /opt/zl-event10/microstructure-signals.test.mjs
echo EVENT10_CODE_AND_TESTS_OK=true

cat >/etc/systemd/system/zl-event10-signal.service <<'EOF'
[Unit]
Description=Haipai BTC 10-minute Event Contract Signal Engine (rule-only)
After=network-online.target
Wants=network-online.target
[Service]
Type=simple
User=zl-event10
Group=zl-event10
Environment=NODE_ENV=production
Environment=EVENT10_PORT=13020
Environment=EVENT10_STATE_FILE=/var/lib/zl-event10/manual-sessions-v2.json
Environment=EVENT10_ALERT_RECEIPTS_FILE=/var/lib/zl-event10/alert-receipts-v1.ndjson
ExecStart=/usr/bin/node /opt/zl-event10/server.mjs
Restart=always
RestartSec=3
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
ReadWritePaths=/var/lib/zl-event10
[Install]
WantedBy=multi-user.target
EOF

cat >/etc/systemd/system/zl-event10-trade-stream.service <<'EOF'
[Unit]
Description=Haipai EVENT10 Binance USD-M public aggregate trade recorder
After=network-online.target
Wants=network-online.target
[Service]
Type=simple
User=zl-event10
Group=zl-event10
Environment=EVENT10_STREAM_PORT=13021
Environment=EVENT10_STREAM_STATE=/var/lib/zl-event10-stream
ExecStart=/usr/bin/node --experimental-websocket /opt/zl-event10/trade-stream-collector.mjs
Restart=always
RestartSec=3
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
ReadWritePaths=/var/lib/zl-event10-stream
[Install]
WantedBy=multi-user.target
EOF

cat >/etc/caddy/Caddyfile <<EOF
${HOST} {
  encode zstd gzip
  basic_auth {
    zl ${PANEL_HASH}
  }
  handle_path /event10/* {
    reverse_proxy 127.0.0.1:13020
  }
  handle /api/* {
    reverse_proxy 127.0.0.1:13020
  }
  handle /healthz {
    reverse_proxy 127.0.0.1:13020
  }
  handle / {
    reverse_proxy 127.0.0.1:13020
  }
}
EOF
caddy validate --config /etc/caddy/Caddyfile
systemctl daemon-reload
systemctl enable --now zl-event10-signal.service zl-event10-trade-stream.service caddy.service
systemctl restart zl-event10-signal.service zl-event10-trade-stream.service
systemctl reload caddy

ready=0
for i in $(seq 1 40);do
  if curl -fsS --max-time 3 http://127.0.0.1:13020/healthz -o "$STAGE/health.json" 2>/dev/null;then ready=1;break;fi
  sleep 1
done
test "$ready" = 1 || { journalctl -u zl-event10-signal -n 40 --no-pager -o cat; exit 41; }

python3 - "$STAGE/health.json" <<'PY'
import json,sys
d=json.load(open(sys.argv[1]))
assert d.get("ok") is True, d
print("EVENT10_LOCAL_HEALTH_OK=true")
PY
curl -fsS --max-time 5 http://127.0.0.1:13020/api/status -o "$STAGE/status.json"
python3 - "$STAGE/status.json" <<'PY'
import json,sys
s=json.load(open(sys.argv[1]))
assert s.get("autoTradingEnabled") is False
assert s.get("executionAvailable") is False
assert s.get("modelCalls")==0
assert s.get("thinkingMode")=="disabled"
assert s.get("decisionReviewVersion")=="EVENT10_MIDRANGE_REBOUND_CALIBRATION_V40_20261115"
assert s.get("autoSignalEnabled") is True
print("EVENT10_RULE_ONLY_RUNTIME_OK=true")
print("EVENT10_STRATEGY_VERSION="+str(s.get("decisionReviewVersion")))
print("EVENT10_AUTO_SIGNAL_ENABLED="+str(s.get("autoSignalEnabled")))
print("EVENT10_REAL_TRADING_DISABLED=true")
PY

stream_ready=0
for i in $(seq 1 40);do
  if curl -fsS --max-time 3 http://127.0.0.1:13021/api/health -o "$STAGE/stream.json" 2>/dev/null;then
    if python3 - "$STAGE/stream.json" <<'PY'
import json,sys
d=json.load(open(sys.argv[1]))
raise SystemExit(0 if d.get("connected") is True and int(d.get("totalSinceProcessStart") or 0)>=2 else 1)
PY
    then stream_ready=1;break;fi
  fi
  sleep 1
done
test "$stream_ready" = 1 || { journalctl -u zl-event10-trade-stream -n 40 --no-pager -o cat; exit 51; }
echo EVENT10_PUBLIC_TRADE_STREAM_CONNECTED=true

# Confirm Caddy route and authentication challenge locally; external TLS is verified by Actions.
code=$(curl -k -sS --max-time 8 -o /dev/null -w '%{http_code}' --resolve "$HOST:443:127.0.0.1" "https://$HOST/event10/")
test "$code" = 401 || { echo EVENT10_AUTH_ROUTE_BAD_STATUS="$code"; exit 61; }
echo EVENT10_AUTH_ROUTE_READY=true
echo EVENT10_FRESH_INSTALL_COMPLETE=true
*|'$2b
HOST="prediction.47-237-135-203.sslip.io"
BASE="https://${HOST}"
STAGE="$(mktemp -d /tmp/zl-event10-fresh.XXXXXXXX)"
trap 'rm -rf "$STAGE"' EXIT

echo EVENT10_TARGET_HOST="$HOST"
echo EVENT10_SOURCE_SHA="$APP_SHA"

export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y ca-certificates curl gnupg python3
echo EVENT10_BASE_PACKAGES_READY=true
# Node.js 22 LTS for built-in fetch, AbortSignal.timeout and WebSocket support.
curl -fsSL https://deb.nodesource.com/setup_22.x | bash -
apt-get install -y nodejs
node --version | grep -E '^v22\.'

# Caddy supplies HTTPS and Basic Auth. No other bots or reverse proxies are touched.
install -d -m 0755 /etc/apt/keyrings
curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/gpg.key | gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt -o /etc/apt/sources.list.d/caddy-stable.list
apt-get update -y
apt-get install -y caddy
echo EVENT10_CADDY_INSTALLED=true

if ! id zl-event10 >/dev/null 2>&1;then
  useradd --system --home-dir /nonexistent --shell /usr/sbin/nologin zl-event10
fi
install -d -o root -g zl-event10 -m 0750 /opt/zl-event10
install -d -o zl-event10 -g zl-event10 -m 0750 /var/lib/zl-event10 /var/lib/zl-event10-stream

FILES="server.mjs manual-engine.mjs pure-signal.mjs pure-signal-v19.mjs multi-timeframe-trend.mjs v7-reversal-review.mjs panel.html readonly-candles.mjs microstructure-signals.mjs market-enrichment.mjs price-structure.mjs chinese-display.mjs trade-stream-collector.mjs server.test.mjs v23-reversal-quality.test.mjs v7-reversal-review.test.mjs alert-watch.test.mjs microstructure-signals.test.mjs market-enrichment.test.mjs decision-review.test.mjs compact-evidence.test.mjs price-structure.test.mjs trade-stream-collector.test.mjs ui-layout.test.mjs chinese-display.test.mjs"
for f in $FILES;do
  curl -fsSL --retry 3 --max-time 35 "https://raw.githubusercontent.com/zhoujunejune/pikpakzl/$APP_SHA/event10-bot/$f" -o "$STAGE/$f"
  install -o root -g zl-event10 -m 0640 "$STAGE/$f" "/opt/zl-event10/$f"
done

NODE=/usr/bin/node
for f in server.mjs manual-engine.mjs pure-signal.mjs pure-signal-v19.mjs multi-timeframe-trend.mjs readonly-candles.mjs microstructure-signals.mjs market-enrichment.mjs price-structure.mjs chinese-display.mjs trade-stream-collector.mjs;do
  "$NODE" --check "/opt/zl-event10/$f"
done
"$NODE" --test /opt/zl-event10/v23-reversal-quality.test.mjs /opt/zl-event10/alert-watch.test.mjs /opt/zl-event10/microstructure-signals.test.mjs
echo EVENT10_CODE_AND_TESTS_OK=true

cat >/etc/systemd/system/zl-event10-signal.service <<'EOF'
[Unit]
Description=Haipai BTC 10-minute Event Contract Signal Engine (rule-only)
After=network-online.target
Wants=network-online.target
[Service]
Type=simple
User=zl-event10
Group=zl-event10
Environment=NODE_ENV=production
Environment=EVENT10_PORT=13020
Environment=EVENT10_STATE_FILE=/var/lib/zl-event10/manual-sessions-v2.json
Environment=EVENT10_ALERT_RECEIPTS_FILE=/var/lib/zl-event10/alert-receipts-v1.ndjson
ExecStart=/usr/bin/node /opt/zl-event10/server.mjs
Restart=always
RestartSec=3
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
ReadWritePaths=/var/lib/zl-event10
[Install]
WantedBy=multi-user.target
EOF

cat >/etc/systemd/system/zl-event10-trade-stream.service <<'EOF'
[Unit]
Description=Haipai EVENT10 Binance USD-M public aggregate trade recorder
After=network-online.target
Wants=network-online.target
[Service]
Type=simple
User=zl-event10
Group=zl-event10
Environment=EVENT10_STREAM_PORT=13021
Environment=EVENT10_STREAM_STATE=/var/lib/zl-event10-stream
ExecStart=/usr/bin/node --experimental-websocket /opt/zl-event10/trade-stream-collector.mjs
Restart=always
RestartSec=3
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
ReadWritePaths=/var/lib/zl-event10-stream
[Install]
WantedBy=multi-user.target
EOF

cat >/etc/caddy/Caddyfile <<EOF
${HOST} {
  encode zstd gzip
  basic_auth {
    zl ${PANEL_HASH}
  }
  handle_path /event10/* {
    reverse_proxy 127.0.0.1:13020
  }
  handle /api/* {
    reverse_proxy 127.0.0.1:13020
  }
  handle /healthz {
    reverse_proxy 127.0.0.1:13020
  }
  handle / {
    reverse_proxy 127.0.0.1:13020
  }
}
EOF
caddy validate --config /etc/caddy/Caddyfile
systemctl daemon-reload
systemctl enable --now zl-event10-signal.service zl-event10-trade-stream.service caddy.service
systemctl restart zl-event10-signal.service zl-event10-trade-stream.service
systemctl reload caddy

ready=0
for i in $(seq 1 40);do
  if curl -fsS --max-time 3 http://127.0.0.1:13020/healthz -o "$STAGE/health.json" 2>/dev/null;then ready=1;break;fi
  sleep 1
done
test "$ready" = 1 || { journalctl -u zl-event10-signal -n 40 --no-pager -o cat; exit 41; }

python3 - "$STAGE/health.json" <<'PY'
import json,sys
d=json.load(open(sys.argv[1]))
assert d.get("ok") is True, d
print("EVENT10_LOCAL_HEALTH_OK=true")
PY
curl -fsS --max-time 5 http://127.0.0.1:13020/api/status -o "$STAGE/status.json"
python3 - "$STAGE/status.json" <<'PY'
import json,sys
s=json.load(open(sys.argv[1]))
assert s.get("autoTradingEnabled") is False
assert s.get("executionAvailable") is False
assert s.get("modelCalls")==0
assert s.get("thinkingMode")=="disabled"
assert s.get("decisionReviewVersion")=="EVENT10_MIDRANGE_REBOUND_CALIBRATION_V40_20261115"
assert s.get("autoSignalEnabled") is True
print("EVENT10_RULE_ONLY_RUNTIME_OK=true")
print("EVENT10_STRATEGY_VERSION="+str(s.get("decisionReviewVersion")))
print("EVENT10_AUTO_SIGNAL_ENABLED="+str(s.get("autoSignalEnabled")))
print("EVENT10_REAL_TRADING_DISABLED=true")
PY

stream_ready=0
for i in $(seq 1 40);do
  if curl -fsS --max-time 3 http://127.0.0.1:13021/api/health -o "$STAGE/stream.json" 2>/dev/null;then
    if python3 - "$STAGE/stream.json" <<'PY'
import json,sys
d=json.load(open(sys.argv[1]))
raise SystemExit(0 if d.get("connected") is True and int(d.get("totalSinceProcessStart") or 0)>=2 else 1)
PY
    then stream_ready=1;break;fi
  fi
  sleep 1
done
test "$stream_ready" = 1 || { journalctl -u zl-event10-trade-stream -n 40 --no-pager -o cat; exit 51; }
echo EVENT10_PUBLIC_TRADE_STREAM_CONNECTED=true

# Confirm Caddy route and authentication challenge locally; external TLS is verified by Actions.
code=$(curl -k -sS --max-time 8 -o /dev/null -w '%{http_code}' --resolve "$HOST:443:127.0.0.1" "https://$HOST/event10/")
test "$code" = 401 || { echo EVENT10_AUTH_ROUTE_BAD_STATUS="$code"; exit 61; }
echo EVENT10_AUTH_ROUTE_READY=true
echo EVENT10_FRESH_INSTALL_COMPLETE=true
*|'$2b
HOST="prediction.47-237-135-203.sslip.io"
BASE="https://${HOST}"
STAGE="$(mktemp -d /tmp/zl-event10-fresh.XXXXXXXX)"
trap 'rm -rf "$STAGE"' EXIT

echo EVENT10_TARGET_HOST="$HOST"
echo EVENT10_SOURCE_SHA="$APP_SHA"

export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y ca-certificates curl gnupg python3
# Node.js 22 LTS for built-in fetch, AbortSignal.timeout and WebSocket support.
curl -fsSL https://deb.nodesource.com/setup_22.x | bash -
apt-get install -y nodejs
node --version | grep -E '^v22\.'

# Caddy supplies HTTPS and Basic Auth. No other bots or reverse proxies are touched.
install -d -m 0755 /etc/apt/keyrings
curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/gpg.key | gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt -o /etc/apt/sources.list.d/caddy-stable.list
apt-get update -y
apt-get install -y caddy

if ! id zl-event10 >/dev/null 2>&1;then
  useradd --system --home-dir /nonexistent --shell /usr/sbin/nologin zl-event10
fi
install -d -o root -g zl-event10 -m 0750 /opt/zl-event10
install -d -o zl-event10 -g zl-event10 -m 0750 /var/lib/zl-event10 /var/lib/zl-event10-stream

FILES="server.mjs manual-engine.mjs pure-signal.mjs pure-signal-v19.mjs multi-timeframe-trend.mjs v7-reversal-review.mjs panel.html readonly-candles.mjs microstructure-signals.mjs market-enrichment.mjs price-structure.mjs chinese-display.mjs trade-stream-collector.mjs server.test.mjs v23-reversal-quality.test.mjs v7-reversal-review.test.mjs alert-watch.test.mjs microstructure-signals.test.mjs market-enrichment.test.mjs decision-review.test.mjs compact-evidence.test.mjs price-structure.test.mjs trade-stream-collector.test.mjs ui-layout.test.mjs chinese-display.test.mjs"
for f in $FILES;do
  curl -fsSL --retry 3 --max-time 35 "https://raw.githubusercontent.com/zhoujunejune/pikpakzl/$APP_SHA/event10-bot/$f" -o "$STAGE/$f"
  install -o root -g zl-event10 -m 0640 "$STAGE/$f" "/opt/zl-event10/$f"
done

NODE=/usr/bin/node
for f in server.mjs manual-engine.mjs pure-signal.mjs pure-signal-v19.mjs multi-timeframe-trend.mjs readonly-candles.mjs microstructure-signals.mjs market-enrichment.mjs price-structure.mjs chinese-display.mjs trade-stream-collector.mjs;do
  "$NODE" --check "/opt/zl-event10/$f"
done
"$NODE" --test /opt/zl-event10/v23-reversal-quality.test.mjs /opt/zl-event10/alert-watch.test.mjs /opt/zl-event10/microstructure-signals.test.mjs
echo EVENT10_CODE_AND_TESTS_OK=true

cat >/etc/systemd/system/zl-event10-signal.service <<'EOF'
[Unit]
Description=Haipai BTC 10-minute Event Contract Signal Engine (rule-only)
After=network-online.target
Wants=network-online.target
[Service]
Type=simple
User=zl-event10
Group=zl-event10
Environment=NODE_ENV=production
Environment=EVENT10_PORT=13020
Environment=EVENT10_STATE_FILE=/var/lib/zl-event10/manual-sessions-v2.json
Environment=EVENT10_ALERT_RECEIPTS_FILE=/var/lib/zl-event10/alert-receipts-v1.ndjson
ExecStart=/usr/bin/node /opt/zl-event10/server.mjs
Restart=always
RestartSec=3
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
ReadWritePaths=/var/lib/zl-event10
[Install]
WantedBy=multi-user.target
EOF

cat >/etc/systemd/system/zl-event10-trade-stream.service <<'EOF'
[Unit]
Description=Haipai EVENT10 Binance USD-M public aggregate trade recorder
After=network-online.target
Wants=network-online.target
[Service]
Type=simple
User=zl-event10
Group=zl-event10
Environment=EVENT10_STREAM_PORT=13021
Environment=EVENT10_STREAM_STATE=/var/lib/zl-event10-stream
ExecStart=/usr/bin/node --experimental-websocket /opt/zl-event10/trade-stream-collector.mjs
Restart=always
RestartSec=3
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
ReadWritePaths=/var/lib/zl-event10-stream
[Install]
WantedBy=multi-user.target
EOF

cat >/etc/caddy/Caddyfile <<EOF
${HOST} {
  encode zstd gzip
  basic_auth {
    zl ${PANEL_HASH}
  }
  handle_path /event10/* {
    reverse_proxy 127.0.0.1:13020
  }
  handle /api/* {
    reverse_proxy 127.0.0.1:13020
  }
  handle /healthz {
    reverse_proxy 127.0.0.1:13020
  }
  handle / {
    reverse_proxy 127.0.0.1:13020
  }
}
EOF
caddy validate --config /etc/caddy/Caddyfile
systemctl daemon-reload
systemctl enable --now zl-event10-signal.service zl-event10-trade-stream.service caddy.service
systemctl restart zl-event10-signal.service zl-event10-trade-stream.service
systemctl reload caddy

ready=0
for i in $(seq 1 40);do
  if curl -fsS --max-time 3 http://127.0.0.1:13020/healthz -o "$STAGE/health.json" 2>/dev/null;then ready=1;break;fi
  sleep 1
done
test "$ready" = 1 || { journalctl -u zl-event10-signal -n 40 --no-pager -o cat; exit 41; }

python3 - "$STAGE/health.json" <<'PY'
import json,sys
d=json.load(open(sys.argv[1]))
assert d.get("ok") is True, d
print("EVENT10_LOCAL_HEALTH_OK=true")
PY
curl -fsS --max-time 5 http://127.0.0.1:13020/api/status -o "$STAGE/status.json"
python3 - "$STAGE/status.json" <<'PY'
import json,sys
s=json.load(open(sys.argv[1]))
assert s.get("autoTradingEnabled") is False
assert s.get("executionAvailable") is False
assert s.get("modelCalls")==0
assert s.get("thinkingMode")=="disabled"
assert s.get("decisionReviewVersion")=="EVENT10_MIDRANGE_REBOUND_CALIBRATION_V40_20261115"
assert s.get("autoSignalEnabled") is True
print("EVENT10_RULE_ONLY_RUNTIME_OK=true")
print("EVENT10_STRATEGY_VERSION="+str(s.get("decisionReviewVersion")))
print("EVENT10_AUTO_SIGNAL_ENABLED="+str(s.get("autoSignalEnabled")))
print("EVENT10_REAL_TRADING_DISABLED=true")
PY

stream_ready=0
for i in $(seq 1 40);do
  if curl -fsS --max-time 3 http://127.0.0.1:13021/api/health -o "$STAGE/stream.json" 2>/dev/null;then
    if python3 - "$STAGE/stream.json" <<'PY'
import json,sys
d=json.load(open(sys.argv[1]))
raise SystemExit(0 if d.get("connected") is True and int(d.get("totalSinceProcessStart") or 0)>=2 else 1)
PY
    then stream_ready=1;break;fi
  fi
  sleep 1
done
test "$stream_ready" = 1 || { journalctl -u zl-event10-trade-stream -n 40 --no-pager -o cat; exit 51; }
echo EVENT10_PUBLIC_TRADE_STREAM_CONNECTED=true

# Confirm Caddy route and authentication challenge locally; external TLS is verified by Actions.
code=$(curl -k -sS --max-time 8 -o /dev/null -w '%{http_code}' --resolve "$HOST:443:127.0.0.1" "https://$HOST/event10/")
test "$code" = 401 || { echo EVENT10_AUTH_ROUTE_BAD_STATUS="$code"; exit 61; }
echo EVENT10_AUTH_ROUTE_READY=true
echo EVENT10_FRESH_INSTALL_COMPLETE=true
*|'$2y
HOST="prediction.47-237-135-203.sslip.io"
BASE="https://${HOST}"
STAGE="$(mktemp -d /tmp/zl-event10-fresh.XXXXXXXX)"
trap 'rm -rf "$STAGE"' EXIT

echo EVENT10_TARGET_HOST="$HOST"
echo EVENT10_SOURCE_SHA="$APP_SHA"

export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y ca-certificates curl gnupg python3
# Node.js 22 LTS for built-in fetch, AbortSignal.timeout and WebSocket support.
curl -fsSL https://deb.nodesource.com/setup_22.x | bash -
apt-get install -y nodejs
node --version | grep -E '^v22\.'

# Caddy supplies HTTPS and Basic Auth. No other bots or reverse proxies are touched.
install -d -m 0755 /etc/apt/keyrings
curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/gpg.key | gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt -o /etc/apt/sources.list.d/caddy-stable.list
apt-get update -y
apt-get install -y caddy

if ! id zl-event10 >/dev/null 2>&1;then
  useradd --system --home-dir /nonexistent --shell /usr/sbin/nologin zl-event10
fi
install -d -o root -g zl-event10 -m 0750 /opt/zl-event10
install -d -o zl-event10 -g zl-event10 -m 0750 /var/lib/zl-event10 /var/lib/zl-event10-stream

FILES="server.mjs manual-engine.mjs pure-signal.mjs pure-signal-v19.mjs multi-timeframe-trend.mjs v7-reversal-review.mjs panel.html readonly-candles.mjs microstructure-signals.mjs market-enrichment.mjs price-structure.mjs chinese-display.mjs trade-stream-collector.mjs server.test.mjs v23-reversal-quality.test.mjs v7-reversal-review.test.mjs alert-watch.test.mjs microstructure-signals.test.mjs market-enrichment.test.mjs decision-review.test.mjs compact-evidence.test.mjs price-structure.test.mjs trade-stream-collector.test.mjs ui-layout.test.mjs chinese-display.test.mjs"
for f in $FILES;do
  curl -fsSL --retry 3 --max-time 35 "https://raw.githubusercontent.com/zhoujunejune/pikpakzl/$APP_SHA/event10-bot/$f" -o "$STAGE/$f"
  install -o root -g zl-event10 -m 0640 "$STAGE/$f" "/opt/zl-event10/$f"
done

NODE=/usr/bin/node
for f in server.mjs manual-engine.mjs pure-signal.mjs pure-signal-v19.mjs multi-timeframe-trend.mjs readonly-candles.mjs microstructure-signals.mjs market-enrichment.mjs price-structure.mjs chinese-display.mjs trade-stream-collector.mjs;do
  "$NODE" --check "/opt/zl-event10/$f"
done
"$NODE" --test /opt/zl-event10/v23-reversal-quality.test.mjs /opt/zl-event10/alert-watch.test.mjs /opt/zl-event10/microstructure-signals.test.mjs
echo EVENT10_CODE_AND_TESTS_OK=true

cat >/etc/systemd/system/zl-event10-signal.service <<'EOF'
[Unit]
Description=Haipai BTC 10-minute Event Contract Signal Engine (rule-only)
After=network-online.target
Wants=network-online.target
[Service]
Type=simple
User=zl-event10
Group=zl-event10
Environment=NODE_ENV=production
Environment=EVENT10_PORT=13020
Environment=EVENT10_STATE_FILE=/var/lib/zl-event10/manual-sessions-v2.json
Environment=EVENT10_ALERT_RECEIPTS_FILE=/var/lib/zl-event10/alert-receipts-v1.ndjson
ExecStart=/usr/bin/node /opt/zl-event10/server.mjs
Restart=always
RestartSec=3
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
ReadWritePaths=/var/lib/zl-event10
[Install]
WantedBy=multi-user.target
EOF

cat >/etc/systemd/system/zl-event10-trade-stream.service <<'EOF'
[Unit]
Description=Haipai EVENT10 Binance USD-M public aggregate trade recorder
After=network-online.target
Wants=network-online.target
[Service]
Type=simple
User=zl-event10
Group=zl-event10
Environment=EVENT10_STREAM_PORT=13021
Environment=EVENT10_STREAM_STATE=/var/lib/zl-event10-stream
ExecStart=/usr/bin/node --experimental-websocket /opt/zl-event10/trade-stream-collector.mjs
Restart=always
RestartSec=3
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
ReadWritePaths=/var/lib/zl-event10-stream
[Install]
WantedBy=multi-user.target
EOF

cat >/etc/caddy/Caddyfile <<EOF
${HOST} {
  encode zstd gzip
  basic_auth {
    zl ${PANEL_HASH}
  }
  handle_path /event10/* {
    reverse_proxy 127.0.0.1:13020
  }
  handle /api/* {
    reverse_proxy 127.0.0.1:13020
  }
  handle /healthz {
    reverse_proxy 127.0.0.1:13020
  }
  handle / {
    reverse_proxy 127.0.0.1:13020
  }
}
EOF
caddy validate --config /etc/caddy/Caddyfile
systemctl daemon-reload
systemctl enable --now zl-event10-signal.service zl-event10-trade-stream.service caddy.service
systemctl restart zl-event10-signal.service zl-event10-trade-stream.service
systemctl reload caddy

ready=0
for i in $(seq 1 40);do
  if curl -fsS --max-time 3 http://127.0.0.1:13020/healthz -o "$STAGE/health.json" 2>/dev/null;then ready=1;break;fi
  sleep 1
done
test "$ready" = 1 || { journalctl -u zl-event10-signal -n 40 --no-pager -o cat; exit 41; }

python3 - "$STAGE/health.json" <<'PY'
import json,sys
d=json.load(open(sys.argv[1]))
assert d.get("ok") is True, d
print("EVENT10_LOCAL_HEALTH_OK=true")
PY
curl -fsS --max-time 5 http://127.0.0.1:13020/api/status -o "$STAGE/status.json"
python3 - "$STAGE/status.json" <<'PY'
import json,sys
s=json.load(open(sys.argv[1]))
assert s.get("autoTradingEnabled") is False
assert s.get("executionAvailable") is False
assert s.get("modelCalls")==0
assert s.get("thinkingMode")=="disabled"
assert s.get("decisionReviewVersion")=="EVENT10_MIDRANGE_REBOUND_CALIBRATION_V40_20261115"
assert s.get("autoSignalEnabled") is True
print("EVENT10_RULE_ONLY_RUNTIME_OK=true")
print("EVENT10_STRATEGY_VERSION="+str(s.get("decisionReviewVersion")))
print("EVENT10_AUTO_SIGNAL_ENABLED="+str(s.get("autoSignalEnabled")))
print("EVENT10_REAL_TRADING_DISABLED=true")
PY

stream_ready=0
for i in $(seq 1 40);do
  if curl -fsS --max-time 3 http://127.0.0.1:13021/api/health -o "$STAGE/stream.json" 2>/dev/null;then
    if python3 - "$STAGE/stream.json" <<'PY'
import json,sys
d=json.load(open(sys.argv[1]))
raise SystemExit(0 if d.get("connected") is True and int(d.get("totalSinceProcessStart") or 0)>=2 else 1)
PY
    then stream_ready=1;break;fi
  fi
  sleep 1
done
test "$stream_ready" = 1 || { journalctl -u zl-event10-trade-stream -n 40 --no-pager -o cat; exit 51; }
echo EVENT10_PUBLIC_TRADE_STREAM_CONNECTED=true

# Confirm Caddy route and authentication challenge locally; external TLS is verified by Actions.
code=$(curl -k -sS --max-time 8 -o /dev/null -w '%{http_code}' --resolve "$HOST:443:127.0.0.1" "https://$HOST/event10/")
test "$code" = 401 || { echo EVENT10_AUTH_ROUTE_BAD_STATUS="$code"; exit 61; }
echo EVENT10_AUTH_ROUTE_READY=true
echo EVENT10_FRESH_INSTALL_COMPLETE=true
*) ;;
  *) echo EVENT10_PANEL_HASH_FORMAT_INVALID; exit 2 ;;
esac
[[ "${#PANEL_HASH}" -eq 60 ]] || { echo EVENT10_PANEL_HASH_LENGTH_INVALID; exit 2; }
echo EVENT10_PRECHECKS_OK=true
HOST="prediction.47-237-135-203.sslip.io"
BASE="https://${HOST}"
STAGE="$(mktemp -d /tmp/zl-event10-fresh.XXXXXXXX)"
trap 'rm -rf "$STAGE"' EXIT

echo EVENT10_TARGET_HOST="$HOST"
echo EVENT10_SOURCE_SHA="$APP_SHA"

export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y ca-certificates curl gnupg python3
# Node.js 22 LTS for built-in fetch, AbortSignal.timeout and WebSocket support.
curl -fsSL https://deb.nodesource.com/setup_22.x | bash -
apt-get install -y nodejs
node --version | grep -E '^v22\.'

# Caddy supplies HTTPS and Basic Auth. No other bots or reverse proxies are touched.
install -d -m 0755 /etc/apt/keyrings
curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/gpg.key | gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt -o /etc/apt/sources.list.d/caddy-stable.list
apt-get update -y
apt-get install -y caddy

if ! id zl-event10 >/dev/null 2>&1;then
  useradd --system --home-dir /nonexistent --shell /usr/sbin/nologin zl-event10
fi
install -d -o root -g zl-event10 -m 0750 /opt/zl-event10
install -d -o zl-event10 -g zl-event10 -m 0750 /var/lib/zl-event10 /var/lib/zl-event10-stream

FILES="server.mjs manual-engine.mjs pure-signal.mjs pure-signal-v19.mjs multi-timeframe-trend.mjs v7-reversal-review.mjs panel.html readonly-candles.mjs microstructure-signals.mjs market-enrichment.mjs price-structure.mjs chinese-display.mjs trade-stream-collector.mjs server.test.mjs v23-reversal-quality.test.mjs v7-reversal-review.test.mjs alert-watch.test.mjs microstructure-signals.test.mjs market-enrichment.test.mjs decision-review.test.mjs compact-evidence.test.mjs price-structure.test.mjs trade-stream-collector.test.mjs ui-layout.test.mjs chinese-display.test.mjs"
for f in $FILES;do
  curl -fsSL --retry 3 --max-time 35 "https://raw.githubusercontent.com/zhoujunejune/pikpakzl/$APP_SHA/event10-bot/$f" -o "$STAGE/$f"
  install -o root -g zl-event10 -m 0640 "$STAGE/$f" "/opt/zl-event10/$f"
done

NODE=/usr/bin/node
for f in server.mjs manual-engine.mjs pure-signal.mjs pure-signal-v19.mjs multi-timeframe-trend.mjs readonly-candles.mjs microstructure-signals.mjs market-enrichment.mjs price-structure.mjs chinese-display.mjs trade-stream-collector.mjs;do
  "$NODE" --check "/opt/zl-event10/$f"
done
"$NODE" --test /opt/zl-event10/v23-reversal-quality.test.mjs /opt/zl-event10/alert-watch.test.mjs /opt/zl-event10/microstructure-signals.test.mjs
echo EVENT10_CODE_AND_TESTS_OK=true

cat >/etc/systemd/system/zl-event10-signal.service <<'EOF'
[Unit]
Description=Haipai BTC 10-minute Event Contract Signal Engine (rule-only)
After=network-online.target
Wants=network-online.target
[Service]
Type=simple
User=zl-event10
Group=zl-event10
Environment=NODE_ENV=production
Environment=EVENT10_PORT=13020
Environment=EVENT10_STATE_FILE=/var/lib/zl-event10/manual-sessions-v2.json
Environment=EVENT10_ALERT_RECEIPTS_FILE=/var/lib/zl-event10/alert-receipts-v1.ndjson
ExecStart=/usr/bin/node /opt/zl-event10/server.mjs
Restart=always
RestartSec=3
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
ReadWritePaths=/var/lib/zl-event10
[Install]
WantedBy=multi-user.target
EOF

cat >/etc/systemd/system/zl-event10-trade-stream.service <<'EOF'
[Unit]
Description=Haipai EVENT10 Binance USD-M public aggregate trade recorder
After=network-online.target
Wants=network-online.target
[Service]
Type=simple
User=zl-event10
Group=zl-event10
Environment=EVENT10_STREAM_PORT=13021
Environment=EVENT10_STREAM_STATE=/var/lib/zl-event10-stream
ExecStart=/usr/bin/node --experimental-websocket /opt/zl-event10/trade-stream-collector.mjs
Restart=always
RestartSec=3
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
ReadWritePaths=/var/lib/zl-event10-stream
[Install]
WantedBy=multi-user.target
EOF

cat >/etc/caddy/Caddyfile <<EOF
${HOST} {
  encode zstd gzip
  basic_auth {
    zl ${PANEL_HASH}
  }
  handle_path /event10/* {
    reverse_proxy 127.0.0.1:13020
  }
  handle /api/* {
    reverse_proxy 127.0.0.1:13020
  }
  handle /healthz {
    reverse_proxy 127.0.0.1:13020
  }
  handle / {
    reverse_proxy 127.0.0.1:13020
  }
}
EOF
caddy validate --config /etc/caddy/Caddyfile
systemctl daemon-reload
systemctl enable --now zl-event10-signal.service zl-event10-trade-stream.service caddy.service
systemctl restart zl-event10-signal.service zl-event10-trade-stream.service
systemctl reload caddy

ready=0
for i in $(seq 1 40);do
  if curl -fsS --max-time 3 http://127.0.0.1:13020/healthz -o "$STAGE/health.json" 2>/dev/null;then ready=1;break;fi
  sleep 1
done
test "$ready" = 1 || { journalctl -u zl-event10-signal -n 40 --no-pager -o cat; exit 41; }

python3 - "$STAGE/health.json" <<'PY'
import json,sys
d=json.load(open(sys.argv[1]))
assert d.get("ok") is True, d
print("EVENT10_LOCAL_HEALTH_OK=true")
PY
curl -fsS --max-time 5 http://127.0.0.1:13020/api/status -o "$STAGE/status.json"
python3 - "$STAGE/status.json" <<'PY'
import json,sys
s=json.load(open(sys.argv[1]))
assert s.get("autoTradingEnabled") is False
assert s.get("executionAvailable") is False
assert s.get("modelCalls")==0
assert s.get("thinkingMode")=="disabled"
assert s.get("decisionReviewVersion")=="EVENT10_MIDRANGE_REBOUND_CALIBRATION_V40_20261115"
assert s.get("autoSignalEnabled") is True
print("EVENT10_RULE_ONLY_RUNTIME_OK=true")
print("EVENT10_STRATEGY_VERSION="+str(s.get("decisionReviewVersion")))
print("EVENT10_AUTO_SIGNAL_ENABLED="+str(s.get("autoSignalEnabled")))
print("EVENT10_REAL_TRADING_DISABLED=true")
PY

stream_ready=0
for i in $(seq 1 40);do
  if curl -fsS --max-time 3 http://127.0.0.1:13021/api/health -o "$STAGE/stream.json" 2>/dev/null;then
    if python3 - "$STAGE/stream.json" <<'PY'
import json,sys
d=json.load(open(sys.argv[1]))
raise SystemExit(0 if d.get("connected") is True and int(d.get("totalSinceProcessStart") or 0)>=2 else 1)
PY
    then stream_ready=1;break;fi
  fi
  sleep 1
done
test "$stream_ready" = 1 || { journalctl -u zl-event10-trade-stream -n 40 --no-pager -o cat; exit 51; }
echo EVENT10_PUBLIC_TRADE_STREAM_CONNECTED=true

# Confirm Caddy route and authentication challenge locally; external TLS is verified by Actions.
code=$(curl -k -sS --max-time 8 -o /dev/null -w '%{http_code}' --resolve "$HOST:443:127.0.0.1" "https://$HOST/event10/")
test "$code" = 401 || { echo EVENT10_AUTH_ROUTE_BAD_STATUS="$code"; exit 61; }
echo EVENT10_AUTH_ROUTE_READY=true
echo EVENT10_FRESH_INSTALL_COMPLETE=true
*|'$2y
HOST="prediction.47-237-135-203.sslip.io"
BASE="https://${HOST}"
STAGE="$(mktemp -d /tmp/zl-event10-fresh.XXXXXXXX)"
trap 'rm -rf "$STAGE"' EXIT

echo EVENT10_TARGET_HOST="$HOST"
echo EVENT10_SOURCE_SHA="$APP_SHA"

export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y ca-certificates curl gnupg python3
echo EVENT10_BASE_PACKAGES_READY=true
# Node.js 22 LTS for built-in fetch, AbortSignal.timeout and WebSocket support.
curl -fsSL https://deb.nodesource.com/setup_22.x | bash -
apt-get install -y nodejs
node --version | grep -E '^v22\.'

# Caddy supplies HTTPS and Basic Auth. No other bots or reverse proxies are touched.
install -d -m 0755 /etc/apt/keyrings
curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/gpg.key | gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt -o /etc/apt/sources.list.d/caddy-stable.list
apt-get update -y
apt-get install -y caddy
echo EVENT10_CADDY_INSTALLED=true

if ! id zl-event10 >/dev/null 2>&1;then
  useradd --system --home-dir /nonexistent --shell /usr/sbin/nologin zl-event10
fi
install -d -o root -g zl-event10 -m 0750 /opt/zl-event10
install -d -o zl-event10 -g zl-event10 -m 0750 /var/lib/zl-event10 /var/lib/zl-event10-stream

FILES="server.mjs manual-engine.mjs pure-signal.mjs pure-signal-v19.mjs multi-timeframe-trend.mjs v7-reversal-review.mjs panel.html readonly-candles.mjs microstructure-signals.mjs market-enrichment.mjs price-structure.mjs chinese-display.mjs trade-stream-collector.mjs server.test.mjs v23-reversal-quality.test.mjs v7-reversal-review.test.mjs alert-watch.test.mjs microstructure-signals.test.mjs market-enrichment.test.mjs decision-review.test.mjs compact-evidence.test.mjs price-structure.test.mjs trade-stream-collector.test.mjs ui-layout.test.mjs chinese-display.test.mjs"
for f in $FILES;do
  curl -fsSL --retry 3 --max-time 35 "https://raw.githubusercontent.com/zhoujunejune/pikpakzl/$APP_SHA/event10-bot/$f" -o "$STAGE/$f"
  install -o root -g zl-event10 -m 0640 "$STAGE/$f" "/opt/zl-event10/$f"
done

NODE=/usr/bin/node
for f in server.mjs manual-engine.mjs pure-signal.mjs pure-signal-v19.mjs multi-timeframe-trend.mjs readonly-candles.mjs microstructure-signals.mjs market-enrichment.mjs price-structure.mjs chinese-display.mjs trade-stream-collector.mjs;do
  "$NODE" --check "/opt/zl-event10/$f"
done
"$NODE" --test /opt/zl-event10/v23-reversal-quality.test.mjs /opt/zl-event10/alert-watch.test.mjs /opt/zl-event10/microstructure-signals.test.mjs
echo EVENT10_CODE_AND_TESTS_OK=true

cat >/etc/systemd/system/zl-event10-signal.service <<'EOF'
[Unit]
Description=Haipai BTC 10-minute Event Contract Signal Engine (rule-only)
After=network-online.target
Wants=network-online.target
[Service]
Type=simple
User=zl-event10
Group=zl-event10
Environment=NODE_ENV=production
Environment=EVENT10_PORT=13020
Environment=EVENT10_STATE_FILE=/var/lib/zl-event10/manual-sessions-v2.json
Environment=EVENT10_ALERT_RECEIPTS_FILE=/var/lib/zl-event10/alert-receipts-v1.ndjson
ExecStart=/usr/bin/node /opt/zl-event10/server.mjs
Restart=always
RestartSec=3
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
ReadWritePaths=/var/lib/zl-event10
[Install]
WantedBy=multi-user.target
EOF

cat >/etc/systemd/system/zl-event10-trade-stream.service <<'EOF'
[Unit]
Description=Haipai EVENT10 Binance USD-M public aggregate trade recorder
After=network-online.target
Wants=network-online.target
[Service]
Type=simple
User=zl-event10
Group=zl-event10
Environment=EVENT10_STREAM_PORT=13021
Environment=EVENT10_STREAM_STATE=/var/lib/zl-event10-stream
ExecStart=/usr/bin/node --experimental-websocket /opt/zl-event10/trade-stream-collector.mjs
Restart=always
RestartSec=3
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
ReadWritePaths=/var/lib/zl-event10-stream
[Install]
WantedBy=multi-user.target
EOF

cat >/etc/caddy/Caddyfile <<EOF
${HOST} {
  encode zstd gzip
  basic_auth {
    zl ${PANEL_HASH}
  }
  handle_path /event10/* {
    reverse_proxy 127.0.0.1:13020
  }
  handle /api/* {
    reverse_proxy 127.0.0.1:13020
  }
  handle /healthz {
    reverse_proxy 127.0.0.1:13020
  }
  handle / {
    reverse_proxy 127.0.0.1:13020
  }
}
EOF
caddy validate --config /etc/caddy/Caddyfile
systemctl daemon-reload
systemctl enable --now zl-event10-signal.service zl-event10-trade-stream.service caddy.service
systemctl restart zl-event10-signal.service zl-event10-trade-stream.service
systemctl reload caddy

ready=0
for i in $(seq 1 40);do
  if curl -fsS --max-time 3 http://127.0.0.1:13020/healthz -o "$STAGE/health.json" 2>/dev/null;then ready=1;break;fi
  sleep 1
done
test "$ready" = 1 || { journalctl -u zl-event10-signal -n 40 --no-pager -o cat; exit 41; }

python3 - "$STAGE/health.json" <<'PY'
import json,sys
d=json.load(open(sys.argv[1]))
assert d.get("ok") is True, d
print("EVENT10_LOCAL_HEALTH_OK=true")
PY
curl -fsS --max-time 5 http://127.0.0.1:13020/api/status -o "$STAGE/status.json"
python3 - "$STAGE/status.json" <<'PY'
import json,sys
s=json.load(open(sys.argv[1]))
assert s.get("autoTradingEnabled") is False
assert s.get("executionAvailable") is False
assert s.get("modelCalls")==0
assert s.get("thinkingMode")=="disabled"
assert s.get("decisionReviewVersion")=="EVENT10_MIDRANGE_REBOUND_CALIBRATION_V40_20261115"
assert s.get("autoSignalEnabled") is True
print("EVENT10_RULE_ONLY_RUNTIME_OK=true")
print("EVENT10_STRATEGY_VERSION="+str(s.get("decisionReviewVersion")))
print("EVENT10_AUTO_SIGNAL_ENABLED="+str(s.get("autoSignalEnabled")))
print("EVENT10_REAL_TRADING_DISABLED=true")
PY

stream_ready=0
for i in $(seq 1 40);do
  if curl -fsS --max-time 3 http://127.0.0.1:13021/api/health -o "$STAGE/stream.json" 2>/dev/null;then
    if python3 - "$STAGE/stream.json" <<'PY'
import json,sys
d=json.load(open(sys.argv[1]))
raise SystemExit(0 if d.get("connected") is True and int(d.get("totalSinceProcessStart") or 0)>=2 else 1)
PY
    then stream_ready=1;break;fi
  fi
  sleep 1
done
test "$stream_ready" = 1 || { journalctl -u zl-event10-trade-stream -n 40 --no-pager -o cat; exit 51; }
echo EVENT10_PUBLIC_TRADE_STREAM_CONNECTED=true

# Confirm Caddy route and authentication challenge locally; external TLS is verified by Actions.
code=$(curl -k -sS --max-time 8 -o /dev/null -w '%{http_code}' --resolve "$HOST:443:127.0.0.1" "https://$HOST/event10/")
test "$code" = 401 || { echo EVENT10_AUTH_ROUTE_BAD_STATUS="$code"; exit 61; }
echo EVENT10_AUTH_ROUTE_READY=true
echo EVENT10_FRESH_INSTALL_COMPLETE=true
*|'$2b
HOST="prediction.47-237-135-203.sslip.io"
BASE="https://${HOST}"
STAGE="$(mktemp -d /tmp/zl-event10-fresh.XXXXXXXX)"
trap 'rm -rf "$STAGE"' EXIT

echo EVENT10_TARGET_HOST="$HOST"
echo EVENT10_SOURCE_SHA="$APP_SHA"

export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y ca-certificates curl gnupg python3
# Node.js 22 LTS for built-in fetch, AbortSignal.timeout and WebSocket support.
curl -fsSL https://deb.nodesource.com/setup_22.x | bash -
apt-get install -y nodejs
node --version | grep -E '^v22\.'

# Caddy supplies HTTPS and Basic Auth. No other bots or reverse proxies are touched.
install -d -m 0755 /etc/apt/keyrings
curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/gpg.key | gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt -o /etc/apt/sources.list.d/caddy-stable.list
apt-get update -y
apt-get install -y caddy

if ! id zl-event10 >/dev/null 2>&1;then
  useradd --system --home-dir /nonexistent --shell /usr/sbin/nologin zl-event10
fi
install -d -o root -g zl-event10 -m 0750 /opt/zl-event10
install -d -o zl-event10 -g zl-event10 -m 0750 /var/lib/zl-event10 /var/lib/zl-event10-stream

FILES="server.mjs manual-engine.mjs pure-signal.mjs pure-signal-v19.mjs multi-timeframe-trend.mjs v7-reversal-review.mjs panel.html readonly-candles.mjs microstructure-signals.mjs market-enrichment.mjs price-structure.mjs chinese-display.mjs trade-stream-collector.mjs server.test.mjs v23-reversal-quality.test.mjs v7-reversal-review.test.mjs alert-watch.test.mjs microstructure-signals.test.mjs market-enrichment.test.mjs decision-review.test.mjs compact-evidence.test.mjs price-structure.test.mjs trade-stream-collector.test.mjs ui-layout.test.mjs chinese-display.test.mjs"
for f in $FILES;do
  curl -fsSL --retry 3 --max-time 35 "https://raw.githubusercontent.com/zhoujunejune/pikpakzl/$APP_SHA/event10-bot/$f" -o "$STAGE/$f"
  install -o root -g zl-event10 -m 0640 "$STAGE/$f" "/opt/zl-event10/$f"
done

NODE=/usr/bin/node
for f in server.mjs manual-engine.mjs pure-signal.mjs pure-signal-v19.mjs multi-timeframe-trend.mjs readonly-candles.mjs microstructure-signals.mjs market-enrichment.mjs price-structure.mjs chinese-display.mjs trade-stream-collector.mjs;do
  "$NODE" --check "/opt/zl-event10/$f"
done
"$NODE" --test /opt/zl-event10/v23-reversal-quality.test.mjs /opt/zl-event10/alert-watch.test.mjs /opt/zl-event10/microstructure-signals.test.mjs
echo EVENT10_CODE_AND_TESTS_OK=true

cat >/etc/systemd/system/zl-event10-signal.service <<'EOF'
[Unit]
Description=Haipai BTC 10-minute Event Contract Signal Engine (rule-only)
After=network-online.target
Wants=network-online.target
[Service]
Type=simple
User=zl-event10
Group=zl-event10
Environment=NODE_ENV=production
Environment=EVENT10_PORT=13020
Environment=EVENT10_STATE_FILE=/var/lib/zl-event10/manual-sessions-v2.json
Environment=EVENT10_ALERT_RECEIPTS_FILE=/var/lib/zl-event10/alert-receipts-v1.ndjson
ExecStart=/usr/bin/node /opt/zl-event10/server.mjs
Restart=always
RestartSec=3
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
ReadWritePaths=/var/lib/zl-event10
[Install]
WantedBy=multi-user.target
EOF

cat >/etc/systemd/system/zl-event10-trade-stream.service <<'EOF'
[Unit]
Description=Haipai EVENT10 Binance USD-M public aggregate trade recorder
After=network-online.target
Wants=network-online.target
[Service]
Type=simple
User=zl-event10
Group=zl-event10
Environment=EVENT10_STREAM_PORT=13021
Environment=EVENT10_STREAM_STATE=/var/lib/zl-event10-stream
ExecStart=/usr/bin/node --experimental-websocket /opt/zl-event10/trade-stream-collector.mjs
Restart=always
RestartSec=3
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
ReadWritePaths=/var/lib/zl-event10-stream
[Install]
WantedBy=multi-user.target
EOF

cat >/etc/caddy/Caddyfile <<EOF
${HOST} {
  encode zstd gzip
  basic_auth {
    zl ${PANEL_HASH}
  }
  handle_path /event10/* {
    reverse_proxy 127.0.0.1:13020
  }
  handle /api/* {
    reverse_proxy 127.0.0.1:13020
  }
  handle /healthz {
    reverse_proxy 127.0.0.1:13020
  }
  handle / {
    reverse_proxy 127.0.0.1:13020
  }
}
EOF
caddy validate --config /etc/caddy/Caddyfile
systemctl daemon-reload
systemctl enable --now zl-event10-signal.service zl-event10-trade-stream.service caddy.service
systemctl restart zl-event10-signal.service zl-event10-trade-stream.service
systemctl reload caddy

ready=0
for i in $(seq 1 40);do
  if curl -fsS --max-time 3 http://127.0.0.1:13020/healthz -o "$STAGE/health.json" 2>/dev/null;then ready=1;break;fi
  sleep 1
done
test "$ready" = 1 || { journalctl -u zl-event10-signal -n 40 --no-pager -o cat; exit 41; }

python3 - "$STAGE/health.json" <<'PY'
import json,sys
d=json.load(open(sys.argv[1]))
assert d.get("ok") is True, d
print("EVENT10_LOCAL_HEALTH_OK=true")
PY
curl -fsS --max-time 5 http://127.0.0.1:13020/api/status -o "$STAGE/status.json"
python3 - "$STAGE/status.json" <<'PY'
import json,sys
s=json.load(open(sys.argv[1]))
assert s.get("autoTradingEnabled") is False
assert s.get("executionAvailable") is False
assert s.get("modelCalls")==0
assert s.get("thinkingMode")=="disabled"
assert s.get("decisionReviewVersion")=="EVENT10_MIDRANGE_REBOUND_CALIBRATION_V40_20261115"
assert s.get("autoSignalEnabled") is True
print("EVENT10_RULE_ONLY_RUNTIME_OK=true")
print("EVENT10_STRATEGY_VERSION="+str(s.get("decisionReviewVersion")))
print("EVENT10_AUTO_SIGNAL_ENABLED="+str(s.get("autoSignalEnabled")))
print("EVENT10_REAL_TRADING_DISABLED=true")
PY

stream_ready=0
for i in $(seq 1 40);do
  if curl -fsS --max-time 3 http://127.0.0.1:13021/api/health -o "$STAGE/stream.json" 2>/dev/null;then
    if python3 - "$STAGE/stream.json" <<'PY'
import json,sys
d=json.load(open(sys.argv[1]))
raise SystemExit(0 if d.get("connected") is True and int(d.get("totalSinceProcessStart") or 0)>=2 else 1)
PY
    then stream_ready=1;break;fi
  fi
  sleep 1
done
test "$stream_ready" = 1 || { journalctl -u zl-event10-trade-stream -n 40 --no-pager -o cat; exit 51; }
echo EVENT10_PUBLIC_TRADE_STREAM_CONNECTED=true

# Confirm Caddy route and authentication challenge locally; external TLS is verified by Actions.
code=$(curl -k -sS --max-time 8 -o /dev/null -w '%{http_code}' --resolve "$HOST:443:127.0.0.1" "https://$HOST/event10/")
test "$code" = 401 || { echo EVENT10_AUTH_ROUTE_BAD_STATUS="$code"; exit 61; }
echo EVENT10_AUTH_ROUTE_READY=true
echo EVENT10_FRESH_INSTALL_COMPLETE=true
*|'$2y
HOST="prediction.47-237-135-203.sslip.io"
BASE="https://${HOST}"
STAGE="$(mktemp -d /tmp/zl-event10-fresh.XXXXXXXX)"
trap 'rm -rf "$STAGE"' EXIT

echo EVENT10_TARGET_HOST="$HOST"
echo EVENT10_SOURCE_SHA="$APP_SHA"

export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y ca-certificates curl gnupg python3
# Node.js 22 LTS for built-in fetch, AbortSignal.timeout and WebSocket support.
curl -fsSL https://deb.nodesource.com/setup_22.x | bash -
apt-get install -y nodejs
node --version | grep -E '^v22\.'

# Caddy supplies HTTPS and Basic Auth. No other bots or reverse proxies are touched.
install -d -m 0755 /etc/apt/keyrings
curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/gpg.key | gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt -o /etc/apt/sources.list.d/caddy-stable.list
apt-get update -y
apt-get install -y caddy

if ! id zl-event10 >/dev/null 2>&1;then
  useradd --system --home-dir /nonexistent --shell /usr/sbin/nologin zl-event10
fi
install -d -o root -g zl-event10 -m 0750 /opt/zl-event10
install -d -o zl-event10 -g zl-event10 -m 0750 /var/lib/zl-event10 /var/lib/zl-event10-stream

FILES="server.mjs manual-engine.mjs pure-signal.mjs pure-signal-v19.mjs multi-timeframe-trend.mjs v7-reversal-review.mjs panel.html readonly-candles.mjs microstructure-signals.mjs market-enrichment.mjs price-structure.mjs chinese-display.mjs trade-stream-collector.mjs server.test.mjs v23-reversal-quality.test.mjs v7-reversal-review.test.mjs alert-watch.test.mjs microstructure-signals.test.mjs market-enrichment.test.mjs decision-review.test.mjs compact-evidence.test.mjs price-structure.test.mjs trade-stream-collector.test.mjs ui-layout.test.mjs chinese-display.test.mjs"
for f in $FILES;do
  curl -fsSL --retry 3 --max-time 35 "https://raw.githubusercontent.com/zhoujunejune/pikpakzl/$APP_SHA/event10-bot/$f" -o "$STAGE/$f"
  install -o root -g zl-event10 -m 0640 "$STAGE/$f" "/opt/zl-event10/$f"
done

NODE=/usr/bin/node
for f in server.mjs manual-engine.mjs pure-signal.mjs pure-signal-v19.mjs multi-timeframe-trend.mjs readonly-candles.mjs microstructure-signals.mjs market-enrichment.mjs price-structure.mjs chinese-display.mjs trade-stream-collector.mjs;do
  "$NODE" --check "/opt/zl-event10/$f"
done
"$NODE" --test /opt/zl-event10/v23-reversal-quality.test.mjs /opt/zl-event10/alert-watch.test.mjs /opt/zl-event10/microstructure-signals.test.mjs
echo EVENT10_CODE_AND_TESTS_OK=true

cat >/etc/systemd/system/zl-event10-signal.service <<'EOF'
[Unit]
Description=Haipai BTC 10-minute Event Contract Signal Engine (rule-only)
After=network-online.target
Wants=network-online.target
[Service]
Type=simple
User=zl-event10
Group=zl-event10
Environment=NODE_ENV=production
Environment=EVENT10_PORT=13020
Environment=EVENT10_STATE_FILE=/var/lib/zl-event10/manual-sessions-v2.json
Environment=EVENT10_ALERT_RECEIPTS_FILE=/var/lib/zl-event10/alert-receipts-v1.ndjson
ExecStart=/usr/bin/node /opt/zl-event10/server.mjs
Restart=always
RestartSec=3
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
ReadWritePaths=/var/lib/zl-event10
[Install]
WantedBy=multi-user.target
EOF

cat >/etc/systemd/system/zl-event10-trade-stream.service <<'EOF'
[Unit]
Description=Haipai EVENT10 Binance USD-M public aggregate trade recorder
After=network-online.target
Wants=network-online.target
[Service]
Type=simple
User=zl-event10
Group=zl-event10
Environment=EVENT10_STREAM_PORT=13021
Environment=EVENT10_STREAM_STATE=/var/lib/zl-event10-stream
ExecStart=/usr/bin/node --experimental-websocket /opt/zl-event10/trade-stream-collector.mjs
Restart=always
RestartSec=3
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
ReadWritePaths=/var/lib/zl-event10-stream
[Install]
WantedBy=multi-user.target
EOF

cat >/etc/caddy/Caddyfile <<EOF
${HOST} {
  encode zstd gzip
  basic_auth {
    zl ${PANEL_HASH}
  }
  handle_path /event10/* {
    reverse_proxy 127.0.0.1:13020
  }
  handle /api/* {
    reverse_proxy 127.0.0.1:13020
  }
  handle /healthz {
    reverse_proxy 127.0.0.1:13020
  }
  handle / {
    reverse_proxy 127.0.0.1:13020
  }
}
EOF
caddy validate --config /etc/caddy/Caddyfile
systemctl daemon-reload
systemctl enable --now zl-event10-signal.service zl-event10-trade-stream.service caddy.service
systemctl restart zl-event10-signal.service zl-event10-trade-stream.service
systemctl reload caddy

ready=0
for i in $(seq 1 40);do
  if curl -fsS --max-time 3 http://127.0.0.1:13020/healthz -o "$STAGE/health.json" 2>/dev/null;then ready=1;break;fi
  sleep 1
done
test "$ready" = 1 || { journalctl -u zl-event10-signal -n 40 --no-pager -o cat; exit 41; }

python3 - "$STAGE/health.json" <<'PY'
import json,sys
d=json.load(open(sys.argv[1]))
assert d.get("ok") is True, d
print("EVENT10_LOCAL_HEALTH_OK=true")
PY
curl -fsS --max-time 5 http://127.0.0.1:13020/api/status -o "$STAGE/status.json"
python3 - "$STAGE/status.json" <<'PY'
import json,sys
s=json.load(open(sys.argv[1]))
assert s.get("autoTradingEnabled") is False
assert s.get("executionAvailable") is False
assert s.get("modelCalls")==0
assert s.get("thinkingMode")=="disabled"
assert s.get("decisionReviewVersion")=="EVENT10_MIDRANGE_REBOUND_CALIBRATION_V40_20261115"
assert s.get("autoSignalEnabled") is True
print("EVENT10_RULE_ONLY_RUNTIME_OK=true")
print("EVENT10_STRATEGY_VERSION="+str(s.get("decisionReviewVersion")))
print("EVENT10_AUTO_SIGNAL_ENABLED="+str(s.get("autoSignalEnabled")))
print("EVENT10_REAL_TRADING_DISABLED=true")
PY

stream_ready=0
for i in $(seq 1 40);do
  if curl -fsS --max-time 3 http://127.0.0.1:13021/api/health -o "$STAGE/stream.json" 2>/dev/null;then
    if python3 - "$STAGE/stream.json" <<'PY'
import json,sys
d=json.load(open(sys.argv[1]))
raise SystemExit(0 if d.get("connected") is True and int(d.get("totalSinceProcessStart") or 0)>=2 else 1)
PY
    then stream_ready=1;break;fi
  fi
  sleep 1
done
test "$stream_ready" = 1 || { journalctl -u zl-event10-trade-stream -n 40 --no-pager -o cat; exit 51; }
echo EVENT10_PUBLIC_TRADE_STREAM_CONNECTED=true

# Confirm Caddy route and authentication challenge locally; external TLS is verified by Actions.
code=$(curl -k -sS --max-time 8 -o /dev/null -w '%{http_code}' --resolve "$HOST:443:127.0.0.1" "https://$HOST/event10/")
test "$code" = 401 || { echo EVENT10_AUTH_ROUTE_BAD_STATUS="$code"; exit 61; }
echo EVENT10_AUTH_ROUTE_READY=true
echo EVENT10_FRESH_INSTALL_COMPLETE=true
*) ;;
  *) echo EVENT10_PANEL_HASH_FORMAT_INVALID; exit 2 ;;
esac
[[ "${#PANEL_HASH}" -eq 60 ]] || { echo EVENT10_PANEL_HASH_LENGTH_INVALID; exit 2; }
echo EVENT10_PRECHECKS_OK=true
HOST="prediction.47-237-135-203.sslip.io"
BASE="https://${HOST}"
STAGE="$(mktemp -d /tmp/zl-event10-fresh.XXXXXXXX)"
trap 'rm -rf "$STAGE"' EXIT

echo EVENT10_TARGET_HOST="$HOST"
echo EVENT10_SOURCE_SHA="$APP_SHA"

export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y ca-certificates curl gnupg python3
# Node.js 22 LTS for built-in fetch, AbortSignal.timeout and WebSocket support.
curl -fsSL https://deb.nodesource.com/setup_22.x | bash -
apt-get install -y nodejs
node --version | grep -E '^v22\.'

# Caddy supplies HTTPS and Basic Auth. No other bots or reverse proxies are touched.
install -d -m 0755 /etc/apt/keyrings
curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/gpg.key | gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt -o /etc/apt/sources.list.d/caddy-stable.list
apt-get update -y
apt-get install -y caddy

if ! id zl-event10 >/dev/null 2>&1;then
  useradd --system --home-dir /nonexistent --shell /usr/sbin/nologin zl-event10
fi
install -d -o root -g zl-event10 -m 0750 /opt/zl-event10
install -d -o zl-event10 -g zl-event10 -m 0750 /var/lib/zl-event10 /var/lib/zl-event10-stream

FILES="server.mjs manual-engine.mjs pure-signal.mjs pure-signal-v19.mjs multi-timeframe-trend.mjs v7-reversal-review.mjs panel.html readonly-candles.mjs microstructure-signals.mjs market-enrichment.mjs price-structure.mjs chinese-display.mjs trade-stream-collector.mjs server.test.mjs v23-reversal-quality.test.mjs v7-reversal-review.test.mjs alert-watch.test.mjs microstructure-signals.test.mjs market-enrichment.test.mjs decision-review.test.mjs compact-evidence.test.mjs price-structure.test.mjs trade-stream-collector.test.mjs ui-layout.test.mjs chinese-display.test.mjs"
for f in $FILES;do
  curl -fsSL --retry 3 --max-time 35 "https://raw.githubusercontent.com/zhoujunejune/pikpakzl/$APP_SHA/event10-bot/$f" -o "$STAGE/$f"
  install -o root -g zl-event10 -m 0640 "$STAGE/$f" "/opt/zl-event10/$f"
done

NODE=/usr/bin/node
for f in server.mjs manual-engine.mjs pure-signal.mjs pure-signal-v19.mjs multi-timeframe-trend.mjs readonly-candles.mjs microstructure-signals.mjs market-enrichment.mjs price-structure.mjs chinese-display.mjs trade-stream-collector.mjs;do
  "$NODE" --check "/opt/zl-event10/$f"
done
"$NODE" --test /opt/zl-event10/v23-reversal-quality.test.mjs /opt/zl-event10/alert-watch.test.mjs /opt/zl-event10/microstructure-signals.test.mjs
echo EVENT10_CODE_AND_TESTS_OK=true

cat >/etc/systemd/system/zl-event10-signal.service <<'EOF'
[Unit]
Description=Haipai BTC 10-minute Event Contract Signal Engine (rule-only)
After=network-online.target
Wants=network-online.target
[Service]
Type=simple
User=zl-event10
Group=zl-event10
Environment=NODE_ENV=production
Environment=EVENT10_PORT=13020
Environment=EVENT10_STATE_FILE=/var/lib/zl-event10/manual-sessions-v2.json
Environment=EVENT10_ALERT_RECEIPTS_FILE=/var/lib/zl-event10/alert-receipts-v1.ndjson
ExecStart=/usr/bin/node /opt/zl-event10/server.mjs
Restart=always
RestartSec=3
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
ReadWritePaths=/var/lib/zl-event10
[Install]
WantedBy=multi-user.target
EOF

cat >/etc/systemd/system/zl-event10-trade-stream.service <<'EOF'
[Unit]
Description=Haipai EVENT10 Binance USD-M public aggregate trade recorder
After=network-online.target
Wants=network-online.target
[Service]
Type=simple
User=zl-event10
Group=zl-event10
Environment=EVENT10_STREAM_PORT=13021
Environment=EVENT10_STREAM_STATE=/var/lib/zl-event10-stream
ExecStart=/usr/bin/node --experimental-websocket /opt/zl-event10/trade-stream-collector.mjs
Restart=always
RestartSec=3
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
ReadWritePaths=/var/lib/zl-event10-stream
[Install]
WantedBy=multi-user.target
EOF

cat >/etc/caddy/Caddyfile <<EOF
${HOST} {
  encode zstd gzip
  basic_auth {
    zl ${PANEL_HASH}
  }
  handle_path /event10/* {
    reverse_proxy 127.0.0.1:13020
  }
  handle /api/* {
    reverse_proxy 127.0.0.1:13020
  }
  handle /healthz {
    reverse_proxy 127.0.0.1:13020
  }
  handle / {
    reverse_proxy 127.0.0.1:13020
  }
}
EOF
caddy validate --config /etc/caddy/Caddyfile
systemctl daemon-reload
systemctl enable --now zl-event10-signal.service zl-event10-trade-stream.service caddy.service
systemctl restart zl-event10-signal.service zl-event10-trade-stream.service
systemctl reload caddy

ready=0
for i in $(seq 1 40);do
  if curl -fsS --max-time 3 http://127.0.0.1:13020/healthz -o "$STAGE/health.json" 2>/dev/null;then ready=1;break;fi
  sleep 1
done
test "$ready" = 1 || { journalctl -u zl-event10-signal -n 40 --no-pager -o cat; exit 41; }

python3 - "$STAGE/health.json" <<'PY'
import json,sys
d=json.load(open(sys.argv[1]))
assert d.get("ok") is True, d
print("EVENT10_LOCAL_HEALTH_OK=true")
PY
curl -fsS --max-time 5 http://127.0.0.1:13020/api/status -o "$STAGE/status.json"
python3 - "$STAGE/status.json" <<'PY'
import json,sys
s=json.load(open(sys.argv[1]))
assert s.get("autoTradingEnabled") is False
assert s.get("executionAvailable") is False
assert s.get("modelCalls")==0
assert s.get("thinkingMode")=="disabled"
assert s.get("decisionReviewVersion")=="EVENT10_MIDRANGE_REBOUND_CALIBRATION_V40_20261115"
assert s.get("autoSignalEnabled") is True
print("EVENT10_RULE_ONLY_RUNTIME_OK=true")
print("EVENT10_STRATEGY_VERSION="+str(s.get("decisionReviewVersion")))
print("EVENT10_AUTO_SIGNAL_ENABLED="+str(s.get("autoSignalEnabled")))
print("EVENT10_REAL_TRADING_DISABLED=true")
PY

stream_ready=0
for i in $(seq 1 40);do
  if curl -fsS --max-time 3 http://127.0.0.1:13021/api/health -o "$STAGE/stream.json" 2>/dev/null;then
    if python3 - "$STAGE/stream.json" <<'PY'
import json,sys
d=json.load(open(sys.argv[1]))
raise SystemExit(0 if d.get("connected") is True and int(d.get("totalSinceProcessStart") or 0)>=2 else 1)
PY
    then stream_ready=1;break;fi
  fi
  sleep 1
done
test "$stream_ready" = 1 || { journalctl -u zl-event10-trade-stream -n 40 --no-pager -o cat; exit 51; }
echo EVENT10_PUBLIC_TRADE_STREAM_CONNECTED=true

# Confirm Caddy route and authentication challenge locally; external TLS is verified by Actions.
code=$(curl -k -sS --max-time 8 -o /dev/null -w '%{http_code}' --resolve "$HOST:443:127.0.0.1" "https://$HOST/event10/")
test "$code" = 401 || { echo EVENT10_AUTH_ROUTE_BAD_STATUS="$code"; exit 61; }
echo EVENT10_AUTH_ROUTE_READY=true
echo EVENT10_FRESH_INSTALL_COMPLETE=true
*) ;;
  *) echo EVENT10_PANEL_HASH_FORMAT_INVALID; exit 2 ;;
esac
[[ "${#PANEL_HASH}" -eq 60 ]] || { echo EVENT10_PANEL_HASH_LENGTH_INVALID; exit 2; }
echo EVENT10_PRECHECKS_OK=true
HOST="prediction.47-237-135-203.sslip.io"
BASE="https://${HOST}"
STAGE="$(mktemp -d /tmp/zl-event10-fresh.XXXXXXXX)"
trap 'rm -rf "$STAGE"' EXIT

echo EVENT10_TARGET_HOST="$HOST"
echo EVENT10_SOURCE_SHA="$APP_SHA"

export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y ca-certificates curl gnupg python3
echo EVENT10_BASE_PACKAGES_READY=true
# Node.js 22 LTS for built-in fetch, AbortSignal.timeout and WebSocket support.
curl -fsSL https://deb.nodesource.com/setup_22.x | bash -
apt-get install -y nodejs
node --version | grep -E '^v22\.'

# Caddy supplies HTTPS and Basic Auth. No other bots or reverse proxies are touched.
install -d -m 0755 /etc/apt/keyrings
curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/gpg.key | gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt -o /etc/apt/sources.list.d/caddy-stable.list
apt-get update -y
apt-get install -y caddy
echo EVENT10_CADDY_INSTALLED=true

if ! id zl-event10 >/dev/null 2>&1;then
  useradd --system --home-dir /nonexistent --shell /usr/sbin/nologin zl-event10
fi
install -d -o root -g zl-event10 -m 0750 /opt/zl-event10
install -d -o zl-event10 -g zl-event10 -m 0750 /var/lib/zl-event10 /var/lib/zl-event10-stream

FILES="server.mjs manual-engine.mjs pure-signal.mjs pure-signal-v19.mjs multi-timeframe-trend.mjs v7-reversal-review.mjs panel.html readonly-candles.mjs microstructure-signals.mjs market-enrichment.mjs price-structure.mjs chinese-display.mjs trade-stream-collector.mjs server.test.mjs v23-reversal-quality.test.mjs v7-reversal-review.test.mjs alert-watch.test.mjs microstructure-signals.test.mjs market-enrichment.test.mjs decision-review.test.mjs compact-evidence.test.mjs price-structure.test.mjs trade-stream-collector.test.mjs ui-layout.test.mjs chinese-display.test.mjs"
for f in $FILES;do
  curl -fsSL --retry 3 --max-time 35 "https://raw.githubusercontent.com/zhoujunejune/pikpakzl/$APP_SHA/event10-bot/$f" -o "$STAGE/$f"
  install -o root -g zl-event10 -m 0640 "$STAGE/$f" "/opt/zl-event10/$f"
done

NODE=/usr/bin/node
for f in server.mjs manual-engine.mjs pure-signal.mjs pure-signal-v19.mjs multi-timeframe-trend.mjs readonly-candles.mjs microstructure-signals.mjs market-enrichment.mjs price-structure.mjs chinese-display.mjs trade-stream-collector.mjs;do
  "$NODE" --check "/opt/zl-event10/$f"
done
"$NODE" --test /opt/zl-event10/v23-reversal-quality.test.mjs /opt/zl-event10/alert-watch.test.mjs /opt/zl-event10/microstructure-signals.test.mjs
echo EVENT10_CODE_AND_TESTS_OK=true

cat >/etc/systemd/system/zl-event10-signal.service <<'EOF'
[Unit]
Description=Haipai BTC 10-minute Event Contract Signal Engine (rule-only)
After=network-online.target
Wants=network-online.target
[Service]
Type=simple
User=zl-event10
Group=zl-event10
Environment=NODE_ENV=production
Environment=EVENT10_PORT=13020
Environment=EVENT10_STATE_FILE=/var/lib/zl-event10/manual-sessions-v2.json
Environment=EVENT10_ALERT_RECEIPTS_FILE=/var/lib/zl-event10/alert-receipts-v1.ndjson
ExecStart=/usr/bin/node /opt/zl-event10/server.mjs
Restart=always
RestartSec=3
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
ReadWritePaths=/var/lib/zl-event10
[Install]
WantedBy=multi-user.target
EOF

cat >/etc/systemd/system/zl-event10-trade-stream.service <<'EOF'
[Unit]
Description=Haipai EVENT10 Binance USD-M public aggregate trade recorder
After=network-online.target
Wants=network-online.target
[Service]
Type=simple
User=zl-event10
Group=zl-event10
Environment=EVENT10_STREAM_PORT=13021
Environment=EVENT10_STREAM_STATE=/var/lib/zl-event10-stream
ExecStart=/usr/bin/node --experimental-websocket /opt/zl-event10/trade-stream-collector.mjs
Restart=always
RestartSec=3
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
ReadWritePaths=/var/lib/zl-event10-stream
[Install]
WantedBy=multi-user.target
EOF

cat >/etc/caddy/Caddyfile <<EOF
${HOST} {
  encode zstd gzip
  basic_auth {
    zl ${PANEL_HASH}
  }
  handle_path /event10/* {
    reverse_proxy 127.0.0.1:13020
  }
  handle /api/* {
    reverse_proxy 127.0.0.1:13020
  }
  handle /healthz {
    reverse_proxy 127.0.0.1:13020
  }
  handle / {
    reverse_proxy 127.0.0.1:13020
  }
}
EOF
caddy validate --config /etc/caddy/Caddyfile
systemctl daemon-reload
systemctl enable --now zl-event10-signal.service zl-event10-trade-stream.service caddy.service
systemctl restart zl-event10-signal.service zl-event10-trade-stream.service
systemctl reload caddy

ready=0
for i in $(seq 1 40);do
  if curl -fsS --max-time 3 http://127.0.0.1:13020/healthz -o "$STAGE/health.json" 2>/dev/null;then ready=1;break;fi
  sleep 1
done
test "$ready" = 1 || { journalctl -u zl-event10-signal -n 40 --no-pager -o cat; exit 41; }

python3 - "$STAGE/health.json" <<'PY'
import json,sys
d=json.load(open(sys.argv[1]))
assert d.get("ok") is True, d
print("EVENT10_LOCAL_HEALTH_OK=true")
PY
curl -fsS --max-time 5 http://127.0.0.1:13020/api/status -o "$STAGE/status.json"
python3 - "$STAGE/status.json" <<'PY'
import json,sys
s=json.load(open(sys.argv[1]))
assert s.get("autoTradingEnabled") is False
assert s.get("executionAvailable") is False
assert s.get("modelCalls")==0
assert s.get("thinkingMode")=="disabled"
assert s.get("decisionReviewVersion")=="EVENT10_MIDRANGE_REBOUND_CALIBRATION_V40_20261115"
assert s.get("autoSignalEnabled") is True
print("EVENT10_RULE_ONLY_RUNTIME_OK=true")
print("EVENT10_STRATEGY_VERSION="+str(s.get("decisionReviewVersion")))
print("EVENT10_AUTO_SIGNAL_ENABLED="+str(s.get("autoSignalEnabled")))
print("EVENT10_REAL_TRADING_DISABLED=true")
PY

stream_ready=0
for i in $(seq 1 40);do
  if curl -fsS --max-time 3 http://127.0.0.1:13021/api/health -o "$STAGE/stream.json" 2>/dev/null;then
    if python3 - "$STAGE/stream.json" <<'PY'
import json,sys
d=json.load(open(sys.argv[1]))
raise SystemExit(0 if d.get("connected") is True and int(d.get("totalSinceProcessStart") or 0)>=2 else 1)
PY
    then stream_ready=1;break;fi
  fi
  sleep 1
done
test "$stream_ready" = 1 || { journalctl -u zl-event10-trade-stream -n 40 --no-pager -o cat; exit 51; }
echo EVENT10_PUBLIC_TRADE_STREAM_CONNECTED=true

# Confirm Caddy route and authentication challenge locally; external TLS is verified by Actions.
code=$(curl -k -sS --max-time 8 -o /dev/null -w '%{http_code}' --resolve "$HOST:443:127.0.0.1" "https://$HOST/event10/")
test "$code" = 401 || { echo EVENT10_AUTH_ROUTE_BAD_STATUS="$code"; exit 61; }
echo EVENT10_AUTH_ROUTE_READY=true
echo EVENT10_FRESH_INSTALL_COMPLETE=true
*|'$2b
HOST="prediction.47-237-135-203.sslip.io"
BASE="https://${HOST}"
STAGE="$(mktemp -d /tmp/zl-event10-fresh.XXXXXXXX)"
trap 'rm -rf "$STAGE"' EXIT

echo EVENT10_TARGET_HOST="$HOST"
echo EVENT10_SOURCE_SHA="$APP_SHA"

export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y ca-certificates curl gnupg python3
# Node.js 22 LTS for built-in fetch, AbortSignal.timeout and WebSocket support.
curl -fsSL https://deb.nodesource.com/setup_22.x | bash -
apt-get install -y nodejs
node --version | grep -E '^v22\.'

# Caddy supplies HTTPS and Basic Auth. No other bots or reverse proxies are touched.
install -d -m 0755 /etc/apt/keyrings
curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/gpg.key | gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt -o /etc/apt/sources.list.d/caddy-stable.list
apt-get update -y
apt-get install -y caddy

if ! id zl-event10 >/dev/null 2>&1;then
  useradd --system --home-dir /nonexistent --shell /usr/sbin/nologin zl-event10
fi
install -d -o root -g zl-event10 -m 0750 /opt/zl-event10
install -d -o zl-event10 -g zl-event10 -m 0750 /var/lib/zl-event10 /var/lib/zl-event10-stream

FILES="server.mjs manual-engine.mjs pure-signal.mjs pure-signal-v19.mjs multi-timeframe-trend.mjs v7-reversal-review.mjs panel.html readonly-candles.mjs microstructure-signals.mjs market-enrichment.mjs price-structure.mjs chinese-display.mjs trade-stream-collector.mjs server.test.mjs v23-reversal-quality.test.mjs v7-reversal-review.test.mjs alert-watch.test.mjs microstructure-signals.test.mjs market-enrichment.test.mjs decision-review.test.mjs compact-evidence.test.mjs price-structure.test.mjs trade-stream-collector.test.mjs ui-layout.test.mjs chinese-display.test.mjs"
for f in $FILES;do
  curl -fsSL --retry 3 --max-time 35 "https://raw.githubusercontent.com/zhoujunejune/pikpakzl/$APP_SHA/event10-bot/$f" -o "$STAGE/$f"
  install -o root -g zl-event10 -m 0640 "$STAGE/$f" "/opt/zl-event10/$f"
done

NODE=/usr/bin/node
for f in server.mjs manual-engine.mjs pure-signal.mjs pure-signal-v19.mjs multi-timeframe-trend.mjs readonly-candles.mjs microstructure-signals.mjs market-enrichment.mjs price-structure.mjs chinese-display.mjs trade-stream-collector.mjs;do
  "$NODE" --check "/opt/zl-event10/$f"
done
"$NODE" --test /opt/zl-event10/v23-reversal-quality.test.mjs /opt/zl-event10/alert-watch.test.mjs /opt/zl-event10/microstructure-signals.test.mjs
echo EVENT10_CODE_AND_TESTS_OK=true

cat >/etc/systemd/system/zl-event10-signal.service <<'EOF'
[Unit]
Description=Haipai BTC 10-minute Event Contract Signal Engine (rule-only)
After=network-online.target
Wants=network-online.target
[Service]
Type=simple
User=zl-event10
Group=zl-event10
Environment=NODE_ENV=production
Environment=EVENT10_PORT=13020
Environment=EVENT10_STATE_FILE=/var/lib/zl-event10/manual-sessions-v2.json
Environment=EVENT10_ALERT_RECEIPTS_FILE=/var/lib/zl-event10/alert-receipts-v1.ndjson
ExecStart=/usr/bin/node /opt/zl-event10/server.mjs
Restart=always
RestartSec=3
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
ReadWritePaths=/var/lib/zl-event10
[Install]
WantedBy=multi-user.target
EOF

cat >/etc/systemd/system/zl-event10-trade-stream.service <<'EOF'
[Unit]
Description=Haipai EVENT10 Binance USD-M public aggregate trade recorder
After=network-online.target
Wants=network-online.target
[Service]
Type=simple
User=zl-event10
Group=zl-event10
Environment=EVENT10_STREAM_PORT=13021
Environment=EVENT10_STREAM_STATE=/var/lib/zl-event10-stream
ExecStart=/usr/bin/node --experimental-websocket /opt/zl-event10/trade-stream-collector.mjs
Restart=always
RestartSec=3
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
ReadWritePaths=/var/lib/zl-event10-stream
[Install]
WantedBy=multi-user.target
EOF

cat >/etc/caddy/Caddyfile <<EOF
${HOST} {
  encode zstd gzip
  basic_auth {
    zl ${PANEL_HASH}
  }
  handle_path /event10/* {
    reverse_proxy 127.0.0.1:13020
  }
  handle /api/* {
    reverse_proxy 127.0.0.1:13020
  }
  handle /healthz {
    reverse_proxy 127.0.0.1:13020
  }
  handle / {
    reverse_proxy 127.0.0.1:13020
  }
}
EOF
caddy validate --config /etc/caddy/Caddyfile
systemctl daemon-reload
systemctl enable --now zl-event10-signal.service zl-event10-trade-stream.service caddy.service
systemctl restart zl-event10-signal.service zl-event10-trade-stream.service
systemctl reload caddy

ready=0
for i in $(seq 1 40);do
  if curl -fsS --max-time 3 http://127.0.0.1:13020/healthz -o "$STAGE/health.json" 2>/dev/null;then ready=1;break;fi
  sleep 1
done
test "$ready" = 1 || { journalctl -u zl-event10-signal -n 40 --no-pager -o cat; exit 41; }

python3 - "$STAGE/health.json" <<'PY'
import json,sys
d=json.load(open(sys.argv[1]))
assert d.get("ok") is True, d
print("EVENT10_LOCAL_HEALTH_OK=true")
PY
curl -fsS --max-time 5 http://127.0.0.1:13020/api/status -o "$STAGE/status.json"
python3 - "$STAGE/status.json" <<'PY'
import json,sys
s=json.load(open(sys.argv[1]))
assert s.get("autoTradingEnabled") is False
assert s.get("executionAvailable") is False
assert s.get("modelCalls")==0
assert s.get("thinkingMode")=="disabled"
assert s.get("decisionReviewVersion")=="EVENT10_MIDRANGE_REBOUND_CALIBRATION_V40_20261115"
assert s.get("autoSignalEnabled") is True
print("EVENT10_RULE_ONLY_RUNTIME_OK=true")
print("EVENT10_STRATEGY_VERSION="+str(s.get("decisionReviewVersion")))
print("EVENT10_AUTO_SIGNAL_ENABLED="+str(s.get("autoSignalEnabled")))
print("EVENT10_REAL_TRADING_DISABLED=true")
PY

stream_ready=0
for i in $(seq 1 40);do
  if curl -fsS --max-time 3 http://127.0.0.1:13021/api/health -o "$STAGE/stream.json" 2>/dev/null;then
    if python3 - "$STAGE/stream.json" <<'PY'
import json,sys
d=json.load(open(sys.argv[1]))
raise SystemExit(0 if d.get("connected") is True and int(d.get("totalSinceProcessStart") or 0)>=2 else 1)
PY
    then stream_ready=1;break;fi
  fi
  sleep 1
done
test "$stream_ready" = 1 || { journalctl -u zl-event10-trade-stream -n 40 --no-pager -o cat; exit 51; }
echo EVENT10_PUBLIC_TRADE_STREAM_CONNECTED=true

# Confirm Caddy route and authentication challenge locally; external TLS is verified by Actions.
code=$(curl -k -sS --max-time 8 -o /dev/null -w '%{http_code}' --resolve "$HOST:443:127.0.0.1" "https://$HOST/event10/")
test "$code" = 401 || { echo EVENT10_AUTH_ROUTE_BAD_STATUS="$code"; exit 61; }
echo EVENT10_AUTH_ROUTE_READY=true
echo EVENT10_FRESH_INSTALL_COMPLETE=true
*|'$2y
HOST="prediction.47-237-135-203.sslip.io"
BASE="https://${HOST}"
STAGE="$(mktemp -d /tmp/zl-event10-fresh.XXXXXXXX)"
trap 'rm -rf "$STAGE"' EXIT

echo EVENT10_TARGET_HOST="$HOST"
echo EVENT10_SOURCE_SHA="$APP_SHA"

export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y ca-certificates curl gnupg python3
# Node.js 22 LTS for built-in fetch, AbortSignal.timeout and WebSocket support.
curl -fsSL https://deb.nodesource.com/setup_22.x | bash -
apt-get install -y nodejs
node --version | grep -E '^v22\.'

# Caddy supplies HTTPS and Basic Auth. No other bots or reverse proxies are touched.
install -d -m 0755 /etc/apt/keyrings
curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/gpg.key | gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt -o /etc/apt/sources.list.d/caddy-stable.list
apt-get update -y
apt-get install -y caddy

if ! id zl-event10 >/dev/null 2>&1;then
  useradd --system --home-dir /nonexistent --shell /usr/sbin/nologin zl-event10
fi
install -d -o root -g zl-event10 -m 0750 /opt/zl-event10
install -d -o zl-event10 -g zl-event10 -m 0750 /var/lib/zl-event10 /var/lib/zl-event10-stream

FILES="server.mjs manual-engine.mjs pure-signal.mjs pure-signal-v19.mjs multi-timeframe-trend.mjs v7-reversal-review.mjs panel.html readonly-candles.mjs microstructure-signals.mjs market-enrichment.mjs price-structure.mjs chinese-display.mjs trade-stream-collector.mjs server.test.mjs v23-reversal-quality.test.mjs v7-reversal-review.test.mjs alert-watch.test.mjs microstructure-signals.test.mjs market-enrichment.test.mjs decision-review.test.mjs compact-evidence.test.mjs price-structure.test.mjs trade-stream-collector.test.mjs ui-layout.test.mjs chinese-display.test.mjs"
for f in $FILES;do
  curl -fsSL --retry 3 --max-time 35 "https://raw.githubusercontent.com/zhoujunejune/pikpakzl/$APP_SHA/event10-bot/$f" -o "$STAGE/$f"
  install -o root -g zl-event10 -m 0640 "$STAGE/$f" "/opt/zl-event10/$f"
done

NODE=/usr/bin/node
for f in server.mjs manual-engine.mjs pure-signal.mjs pure-signal-v19.mjs multi-timeframe-trend.mjs readonly-candles.mjs microstructure-signals.mjs market-enrichment.mjs price-structure.mjs chinese-display.mjs trade-stream-collector.mjs;do
  "$NODE" --check "/opt/zl-event10/$f"
done
"$NODE" --test /opt/zl-event10/v23-reversal-quality.test.mjs /opt/zl-event10/alert-watch.test.mjs /opt/zl-event10/microstructure-signals.test.mjs
echo EVENT10_CODE_AND_TESTS_OK=true

cat >/etc/systemd/system/zl-event10-signal.service <<'EOF'
[Unit]
Description=Haipai BTC 10-minute Event Contract Signal Engine (rule-only)
After=network-online.target
Wants=network-online.target
[Service]
Type=simple
User=zl-event10
Group=zl-event10
Environment=NODE_ENV=production
Environment=EVENT10_PORT=13020
Environment=EVENT10_STATE_FILE=/var/lib/zl-event10/manual-sessions-v2.json
Environment=EVENT10_ALERT_RECEIPTS_FILE=/var/lib/zl-event10/alert-receipts-v1.ndjson
ExecStart=/usr/bin/node /opt/zl-event10/server.mjs
Restart=always
RestartSec=3
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
ReadWritePaths=/var/lib/zl-event10
[Install]
WantedBy=multi-user.target
EOF

cat >/etc/systemd/system/zl-event10-trade-stream.service <<'EOF'
[Unit]
Description=Haipai EVENT10 Binance USD-M public aggregate trade recorder
After=network-online.target
Wants=network-online.target
[Service]
Type=simple
User=zl-event10
Group=zl-event10
Environment=EVENT10_STREAM_PORT=13021
Environment=EVENT10_STREAM_STATE=/var/lib/zl-event10-stream
ExecStart=/usr/bin/node --experimental-websocket /opt/zl-event10/trade-stream-collector.mjs
Restart=always
RestartSec=3
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
ReadWritePaths=/var/lib/zl-event10-stream
[Install]
WantedBy=multi-user.target
EOF

cat >/etc/caddy/Caddyfile <<EOF
${HOST} {
  encode zstd gzip
  basic_auth {
    zl ${PANEL_HASH}
  }
  handle_path /event10/* {
    reverse_proxy 127.0.0.1:13020
  }
  handle /api/* {
    reverse_proxy 127.0.0.1:13020
  }
  handle /healthz {
    reverse_proxy 127.0.0.1:13020
  }
  handle / {
    reverse_proxy 127.0.0.1:13020
  }
}
EOF
caddy validate --config /etc/caddy/Caddyfile
systemctl daemon-reload
systemctl enable --now zl-event10-signal.service zl-event10-trade-stream.service caddy.service
systemctl restart zl-event10-signal.service zl-event10-trade-stream.service
systemctl reload caddy

ready=0
for i in $(seq 1 40);do
  if curl -fsS --max-time 3 http://127.0.0.1:13020/healthz -o "$STAGE/health.json" 2>/dev/null;then ready=1;break;fi
  sleep 1
done
test "$ready" = 1 || { journalctl -u zl-event10-signal -n 40 --no-pager -o cat; exit 41; }

python3 - "$STAGE/health.json" <<'PY'
import json,sys
d=json.load(open(sys.argv[1]))
assert d.get("ok") is True, d
print("EVENT10_LOCAL_HEALTH_OK=true")
PY
curl -fsS --max-time 5 http://127.0.0.1:13020/api/status -o "$STAGE/status.json"
python3 - "$STAGE/status.json" <<'PY'
import json,sys
s=json.load(open(sys.argv[1]))
assert s.get("autoTradingEnabled") is False
assert s.get("executionAvailable") is False
assert s.get("modelCalls")==0
assert s.get("thinkingMode")=="disabled"
assert s.get("decisionReviewVersion")=="EVENT10_MIDRANGE_REBOUND_CALIBRATION_V40_20261115"
assert s.get("autoSignalEnabled") is True
print("EVENT10_RULE_ONLY_RUNTIME_OK=true")
print("EVENT10_STRATEGY_VERSION="+str(s.get("decisionReviewVersion")))
print("EVENT10_AUTO_SIGNAL_ENABLED="+str(s.get("autoSignalEnabled")))
print("EVENT10_REAL_TRADING_DISABLED=true")
PY

stream_ready=0
for i in $(seq 1 40);do
  if curl -fsS --max-time 3 http://127.0.0.1:13021/api/health -o "$STAGE/stream.json" 2>/dev/null;then
    if python3 - "$STAGE/stream.json" <<'PY'
import json,sys
d=json.load(open(sys.argv[1]))
raise SystemExit(0 if d.get("connected") is True and int(d.get("totalSinceProcessStart") or 0)>=2 else 1)
PY
    then stream_ready=1;break;fi
  fi
  sleep 1
done
test "$stream_ready" = 1 || { journalctl -u zl-event10-trade-stream -n 40 --no-pager -o cat; exit 51; }
echo EVENT10_PUBLIC_TRADE_STREAM_CONNECTED=true

# Confirm Caddy route and authentication challenge locally; external TLS is verified by Actions.
code=$(curl -k -sS --max-time 8 -o /dev/null -w '%{http_code}' --resolve "$HOST:443:127.0.0.1" "https://$HOST/event10/")
test "$code" = 401 || { echo EVENT10_AUTH_ROUTE_BAD_STATUS="$code"; exit 61; }
echo EVENT10_AUTH_ROUTE_READY=true
echo EVENT10_FRESH_INSTALL_COMPLETE=true
*) ;;
  *) echo EVENT10_PANEL_HASH_FORMAT_INVALID; exit 2 ;;
esac
[[ "${#PANEL_HASH}" -eq 60 ]] || { echo EVENT10_PANEL_HASH_LENGTH_INVALID; exit 2; }
echo EVENT10_PRECHECKS_OK=true
HOST="prediction.47-237-135-203.sslip.io"
BASE="https://${HOST}"
STAGE="$(mktemp -d /tmp/zl-event10-fresh.XXXXXXXX)"
trap 'rm -rf "$STAGE"' EXIT

echo EVENT10_TARGET_HOST="$HOST"
echo EVENT10_SOURCE_SHA="$APP_SHA"

export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y ca-certificates curl gnupg python3
# Node.js 22 LTS for built-in fetch, AbortSignal.timeout and WebSocket support.
curl -fsSL https://deb.nodesource.com/setup_22.x | bash -
apt-get install -y nodejs
node --version | grep -E '^v22\.'

# Caddy supplies HTTPS and Basic Auth. No other bots or reverse proxies are touched.
install -d -m 0755 /etc/apt/keyrings
curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/gpg.key | gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt -o /etc/apt/sources.list.d/caddy-stable.list
apt-get update -y
apt-get install -y caddy

if ! id zl-event10 >/dev/null 2>&1;then
  useradd --system --home-dir /nonexistent --shell /usr/sbin/nologin zl-event10
fi
install -d -o root -g zl-event10 -m 0750 /opt/zl-event10
install -d -o zl-event10 -g zl-event10 -m 0750 /var/lib/zl-event10 /var/lib/zl-event10-stream

FILES="server.mjs manual-engine.mjs pure-signal.mjs pure-signal-v19.mjs multi-timeframe-trend.mjs v7-reversal-review.mjs panel.html readonly-candles.mjs microstructure-signals.mjs market-enrichment.mjs price-structure.mjs chinese-display.mjs trade-stream-collector.mjs server.test.mjs v23-reversal-quality.test.mjs v7-reversal-review.test.mjs alert-watch.test.mjs microstructure-signals.test.mjs market-enrichment.test.mjs decision-review.test.mjs compact-evidence.test.mjs price-structure.test.mjs trade-stream-collector.test.mjs ui-layout.test.mjs chinese-display.test.mjs"
for f in $FILES;do
  curl -fsSL --retry 3 --max-time 35 "https://raw.githubusercontent.com/zhoujunejune/pikpakzl/$APP_SHA/event10-bot/$f" -o "$STAGE/$f"
  install -o root -g zl-event10 -m 0640 "$STAGE/$f" "/opt/zl-event10/$f"
done

NODE=/usr/bin/node
for f in server.mjs manual-engine.mjs pure-signal.mjs pure-signal-v19.mjs multi-timeframe-trend.mjs readonly-candles.mjs microstructure-signals.mjs market-enrichment.mjs price-structure.mjs chinese-display.mjs trade-stream-collector.mjs;do
  "$NODE" --check "/opt/zl-event10/$f"
done
"$NODE" --test /opt/zl-event10/v23-reversal-quality.test.mjs /opt/zl-event10/alert-watch.test.mjs /opt/zl-event10/microstructure-signals.test.mjs
echo EVENT10_CODE_AND_TESTS_OK=true

cat >/etc/systemd/system/zl-event10-signal.service <<'EOF'
[Unit]
Description=Haipai BTC 10-minute Event Contract Signal Engine (rule-only)
After=network-online.target
Wants=network-online.target
[Service]
Type=simple
User=zl-event10
Group=zl-event10
Environment=NODE_ENV=production
Environment=EVENT10_PORT=13020
Environment=EVENT10_STATE_FILE=/var/lib/zl-event10/manual-sessions-v2.json
Environment=EVENT10_ALERT_RECEIPTS_FILE=/var/lib/zl-event10/alert-receipts-v1.ndjson
ExecStart=/usr/bin/node /opt/zl-event10/server.mjs
Restart=always
RestartSec=3
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
ReadWritePaths=/var/lib/zl-event10
[Install]
WantedBy=multi-user.target
EOF

cat >/etc/systemd/system/zl-event10-trade-stream.service <<'EOF'
[Unit]
Description=Haipai EVENT10 Binance USD-M public aggregate trade recorder
After=network-online.target
Wants=network-online.target
[Service]
Type=simple
User=zl-event10
Group=zl-event10
Environment=EVENT10_STREAM_PORT=13021
Environment=EVENT10_STREAM_STATE=/var/lib/zl-event10-stream
ExecStart=/usr/bin/node --experimental-websocket /opt/zl-event10/trade-stream-collector.mjs
Restart=always
RestartSec=3
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
ReadWritePaths=/var/lib/zl-event10-stream
[Install]
WantedBy=multi-user.target
EOF

cat >/etc/caddy/Caddyfile <<EOF
${HOST} {
  encode zstd gzip
  basic_auth {
    zl ${PANEL_HASH}
  }
  handle_path /event10/* {
    reverse_proxy 127.0.0.1:13020
  }
  handle /api/* {
    reverse_proxy 127.0.0.1:13020
  }
  handle /healthz {
    reverse_proxy 127.0.0.1:13020
  }
  handle / {
    reverse_proxy 127.0.0.1:13020
  }
}
EOF
caddy validate --config /etc/caddy/Caddyfile
systemctl daemon-reload
systemctl enable --now zl-event10-signal.service zl-event10-trade-stream.service caddy.service
systemctl restart zl-event10-signal.service zl-event10-trade-stream.service
systemctl reload caddy

ready=0
for i in $(seq 1 40);do
  if curl -fsS --max-time 3 http://127.0.0.1:13020/healthz -o "$STAGE/health.json" 2>/dev/null;then ready=1;break;fi
  sleep 1
done
test "$ready" = 1 || { journalctl -u zl-event10-signal -n 40 --no-pager -o cat; exit 41; }

python3 - "$STAGE/health.json" <<'PY'
import json,sys
d=json.load(open(sys.argv[1]))
assert d.get("ok") is True, d
print("EVENT10_LOCAL_HEALTH_OK=true")
PY
curl -fsS --max-time 5 http://127.0.0.1:13020/api/status -o "$STAGE/status.json"
python3 - "$STAGE/status.json" <<'PY'
import json,sys
s=json.load(open(sys.argv[1]))
assert s.get("autoTradingEnabled") is False
assert s.get("executionAvailable") is False
assert s.get("modelCalls")==0
assert s.get("thinkingMode")=="disabled"
assert s.get("decisionReviewVersion")=="EVENT10_MIDRANGE_REBOUND_CALIBRATION_V40_20261115"
assert s.get("autoSignalEnabled") is True
print("EVENT10_RULE_ONLY_RUNTIME_OK=true")
print("EVENT10_STRATEGY_VERSION="+str(s.get("decisionReviewVersion")))
print("EVENT10_AUTO_SIGNAL_ENABLED="+str(s.get("autoSignalEnabled")))
print("EVENT10_REAL_TRADING_DISABLED=true")
PY

stream_ready=0
for i in $(seq 1 40);do
  if curl -fsS --max-time 3 http://127.0.0.1:13021/api/health -o "$STAGE/stream.json" 2>/dev/null;then
    if python3 - "$STAGE/stream.json" <<'PY'
import json,sys
d=json.load(open(sys.argv[1]))
raise SystemExit(0 if d.get("connected") is True and int(d.get("totalSinceProcessStart") or 0)>=2 else 1)
PY
    then stream_ready=1;break;fi
  fi
  sleep 1
done
test "$stream_ready" = 1 || { journalctl -u zl-event10-trade-stream -n 40 --no-pager -o cat; exit 51; }
echo EVENT10_PUBLIC_TRADE_STREAM_CONNECTED=true

# Confirm Caddy route and authentication challenge locally; external TLS is verified by Actions.
code=$(curl -k -sS --max-time 8 -o /dev/null -w '%{http_code}' --resolve "$HOST:443:127.0.0.1" "https://$HOST/event10/")
test "$code" = 401 || { echo EVENT10_AUTH_ROUTE_BAD_STATUS="$code"; exit 61; }
echo EVENT10_AUTH_ROUTE_READY=true
echo EVENT10_FRESH_INSTALL_COMPLETE=true
