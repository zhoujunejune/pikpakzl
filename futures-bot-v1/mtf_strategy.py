"""BTCUSDC SCALP V5.6: multi-timeframe entry confirmation with structural TP-only exits.

Keeps the existing four timeframes and 5m setup / 1m trigger. The 15m trend
becomes context rather than a hard veto; neutral 30m conditions may use BB location.
"""
import time

STRATEGY_VERSION = "BTCUSDC_SCALP_V5_8_DYNAMIC_ENTRY_CHASE_TP_ONLY"
RANGE_LOOKBACK_15M = 32  # retained for existing 15m context/data requirements
TP_TARGET_LOOKBACK_15M = 5
LOW_ZONE_MAX = 0.30
HIGH_ZONE_MIN = 0.70
ENTRY_CHASE_ATR_MULTIPLIER = 0.02
ENTRY_CHASE_MIN_PRICE_FRACTION = 0.00005
LEVERAGE = 30.0
MARGIN_LOSS_FRACTION = 0.25


def _ema(values, period):
    if len(values) < period:
        return None
    value = sum(values[:period]) / period
    alpha = 2.0 / (period + 1.0)
    for item in values[period:]:
        value = alpha * item + (1.0 - alpha) * value
    return value


def _atr(rows, period=14):
    if len(rows) < period + 1:
        return None
    trs = []
    previous_close = float(rows[0][4])
    for row in rows[1:]:
        high, low, close = float(row[2]), float(row[3]), float(row[4])
        trs.append(max(high - low, abs(high - previous_close),
                       abs(low - previous_close)))
        previous_close = close
    return sum(trs[-period:]) / period


def _series(rows):
    return [float(row[4]) for row in rows]


def _closed_klines(rows, now_ms):
    """Exclude Binance klines whose close time has not passed yet.

    Binance REST and WebSocket streams both include the currently forming
    candle. Only rows with a valid close timestamp strictly earlier than
    now_ms are eligible for signal calculation.
    """
    closed = []
    forming = 0
    for row in rows or []:
        try:
            close_time = int(row[6])
        except (IndexError, TypeError, ValueError):
            # Missing close-time metadata is unsafe for entry calculations.
            forming += 1
            continue
        if close_time < int(now_ms):
            closed.append(row)
        else:
            forming += 1
    return closed, forming


def _trend_direction(rows, fast_period, slow_period, slope_lookback=3):
    closes = _series(rows)
    fast = _ema(closes, fast_period)
    slow = _ema(closes, slow_period)
    previous_slow = _ema(closes[:-slope_lookback], slow_period)
    if fast is None or slow is None or previous_slow is None:
        return None, fast, slow
    last = closes[-1]
    if fast > slow and last > fast and slow > previous_slow:
        return "BUY", fast, slow
    if fast < slow and last < fast and slow < previous_slow:
        return "SELL", fast, slow
    return None, fast, slow


def _price_location(rows, price, lookback=RANGE_LOOKBACK_15M):
    sample = rows[-lookback:]
    if len(sample) < lookback:
        return None
    low = min(float(row[3]) for row in sample)
    high = max(float(row[2]) for row in sample)
    width = high - low
    if width <= 0:
        return None
    return {"low": low, "high": high, "position": (price - low) / width,
            "width": width}


def _structural_target_15m(rows, side, entry, lookback=TP_TARGET_LOOKBACK_15M):
    """Nearest 15m resistance above a long entry or support below a short entry."""
    sample = rows[-lookback:]
    if len(sample) < lookback:
        return None
    entry = float(entry)
    if side == "BUY":
        levels = [float(row[2]) for row in sample if float(row[2]) > entry]
        return min(levels) if levels else None
    if side == "SELL":
        levels = [float(row[3]) for row in sample if float(row[3]) < entry]
        return max(levels) if levels else None
    return None


