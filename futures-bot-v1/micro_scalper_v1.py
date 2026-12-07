"""BTCUSDC Micro Scalper V2 - frequency-oriented multi-trigger strategy.

15m is context only. 5m setup and 1m trigger are required; 3m alignment
adds confidence but is not a hard gate. All signals retain structural stops,
the existing 30x / 25%-of-margin risk ceiling and minimum 1.2R target.
"""
from __future__ import annotations

VERSION = "BTCUSDC_MICRO_SCALPER_V2"
LEVERAGE = 30.0
MAX_MARGIN_LOSS_FRACTION = 0.25
MIN_REWARD_RISK = 1.2


def _f(row, i):
    return float(row[i])


def _ema(values, period):
    if len(values) < period:
        return None
    value = sum(values[:period]) / period
    alpha = 2.0 / (period + 1.0)
    for x in values[period:]:
        value = alpha * x + (1.0 - alpha) * value
    return value


def _atr(rows, period=14):
    if len(rows) < period + 1:
        return None
    tr, prev = [], _f(rows[0], 4)
    for row in rows[1:]:
        hi, lo, close = _f(row, 2), _f(row, 3), _f(row, 4)
        tr.append(max(hi-lo, abs(hi-prev), abs(lo-prev)))
        prev = close
    return sum(tr[-period:]) / period


def _vwap(rows):
    num = den = 0.0
    for row in rows[-30:]:
        typical = (_f(row,2)+_f(row,3)+_f(row,4))/3
        volume = max(0.0,_f(row,5))
        num += typical*volume
        den += volume
    return num/den if den else None


def _trend(rows):
    closes=[_f(r,4) for r in rows]
    fast,slow=_ema(closes,9),_ema(closes,21)
    if fast is None or slow is None: return None,fast,slow
    return ("BUY" if fast>slow else "SELL" if fast<slow else None),fast,slow


def _setup_5m(rows, side):
    """Multiple setup families: breakout, sweep/reclaim, wick reversal, pullback, continuation."""
    if len(rows)<22: return False,"5m数据不足",0
    r=rows[-1]; prev=rows[-2]; prev2=rows[-3]
    o,h,l,c=(_f(r,i) for i in (1,2,3,4))
    pc,ppc=_f(prev,4),_f(prev2,4)
    prior=rows[-13:-1]
    hi=max(_f(x,2) for x in prior); lo=min(_f(x,3) for x in prior)
    span=max(h-l,1e-12)
    close_pos=(c-l)/span
    lower=(min(o,c)-l)/span
    upper=(h-max(o,c))/span
    closes=[_f(x,4) for x in rows]
    e9=_ema(closes,9); atr=_atr(rows) or 0
    if side=="BUY":
        tests=[
          (c>hi and close_pos>=.58,"5m向上突破",3),
          (l<lo and c>lo and c>=pc,"5m扫低回收",3),
          (lower>=.20 and close_pos>=.55 and c>=pc,"5m下影反转",2),
          (e9 is not None and l<=e9+max(.2*atr,1e-9) and c>e9 and c>=pc,"5m回踩EMA9",2),
          (e9 is not None and c>e9 and pc>e9 and c>=pc and pc>=ppc,"5m多头延续",1)
        ]
    else:
        tests=[
          (c<lo and close_pos<=.42,"5m向下跌破",3),
          (h>hi and c<hi and c<=pc,"5m扫高回落",3),
          (upper>=.20 and close_pos<=.45 and c<=pc,"5m上影反转",2),
          (e9 is not None and h>=e9-max(.2*atr,1e-9) and c<e9 and c<=pc,"5m反抽EMA9",2),
          (e9 is not None and c<e9 and pc<e9 and c<=pc and pc<=ppc,"5m空头延续",1)
        ]
    passed=[x for x in tests if x[0]]
    if not passed: return False,"未出现突破/回踩/反转/延续形态",0
    best=max(passed,key=lambda x:x[2])
    return True,best[1],best[2]


def _trigger_1m(rows, side):
    """Any of several short-term triggers can qualify; 3m is scored separately."""
    if len(rows)<22: return False,"1m数据不足",0
    closes=[_f(r,4) for r in rows]
    e9=_ema(closes,9); atr=_atr(rows)
    if e9 is None or atr is None or atr<=0: return False,"1m EMA/ATR数据不足",0
    r=rows[-1]; prev=rows[-2]
    o,h,l,c=(_f(r,i) for i in (1,2,3,4))
    pc=_f(prev,4)
    prior_hi=max(_f(x,2) for x in rows[-6:-1])
    prior_lo=min(_f(x,3) for x in rows[-6:-1])
    span=max(h-l,1e-12)
    pos=(c-l)/span
    if side=="BUY":
        tests=[
          (c>e9 and c>=pc and c-e9<=2.5*atr,"1m站上EMA9并延续",2),
          (c>prior_hi,"1m突破近5根高点",3),
          (c>o and pos>=.62 and c>=pc,"1m强势阳线",2),
          (pc<=e9 and c>e9 and c>=pc,"1m重新收复EMA9",2)
        ]
    else:
        tests=[
          (c<e9 and c<=pc and e9-c<=2.5*atr,"1m跌破EMA9并延续",2),
          (c<prior_lo,"1m跌破近5根低点",3),
          (c<o and pos<=.38 and c<=pc,"1m强势阴线",2),
          (pc>=e9 and c<e9 and c<=pc,"1m重新跌破EMA9",2)
        ]
    passed=[x for x in tests if x[0]]
    if not passed:return False,"1m尚无有效动能触发",0
    best=max(passed,key=lambda x:x[2])
    return True,best[1],best[2]


