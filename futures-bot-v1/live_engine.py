"""BTCUSDC real-order engine using BTCUSDC_USER_STRATEGY_V1.
Real orders remain disabled unless the owner switch is explicitly enabled.
Never adopts foreign positions, retries uncertain entries, or fabricates fills.
"""
import datetime as dt
from zoneinfo import ZoneInfo
import json
import math
import os
import pathlib
import re
import tempfile
import time
import traceback
import uuid

import bot
import live_control
import live_settings
from controls import read_control
from position_view import view as position_view


SYMBOLS=("BTCUSDC",)
# Owner-requested entry-only mode: the bot opens positions but never installs or manages exits.
# New bot entries use one structural TP only; existing manual positions remain untouched.
MANUAL_EXIT_MODE=True
TP_ONLY_MODE=True
from mtf_strategy import (signals as user_strategy_signals, signal as user_strategy, diagnose as strategy_diagnose,
                          STRATEGY_VERSION, max_entry_deviation)
STATE_FILE=pathlib.Path(os.getenv("LIVE_STATE_FILE","/var/lib/zl-futures-bot/btcusdc-live-state.json"))
MARKET_STREAM=None
HEDGE_MODE=False

def market_stream_status():
    return MARKET_STREAM.snapshot() if MARKET_STREAM else {"provider":"Binance USD-M WebSocket","connected":False,"fresh":False,"reason":"not_started"}

def blank():
    return {"halt":False,"pending":None,"live_positions":{},"last_signals":{},"last_scan":{},
            "day":None,"daily_stop_losses":0,"halt_reason":None,"history":[]}

def position_key(symbol, position_side):
    """One owned slot per symbol and hedge direction."""
    return str(symbol)+":"+str(position_side or "BOTH")

def load():
    if not STATE_FILE.exists():
        return blank()
    s=json.loads(STATE_FILE.read_text(encoding="utf-8"))
    if not isinstance(s,dict) or not isinstance(s.get("live_positions"),dict) or not isinstance(s.get("last_signals"),dict):
        raise RuntimeError("Live ledger schema mismatch; orders disabled")
    # Migrate the legacy symbol-only slot without discarding an existing trade.
    migrated={}
    for key,trade in s["live_positions"].items():
        if not isinstance(trade,dict) or not trade.get("symbol"):
            raise RuntimeError("Live position record invalid; orders disabled")
        side=trade.get("positionSide") or "BOTH"
        slot=position_key(trade["symbol"],side)
        if slot in migrated:
            raise RuntimeError("Duplicate live position direction in ledger; orders disabled")
        migrated[slot]=trade
    s["live_positions"]=migrated
    return s

def persist(state):
    STATE_FILE.parent.mkdir(parents=True,exist_ok=True)
    fd,name=tempfile.mkstemp(prefix=".live-state-",dir=str(STATE_FILE.parent))
    try:
        with os.fdopen(fd,"w",encoding="utf-8") as f:
            json.dump(state,f,ensure_ascii=False)
            f.flush();os.fsync(f.fileno())
        os.chmod(name,0o600);os.replace(name,STATE_FILE)
    finally:
        try:os.unlink(name)
        except FileNotFoundError:pass

def position_side(side,hedge):
    return ("LONG" if side=="BUY" else "SHORT") if hedge else "BOTH"

def adopt_exchange_positions(exchange_positions,state,hedge):
    """Register existing owner positions as occupied direction slots; never manage their exits."""
    adopted=[]
    for p in exchange_positions:
        if p.get("symbol") not in SYMBOLS:
            continue
        amount=float(p.get("positionAmt",0) or 0)
        if abs(amount)<=1e-10:
            continue
        side=str(p.get("positionSide","BOTH"))
        if hedge and side not in ("LONG","SHORT"):
            raise RuntimeError("Hedge-mode position has invalid positionSide; refusing entry")
        if not hedge:
            side="BOTH"
        direction=("BUY" if (side=="LONG" or (side=="BOTH" and amount>0)) else "SELL")
        slot=position_key(p["symbol"],side)
        if slot in state["live_positions"]:
            continue
        trade={"symbol":p["symbol"],"side":direction,"positionSide":side,
               "qty":abs(amount),"entry":float(p.get("entryPrice",0) or 0),
               "at":int(time.time()),"paper":False,"external":True,
               "exit_mode":"MANUAL","algo_ids":[]}
        state["live_positions"][slot]=trade
        adopted.append({"symbol":p["symbol"],"positionSide":side,"qty":abs(amount)})
    if adopted:
        persist(state)
        bot.log("futures_external_positions_registered",positions=adopted)
    return adopted


def matching_position(exchange_positions,trade):
    return next((p for p in exchange_positions
        if p.get("symbol")==trade["symbol"] and
           p.get("positionSide","BOTH")==trade.get("positionSide","BOTH")
        and abs(float(p.get("positionAmt",0)))>0),None)

def should_latch_daily_loss_lock(is_stop_loss,daily_stop_losses):
    """Entry-only mode has no automated stop-loss counter lock."""
    if MANUAL_EXIT_MODE:
        return False
    return bool(is_stop_loss) and int(daily_stop_losses)>=10


def recover_stale_manual_exit_lock(state, api=None, exchange_positions=None, hedge=False):
    """Clear only known stale locks after verifying every live position is protected.

    Existing exchange positions and orders are read-only here. A TP-placement
    failure lock is recoverable only when each nonzero BTCUSDC position has
    exactly one matching, correctly directed open TAKE_PROFIT_MARKET order.
    """
    reason=str(state.get("halt_reason") or "")
    stale=(reason.startswith("Live cycle failure: RuntimeError")
           or reason.startswith("Staged profit management failed: RuntimeError"))
    tp_failure=reason.startswith("TP-only placement failed:")
    if not (MANUAL_EXIT_MODE and state.get("halt") and not state.get("pending")
            and (stale or tp_failure)):
        return False
    if tp_failure:
        if api is None or exchange_positions is None:
            return False
        for position in exchange_positions:
            if position.get("symbol")!="BTCUSDC":
                continue
            amount=float(position.get("positionAmt") or 0)
            if amount==0:
                continue
            pos_side=str(position.get("positionSide") or ("LONG" if amount>0 else "SHORT"))
            side="BUY" if pos_side=="LONG" or (pos_side=="BOTH" and amount>0) else "SELL"
            entry=float(position.get("entryPrice") or 0)
            if entry<=0:
                return False
            try:
                matches=_matching_open_take_profit(api,{
                    "symbol":"BTCUSDC","side":side,
                    "positionSide":pos_side if hedge else "BOTH"})
            except Exception as exc:
                bot.log("stale_tp_lock_recovery_exchange_check_failed",
                        symbol="BTCUSDC",errorClass=type(exc).__name__)
                return False
            if len(matches)!=1:
                return False
            trigger=float(matches[0].get("triggerPrice") or 0)
            if trigger<=0 or (side=="BUY" and trigger<=entry) or (side=="SELL" and trigger>=entry):
                return False
    previous=reason
    preserved_slots=sorted(state.get("live_positions",{}).keys())
    state["halt"]=False
    state["halt_reason"]=None
    audit=list(state.get("halt_recovery_audit") or [])
    audit.append({
        "at":dt.datetime.now(dt.timezone.utc).isoformat(),
        "action":"clear_stale_manual_exit_runtime_lock",
        "previousReason":previous,
        "preservedPositionSlots":preserved_slots,
        "pendingOrder":False,
        "exchangeOrdersUntouched":True,
        "allLivePositionsHaveMatchingTakeProfit":True if tp_failure else None,
        "liveTradingSwitchRemainsOff":True,
    })
    state["halt_recovery_audit"]=audit[-20:]
    persist(state)
    live_control.save_enabled(False)
    bot.log("stale_manual_exit_runtime_lock_cleared",
            previousReason=previous,preservedPositionSlots=preserved_slots,
            liveTradingSwitch=False)
    return True


