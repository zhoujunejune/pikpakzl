"""BTCUSDC scalp V3: 30m primary trend, 15m weighted confirmation, 5m pullback/
breakout-retest/continuation, then relaxed 1m momentum trigger. Closed candles only.
TP/SL execution is deliberately outside this module and remains unchanged.
"""
import time

STRATEGY_VERSION = "BTCUSDC_SCALP_V4"
TP_OFFSET_USD = 120.0


def _closed(rows, now_ms=None):
    now_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    if not isinstance(rows, (list, tuple)):
        return []
    return [r for r in rows if isinstance(r, (list, tuple)) and len(r) >= 7
            and int(r[6]) <= now_ms]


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


def _five_minute_setup(rows, side):
    """V4: keep the 30m/15m direction, but allow early 5m starts and shallow retests."""
    closes = _series(rows)
    ema9 = _ema(closes, 9)
    ema21 = _ema(closes, 21)
    previous_ema9 = _ema(closes[:-1], 9)
    volatility = _atr(rows, 14)
    if None in (ema9, ema21, previous_ema9, volatility) or volatility <= 0:
        return None, ema9, ema21, volatility

    last = rows[-1]
    open_, high, low, close = map(float, (last[1], last[2], last[3], last[4]))
    # EMA9/21 crossover is no longer a mandatory gate. The higher-timeframe
    # direction is already established; 5m needs directional price/slope context.
    context_ok = (close > ema21 and (ema9 > previous_ema9 or close > ema9)) if side == "BUY" else (
        close < ema21 and (ema9 < previous_ema9 or close < ema9))
    if not context_ok:
        return None, ema9, ema21, volatility

    body = abs(close - open_)
    candle_range = max(high - low, 1e-12)
    body_ratio = body / candle_range
    close_position = (close - low) / candle_range

    # Shallow EMA9/EMA21 pullback: do not require price to reach EMA21 exactly.
    if side == "BUY":
        near_fast = ema9 - 0.35 * volatility <= low <= ema21 + 0.30 * volatility
        if near_fast and close > ema9 and close > open_ and close_position >= 0.52:
            return "5M_SHALLOW_PULLBACK", ema9, ema21, volatility
    else:
        near_fast = ema9 - 0.30 * volatility <= high <= ema21 + 0.35 * volatility
        if near_fast and close < ema9 and close < open_ and close_position <= 0.48:
            return "5M_SHALLOW_PULLBACK", ema9, ema21, volatility

    # Keep the completed-candle breakout/retest structure, with a shorter
    # 12-candle range and a valid retest within 1-3 closed candles.
    first_break = max(12, len(rows) - 4)
    for break_idx in range(first_break, len(rows) - 1):
        retest_idx = len(rows) - 1
        if not 1 <= retest_idx - break_idx <= 3:
            continue
        prior = rows[break_idx - 12:break_idx]
        if len(prior) < 12:
            continue
        breakout = rows[break_idx]
        retest = rows[retest_idx]
        level = (max(float(x[2]) for x in prior) if side == "BUY"
                 else min(float(x[3]) for x in prior))
        bo_close = float(breakout[4])
        rt_open, rt_high, rt_low, rt_close = map(
            float, (retest[1], retest[2], retest[3], retest[4]))
        if side == "BUY":
            valid = (bo_close > level and rt_low <= level + 0.30 * volatility
                     and rt_close > level and rt_close > rt_open
                     and rt_close > ema9)
        else:
            valid = (bo_close < level and rt_high >= level - 0.30 * volatility
                     and rt_close < level and rt_close < rt_open
                     and rt_close < ema9)
        if valid:
            return "5M_BREAKOUT_RETEST", ema9, ema21, volatility

    # Earlier trend-continuation trigger: modest body and close-location threshold.
    previous = rows[-2]
    prev_high, prev_low = float(previous[2]), float(previous[3])
    if side == "BUY":
        continuation = (close > open_ and close > ema9 and close > prev_high
                        and body_ratio >= 0.22 and close_position >= 0.55)
    else:
        continuation = (close < open_ and close < ema9 and close < prev_low
                        and body_ratio >= 0.22 and close_position <= 0.45)
    if continuation:
        return "5M_TREND_CONTINUATION", ema9, ema21, volatility
    return None, ema9, ema21, volatility