def _bollinger(rows, price=None, period=20, deviations=2.0):
    """Bollinger bands from the prior completed candles; exclude the forming candle."""
    if len(rows) < period + 1:
        return None
    closes = [float(row[4]) for row in rows[-period-1:-1]]
    middle = sum(closes) / period
    variance = sum((value - middle) ** 2 for value in closes) / period
    sigma = variance ** 0.5
    upper = middle + deviations * sigma
    lower = middle - deviations * sigma
    width = upper - lower
    if width <= 0:
        return None
    value = float(rows[-1][4] if price is None else price)
    return {"middle": middle, "upper": upper, "lower": lower, "position": (value - lower) / width, "width": width}

def _fifteen_minute_rejection(rows, side, bands=None):
    """Require a Bollinger-band probe followed by a candle closing back inside."""
    bands = bands or _bollinger(rows)
    if bands is None or not rows:
        return False
    open_, high, low, close = map(float, (rows[-1][1], rows[-1][2], rows[-1][3], rows[-1][4]))
    candle_range = max(high - low, 1e-12)
    if side == "BUY":
        lower_wick = (min(open_, close) - low) / candle_range
        return low <= bands["lower"] and close > bands["lower"] and close > open_ and lower_wick >= 0.25
    upper_wick = (high - max(open_, close)) / candle_range
    return high >= bands["upper"] and close < bands["upper"] and close < open_ and upper_wick >= 0.25

def _strong_band_walk(rows, side):
    """Avoid fading a persistent 30m walk along the same Bollinger band."""
    if len(rows) < 24:
        return False
    hits = 0
    for end in range(len(rows) - 4, len(rows)):
        prefix = rows[:end + 1]
        bands = _bollinger(prefix)
        if bands is None:
            continue
        close = float(prefix[-1][4])
        position = (close - bands["lower"]) / bands["width"]
        if (side == "SELL" and position >= 0.85) or (side == "BUY" and position <= 0.15):
            hits += 1
    return hits >= 3

def _five_minute_setup(rows,side):
    """Require a completed 5m reversal, pullback, or later-candle breakout retest."""
    closes=_series(rows); e9=_ema(closes,9); e21=_ema(closes,21); atr=_atr(rows,14)
    if None in (e9,e21,atr) or atr<=0 or len(rows)<14:return None,e9,e21,atr
    x=rows[-1]; op,hi,lo,cl=map(float,(x[1],x[2],x[3],x[4])); prev=float(rows[-2][4])
    prior=rows[-14:-2]; rh=max(float(z[2]) for z in prior); rl=min(float(z[3]) for z in prior)
    span=max(hi-lo,1e-12); cp=(cl-lo)/span; lw=(min(op,cl)-lo)/span; uw=(hi-max(op,cl))/span
    if side=="BUY":
        ret=float(rows[-2][4])>rh and lo<=rh+0.25*atr and cl>rh and cl>=op
        if lo<rl and cl>rl and cl>=prev: setup="5M_FALSE_BREAKDOWN_RECLAIM"
        elif ret: setup="5M_BREAKOUT_RETEST"
        elif lw>=.18 and cp>=.50 and cl>op: setup="5M_LOWER_WICK_REVERSAL"
        elif cl>e9 and e9>=e21 and cl>=prev: setup="5M_PULLBACK_CONTINUATION"
        else: setup=None
    else:
        ret=float(rows[-2][4])<rl and hi>=rl-0.25*atr and cl<rl and cl<=op
        if hi>rh and cl<rh and cl<=prev: setup="5M_FALSE_BREAKOUT_REJECTION"
        elif ret: setup="5M_BREAKOUT_RETEST"
        elif uw>=.18 and cp<=.50 and cl<op: setup="5M_UPPER_WICK_REVERSAL"
        elif cl<e9 and e9<=e21 and cl<=prev: setup="5M_PULLBACK_CONTINUATION"
        else: setup=None
    return setup,e9,e21,atr

