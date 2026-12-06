#!/usr/bin/env python3
"""Install Binance read-only API credentials on the Haipai futures server.

Secrets are encrypted in-memory to a one-time RSA public key generated on the
target host. Only ciphertext is sent in the Alibaba Cloud Assistant command.
No credential values are printed or written to GitHub artifacts/logs.
"""
import base64
import os
import re
import shlex
import sys
import time

REGION = "ap-southeast-1"
INSTANCE = "bc690db99d43448ea0aed4b55547aafc"
EXPECTED_IP = "47.237.135.203"
BRANCH = "feature/haipai-btcusdc-futures-integration-20261206"


def decode_output(raw):
    raw = raw or ""
    try:
        decoded = base64.b64decode(raw, validate=True).decode("utf-8", "replace")
        if "ZL_SETUP_" in decoded or "BINANCE_" in decoded:
            return decoded
    except Exception:
        pass
    return raw


def run_remote(client, models, command, name, timeout=600):
    response = client.run_command(models.RunCommandRequest(
        region_id=REGION,
        instance_id=INSTANCE,
        name=name,
        type="RunShellScript",
        command_content=command,
        working_user="root",
        timeout=timeout,
    ))
    invoke_id = response.body.invoke_id
    if not invoke_id:
        raise RuntimeError("ALIYUN_INVOKE_ID_MISSING")
    for _ in range(150):
        time.sleep(3)
        result = client.describe_invocation_result(
            models.DescribeInvocationResultRequest(
                region_id=REGION, instance_id=INSTANCE, invoke_id=invoke_id
            )
        ).body.invocation_result
        if not result:
            continue
        status = str(result.invocation_status)
        if status in (
            "Success", "Failed", "Aborted", "ExecutionTimeout",
            "ExitCodeNonzero", "ClientNotRunning", "InstanceNotRunning",
            "CommandNotApplicable",
        ):
            output = decode_output(result.output)
            return status, int(result.exit_code or 0), output
    raise RuntimeError("ALIYUN_REMOTE_RESULT_UNCONFIRMED")