def _one_minute_confirm(rows, side):
    """V4: accept either a local breakout or a confirmed shallow EMA9 reclaim."""
    closes = _series(rows)
    ema9 = _ema(closes, 9)
    ema21 = _ema(closes, 21)
    volatility = _atr(rows, 14)
    if None in (ema9, ema21, volatility) or volatility <= 0:
        return False, ema9, ema21, volatility

    last = rows[-1]
    open_, high, low, close = map(float, (last[1], last[2], last[3], last[4]))
    previous = rows[-4:-1]
    prior_candle = rows[-2]
    if len(previous) != 3:
        return False, ema9, ema21, volatility
    body = abs(close - open_)
    candle_range = max(high - low, 1e-12)
    body_ratio = body / candle_range
    extension = abs(close - ema9)
    close_position = (close - low) / candle_range

    if side == "BUY":
        directional = close > ema9 and ema9 >= ema21 * 0.9995
        breakout = (directional and close > max(float(x[2]) for x in previous)
                    and close > open_ and body_ratio >= 0.20
                    and close_position >= 0.55)
        reclaim = (close > ema9 and close > open_
                   and float(prior_candle[3]) <= ema9 + 0.25 * volatility
                   and body_ratio >= 0.18 and close_position >= 0.55)
        confirmed = (breakout or reclaim) and extension <= 2.5 * volatility
    else:
        directional = close < ema9 and ema9 <= ema21 * 1.0005
        breakout = (directional and close < min(float(x[3]) for x in previous)
                    and close < open_ and body_ratio >= 0.20
                    and close_position <= 0.45)
        reclaim = (close < ema9 and close < open_
                   and float(prior_candle[2]) >= ema9 - 0.25 * volatility
                   and body_ratio >= 0.18 and close_position <= 0.45)
        confirmed = (breakout or reclaim) and extension <= 2.5 * volatility
    return confirmed, ema9, ema21, volatility

