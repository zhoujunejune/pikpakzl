#!/usr/bin/env python3
"""Deploy the isolated paper-only perpetual service to the new Alibaba instance.

This does not reinstall EVENT10, restart its Node services, expose a new port,
or enable real orders. It only installs/updates the separate port-13022 service
and adds its authenticated /perpetual/ reverse-proxy route.
"""
import base64
import os
import re
import sys
import time

REGION = "ap-southeast-1"
INSTANCE = "bc690db99d43448ea0aed4b55547aafc"
IP = "47.237.135.203"
BRANCH = "deploy/event10-new-aliyun-20261206"


def main():
    sha = os.getenv("GITHUB_SHA", "").lower()
    if os.getenv("GITHUB_REF_NAME") != BRANCH or not re.fullmatch(r"[a-f0-9]{40}", sha):
        print("FUTURES_DEPLOY_ERROR: wrong branch or invalid commit SHA")
        return 2
    key = os.getenv("ALIBABA_CLOUD_ACCESS_KEY_ID", "")
    secret = os.getenv("ALIBABA_CLOUD_ACCESS_KEY_SECRET", "")
    if not key or not secret:
        print("FUTURES_DEPLOY_ERROR: Alibaba RAM credentials are missing")
        return 3

    from alibabacloud_swas_open20200601.client import Client
    from alibabacloud_swas_open20200601 import models as sw
    from alibabacloud_tea_openapi import models as api

    client = Client(api.Config(
        access_key_id=key,
        access_key_secret=secret,
        region_id=REGION,
        endpoint="swas.ap-southeast-1.aliyuncs.com",
    ))

    try:
        body = client.list_instances(sw.ListInstancesRequest(
            region_id=REGION, page_number=1, page_size=100
        )).body
        rows = body.to_map().get("Instances") or []
        match = next((row for row in rows
                      if row.get("InstanceId") == INSTANCE
                      and row.get("PublicIpAddress") == IP
                      and row.get("Status") == "Running"), None)
        if not match:
            print("FUTURES_DEPLOY_ERROR: new Alibaba target is not running or identity mismatched")
            return 4

        command = f"""#!/bin/bash
set -Eeuo pipefail
stage=$(mktemp -d /tmp/zl-futures-deploy.XXXXXXXX)
curl -fsSL --retry 3 --max-time 45 \
  "https://raw.githubusercontent.com/zhoujunejune/pikpakzl/{sha}/futures-bot-v1/install_new_server_paper.sh" \
  -o "$stage/install.sh"
export APP_SHA="{sha}"
bash "$stage/install.sh"
rm -rf "$stage"
"""
        print("FUTURES_TARGET_INSTANCE: new Singapore Alibaba light server")
        print("FUTURES_TARGET_IP:", IP)
        print("FUTURES_SOURCE_SHA:", sha)
        print("FUTURES_DEPLOY_MODE: PAPER_ONLY")
        response = client.run_command(sw.RunCommandRequest(
            region_id=REGION,
            instance_id=INSTANCE,
            name="haipai-perpetual-paper-install",
            type="RunShellScript",
            command_content=command,
            working_user="root",
            timeout=900,
        ))
        invoke_id = response.body.invoke_id
        if not invoke_id:
            print("FUTURES_DEPLOY_ERROR: Cloud Assistant did not return an invocation ID")
            return 5

        print("FUTURES_REMOTE_COMMAND_SUBMITTED=true", flush=True)
        terminal = {
            "Success", "Failed", "Aborted", "Invalid", "ExecutionTimeout",
            "ClientNotRunning", "InstanceNotRunning", "CommandNotApplicable",
            "ExitCodeNonzero",
        }
        for _ in range(180):
            time.sleep(5)
            result = client.describe_invocation_result(
                sw.DescribeInvocationResultRequest(
                    region_id=REGION,
                    instance_id=INSTANCE,
                    invoke_id=invoke_id,
                )
            ).body.invocation_result
            if not result:
                continue
            status = str(result.invocation_status)
            if status not in terminal:
                continue
            raw = result.output or ""
            try:
                raw = base64.b64decode(raw, validate=True).decode("utf-8", "replace")
            except Exception:
                pass
            for line in raw.splitlines():
                if line.startswith("FUTURES_") or line.startswith("EVENT10_SERVICES_NOT_RESTARTED"):
                    print(line, flush=True)
            print("FUTURES_REMOTE_STATUS:", status)
            print("FUTURES_REMOTE_EXIT_CODE:", result.exit_code)
            if (status != "Success" or int(result.exit_code or 0) != 0
                    or "FUTURES_NEW_SERVER_INSTALL_COMPLETE=true" not in raw):
                print("FUTURES_REMOTE_LOG_TAIL_BEGIN")
                print(raw[-7000:])
                print("FUTURES_REMOTE_LOG_TAIL_END")
                return 6
            # Provision existing GitHub Actions secrets to the new server only
            # over HTTPS and never include values in Cloud Assistant commands/logs.
            binance_key=os.getenv("BINANCE_API_KEY","")
            binance_secret=os.getenv("BINANCE_API_SECRET","")
            panel_password=os.getenv("ZL_PANEL_PASSWORD","")
            if not binance_key or not binance_secret or not panel_password:
                print("FUTURES_BINANCE_CREDENTIAL_PROVISION_ERROR: required GitHub secrets unavailable")
                return 9
            import json
            import urllib.request
            auth=base64.b64encode(("zl:"+panel_password).encode()).decode()
            payload=json.dumps({"api_key":binance_key,"api_secret":binance_secret}).encode()
            req=urllib.request.Request(
                "https://prediction.47-237-135-203.sslip.io/perpetual/api/credentials",
                data=payload,method="POST",
                headers={"Authorization":"Basic "+auth,"Content-Type":"application/json",
                         "X-ZL-Credential-Setup":"v1","Cache-Control":"no-store"})
            try:
                with urllib.request.urlopen(req,timeout=30) as response:
                    configured=json.load(response)
            except Exception as exc:
                print("FUTURES_BINANCE_CREDENTIAL_PROVISION_ERROR:",type(exc).__name__)
                return 10
            print("FUTURES_BINANCE_ACCOUNT_VIEW="+str(configured.get("accountView")))
            print("FUTURES_BINANCE_WALLET_STATUS="+str(configured.get("walletStatus")))
            print("FUTURES_BINANCE_AUTH_BLOCKER="+str(configured.get("blocker")))
            if configured.get("ok") is not True or configured.get("authenticated") is not True:
                print("FUTURES_BINANCE_CREDENTIAL_AUTH_FAILED")
                return 11
            print("FUTURES_BINANCE_READONLY_CREDENTIALS_CONFIGURED=true")
            print("FUTURES_BINANCE_ACCOUNT_VIEW="+str(configured.get("accountView")))
            print("FUTURES_BINANCE_WALLET_STATUS="+str(configured.get("walletStatus")))
            return 0
        print("FUTURES_DEPLOY_ERROR: no confirmed Cloud Assistant result")
        return 7
    except Exception as exc:
        print("FUTURES_DEPLOY_API_ERROR_TYPE:", type(exc).__name__)
        print("FUTURES_DEPLOY_API_ERROR_CODE:", str(getattr(exc, "code", "unknown"))[:80])
        return 8


if __name__ == "__main__":
    sys.exit(main())
