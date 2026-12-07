"""BTCUSDC Micro Scalper V3: 1m trigger-first, 3m context, 5m confirmation.

The 15m chart is background only. A valid 1m trigger is the entry engine;
3m/5m/15m add or subtract conviction but are not stacked hard gates.
Stops remain structural on the 1m chart and obey the existing 30x / 25%-of-margin
risk ceiling. Minimum planned reward/risk remains 1.2R.
"""
from __future__ import annotations

VERSION = "BTCUSDC_MICRO_SCALPER_V3"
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
        typical = (_f(row, 2) + _f(row, 3) + _f(row, 4)) / 3
        volume = max(0.0, _f(row, 5))
        num += typical * volume
        den += volume
    return num / den if den else None


def _trend(rows):
    closes = [_f(r, 4) for r in rows]
    fast, slow = _ema(closes, 9), _ema(closes, 21)
    if fast is None or slow is None:
        return None, fast, slow
    return ("BUY" if fast > slow else "SELL" if fast < slow else None), fast, slow


def _setup_5m(rows, side):
    """Lightweight context score only; a missing 5m pattern never blocks entry."""
    if len(rows) < 22:
        return False, "5m数据不足", 0
    r, prev = rows[-1], rows[-2]
    o, h, l, c = (_f(r, i) for i in (1, 2, 3, 4))
    pc = _f(prev, 4)
    prior = rows[-7:-1]
    hi = max(_f(x, 2) for x in prior)
    lo = min(_f(x, 3) for x in prior)
    span = max(h - l, 1e-12)
    pos = (c - l) / span
    closes = [_f(x, 4) for x in rows]
    e9 = _ema(closes, 9)
    if side == "BUY":
        tests = [
            (c > hi and pos >= .55, "5m向上突破", 2),
            (l < lo and c > lo and c >= pc, "5m扫低回收", 2),
            (e9 is not None and c > e9 and c >= pc, "5m站上EMA9", 1),
            (c > pc and c > o, "5m阳线动能", 1),
        ]
    else:
        tests = [
            (c < lo and pos <= .45, "5m向下跌破", 2),
            (h > hi and c < hi and c <= pc, "5m扫高回落", 2),
            (e9 is not None and c < e9 and c <= pc, "5m跌破EMA9", 1),
            (c < pc and c < o, "5m阴线动能", 1),
        ]
    passed = [x for x in tests if x[0]]
    if not passed:
        return False, "5m无额外确认（不拦截）", 0
    best = max(passed, key=lambda x: x[2])
    return True, best[1], best[2]


def _trigger_1m(rows, side):
    """Fast entry trigger: EMA reclaim/continuation, short breakout, or impulse candle."""
    if len(rows) < 22:
        return False, "1m数据不足", 0
    closes = [_f(r, 4) for r in rows]
    e9 = _ema(closes, 9)
    atr = _atr(rows)
    if e9 is None or atr is None or atr <= 0:
        return False, "1m EMA/ATR数据不足", 0
    r, prev = rows[-1], rows[-2]
    o, h, l, c = (_f(r, i) for i in (1, 2, 3, 4))
    pc = _f(prev, 4)
    prior = rows[-4:-1]
    prior_hi = max(_f(x, 2) for x in prior)
    prior_lo = min(_f(x, 3) for x in prior)
    span = max(h - l, 1e-12)
    pos = (c - l) / span
    if side == "BUY":
        tests = [
            (pc <= e9 and c > e9 and c >= pc, "1m收复EMA9", 2),
            (c > e9 and c >= pc and c - e9 <= 3.0 * atr, "1m EMA9上方延续", 2),
            (c > prior_hi, "1m突破近3根高点", 3),
            (c > o and pos >= .58 and c >= pc, "1m阳线动能", 2),
        ]
    else:
        tests = [
            (pc >= e9 and c < e9 and c <= pc, "1m跌破EMA9", 2),
            (c < e9 and c <= pc and e9 - c <= 3.0 * atr, "1m EMA9下方延续", 2),
            (c < prior_lo, "1m跌破近3根低点", 3),
            (c < o and pos <= .42 and c <= pc, "1m阴线动能", 2),
        ]
    passed = [x for x in tests if x[0]]
    if not passed:
        return False, "1m尚无短线动能触发", 0
    best = max(passed, key=lambda x: x[2])
    return True, best[1], best[2]


def _alignment(rows, side):
    trend, _, _ = _trend(rows)
    if trend == side:
        return 1
    if trend is None:
        return 0
    return -1


def _levels(side, entry, rows5, rows1):
    """Use a compact 1m swing for scalp stops; do not anchor stops to 40m swings."""
    atr = _atr(rows1)
    if atr is None or atr <= 0 or len(rows1) < 8:
        return None
    recent = rows1[-6:-1]
    if side == "BUY":
        structure = min(_f(r, 3) for r in recent)
        stop = structure - .12 * atr
        risk = entry - stop
        target = entry + MIN_REWARD_RISK * risk
    else:
        structure = max(_f(r, 2) for r in recent)
        stop = structure + .12 * atr
        risk = stop - entry
        target = entry - MIN_REWARD_RISK * risk
    max_risk = entry * MAX_MARGIN_LOSS_FRACTION / LEVERAGE
    if risk <= 0 or risk > max_risk:
        return None
    reward = target - entry if side == "BUY" else entry - target
    if reward <= 0 or reward / risk < MIN_REWARD_RISK:
        return None
    return {"stop": stop, "tp": target, "distance": risk, "rewardRisk": reward / risk,
            "atr1m": atr, "structureStop": structure}