def _one_minute_confirm(rows, side):
    """Entry-only 1m momentum confirmation; no ATR stop-distance or TP/RR checks."""
    closes = _series(rows)
    ema9 = _ema(closes, 9)
    ema21 = _ema(closes, 21)
    previous_ema9 = _ema(closes[:-1], 9)
    if ema9 is None or ema21 is None or previous_ema9 is None or len(rows) < 22:
        return False, ema9, ema21, None
    last = rows[-1]
    open_, high, low, close = map(float, (last[1], last[2], last[3], last[4]))
    previous_close = float(rows[-2][4])
    candle_range = max(high - low, 1e-12)
    close_position = (close - low) / candle_range
    if side == "BUY":
        confirmed = (close > ema9 and close >= previous_close
                     and (ema9 >= previous_ema9 or close > open_)
                     and close_position >= 0.35)
    else:
        confirmed = (close < ema9 and close <= previous_close
                     and (ema9 <= previous_ema9 or close < open_)
                     and close_position <= 0.65)
    return confirmed, ema9, ema21, None


def execution_levels(side, entry, target, leverage=LEVERAGE,
                     loss_fraction=MARGIN_LOSS_FRACTION):
    """Return the configured stop and target direction; reward/risk is informational only."""
    entry = float(entry)
    target = float(target)
    if entry <= 0 or leverage <= 0 or not 0 < loss_fraction < 1:
        return {"valid": False, "reason": "无效的入场或风控参数"}
    risk_distance = entry * loss_fraction / leverage
    stop = entry - risk_distance if side == "BUY" else entry + risk_distance
    reward_distance = target - entry if side == "BUY" else entry - target
    rr = reward_distance / risk_distance if risk_distance > 0 else 0.0
    if reward_distance <= 0:
        return {"valid": False, "reason": "止盈目标不在预期交易方向", "stop": stop,
                "riskDistance": risk_distance, "rewardDistance": reward_distance,
                "rewardRisk": rr}
    return {"valid": True, "stop": stop, "riskDistance": risk_distance,
            "rewardDistance": reward_distance, "rewardRisk": rr}


def _trend_context(trend30, trend15):
    if trend30 in ("BUY", "SELL") and trend15 in ("BUY", "SELL"):
        return "ALIGNED" if trend30 == trend15 else "30M_PRIMARY_15M_CONFLICT"
    if trend30 in ("BUY", "SELL"):
        return "30M_PRIMARY_15M_NEUTRAL"
    if trend15 in ("BUY", "SELL"):
        return "15M_FALLBACK"
    return "BB_EXTREME_FALLBACK"


def max_entry_deviation(candidate):
    """Maximum allowed mark-price deviation from the confirmed 1m signal close."""
    try:
        reference = float(candidate.get("price"))
        snapshot = candidate.get("snapshot") or {}
        atr5 = float(snapshot.get("atr5_5m") or 0.0)
    except (AttributeError, TypeError, ValueError):
        return None
    if reference <= 0 or atr5 < 0:
        return None
    return max(atr5 * ENTRY_CHASE_ATR_MULTIPLIER,
               reference * ENTRY_CHASE_MIN_PRICE_FRACTION)


