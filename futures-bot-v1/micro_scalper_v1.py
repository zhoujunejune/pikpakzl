"""BTCUSDC Micro Scalper V1.

Deterministic signal engine for 1m/3m entries with 5m setup and 15m context.
Input rows use Binance kline format. The final row may be forming; indicators
use completed history where practical and current price from the final close.
This module emits signals only; execution remains controlled by live_engine.
"""
from __future__ import annotations

VERSION = "BTCUSDC_MICRO_SCALPER_V1"
LEVERAGE = 30.0
MAX_MARGIN_LOSS_FRACTION = 0.25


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
        tr.append(max(hi - lo, abs(hi - prev), abs(lo - prev)))
        prev = close
    return sum(tr[-period:]) / period


def _vwap(rows):
    numerator = denominator = 0.0
    for row in rows[-30:]:
        typical = (_f(row, 2) + _f(row, 3) + _f(row, 4)) / 3
        volume = max(0.0, _f(row, 5))
        numerator += typical * volume
        denominator += volume
    return numerator / denominator if denominator else None


def _trend(rows):
    closes = [_f(r, 4) for r in rows]
    fast, slow = _ema(closes, 9), _ema(closes, 21)
    if fast is None or slow is None:
        return None, fast, slow
    if fast > slow:
        return "BUY", fast, slow
    if fast < slow:
        return "SELL", fast, slow
    return None, fast, slow


def _setup_5m(rows, side):
    if len(rows) < 22:
        return False, "5m数据不足"
    recent = rows[-1]
    prior = rows[-13:-1]
    o, h, l, c = (_f(recent, i) for i in (1, 2, 3, 4))
    prev = _f(rows[-2], 4)
    local_hi = max(_f(r, 2) for r in prior)
    local_lo = min(_f(r, 3) for r in prior)
    span = max(h - l, 1e-12)
    close_pos = (c - l) / span
    lower_wick = (min(o, c) - l) / span
    upper_wick = (h - max(o, c)) / span
    ema9 = _ema([_f(r, 4) for r in rows], 9)
    if side == "BUY":
        ok = ((l < local_lo and c > local_lo and c >= prev)
              or (lower_wick >= .22 and close_pos >= .55 and c >= prev)
              or (c > local_hi and close_pos >= .65)
              or (ema9 is not None and c > ema9 and c >= prev))
        return ok, "5m多头回收/下影反转/突破/回踩"
    ok = ((h > local_hi and c < local_hi and c <= prev)
          or (upper_wick >= .22 and close_pos <= .45 and c <= prev)
          or (c < local_lo and close_pos <= .35)
          or (ema9 is not None and c < ema9 and c <= prev))
    return ok, "5m空头回落/上影反转/跌破/反抽"


def _entry_1m_3m(rows1, rows3, side):
    if len(rows1) < 22 or len(rows3) < 22:
        return False, "1m/3m数据不足"
    c1 = [_f(r, 4) for r in rows1]
    c3 = [_f(r, 4) for r in rows3]
    e9_1, e21_1 = _ema(c1, 9), _ema(c1, 21)
    e9_3, e21_3 = _ema(c3, 9), _ema(c3, 21)
    a1 = _atr(rows1)
    if None in (e9_1, e21_1, e9_3, e21_3, a1) or a1 <= 0:
        return False, "EMA/ATR数据不足"
    price = c1[-1]
    prev = c1[-2]
    # 3m is a soft directional confirmation; 1m supplies the trigger.
    if side == "BUY":
        ok = e9_3 >= e21_3 and price > e9_1 and price >= prev and price - e9_1 <= 2.0 * a1
    else:
        ok = e9_3 <= e21_3 and price < e9_1 and price <= prev and e9_1 - price <= 2.0 * a1
    return ok, "3m方向+1m动能确认"


def _levels(side, entry, rows5, rows1):
    atr = _atr(rows1)
    if atr is None or atr <= 0 or len(rows5) < 8:
        return None
    recent = rows5[-8:]
    if side == "BUY":
        structure = min(_f(r, 3) for r in recent)
        stop = structure - .25 * atr
        risk = entry - stop
        target = entry + 1.5 * risk
        resistance = [ _f(r, 2) for r in recent if _f(r, 2) > entry ]
        if resistance:
            target = min(target, min(resistance))
    else:
        structure = max(_f(r, 2) for r in recent)
        stop = structure + .25 * atr
        risk = stop - entry
        target = entry - 1.5 * risk
        support = [ _f(r, 3) for r in recent if _f(r, 3) < entry ]
        if support:
            target = max(target, max(support))
    # Preserve the previously confirmed 25%-of-margin stop-risk ceiling at 30x.
    max_risk = entry * MAX_MARGIN_LOSS_FRACTION / LEVERAGE
    if risk <= 0 or risk > max_risk:
        return None
    reward = target - entry if side == "BUY" else entry - target
    if reward <= 0 or reward / risk < 1.2:
        return None
    return {"stop": stop, "tp": target, "distance": risk,
            "rewardRisk": reward / risk, "atr1m": atr,
            "structureStop": structure}