def halt(state,reason):
    state["halt"]=True
    state["halt_reason"]=str(reason)[:180]
    persist(state)
    live_control.save_enabled(False)
    bot.log("futures_live_halted",reason=state["halt_reason"])

def flatten(api,exchange_position,hedge):
    sym=exchange_position["symbol"]
    amt=abs(float(exchange_position["positionAmt"]))
    if not amt:return
    side="SELL" if (float(exchange_position["positionAmt"])>0 or exchange_position.get("positionSide")=="LONG") else "BUY"
    params={"symbol":sym,"side":side,"type":"MARKET","quantity":str(amt),
            "newClientOrderId":"ZLE_"+uuid.uuid4().hex[:22]}
    if hedge:params["positionSide"]=exchange_position["positionSide"]
    else:params["reduceOnly"]="true"
    api.call("POST","/fapi/v1/order",params,signed=True)
    bot.log("futures_emergency_close_sent",symbol=sym)

def minimum_net_profit_target(side, entry, quantity, fee_rate=None, slippage_rate=None,
                               minimum_net_profit=0.5):
    """Price needed for estimated net PnL >= minimum_net_profit USDC.

    Fees and slippage are modeled on both entry and exit notionals. This is an
    estimate; actual fills and the account's fee tier remain authoritative.
    """
    entry=float(entry); quantity=float(quantity)
    fee_rate=bot.TAKER_FEE if fee_rate is None else float(fee_rate)
    slippage_rate=bot.PAPER_SLIPPAGE if slippage_rate is None else float(slippage_rate)
    minimum_net_profit=float(minimum_net_profit)
    cost=fee_rate+slippage_rate
    if entry<=0 or quantity<=0 or minimum_net_profit<=0 or cost<0 or cost>=1:
        raise ValueError("Invalid net-profit target inputs")
    if side=="BUY":
        target=(minimum_net_profit/quantity+entry*(1+cost))/(1-cost)
        if target<=entry: raise ValueError("Long net-profit target is not above entry")
    elif side=="SELL":
        target=(entry*(1-cost)-minimum_net_profit/quantity)/(1+cost)
        if target<=0 or target>=entry: raise ValueError("Short net-profit target is not below entry")
    else:
        raise ValueError("Invalid position side")
    return target


def estimated_net_profit(side, entry, target, quantity, fee_rate=None, slippage_rate=None):
    entry=float(entry); target=float(target); quantity=float(quantity)
    fee_rate=bot.TAKER_FEE if fee_rate is None else float(fee_rate)
    slippage_rate=bot.PAPER_SLIPPAGE if slippage_rate is None else float(slippage_rate)
    direction=1.0 if side=="BUY" else -1.0
    gross=(target-entry)*quantity*direction
    costs=(entry+target)*quantity*(fee_rate+slippage_rate)
    return gross-costs


def _tp_round_to_profit(side,target,info):
    from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
    filters={x["filterType"]:x for x in info.get("filters",[])}
    if "PRICE_FILTER" not in filters:
        return bot.price_tick(target,info)
    tick=Decimal(str(filters["PRICE_FILTER"]["tickSize"]))
    value=Decimal(str(target))
    rounding=ROUND_CEILING if side=="BUY" else ROUND_FLOOR
    rounded=(value/tick).to_integral_value(rounding=rounding)*tick
    return format(rounded,"f")


def _matching_open_take_profit(api,trade):
    expected_side="SELL" if trade["side"]=="BUY" else "BUY"
    expected_position=trade.get("positionSide","BOTH")
    matches=[]
    for order in api.algo_open(trade["symbol"]):
        order_type=str(order.get("orderType") or order.get("type") or "").upper()
        close_position=str(order.get("closePosition",False)).lower()=="true"
        if (order.get("symbol")==trade["symbol"]
                and order.get("side")==expected_side
                and str(order.get("positionSide","BOTH"))==str(expected_position)
                and order_type=="TAKE_PROFIT_MARKET"
                and close_position
                and str(order.get("algoStatus","NEW")).upper() in ("NEW","WORKING")):
            matches.append(order)
    return matches


def install_tp_only(api,trade,info,hedge):
    target=float(trade["tp"]); entry=float(trade["entry"])
    if target<=0 or (trade["side"]=="BUY" and target<=entry) or (trade["side"]=="SELL" and target>=entry):
        raise RuntimeError("TP target invalid relative to fill")
    params={"algoType":"CONDITIONAL","symbol":trade["symbol"],
        "side":"SELL" if trade["side"]=="BUY" else "BUY","type":"TAKE_PROFIT_MARKET",
        "triggerPrice":_tp_round_to_profit(trade["side"],target,info),"closePosition":"true","workingType":"MARK_PRICE",
        "clientAlgoId":"ZLTP_"+uuid.uuid4().hex[:22]}
    rounded_target=float(params["triggerPrice"])
    trade["tp"]=rounded_target
    trade["estimatedNetProfitAtTP"]=estimated_net_profit(trade["side"],entry,rounded_target,trade["qty"])
    if hedge:params["positionSide"]=trade["positionSide"]
    try:
        result=api.call("POST","/fapi/v1/algoOrder",params,signed=True)
        aid=result.get("algoId")
        if not aid:raise RuntimeError("TP-only response has no algoId")
    except Exception as exc:
        if _binance_error_code(exc)!=-4130:
            raise
        matches=_matching_open_take_profit(api,trade)
        if not matches:
            raise
        if len(matches)>1:
            raise RuntimeError("Multiple matching exchange take-profit orders; manual review required") from exc
        existing=matches[0]
        aid=existing.get("algoId")
        existing_target=float(existing.get("triggerPrice") or 0)
        if not aid or existing_target<=0:
            raise RuntimeError("Existing take-profit order cannot be safely identified") from exc
        # Reuse the already-open same-side TP; never cancel or replace exchange orders.
        trade["tp"]=existing_target
        trade["estimatedNetProfitAtTP"]=estimated_net_profit(
            trade["side"],entry,existing_target,trade["qty"])
        trade["minimumNetProfitMet"]=trade["estimatedNetProfitAtTP"]>=0.5
        trade["tp_reused_existing"]=True
        trade["tp_existing_client_algo_id"]=existing.get("clientAlgoId")
        bot.log("futures_tp_only_reused_existing_after_minus_4130",
                symbol=trade["symbol"],positionSide=trade.get("positionSide","BOTH"),
                algoId=aid,triggerPrice=existing_target,
                estimatedNetProfit=trade["estimatedNetProfitAtTP"],
                minimumNetProfitMet=trade["minimumNetProfitMet"])
    trade["algo_ids"]=[aid];trade["tp_algo_id"]=aid;trade["exit_mode"]="TP_ONLY"
    return aid


