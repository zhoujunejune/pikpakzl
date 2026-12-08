"""Restart-safe staged profit management for Binance USD-M conditional algo orders."""
from decimal import Decimal, ROUND_DOWN
import re
import time
import uuid

def _error_code(exc):
    m=re.search(r'"code"\s*:\s*(-?\d+)',str(exc))
    return int(m.group(1)) if m else None

def _floor_qty(value, step):
    step=Decimal(str(step))
    if step<=0: raise ValueError("Invalid exchange quantity step")
    units=(Decimal(str(value))/step).to_integral_value(rounding=ROUND_DOWN)
    return format(units*step,"f")

def build_plan(side, entry, stop, quantity, info, taker_fee, slippage):
    """Build 50/30/20 quantities and 0.6R/1.0R targets from confirmed fill."""
    if side not in ("BUY","SELL") or entry<=0 or quantity<=0: raise ValueError("Invalid profit-plan entry")
    risk=abs(float(entry)-float(stop))
    if risk<=0: raise ValueError("Profit-plan risk distance is zero")
    filters={x["filterType"]:x for x in info["filters"]}
    lot=filters.get("MARKET_LOT_SIZE") or filters["LOT_SIZE"]
    nf=filters.get("MIN_NOTIONAL",{})
    q1=_floor_qty(Decimal(str(quantity))*Decimal("0.50"),lot["stepSize"])
    q2=_floor_qty(Decimal(str(quantity))*Decimal("0.30"),lot["stepSize"])
    runner=Decimal(str(quantity))-Decimal(q1)-Decimal(q2)
    minq=Decimal(str(lot["minQty"]))
    minn=Decimal(str(nf.get("notional",nf.get("minNotional",0)) or 0))
    split_valid=(Decimal(q1)>=minq and Decimal(q2)>=minq and runner>=minq
                 and all(q*Decimal(str(entry))>=minn for q in (Decimal(q1),Decimal(q2),runner)))
    import bot
    direction=1.0 if side=="BUY" else -1.0
    tp1=bot.price_tick(float(entry)+direction*0.6*risk,info)
    tp2=bot.price_tick(float(entry)+direction*1.0*risk,info)
    token=uuid.uuid4().hex[:20]
    fee_buffer=max(0.0,2.0*(float(taker_fee)+float(slippage)))
    if not split_valid:
        # Small positions cannot support three exchange-valid child orders.
        # Consolidate into one full-size TP at 1R; never submit dust exits.
        full_qty=Decimal(str(quantity))
        if full_qty<minq or full_qty*Decimal(str(entry))<minn:
            raise ValueError("Full position is below exchange minimum quantity/notional")
        return {"version":"BTCUSDC_STAGED_TP_V1","mode":"SINGLE_EXIT_MIN_NOTIONAL_FALLBACK",
            "initialQty":str(quantity),"initialRisk":risk,"feeBufferRate":fee_buffer,
            "activeStopAlgoId":None,"breakevenApplied":True,"trailingEnabled":False,
            "lastTrailCandleClose":0,"stopRollover":None,
            "tp1":{"quantity":format(full_qty,"f"),"fraction":1.0,"triggerPrice":tp2,
                   "clientAlgoId":"ZLTP1_"+token,"algoId":None,"filled":False},
            "tp2":{"quantity":"0","fraction":0.0,"triggerPrice":tp2,
                   "clientAlgoId":"ZLTP2_"+token,"algoId":None,"filled":True,"disabled":True},
            "runnerQty":"0"}
    return {"version":"BTCUSDC_STAGED_TP_V1","mode":"THREE_STAGE_50_30_20",
        "initialQty":str(quantity),"initialRisk":risk,
        "feeBufferRate":fee_buffer,
        "activeStopAlgoId":None,"breakevenApplied":False,"trailingEnabled":False,
        "lastTrailCandleClose":0,"stopRollover":None,
        "tp1":{"quantity":q1,"fraction":0.50,"triggerPrice":tp1,"clientAlgoId":"ZLTP1_"+token,"algoId":None,"filled":False},
        "tp2":{"quantity":q2,"fraction":0.30,"triggerPrice":tp2,"clientAlgoId":"ZLTP2_"+token,"algoId":None,"filled":False},
        "runnerQty":format(runner,"f")}

def _query_algo(api,symbol,algo_id=None,client_id=None):
    p={"symbol":symbol}
    if algo_id is not None:p["algoId"]=algo_id
    elif client_id:p["clientAlgoId"]=client_id
    else:raise ValueError("Algo query requires an ID")
    return api.call("GET","/fapi/v1/algoOrder",p,signed=True)

