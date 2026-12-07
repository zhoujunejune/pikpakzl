#!/usr/bin/env python3
"""Deploy authenticated live-capable futures bot through Alibaba SWAS RunCommand.
Uses hardcoded target and audited command template; GH secrets never leave the
runner. Source is checked out at this workflow run's immutable commit SHA.
"""
import base64
import os
import re
import sys
import time

REGION="ap-southeast-1"
INSTANCE="bc690db99d43448ea0aed4b55547aafc"
REPO="https://github.com/zhoujunejune/pikpakzl.git"
BRANCH="feature/haipai-btcusdc-futures-integration-20261206"

def main():
    sha=os.getenv("GITHUB_SHA","").lower()
    if not re.fullmatch(r"[a-f0-9]{40}",sha):
        print("DEPLOY_ERROR: invalid commit SHA")
        return 10
    if os.getenv("GITHUB_REF_NAME")!=BRANCH:
        print("DEPLOY_ERROR: unexpected branch")
        return 11
    key=os.getenv("ALIBABA_CLOUD_ACCESS_KEY_ID","")
    secret=os.getenv("ALIBABA_CLOUD_ACCESS_KEY_SECRET","")
    if not key or not secret:
        print("DEPLOY_ERROR: GitHub secrets missing")
        return 12
    from alibabacloud_swas_open20200601.client import Client
    from alibabacloud_swas_open20200601 import models as m
    from alibabacloud_tea_openapi import models as om
    client=Client(om.Config(access_key_id=key,access_key_secret=secret,
        endpoint="swas.ap-southeast-1.aliyuncs.com",region_id=REGION))
    # Inspect live state before any restart; never force the owner switch off or flatten positions.
    cmd=f"""#!/bin/bash
set -Eeuo pipefail
ROOT=/opt/zl-futures-bot
RELEASE="$ROOT/releases/{sha}"
mkdir -p "$ROOT/releases"
# Deploy into an immutable release directory. Never reuse or overwrite the legacy src directory.
if [ -d "$RELEASE/.git" ]; then
  git -C "$RELEASE" fetch --depth=1 origin {BRANCH}
else
  if [ -e "$RELEASE" ]; then echo "DEPLOY_ABORT: release path exists but is not a git checkout"; exit 44; fi
  git clone --depth 1 --branch {BRANCH} {REPO} "$RELEASE"
fi
git -C "$RELEASE" checkout --force --detach {sha}
test "$(git -C "$RELEASE" rev-parse HEAD)" = "{sha}"
cd "$RELEASE"
python3 - <<'PY'
import json, os, shutil, tempfile
from pathlib import Path
ctl=Path('/var/lib/zl-futures-bot/live-control.json')
if ctl.exists() and json.loads(ctl.read_text()).get('enabled') is not False:
    raise SystemExit('DEPLOY_DEFERRED: live owner switch is not explicitly OFF')
paths=[Path('/var/lib/zl-futures-bot/live-state.json'),Path('/var/lib/zl-futures-bot/btcusdc-live-state.json')]
for p in paths:
    if p.exists():
        state=json.loads(p.read_text())
        if state.get('live_positions'):
            raise SystemExit('DEPLOY_DEFERRED: live positions exist in '+p.name)
p=Path('/var/lib/zl-futures-bot/btcusdc-live-state.json')
if p.exists():
    state=json.loads(p.read_text())
    if state.get('pending'):
        backup=p.with_name(p.name+'.pre-v5-stale-pending-backup')
        if backup.exists():
            archived=json.loads(backup.read_text())
            if (archived.get('pending') or {}).get('clientId') != state['pending'].get('clientId'):
                raise SystemExit('DEPLOY_ABORT: existing backup belongs to a different pending order')
            print('PENDING_ORDER_BACKUP_MATCHES_CURRENT_INTENT')
        else:
            shutil.copy2(p,backup)
        state['pending']=None
        fd,tmp=tempfile.mkstemp(prefix=p.name+'.',dir=str(p.parent))
        try:
            with os.fdopen(fd,'w') as out:
                json.dump(state,out,separators=(',',':'))
                out.flush()
                os.fsync(out.fileno())
            os.chmod(tmp,p.stat().st_mode)
            os.replace(tmp,p)
        finally:
            if os.path.exists(tmp): os.unlink(tmp)
        print('STALE_PENDING_ARCHIVED_AND_CLEARED')
print('DEPLOY_SAFE_RESTART_CHECK=PASS')
PY
bash futures-bot-v1/install_aliyun.sh
# Reconcile only the specific legacy halt caused by the archived uncertain market entry.
# The recovery path is fail-closed and uses read-only exchange queries only.
set -a
if [ -f /etc/zl-futures-bot-panel.env ]; then . /etc/zl-futures-bot-panel.env; fi
set +a
export MODE=live ENABLE_LIVE_ENGINE=true ALLOW_REAL_TRADING=I_ACCEPT_REAL_TRADING DURABLE_STORAGE_CONFIRMED=YES
export LIVE_CONTROL_FILE=/var/lib/zl-futures-bot/live-control.json
export LIVE_STATE_FILE=/var/lib/zl-futures-bot/btcusdc-live-state.json
export CONTROL_FILE=/var/lib/zl-futures-bot/control.json
export STATE_FILE=/var/lib/zl-futures-bot/live-state.json
cd "$RELEASE"
PYTHONPATH="$RELEASE/futures-bot-v1" /opt/zl-futures-bot/venv/bin/python - <<'PY'
import datetime as dt
import grp
import json
import os
import pwd
import shutil
import subprocess
import time
import urllib.request
from pathlib import Path
import bot
import live_control
import live_engine
from controls import read_control

state=live_engine.load()
if not state.get("halt"):
    print("LEGACY_HALT_RECOVERY=SKIP_ALREADY_CLEAR")
    raise SystemExit(0)
if state.get("halt_reason") is not None:
    print("LEGACY_HALT_RECOVERY=SKIP_DIFFERENT_RISK_REASON")
    raise SystemExit(0)
if int(state.get("daily_stop_losses",0)) != 0:
    print("LEGACY_HALT_RECOVERY=SKIP_STOP_LOSS_COUNTER_NONZERO")
    raise SystemExit(0)
if state.get("live_positions") or state.get("pending"):
    raise SystemExit("RECOVERY_ABORT: current local position or pending order exists")
if live_control.read().get("enabled") is not False:
    raise SystemExit("RECOVERY_ABORT: real-trading owner switch is not OFF")
control=read_control()
if control.get("emergency_stop") or control.get("entry_enabled") is not True:
    raise SystemExit("RECOVERY_ABORT: strategy-level emergency or entry pause is active")
if Path(bot.KILL_FILE).exists():
    raise SystemExit("RECOVERY_ABORT: kill file exists")
archive=Path("/var/lib/zl-futures-bot/btcusdc-live-state.json.pre-v5-stale-pending-backup")
if not archive.exists():
    print("LEGACY_HALT_RECOVERY=SKIP_NO_ARCHIVED_PENDING")
    raise SystemExit(0)
old=json.loads(archive.read_text(encoding="utf-8"))
pending=old.get("pending")
if not isinstance(pending,dict) or pending.get("symbol")!="BTCUSDC" or not pending.get("clientId"):
    print("LEGACY_HALT_RECOVERY=SKIP_ARCHIVED_ORDER_ID_MISSING")
    raise SystemExit(0)
api=bot.API()
if not api.key or not api.secret:
    raise SystemExit("RECOVERY_ABORT: Binance credentials unavailable")
api.server_time()
try:
    api.call("GET","/fapi/v1/order",dict(symbol="BTCUSDC",origClientOrderId=pending["clientId"]),signed=True)
except Exception as exc:
    if "-2013" not in str(exc):
        raise SystemExit("RECOVERY_ABORT: archived Binance order query was inconclusive: "+type(exc).__name__)
else:
    raise SystemExit("RECOVERY_ABORT: archived market order exists; manual reconciliation required")
def verify_exchange_flat():
    positions=api.positions()
    orders=api.call("GET","/fapi/v1/openOrders",dict(symbol="BTCUSDC"),signed=True)
    algos=api.algo_open("BTCUSDC")
    if positions or orders or algos:
        raise RuntimeError("exchange still has a position or open order")
    return len(positions),len(orders),len(algos)
verify_exchange_flat()
# Stop the scanner only after every lock-release precondition passed.
subprocess.run(["systemctl","stop","zl-futures-bot-paper.service"],check=True,timeout=30)
try:
    state=live_engine.load()
    if not state.get("halt") or state.get("halt_reason") is not None:
        raise RuntimeError("risk state changed during stop")
    if state.get("live_positions") or state.get("pending") or int(state.get("daily_stop_losses",0))!=0:
        raise RuntimeError("local trade state changed during stop")
    if live_control.read().get("enabled") is not False or Path(bot.KILL_FILE).exists():
        raise RuntimeError("live switch or kill-file precondition changed")
    verify_exchange_flat()
    stamp=dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup=live_engine.STATE_FILE.with_name(live_engine.STATE_FILE.name+".pre-risk-recovery-"+stamp)
    if backup.exists():
        raise RuntimeError("recovery backup already exists")
    shutil.copy2(live_engine.STATE_FILE,backup)
    state["halt"]=False
    state["halt_reason"]=None
    state["pending"]=None
    audit=list(state.get("risk_recovery_audit") or [])
    audit.append(dict(at=dt.datetime.now(dt.timezone.utc).isoformat(),
        reason="archived_market_order_not_found_and_exchange_flat",
        archivedClientOrderId=pending["clientId"],
        positions=0,openOrders=0,openAlgoOrders=0,realTradingSwitchOff=True,
        priorStateBackup=backup.name))
    state["risk_recovery_audit"]=audit[-20:]
    live_engine.persist(state)
    # The bot service runs as zlbot, never as root. Atomic replace adopts the
    # caller's owner, so explicitly restore the service owner before restart.
    os.chown(live_engine.STATE_FILE,pwd.getpwnam("zlbot").pw_uid,grp.getgrnam("zlbot").gr_gid)
    os.chmod(live_engine.STATE_FILE,0o600)
    print("LEGACY_HALT_RECOVERY_STATE_CLEARED=YES")
    print("LEGACY_HALT_RECOVERY_BACKUP="+backup.name)
finally:
    subprocess.run(["systemctl","start","zl-futures-bot-paper.service"],check=True,timeout=30)
# Confirm the restarted production service has the lock cleared, stays disarmed,
# and has resumed fresh mark-price plus all required candle streams.
ready=False
last=None
for attempt in range(40):
    try:
        with urllib.request.urlopen("http://127.0.0.1:10000/status",timeout=4) as response:
            d=json.loads(response.read().decode("utf-8"))
        stream=d.get("marketStream") or dict()
        klines=stream.get("klines") or dict()
        feeds_fresh=bool(stream.get("fresh") and all((klines.get(tf) or dict()).get("fresh") for tf in ("1m","5m","15m","30m")))
        ready=(d.get("mode")=="live" and d.get("halted") is False and
               d.get("liveTradingEnabled") is False and d.get("workerRunning") is True and
               d.get("workerError") is None and stream.get("markPriceStreamConnected") is True and feeds_fresh)
        if ready:
            print("LEGACY_HALT_RECOVERY_PRODUCTION_STATUS="+json.dumps(dict(
                halted=d.get("halted"),liveTradingEnabled=d.get("liveTradingEnabled"),
                workerRunning=d.get("workerRunning"),marketFresh=feeds_fresh,
                markPriceConnected=stream.get("markPriceStreamConnected")),ensure_ascii=False))
            break
    except Exception as exc:
        last=type(exc).__name__
    time.sleep(2)
if not ready:
    raise SystemExit("RECOVERY_POSTCHECK_FAILED: "+str(last))
print("LEGACY_UNCERTAIN_ENTRY_HALT_RECOVERED=YES")
print("REAL_TRADING_SWITCH=OFF")
PY
# Read-only production market-stream diagnostic via the local status endpoint.
python3 - <<'PY'
import json, time, urllib.request
url='http://127.0.0.1:10000/status'
last=None
payload=None
ready=False
for attempt in range(20):
    try:
        with urllib.request.urlopen(url, timeout=3) as response:
            payload=json.loads(response.read().decode('utf-8'))
        stream=payload.get('marketStream') or {{}}
        klines=stream.get('klines') or {{}}
        ready=bool(stream.get('fresh') and all(
            (klines.get(tf) or {{}}).get('fresh')
            for tf in ('1m','5m','15m','30m')
        ))
        if ready:
            break
    except Exception as exc:
        last=type(exc).__name__
    time.sleep(2)
if payload is not None:
    stream=payload.get('marketStream') or {{}}
    print('PRODUCTION_MARKET_STREAM_DIAGNOSTIC:', json.dumps(dict(
        mode=payload.get('mode'),
        liveTradingEnabled=payload.get('liveTradingEnabled'),
        marketStream=stream
    ), ensure_ascii=False, sort_keys=True))
if not ready:
    print('PRODUCTION_MARKET_STREAM_NOT_FRESH_AFTER_WAIT:', last)
    subprocess.run(['journalctl','-u','zl-futures-bot-paper.service','-n','80','--no-pager'],check=False)
    raise SystemExit(9)
print('PRODUCTION_MARKET_STREAM_FRESH_ALL_PERIODS=true')
PY
"""
    try:
        print("DEPLOY_TARGET_ID:",INSTANCE)
        print("DEPLOY_COMMIT:",sha)
        print("DEPLOY_MODE: current Alibaba instance; preserve live switch, positions and pending orders")
        r=client.run_command(m.RunCommandRequest(region_id=REGION,instance_id=INSTANCE,
            name="zl-futures-v1-owner-live-install",type="RunShellScript",
            command_content=cmd,working_user="root",timeout=1000))
        invoke_id=r.body.invoke_id
        if not invoke_id:
            print("DEPLOY_ERROR: no invocation ID")
            return 13
        print("DEPLOY: Cloud Assistant accepted installation")
        for attempt in range(160):
            time.sleep(5)
            result=client.describe_invocation_result(m.DescribeInvocationResultRequest(
                region_id=REGION,instance_id=INSTANCE,invoke_id=invoke_id))
            inv=result.body.invocation_result
            if not inv:
                continue
            status=str(inv.invocation_status)
            if status in ("Success","Failed","Aborted","Invalid","ExecutionTimeout","ClientNotRunning",
                           "InstanceNotRunning","CommandNotApplicable","ExitCodeNonzero"):
                raw=inv.output or ""
                # SWAS SDK sometimes returns base64 text, despite docs describing plaintext.
                try:
                    if re.fullmatch(r"[A-Za-z0-9+/=\s]+",raw) and len(raw.strip())%4==0:
                        decoded=base64.b64decode(raw,validate=True).decode("utf-8","replace")
                        raw=decoded
                except Exception:
                    pass
                print("DEPLOY_STATUS:",status)
                print("DEPLOY_EXIT_CODE:",inv.exit_code)
                # Only static installer messages; no credentials are used on VM.
                print("DEPLOY_LOG_TAIL:",raw[-4500:])
                if status=="Success" and int(inv.exit_code)==42:
                    print("DEPLOY_RESULT: DEFERRED_SAFE; no live process or order was changed")
                    return 0
                return 0 if status=="Success" and int(inv.exit_code)==0 else 14
        print("DEPLOY_NOT_CONFIRMED: exceeded poll window; check Cloud Assistant results")
        return 15
    except Exception as e:
        # Never print opaque error messages containing request bodies or authorization.
        print("DEPLOY_API_ERROR_TYPE:",type(e).__name__)
        print("DEPLOY_API_ERROR_CODE:",str(getattr(e,"code","unknown"))[:70])
        return 16

if __name__=="__main__":
    sys.exit(main())
