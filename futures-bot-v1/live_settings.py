"""Durable per-entry live margin setting, independent of leverage and paper controls."""
import json
import math
import os
from pathlib import Path
from threading import RLock

PATH=Path(os.environ.get("LIVE_SIZING_FILE","/var/lib/zl-futures-bot/live-sizing.json"))
LOCK=RLock()

def validate(value):
    if not isinstance(value,dict) or set(value)!={"margin_usdc"}:
        raise ValueError("Invalid live sizing configuration")
    amount=value["margin_usdc"]
    if amount is not None and (isinstance(amount,bool) or not isinstance(amount,(int,float))
                               or not math.isfinite(float(amount)) or float(amount)<=0
                               or float(amount)>1_000_000_000):
        raise ValueError("每笔保证金必须是大于 0 的有效 USDC 金额")
    return {"margin_usdc":None if amount is None else float(amount)}

def read():
    with LOCK:
        if not PATH.exists():
            return {"margin_usdc":None}
        return validate(json.loads(PATH.read_text(encoding="utf-8")))

def save_margin(payload):
    if not isinstance(payload,dict) or set(payload)!={"margin_usdc"}:
        raise ValueError("只允许设置每笔保证金金额")
    value=validate({"margin_usdc":payload["margin_usdc"]})
    with LOCK:
        PATH.parent.mkdir(parents=True,exist_ok=True)
        tmp=PATH.with_name(PATH.name+".tmp")
        with tmp.open("w",encoding="utf-8") as f:
            json.dump(value,f,separators=(",",":"))
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp,0o600)
        os.replace(tmp,PATH)
        return value