def _ensure_algo(api,symbol,params):
    """Query persistent clientAlgoId before submit and after uncertain responses."""
    cid=params["clientAlgoId"]
    try:return _query_algo(api,symbol,client_id=cid)
    except Exception as exc:
        if _error_code(exc)!=-2013:raise
    try:
        result=api.call("POST","/fapi/v1/algoOrder",params,signed=True)
        if not result.get("algoId"):raise RuntimeError("Binance Algo response has no algoId")
        return result
    except Exception as submit_exc:
        try:
            found=_query_algo(api,symbol,client_id=cid)
            if found and found.get("algoId"):return found
        except Exception:pass
        raise RuntimeError("Algo submit outcome is uncertain; no duplicate retry permitted") from submit_exc

def install_targets(api,state,trade,hedge,persist_fn):
    """Install partial TP algos while the exchange full-position STOP remains."""
    close_side="SELL" if trade["side"]=="BUY" else "BUY"
    for name in ("tp1","tp2"):
        stage=trade["profit_plan"][name]
        if stage.get("disabled") or Decimal(str(stage.get("quantity",0)))<=0:
            continue
        params={"algoType":"CONDITIONAL","symbol":trade["symbol"],"side":close_side,
            "type":"TAKE_PROFIT_MARKET","quantity":stage["quantity"],
            "triggerPrice":stage["triggerPrice"],"workingType":"MARK_PRICE",
            "clientAlgoId":stage["clientAlgoId"]}
        if hedge:params["positionSide"]=trade["positionSide"]
        else:params["reduceOnly"]="true"
        result=_ensure_algo(api,trade["symbol"],params)
        if not result.get("algoId") or str(result.get("algoStatus","NEW")).upper() not in ("NEW","TRIGGERED","FINISHED"):
            raise RuntimeError("Staged TP order could not be reconciled")
        stage["algoId"]=result["algoId"]
        idx=1 if name=="tp1" else 2
        while len(trade["algo_ids"])<=idx:trade["algo_ids"].append(None)
        trade["algo_ids"][idx]=result["algoId"]
        persist_fn(state)
    trade["tp"]=float(trade["profit_plan"]["tp2"]["triggerPrice"])
    persist_fn(state)

def _stage_filled(api,trade,stage):
    algo=_query_algo(api,trade["symbol"],algo_id=stage.get("algoId"),
        client_id=stage.get("clientAlgoId") if not stage.get("algoId") else None)
    status=str(algo.get("algoStatus","")).upper()
    if status=="NEW":return False
    if status in ("CANCELED","CANCELLED","EXPIRED","REJECTED"):
        raise RuntimeError("Staged take-profit algo became "+status)
    actual_id=algo.get("actualOrderId")
    if not actual_id:return False
    actual=api.call("GET","/fapi/v1/order",{"symbol":trade["symbol"],"orderId":actual_id},signed=True)
    actual_status=str(actual.get("status","")).upper()
    executed=Decimal(str(actual.get("executedQty") or 0))
    expected=Decimal(str(stage["quantity"]))
    tol=max(Decimal("0.00000001"),expected*Decimal("0.000001"))
    if actual_status=="FILLED" and executed+tol>=expected:return True
    if actual_status=="PARTIALLY_FILLED" or (executed>0 and actual_status!="FILLED"):
        raise RuntimeError("Staged TP has a partial/uncertain execution; manual review required")
    if actual_status in ("CANCELED","EXPIRED","REJECTED"):
        raise RuntimeError("Triggered staged TP did not fully execute")
    return False

def _finish_stop_rollover(api,state,trade,hedge,persist_fn):
    plan=trade["profit_plan"]; r=plan.get("stopRollover")
    if not r:return
    p={"algoType":"CONDITIONAL","symbol":trade["symbol"],
       "side":"SELL" if trade["side"]=="BUY" else "BUY","type":"STOP_MARKET",
       "triggerPrice":r["triggerPrice"],"closePosition":"true","workingType":"MARK_PRICE",
       "clientAlgoId":r["clientAlgoId"]}
    if hedge:p["positionSide"]=trade["positionSide"]
    result=_ensure_algo(api,trade["symbol"],p)
    new_id=result.get("algoId")
    if not new_id or str(result.get("algoStatus","NEW")).upper()!="NEW":
        raise RuntimeError("Replacement protective STOP is not confirmed NEW")
    open_ids={str(x.get("algoId")) for x in api.algo_open(trade["symbol"])}
    if str(new_id) not in open_ids:raise RuntimeError("Replacement STOP absent from open Algo orders")
    old_id=r.get("oldAlgoId")
    plan["activeStopAlgoId"]=new_id
    if trade.get("algo_ids"):trade["algo_ids"][0]=new_id
    else:trade["algo_ids"]=[new_id]
    trade["stop"]=float(r["triggerPrice"]);r["newAlgoId"]=new_id
    persist_fn(state)
    if old_id and str(old_id) in open_ids:
        api.call("DELETE","/fapi/v1/algoOrder",{"symbol":trade["symbol"],"algoId":old_id},signed=True)
    remain={str(x.get("algoId")) for x in api.algo_open(trade["symbol"])}
    if old_id and str(old_id) in remain:raise RuntimeError("Old protective STOP remains after replacement")
    plan["stopRollover"]=None
    persist_fn(state)

