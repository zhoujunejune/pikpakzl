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
    """Explain the first unmet closed-candle gate without changing signal decisions."""
    a,b,c,d=(_closed(x,now_ms) for x in (c30,c15,c5,c1))
    checks={"30m趋势":"待检查","15m结构":"待检查","5m回踩/突破回踩":"待检查","1m入场确认":"待检查"}
    counts={"30m":len(a),"15m":len(b),"5m":len(c),"1m":len(d)}
    if len(a)<200 or len(b)<5 or len(c)<13 or len(d)<6:
        return {"status":"WAIT","reason":"已收到K线，但已收盘K线数量不足，等待数据完整",
                "checks":checks,"closedCandles":counts}
    close30=[float(x[4]) for x in a]
    e50,e200=_ema(close30,50),_ema(close30,200)
    last30=close30[-1]
    if e50 is None or e200 is None:
        checks["30m趋势"]="数据不足"
        return {"status":"WAIT","reason":"30分钟EMA50/EMA200数据不足","checks":checks,"closedCandles":counts}
    if e50>e200 and last30>e50: side="BUY"
    elif e50<e200 and last30<e50: side="SELL"
    else:
        checks["30m趋势"]="未满足"
        return {"status":"WAIT","reason":"30分钟趋势不明确：EMA50与EMA200方向或收盘价位置不一致",
                "checks":checks,"closedCandles":counts,"ema50_30m":e50,"ema200_30m":e200,"last30mClose":last30}
    checks["30m趋势"]="通过："+("多头" if side=="BUY" else "空头")
    sr=b[-5:]
    resistance=max(float(x[2]) for x in sr); support=min(float(x[3]) for x in sr)
    closes5=[float(x[4]) for x in c]
    ema21=_ema(closes5,21)
    if ema21 is None:
        checks["5m回踩/突破回踩"]="EMA21数据不足"
        return {"status":"WAIT","reason":"5分钟EMA21数据不足","checks":checks,"closedCandles":counts,"side":side}
    last5=c[-1]; prev=c[-13:-1]
    if side=="BUY":
        pullback=float(last5[3])<=ema21 and float(last5[4])>ema21
        level=max(float(x[2]) for x in prev)
        retest=float(last5[2])>level and float(last5[3])<=level and float(last5[4])>level
        trigger_level=max(float(x[2]) for x in d[-6:-1])
    else:
        pullback=float(last5[2])>=ema21 and float(last5[4])<ema21
        level=min(float(x[3]) for x in prev)
        retest=float(last5[3])<level and float(last5[2])>=level and float(last5[4])<level
        trigger_level=min(float(x[3]) for x in d[-6:-1])
    if not (pullback or retest):
        checks["15m结构"]="已计算近5根支撑/阻力"
        checks["5m回踩/突破回踩"]="未满足"
        return {"status":"WAIT","reason":"30分钟趋势已确认，但5分钟尚未出现回踩EMA21或突破回踩形态",
                "checks":checks,"closedCandles":counts,"side":side,"ema21_5m":ema21,
                "support15m":support,"resistance15m":resistance}
    checks["15m结构"]="通过：支撑/阻力已计算"
    checks["5m回踩/突破回踩"]="通过："+("回踩" if pullback else "突破回踩")
    trigger=d[-1]; price=float(trigger[4])
    if side=="BUY":
        confirmed=price>trigger_level and price>float(trigger[1])
        valid=not (resistance-TP_OFFSET_USD<=price or min(float(x[3]) for x in c[-6:])>=price)
    else:
        confirmed=price<trigger_level and price<float(trigger[1])
        valid=not (support+TP_OFFSET_USD>=price or max(float(x[2]) for x in c[-6:])<=price)
    if not confirmed or not valid:
        checks["1m入场确认"]="未满足"
        return {"status":"WAIT","reason":"多周期形态已形成，但1分钟收盘确认或止盈止损空间检查未通过",
                "checks":checks,"closedCandles":counts,"side":side,"triggerPrice":price,
                "triggerLevel":trigger_level}
    checks["1m入场确认"]="通过"
    return {"status":"SIGNAL","reason":"四周期条件全部通过，已形成"+("做多" if side=="BUY" else "做空")+"候选信号",
            "checks":checks,"closedCandles":counts,"side":side,"triggerPrice":price}
