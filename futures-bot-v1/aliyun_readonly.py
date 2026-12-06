#!/usr/bin/env python3
"""Read-only Alibaba SWAS inventory and remote production inspection."""
import os,sys,time,base64,re
REGION="ap-southeast-1"
INSTANCE="bc690db99d43448ea0aed4b55547aafc"
ENDPOINT="swas.ap-southeast-1.aliyuncs.com"

def main():
    key=os.getenv("ALIBABA_CLOUD_ACCESS_KEY_ID","")
    secret=os.getenv("ALIBABA_CLOUD_ACCESS_KEY_SECRET","")
    if not key or not secret:
        print("PREFLIGHT_ERROR: GitHub Actions secret missing"); return 2
    from alibabacloud_swas_open20200601.client import Client
    from alibabacloud_swas_open20200601 import models as m
    from alibabacloud_tea_openapi import models as om
    c=Client(om.Config(access_key_id=key,access_key_secret=secret,endpoint=ENDPOINT,region_id=REGION))
    try:
        rows=c.list_instances(m.ListInstancesRequest(region_id=REGION,page_size=100,page_number=1)).body.instances or []
        matches=[x for x in rows if INSTANCE==getattr(x,"instance_id",None)]
        if len(matches)!=1:
            print("PREFLIGHT_ERROR: new server not uniquely found"); return 3
        s=matches[0]
        print("ALIYUN_INSTANCE_NAME:",getattr(s,"instance_name","unknown"))
        print("ALIYUN_INSTANCE_ID:",INSTANCE)
        print("ALIYUN_INSTANCE_STATUS:",getattr(s,"status","unknown"))
        print("ALIYUN_PUBLIC_IP:",getattr(s,"public_ip_address","unknown"))
        if str(getattr(s,"status",""))!="Running":
            print("REMOTE_INSPECTION_SKIPPED: instance not Running"); return 4
        cmd=r'''#!/bin/bash
set +e
echo "REMOTE_HOST=$(hostname)"
echo "REMOTE_UTC=$(date -u +%FT%TZ)"
echo "REMOTE_UPTIME=$(uptime -p 2>/dev/null)"
echo "OS_RELEASE=$(grep PRETTY_NAME /etc/os-release | cut -d= -f2-)"
echo "--- LISTENING SOCKETS ---"\nss -ltnp 2>/dev/null | head -60\necho "--- SERVICE UNIT ---"\nsystemctl cat zl-futures-bot-paper.service 2>/dev/null | head -120\necho "--- MATCHING SERVICES ---"
systemctl list-units --type=service --all --no-legend 2>/dev/null | grep -Ei 'zl|futures|event|prediction|gunicorn|uvicorn|nginx|docker' | head -60
echo "--- MATCHING PROCESSES ---"
ps -eo pid,etimes,cmd --sort=-etimes | grep -Ei 'python|gunicorn|uvicorn|nginx|docker' | grep -v grep | head -60
echo "--- NGINX ROUTING ---"\nnginx -T 2>/dev/null | grep -E "server_name|proxy_pass|listen " | head -100\necho "--- DEPLOYMENT DIRECTORIES ---"\nfind /opt/zl-futures-bot -maxdepth 2 -type f -printf "%p\\n" 2>/dev/null | head -100
for d in /opt/zl-futures-bot /opt /srv /var/www; do [ -e "$d" ] && ls -ld "$d"; done
echo "--- LOCAL HEALTH PROBES ---"
for u in http://127.0.0.1:8000/status http://127.0.0.1:8080/status http://127.0.0.1:5000/status http://127.0.0.1:8765/status http://127.0.0.1/status; do echo "URL=$u"; curl -sS --max-time 2 -o /tmp/zl_probe.$$ -w "HTTP=%{http_code}\n" "$u"; head -c 500 /tmp/zl_probe.$$ 2>/dev/null; echo; done
echo "--- END READ ONLY INSPECTION ---"
'''
        req=m.RunCommandRequest(region_id=REGION,instance_id=INSTANCE,name="zl-new-server-readonly-inspection",type="RunShellScript",command_content=cmd,working_user="root",timeout=180)
        out=c.run_command(req)
        invoke=getattr(out.body,"invoke_id",None)
        if not invoke:
            print("REMOTE_COMMAND_ERROR: no invocation id"); return 5
        print("REMOTE_COMMAND_ACCEPTED: true")
        for _ in range(36):
            time.sleep(5)
            result=c.describe_invocation_result(m.DescribeInvocationResultRequest(region_id=REGION,instance_id=INSTANCE,invoke_id=invoke)).body.invocation_result
            if not result: continue
            status=str(result.invocation_status)
            if status in ("Success","Failed","Aborted","Invalid","ExecutionTimeout","ClientNotRunning","InstanceNotRunning","CommandNotApplicable","ExitCodeNonzero"):
                raw=result.output or ""
                try:
                    if re.fullmatch(r"[A-Za-z0-9+/=\s]+",raw) and len(raw.strip())%4==0:
                        raw=base64.b64decode(raw,validate=True).decode("utf-8","replace")
                except Exception: pass
                print("REMOTE_COMMAND_STATUS:",status)
                print("REMOTE_EXIT_CODE:",result.exit_code)
                print("REMOTE_INSPECTION_OUTPUT_BEGIN")
                print(raw[-14000:])
                print("REMOTE_INSPECTION_OUTPUT_END")
                return 0 if status=="Success" and int(result.exit_code)==0 else 6
        print("REMOTE_COMMAND_PENDING: invocation not completed within 180 seconds")
        return 7
    except Exception as e:
        print("ALIYUN_API_ERROR_TYPE:",type(e).__name__)
        print("ALIYUN_API_ERROR_CODE:",str(getattr(e,"code","unknown"))[:80])
        return 8
if __name__=="__main__": sys.exit(main())