def _replace_stop(api,state,trade,info,hedge,new_stop,persist_fn):
    plan=trade["profit_plan"]
    _finish_stop_rollover(api,state,trade,hedge,persist_fn)
    tick=float(next(x["tickSize"] for x in info["filters"] if x["filterType"]=="PRICE_FILTER"))
    if abs(float(new_stop)-float(trade["stop"]))<tick*0.5:return False
    import bot
    trigger=bot.price_tick(float(new_stop),info)
    plan["stopRollover"]={"oldAlgoId":plan.get("activeStopAlgoId"),
        "clientAlgoId":"ZLSTP_"+uuid.uuid4().hex[:20],"triggerPrice":trigger,"newAlgoId":None}
    persist_fn(state)
    _finish_stop_rollover(api,state,trade,hedge,persist_fn)
    bot.log("futures_profit_stop_replaced",symbol=trade["symbol"],
        activeStopAlgoId=plan.get("activeStopAlgoId"),triggerPrice=trigger)
    return True

def structure_trailing_stop(side,entry,current_stop,candles,fee_buffer_rate,atr_value):
    """Return a monotonic stop candidate from five completed 1m candles."""
    if len(candles)<5 or atr_value<=0:return None
    rows=candles[-5:]
    if side=="BUY":
        structure=min(float(x[3]) for x in rows)-float(atr_value)*0.12
        candidate=max(float(entry)*(1.0+float(fee_buffer_rate)),structure)
        return candidate if candidate>float(current_stop) else None
    structure=max(float(x[2]) for x in rows)+float(atr_value)*0.12
    candidate=min(float(entry)*(1.0-float(fee_buffer_rate)),structure)
    return candidate if candidate<float(current_stop) else None

def manage_profit(api,state,trade,position,hedge,info,persist_fn):
    """Reconcile TP fills, move stop to fee-buffered BE, then trail remaining 20%."""
    plan=trade.get("profit_plan")
    if not plan or plan.get("version")!="BTCUSDC_STAGED_TP_V1":return
    _finish_stop_rollover(api,state,trade,hedge,persist_fn)
    current=Decimal(str(abs(float(position.get("positionAmt",0)))))
    initial=Decimal(str(plan["initialQty"]))
    for name in ("tp1","tp2"):
        stage=plan[name]
        if stage.get("filled"):continue
        if name=="tp2" and not plan["tp1"].get("filled"):continue
        if _stage_filled(api,trade,stage):
            filled_before=sum(Decimal(str(plan[k]["quantity"])) for k in ("tp1","tp2") if plan[k].get("filled"))
            expected_remaining=initial-filled_before-Decimal(str(stage["quantity"]))
            tol=max(Decimal("0.00000001"),initial*Decimal("0.000001"))
            if current>expected_remaining+tol:
                raise RuntimeError(name.upper()+" fill confirmed but exchange position quantity did not reduce")
            stage["filled"]=True;stage["filledAt"]=int(time.time());persist_fn(state)
    if plan["tp1"].get("filled") and not plan.get("breakevenApplied"):
        rate=float(plan["feeBufferRate"]);entry=float(trade["entry"])
        stop=entry*(1.0+rate if trade["side"]=="BUY" else 1.0-rate)
        _replace_stop(api,state,trade,info,hedge,stop,persist_fn)
        plan["breakevenApplied"]=True;persist_fn(state)
        import bot
        bot.log("futures_profit_breakeven_armed",symbol=trade["symbol"],stop=trade["stop"],bufferRate=rate)
    if plan["tp2"].get("filled"):plan["trailingEnabled"]=True
    if not plan.get("trailingEnabled"):return
    import bot
    candles=api.candles(trade["symbol"],"1m",100);now=int(time.time()*1000)
    closed=[x for x in candles if int(x[6])<now]
    if len(closed)<15:return
    candle_close=int(closed[-1][6])
    if candle_close<=int(plan.get("lastTrailCandleClose",0)):return
    atr=bot.atr(closed,14);mark=float(api.mark(trade["symbol"]))
    candidate=structure_trailing_stop(trade["side"],float(trade["entry"]),float(trade["stop"]),
        closed[-5:],float(plan["feeBufferRate"]),atr)
    plan["lastTrailCandleClose"]=candle_close;persist_fn(state)
    if candidate is None:return
    if trade["side"]=="BUY" and candidate>=mark:return
    if trade["side"]=="SELL" and candidate<=mark:return
    _replace_stop(api,state,trade,info,hedge,candidate,persist_fn)
