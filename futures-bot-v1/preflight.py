"""Read-only Binance USD-M permission and live-readiness preflight.

NO real orders are submitted. Optional /order/test is a documented test endpoint
that does not reach the matching engine. No key values or private account data
are logged.
"""
import json
import os
import sys
from bot import API, SYMBOLS, seconds_until_binance_retry, BINANCE_RETRY_NOT_BEFORE_UTC
from wallet_view import parse_futures_wallet
from storage_cert import certify
from recovery import reconstruct_owned_position, ManualReviewRequired

def recovery_self_test():
    # Exercise the same fail-closed recovery validator against known-safe fixtures.
    p={"symbol":"BTCUSDC","positionSide":"LONG","positionAmt":"0.01","entryPrice":"100"}
    algos=[
        {"symbol":"BTCUSDC","side":"SELL","positionSide":"LONG","closePosition":"true",
         "orderType":"STOP_MARKET","triggerPrice":"95","algoId":11,
         "clientAlgoId":"ZLS_preflight","algoStatus":"NEW"},
        {"symbol":"BTCUSDC","side":"SELL","positionSide":"LONG","closePosition":"true",
         "orderType":"TAKE_PROFIT_MARKET","triggerPrice":"110","algoId":12,
         "clientAlgoId":"ZLT_preflight","algoStatus":"NEW"}]
    restored=reconstruct_owned_position([p],algos,("BTCUSDC",))
    if restored.get("positionSide")!="LONG" or restored.get("algo_ids")!=[11,12]:
        raise RuntimeError("valid hedge recovery fixture did not restore")
    bad=[dict(x) for x in algos]
    bad[0]["positionSide"]="BOTH"
    try:
        reconstruct_owned_position([p],bad,("BTCUSDC",))
    except ManualReviewRequired:
        return {"ok":True,"validHedgeRecovery":True,"mismatchRejected":True}
    raise RuntimeError("recovery accepted mismatched protective order")

def assess(api=None, allow_trade_test=False):
    remaining=seconds_until_binance_retry()
    result={
        "kind":"binance_usdm_preflight_v2",
        "outboundAllowed":remaining==0,
        "retryNotBefore":BINANCE_RETRY_NOT_BEFORE_UTC or None,
        "retryRemainingSeconds":remaining,
        "keyPresent":bool(os.getenv("BINANCE_API_KEY")),
        "secretPresent":bool(os.getenv("BINANCE_API_SECRET")),
        "authenticated":False,"tradePermissionTested":False,
        "accountPositionCount":None,"protectiveOrderCount":None,
        "durableStorageCertified":False,"recoverySelfTestPassed":False,
        "canEnableRealTrading":False,
    }
    if remaining>0:
        result["blocker"]="exchange_cooldown"
        return result
    if not (result["keyPresent"] and result["secretPresent"]):
        result["blocker"]="futures_credentials_not_present_on_this_service"
        return result
    try:
        storage=certify(os.getenv("LIVE_STATE_FILE","/var/lib/zl-futures-bot/btcusdc-live-state.json").rsplit("/",1)[0])
        result["durableStorageCertified"]=True
        result["storageFilesystem"]=storage["filesystem"]
        result["recovery"]=recovery_self_test()
        result["recoverySelfTestPassed"]=True
        client=api or API()
        client.server_time()
        balances=client.call("GET","/fapi/v3/balance",signed=True)
        result["wallet"]=parse_futures_wallet(balances)
        positions=client.positions()
        hedge=client.call("GET","/fapi/v1/positionSide/dual",signed=True)
        result["authenticated"]=True
        result["accountPositionCount"]=len(positions)
        result["hedgeMode"]=str(hedge.get("dualSidePosition","")).lower()=="true"
        result["registeredPositionSlots"]=[
            {"symbol":p.get("symbol"),"positionSide":p.get("positionSide","BOTH"),
             "positionAmt":str(p.get("positionAmt","0"))}
            for p in positions if p.get("symbol") in SYMBOLS and abs(float(p.get("positionAmt",0) or 0))>1e-10
        ]
        # Existing positions and owner-managed algo orders are accounted for as occupied slots,
        # not treated as a live-trading preflight failure.
        orders=[]
        for symbol in SYMBOLS:
            orders.extend(client.algo_open(symbol))
        result["protectiveOrderCount"]=len(orders)
        if not result["hedgeMode"]:
            result["blocker"]="hedge_mode_required"
            return result
        if allow_trade_test:
            test_order={"symbol":"BTCUSDC","side":"BUY","type":"MARKET","quantity":"0.002"}
            if result["hedgeMode"]:
                test_order["positionSide"]="LONG"
            client.call("POST","/fapi/v1/order/test",test_order,signed=True)
            result["tradePermissionTested"]=True
        if not result["tradePermissionTested"]:
            result["blocker"]="trade_permission_test_not_run"
            return result
        result["canEnableRealTrading"]=True
        result["blocker"]="ready_for_explicit_owner_confirmation"
    except Exception as e:
        msg=str(e)
        if "HTTP 418" in msg or "HTTP 429" in msg or "HTTP 451" in msg:
            result["blocker"]="exchange_access_denied"
            result["httpError"]=next((x for x in (418,429,451) if f"HTTP {x}" in msg),None)
        elif not result["durableStorageCertified"]:
            result["blocker"]="durable_storage_not_certified"
            result["errorClass"]=type(e).__name__
        elif not result["recoverySelfTestPassed"]:
            result["blocker"]="live_recovery_self_test_failed"
            result["errorClass"]=type(e).__name__
        else:
            result["blocker"]="authenticated_preflight_failed"
            result["errorClass"]=type(e).__name__
    return result

if __name__=="__main__":
    print(json.dumps(assess(allow_trade_test="--test-order" in sys.argv)))
