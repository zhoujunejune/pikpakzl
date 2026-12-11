#!/usr/bin/env python3
"""Narrowly-scoped SWAS operations for BTCUSDC production risk state.
Read-only status run requested to verify the deployed min-notional fix and retained risk lock.
"""
import base64, os, sys, time
from alibabacloud_swas_open20200601.client import Client
from alibabacloud_swas_open20200601 import models as m
from alibabacloud_tea_openapi import models as om
REGION="ap-southeast-1"
INSTANCE="bc690db99d43448ea0aed4b55547aafc"
def main():
    op=os.getenv("OPS_OPERATION","status")
    confirm=os.getenv("OPS_CONFIRMATION","")
    if op not in ("status","unlock_daily_lock","recover_staged_profit_lock"): raise SystemExit("OPS_ABORT: unsupported operation")
    if op=="unlock_daily_lock" and confirm!="UNLOCK_DAILY_TWO_STOP_LOSSES":
        raise SystemExit("OPS_ABORT: exact confirmation phrase required")
    key=os.getenv("ALIBABA_CLOUD_ACCESS_KEY_ID",""); secret=os.getenv("ALIBABA_CLOUD_ACCESS_KEY_SECRET","")
    if not key or not secret: raise SystemExit("OPS_ABORT: Alibaba credentials missing")
    client=Client(om.Config(access_key_id=key,access_key_secret=secret,endpoint="swas.ap-southeast-1.aliyuncs.com",region_id=REGION))
    remote=r"""#!/bin/bash
set -Eeuo pipefail
export MODE=live ENABLE_LIVE_ENGINE=true ALLOW_REAL_TRADING=I_ACCEPT_REAL_TRADING DURABLE_STORAGE_CONFIRMED=YES
set -a
[ ! -f /etc/zl-futures-bot-panel.env ] || . /etc/zl-futures-bot-panel.env
set +a
export LIVE_CONTROL_FILE=/var/lib/zl-futures-bot/live-control.json
export LIVE_STATE_FILE=/var/lib/zl-futures-bot/btcusdc-live-state.json
export CONTROL_FILE=/var/lib/zl-futures-bot/control.json
export STATE_FILE=/var/lib/zl-futures-bot/live-state.json
WD="$(systemctl show zl-futures-bot-paper.service -p WorkingDirectory --value)"
test -n "$WD" && test -f "$WD/futures-bot-v1/serve.py" || { echo "OPS_ABORT: service working directory not resolved"; exit 31; }
cd "$WD"
export PYTHONPATH="$WD/futures-bot-v1"
PY=/opt/zl-futures-bot/venv/bin/python
case "OPS_OPERATION_TOKEN" in
status)
 "$PY" - <<'PY2'
import json,os,urllib.request,bot
p=json.load(urllib.request.urlopen("http://127.0.0.1:10000/status",timeout=5)); s=p.get("marketStream") or {}
result={"halted":p.get("halted"),"haltReason":p.get("haltReason"),"dailyStopLosses":p.get("dailyStopLosses"),"dailyStopLossLimit":p.get("dailyStopLossLimit"),"liveTradingEnabled":p.get("liveTradingEnabled"),"workerRunning":p.get("workerRunning"),"marketFresh":s.get("fresh"),"markPriceStreamConnected":s.get("markPriceStreamConnected"),"strategyVersion":(p.get("liveSignal") or {}).get("strategyVersion"),"signalStatus":(p.get("liveSignal") or {}).get("status"),"signalReason":(p.get("liveSignal") or {}).get("reason")}
from pathlib import Path
state_path=Path(os.environ["LIVE_STATE_FILE"])
if state_path.exists():
 durable=json.loads(state_path.read_text())
 pending=durable.get("pending") or {}
 result["durableState"]={"halt":durable.get("halt"),"haltReason":durable.get("halt_reason"),"pendingExists":bool(pending),"pendingSymbol":pending.get("symbol"),"pendingClientId":pending.get("clientId"),"livePositionsCount":len(durable.get("live_positions") or [])}
try:
 api=bot.API()
 api.server_time()
 positions=[x for x in api.positions() if x.get("symbol")=="BTCUSDC"]
 result["exchangePositionRead"]="success"
 result["exchangePositions"]=[{k:x.get(k) for k in ("symbol","positionAmt","entryPrice","markPrice","unRealizedProfit","liquidationPrice","leverage","marginType","isolatedMargin","positionSide","updateTime")} for x in positions]
 result["exchangeOpenOrdersCount"]=len(api.call("GET","/fapi/v1/openOrders",{"symbol":"BTCUSDC"},signed=True))
 result["exchangeOpenAlgoOrdersCount"]=len(api.algo_open("BTCUSDC"))
 result["exchangeOpenAlgoOrders"]=api.algo_open("BTCUSDC")
except Exception as e:
 result["exchangePositionRead"]="failed"
 result["exchangePositionReadError"]=str(e)[:300]
result["exchangeOpenAlgoOrdersSummary"]=[{k:x.get(k) for k in ("algoId","clientAlgoId","orderType","type","side","positionSide","triggerPrice","algoStatus")} for x in result.get("exchangeOpenAlgoOrders",[])]
result.pop("exchangeOpenAlgoOrders",None)
print("OPS_STATUS_JSON="+json.dumps(result,ensure_ascii=False))
PY2
 echo "OPS_JOURNAL_BEGIN"
 journalctl -u zl-futures-bot-paper.service --since "3 hours ago" --no-pager -n 220 2>&1 | tail -220
 echo "OPS_JOURNAL_END"
 "$PY" - <<'PY3'
import json, os
from pathlib import Path
p=Path(os.environ["LIVE_STATE_FILE"])
s=json.loads(p.read_text()) if p.exists() else {}
print("OPS_FINAL_DURABLE_STATE="+json.dumps({"halt":s.get("halt"),"haltReason":s.get("halt_reason"),"pending":s.get("pending"),"livePositions":s.get("live_positions"),"dailyStopLosses":s.get("daily_stop_losses")},ensure_ascii=False))
PY3
 ;;
unlock_daily_lock)
 systemctl stop zl-futures-bot-paper.service
 restart=1
 cleanup(){ if [ "$restart" = 1 ]; then systemctl start zl-futures-bot-paper.service; fi; }
 trap cleanup EXIT
 "$PY" - <<'PY2'
import datetime as dt, grp, json, os, pwd, shutil, tempfile
from pathlib import Path
from zoneinfo import ZoneInfo
import bot, live_control
from controls import read_control
p=Path(os.environ["LIVE_STATE_FILE"])
if live_control.read().get("enabled") is not False: raise SystemExit("UNLOCK_ABORT: real-order switch must be OFF")
c=read_control()
if c.get("emergency_stop") or c.get("entry_enabled") is not True: raise SystemExit("UNLOCK_ABORT: strategy control paused/emergency stop")
if Path(bot.KILL_FILE).exists(): raise SystemExit("UNLOCK_ABORT: kill file exists")
if not p.exists(): raise SystemExit("UNLOCK_ABORT: durable state missing")
s=json.loads(p.read_text()); today=dt.datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d")
if s.get("halt_reason")!="daily_two_stop_losses" or s.get("halt") is not True: raise SystemExit("UNLOCK_ABORT: lock reason mismatch")
if s.get("day")!=today or int(s.get("daily_stop_losses",0))<2: raise SystemExit("UNLOCK_ABORT: daily counter/date mismatch")
if s.get("pending") or s.get("live_positions"): raise SystemExit("UNLOCK_ABORT: local pending order/position exists")
api=bot.API()
if not api.key or not api.secret: raise SystemExit("UNLOCK_ABORT: exchange credentials unavailable")
api.server_time()
positions=api.positions(); orders=api.call("GET","/fapi/v1/openOrders",{"symbol":"BTCUSDC"},signed=True); algos=api.algo_open("BTCUSDC")
if positions or orders or algos: raise SystemExit("UNLOCK_ABORT: exchange position/order/algo exists")
stamp=dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
backup=p.with_name(p.name+".pre-daily-lock-override-"+stamp); shutil.copy2(p,backup)
s["halt"]=False; s["halt_reason"]=None
a=list(s.get("risk_recovery_audit") or [])
a.append({"at":dt.datetime.now(dt.timezone.utc).isoformat(),"action":"owner_confirmed_daily_two_stop_losses_override","daily_stop_losses_preserved":int(s.get("daily_stop_losses",0)),"realTradingSwitchOff":True,"exchangePositions":0,"openOrders":0,"openAlgoOrders":0,"backup":backup.name})
s["risk_recovery_audit"]=a[-20:]
fd,name=tempfile.mkstemp(prefix=".daily-lock-override-",dir=str(p.parent))
try:
 with os.fdopen(fd,"w") as f: json.dump(s,f,ensure_ascii=False); f.flush(); os.fsync(f.fileno())
 os.chown(name,pwd.getpwnam("zlbot").pw_uid,grp.getgrnam("zlbot").gr_gid); os.chmod(name,0o600); os.replace(name,p)
finally:
 try: os.unlink(name)
 except FileNotFoundError: pass
print("DAILY_LOCK_OVERRIDE=APPLIED"); print("DAILY_STOP_LOSSES_COUNTER_PRESERVED="+str(s["daily_stop_losses"])); print("REAL_TRADING_SWITCH=OFF"); print("STATE_BACKUP="+backup.name)
PY2
 ;;
recover_staged_profit_lock)
 systemctl stop zl-futures-bot-paper.service
 restart=1
 cleanup(){ if [ "$restart" = 1 ]; then systemctl start zl-futures-bot-paper.service; fi; }
 trap cleanup EXIT
 "$PY" - <<'PY2'
import datetime as dt, grp, json, os, pwd, shutil, tempfile
from pathlib import Path
import bot, live_control
p=Path(os.environ["LIVE_STATE_FILE"])
if live_control.read().get("enabled") is not False: raise SystemExit("RECOVERY_ABORT: real-order switch must remain OFF")
if not p.exists(): raise SystemExit("RECOVERY_ABORT: durable state missing")
s=json.loads(p.read_text())
allowed={"Live cycle failure: ValueError","Live cycle failure: RuntimeError","Fill price invalidated the prechecked target/reward-risk; emergency close required","Staged profit plan invalid after fill; protective STOP retained","Pending market order found or remains uncertain; manual review required"}
if s.get("halt") is not True or s.get("halt_reason") not in allowed:
 raise SystemExit("RECOVERY_ABORT: halt reason does not match staged-profit failure")
pending=s.get("pending")
if not isinstance(pending,dict) or pending.get("symbol")!="BTCUSDC" or not str(pending.get("clientId","")).startswith("ZLF_") or not pending.get("at"):
 raise SystemExit("RECOVERY_ABORT: pending order does not match the recorded incident")
if s.get("live_positions"): raise SystemExit("RECOVERY_ABORT: local live position remains")
api=bot.API()
if not api.key or not api.secret: raise SystemExit("RECOVERY_ABORT: exchange credentials unavailable")
api.server_time()
symbol="BTCUSDC"; cid=pending["clientId"]; start=int(pending["at"])*1000
order=api.call("GET","/fapi/v1/order",{"symbol":symbol,"origClientOrderId":cid},signed=True)
if str(order.get("status","")).upper()!="FILLED": raise SystemExit("RECOVERY_ABORT: entry order is not FILLED")
entry_qty=float(order.get("executedQty") or 0)
entry_side=str(order.get("side","")).upper()
if entry_qty<=0 or entry_side not in ("BUY","SELL"): raise SystemExit("RECOVERY_ABORT: invalid entry fill")
trades=api.call("GET","/fapi/v1/userTrades",{"symbol":symbol,"startTime":start,"limit":1000},signed=True)
entry_trades=[t for t in trades if str(t.get("orderId"))==str(order.get("orderId"))]
entry_trade_qty=sum(float(t.get("qty") or 0) for t in entry_trades)
if abs(entry_trade_qty-entry_qty)>max(1e-9,entry_qty*1e-6):
 raise SystemExit("RECOVERY_ABORT: entry fills do not reconcile with user trade history")
exit_side="SELL" if entry_side=="BUY" else "BUY"
exit_trades=[t for t in trades if str(t.get("side","")).upper()==exit_side and int(t.get("time",0))>=int(order.get("updateTime") or start)]
exit_qty=sum(float(t.get("qty") or 0) for t in exit_trades)
if exit_qty+max(1e-9,entry_qty*1e-6)<entry_qty:
 raise SystemExit("RECOVERY_ABORT: opposite-side close fills do not cover entry quantity")
positions=[x for x in api.positions() if x.get("symbol")==symbol and abs(float(x.get("positionAmt") or 0))>1e-12]
orders=api.call("GET","/fapi/v1/openOrders",{"symbol":symbol},signed=True)
algos=api.algo_open(symbol)
if positions or orders or algos:
 raise SystemExit("RECOVERY_ABORT: exchange position/open order/algo order remains")
stamp=dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
backup=p.with_name(p.name+".pre-staged-profit-recovery-"+stamp); shutil.copy2(p,backup)
s["pending"]=None; s["halt"]=False; s["halt_reason"]=None
audit=list(s.get("risk_recovery_audit") or [])
audit.append({"at":dt.datetime.now(dt.timezone.utc).isoformat(),"action":"staged_profit_failure_recovered_after_exchange_reconciliation","entryClientOrderId":cid,"entryOrderId":order.get("orderId"),"entryExecutedQty":entry_qty,"oppositeSideCloseQty":exit_qty,"remainingPositions":0,"openOrders":0,"openAlgoOrders":0,"realTradingSwitchOff":True,"dailyStopLossesPreserved":int(s.get("daily_stop_losses",0)),"backup":backup.name})
s["risk_recovery_audit"]=audit[-20:]
fd,name=tempfile.mkstemp(prefix=".staged-profit-recovery-",dir=str(p.parent))
try:
 with os.fdopen(fd,"w") as f: json.dump(s,f,ensure_ascii=False); f.flush(); os.fsync(f.fileno())
 os.chown(name,pwd.getpwnam("zlbot").pw_uid,grp.getgrnam("zlbot").gr_gid); os.chmod(name,0o600); os.replace(name,p)
finally:
 try: os.unlink(name)
 except FileNotFoundError: pass
print("STAGED_PROFIT_LOCK_RECOVERY=APPLIED")
print("ENTRY_EXECUTED_QTY="+str(entry_qty)); print("OPPOSITE_SIDE_CLOSE_QTY="+str(exit_qty))
print("EXCHANGE_POSITIONS=0; OPEN_ORDERS=0; OPEN_ALGO_ORDERS=0")
print("PENDING_CLEARED=YES; DAILY_STOP_LOSSES_PRESERVED="+str(s.get("daily_stop_losses",0)))
print("REAL_TRADING_SWITCH=OFF"); print("STATE_BACKUP="+backup.name)
PY2
 ;;
esac
"""
    remote=remote.replace("OPS_OPERATION_TOKEN",op)
    req=m.RunCommandRequest(region_id=REGION,instance_id=INSTANCE,name="btc-usdc-controlled-risk-ops",type="RunShellScript",command_content=remote,working_user="root",timeout=180)
    invoke=client.run_command(req).body.invoke_id
    if not invoke: raise SystemExit("OPS_ERROR: no invocation ID")
    for _ in range(45):
        time.sleep(4)
        item=client.describe_invocation_result(m.DescribeInvocationResultRequest(region_id=REGION,instance_id=INSTANCE,invoke_id=invoke)).body.invocation_result
        if not item: continue
        status=str(item.invocation_status)
        if status in ("Success","Failed","Aborted","Invalid","ExecutionTimeout","ClientNotRunning","InstanceNotRunning","CommandNotApplicable","ExitCodeNonzero"):
            raw=item.output or ""
            try:
                if len(raw.strip())%4==0: raw=base64.b64decode(raw,validate=True).decode("utf-8","replace")
            except Exception: pass
            print("OPS_STATUS="+status); print("OPS_EXIT_CODE="+str(item.exit_code)); print(raw[-5000:])
            return 0 if status=="Success" and int(item.exit_code)==0 else 2
    raise SystemExit("OPS_ERROR: Cloud Assistant execution timed out")
if __name__=="__main__": main()

# Post-recovery verification checkpoint.

# Refresh production diagnostics after user-reported recurrent RuntimeError.
# Manual read-only production status trigger; no runtime behavior change.