def _evaluate(c30, c15, c5, c1):
    """Single source of truth for diagnostic eligibility and live signal rules."""
    counts = {"30m": len(c30), "15m": len(c15), "5m": len(c5), "1m": len(c1)}
    minimums = {"30m": 55, "15m": 23, "5m": 22, "1m": 22}
    insufficient = [f"{tf}数据不足（{counts[tf]}/{minimums[tf]}根K线）"
                    for tf in minimums if counts[tf] < minimums[tf]]
    if insufficient:
        checks = {
            "30m趋势": f"数据不足：{counts['30m']}/{minimums['30m']}根" if counts["30m"] < minimums["30m"] else "等待计算",
            "15m趋势确认": f"数据不足：{counts['15m']}/{minimums['15m']}根" if counts["15m"] < minimums["15m"] else "仅作背景参考",
            "5m入场形态": f"数据不足：{counts['5m']}/{minimums['5m']}根" if counts["5m"] < minimums["5m"] else "等待形态判断",
            "1m入场确认": f"数据不足：{counts['1m']}/{minimums['1m']}根" if counts["1m"] < minimums["1m"] else "等待触发判断",
        }
        return {"checks": checks, "side": None, "setup": None, "signal": None,
                "data_error": "；".join(insufficient)}

    price = float(c1[-1][4])
    trend30, ema20_30, ema50_30 = _trend_direction(c30, 20, 50)
    side15, ema20_15, ema50_15 = _trend_direction(c15, 20, 50)
    bands30 = _bollinger(c30, price=price)
    bands15 = _bollinger(c15)

    # Keep exactly the same bias hierarchy and BB thresholds as signals().
    if trend30 in ("BUY", "SELL"):
        side = trend30
        checks30 = f"通过：30分钟趋势方向 {'做多' if side == 'BUY' else '做空'}"
    elif side15 in ("BUY", "SELL"):
        side = side15
        checks30 = f"通过：30分钟中性，采用15分钟方向 {'做多' if side == 'BUY' else '做空'}"
    elif bands30 is not None and bands30["position"] <= 0.35:
        side = "BUY"
        checks30 = f"通过：30分钟趋势中性，布林带低位做多（{bands30['position']:.0%}）"
    elif bands30 is not None and bands30["position"] >= 0.65:
        side = "SELL"
        checks30 = f"通过：30分钟趋势中性，布林带高位做空（{bands30['position']:.0%}）"
    else:
        side = None
        checks30 = "未满足：趋势中性且30分钟布林带未到极值区"

    checks15 = ("背景参考：15分钟布林带暂不可用，不单独阻断入场"
                if bands15 is None else
                f"背景参考：15分钟布林带位置 {bands15['position']:.0%}，不作为硬性门槛")

    setup = None
    if side is not None:
        setup, ema9_5, ema21_5, atr5 = _five_minute_setup(c5, side)
    else:
        ema9_5 = ema21_5 = atr5 = None

    confirmed = False
    if side is not None:
        confirmed, ema9_1, ema21_1, _ = _one_minute_confirm(c1, side)
    else:
        ema9_1 = ema21_1 = None

    checks5 = ("通过：5分钟入场形态 " + setup if setup else
               "未满足：等待5分钟反转、回踩或突破形态")
    checks1 = ("通过：1分钟方向动能触发" if confirmed else
               "未满足：等待1分钟收盘方向与EMA9确认")
    checks = {"30m趋势": checks30, "15m趋势确认": checks15,
              "5m入场形态": checks5, "1m入场确认": checks1}

    target = _structural_target_15m(c15, side, price) if side else None
    eligible = bool(side and setup and confirmed and target is not None and
                    ((side == "BUY" and target > price) or
                     (side == "SELL" and target < price)))
    signal_data = None
    if eligible:
        candle_time = int(c1[-1][0])
        signal_data = {
            "symbol": "BTCUSDC", "side": side, "price": price, "tp": target,
            "targetStructure": target, "candle_close": candle_time, "setup": setup,
            "setup_id": f"{STRATEGY_VERSION}-{side}-{candle_time}",
            "strategy_version": STRATEGY_VERSION,
            "snapshot": {
                "ema20_30m": ema20_30, "ema50_30m": ema50_30,
                "ema20_15m": ema20_15, "ema50_15m": ema50_15,
                "trend30": trend30, "trend15": side15,
                "bbPosition30m": bands30["position"] if bands30 else None,
                "bbPosition15m": bands15["position"] if bands15 else None,
                "setup5m": setup, "entryTrigger1m": True,
                "atr5_5m": atr5, "trendContext": _trend_context(trend30, side15),
                "setupGrade": ("STRONG" if setup in (
                    "5M_FALSE_BREAKDOWN_RECLAIM", "5M_FALSE_BREAKOUT_REJECTION",
                    "5M_BREAKOUT_RETEST") else "STANDARD"),
                "tpMode": "SINGLE_STRUCTURAL_TP_ONLY",
                "exitMode": "TP_ONLY_NO_SL",
            },
        }
        checks["开仓条件"] = "通过：30m/15m方向、5m形态、1m触发及15m结构止盈全部满足"
    else:
        if side and setup and confirmed and target is None:
            checks["结构止盈"] = "未满足：最近5根15分钟K线未找到方向正确的结构目标"
        checks["开仓条件"] = "未满足：真实信号要求方向、5m形态、1m触发及结构目标全部通过"

    return {"checks": checks, "side": side, "setup": setup,
            "signal": signal_data, "ema20_30m": ema20_30, "ema50_30m": ema50_30,
            "ema20_15m": ema20_15, "ema50_15m": ema50_15,
            "trend15_state": side15 or "NEUTRAL", "trend_context": _trend_context(trend30, side15),
            "range_position_15m": None,
            "bb_position_30m": bands30["position"] if bands30 else None,
            "bb_position_15m": bands15["position"] if bands15 else None,
            "target": target, "execution_levels": None,
            "ema9_5m": ema9_5, "ema21_5m": ema21_5,
            "ema9_1m": ema9_1, "ema21_1m": ema21_1}

