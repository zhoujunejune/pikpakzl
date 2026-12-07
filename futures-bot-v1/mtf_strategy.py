"""Single BTCUSDC strategy: 30m EMA trend, 15m five-candle S/R,
5m pullback/retest, 1m entry confirmation. Closed candles only.
"""
import time

STRATEGY_VERSION = "BTCUSDC_USER_STRATEGY_V1"
TP_OFFSET_USD = 120.0

def _closed(rows, now_ms=None):
    now_ms = int(time.time()*1000) if now_ms is None else int(now_ms)
    if not isinstance(rows,(list,tuple)): return []
    return [r for r in rows if isinstance(r,(list,tuple)) and len(r)>=7 and int(r[6])<=now_ms]

def _ema(values, period):
    if len(values)<period: return None
    v=sum(values[:period])/period
    alpha=2.0/(period+1.0)
    for x in values[period:]: v=alpha*x+(1-alpha)*v
    return v

def signal(c30,c15,c5,c1,now_ms=None):
    a,b,c,d=(_closed(x,now_ms) for x in (c30,c15,c5,c1))
    if len(a)<200 or len(b)<5 or len(c)<13 or len(d)<6: return None
    close30=[float(x[4]) for x in a]
    e50,e200=_ema(close30,50),_ema(close30,200)
    last30=close30[-1]
    if e50 is None or e200 is None: return None
    if e50>e200 and last30>e50: side="BUY"
    elif e50<e200 and last30<e50: side="SELL"
    else: return None

    # 15m support/resistance from the latest five fully closed candles.
    sr=b[-5:]
    resistance=max(float(x[2]) for x in sr)
    support=min(float(x[3]) for x in sr)
    target=(resistance-TP_OFFSET_USD) if side=="BUY" else (support+TP_OFFSET_USD)
    
    # 5m pullback/rebound or breakout retest.
    closes5=[float(x[4]) for x in c]
    ema21=_ema(closes5,21)
    if ema21 is None: return None
    last5=c[-1]
    prev=c[-13:-1]
    if len(prev)<12: return None
    if side=="BUY":
        pullback=float(last5[3])<=ema21 and float(last5[4])>ema21
        level=max(float(x[2]) for x in prev)
        retest=float(last5[2])>level and float(last5[3])<=level and float(last5[4])>level
        stop=min(float(x[3]) for x in c[-6:])
        trigger_level=max(float(x[2]) for x in d[-6:-1])
    else:
        pullback=float(last5[2])>=ema21 and float(last5[4])<ema21
        level=min(float(x[3]) for x in prev)
        retest=float(last5[3])<level and float(last5[2])>=level and float(last5[4])<level
        stop=max(float(x[2]) for x in c[-6:])
        trigger_level=min(float(x[3]) for x in d[-6:-1])
    if not (pullback or retest): return None

    # 1m candle must close through the preceding five-candle local level.
    trigger=d[-1]
    price=float(trigger[4])
    if side=="BUY":
        confirmed=price>trigger_level and price>float(trigger[1])
        if target<=price or stop>=price: return None
    else:
        confirmed=price<trigger_level and price<float(trigger[1])
        if target>=price or stop<=price: return None
    if not confirmed: return None
    return {"symbol":"BTCUSDC","side":side,"price":price,"stop":stop,"tp":target,
            "distance":abs(price-stop),"candle_close":int(trigger[6]),
            "setup":"5M_PULLBACK" if pullback else "5M_BREAKOUT_RETEST",
            "setup_id":f"{STRATEGY_VERSION}-{side}-{int(trigger[6])}",
            "strategy_version":STRATEGY_VERSION,
            "snapshot":{"ema50_30m":e50,"ema200_30m":e200,"support15m":support,
                        "resistance15m":resistance,"target15m":target,
                        "stop5m_structure":stop,"entry1m":price}}