def _alignment(rows,side):
    trend,fast,slow=_trend(rows)
    if trend==side:return 1
    if trend is None:return 0
    return -1


def _levels(side,entry,rows5,rows1):
    atr=_atr(rows1)
    if atr is None or atr<=0 or len(rows5)<8:return None
    recent=rows5[-8:]
    if side=="BUY":
        structure=min(_f(r,3) for r in recent)
        stop=structure-.25*atr
        risk=entry-stop
        target=entry+1.5*risk
        resistance=[_f(r,2) for r in recent if _f(r,2)>entry]
        if resistance:target=min(target,min(resistance))
    else:
        structure=max(_f(r,2) for r in recent)
        stop=structure+.25*atr
        risk=stop-entry
        target=entry-1.5*risk
        support=[_f(r,3) for r in recent if _f(r,3)<entry]
        if support:target=max(target,max(support))
    max_risk=entry*MAX_MARGIN_LOSS_FRACTION/LEVERAGE
    if risk<=0 or risk>max_risk:return None
    reward=target-entry if side=="BUY" else entry-target
    if reward<=0 or reward/risk<MIN_REWARD_RISK:return None
    return {"stop":stop,"tp":target,"distance":risk,"rewardRisk":reward/risk,
            "atr1m":atr,"structureStop":structure}


def _candidate(side,c15,c5,c3,c1):
    ok5,name5,score5=_setup_5m(c5,side)
    if not ok5:return None,{"5m":name5}
    ok1,name1,score1=_trigger_1m(c1,side)
    if not ok1:return None,{"5m":name5,"1m":name1}
    align3=_alignment(c3,side)
    align15=_alignment(c15,side)
    # A 3m disagreement reduces rank, but does not suppress a valid 5m+1m entry.
    score=score5+score1+align3+0.25*align15
    price=_f(c1[-1],4)
    levels=_levels(side,price,c5,c1)
    if not levels:return None,{"5m":name5,"1m":name1,"risk":"止损超风险上限或盈亏比不足1.2"}
    return {"symbol":"BTCUSDC","side":side,"price":price,
            "stop":levels["stop"],"tp":levels["tp"],"distance":levels["distance"],
            "candle_close":int(c1[-1][0]),"setup":VERSION+":"+name5+"+"+name1,
            "setup_id":f"{VERSION}-{side}-{int(c1[-1][0])}",
            "strategy_version":VERSION,
            "snapshot":{"trend15":_trend(c15)[0],"trend5":_trend(c5)[0],
                        "trend3":_trend(c3)[0],"vwap1m":_vwap(c1),
                        "entryConfirm":name1,"setup5m":name5,
                        "alignment3m":align3,"alignment15m":align15,**levels}},{
            "5m":name5,"1m":name1,"score":score,"alignment3m":align3}


def signal(c15,c5,c3,c1,now_ms=None):
    if min(len(c15),len(c5),len(c3),len(c1))<22:return None
    if _f(c1[-1],4)<=0:return None
    candidates=[]
    for side in ("BUY","SELL"):
        s,meta=_candidate(side,c15,c5,c3,c1)
        if s:candidates.append((meta["score"],s))
    if not candidates:return None
    candidates.sort(key=lambda x:x[0],reverse=True)
    if len(candidates)>1 and candidates[0][0]==candidates[1][0]:return None
    return candidates[0][1]


def diagnose(c15,c5,c3,c1,now_ms=None):
    counts={"15m":len(c15),"5m":len(c5),"3m":len(c3),"1m":len(c1)}
    keys={"15m":"15m背景","5m":"5m形态","3m":"3m方向","1m":"1m触发"}
    checks={keys[k]:"数据通过" if n>=22 else f"数据不足：{n}/22" for k,n in counts.items()}
    if min(counts.values())<22:
        return {"status":"WAIT","reason":"；".join(checks.values()),"checks":checks,
                "klineCount":counts,"side":None,"targetPrice":None,"stopPrice":None,
                "strategyVersion":VERSION}
    trend15=_trend(c15)[0]; trend5=_trend(c5)[0]; trend3=_trend(c3)[0]
    checks["15m背景"]=("多头背景" if trend15=="BUY" else "空头背景" if trend15=="SELL" else "震荡背景（仅参考）")
    checks["3m方向"]=("多头辅助" if trend3=="BUY" else "空头辅助" if trend3=="SELL" else "震荡（不硬性拦截）")
    candidates=[]
    for side in ("BUY","SELL"):
        s,meta=_candidate(side,c15,c5,c3,c1)
        if s:candidates.append((meta["score"],s,meta))
    if candidates:
        candidates.sort(key=lambda x:x[0],reverse=True)
        s=candidates[0][1]
        checks["5m形态"]="通过："+s["snapshot"]["setup5m"]
        checks["1m触发"]="通过："+s["snapshot"]["entryConfirm"]
        status="SIGNAL"; reason=VERSION+"信号形成"
    else:
        # Expose why each direction failed, rather than implying 3m must align.
        details=[]
        for side in ("BUY","SELL"):
            _,meta=_candidate(side,c15,c5,c3,c1)
            details.append(side+":"+("/".join(meta.values()) if meta else "条件未通过"))
        checks["5m形态"]="无明确方向：多空均未满足形态，继续等待有效触发"
        checks["1m触发"]="；".join(details)
        status="WAIT"; reason="；".join(checks.values())
        s=None
    return {"status":status,"reason":reason,"checks":checks,"klineCount":counts,
            "side":s["side"] if s else None,"targetPrice":s["tp"] if s else None,
            "stopPrice":s["stop"] if s else None,"strategyVersion":VERSION}
