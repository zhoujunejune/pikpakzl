"""BTCUSDC SCALP V5.1: price-location-first entries with 15m structural targets.

Uses live Binance kline snapshots. Existing 30x / 25%-of-margin stop rule
is preserved; targets use support/resistance from the latest five 15m candles.
"""
import time

STRATEGY_VERSION = "BTCUSDC_SCALP_V5_4"
RANGE_LOOKBACK_15M = 32  # retained for existing 15m context/data requirements
TP_TARGET_LOOKBACK_15M = 5
LOW_ZONE_MAX = 0.30
HIGH_ZONE_MIN = 0.70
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

def _five_minute_setup(rows, side):
    """Scalp entry: accept reversal, pullback continuation, or local breakout."""
    closes = _series(rows)
    ema9 = _ema(closes, 9)
    ema21 = _ema(closes, 21)
    volatility = _atr(rows, 14)
    if None in (ema9, ema21, volatility) or volatility <= 0 or len(rows) < 13:
        return None, ema9, ema21, volatility
    last = rows[-1]
    open_, high, low, close = map(float, (last[1], last[2], last[3], last[4]))
    previous_close = float(rows[-2][4])
    prior = rows[-13:-1]
    local_high = max(float(row[2]) for row in prior)
    local_low = min(float(row[3]) for row in prior)
    candle_range = max(high - low, 1e-12)
    close_position = (close - low) / candle_range
    lower_wick = (min(open_, close) - low) / candle_range
    upper_wick = (high - max(open_, close)) / candle_range
    if side == "BUY":
        if low < local_low and close > local_low and close >= previous_close:
            setup = "5M_FALSE_BREAKDOWN_RECLAIM"
        elif lower_wick >= 0.18 and close_position >= 0.50 and close >= previous_close:
            setup = "5M_LOWER_WICK_REVERSAL"
        elif close > local_high and close_position >= 0.50:
            setup = "5M_LOCAL_HIGH_BREAK"
        elif close > ema9 and close >= previous_close and ema9 >= ema21:
            setup = "5M_PULLBACK_CONTINUATION"
        else:
            setup = None
    else:
        if high > local_high and close < local_high and close <= previous_close:
            setup = "5M_FALSE_BREAKOUT_REJECTION"
        elif upper_wick >= 0.18 and close_position <= 0.50 and close <= previous_close:
            setup = "5M_UPPER_WICK_REVERSAL"
        elif close < local_low and close_position <= 0.50:
            setup = "5M_LOCAL_LOW_BREAK"
        elif close < ema9 and close <= previous_close and ema9 <= ema21:
            setup = "5M_PULLBACK_CONTINUATION"
        else:
            setup = None
    return setup, ema9, ema21, volatility

def _one_minute_confirm(rows, side):
    """Confirm that the reversal is active without requiring a completed candle."""
    closes = _series(rows)
    ema9 = _ema(closes, 9)
    ema21 = _ema(closes, 21)
    previous_ema9 = _ema(closes[:-1], 9)
    volatility = _atr(rows, 14)
    if None in (ema9, ema21, previous_ema9, volatility) or volatility <= 0:
        return False, ema9, ema21, volatility
    last = rows[-1]
    open_, high, low, close = map(float, (last[1], last[2], last[3], last[4]))
    previous = rows[-2]
    previous_close = float(previous[4])
    candle_range = max(high - low, 1e-12)
    close_position = (close - low) / candle_range
    extension = abs(close - ema9)
    if side == "BUY":
        confirmed = (close > ema9 and close >= previous_close
                     and (ema9 >= previous_ema9 or close > open_)
                     and close_position >= 0.45
                     and extension <= 2.2 * volatility)
    else:
        confirmed = (close < ema9 and close <= previous_close
                     and (ema9 <= previous_ema9 or close < open_)
                     and close_position <= 0.55
                     and extension <= 2.2 * volatility)
    return confirmed, ema9, ema21, volatility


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