def _candidate(side, c15, c5, c3, c1):
    ok1, name1, score1 = _trigger_1m(c1, side)
    if not ok1:
        return None, {"1m": name1}
    ok5, name5, score5 = _setup_5m(c5, side)
    align3 = _alignment(c3, side)
    align5 = _alignment(c5, side)
    align15 = _alignment(c15, side)
    # 1m trigger is mandatory. 3m/5m/15m affect ranking, not binary eligibility.
    score = score1 + 1.25 * align3 + .75 * align5 + .25 * align15 + .5 * score5
    # In a strongly opposing 3m+5m tape, only a high-quality 1m breakout may countertrend.
    if align3 == -1 and align5 == -1 and score1 < 3:
        return None, {"1m": name1, "context": "3m与5m方向均相反，等待更强1m突破"}
    price = _f(c1[-1], 4)
    levels = _levels(side, price, c5, c1)
    if not levels:
        return None, {"1m": name1, "risk": "1m结构止损超过既定风险上限"}
    return {
        "symbol": "BTCUSDC", "side": side, "price": price,
        "stop": levels["stop"], "tp": levels["tp"], "distance": levels["distance"],
        "candle_close": int(c1[-1][0]),
        "setup": VERSION + ":" + name1 + ("+" + name5 if ok5 else ""),
        "setup_id": f"{VERSION}-{side}-{int(c1[-1][0])}",
        "strategy_version": VERSION,
        "snapshot": {"trend15": _trend(c15)[0], "trend5": _trend(c5)[0],
                     "trend3": _trend(c3)[0], "vwap1m": _vwap(c1),
                     "entryConfirm": name1, "setup5m": name5,
                     "alignment3m": align3, "alignment5m": align5,
                     "alignment15m": align15, **levels}
    }, {"1m": name1, "5m": name5, "score": score,
        "alignment3m": align3, "alignment5m": align5}


def signal(c15, c5, c3, c1, now_ms=None):
    if min(len(c15), len(c5), len(c3), len(c1)) < 22:
        return None
    if _f(c1[-1], 4) <= 0:
        return None
    candidates = []
    for side in ("BUY", "SELL"):
        s, meta = _candidate(side, c15, c5, c3, c1)
        if s:
            candidates.append((meta["score"], s))
    if not candidates:
        return None
    candidates.sort(key=lambda x: x[0], reverse=True)
    if len(candidates) > 1 and abs(candidates[0][0] - candidates[1][0]) < .25:
        return None
    return candidates[0][1]


def diagnose(c15, c5, c3, c1, now_ms=None):
    counts = {"15m": len(c15), "5m": len(c5), "3m": len(c3), "1m": len(c1)}
    keys = {"15m": "15m背景", "5m": "5m辅助", "3m": "3m方向", "1m": "1m入场"}
    checks = {keys[k]: "数据通过" if n >= 22 else f"数据不足：{n}/22"
              for k, n in counts.items()}
    if min(counts.values()) < 22:
        return {"status": "WAIT", "reason": "；".join(checks.values()), "checks": checks,
                "klineCount": counts, "side": None, "targetPrice": None,
                "stopPrice": None, "strategyVersion": VERSION}
    trend15, trend5, trend3 = _trend(c15)[0], _trend(c5)[0], _trend(c3)[0]
    checks["15m背景"] = ("多头背景" if trend15 == "BUY" else "空头背景" if trend15 == "SELL"
                       else "震荡背景（只作参考）")
    checks["3m方向"] = ("多头加分" if trend3 == "BUY" else "空头加分" if trend3 == "SELL"
                       else "震荡（不拦截）")
    candidates = []
    failures = []
    for side in ("BUY", "SELL"):
        s, meta = _candidate(side, c15, c5, c3, c1)
        if s:
            candidates.append((meta["score"], s, meta))
        else:
            failures.append(side + ":" + "/".join(meta.values()))
    if candidates:
        candidates.sort(key=lambda x: x[0], reverse=True)
        s = candidates[0][1]
        checks["5m辅助"] = "加分确认：" + s["snapshot"]["setup5m"]
        checks["1m入场"] = "通过：" + s["snapshot"]["entryConfirm"]
        status, reason = "SIGNAL", VERSION + "信号形成"
    else:
        checks["5m辅助"] = "仅参与评分，不作为单独开仓门槛"
        checks["1m入场"] = "；".join(failures)
        status, reason, s = "WAIT", "；".join(checks.values()), None
    return {"status": status, "reason": reason, "checks": checks, "klineCount": counts,
            "side": s["side"] if s else None,
            "targetPrice": s["tp"] if s else None,
            "stopPrice": s["stop"] if s else None, "strategyVersion": VERSION}
