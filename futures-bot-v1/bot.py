#!/usr/bin/env python3
"""Isolated Binance USD(S)-M futures experiment. NOT a proven profitable strategy.
MODE=paper default. No external packages except requests.
Requires ONE-WAY mode, independent account/portfolio, durable storage for live mode.
"""
import datetime as dt
import hashlib
import hmac
import json
import math
import os
import pathlib
import tempfile
import time
import uuid
from zoneinfo import ZoneInfo
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP
from urllib.parse import urlencode

import requests
from controls import read_control
from market_health import record as record_market_response, record_error as record_market_error
from symbol_config import ALLOWED_SYMBOLS, DEFAULT_SYMBOLS, margin_asset
from paper_portfolio import positions_for_display, migrate_paper_state, reserved_margin

def env_float(k, d):
    return float(os.getenv(k, d))

MODE = os.getenv("MODE", "paper").lower()
BASE_URL = os.getenv("BINANCE_BASE_URL", "https://fapi.binance.com").rstrip("/")
SYMBOLS = [s.strip().upper() for s in os.getenv("SYMBOLS", DEFAULT_SYMBOLS).split(",") if s.strip()]
LEVERAGE = int(os.getenv("LEVERAGE", "30"))
RISK_FRACTION = env_float("RISK_FRACTION", ".25")
MARGIN_FRACTION = env_float("MAX_MARGIN_FRACTION", ".80")
PAPER_BALANCE = env_float("PAPER_BALANCE", "50")
TAKER_FEE = env_float("PAPER_TAKER_FEE", ".0005")
LOOP_SECONDS = max(20, int(os.getenv("LOOP_SECONDS", "30")))
STATE_FILE = pathlib.Path(os.getenv("STATE_FILE", "./futures-state.json"))
KILL_FILE = pathlib.Path(os.getenv("KILL_FILE", "./KILL"))
TIMEOUT = 8
# Exchange cooldown must persist across Render restarts (via environment configuration).
BINANCE_RETRY_NOT_BEFORE_UTC = os.getenv("BINANCE_RETRY_NOT_BEFORE_UTC", "").strip()

def seconds_until_binance_retry():
    if not BINANCE_RETRY_NOT_BEFORE_UTC:
        return 0
    t=dt.datetime.fromisoformat(BINANCE_RETRY_NOT_BEFORE_UTC.replace("Z","+00:00"))
    if not t.tzinfo:
        raise ValueError("BINANCE_RETRY_NOT_BEFORE_UTC needs a timezone")
    return max(0,int((t-dt.datetime.now(dt.timezone.utc)).total_seconds()))

assert MODE in ("paper", "live"), "MODE must be paper or live"
assert 1 <= LEVERAGE <= 30, "This bot caps leverage at 30x"
assert abs(RISK_FRACTION-.25)<1e-9 and 0 < MARGIN_FRACTION <= 1.0
assert SYMBOLS and len(SYMBOLS)==len(set(SYMBOLS)) and set(SYMBOLS).issubset(ALLOWED_SYMBOLS)
assert BASE_URL in ("https://fapi.binance.com", "https://testnet.binancefuture.com")
if MODE == "live":
    assert os.getenv("ALLOW_REAL_TRADING") == "I_ACCEPT_REAL_TRADING"
    assert os.getenv("BINANCE_API_KEY") and os.getenv("BINANCE_API_SECRET")
    assert os.getenv("DURABLE_STORAGE_CONFIRMED") == "YES", "Live mode needs verified durable storage (not Render free local disk)"
    assert STATE_FILE.is_absolute(), "Use STATE_FILE on a persistent volume in live mode"

def log(event, **kwargs):
    print(json.dumps({"at":dt.datetime.now(dt.timezone.utc).isoformat(),
                      "event":event, **kwargs}, ensure_ascii=False), flush=True)