def _evaluate(c30, c15, c5, c1):
    counts = {"30m": len(c30), "15m": len(c15), "5m": len(c5), "1m": len(c1)}
    minimums = {"30m": 55, "15m": max(23, RANGE_LOOKBACK_15M), "5m": 30, "1m": 25}
    insufficient = [f"{tf}数据不足（{counts[tf]}/{minimums[tf]}根K线）" for tf in minimums if counts[tf] < minimums[tf]]
    if insufficient:
        checks = {
            "30m趋势": (f"数据不足：{counts['30m']}/{minimums['30m']}根" if counts["30m"] < minimums["30m"] else "等待计算"),
            "15m趋势确认": (f"数据不足：{counts['15m']}/{minimums['15m']}根" if counts["15m"] < minimums["15m"] else "等待30分钟方向"),
            "5m入场形态": (f"数据不足：{counts['5m']}/{minimums['5m']}根" if counts["5m"] < minimums["5m"] else "等待前置确认"),
            "1m入场确认": (f"数据不足：{counts['1m']}/{minimums['1m']}根" if counts["1m"] < minimums["1m"] else "等待5分钟形态"),
        }
        return {"checks": checks, "side": None, "setup": None, "signal": None, "data_error": "；".join(insufficient)}

    price = float(c1[-1][4])
    trend30, ema20_30, ema50_30 = _trend_direction(c30, 20, 50)
    side15, ema20_15, ema50_15 = _trend_direction(c15, 20, 50)
    bands30 = _bollinger(c30, price=price)
    bands15 = _bollinger(c15)
    range15 = _price_location(c15, price, lookback=TP_TARGET_LOOKBACK_15M)

    if bands30 is None:
        side, checks30 = None, "未满足：30分钟布林带数据无效"
    else:
        pos30 = bands30["position"]
        # Trend-follow first for scalping; band location is a fallback only.
        if trend30 in ("BUY", "SELL"):
            side = trend30
        elif side15 in ("BUY", "SELL"):
            side = side15
        elif pos30 <= 0.40:
            side = "BUY"
        elif pos30 >= 0.60:
            side = "SELL"
        else:
            side = "BUY" if price <= bands30["middle"] else "SELL"
        checks30 = f"通过：30分钟布林带方向参考（位置{pos30:.0%}），{'做多' if side == 'BUY' else '做空'}候选"

    checks15 = "未满足：等待30分钟方向"
    if side is not None:
        if bands15 is None:
            checks15, side = "未满足：15分钟布林带数据无效", None
        else:
            pos15 = bands15["position"]
            # 30m band-walk is context only: never veto a 1m/5m scalp entry.
            # Keep the 15m check soft so short-term price action can trigger.
            aligned = (side15 == side or
                       (side == "BUY" and pos15 <= 0.85) or
                       (side == "SELL" and pos15 >= 0.15))
            if aligned:
                checks15 = f"通过：15分钟布林带背景参考（位置{pos15:.0%}）"
            else:
                checks15 = f"放宽通过：15分钟背景暂时相反（位置{pos15:.0%}），交由5m/1m确认"

    setup = None
    ema9_5 = ema21_5 = atr5 = None
    if side is not None:
        setup, ema9_5, ema21_5, atr5 = _five_minute_setup(c5, side)
    # Permit a closed 1m momentum trigger when no textbook 5m pattern forms.
    if side is not None and setup is None:
        closes1 = _series(c1)
        e9_1 = _ema(closes1, 9)
        e21_1 = _ema(closes1, 21)
        last1 = c1[-1]
        o1, close1 = float(last1[1]), float(last1[4])
        prev1 = float(c1[-2][4])
        if e9_1 is not None and e21_1 is not None:
            if side == "BUY" and close1 > e9_1 and e9_1 >= e21_1 and close1 >= prev1 and close1 > o1:
                setup = "1M_EMA_MOMENTUM_TRIGGER"
            elif side == "SELL" and close1 < e9_1 and e9_1 <= e21_1 and close1 <= prev1 and close1 < o1:
                setup = "1M_EMA_MOMENTUM_TRIGGER"
    checks5 = "通过：" + setup if setup else "未满足：等待5分钟形态或1分钟动量触发"

    confirmed = False
    ema9_1 = ema21_1 = atr1 = None
    if side is not None and setup:
        confirmed, ema9_1, ema21_1, atr1 = _one_minute_confirm(c1, side)
    checks1 = ("通过：1分钟短线方向确认" if confirmed else
               "未满足：等待1分钟价格/EMA方向确认")
    checks = {"30m趋势": checks30, "15m趋势确认": checks15, "5m入场形态": checks5, "1m入场确认": checks1}

    signal_data = None
    target = None
    levels = None
    if side is not None and setup and confirmed and range15:
        # Set TP directly at the nearest structural level in the latest five 15m candles.
        target = _structural_target_15m(c15, side, price)
        target_source = "最近5根15m阻力位" if side == "BUY" else "最近5根15m支撑位"
        # ATR fallback prevents a missing nearby swing from suppressing entries.
        if target is None:
            risk_distance = price * MARGIN_LOSS_FRACTION / LEVERAGE
            target_distance = max((atr5 or 0.0) * 1.5, risk_distance * 1.2)
            target = price + target_distance if side == "BUY" else price - target_distance
            target_source = "5m ATR动态目标（最低1.2R）"
        levels = execution_levels(side, price, target)
        if levels["valid"]:
            candle_time = int(c1[-1][0])
            signal_data = {
                "symbol": "BTCUSDC", "side": side, "price": price,
                "stop": levels["stop"], "tp": target, "distance": levels["riskDistance"],
                "candle_close": candle_time, "setup": setup,
                "setup_id": f"{STRATEGY_VERSION}-{side}-{candle_time}",
                "strategy_version": STRATEGY_VERSION,
                "snapshot": {
                    "ema20_30m": ema20_30, "ema50_30m": ema50_30,
                    "ema20_15m": ema20_15, "ema50_15m": ema50_15,
                    "trend30": trend30, "trend15": side15,
                    "bbUpper30m": bands30["upper"], "bbMiddle30m": bands30["middle"],
                    "bbLower30m": bands30["lower"], "bbPosition30m": bands30["position"],
                    "bbUpper15m": bands15["upper"], "bbMiddle15m": bands15["middle"],
                    "bbLower15m": bands15["lower"], "bbPosition15m": bands15["position"],
                    "rangeLow15m": range15["low"], "rangeHigh15m": range15["high"],
                    "target15m": target, "targetSource": target_source,
                    "stopConfigured": levels["stop"],
                    "entry1m": price, "rewardRisk": levels["rewardRisk"],
                }
            }
            checks["目标方向校验"] = f"通过：使用{target_source}，预期盈亏比{levels['rewardRisk']:.2f}:1"
        else:
            checks["目标方向校验"] = "未满足：15分钟支撑/阻力目标仍未通过执行校验，" + levels["reason"]
    elif side is not None and setup and confirmed:
        checks["目标方向校验"] = "未满足：15分钟目标区间不可用"

    return {"checks": checks, "side": side, "setup": setup, "signal": signal_data,
            "ema20_30m": ema20_30, "ema50_30m": ema50_30,
            "ema20_15m": ema20_15, "ema50_15m": ema50_15,
            "trend15_state": side15 or "NEUTRAL",
            "range_position_15m": range15["position"] if range15 else None,
            "bb_position_30m": bands30["position"] if bands30 else None,
            "bb_position_15m": bands15["position"] if bands15 else None,
            "target": target, "execution_levels": levels,
            "ema9_5m": ema9_5, "ema21_5m": ema21_5,
            "ema9_1m": ema9_1, "ema21_1m": ema21_1}