def signals(c30,c15,c5,c1,now_ms=None):
    """30m bias, 15m confirmation, 5m setup, 1m timing; attach structural TP."""
    now_ms=int(time.time()*1000) if now_ms is None else int(now_ms)
    c30,c15,c5,c1=[_closed_klines(x,now_ms)[0] for x in (c30,c15,c5,c1)]
    if any(len(x)<n for x,n in zip((c30,c15,c5,c1),(55,23,22,22))):return []
    price=float(c1[-1][4]); t30,e20_30,e50_30=_trend_direction(c30,20,50)
    t15,e20_15,e50_15=_trend_direction(c15,20,50); bb30,bb15=_bollinger(c30,price=price),_bollinger(c15)
    # 30m trend remains primary. If it is neutral, use 15m trend; if both are
    # neutral, only take an extreme 30m BB location (<=35% long, >=65% short).
    if t30 in ("BUY","SELL"):
        side=t30
    elif t15 in ("BUY","SELL"):
        side=t15
    elif bb30 is not None and bb30["position"]<=0.35:
        side="BUY"
    elif bb30 is not None and bb30["position"]>=0.65:
        side="SELL"
    else:
        return []
    # 15m trend disagreement is recorded as context, not an unconditional veto.
    # The 5m completed setup and 1m directional trigger remain mandatory.
    setup,_,_,atr5=_five_minute_setup(c5,side)
    if not setup:return []
    ok,_,_,_=_one_minute_confirm(c1,side)
    if not ok:return []
    structure=_structural_target_15m(c15,side,price)
    if structure is None:return []
    # Keep the raw 15m structure here; the live engine applies actual fill size,
    # taker-fee and slippage estimates to enforce the minimum net-profit target.
    tp=structure
    if (side=="BUY" and tp<=price) or (side=="SELL" and tp>=price):return []
    ts=int(c1[-1][0])
    return [{"symbol":"BTCUSDC","side":side,"price":price,"tp":tp,"targetStructure":structure,
        "candle_close":ts,"setup":setup,"setup_id":f"{STRATEGY_VERSION}-{side}-{ts}",
        "strategy_version":STRATEGY_VERSION,
        "snapshot":{"ema20_30m":e20_30,"ema50_30m":e50_30,"ema20_15m":e20_15,"ema50_15m":e50_15,
        "trend30":t30,"trend15":t15,"bbPosition30m":bb30["position"] if bb30 else None,
        "bbPosition15m":bb15["position"] if bb15 else None,"setup5m":setup,"entryTrigger1m":True,"trend30":t30,"trend15":t15,
        "setupGrade":("STRONG" if setup in ("5M_FALSE_BREAKDOWN_RECLAIM","5M_FALSE_BREAKOUT_REJECTION","5M_BREAKOUT_RETEST") else "STANDARD"),
        "atr5_5m":atr5,"trendContext":_trend_context(t30,t15),
        "tpMode":"SINGLE_STRUCTURAL_TP_ONLY","exitMode":"TP_ONLY_NO_SL"}}]