def reconcile(api,state,hedge,exchange_positions=None):
    actual=api.positions() if exchange_positions is None else exchange_positions
    owned=state["live_positions"]
    for slot,trade in list(owned.items()):
        sym=trade["symbol"]
        p=matching_position(actual,trade)
        open_algos=api.algo_open(sym)
        current_ids={str(x.get("algoId")) for x in open_algos}
        if not p:
            # Cancel only THIS bot's surviving stop/TP orders, not others.
            for aid in trade.get("algo_ids",[]):
                if str(aid) in current_ids:
                    api.call("DELETE","/fapi/v1/algoOrder",
                             {"symbol":sym,"algoId":aid},signed=True)
            if MANUAL_EXIT_MODE:
                # No automated exit accounting is required for owner-managed closes.
                net=0.0
            else:
                rows=api.call("GET","/fapi/v1/income",{
                    "symbol":sym,"startTime":max(0,int(trade.get("opened_at_ms",trade["at"]*1000))),
                    "endTime":int(time.time()*1000),"limit":1000},signed=True)
                net=sum(float(x.get("income",0)) for x in rows
                        if x.get("incomeType") in ("REALIZED_PNL","COMMISSION"))
                if not rows:
                    halt(state,"Closed position PnL unavailable; manual review required")
                    raise RuntimeError("Cannot verify realized PnL after exchange close")
            today=dt.datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d")
            if state.get("day")!=today:
                state["day"]=today
                state["daily_stop_losses"]=0
            # In owner-managed exit mode, a manual close is not classified as a
            # bot stop-loss and never triggers a daily loss lock.
            is_stop_loss=(net<0) and not MANUAL_EXIT_MODE
            if not MANUAL_EXIT_MODE:
                if is_stop_loss:
                    state["daily_stop_losses"]=int(state.get("daily_stop_losses",0))+1
                else:
                    state["daily_stop_losses"]=0
            state["history"].append({"symbol":sym,"side":trade["side"],
                     "entry":trade["entry"],"exit":None,"net":net,
                     "reason":"MANUAL_EXIT" if MANUAL_EXIT_MODE else ("STOP_LOSS" if is_stop_loss else "EXCHANGE_POSITION_CLOSED"),
                     "maxFavorableExcursionPct":trade.get("maxFavorableExcursionPct"),
                     "maxAdverseExcursionPct":trade.get("maxAdverseExcursionPct"),
                     "holdingSeconds":trade.get("holdingSeconds"),
                     "at":int(time.time())})
            state["history"]=state["history"][-300:]
            del owned[slot]
            if should_latch_daily_loss_lock(is_stop_loss,state["daily_stop_losses"]):
                state["halt"]=True
                state["halt_reason"]="daily_ten_consecutive_losses"
                live_control.save_enabled(False)
            persist(state)
            bot.log("futures_exchange_position_closed",symbol=sym,positionSide=trade.get("positionSide","BOTH"))
            continue
        if trade.get("exit_mode")=="TP_ONLY":
            aid=trade.get("tp_algo_id")
            if not aid or str(aid) not in current_ids:
                try:
                    market_info=api.info().get(sym)
                    if not market_info:raise RuntimeError("Market filters unavailable for TP")
                    install_tp_only(api,trade,market_info,hedge);persist(state)
                except Exception as exc:
                    halt(state,"TP-only order missing: "+type(exc).__name__);raise
            continue
        if MANUAL_EXIT_MODE or trade.get("exit_mode")=="MANUAL":
            # Existing manual positions and their orders remain untouched.
            continue
        raise RuntimeError("Unsupported legacy automated-exit position; manual review required")
        profit_plan=trade.get("profit_plan")
        required_stop=profit_plan.get("activeStopAlgoId") if profit_plan else (trade.get("algo_ids") or [None])[0]
        if not required_stop or str(required_stop) not in current_ids:
            halt(state,"Owned position exchange STOP absent: "+sym)
            try:flatten(api,p,hedge)
            except Exception as exc:bot.log("futures_emergency_close_failed",symbol=sym,errorClass=type(exc).__name__)
            raise RuntimeError("Stop lost; emergency close attempted; manual review required")
        if profit_plan:
            try:
                market_info=api.info().get(sym)
                if not market_info:raise RuntimeError("Exchange symbol filters unavailable for profit management")
                manage_profit(api,state,trade,p,hedge,market_info,persist)
            except Exception as exc:
                halt(state,"Staged profit management failed: "+type(exc).__name__)
                bot.log("futures_profit_management_error",symbol=sym,errorClass=type(exc).__name__,error=str(exc)[:220])
                raise
        elif len(trade.get("algo_ids",[]))<2 or str(trade["algo_ids"][1]) not in current_ids:
            halt(state,"Owned position exchange take-profit absent: "+sym)
            raise RuntimeError("Take-profit missing; stop remains, review required")
    unknown=[p for p in actual if not any(matching_position([p],t) for t in owned.values())]
    return unknown

def entry_quantity(wallet, price, market, leverage=30):
    """Size each entry from the owner-configured margin amount × leverage.

    There is intentionally no strategy stop-distance/risk-budget input in this
    mode. Exchange quantity filters and min-notional remain mandatory.
    """
    leverage=float(leverage)
    price=float(price)
    if wallet<=0 or price<=0 or leverage<=0:
        return 0.0
    # quantity_for computes risk_notional = wallet * price / distance.
    # Using price/leverage yields wallet*leverage notional, matching the
    # requested fixed leverage rather than accidentally sizing at ~1x.
    return bot.quantity_for(
        float(wallet), price, price/leverage, market,
        risk_fraction=1.0, margin_fraction=1.0,
        leverage=leverage, cost_rate=0.0
    )


def wallet_assets(api):
    # Available balance is used for NEW position sizing, not total wallet equity.
    rows=api.call("GET","/fapi/v3/balance",signed=True)
    d={row["asset"]:row for row in rows if row.get("asset") in ("USDT","USDC")}
    available={name:float(d.get(name,{}).get("availableBalance",0)) for name in ("USDT","USDC")}
    equity={name:float(d.get(name,{}).get("balance",0)) for name in ("USDT","USDC")}
    return available,equity

def _binance_error_code(exc):
    match=re.search(r'"code"\s*:\s*(-?\d+)',str(exc))
    return int(match.group(1)) if match else None