def _evaluate(c30, c15, c5, c1):
    counts = {"30m": len(c30), "15m": len(c15), "5m": len(c5), "1m": len(c1)}
    minimums = {"30m": 55, "15m": 23, "5m": 30, "1m": 25}
    insufficient = [f"{tf}数据不足（{counts[tf]}/{minimums[tf]}根已收盘K线）"
                    for tf in minimums if counts[tf] < minimums[tf]]
    if insufficient:
        checks = {
            "30m趋势": (f"数据不足：{counts['30m']}/{minimums['30m']}根" if counts["30m"] < minimums["30m"] else "等待计算"),
            "15m趋势确认": (f"数据不足：{counts['15m']}/{minimums['15m']}根" if counts["15m"] < minimums["15m"] else "等待30分钟方向"),
            "5m入场形态": (f"数据不足：{counts['5m']}/{minimums['5m']}根" if counts["5m"] < minimums["5m"] else "等待前置趋势确认"),
            "1m入场确认": (f"数据不足：{counts['1m']}/{minimums['1m']}根" if counts["1m"] < minimums["1m"] else "等待5分钟形态确认"),
        }
        return {"checks": checks, "side": None, "setup": None, "signal": None,
                "data_error": "；".join(insufficient)}

    side, ema20_30, ema50_30 = _trend_direction(c30, 20, 50)
    checks = {
        "30m趋势": ("通过：多头" if side == "BUY" else
                    "通过：空头" if side == "SELL" else "未满足：EMA20/EMA50方向或EMA50斜率不一致")
    }

    side15, ema20_15, _ = _trend_direction(c15, 20, 50)
    # 30m remains the directional anchor. 15m is a weighted context signal,
    # not a hard veto: aligned supports; neutral/opposed is disclosed for review.
    confirm15 = side is not None and ema20_15 is not None
    if side is None or ema20_15 is None:
        checks["15m趋势确认"] = "未满足：缺少有效15分钟趋势数据"
        trend15_state = "UNAVAILABLE"
    elif side15 == side:
        checks["15m趋势确认"] = "通过：与30分钟同向（增强确认）"
        trend15_state = "ALIGNED"
    elif side15 is None:
        checks["15m趋势确认"] = "辅助：15分钟方向不明确，不单独拦截"
        trend15_state = "NEUTRAL"
    else:
        checks["15m趋势确认"] = "辅助：15分钟与30分钟暂时背离，降低信号置信度"
        trend15_state = "OPPOSED"

    setup = None
    ema9_5 = ema21_5 = atr5 = None
    if side is not None and confirm15:
        setup, ema9_5, ema21_5, atr5 = _five_minute_setup(c5, side)
    checks["5m入场形态"] = ("通过：" + setup if setup else
                           "未满足：等待5分钟浅回踩、启动突破或趋势延续")

    confirmed = False
    ema9_1 = ema21_1 = atr1 = None
    if side is not None and confirm15 and setup:
        confirmed, ema9_1, ema21_1, atr1 = _one_minute_confirm(c1, side)
    checks["1m入场确认"] = ("通过：多头动能确认" if confirmed and side == "BUY" else
                           "通过：空头动能确认" if confirmed and side == "SELL" else
                           "未满足：等待1分钟局部突破或EMA9浅回踩反弹确认")

    signal_data = None
    if side is not None and confirm15 and setup and confirmed:
        sr = c15[-5:]
        resistance = max(float(x[2]) for x in sr)
        support = min(float(x[3]) for x in sr)
        target = resistance - TP_OFFSET_USD if side == "BUY" else support + TP_OFFSET_USD
        price = float(c1[-1][4])
        # Preserve the existing target formula; reject only a target on the wrong side.
        stop = (min(float(x[3]) for x in c5[-6:]) if side == "BUY"
                else max(float(x[2]) for x in c5[-6:]))
        target_valid = target > price if side == "BUY" else target < price
        stop_valid = stop < price if side == "BUY" else stop > price
        if target_valid and stop_valid:
            signal_data = {
                "symbol": "BTCUSDC", "side": side, "price": price,
                "stop": stop, "tp": target, "distance": abs(price - stop),
                "candle_close": int(c1[-1][6]), "setup": setup,
                "setup_id": f"{STRATEGY_VERSION}-{side}-{int(c1[-1][6])}",
                "strategy_version": STRATEGY_VERSION,
                "snapshot": {
                    "ema20_30m": ema20_30, "ema50_30m": ema50_30,
                    "ema20_15m": ema20_15, "trend15_state": trend15_state, "ema9_5m": ema9_5,
                    "ema21_5m": ema21_5, "ema9_1m": ema9_1,
                    "ema21_1m": ema21_1, "support15m": support,
                    "resistance15m": resistance, "target15m": target,
                    "stop5m_structure": stop, "entry1m": price
                }
            }
        else:
            checks["目标方向校验"] = "未满足：原有15分钟目标不在预期交易方向"

    return {"checks": checks, "side": side, "setup": setup,
            "signal": signal_data, "ema20_30m": ema20_30,
            "ema50_30m": ema50_30, "ema20_15m": ema20_15, "trend15_state": trend15_state,
            "ema9_5m": ema9_5, "ema21_5m": ema21_5,
            "ema9_1m": ema9_1, "ema21_1m": ema21_1}


def signal(c30, c15, c5, c1, now_ms=None):
    closed = [_closed(rows, now_ms) for rows in (c30, c15, c5, c1)]
    return _evaluate(*closed)["signal"]


def diagnose(c30, c15, c5, c1, now_ms=None):
    now_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    closed = [_closed(rows, now_ms) for rows in (c30, c15, c5, c1)]
    a, b, c, d = closed
    evaluation = _evaluate(*closed)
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
    if not evaluation.get("checks"):
        reason = evaluation.get("data_error") or "数据不足：四个周期需要更多已收盘K线"
    elif evaluation.get("signal"):
        reason = "四周期条件通过，形成候选信号"
    elif unmet:
        reason = "；".join(unmet)
    else:
        reason = "等待四周期条件确认"
    return {"status": "WAIT", "reason": reason, "checks": checks,
            "closedCandles": counts, "candleCloseAt": closes,
            "candleAgeSeconds": ages, "requiredClosedCandles": {"30m": 55, "15m": 23, "5m": 30, "1m": 25}, "side": evaluation.get("side"),
            "setup": evaluation.get("setup"),
            "ema20_30m": evaluation.get("ema20_30m"),
            "ema50_30m": evaluation.get("ema50_30m"),
            "ema20_15m": evaluation.get("ema20_15m"),
            "ema9_5m": evaluation.get("ema9_5m"),
            "ema21_5m": evaluation.get("ema21_5m"),
            "ema9_1m": evaluation.get("ema9_1m"),
            "ema21_1m": evaluation.get("ema21_1m"),
            "last1mClose": float(d[-1][4]) if d else None}
