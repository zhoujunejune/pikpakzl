"""Fail-closed recovery validation for one-way and hedge-mode USD-M positions.

A position is recoverable only when BOTH bot-owned exchange-hosted protective
orders match its symbol, direction and positionSide. Recovery never arms trading.
"""
import time

class ManualReviewRequired(RuntimeError):
    pass

def reconstruct_owned_position(positions, algos, allowed_symbols=("BTCUSDT","ETHUSDT","BTCUSDC")):
    active=[x for x in positions if abs(float(x.get("positionAmt",0)))>1e-10]
    owned=[x for x in algos if str(x.get("clientAlgoId","")).startswith(("ZLS_","ZLT_"))]
    if not active:
        if owned: raise ManualReviewRequired("Orphan bot algo orders on flat account")
        return None
    if len(active)!=1: raise ManualReviewRequired("Multiple open positions require manual review")
    p=active[0]; symbol=str(p.get("symbol",""))
    if symbol not in allowed_symbols: raise ManualReviewRequired("Position symbol not permitted")
    position_side=str(p.get("positionSide","BOTH"))
    if position_side not in ("BOTH","LONG","SHORT"): raise ManualReviewRequired("Unknown positionSide")
    amount=float(p.get("positionAmt",0))
    if amount==0: raise ManualReviewRequired("Position quantity missing")
    side="BUY" if (position_side=="LONG" or (position_side=="BOTH" and amount>0)) else "SELL"
    if position_side=="LONG" and amount<0 or position_side=="SHORT" and amount>0:
        raise ManualReviewRequired("Position amount conflicts with positionSide")
    entry=float(p.get("entryPrice",0))
    if entry<=0: raise ManualReviewRequired("Entry price missing")
    close_side="SELL" if side=="BUY" else "BUY"
    def selection(prefix,kind):
        found=[]
        for a in algos:
            if not str(a.get("clientAlgoId","")).startswith(prefix): continue
            if a.get("symbol")!=symbol or a.get("side")!=close_side:
                raise ManualReviewRequired("Unexpected protective order symbol/side")
            if str(a.get("positionSide","BOTH"))!=position_side:
                raise ManualReviewRequired("Protective order positionSide mismatch")
            if str(a.get("closePosition","")).lower()!="true":
                raise ManualReviewRequired("Protective order not close-all")
            if a.get("orderType",a.get("type"))!=kind:
                raise ManualReviewRequired("Protective order type mismatch")
            if str(a.get("algoStatus","NEW")) not in ("NEW","WORKING"):
                raise ManualReviewRequired("Protective order not live")
            found.append(a)
        if len(found)!=1: raise ManualReviewRequired("Missing or duplicate "+kind)
        return found[0]
    stop=selection("ZLS_","STOP_MARKET")
    target=selection("ZLT_","TAKE_PROFIT_MARKET")
    if len(owned)!=2: raise ManualReviewRequired("Unexpected additional bot protective orders")
    sl=float(stop["triggerPrice"]); tp=float(target["triggerPrice"])
    if side=="BUY" and not (sl<entry<tp): raise ManualReviewRequired("Invalid long protective triggers")
    if side=="SELL" and not (tp<entry<sl): raise ManualReviewRequired("Invalid short protective triggers")
    if not stop.get("algoId") or not target.get("algoId"): raise ManualReviewRequired("Missing algo IDs")
    return {"symbol":symbol,"side":side,"positionSide":position_side,
            "qty":abs(amount),"entry":entry,"stop":sl,"tp":tp,
            "algo_ids":[stop["algoId"],target["algoId"]],
            "at":int(time.time()),"paper":False,"recovered":True}