def diagnose(c30,c15,c5,c1,now_ms=None):
    """Evaluate every timeframe on every scan; diagnostics never short-circuit."""
    now_ms=int(time.time()*1000) if now_ms is None else int(now_ms)
    a,b,c,d=(_closed(x,now_ms) for x in (c30,c15,c5,c1))
    checks={"30m趋势":"数据不足","15m结构":"数据不足",
            "5m回踩/突破回踩":"数据不足","1m入场确认":"数据不足"}
    counts={"30m":len(a),"15m":len(b),"5m":len(c),"1m":len(d)}
    closes={"30m":int(a[-1][6]) if a else None,
            "15m":int(b[-1][6]) if b else None,
            "5m":int(c[-1][6]) if c else None,
            "1m":int(d[-1][6]) if d else None}
    ages={k:(max(0,round((now_ms-v)/1000,1)) if v is not None else None)
          for k,v in closes.items()}
    side=None
    e50=e200=last30=None
    if len(a)>=200:
        close30=[float(x[4]) for x in a]
        e50,e200=_ema(close30,50),_ema(close30,200)
        last30=close30[-1]
        if e50 is not None and e200 is not None:
            if e50>e200 and last30>e50:
                side="BUY"; checks["30m趋势"]="通过：多头"
            elif e50<e200 and last30<e50:
                side="SELL"; checks["30m趋势"]="通过：空头"
            else:
                checks["30m趋势"]="未满足：EMA50/EMA200方向或收盘价位置不一致"
    else:
        checks["30m趋势"]=f"数据不足：需要200根已收盘K线，当前{len(a)}根"

    support=resistance=None
    if len(b)>=5:
        sr=b[-5:]
        resistance=max(float(x[2]) for x in sr)
        support=min(float(x[3]) for x in sr)
        checks["15m结构"]="已更新：近5根支撑/阻力"
    else:
        checks["15m结构"]=f"数据不足：需要5根已收盘K线，当前{len(b)}根"

    ema21=None
    pullback_buy=pullback_sell=retest_buy=retest_sell=False
    if len(c)>=21 and len(c)>=13:
        closes5=[float(x[4]) for x in c]
        ema21=_ema(closes5,21)
        last5=c[-1]; prev=c[-13:-1]
        if ema21 is not None and len(prev)==12:
            pullback_buy=float(last5[3])<=ema21 and float(last5[4])>ema21
            pullback_sell=float(last5[2])>=ema21 and float(last5[4])<ema21
            level_buy=max(float(x[2]) for x in prev)
            level_sell=min(float(x[3]) for x in prev)
            retest_buy=float(last5[2])>level_buy and float(last5[3])<=level_buy and float(last5[4])>level_buy
            retest_sell=float(last5[3])<level_sell and float(last5[2])>=level_sell and float(last5[4])<level_sell
            if side=="BUY":
                passed=pullback_buy or retest_buy
                checks["5m回踩/突破回踩"]="通过："+("回踩" if pullback_buy else "突破回踩") if passed else "未满足：等待多头回踩或突破回踩"
            elif side=="SELL":
                passed=pullback_sell or retest_sell
                checks["5m回踩/突破回踩"]="通过："+("回踩" if pullback_sell else "突破回踩") if passed else "未满足：等待空头反弹或跌破回抽"
            else:
                checks["5m回踩/突破回踩"]=("已出现多头形态" if pullback_buy or retest_buy else
                    "已出现空头形态" if pullback_sell or retest_sell else "未满足：当前无回踩/突破回踩形态")
    else:
        checks["5m回踩/突破回踩"]=f"数据不足：需要至少21根已收盘K线，当前{len(c)}根"

    trigger_level_buy=trigger_level_sell=None
    confirmed_buy=confirmed_sell=False
    if len(d)>=6:
        trigger=d[-1]; price=float(trigger[4])
        trigger_level_buy=max(float(x[2]) for x in d[-6:-1])
        trigger_level_sell=min(float(x[3]) for x in d[-6:-1])
        confirmed_buy=price>trigger_level_buy and price>float(trigger[1])
        confirmed_sell=price<trigger_level_sell and price<float(trigger[1])
        if side=="BUY":
            checks["1m入场确认"]="通过：多头收盘确认" if confirmed_buy else "未满足：等待1分钟向上收盘确认"
        elif side=="SELL":
            checks["1m入场确认"]="通过：空头收盘确认" if confirmed_sell else "未满足：等待1分钟向下收盘确认"
        else:
            checks["1m入场确认"]=("已出现向上确认形态" if confirmed_buy else
                "已出现向下确认形态" if confirmed_sell else "未满足：等待1分钟收盘突破前5根高/低点")
    else:
        checks["1m入场确认"]=f"数据不足：需要6根已收盘K线，当前{len(d)}根"

    unmet=[f"{k}：{v}" for k,v in checks.items()
           if not v.startswith("通过") and not v.startswith("已更新")]
    if side is None:
        reason="四周期已分别检查；30分钟趋势尚未确认，其他周期仍持续更新"
    elif unmet:
        reason="；".join(unmet)
    else:
        reason="四周期形态检查均通过，等待策略信号最终校验"
    return {"status":"WAIT","reason":reason,"checks":checks,
            "closedCandles":counts,"candleCloseAt":closes,
            "candleAgeSeconds":ages,"side":side,
            "ema50_30m":e50,"ema200_30m":e200,"last30mClose":last30,
            "ema21_5m":ema21,"support15m":support,"resistance15m":resistance,
            "last1mClose":float(d[-1][4]) if d else None}