def reconcile_uncertain_entry(api,pending,attempts=2,retry_delay=0.6):
    """Resolve one persisted market-order intent without ever resubmitting it.

    A missing order query alone is NOT proof of non-execution. Require the
    historical order list, user trades, current positions, standard open
    orders and conditional orders to agree before classifying it as not accepted.
    """
    if (not isinstance(pending,dict) or pending.get("symbol")!="BTCUSDC"
            or not pending.get("clientId") or not pending.get("at")):
        raise RuntimeError("Pending market-order intent is incomplete; manual review required")
    symbol=pending["symbol"]
    client_id=pending["clientId"]
    start_ms=max(0,int(pending["at"])*1000)
    end_ms=int(time.time()*1000)+1000
    last_order=None

    def query_by_client_id():
        try:
            return api.call("GET","/fapi/v1/order",
                            {"symbol":symbol,"origClientOrderId":client_id},signed=True)
        except Exception as exc:
            if _binance_error_code(exc)==-2013:
                return None
            raise

    def query_history():
        rows=api.call("GET","/fapi/v1/allOrders",
                      {"symbol":symbol,"startTime":start_ms,"endTime":end_ms,"limit":1000},
                      signed=True)
        return next((row for row in rows
                     if row.get("clientOrderId")==client_id
                     or row.get("origClientOrderId")==client_id),None)

    def side_effects():
        trades=api.call("GET","/fapi/v1/userTrades",
                        {"symbol":symbol,"startTime":start_ms,"endTime":end_ms,"limit":1000},
                        signed=True)
        recent_trades=[row for row in trades if int(row.get("time",0))>=start_ms]
        positions=api.positions()
        orders=api.call("GET","/fapi/v1/openOrders",{"symbol":symbol},signed=True)
        algos=api.algo_open(symbol)
        return recent_trades,positions,orders,algos

    for attempt in range(max(1,int(attempts))):
        order=query_by_client_id()
        if order is None:
            order=query_history()
        if order is not None:
            last_order=order
            status=str(order.get("status","")).upper()
            executed=float(order.get("executedQty") or 0)
            if status=="FILLED" or (executed>0 and status in
                                    {"CANCELED","EXPIRED","EXPIRED_IN_MATCH"}):
                return {"decision":"filled","order":order,
                        "reason":"Binance order history confirms execution"}
            if status not in {"REJECTED","CANCELED","EXPIRED","EXPIRED_IN_MATCH"}:
                return {"decision":"uncertain","order":order,
                        "reason":"Order remains non-terminal: "+status}
            if executed>0:
                return {"decision":"uncertain","order":order,
                        "reason":"Terminal order has partial execution"}
        trades,positions,orders,algos=side_effects()
        if trades or positions or orders or algos:
            return {"decision":"uncertain","order":last_order,
                    "reason":"Exchange shows trades, positions, or open orders after pending intent",
                    "tradeCount":len(trades),"positionCount":len(positions),
                    "openOrderCount":len(orders),"openAlgoCount":len(algos)}
        if attempt+1 < max(1,int(attempts)):
            time.sleep(max(0,float(retry_delay)))
    return {"decision":"not_accepted","order":last_order,
            "reason":"Client order absent from direct query and order history; no fills, positions or open orders"}


def dynamic_execution_levels(side, entry, reference_entry, reference_stop, target,
                            leverage=30.0, loss_fraction=0.25):
    """Rebase structural stop to confirmed fill, enforcing the existing risk ceiling."""
    entry=float(entry); reference_entry=float(reference_entry)
    reference_stop=float(reference_stop); target=float(target)
    if min(entry,reference_entry,reference_stop,target)<=0 or leverage<=0 or not 0<loss_fraction<1:
        return {"valid":False,"reason":"无效的动态止损止盈参数"}
    if side=="BUY":
        reference_risk=reference_entry-reference_stop
        target_distance=target-reference_entry
        if reference_risk<=0 or target_distance<=0:
            return {"valid":False,"reason":"多单参考止损/止盈方向无效"}
        max_risk=entry*loss_fraction/leverage
        risk=min(reference_risk,max_risk)
        stop=entry-risk
        # Market fills can gap through the prechecked target. Rebase the same
        # structural target distance from the confirmed fill; do not reject a
        # filled position solely because slippage crossed the old target.
        adjusted_target=entry+target_distance
        reward=adjusted_target-entry
    elif side=="SELL":
        reference_risk=reference_stop-reference_entry
        target_distance=reference_entry-target
        if reference_risk<=0 or target_distance<=0:
            return {"valid":False,"reason":"空单参考止损/止盈方向无效"}
        max_risk=entry*loss_fraction/leverage
        risk=min(reference_risk,max_risk)
        stop=entry+risk
        adjusted_target=entry-target_distance
        reward=entry-adjusted_target
    else:
        return {"valid":False,"reason":"无效交易方向"}
    if risk<=0 or reward<=0:
        return {"valid":False,"reason":"成交后保护价位计算无效","stop":stop}
    return {"valid":True,"stop":stop,"tp":adjusted_target,
            "riskDistance":risk,"rewardDistance":reward,
            "rewardRisk":reward/risk}

