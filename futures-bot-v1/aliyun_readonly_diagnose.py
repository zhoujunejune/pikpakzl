#!/usr/bin/env python3
"""Read-only production state inspection. Never restarts or mutates the bot."""
# Trigger a fresh post-order-reconciliation production read.
# Diagnostic trigger refresh: inspect current live-cycle risk lock after V5.2 rollout.
import base64, os, re, sys, time
REGION="ap-southeast-1"
INSTANCE="bc690db99d43448ea0aed4b55547aafc"
def main():
    if os.getenv("GITHUB_REF_NAME")!="feature/haipai-btcusdc-futures-integration-20261206":
        print("DIAG_ERROR: unexpected branch"); return 11
    key=os.getenv("ALIBABA_CLOUD_ACCESS_KEY_ID",""); secret=os.getenv("ALIBABA_CLOUD_ACCESS_KEY_SECRET","")
    if not key or not secret: print("DIAG_ERROR: GitHub secrets missing"); return 12
    from alibabacloud_swas_open20200601.client import Client
    from alibabacloud_swas_open20200601 import models as m
    from alibabacloud_tea_openapi import models as om
    client=Client(om.Config(access_key_id=key,access_key_secret=secret,endpoint="swas.ap-southeast-1.aliyuncs.com",region_id=REGION))
    cmd=r"""set -e
echo '===LIVE_API_STATUS==='
python3 - <<'PY'
import json,urllib.request
try:
 d=json.load(urllib.request.urlopen('http://127.0.0.1:10000/status',timeout=5))
 c=d.get('control') or {}; p=d.get('preflight') or {}; ms=d.get('marketStream') or {}
 out={k:d.get(k) for k in ('mode','workerRunning','workerError','liveWorkerRunning','liveWorkerError','liveTradingEnabled','halted','pendingOrderUncertain','dailyStopLosses','dailyStopLossLimit','exchangeAccess')}
 out['control']={k:c.get(k) for k in ('entry_enabled','emergency_stop','leverage','risk_fraction','max_margin_fraction')}
 out['preflight']={k:p.get(k) for k in ('authenticated','testOrderPermission','canEnableRealTrading','blocker')}
 out['marketStream']={k:ms.get(k) for k in ('connected','fresh','markPriceStreamConnected')}
 out['positionCount']=len(d.get('livePositions') or [])
 out['liveSignal']={k:(d.get('liveSignal') or {}).get(k) for k in ('status','reason','updatedAt')}
 print(json.dumps(out,ensure_ascii=False))
except Exception as e: print('LIVE_API_STATUS_ERROR:',type(e).__name__,str(e)[:160])
PY
echo '===PERSISTED_RISK_STATE==='
python3 - <<'PY'
import json,os
from pathlib import Path
base=Path('/var/lib/zl-futures-bot')
paths=[Path(os.environ.get('LIVE_STATE_FILE',base/'btcusdc-live-state.json')),base/'live-state.json']
for p in paths:
 if not p.exists():
  print(p.name, 'exists=false'); continue
 try:
  s=json.loads(p.read_text())
  positions=s.get('live_positions') or {}
  print(p.name,json.dumps({'exists':True,'halt':s.get('halt'),'halt_reason':s.get('halt_reason'),'daily_stop_losses':s.get('daily_stop_losses'),'day':s.get('day'),'positions_count':len(positions) if isinstance(positions,(dict,list)) else 'INVALID','pending':bool(s.get('pending')),'history_tail':[{'reason':x.get('reason'),'net':x.get('net'),'at':x.get('at')} for x in (s.get('history') or [])[-5:] if isinstance(x,dict)]},ensure_ascii=False))
 except Exception as e: print(p.name,'PARSE_ERROR',type(e).__name__)
ctl=Path('/var/lib/zl-futures-bot/live-control.json')
try: print('LIVE_SWITCH',json.dumps(json.loads(ctl.read_text()) if ctl.exists() else {'exists':False}))
except Exception as e: print('LIVE_SWITCH_ERROR',type(e).__name__)
from pathlib import Path
for p in (Path('/var/lib/zl-futures-bot/control.json'),):
 try:
  v=json.loads(p.read_text()) if p.exists() else {}
  print('STRATEGY_CONTROL',json.dumps({k:v.get(k) for k in ('entry_enabled','emergency_stop','leverage','risk_fraction','max_margin_fraction')},ensure_ascii=False))
 except Exception as e: print('STRATEGY_CONTROL_ERROR',type(e).__name__)
PY
echo '===PROCESS_CONFIG==='
systemctl show zl-futures-bot-paper.service -p ActiveState -p SubState -p ExecMainPID -p WorkingDirectory --no-pager || true
echo '===RELEVANT_RECENT_LOGS==='
journalctl -u zl-futures-bot-paper.service -n 200 --no-pager -o cat | grep -E 'futures_live_halted|daily_two|live_recovery|live_worker_failed|futures_live_cycle_error|futures_live_monitor_started|live_position' | tail -n 12 || true
echo '===FINAL_RISK_SUMMARY==='
python3 - <<'PY'
import json,os,urllib.request
from pathlib import Path
o={}
try:
 d=json.load(urllib.request.urlopen('http://127.0.0.1:10000/status',timeout=5))
 o['api']={k:d.get(k) for k in ('mode','workerRunning','workerError','liveWorkerRunning','liveWorkerError','liveTradingEnabled','halted','pendingOrderUncertain','dailyStopLosses','dailyStopLossLimit','exchangeAccess')}
 o['control']={k:(d.get('control') or {}).get(k) for k in ('entry_enabled','emergency_stop','leverage','risk_fraction','max_margin_fraction')}
 o['preflight']={k:(d.get('preflight') or {}).get(k) for k in ('authenticated','testOrderPermission','canEnableRealTrading','blocker')}
 o['marketStream']={k:(d.get('marketStream') or {}).get(k) for k in ('connected','fresh','markPriceStreamConnected')}
 o['positionCount']=len(d.get('livePositions') or [])
 o['signal']={k:(d.get('liveSignal') or {}).get(k) for k in ('status','reason','updatedAt')}
except Exception as e:o['apiError']=type(e).__name__+':'+str(e)[:100]
base=Path('/var/lib/zl-futures-bot')
p=Path(os.environ.get('LIVE_STATE_FILE',base/'btcusdc-live-state.json'))
for q in [p,base/'live-state.json']:
 if q.exists():
  try:
   s=json.loads(q.read_text()); pos=s.get('live_positions') or {}
   o[q.name]={k:s.get(k) for k in ('halt','halt_reason','daily_stop_losses','day')}
   o[q.name]['positionCount']=len(pos) if isinstance(pos,(dict,list)) else 'INVALID'
   pending=s.get('pending')
   o[q.name]['pending']=({k:pending.get(k) for k in ('symbol','clientId','positionSide','at')} if isinstance(pending,dict) else bool(pending))
   if isinstance(pending,dict) and pending.get('symbol') and pending.get('clientId'):
    try:
     import sys
     sys.path.insert(0,str(Path('/opt/zl-futures-bot/releases')/Path(__file__).name))
    except Exception: pass
  except Exception as e:o[q.name+'Error']=type(e).__name__
 else:o[q.name]={'exists':False}
cp=base/'live-control.json'
try:o['liveSwitch']=json.loads(cp.read_text()) if cp.exists() else {'exists':False}
except Exception as e:o['liveSwitchError']=type(e).__name__
# Read-only query for the CURRENT pending market-entry client ID.
try:
 import sys
 candidates=list(Path('/opt/zl-futures-bot/releases').glob('*/futures-bot-v1'))
 if candidates:
  sys.path.insert(0,str(candidates[-1]))
  import bot
  current=json.loads(p.read_text()) if p.exists() else {}
  pending=current.get('pending')
  if isinstance(pending,dict) and pending.get('symbol') and pending.get('clientId'):
   api=bot.API()
   row=api.call('GET','/fapi/v1/order',{'symbol':pending['symbol'],'origClientOrderId':pending['clientId']},signed=True)
   o['CURRENT_PENDING_ORDER_QUERY']={k:row.get(k) for k in ('symbol','clientOrderId','status','origQty','executedQty','avgPrice','side','positionSide','updateTime')}
  else:o['CURRENT_PENDING_ORDER_QUERY']='no_current_pending_client_id'
 else:o['CURRENT_PENDING_ORDER_QUERY']='bot_module_unavailable'
except Exception as e:o['CURRENT_PENDING_ORDER_QUERY_ERROR']={'type':type(e).__name__,'message':str(e)[:180]}
print(json.dumps(o,ensure_ascii=False))
PY
echo '===BINANCE_READONLY_RECONCILE==='
set -a
if [ -f /etc/zl-futures-bot-panel.env ]; then . /etc/zl-futures-bot-panel.env; fi
set +a
WD="$(systemctl show zl-futures-bot-paper.service -p WorkingDirectory --value)"
cd "$WD"
 MODDIR="$(find /opt/zl-futures-bot/releases -path '*/futures-bot-v1/bot.py' -print -quit 2>/dev/null | xargs -r dirname)"
if [ -z "$MODDIR" ]; then echo 'BINANCE_READONLY_ERROR module_path_unavailable'; else
PYTHONPATH="$MODDIR" /opt/zl-futures-bot/venv/bin/python - <<'PY'
import json
from pathlib import Path
import bot
base=Path('/var/lib/zl-futures-bot')
current_state=base/'btcusdc-live-state.json'
current_pending=None
if current_state.exists():
 try:
  current_pending=json.loads(current_state.read_text()).get('pending')
  print('CURRENT_PENDING_INTENT',json.dumps({k:current_pending.get(k) for k in ('symbol','clientId','positionSide','at')} if isinstance(current_pending,dict) else None,ensure_ascii=False))
 except Exception as e: print('CURRENT_PENDING_READ_ERROR',type(e).__name__)
backup=base/'btcusdc-live-state.json.pre-v5-stale-pending-backup'
pending=None
if backup.exists():
 try:
  old=json.loads(backup.read_text()); pending=old.get('pending')
  print('ARCHIVED_PENDING_PRESENT',bool(pending))
 except Exception as e: print('ARCHIVE_READ_ERROR',type(e).__name__)
else: print('ARCHIVED_PENDING_PRESENT',False)
api=bot.API()
if not api.key or not api.secret:
 print('BINANCE_READONLY_ERROR','credentials_unavailable')
 raise SystemExit(0)
try:
 api.server_time()
 positions=api.positions()
 algos=api.algo_open('BTCUSDC')
 orders=api.call('GET','/fapi/v1/openOrders',{'symbol':'BTCUSDC'},signed=True)
 print('BINANCE_CURRENT_STATE',json.dumps({
  'positionCount':len(positions),
  'positions':[{'symbol':p.get('symbol'),'positionSide':p.get('positionSide'),'amount':p.get('positionAmt')} for p in positions],
  'openStandardOrders':len(orders),
  'openAlgoOrders':len(algos),
  'algoTypes':[{'type':x.get('orderType') or x.get('type'),'status':x.get('algoStatus')} for x in algos]
 },ensure_ascii=False))
except Exception as e:
 print('BINANCE_READONLY_ERROR',type(e).__name__,('order_not_found_or_http_error' if 'HTTP 400' in str(e) else 'request_failed'))
for label,item in (('CURRENT',current_pending),('ARCHIVED',pending)):
 if isinstance(item,dict) and item.get('symbol') and item.get('clientId'):
  try:
   row=api.call('GET','/fapi/v1/order',{'symbol':item['symbol'],'origClientOrderId':item['clientId']},signed=True)
   print(label+'_ORDER_QUERY',json.dumps({k:row.get(k) for k in ('symbol','clientOrderId','status','origQty','executedQty','avgPrice','side','positionSide','updateTime')},ensure_ascii=False))
  except Exception as e:
   code='not_found' if '-2013' in str(e) else 'query_failed'
   print(label+'_ORDER_QUERY',code,type(e).__name__,str(e)[:120])
 else:
  print(label+'_ORDER_QUERY','no_client_order_id')
PY
fi
"""
    try:
        r=client.run_command(m.RunCommandRequest(region_id=REGION,instance_id=INSTANCE,name="zl-futures-v1-readonly-state-diagnostic",type="RunShellScript",command_content=cmd,working_user="root",timeout=120))
        invoke_id=r.body.invoke_id
        if not invoke_id: print("DIAG_ERROR: no invocation ID"); return 13
        print("DIAG_TARGET_ID:",INSTANCE)
        for _ in range(30):
            time.sleep(4)
            result=client.describe_invocation_result(m.DescribeInvocationResultRequest(region_id=REGION,instance_id=INSTANCE,invoke_id=invoke_id))
            inv=result.body.invocation_result
            if not inv: continue
            status=str(inv.invocation_status)
            if status in ("Success","Failed","Aborted","Invalid","ExecutionTimeout","ClientNotRunning","InstanceNotRunning","CommandNotApplicable","ExitCodeNonzero"):
                raw=inv.output or ""
                try:
                    if re.fullmatch(r"[A-Za-z0-9+/=\\s]+",raw) and len(raw.strip())%4==0: raw=base64.b64decode(raw,validate=True).decode("utf-8","replace")
                except Exception: pass
                print("DIAG_STATUS:",status,"EXIT:",inv.exit_code); print("DIAG_OUTPUT:",raw[-3000:])
                return 0 if status=="Success" and int(inv.exit_code)==0 else 14
        print("DIAG_NOT_CONFIRMED"); return 15
    except Exception as e:
        print("DIAG_API_ERROR:",type(e).__name__,str(getattr(e,"code","unknown"))[:70]); return 16
if __name__=="__main__": sys.exit(main())
# Manual status verification trigger only; diagnostic logic remains unchanged.