def save(state):
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    p = STATE_FILE.with_name(STATE_FILE.name + ".tmp")
    with p.open("w") as f:
        json.dump(state, f, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(p, STATE_FILE)

def load():
    if not STATE_FILE.exists():
        return {"balance":PAPER_BALANCE, "paper_starting_balance":PAPER_BALANCE,
                "paper_strategy_version":"BTCUSDC_MTF_30M_15M_5M_1M_V2",
                "day":None, "day_start":PAPER_BALANCE, "trade":None, "pending":None,
                "halt":False, "consecutive_stop_losses":0, "last_signal":None, "last_exit":0, "history":[]}
    state=json.loads(STATE_FILE.read_text())
    if MODE=="paper" and "paper_starting_balance" not in state:
        # Rebase legacy 200-U paper accounts to the requested 50-USDC principal
        # while preserving already-realized PnL and every journal entry.
        old_start=float(state.get("startingBalance",state.get("initial_balance",200.0)))
        old_balance=float(state.get("balance",old_start))
        state["balance"]=round(PAPER_BALANCE+(old_balance-old_start),8)
        state["paper_starting_balance"]=PAPER_BALANCE
        state["paper_capital_migrated_from"]=old_start
        state["day"]=None
        state["day_start"]=state["balance"]
        state["paper_strategy_version"]="BTCUSDC_MTF_30M_15M_5M_1M_V2"
        save(state)
    state.setdefault("consecutive_stop_losses", 0)
    return state

class API:
    def __init__(self):
        self.session=requests.Session()
        self.session.headers.update({"User-Agent":"ZLFuturesExperiment/1.0"})
        self.key=os.getenv("BINANCE_API_KEY", "")
        self.secret=os.getenv("BINANCE_API_SECRET", "")
        # GitHub Actions provisions the read-only key over the authenticated HTTPS
        # setup endpoint. Keep it outside the source tree with mode 0600.
        if not (self.key and self.secret):
            try:
                cred_path=STATE_FILE.parent/"binance-readonly.json"
                saved=json.loads(cred_path.read_text(encoding="utf-8"))
                self.key=self.key or str(saved.get("api_key",""))
                self.secret=self.secret or str(saved.get("api_secret",""))
            except (OSError,ValueError,TypeError):
                pass
        self.offset=0
    def call(self, method, path, params=None, signed=False):
        remaining=seconds_until_binance_retry()
        if remaining>0:
            raise RuntimeError(
                f"Binance requested IP cooldown; no outbound request before "
                f"{BINANCE_RETRY_NOT_BEFORE_UTC} ({remaining}s remaining)")
        params=dict(params or {})
        if signed:
            if not (self.key and self.secret):
                raise RuntimeError("Missing Binance API credentials")
            params["timestamp"]=int(time.time()*1000)+self.offset
            params["recvWindow"]=5000
            query=urlencode(params)
            params["signature"]=hmac.new(self.secret.encode(), query.encode(), hashlib.sha256).hexdigest()
        headers={"X-MBX-APIKEY":self.key} if signed else {}
        market_request=(not signed and bool(params.get("symbol")) and path in ("/fapi/v1/klines","/fapi/v1/premiumIndex"))
        try:
            r=self.session.request(method,BASE_URL+path,params=params if method=="GET" else None,
                                   data=params if method!="GET" else None,
                                   headers=headers,timeout=TIMEOUT)
        except requests.RequestException:
            if market_request:
                record_market_error("network")
            raise
        if r.status_code in (418, 429, 451):
            if market_request:
                record_market_error(r.status_code)
            # Fail closed: 418 may indicate an IP ban. NEVER poll repeatedly or rotate egress.
            retry_after=str(r.headers.get("Retry-After", "unknown"))[:40]
            raise RuntimeError(f"Exchange refused request HTTP {r.status_code}; Retry-After={retry_after}; no retry/no bypass")
        if not r.ok:
            if market_request:
                record_market_error(r.status_code)
            raise RuntimeError(f"Exchange error HTTP {r.status_code}: {r.text[:250]}")
        payload=r.json()
        if market_request:
            if not record_market_response(path,params,payload):
                record_market_error("stale_payload")
        return payload
    def server_time(self):
        self.offset=int(self.call("GET","/fapi/v1/time")["serverTime"])-int(time.time()*1000)
    def positions(self):
        return [p for p in self.call("GET","/fapi/v3/positionRisk",signed=True)
                if abs(float(p["positionAmt"]))>0.000000001]
    def balances(self):
        """Read each settlement wallet; USDC contracts do not use the USDT wallet."""
        rows=self.call("GET","/fapi/v3/balance",signed=True)
        available={row["asset"]:float(row["balance"]) for row in rows if row.get("asset") in ("USDT","USDC")}
        return {asset:available.get(asset,0.) for asset in ("USDT","USDC")}
    def balance(self, asset="USDT"):
        if asset not in ("USDT","USDC"):
            raise ValueError("Unsupported margin asset")
        return self.balances()[asset]
    def mark(self,symbol):
        return float(self.call("GET","/fapi/v1/premiumIndex",{"symbol":symbol})["markPrice"])
    def candles(self,symbol,interval,limit=160):
        return self.call("GET","/fapi/v1/klines",{"symbol":symbol,"interval":interval,"limit":limit})
    def info(self):
        data=self.call("GET","/fapi/v1/exchangeInfo")
        return {x["symbol"]:x for x in data["symbols"] if x["symbol"] in SYMBOLS}
    def algo_open(self,symbol):
        return self.call("GET","/fapi/v1/openAlgoOrders",{"symbol":symbol},signed=True)

def ema(values, n):
    avg=sum(values[:n])/n
    alpha=2/(n+1)
    for v in values[n:]:
        avg=alpha*v+(1-alpha)*avg
    return avg

def atr(klines, n=14):
    closes=[float(x[4]) for x in klines]
    trs=[]
    for i in range(1,len(klines)):
        high=float(klines[i][2]); low=float(klines[i][3])
        trs.append(max(high-low,abs(high-closes[i-1]),abs(low-closes[i-1])))
    return sum(trs[-n:])/n

def rsi(values, period=14):
    if len(values)<period+1:
        return 50.0
    changes=[float(values[i])-float(values[i-1]) for i in range(1,len(values))]
    gains=[max(x,0.0) for x in changes[-period:]]
    losses=[max(-x,0.0) for x in changes[-period:]]
    avg_gain=sum(gains)/period
    avg_loss=sum(losses)/period
    if avg_loss==0:
        return 100.0 if avg_gain>0 else 50.0
    return 100.0-(100.0/(1.0+avg_gain/avg_loss))


def timeframe_direction(candles):
    closes=[float(x[4]) for x in candles]
    if len(closes)<51:
        return None
    e9,e21,e50=ema(closes[-60:],9),ema(closes[-60:],21),ema(closes[-60:],50)
    momentum=rsi(closes,14)
    if e9>e21>e50 and momentum>=50:
        return "BUY"
    if e9<e21<e50 and momentum<=50:
        return "SELL"
    return None


def take_profit_from_15m(side, closed_15m):
    """Exactly the last five CLOSED 15m candles; target offsets are 120 BTC points."""
    if len(closed_15m)<5:
        return None
    recent=closed_15m[-5:]
    resistance=max(float(x[2]) for x in recent)
    support=min(float(x[3]) for x in recent)
    if side=="BUY":
        return resistance-120.0
    if side=="SELL":
        return support+120.0
    raise ValueError("side must be BUY or SELL")


def signal(c30, c15, c5, c1):
    """30m regime -> 15m direction -> 5m setup -> 1m execution, BTCUSDC only."""
    if min(len(c30),len(c15),len(c5),len(c1))<60:
        return None
    # Binance returns the currently-forming candle last; only closed candles count.
    m30,m15,m5,m1=c30[:-1],c15[:-1],c5[:-1],c1[:-1]
    if min(len(m30),len(m15),len(m5),len(m1))<51:
        return None
    direction30=timeframe_direction(m30)
    direction15=timeframe_direction(m15)
    if not direction30 or direction30!=direction15:
        return None
    side=direction30

    close5=[float(x[4]) for x in m5[-60:]]
    ema9_5,ema21_5=ema(close5,9),ema(close5,21)
    last5,prev5=m5[-1],m5[-2]
    last5_open,last5_close=float(last5[1]),float(last5[4])
    last5_low,last5_high=float(last5[3]),float(last5[2])
    atr5=atr(m5)
    if not math.isfinite(atr5) or atr5<=0:
        return None

    # Strategy A: trend-aligned EMA21 pullback/rebound.
    if side=="BUY":
        pullback=(last5_low<=ema21_5*1.0015 and last5_close>ema21_5
                  and last5_close>float(prev5[4]) and last5_close>last5_open
                  and ema9_5>ema21_5)
    else:
        pullback=(last5_high>=ema21_5*0.9985 and last5_close<ema21_5
                  and last5_close<float(prev5[4]) and last5_close<last5_open
                  and ema9_5<ema21_5)

    # Strategy B: prior candle breaks a five-bar level on volume; current candle
    # retests and holds that broken level before the 1m execution trigger.
    base=m5[-7:-2]
    if len(base)!=5:
        return None
    level=max(float(x[2]) for x in base) if side=="BUY" else min(float(x[3]) for x in base)
    avg_volume=sum(float(x[5]) for x in m5[-22:-2])/20.0
    breakout_volume=float(prev5[5])>=avg_volume*1.20 if avg_volume>0 else False
    if side=="BUY":
        breakout_retest=(float(prev5[4])>level and breakout_volume
                         and last5_low<=level*1.0015 and last5_close>level)
    else:
        breakout_retest=(float(prev5[4])<level and breakout_volume
                         and last5_high>=level*0.9985 and last5_close<level)
    if not (pullback or breakout_retest):
        return None

    # The last CLOSED 1m candle confirms momentum beyond the prior candle extreme.
    last1,prev1=m1[-1],m1[-2]
    close1,open1=float(last1[4]),float(last1[1])
    closes1=[float(x[4]) for x in m1]
    if side=="BUY":
        entry_trigger=close1>open1 and close1>float(prev1[2]) and rsi(closes1,14)>=50
        stop=min(float(x[3]) for x in m5[-5:])-0.15*atr5
    else:
        entry_trigger=close1<open1 and close1<float(prev1[3]) and rsi(closes1,14)<=50
        stop=max(float(x[2]) for x in m5[-5:])+0.15*atr5
    if not entry_trigger:
        return None

    entry=close1
    take_profit=take_profit_from_15m(side,m15)
    if take_profit is None:
        return None
    if side=="BUY" and not (stop<entry<take_profit):
        return None
    if side=="SELL" and not (take_profit<entry<stop):
        return None
    distance=abs(entry-stop)
    if distance<=0 or not math.isfinite(distance):
        return None
    recent15=m15[-5:]
    resistance=max(float(x[2]) for x in recent15)
    support=min(float(x[3]) for x in recent15)
    close30=[float(x[4]) for x in m30[-60:]]
    strength=(abs(ema(close5[-60:],9)/ema(close5[-60:],21)-1)
              +abs(ema(close30,9)/ema(close30,21)-1))
    return {"symbol":None,"side":side,"price":entry,"distance":distance,
            "stop":stop,"tp":take_profit,"candle_close":int(last1[6]),
            "strength":strength,"trend30m":direction30,"trend15m":direction15,
            "resistance15m":resistance,"support15m":support,
            "entryTimeframe":"1m","setup":"pullback" if pullback else "breakout_retest",
            "strategyVersion":"BTCUSDC_MTF_30M_15M_5M_1M_V2"}


def quantity_for(balance, price, distance, sym_info, risk_fraction=None, margin_fraction=None, leverage=None, risk_base=None, full_margin=False):
    if balance<=0 or price<=0 or distance<=0:
        return 0.
    risk_capital=balance if risk_base is None else float(risk_base)
    max_margin_notional=balance*(MARGIN_FRACTION if margin_fraction is None else margin_fraction)*(LEVERAGE if leverage is None else leverage)
    if full_margin:
        # Use all currently free collateral; monetary stop is calculated after sizing.
        desired=max_margin_notional
    else:
        effective_distance=distance+price*TAKER_FEE*2
        risk_notional=risk_capital*(RISK_FRACTION if risk_fraction is None else risk_fraction)*price/effective_distance
        desired=min(risk_notional,max_margin_notional)
    filters={x["filterType"]:x for x in sym_info["filters"]}
    lot=filters.get("MARKET_LOT_SIZE") or filters["LOT_SIZE"]
    step=Decimal(str(lot["stepSize"]))
    if step<=0:
        lot=filters["LOT_SIZE"]; step=Decimal(str(lot["stepSize"]))
    q=(Decimal(str(desired/price))/step).to_integral_value(rounding=ROUND_DOWN)*step
    quantity=float(q)
    min_qty=float(lot["minQty"])
    notional_filter=filters.get("MIN_NOTIONAL", {})
    minimum=float(notional_filter.get("notional",0))
    if quantity<min_qty or quantity*price<minimum:
        return 0.
    if quantity>float(lot["maxQty"]):
        return 0.
    return quantity

def price_tick(price, info):
    filters={x["filterType"]:x for x in info["filters"]}
    tick=Decimal(str(filters["PRICE_FILTER"]["tickSize"]))
    q=(Decimal(str(price))/tick).to_integral_value(rounding=ROUND_HALF_UP)*tick
    return format(q,"f")

def levels(side, price, distance):
    if side=="BUY":
        return price-distance,price+1.8*distance
    return price+distance,price-1.8*distance

def paper_price(api, symbol):
    return api.mark(symbol)

def pnl(trade, exit_price):
    direction=1 if trade["side"]=="BUY" else -1
    return ((exit_price-trade["entry"])*trade["qty"]*direction
            - (exit_price+trade["entry"])*trade["qty"]*TAKER_FEE)

def update_paper_loss_streak(state, reason):
    if reason == "STOP":
        state["consecutive_stop_losses"] = int(state.get("consecutive_stop_losses", 0)) + 1
    else:
        state["consecutive_stop_losses"] = 0
    return state["consecutive_stop_losses"]


def reconcile(api,state):
    if MODE=="paper":
        # Every simulated symbol has its own stop/take-profit and settlement.
        # A missing or restricted exchange quote never fabricates an exit.
        for symbol,trade in list(positions_for_display(state).items()):
            mark=paper_price(api,symbol)
            hit_stop=mark<=trade["stop"] if trade["side"]=="BUY" else mark>=trade["stop"]
            hit_tp=mark>=trade["tp"] if trade["side"]=="BUY" else mark<=trade["tp"]
            if hit_stop or hit_tp:
                result=pnl(trade,mark)
                state["balance"]+=result
                reason = "STOP" if hit_stop else "TAKE_PROFIT"
                state["history"].append({"trade":trade,"exit":mark,"net":result,
                    "reason":reason,"at":int(time.time())})
                update_paper_loss_streak(state, reason)
                state["history"]=state["history"][-500:]
                state["paper_positions"].pop(symbol)
                state["last_exit"]=time.time()  # informational only; no paper cooldown
                save(state)
                log("paper_closed",symbol=symbol,net=round(result,4),balance=round(state["balance"],4))
        return
    trade=state.get("trade")
    positions=api.positions()
    bot_positions=[p for p in positions if p["symbol"] in SYMBOLS]
    if trade:
        positions_for_trade=[p for p in bot_positions if p["symbol"]==trade["symbol"]]
        if not positions_for_trade:
            # Cleanup only the protective orders whose IDs this bot persisted.
            for algo_id in trade.get("algo_ids",[]):
                try: api.call("DELETE","/fapi/v1/algoOrder",{"symbol":trade["symbol"],"algoId":algo_id},signed=True)
                except Exception as e: 
                    state["halt"]=True
                    log("cancel_protection_failed",error=str(e))
                    save(state)
                    return
            log("position_flat_external_or_exit",symbol=trade["symbol"])
            state["trade"]=None
            state["last_exit"]=time.time()
            save(state)
            return
        open_ids={str(x["algoId"]) for x in api.algo_open(trade["symbol"])}
        if str(trade["algo_ids"][0]) not in open_ids:
            state["halt"]=True
            save(state)
            log("STOP_MISSING_EMERGENCY",symbol=trade["symbol"])
            flatten(api,positions_for_trade[0])
            return
    elif bot_positions:
        # Never take ownership of any manual or pre-existing positions.
        state["halt"]=True
        save(state)
        log("foreign_position_detected_halt",symbols=[x["symbol"] for x in bot_positions])

def flatten(api,p):
    amount=float(p["positionAmt"])
    if amount==0:
        return
    # Emergency close only; never retries automatically on timeout.
    api.call("POST","/fapi/v1/order",{
        "symbol":p["symbol"],"side":"SELL" if amount>0 else "BUY",
        "type":"MARKET","quantity":str(abs(amount)),"reduceOnly":"true",
        "newClientOrderId":"ZL_EM_"+uuid.uuid4().hex[:20]},signed=True)
    log("emergency_flatten_submitted",symbol=p["symbol"])

def money_stop_price(side, entry, quantity, risk_budget):
    """Return the mark-price stop where estimated net PnL reaches -risk_budget."""
    if entry <= 0 or quantity <= 0 or risk_budget <= 0:
        raise ValueError("entry, quantity and risk budget must be positive")
    fee = TAKER_FEE
    if side == "BUY":
        return (entry * quantity * (1 + fee) - risk_budget) / (quantity * (1 - fee))
    if side == "SELL":
        return (entry * quantity * (1 - fee) + risk_budget) / (quantity * (1 + fee))
    raise ValueError("side must be BUY or SELL")


def paper_enter(api,state,s,quantity,leverage=None):
    sym=s["symbol"]
    if sym in positions_for_display(state):
        raise RuntimeError("Paper position already open for "+sym)
    price=paper_price(api,sym)
    tp=float(s["tp"]) if s.get("tp") is not None else levels(s["side"],price,s["distance"])[1]
    risk_fraction=read_control()["risk_fraction"]
    risk_budget=state["balance"]*risk_fraction
    sl=money_stop_price(s["side"],price,quantity,risk_budget)
    if s["side"]=="BUY" and not (sl<price<tp):
        log("paper_skip_invalid_long_levels",symbol=sym,entry=price,stop=sl,tp=tp)
        return
    if s["side"]=="SELL" and not (tp<price<sl):
        log("paper_skip_invalid_short_levels",symbol=sym,entry=price,stop=sl,tp=tp)
        return
    lev=LEVERAGE if leverage is None else leverage
    state["paper_positions"][sym]={"symbol":sym,"side":s["side"],"qty":quantity,"entry":price,
                    "stop":sl,"tp":tp,"at":int(time.time()),"paper":True,
                    "leverage":lev,"margin_reserved":round(quantity*price/lev,8),
                     "risk_budget_usdc":round(risk_budget,4),
                     "strategy_version":s.get("strategyVersion","legacy")}
    save(state)
    log("paper_open",symbol=sym,side=s["side"],qty=quantity,entry=price,stop=sl,tp=tp)

def live_enter(api,state,s,quantity,info):
    symbol=s["symbol"]
    # Reject hedge mode: reduceOnly and closePosition assumptions need one-way.
    dual=api.call("GET","/fapi/v1/positionSide/dual",signed=True)
    if dual["dualSidePosition"] is True or dual["dualSidePosition"]=="true":
        raise RuntimeError("Hedge Mode detected; refusing live entry")
    if api.positions():
        raise RuntimeError("Open account position detected; refusing live entry")
    api.call("POST","/fapi/v1/leverage",{"symbol":symbol,"leverage":LEVERAGE},signed=True)
    try:
        api.call("POST","/fapi/v1/marginType",{"symbol":symbol,"marginType":"ISOLATED"},signed=True)
    except RuntimeError as e:
        if '"code":-4046' not in str(e) and '"code": -4046' not in str(e):
            raise
    # Persist intent before sending irreversible order.
    client_id="ZL_"+uuid.uuid4().hex[:25]
    state["pending"]={"symbol":symbol,"client_id":client_id,"at":int(time.time())}
    save(state)
    try:
        api.call("POST","/fapi/v1/order",{
            "symbol":symbol,"side":s["side"],"type":"MARKET","quantity":str(quantity),
            "newClientOrderId":client_id,"newOrderRespType":"RESULT"},signed=True)
    except Exception:
        state["halt"]=True; save(state)
        raise RuntimeError("Entry uncertain, HALTED. Verify exchange orders manually; NEVER blind-retry")
    found=[p for p in api.positions() if p["symbol"]==symbol]
    if not found:
        state["halt"]=True;save(state)
        raise RuntimeError("No confirmed position after entry, HALTED")
    p=found[0]
    entry=float(p["entryPrice"]); qty=abs(float(p["positionAmt"]))
    sl,tp=levels(s["side"],entry,s["distance"])
    close_side="SELL" if s["side"]=="BUY" else "BUY"
    try:
        stop=api.call("POST","/fapi/v1/algoOrder",{
            "algoType":"CONDITIONAL","symbol":symbol,"side":close_side,
            "type":"STOP_MARKET","triggerPrice":price_tick(sl,info),
            "closePosition":"true","workingType":"MARK_PRICE",
            "clientAlgoId":"ZLS_"+uuid.uuid4().hex[:22]},signed=True)
    except Exception as e:
        state["halt"]=True;save(state)
        log("no_exchange_stop_emergency_flatten",error=str(e))
        flatten(api,p)
        raise RuntimeError("STOP failed; emergency close submitted, HALTED")
    state["trade"]={"symbol":symbol,"side":s["side"],"qty":qty,"entry":entry,
          "stop":sl,"tp":tp,"algo_ids":[stop["algoId"]],"at":int(time.time()),"paper":False}
    state["pending"]=None
    save(state)
    try:
        tp_order=api.call("POST","/fapi/v1/algoOrder",{
            "algoType":"CONDITIONAL","symbol":symbol,"side":close_side,
            "type":"TAKE_PROFIT_MARKET","triggerPrice":price_tick(tp,info),
            "closePosition":"true","workingType":"MARK_PRICE",
            "clientAlgoId":"ZLT_"+uuid.uuid4().hex[:22]},signed=True)
        state["trade"]["algo_ids"].append(tp_order["algoId"])
        save(state)
    except Exception as e:
        state["halt"]=True;save(state)
        log("take_profit_failed_halt_stop_remains",error=str(e))
    log("live_open_with_stop",symbol=symbol,side=s["side"],qty=qty,entry=entry,stop=sl,tp=tp)

def tick(api,state):
    if MODE=="paper":
        migrate_paper_state(state,save)
    if state.get("pending"):
        state["halt"]=True;save(state)
        log("pending_entry_manual_reconciliation_required",pending=state["pending"])
        return
    if KILL_FILE.exists():
        state["halt"]=True; save(state)
        log("kill_file_detected_halt")
    reconcile(api,state)
    if state["halt"] or KILL_FILE.exists():
        return
    # Controls are effective on the very next cycle; paper only.
    # Existing simulated positions continue to be monitored even when new entries are paused.
    control=read_control() if MODE=="paper" else None
    if control is not None and (not control["entry_enabled"] or control["emergency_stop"]):
        return
    if MODE=="live":
        # This unverified real-order path remains single-position and unchanged.
        if state.get("trade"):
            return
        if time.time()-state.get("last_exit",0)<1800:
            return
    today=dt.datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d")
    # Paper uses one synthetic U wallet, USDT and USDC accounted 1:1.
    # Live sizes using settlement-specific wallets; daily loss aggregates both,
    # approximating a 1:1 stablecoin peg (not a guaranteed conversion).
    live_balances=api.balances() if MODE=="live" else None
    balance=state["balance"] if MODE=="paper" else sum(live_balances.values())
    if state.get("day")!=today or (MODE=="live" and not isinstance(state.get("day_start_assets"),dict)):
        previous_usdt=state.get("day_start") if MODE=="live" and state.get("day")==today else None
        if MODE=="live":
            state["day_start_assets"]={
                "USDT":live_balances["USDT"] if previous_usdt is None else float(previous_usdt),
                "USDC":live_balances["USDC"]}
        state["day"]=today
        state["day_start"]=balance if MODE=="paper" else sum(state["day_start_assets"].values())
        if MODE=="paper":
            state["consecutive_stop_losses"]=0
        save(state)
    if MODE=="paper" and int(state.get("consecutive_stop_losses",0)) >= 2:
        log("two_consecutive_stop_losses_daily_halt",day=today,
            consecutive_stop_losses=state["consecutive_stop_losses"])
        return
    if MODE=="live" and api.positions():
        log("foreign_position_prevents_entry")
        return
    markets=api.info()
    candidates=[]
    for sym in SYMBOLS:
        if MODE=="paper" and sym in positions_for_display(state):
            continue
        contract=markets.get(sym)
        if (not contract or contract.get("status")!="TRADING"
            or contract.get("contractType")!="PERPETUAL"
            or contract.get("marginAsset")!=margin_asset(sym)):
            log("symbol_unavailable_or_margin_mismatch",symbol=sym)
            continue
        s=signal(api.candles(sym,"30m",100),api.candles(sym,"15m",100),api.candles(sym,"5m",100),api.candles(sym,"1m",100))
        if s:
            s["symbol"]=sym
            candidates.append(s)
    candidates.sort(key=lambda x:x["strength"],reverse=True)
    for s in candidates:
        signal_key=f'{s["symbol"]}-{s["candle_close"]}'
        if MODE=="paper":
            if state["last_signals"].get(s["symbol"])==signal_key:
                continue
            state["last_signals"][s["symbol"]]=signal_key
        else:
            if state.get("last_signal")==signal_key:
                continue
            state["last_signal"]=signal_key
        save(state)
        current=api.mark(s["symbol"])
        if abs(current-s["price"])/s["price"]>.002:
            log("stale_signal_price_drift",symbol=s["symbol"])
            continue
        wallet=state["balance"] if MODE=="paper" else live_balances[margin_asset(s["symbol"])]
        # Share one synthetic wallet: reserve margin for existing paper positions,
        # while each eligible symbol is permitted one concurrent simulated order.
        paper_leverage=control["leverage"] if control else LEVERAGE
        paper_margin_fraction=None
        if MODE=="paper":
            free_margin=max(0.0,wallet-reserved_margin(positions_for_display(state),paper_leverage))
            paper_margin_fraction=min(1.0,free_margin/wallet) if wallet>0 else 0
            if paper_margin_fraction<=0:
                log("paper_no_free_margin",symbol=s["symbol"])
                continue
        sizing_distance=abs(current-float(s["stop"])) if MODE=="paper" else s["distance"]
        if sizing_distance<=0:
            log("skip_invalid_stop_distance",symbol=s["symbol"])
            continue
        q=quantity_for(wallet,current,sizing_distance,markets[s["symbol"]],
                       risk_fraction=control["risk_fraction"] if control else None,
                       margin_fraction=paper_margin_fraction if MODE=="paper" else None,
                       leverage=paper_leverage if MODE=="paper" else None,
                       risk_base=balance if MODE=="paper" else None,
                        full_margin=MODE=="paper" and s["symbol"]=="BTCUSDC" and len(SYMBOLS)==1)
        if q<=0:
            log("skip_below_minimum_order",symbol=s["symbol"])
            continue
        if MODE=="live":
            live_enter(api,state,s,q,markets[s["symbol"]])
            break
        paper_enter(api,state,s,q,leverage=paper_leverage)
        # No break and no 30-minute cooldown: evaluate all remaining pairs.
        # Same symbol stays limited to one open position and one signal per 1m bar.

def main():
    api=API()
    state=load()
    remaining=seconds_until_binance_retry()
    if remaining>0:
        log("exchange_cooldown_active",notBefore=BINANCE_RETRY_NOT_BEFORE_UTC,remainingSeconds=remaining)
        raise RuntimeError(f"Exchange ban/cooldown until {BINANCE_RETRY_NOT_BEFORE_UTC}")
    api.server_time()
    log("started",mode=MODE,symbols=SYMBOLS,leverage=LEVERAGE,real_trading=MODE=="live")
    if MODE=="live":
        from recovery import reconstruct_owned_position, ManualReviewRequired
        # Exchange-side read-only reconciliation; no automatic trading resumed
        # if the local ledger is missing, ambiguous or a position was recovered.
        positions=api.positions()
        algos=[]
        for symbol in SYMBOLS:
            algos.extend(api.algo_open(symbol))
        try:
            snapshot=reconstruct_owned_position(positions,algos,SYMBOLS)
            if snapshot:
                state["trade"]=snapshot
                state["halt"]=True
                save(state)
                log("live_position_recovered_halted",symbol=snapshot["symbol"],
                    protectionCount=len(snapshot["algo_ids"]))
                raise RuntimeError("Open position recovered from exchange; entries halted until manual inspection")
            if state.get("pending"):
                state["halt"]=True
                save(state)
                raise RuntimeError("Unresolved entry intent despite no visible position; manual reconciliation")
            if state.get("trade"):
                state["trade"]=None
                state["halt"]=True
                save(state)
                raise RuntimeError("Local position missing on exchange; halt and reconcile fills before proceeding")
            if not STATE_FILE.exists():
                state["halt"]=True
                save(state)
                raise RuntimeError("No durable position journal; halt and review before any live trading")
            if state.get("halt"):
                raise RuntimeError("Persistent trading halt is enabled")
        except ManualReviewRequired as e:
            state["halt"]=True
            save(state)
            log("live_position_snapshot_unsafe_halt",reason=str(e))
            raise RuntimeError("Exchange-side position reconciliation failed; no entries permitted")
    while True:
        try:
            tick(api,state)
        except Exception as e:
            msg=str(e)
            log("cycle_error",error=msg)
            if any(f"HTTP {code}" in msg for code in (418,429,451)):
                # Stop *all* further API calls on denied/banned egress, even in paper mode.
                state["halt"]=True
                save(state)
                log("exchange_access_blocked_engine_stopped",error=msg)
                raise RuntimeError(msg)
            if MODE=="live":
                # Never continue trading after an uncertain error.
                state["halt"]=True
                save(state)
                raise RuntimeError(f"Live engine halted: {msg}")
            time.sleep(LOOP_SECONDS)
        else:
            # Always enforce pacing after a successful cycle. Previously this
            # branch looped immediately and could flood public Binance endpoints.
            time.sleep(LOOP_SECONDS)

if __name__=="__main__":
    main()