def enter(api,state,s,qty,info,hedge,leverage):
    sym=s["symbol"]
    pos_side=position_side(s["side"],hedge)
    slot=position_key(sym,pos_side)
    if slot in state["live_positions"]:return False
    if api.positions():
        # Since account is currently flat before first order, only allow previously
        # tracked positions. Manual or foreign positions never become bot-owned.
        positions=api.positions()
        if any(not any(matching_position([p],t) for t in state["live_positions"].values())
               for p in positions):
            raise RuntimeError("Untracked exchange position found; refusing entry")
    api.call("POST","/fapi/v1/leverage",{"symbol":sym,"leverage":leverage},signed=True)
    # The account's CROSSED margin mode is configured outside the entry cycle.
    # Never mutate marginType on every order: Binance can reject that mutation
    # with -4067 while open orders exist, which used to latch the whole engine.
    # Keep the owner's current margin configuration untouched during entry.
    cid="ZLF_"+uuid.uuid4().hex[:22]
    state["pending"]={"symbol":sym,"positionSide":pos_side,"clientId":cid,"at":int(time.time())}
    persist(state)
    params={"symbol":sym,"side":s["side"],"type":"MARKET","quantity":str(qty),
            "newClientOrderId":cid,"newOrderRespType":"RESULT"}
    if hedge:params["positionSide"]=pos_side
    try:
        api.call("POST","/fapi/v1/order",params,signed=True)
    except Exception as submit_exc:
        bot.log("futures_live_entry_submit_error",symbol=sym,clientOrderId=cid,
                errorClass=type(submit_exc).__name__,error=str(submit_exc)[:240])
        try:
            resolution=reconcile_uncertain_entry(api,state["pending"])
        except Exception as reconcile_exc:
            halt(state,"Uncertain market entry; reconciliation failed")
            bot.log("futures_live_entry_reconcile_failed",symbol=sym,clientOrderId=cid,
                    submitErrorClass=type(submit_exc).__name__,submitError=str(submit_exc)[:180],
                    reconcileErrorClass=type(reconcile_exc).__name__,reconcileError=str(reconcile_exc)[:180])
            raise RuntimeError("Market entry outcome remains uncertain; no retry permitted") from submit_exc
        if resolution["decision"]=="not_accepted":
            state["pending"]=None
            persist(state)
            bot.log("futures_live_entry_confirmed_not_accepted",symbol=sym,clientOrderId=cid,
                    submitErrorClass=type(submit_exc).__name__,submitError=str(submit_exc)[:180],
                    reconciliation=resolution["reason"])
            return False
        if resolution["decision"]=="filled":
            bot.log("futures_live_entry_confirmed_after_submit_error",symbol=sym,clientOrderId=cid,
                    orderStatus=(resolution.get("order") or {}).get("status"),
                    executedQty=(resolution.get("order") or {}).get("executedQty"))
        else:
            halt(state,"Uncertain market entry; reconciliation remains inconclusive")
            bot.log("futures_live_entry_reconciliation_inconclusive",symbol=sym,clientOrderId=cid,
                    submitErrorClass=type(submit_exc).__name__,submitError=str(submit_exc)[:180],
                    reason=resolution.get("reason"))
            raise RuntimeError("Market entry outcome remains uncertain; no retry permitted") from submit_exc
    p=next((p for p in api.positions() if p.get("symbol")==sym and
            p.get("positionSide","BOTH")==pos_side),None)
    if not p or abs(float(p.get("positionAmt",0)))<=0:
        halt(state,"Exchange did not confirm filled position")
        raise RuntimeError("Entry status uncertain; manual reconciliation required")
    entry=float(p["entryPrice"])
    if TP_ONLY_MODE:
        ref_tp=float(s.get("tp") or 0); ref_price=float(s.get("price") or 0)
        dist=(ref_tp-ref_price) if s["side"]=="BUY" else (ref_price-ref_tp)
        if dist<=0 or ref_price<=0:
            halt(state,"TP-only structural target invalid after fill");raise RuntimeError("TP target missing")
        structural_target=entry+dist if s["side"]=="BUY" else entry-dist
        qty=abs(float(p["positionAmt"]))
        min_profit_target=minimum_net_profit_target(s["side"],entry,qty)
        target=(max(structural_target,min_profit_target) if s["side"]=="BUY"
                else min(structural_target,min_profit_target))
        if target<=entry if s["side"]=="BUY" else target>=entry:
            halt(state,"TP-only net-profit target invalid after fill")
            raise RuntimeError("TP target cannot meet the configured net-profit floor")
        structure_distance=abs(structural_target-entry)
        net_floor_extension=abs(target-structural_target)
        trade={"symbol":sym,"side":s["side"],"positionSide":pos_side,
            "qty":qty,"entry":entry,"stop":None,"tp":target,
            "target_structure":s.get("targetStructure"),"minimumNetProfitUSDC":0.5,
            "minimumNetProfitTarget":min_profit_target,
            "netFloorExtensionPct":net_floor_extension/entry*100,
            "netFloorExtensionRatio":net_floor_extension/structure_distance if structure_distance>0 else None,
            "estimatedNetProfitAtTP":estimated_net_profit(s["side"],entry,target,qty),
            "at":int(time.time()),"opened_at_ms":int(time.time()*1000),"paper":False,
            "algo_ids":[],"tp_algo_id":None,"profit_plan":None,"exit_mode":"TP_ONLY"}
        state["live_positions"][slot]=trade;state["pending"]=None;persist(state)
        try:aid=install_tp_only(api,trade,info,hedge);persist(state)
        except Exception as exc:
            halt(state,"TP-only placement failed; position preserved without stop: "+type(exc).__name__)
            bot.log("futures_tp_only_install_failed",symbol=sym,side=s["side"],errorClass=type(exc).__name__);raise
        bot.log("futures_live_entry_tp_only",symbol=sym,side=s["side"],qty=trade["qty"],
            entry=entry,tp=target,targetStructure=structural_target,
            minimumNetProfitTarget=min_profit_target,netFloorExtensionPct=trade["netFloorExtensionPct"],
            tpAlgoId=aid,stopOrderCreated=False)
        return True
    if MANUAL_EXIT_MODE:
        trade={"symbol":sym,"side":s["side"],"positionSide":pos_side,
            "qty":abs(float(p["positionAmt"])),"entry":entry,"stop":None,"tp":None,
            "at":int(time.time()),"opened_at_ms":int(time.time()*1000),"paper":False,
            "algo_ids":[],"profit_plan":None,"exit_mode":"MANUAL"}
        state["live_positions"][slot]=trade;state["pending"]=None;persist(state);return True
    tp=float(s["tp"])
    filled_levels=dynamic_execution_levels(s["side"],entry,s["price"],s["stop"],tp,leverage,0.25)
    if not filled_levels["valid"]:
        halt(state,"Fill price invalidated the prechecked target/reward-risk; emergency close required")
        try:flatten(api,p,hedge)
        except Exception as exc:bot.log("futures_emergency_close_failed",symbol=sym,errorClass=type(exc).__name__)
        raise RuntimeError("Filled entry no longer satisfies target/reward-risk validation")
    stop=filled_levels["stop"]
    close_side="SELL" if s["side"]=="BUY" else "BUY"
    base={"algoType":"CONDITIONAL","symbol":sym,"side":close_side,
          "closePosition":"true","workingType":"MARK_PRICE"}
    if hedge:base["positionSide"]=pos_side
    try:
        protective=api.call("POST","/fapi/v1/algoOrder",{
            **base,"type":"STOP_MARKET","triggerPrice":bot.price_tick(stop,info),
            "clientAlgoId":"ZLS_"+uuid.uuid4().hex[:22]},signed=True)
        if not protective.get("algoId"):raise RuntimeError("STOP response has no algoId")
    except Exception:
        halt(state,"Exchange STOP placement failed")
        try:flatten(api,p,hedge)
        except Exception as exc:bot.log("futures_emergency_close_failed",symbol=sym,errorClass=type(exc).__name__)
        raise
    try:
        plan=build_plan(s["side"],entry,stop,abs(float(p["positionAmt"])),info,bot.TAKER_FEE,bot.PAPER_SLIPPAGE)
    except Exception:
        halt(state,"Staged profit plan invalid after fill; protective STOP retained")
        try:flatten(api,p,hedge)
        except Exception as exc:bot.log("futures_emergency_close_failed",symbol=sym,errorClass=type(exc).__name__)
        raise
    trade={"symbol":sym,"side":s["side"],"positionSide":pos_side,
       "qty":abs(float(p["positionAmt"])),"entry":entry,"stop":stop,
       "tp":float(plan["tp2"]["triggerPrice"]),"at":int(time.time()),
       "opened_at_ms":int(time.time()*1000),"paper":False,
       "algo_ids":[protective["algoId"]],"profit_plan":plan}
    plan["activeStopAlgoId"]=protective["algoId"]
    state["live_positions"][slot]=trade;state["pending"]=None;persist(state)
    try:install_targets(api,state,trade,hedge,persist)
    except Exception:
        halt(state,"Staged take-profit orders incomplete; protective STOP retained")
        raise
    bot.log("futures_live_entry_protected",symbol=sym,side=s["side"],qty=qty,stop=stop,
        tp1=plan["tp1"]["triggerPrice"],tp2=plan["tp2"]["triggerPrice"],profitPlan=plan["version"])
    return True