def main():
    api_key = os.getenv("BINANCE_API_KEY", "")
    api_secret = os.getenv("BINANCE_API_SECRET", "")
    ak = os.getenv("ALIBABA_CLOUD_ACCESS_KEY_ID", "")
    sk = os.getenv("ALIBABA_CLOUD_ACCESS_KEY_SECRET", "")
    if not api_key or not api_secret:
        print("BINANCE_GITHUB_SECRETS_MISSING")
        return 2
    if any(c in api_key + api_secret for c in "\r\n\x00"):
        print("BINANCE_CREDENTIAL_FORMAT_INVALID")
        return 3
    if not ak or not sk:
        print("ALIYUN_GITHUB_SECRETS_MISSING")
        return 4
    if os.getenv("GITHUB_REF_NAME") != BRANCH:
        print("UNEXPECTED_GITHUB_BRANCH")
        return 5

    try:
        from alibabacloud_swas_open20200601.client import Client
        from alibabacloud_swas_open20200601 import models
        from alibabacloud_tea_openapi import models as openapi
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding

        client = Client(openapi.Config(
            access_key_id=ak,
            access_key_secret=sk,
            endpoint="swas.ap-southeast-1.aliyuncs.com",
            region_id=REGION,
        ))

        listing = client.list_instances(
            models.ListInstancesRequest(region_id=REGION, page_number=1, page_size=100)
        ).body.to_map()
        matches = [
            item for item in (listing.get("Instances") or [])
            if item.get("InstanceId") == INSTANCE
            and item.get("PublicIpAddress") == EXPECTED_IP
            and item.get("Status") == "Running"
        ]
        if len(matches) != 1:
            print("BINANCE_TARGET_INSTANCE_NOT_UNIQUELY_RUNNING")
            return 6
        print("BINANCE_TARGET_INSTANCE_VERIFIED=true")

        # Create a one-time RSA key pair on the server. Private key never leaves it.
        prepare = r"""#!/bin/bash
set -Eeuo pipefail
D=$(mktemp -d /run/zl-binance-setup.XXXXXXXX)
chmod 700 "$D"
openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:3072 -out "$D/private.pem" >/dev/null 2>&1
chmod 600 "$D/private.pem"
openssl pkey -in "$D/private.pem" -pubout -out "$D/public.pem" >/dev/null 2>&1
printf 'ZL_SETUP_DIR=%s\n' "$D"
printf 'ZL_SETUP_PUB=%s\n' "$(base64 -w0 "$D/public.pem")"
"""
        status, code, output = run_remote(
            client, models, prepare, "haipai-binance-readonly-key-prepare"
        )
        if status != "Success" or code != 0:
            print("BINANCE_EPHEMERAL_KEY_PREPARATION_FAILED")
            return 7
        dir_match = re.search(r"^ZL_SETUP_DIR=(/run/zl-binance-setup\.[A-Za-z0-9]+)$", output, re.M)
        pub_match = re.search(r"^ZL_SETUP_PUB=([A-Za-z0-9+/=]+)$", output, re.M)
        if not dir_match or not pub_match:
            print("BINANCE_EPHEMERAL_PUBLIC_KEY_NOT_RETURNED")
            return 8
        setup_dir = dir_match.group(1)
        public_pem = base64.b64decode(pub_match.group(1))
        public_key = serialization.load_pem_public_key(public_pem)

        # Encrypt the two-line environment file in memory; only ciphertext is sent.
        payload = (
            f"BINANCE_API_KEY={api_key}\n"
            f"BINANCE_API_SECRET={api_secret}\n"
        ).encode("utf-8")
        encrypted = public_key.encrypt(
            payload,
            padding.OAEP(
                mgf=padding.MGF1(algorithm=hashes.SHA256()),
                algorithm=hashes.SHA256(),
                label=None,
            ),
        )
        cipher_b64 = base64.b64encode(encrypted).decode("ascii")

        # The Alibaba command contains ciphertext only, never either credential.
        finish = f"""#!/bin/bash
set -Eeuo pipefail
D={shlex.quote(setup_dir)}
trap 'rm -rf "$D"' EXIT
printf '%s' {shlex.quote(cipher_b64)} | base64 -d > "$D/secret.bin"
openssl pkeyutl -decrypt -inkey "$D/private.pem" -in "$D/secret.bin" \\
  -out "$D/credentials.env" -pkeyopt rsa_padding_mode:oaep \\
  -pkeyopt rsa_oaep_md:sha256 -pkeyopt rsa_mgf1_md:sha256
python3 - "$D/credentials.env" <<'PY'
import pathlib, sys
p=pathlib.Path(sys.argv[1])
lines=p.read_text().splitlines()
assert len(lines)==2
assert lines[0].startswith("BINANCE_API_KEY=") and len(lines[0].split("=",1)[1])>=16
assert lines[1].startswith("BINANCE_API_SECRET=") and len(lines[1].split("=",1)[1])>=16
assert all("\\r" not in x and "\\x00" not in x for x in lines)
PY
install -o root -g root -m 0600 "$D/credentials.env" /etc/zl-futures-bot-panel.env.new
mv -f /etc/zl-futures-bot-panel.env.new /etc/zl-futures-bot-panel.env
systemctl restart zl-futures-bot-paper.service
systemctl is-active --quiet zl-futures-bot-paper.service
for n in $(seq 1 30); do
  if curl -fsS --max-time 3 http://127.0.0.1:10000/status > "$D/status.json"; then
    if python3 - "$D/status.json" <<'PY'
import json,sys
s=json.load(open(sys.argv[1]))
assert s.get("mode")=="paper"
assert s.get("liveTradingEnabled") is False
p=s.get("preflight") or {{}}
if p.get("authenticated") is True:
    print("BINANCE_CREDENTIALS_PRESENT="+str(bool(p.get("credentialNamesPresent"))).lower())
    print("BINANCE_ACCOUNT_AUTHENTICATED=true")
    print("BINANCE_READONLY_ACCOUNT_PREFLIGHT=PASS")
    print("BINANCE_PAPER_MODE=true")
    print("BINANCE_LIVE_ORDERS_ENABLED=false")
    raise SystemExit(0)
PY
    then
      exit 0
    fi
  fi
  sleep 2
done
echo "BINANCE_ACCOUNT_AUTHENTICATED=false"
exit 19
"""
        status, code, output = run_remote(
            client, models, finish, "haipai-binance-readonly-credentials-install"
        )
        # Emit only an allow-listed set of status markers. Never print raw output.
        allowed = (
            "BINANCE_CREDENTIALS_PRESENT=",
            "BINANCE_ACCOUNT_AUTHENTICATED=",
            "BINANCE_READONLY_ACCOUNT_PREFLIGHT=",
            "BINANCE_PAPER_MODE=",
            "BINANCE_LIVE_ORDERS_ENABLED=",
        )
        for line in output.splitlines():
            if line.startswith(allowed):
                print(line)
        if status != "Success" or code != 0:
            print("BINANCE_READONLY_CONFIGURATION_FAILED")
            return 9
        if "BINANCE_ACCOUNT_AUTHENTICATED=true" not in output:
            print("BINANCE_ACCOUNT_AUTHENTICATION_NOT_CONFIRMED")
            return 10
        print("BINANCE_READONLY_CONFIGURATION_COMPLETE=true")
        return 0
    except Exception as exc:
        print("BINANCE_CONFIG_ERROR_TYPE=" + type(exc).__name__)
        print("BINANCE_CONFIG_ERROR_CODE=" + str(getattr(exc, "code", "unknown"))[:60])
        return 11


if __name__ == "__main__":
    sys.exit(main())
