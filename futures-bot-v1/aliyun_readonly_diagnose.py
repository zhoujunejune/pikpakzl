#!/usr/bin/env python3
"""Read-only production state inspection. Never restarts or mutates the bot."""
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
    cmd=r"""python3 - <<'PY'
import json
from pathlib import Path
ctl=Path('/var/lib/zl-futures-bot/live-control.json')
paths=[Path('/var/lib/zl-futures-bot/live-state.json'),Path('/var/lib/zl-futures-bot/btcusdc-live-state.json')]
enabled=None
if ctl.exists():
 try: enabled=json.loads(ctl.read_text()).get('enabled')
 except Exception: enabled='UNREADABLE'
print('READONLY_LIVE_SWITCH:',json.dumps(enabled))
for p in paths:
 if not p.exists():
  print('READONLY_STATE:',p.name,'exists=false'); continue
 try:
  s=json.loads(p.read_text()); positions=s.get('live_positions') or {}; pending=s.get('pending')
  print('READONLY_STATE:',p.name,'exists=true','halt='+str(s.get('halt')),'halt_reason='+str(s.get('halt_reason')),'daily_stop_losses='+str(s.get('daily_stop_losses')),'day='+str(s.get('day')),'live_positions_count='+str(len(positions) if isinstance(positions,(dict,list)) else 'INVALID'),'live_positions_nonempty='+str(bool(positions)),'pending_nonempty='+str(bool(pending)),'state_parse=OK')
 except Exception as e: print('READONLY_STATE:',p.name,'exists=true','state_parse=ERROR:'+type(e).__name__)
PY
echo 'READONLY_SERVICE_ACTIVE:'
systemctl is-active zl-futures-bot-paper.service || true
echo 'READONLY_SERVICE_STATUS:'
systemctl status zl-futures-bot-paper.service --no-pager -l | tail -n 35 || true
echo 'READONLY_JOURNAL:'
journalctl -u zl-futures-bot-paper.service -n 60 --no-pager -o short-iso 2>&1 | tail -n 60 || true
echo 'READONLY_LISTEN:'
ss -ltnp 2>/dev/null | grep ':10000' || true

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