def update_position_excursions(state,symbol,mark_price,now_ms=None):
    """Persist read-only MFE/MAE and holding-time telemetry; never manages orders."""
    try:
        price=float(mark_price)
    except (TypeError,ValueError,OverflowError):
        return False
    if not math.isfinite(price) or price<=0:
        return False
    now_ms=int(time.time()*1000) if now_ms is None else int(now_ms)
    changed=False
    for trade in (state.get("live_positions") or {}).values():
        if trade.get("symbol")!=symbol:
            continue
        try:
            entry=float(trade.get("entry") or 0)
            side=str(trade.get("side") or "")
        except (TypeError,ValueError,OverflowError):
            continue
        if not math.isfinite(entry) or entry<=0 or side not in ("BUY","SELL"):
            continue
        signed_move=((price-entry)/entry*100.0)*(1.0 if side=="BUY" else -1.0)
        favorable=max(0.0,signed_move)
        adverse=max(0.0,-signed_move)
        trade["currentMovePct"]=round(signed_move,6)
        trade["maxFavorableExcursionPct"]=round(max(
            float(trade.get("maxFavorableExcursionPct") or 0.0),favorable),6)
        trade["maxAdverseExcursionPct"]=round(max(
            float(trade.get("maxAdverseExcursionPct") or 0.0),adverse),6)
        trade["lastMarkPrice"]=price
        trade["lastMarkAtMs"]=now_ms
        opened=int(trade.get("opened_at_ms") or (int(trade.get("at") or 0)*1000))
        trade["holdingSeconds"]=max(0,int((now_ms-opened)/1000)) if opened else None
        changed=True
    return changed


def tick(api,state,hedge):
    controls=read_control()
    active=live_control.read()["enabled"]
    if bot.KILL_FILE.exists():
        halt(state,"Kill file present")
        return
    # Daily stop counter follows Shanghai calendar days; only its own daily latch auto-resets.
    today=dt.datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d")
    if state.get("day")!=today:
        state["day"]=today
        state["daily_stop_losses"]=0
        if state.get("halt_reason")=="daily_ten_consecutive_losses":
            state["halt"]=False
            state["halt_reason"]=None
        persist(state)
    # Owner-selected execution mode: no bot-managed exit or risk latch.
    # Preserve durable position/pending records for display and audit only.
    # Existing owner positions occupy their own direction slots; they are never a reason to block live mode.
    exchange_positions=api.positions()
    adopt_exchange_positions(exchange_positions,state,hedge)
    unknown=reconcile(api,state,hedge,exchange_positions)
    block_reason=None
    if unknown:
        block_reason="检测到非 BTCUSDC 仓位，当前机器人不管理该交易对"
    if state.get("halt"):
        block_reason="运维锁定："+str(state.get("halt_reason") or "需人工检查")
    elif not hedge:
        block_reason="需要先在币安账户启用双向持仓模式，才能同时持有一笔多单和一笔空单"
    elif not active:
        block_reason="实盘下单开关关闭，仅展示信号，不会提交订单"
    margin_usdc=live_settings.read()["margin_usdc"]
    if not block_reason and (margin_usdc is None or margin_usdc<=0):
        block_reason="请先在前台设置每笔投入保证金（USDC）"
    markets=api.info()
    candidates=[]
    for sym in SYMBOLS:
        market=markets.get(sym)
        if not market or market.get("status")!="TRADING" or market.get("contractType")!="PERPETUAL" or market.get("marginAsset")!=bot.margin_asset(sym):
            state["last_scan"]={"status":"BLOCKED","reason":"BTCUSDC 合约市场状态或保证金币种不符合交易要求","updatedAt":int(time.time())}
            persist(state);continue
        c30=api.candles(sym,"30m",100);c15=api.candles(sym,"15m",100)
        c5=api.candles(sym,"5m",100);c1=api.candles(sym,"1m",100)
        side_candidates=user_strategy_signals(c30,c15,c5,c1)
        diag=strategy_diagnose(c30,c15,c5,c1)
        stream_quote=MARKET_STREAM.snapshot() if MARKET_STREAM else {}
        latest_mark=MARKET_STREAM.latest_mark(max_age=3.0) if MARKET_STREAM else None
        if latest_mark is not None and update_position_excursions(state,sym,latest_mark):
            persist(state)
        state["last_scan"]={**diag,"status":"WAIT","reason":diag.get("reason") or diag.get("note") or "等待纯开仓策略入场触发",
                            "updatedAt":int(time.time()),"symbol":sym,
                            "lastPrice":float(latest_mark if latest_mark is not None else (c1[-1][4] if c1 else 0)) or None,
                            "marketDataSource":"websocket" if latest_mark is not None else "rest_fallback",
                            "marketStream":stream_quote,"candleDataSources":dict(api.candle_sources)}
        if not side_candidates:
            persist(state);continue
        candidate_sides=[]
        for candidate in side_candidates:
            candidate["symbol"]=sym
            ps=position_side(candidate["side"],hedge)
            slot=position_key(sym,ps)
            candidate_sides.append(ps)
            key=str(sym)+"-"+ps+"-"+str(candidate["candle_close"])
            if slot not in state["live_positions"] and state["last_signals"].get(slot)!=key:
                candidates.append((candidate,key,market,slot))
        first=side_candidates[0]
        state["last_scan"]={**state["last_scan"],"status":"SIGNAL",
            "side":first["side"],"candidateSides":candidate_sides,
            "signalPrice":first["price"],
            "reason":block_reason or "多周期确认通过；新仓仅设置结构止盈",
            "setup":first.get("setup"),"exitMode":"TP_ONLY_NO_SL"}
        persist(state)
        if block_reason:
            continue
    if candidates:
        available,equity=wallet_assets(api)
    else:
        available={}
    for s,key,market,slot in candidates:
        if not live_control.read()["enabled"]:break
        sym=s["symbol"]
        state["last_scan"]={"status":"CANDIDATE","reason":"纯开仓信号已形成，正在核验交易所数量规则",
                            "side":s["side"],"signalPrice":s["price"],
                            "setup":s.get("setup"),"exitMode":"TP_ONLY_FOR_NEW_ENTRIES_NO_SL","updatedAt":int(time.time())}
        persist(state)
        price=api.mark(sym)
        state["last_scan"]["lastPrice"]=price
        signal_price=float(s.get("price") or 0)
        chase_limit=max_entry_deviation(s)
        chase_deviation=abs(float(price)-signal_price) if signal_price>0 else None
        if (chase_limit is None or chase_deviation is None or
                chase_deviation>chase_limit):
            state["last_scan"].update({
                "status":"BLOCKED",
                "reason":"当前Mark Price偏离1分钟信号确认价，超过ATR动态追价范围，本次不追价",
                "entryQuality":{
                    "signalPrice":signal_price,"markPrice":float(price),
                    "deviation":chase_deviation,"maximumDeviation":chase_limit,
                    "deviationPct":(chase_deviation/signal_price*100 if signal_price>0 else None),
                    "atr5m":(s.get("snapshot") or {}).get("atr5_5m"),
                    "rule":"MAX(0.02*ATR_5M, 0.005%*signal_price)",
                },
            })
            bot.log("futures_entry_chase_rejected",symbol=sym,side=s["side"],
                    signalPrice=signal_price,markPrice=float(price),
                    deviation=chase_deviation,maximumDeviation=chase_limit,
                    atr5m=(s.get("snapshot") or {}).get("atr5_5m"))
            persist(state)
            continue
        state["last_scan"]["entryQuality"]={
            "signalPrice":signal_price,"markPrice":float(price),
            "deviation":chase_deviation,"maximumDeviation":chase_limit,
            "deviationPct":chase_deviation/signal_price*100,
            "atr5m":(s.get("snapshot") or {}).get("atr5_5m"),
            "rule":"MAX(0.02*ATR_5M, 0.005%*signal_price)",
        }
        state["last_scan"]["executionLevels"]={"valid":True,"entryPrice":price,"exitMode":"TP_ONLY"}
        asset=bot.margin_asset(sym)
        wallet=available[asset]
        # The user-entered amount is isolated margin in USDC. Keep the
        # existing server-side leverage unchanged; size notional = margin × leverage.
        if margin_usdc>wallet:
            state["last_scan"].update({"status":"BLOCKED","reason":"设置的单笔保证金超过当前 USDC 可用余额"})
            persist(state);continue
        q=entry_quantity(margin_usdc,price,market,controls["leverage"])
        if q<=0:
            state["last_scan"].update({"status":"BLOCKED","reason":"该保证金对应的下单数量未达到币安最小下单量或精度要求"})
            persist(state);continue
        state["last_scan"].update({"status":"ORDERING","reason":"信号与风控检查通过，正在提交订单"})
        persist(state)
        entered=enter(api,state,s,q,market,hedge,controls["leverage"])
        state["last_signals"][slot]=key
        if not entered:
            state["last_scan"].update({"status":"BLOCKED","reason":"交易所已确认本次订单未被接受；本根1分钟信号不重复提交"})
            persist(state)
            continue
        state["last_scan"].update({"status":"POSITION_OPEN","reason":"开仓已执行；独立止盈委托已提交，不设置止损"})
        persist(state)
        available,_=wallet_assets(api)