def signal(c30,c15,c5,c1,now_ms=None):
    found=signals(c30,c15,c5,c1,now_ms=now_ms)
    return found[0] if found else None


def diagnose(c30, c15, c5, c1, now_ms=None):
    now_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    raw = [list(rows or []) for rows in (c30, c15, c5, c1)]
    filtered = [_closed_klines(rows, now_ms) for rows in raw]
    a, b, c, d = [item[0] for item in filtered]
    excluded = {tf: item[1] for tf, item in zip(("30m", "15m", "5m", "1m"), filtered)}
    evaluation = _evaluate(a, b, c, d)
    checks = evaluation["checks"]
    counts = {"30m": len(a), "15m": len(b), "5m": len(c), "1m": len(d)}
    closes = {"30m": int(a[-1][6]) if a else None,
              "15m": int(b[-1][6]) if b else None,
              "5m": int(c[-1][6]) if c else None,
              "1m": int(d[-1][6]) if d else None}
    ages = {key: (max(0, round((now_ms - value) / 1000, 1))
                  if value is not None else None) for key, value in closes.items()}
    unmet = [f"{key}：{value}" for key, value in checks.items()
             if not value.startswith("通过")]
    if evaluation.get("signal"):
        reason = "30分钟方向与1分钟触发通过，形成纯开仓候选信号"
    elif unmet:
        reason = "；".join(unmet)
    else:
        reason = evaluation.get("data_error") or "等待价格位置和反转条件"
    return {"status": "SIGNAL" if evaluation.get("signal") else "WAIT", "reason": reason, "checks": checks,
            "klineCount": counts, "formingKlinesExcluded": excluded, "candleCloseAt": closes,
            "candleAgeSeconds": ages,
            "requiredKlines": {"30m": 55, "15m": 23, "5m": 22, "1m": 22},
            "side": evaluation.get("side"), "setup": evaluation.get("setup"),
            "signalCandidate": bool(evaluation.get("signal")),
            "signalId": (evaluation.get("signal") or {}).get("setup_id"),
            "rangePosition15m": evaluation.get("range_position_15m"),
            "bollingerPosition30m": evaluation.get("bb_position_30m"),
            "trendContext": evaluation.get("trend_context"),
            "bollingerPosition15m": evaluation.get("bb_position_15m"),
            "targetPrice": evaluation.get("target"),
            "executionLevels": evaluation.get("execution_levels"),
            "ema20_30m": evaluation.get("ema20_30m"),
            "bollingerModel": "BB(20,2) soft context on 30m + 15m",
            "entryModel": "30M_BIAS_15M_CONTEXT_5M_SETUP_1M_TIMING",
            "exitMode": "TP_ONLY_NO_SL",
            "ema50_30m": evaluation.get("ema50_30m"),
            "ema20_15m": evaluation.get("ema20_15m"),
            "ema9_5m": evaluation.get("ema9_5m"),
            "ema21_5m": evaluation.get("ema21_5m"),
            "ema9_1m": evaluation.get("ema9_1m"),
            "ema21_1m": evaluation.get("ema21_1m"),
            "last1mClose": float(d[-1][4]) if d else None}


if __name__ == "__main__":
    import unittest
    unittest.main()