def signal(c15, c5, c3, c1, now_ms=None):
    if min(len(c15), len(c5), len(c3), len(c1)) < 22:
        return None
    price = _f(c1[-1], 4)
    if price <= 0:
        return None
    trend15, ema9_15, ema21_15 = _trend(c15)
    trend5, _, _ = _trend(c5)
    # 15m trend is context, not a hard gate: allow a 5m reversal against it.
    side = trend5 or trend15
    if side not in ("BUY", "SELL"):
        return None
    setup_ok, setup_name = _setup_5m(c5, side)
    if not setup_ok:
        return None
    entry_ok, entry_name = _entry_1m_3m(c1, c3, side)
    if not entry_ok:
        return None
    levels = _levels(side, price, c5, c1)
    if not levels:
        return None
    vwap = _vwap(c1)
    return {
        "symbol": "BTCUSDC", "side": side, "price": price,
        "stop": levels["stop"], "tp": levels["tp"],
        "distance": levels["distance"], "candle_close": int(c1[-1][0]),
        "setup": VERSION + ":" + setup_name,
        "setup_id": f"{VERSION}-{side}-{int(c1[-1][0])}",
        "strategy_version": VERSION,
        "snapshot": {"trend15": trend15, "trend5": trend5,
                     "vwap1m": vwap, "ema9_15m": ema9_15,
                     "ema21_15m": ema21_15, "entryConfirm": entry_name,
                     **levels}
    }


def diagnose(c15, c5, c3, c1, now_ms=None):
    counts = {"15m": len(c15), "5m": len(c5), "3m": len(c3), "1m": len(c1)}
    checks = {
        "15m背景": "数据通过" if len(c15) >= 22 else f"数据不足：{len(c15)}/22",
        "5m形态": "等待形态",
        "3m方向": "等待方向确认",
        "1m触发": "等待入场确认"
    }
    if min(counts.values()) < 22:
        for tf, n in counts.items():
            if n < 22:
                key = {"15m":"15m背景","5m":"5m形态","3m":"3m方向","1m":"1m触发"}[tf]
                checks[key] = f"数据不足：{n}/22"
        return {"status":"WAIT","reason":"；".join(checks.values()),
                "checks":checks,"klineCount":counts,"side":None,
                "targetPrice":None,"stopPrice":None,"strategyVersion":VERSION}

    trend15, _, _ = _trend(c15)
    trend5, _, _ = _trend(c5)
    side = trend5 or trend15
    checks["15m背景"] = "多头背景" if trend15 == "BUY" else "空头背景" if trend15 == "SELL" else "震荡/均线粘合"
    if side not in ("BUY","SELL"):
        checks["5m形态"] = "无明确方向，等待EMA9/21分离"
    else:
        ok5, why5 = _setup_5m(c5, side)
        checks["5m形态"] = ("通过：" if ok5 else "未出现") + why5
        closes3 = [_f(r,4) for r in c3]
        e9_3, e21_3 = _ema(closes3,9), _ema(closes3,21)
        aligned3 = (e9_3 is not None and e21_3 is not None and
                    (e9_3 >= e21_3 if side=="BUY" else e9_3 <= e21_3))
        checks["3m方向"] = ("通过：" if aligned3 else "未确认：") + (
            "EMA9/21方向一致" if aligned3 else
            ("3m EMA9未站上EMA21" if side=="BUY" else "3m EMA9未跌破EMA21"))
        closes1 = [_f(r,4) for r in c1]
        e9_1 = _ema(closes1,9)
        atr1 = _atr(c1)
        price, prev = closes1[-1], closes1[-2]
        trigger = (e9_1 is not None and atr1 is not None and atr1>0 and
                   (price>e9_1 and price>=prev and price-e9_1<=2*atr1 if side=="BUY"
                    else price<e9_1 and price<=prev and e9_1-price<=2*atr1))
        checks["1m触发"] = ("通过：价格动能确认" if trigger else
            ("未确认：价格未站上EMA9/未延续" if side=="BUY" else "未确认：价格未跌破EMA9/未延续"))
        if ok5 and aligned3 and trigger:
            levels = _levels(side,price,c5,c1)
            if levels is None:
                checks["1m触发"] += "；结构止损超风险上限或止盈盈亏比不足1.2"
            else:
                checks["1m触发"] += "；止损止盈空间通过"
    s = signal(c15,c5,c3,c1,now_ms)
    return {"status":"SIGNAL" if s else "WAIT",
            "reason":"Micro Scalper V1信号形成" if s else "；".join(checks.values()),
            "checks":checks,"klineCount":counts,
            "side":s["side"] if s else None,
            "targetPrice":s["tp"] if s else None,
            "stopPrice":s["stop"] if s else None,
            "strategyVersion":VERSION}
