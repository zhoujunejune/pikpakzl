"""BTCUSDC SCALP V5.1: price-location-first entries with 15m structural targets.

Uses live Binance kline snapshots. Existing 30x / 25%-of-margin stop rule
is preserved; targets use support/resistance from the latest five 15m candles.
"""
import time

STRATEGY_VERSION = "BTCUSDC_SCALP_V5_4_ENTRY_ONLY"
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


def _evaluate(c30, c15, c5, c1):
    counts = {"30m": len(c30), "15m": len(c15), "5m": len(c5), "1m": len(c1)}
    minimums = {"30m": 55, "15m": 23, "5m": 22, "1m": 22}
    insufficient = [f"{tf}数据不足（{counts[tf]}/{minimums[tf]}根K线）"
                    for tf in minimums if counts[tf] < minimums[tf]]
    if insufficient:
        checks = {
            "30m趋势": f"数据不足：{counts['30m']}/{minimums['30m']}根" if counts["30m"] < minimums["30m"] else "等待计算",
            "15m趋势确认": f"数据不足：{counts['15m']}/{minimums['15m']}根" if counts["15m"] < minimums["15m"] else "仅作背景参考",
            "5m入场形态": f"数据不足：{counts['5m']}/{minimums['5m']}根" if counts["5m"] < minimums["5m"] else "仅作辅助参考",
            "1m入场确认": f"数据不足：{counts['1m']}/{minimums['1m']}根" if counts["1m"] < minimums["1m"] else "等待入场触发",
        }
        return {"checks": checks, "side": None, "setup": None, "signal": None,
                "data_error": "；".join(insufficient)}

    price = float(c1[-1][4])
    trend30, ema20_30, ema50_30 = _trend_direction(c30, 20, 50)
    side15, ema20_15, ema50_15 = _trend_direction(c15, 20, 50)
    bands30 = _bollinger(c30, price=price)
    bands15 = _bollinger(c15)

    # 30m determines the primary bias; 15m is context. If trends are neutral,
    # use 30m Bollinger location rather than blocking the entry.
    if trend30 in ("BUY", "SELL"):
        side = trend30
        checks30 = f"通过：30分钟趋势方向 {'做多' if side == 'BUY' else '做空'}"
    elif side15 in ("BUY", "SELL"):
        side = side15
        checks30 = f"通过：30分钟趋势中性，采用15分钟方向 {'做多' if side == 'BUY' else '做空'}"
    elif bands30 is not None:
        pos30 = bands30["position"]
        side = "BUY" if price <= bands30["middle"] else "SELL"
        checks30 = f"通过：30分钟趋势中性，按布林带位置选择 {'做多' if side == 'BUY' else '做空'}（{pos30:.0%}）"
    else:
        side = None
        checks30 = "未满足：30分钟方向和布林带数据均不可用"

    if bands15 is None:
        checks15 = "15分钟布林带暂不可用（背景参考，不阻断1分钟入场）"
    else:
        pos15 = bands15["position"]
        checks15 = f"背景参考：15分钟布林带位置 {pos15:.0%}，不作为硬性开仓门槛"

    setup, ema9_5, ema21_5, atr5 = (None, None, None, None)
    if side is not None:
        setup, ema9_5, ema21_5, atr5 = _five_minute_setup(c5, side)

    # A 5m pattern is an optional label only. The actual trigger is the 1m
    # directional confirmation so a missing textbook 5m pattern cannot veto it.
    confirmed, ema9_1, ema21_1, atr1 = (False, None, None, None)
    if side is not None:
        confirmed, ema9_1, ema21_1, atr1 = _one_minute_confirm(c1, side)

    if setup:
        setup_label = setup
        checks5 = "辅助形态：" + setup
    else:
        setup_label = "1M_DIRECTIONAL_TRIGGER"
        checks5 = "5分钟未出现独立形态（仅辅助，不拦截1分钟触发）"
    checks1 = ("通过：1分钟方向动能触发" if confirmed else
               "未满足：等待1分钟收盘方向与EMA9确认")
    checks = {"30m趋势": checks30, "15m趋势确认": checks15,
              "5m入场形态": checks5, "1m入场确认": checks1}

    signal_data = None
    if side is not None and confirmed:
        candle_time = int(c1[-1][0])
        signal_data = {
            "symbol": "BTCUSDC", "side": side, "price": price,
            "candle_close": candle_time, "setup": setup_label,
            "setup_id": f"{STRATEGY_VERSION}-{side}-{candle_time}",
            "strategy_version": STRATEGY_VERSION,
            "snapshot": {
                "ema20_30m": ema20_30, "ema50_30m": ema50_30,
                "ema20_15m": ema20_15, "ema50_15m": ema50_15,
                "trend30": trend30, "trend15": side15,
                "bbPosition30m": bands30["position"] if bands30 else None,
                "bbPosition15m": bands15["position"] if bands15 else None,
                "setup5m": setup, "entryTrigger1m": True,
                "exitMode": "MANUAL_ONLY_NO_TP_SL",
            }
        }
        checks["开仓条件"] = "通过：只判断方向和1分钟触发，不计算止盈、止损或盈亏比"

    return {"checks": checks, "side": side, "setup": setup_label if confirmed else setup,
            "signal": signal_data, "ema20_30m": ema20_30, "ema50_30m": ema50_30,
            "ema20_15m": ema20_15, "ema50_15m": ema50_15,
            "trend15_state": side15 or "NEUTRAL",
            "range_position_15m": None,
            "bb_position_30m": bands30["position"] if bands30 else None,
            "bb_position_15m": bands15["position"] if bands15 else None,
            "target": None, "execution_levels": None,
            "ema9_5m": ema9_5, "ema21_5m": ema21_5,
            "ema9_1m": ema9_1, "ema21_1m": ema21_1}