def main():
    api=bot.API()
    api.server_time()
    state=load()
    if state.get("pending"):
        live_control.save_enabled(False)
        try:
            resolution=reconcile_uncertain_entry(api,state["pending"])
        except Exception as exc:
            halt(state,"Uncertain market entry after restart; reconciliation failed")
            bot.log("futures_live_startup_reconcile_failed",errorClass=type(exc).__name__,
                    error=str(exc)[:240])
        else:
            if resolution["decision"]=="not_accepted":
                pending_id=state["pending"].get("clientId")
                prior_reason=state.get("halt_reason")
                state["pending"]=None
                if prior_reason in (None,"Live cycle failure: RuntimeError",
                                    "Uncertain market entry; query order by client ID before any retry",
                                    "Uncertain market entry; reconciliation remains inconclusive",
                                    "Uncertain market entry; reconciliation failed"):
                    state["halt"]=False
                    state["halt_reason"]=None
                persist(state)
                bot.log("futures_live_startup_pending_reconciled_not_accepted",
                        clientOrderId=pending_id,haltPreserved=bool(state["halt"]),
                        dailyStopLosses=int(state.get("daily_stop_losses",0)))
            else:
                halt(state,"Pending market order found or remains uncertain; manual review required")
                bot.log("futures_live_startup_pending_requires_review",
                        clientOrderId=state["pending"].get("clientId"),
                        decision=resolution["decision"],reason=resolution.get("reason"))
    global HEDGE_MODE
    hedge=str(api.call("GET","/fapi/v1/positionSide/dual",signed=True).get("dualSidePosition")).lower()=="true"
    HEDGE_MODE=hedge
    # Register current BTCUSDC positions as occupied slots without requiring bot-owned TP/SL.
    exchange_positions=api.positions()
    adopt_exchange_positions(exchange_positions,state,hedge)
    # Recover known stale locks only after registering positions and verifying
    # that every live position already has its own matching TP order.
    recover_stale_manual_exit_lock(state,api,exchange_positions,hedge)
    global MARKET_STREAM
    from market_stream import MarketStream
    MARKET_STREAM=MarketStream()
    api.market_stream=MARKET_STREAM
    MARKET_STREAM.start()
    bot.log("futures_live_monitor_started",symbols=SYMBOLS,hedgeMode=hedge,armed=False,
            marketFeed="Binance USD-M WebSocket markPrice@1s + aggTrade + kline_1m/5m/15m/30m")
    while True:
        try:tick(api,state,hedge)
        except Exception as exc:
            reason="Live cycle failure: "+type(exc).__name__+": "+str(exc)[:120]
            halt(state,reason)
            bot.log("futures_live_cycle_error",errorClass=type(exc).__name__,
                    error=str(exc)[:240],traceback=traceback.format_exc()[-3500:])
        time.sleep(bot.LOOP_SECONDS)