def signal(c30, c15, c5, c1, now_ms=None):
    now_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    closed = [_closed_klines(rows, now_ms)[0] for rows in (c30, c15, c5, c1)]
    return _evaluate(*closed)["signal"]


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
        reason = "V5价格位置与四周期入场条件通过，形成候选信号"
    elif unmet:
        reason = "；".join(unmet)
    else:
        reason = evaluation.get("data_error") or "等待价格位置和反转条件"
    return {"status": "WAIT", "reason": reason, "checks": checks,
            "klineCount": counts, "formingKlinesExcluded": excluded, "candleCloseAt": closes,
            "candleAgeSeconds": ages,
            "requiredKlines": {"30m": 55, "15m": RANGE_LOOKBACK_15M, "5m": 30, "1m": 25},
            "side": evaluation.get("side"), "setup": evaluation.get("setup"),
            "rangePosition15m": evaluation.get("range_position_15m"),
            "bollingerPosition30m": evaluation.get("bb_position_30m"),
            "bollingerPosition15m": evaluation.get("bb_position_15m"),
            "targetPrice": evaluation.get("target"),
            "executionLevels": evaluation.get("execution_levels"),
            "ema20_30m": evaluation.get("ema20_30m"),
            "bollingerModel": "BB(20,2) soft context on 30m + 15m",
            "entryModel": "V5.1_INTRADAY_SCALP_RELAXED",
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
