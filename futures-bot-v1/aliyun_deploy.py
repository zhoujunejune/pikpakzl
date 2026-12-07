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
import json
from pathlib import Path
ctl=Path('/var/lib/zl-futures-bot/live-control.json')
states=[Path('/var/lib/zl-futures-bot/live-state.json'), Path('/var/lib/zl-futures-bot/btcusdc-live-state.json')]
if ctl.exists() and json.loads(ctl.read_text()).get('enabled') is True:
    print('DEPLOY_DEFERRED: live owner switch is ON; active service was not restarted')
    raise SystemExit(42)
for state in states:
    if state.exists():
        s=json.loads(state.read_text())
        if s.get('live_positions') or s.get('pending'):
            print('DEPLOY_DEFERRED: live position/order exists in '+str(state)+'; active service was not restarted')
            raise SystemExit(42)
# Owner confirmed no exchange-side open orders. Preserve a byte-for-byte backup,
# then clear only the stale local pending marker; never alter positions or switch.
python3 - <<'PY'
import json, os, shutil, tempfile
from pathlib import Path
ctl=Path('/var/lib/zl-futures-bot/live-control.json')
if ctl.exists() and json.loads(ctl.read_text()).get('enabled') is not False:
    raise SystemExit('DEPLOY_ABORT: live owner switch is not explicitly OFF')
p=Path('/var/lib/zl-futures-bot/btcusdc-live-state.json')
if p.exists():
    state=json.loads(p.read_text())
    if state.get('live_positions'):
        raise SystemExit('DEPLOY_ABORT: live positions exist; state untouched')
    if state.get('pending'):
        backup=p.with_name(p.name+'.pre-v5-stale-pending-backup')
        if backup.exists():
            raise SystemExit('DEPLOY_ABORT: pending backup already exists; manual review required')
        shutil.copy2(p, backup)
        state['pending']=None
        fd,tmp=tempfile.mkstemp(prefix=p.name+'.',dir=str(p.parent))
        try:
            with os.fdopen(fd,'w') as out:
                json.dump(state,out,separators=(',',':'))
                out.flush(); os.fsync(out.fileno())
            os.chmod(tmp,p.stat().st_mode)
            os.replace(tmp,p)
        finally:
            if os.path.exists(tmp): os.unlink(tmp)
        print('STALE_PENDING_CLEARED: original state backed up; positions preserved')
    else:
        print('NO_PENDING_MARKER: no state cleanup needed')
else:
    print('NO_LIVE_STATE_FILE: no state cleanup needed')
PY
print('DEPLOY_SAFE_RESTART_CHECK=PASS')
PY
bash futures-bot-v1/install_aliyun.sh
# Read-only production market-stream diagnostic via the local status endpoint.
python3 - <<'PY'
import json, time, urllib.request
url='http://127.0.0.1:10000/status'
last=None
for attempt in range(12):
    try:
        with urllib.request.urlopen(url, timeout=3) as response:
            payload=json.loads(response.read().decode('utf-8'))
        stream=payload.get('marketStream') or {{}}
        print('PRODUCTION_MARKET_STREAM_DIAGNOSTIC:', json.dumps(dict(
            mode=payload.get('mode'),
            liveTradingEnabled=payload.get('liveTradingEnabled'),
            marketStream=stream
        ), ensure_ascii=False, sort_keys=True))
        break
    except Exception as exc:
        last=type(exc).__name__
        time.sleep(2)
else:
    print('PRODUCTION_MARKET_STREAM_DIAGNOSTIC_UNAVAILABLE:', last)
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