def summarize_closed_trades(history, limit=100):
    """Read-only statistics for the most recent completed BTCUSDC live trades."""
    rows=[]
    for item in history or []:
        if not isinstance(item,dict) or item.get("symbol")!="BTCUSDC":
            continue
        try:
            net=float(item.get("net"))
            at=int(item.get("at",0) or 0)
        except (TypeError,ValueError):
            continue
        if not math.isfinite(net):
            continue
        row={"symbol":"BTCUSDC","side":item.get("side"),
             "net":net,"at":at,"reason":item.get("reason")}
        for field in ("maxFavorableExcursionPct","maxAdverseExcursionPct","holdingSeconds"):
            try:
                value=float(item[field]) if item.get(field) is not None else None
            except (TypeError,ValueError):
                value=None
            row[field]=value if value is not None and math.isfinite(value) else None
        rows.append(row)
    rows.sort(key=lambda item:item["at"])
    selected=rows[-max(1,int(limit)):]
    count=len(selected)
    wins=[x["net"] for x in selected if x["net"]>0]
    losses=[x["net"] for x in selected if x["net"]<0]
    net=sum(x["net"] for x in selected)
    gross_profit=sum(wins)
    gross_loss=abs(sum(losses))
    peak=0.0
    equity=0.0
    max_drawdown=0.0
    streak=0
    max_loss_streak=0
    for item in selected:
        equity+=item["net"]
        peak=max(peak,equity)
        max_drawdown=max(max_drawdown,peak-equity)
        if item["net"]<0:
            streak+=1
            max_loss_streak=max(max_loss_streak,streak)
        elif item["net"]>0:
            streak=0
    return {
        "sampleSize":count,
        "wins":len(wins),
        "losses":len(losses),
        "breakeven":count-len(wins)-len(losses),
        "winRatePct":(len(wins)/count*100.0) if count else None,
        "netPnlUSDC":round(net,8),
        "averageWinUSDC":round(gross_profit/len(wins),8) if wins else None,
        "averageLossUSDC":round(sum(losses)/len(losses),8) if losses else None,
        "profitFactor":round(gross_profit/gross_loss,8) if gross_loss else (None if not gross_profit else "infinity"),
        "maxDrawdownUSDC":round(max_drawdown,8),
        "maxConsecutiveLosses":max_loss_streak,
        "mfeSampleSize":sum(1 for x in selected if x.get("maxFavorableExcursionPct") is not None),
        "averageMfePct":round(sum(float(x["maxFavorableExcursionPct"]) for x in selected if x.get("maxFavorableExcursionPct") is not None)/sum(1 for x in selected if x.get("maxFavorableExcursionPct") is not None),6) if any(x.get("maxFavorableExcursionPct") is not None for x in selected) else None,
        "maeSampleSize":sum(1 for x in selected if x.get("maxAdverseExcursionPct") is not None),
        "averageMaePct":round(sum(float(x["maxAdverseExcursionPct"]) for x in selected if x.get("maxAdverseExcursionPct") is not None)/sum(1 for x in selected if x.get("maxAdverseExcursionPct") is not None),6) if any(x.get("maxAdverseExcursionPct") is not None for x in selected) else None,
        "holdingTimeSampleSize":sum(1 for x in selected if x.get("holdingSeconds") is not None),
        "averageHoldingSeconds":round(sum(float(x["holdingSeconds"]) for x in selected if x.get("holdingSeconds") is not None)/sum(1 for x in selected if x.get("holdingSeconds") is not None),2) if any(x.get("holdingSeconds") is not None for x in selected) else None,
        "firstTradeAt":selected[0]["at"] if selected else None,
        "lastTradeAt":selected[-1]["at"] if selected else None,
        "scope":"最近100笔BTCUSDC实盘已平仓记录；不含未平仓浮盈亏"
    }


def snapshot(worker,quotes):
    state=load()
    control=live_control.read()
    held=list(state["live_positions"].values())
    positions=[position_view(t,quotes,bot.TAKER_FEE) for t in held]
    from wallet_view import public_wallet
    return {"app":"zl-futures-bot-v1","mode":"live","liveTradingEnabled":control["enabled"],
      "liveControl":control,"control":read_control(),"workerRunning":worker["running"],"workerError":worker["error"],
      "configuredSymbols":list(SYMBOLS),"positions":held,
      "positionDetails":[x for x in positions if x is not None],
      "latestPrices":quotes,"marketStream":market_stream_status(),"futuresWallet":public_wallet(worker.get("wallet")),
      "preflight":worker.get("preflight"),
      "exchangeAccess":("已认证连接" if (worker.get("preflight") or {}).get("authenticated") else
                        "访问受限" if (worker.get("preflight") or {}).get("blocker") in ("exchange_cooldown","exchange_access_denied") else "未验证"),
      "halted":state["halt"],
      "haltReason":state.get("halt_reason"),
      "pendingOrderUncertain":bool(state["pending"]),
      "liveSignal":state.get("last_scan",{}),
      "history":[{"symbol":r["symbol"],"at":r["at"],"reason":r["reason"]} for r in state["history"][-15:]],
      "liveTradeStats":summarize_closed_trades(state.get("history",[]),100),
      "lastClosedTrades":[{"symbol":r["symbol"],"side":r.get("side"),"at":r["at"],"net":r.get("net"),"reason":r.get("reason")} for r in sorted([x for x in state.get("history",[]) if x.get("symbol")=="BTCUSDC" and x.get("net") is not None],key=lambda x:int(x.get("at",0)))[-100:]],
      "strategy":STRATEGY_VERSION,
      "strategyVersion":STRATEGY_VERSION,
      "leverageConfigured":30,"riskPerTradePercent":None if MANUAL_EXIT_MODE else 25.0,
      "dailyStopLosses":int(state.get("daily_stop_losses",0)),
      "dailyStopLossLimit":None if MANUAL_EXIT_MODE else 10,
      "exitMode":"TP_ONLY_FOR_NEW_ENTRIES_NO_SL",
      "newEntryExitMode":"TP_ONLY_NO_SL",
      "existingPositionExitMode":"MANUAL_UNCHANGED",
      "perSymbolPositionLimit":2,"perDirectionPositionLimit":1,
      "requiredPositionMode":"HEDGE","positionMode":"HEDGE" if HEDGE_MODE else "ONE_WAY",
      "marginMode":"CROSSED","postCloseCooldownSeconds":0,
      "note":"Real trading: exchange fills and protection are authoritative; displayed PnL is estimated."}

# Keep this exact source revision paired with the entry-only UI regression tests.
    state=load()
    control=live_control.read()
    held=list(state["live_positions"].values())
    positions=[position_view(t,quotes,bot.TAKER_FEE) for t in held]
    from wallet_view import public_wallet
    return {"app":"zl-futures-bot-v1","mode":"live","liveTradingEnabled":control["enabled"],
      "liveControl":control,"control":read_control(),"workerRunning":worker["running"],"workerError":worker["error"],
      "configuredSymbols":list(SYMBOLS),"positions":held,
      "positionDetails":[x for x in positions if x is not None],
      "latestPrices":quotes,"marketStream":market_stream_status(),"futuresWallet":public_wallet(worker.get("wallet")),
      "preflight":worker.get("preflight"),
      "exchangeAccess":("已认证连接" if (worker.get("preflight") or {}).get("authenticated") else
                        "访问受限" if (worker.get("preflight") or {}).get("blocker") in ("exchange_cooldown","exchange_access_denied") else "未验证"),
      "halted":state["halt"],
      "haltReason":state.get("halt_reason"),
      "pendingOrderUncertain":bool(state["pending"]),
      "liveSignal":state.get("last_scan",{}),
      "history":[{"symbol":r["symbol"],"at":r["at"],"reason":r["reason"]} for r in state["history"][-15:]],
      "strategy":STRATEGY_VERSION,
      "strategyVersion":STRATEGY_VERSION,
      "leverageConfigured":30,"riskPerTradePercent":None if MANUAL_EXIT_MODE else 25.0,
      "dailyStopLosses":int(state.get("daily_stop_losses",0)),
      "dailyStopLossLimit":None if MANUAL_EXIT_MODE else 10,
      "exitMode":"TP_ONLY_FOR_NEW_ENTRIES_NO_SL",
      "newEntryExitMode":"TP_ONLY_NO_SL",
      "existingPositionExitMode":"MANUAL_UNCHANGED",
      "perSymbolPositionLimit":2,"perDirectionPositionLimit":1,
      "requiredPositionMode":"HEDGE","positionMode":"HEDGE" if HEDGE_MODE else "ONE_WAY",
      "marginMode":"CROSSED","postCloseCooldownSeconds":0,
      "note":"Real trading: exchange fills and protection are authoritative; displayed PnL is estimated."}

# Keep this exact source revision paired with the entry-only UI regression tests.