def signals(c30, c15, c5, c1, now_ms=None):
    """Independently evaluate each direction; return zero, one, or two candidates."""
    now_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    rows = [_closed_klines(x, now_ms)[0] for x in (c30, c15, c5, c1)]
    c30, c15, c5, c1 = rows
    required = (55, 23, 22, 22)
    if any(len(x) < n for x, n in zip(rows, required)):
        return []
    price = float(c1[-1][4])
    trend30, e20_30, e50_30 = _trend_direction(c30, 20, 50)
    trend15, e20_15, e50_15 = _trend_direction(c15, 20, 50)
    bb30, bb15 = _bollinger(c30, price=price), _bollinger(c15)
    pos30 = bb30["position"] if bb30 else None
    out = []
    for side in ("BUY", "SELL"):
        # Trend-following is preferred; counter-trend entries are allowed only
        # at the corresponding 30m Bollinger extreme.
        if side == "BUY":
            eligible = trend30 != "SELL" or (pos30 is not None and pos30 <= LOW_ZONE_MAX)
        else:
            eligible = trend30 != "BUY" or (pos30 is not None and pos30 >= HIGH_ZONE_MIN)
        if not eligible:
            continue
        setup, _, _, _ = _five_minute_setup(c5, side)
        confirmed, _, _, _ = _one_minute_confirm(c1, side)
        if not confirmed:
            continue
        close_at = int(c1[-1][0])
        out.append({"symbol":"BTCUSDC","side":side,"price":price,
            "candle_close":close_at,"setup":setup or "1M_DIRECTIONAL_TRIGGER",
            "setup_id":f"{STRATEGY_VERSION}-{side}-{close_at}",
            "strategy_version":STRATEGY_VERSION,
            "snapshot":{"ema20_30m":e20_30,"ema50_30m":e50_30,
                "ema20_15m":e20_15,"ema50_15m":e50_15,
                "trend30":trend30,"trend15":trend15,
                "bbPosition30m":pos30,
                "bbPosition15m":bb15["position"] if bb15 else None,
                "setup5m":setup,"entryTrigger1m":True,
                "exitMode":"MANUAL_ONLY_NO_TP_SL"}})
    return out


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
        reason = "30分钟方向与1分钟触发通过，形成纯开仓候选信号"
    elif unmet:
        reason = "；".join(unmet)
    else:
        reason = evaluation.get("data_error") or "等待价格位置和反转条件"
    return {"status": "WAIT", "reason": reason, "checks": checks,
            "klineCount": counts, "formingKlinesExcluded": excluded, "candleCloseAt": closes,
            "candleAgeSeconds": ages,
            "requiredKlines": {"30m": 55, "15m": 23, "5m": 22, "1m": 22},
            "side": evaluation.get("side"), "setup": evaluation.get("setup"),
            "rangePosition15m": evaluation.get("range_position_15m"),
            "bollingerPosition30m": evaluation.get("bb_position_30m"),
            "bollingerPosition15m": evaluation.get("bb_position_15m"),
            "targetPrice": evaluation.get("target"),
            "executionLevels": evaluation.get("execution_levels"),
            "ema20_30m": evaluation.get("ema20_30m"),
            "bollingerModel": "BB(20,2) soft context on 30m + 15m",
            "entryModel": "ENTRY_ONLY_30M_15M_CONTEXT_5M_OPTIONAL_1M_TRIGGER",
            "exitMode": "MANUAL_ONLY_NO_TP_SL",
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
