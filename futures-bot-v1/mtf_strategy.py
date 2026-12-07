"""BTCUSDC SCALP V5: price-location-first entries with shared paper/live rules.

Uses the live forming Binance kline snapshots. Existing 30x / 25%-of-margin
stop rule and the $120 structural target offset are preserved.
"""
import time

STRATEGY_VERSION = "BTCUSDC_SCALP_V5"
TP_OFFSET_USD = 120.0
RANGE_LOOKBACK_15M = 32
LOW_ZONE_MAX = 0.30
HIGH_ZONE_MIN = 0.70
MIN_REWARD_RISK = 1.0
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


def _five_minute_setup(rows, side):
    """Require a rejection/reclaim near EMA9, not a late continuation breakout."""
    closes = _series(rows)
    ema9 = _ema(closes, 9)
    ema21 = _ema(closes, 21)
    volatility = _atr(rows, 14)
    if None in (ema9, ema21, volatility) or volatility <= 0:
        return None, ema9, ema21, volatility
    last = rows[-1]
    open_, high, low, close = map(float, (last[1], last[2], last[3], last[4]))
    previous = rows[-2]
    previous_close = float(previous[4])
    candle_range = max(high - low, 1e-12)
    close_position = (close - low) / candle_range
    if side == "BUY":
        touched_reclaim_zone = low <= ema9 + 0.25 * volatility
        confirmed_rejection = (close > open_ and close > previous_close
                               and close_position >= 0.60 and close > ema9)
        setup = "5M_LOW_REJECTION_RECLAIM" if touched_reclaim_zone and confirmed_rejection else None
    else:
        touched_reclaim_zone = high >= ema9 - 0.25 * volatility
        confirmed_rejection = (close < open_ and close < previous_close
                               and close_position <= 0.40 and close < ema9)
        setup = "5M_HIGH_REJECTION_RECLAIM" if touched_reclaim_zone and confirmed_rejection else None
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
        confirmed = (close > open_ and close > previous_close and close > ema9
                     and ema9 > previous_ema9 and close_position >= 0.55
                     and extension <= 1.5 * volatility)
    else:
        confirmed = (close < open_ and close < previous_close and close < ema9
                     and ema9 < previous_ema9 and close_position <= 0.45
                     and extension <= 1.5 * volatility)
    return confirmed, ema9, ema21, volatility


def execution_levels(side, entry, target, leverage=LEVERAGE,
                     loss_fraction=MARGIN_LOSS_FRACTION):
    """Return the exact configured stop and target reward/risk at a given entry."""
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
    if rr < MIN_REWARD_RISK:
        return {"valid": False, "reason": f"潜在盈亏比不足（{rr:.2f}:1，最低{MIN_REWARD_RISK:.1f}:1）",
                "stop": stop, "riskDistance": risk_distance,
                "rewardDistance": reward_distance, "rewardRisk": rr}
    return {"valid": True, "stop": stop, "riskDistance": risk_distance,
            "rewardDistance": reward_distance, "rewardRisk": rr}


def _evaluate(c30, c15, c5, c1):
    counts = {"30m": len(c30), "15m": len(c15), "5m": len(c5), "1m": len(c1)}
    minimums = {"30m": 55, "15m": max(23, RANGE_LOOKBACK_15M),
                "5m": 30, "1m": 25}
    insufficient = [f"{tf}数据不足（{counts[tf]}/{minimums[tf]}根K线）"
                    for tf in minimums if counts[tf] < minimums[tf]]
    if insufficient:
        checks = {
            "30m趋势": (f"数据不足：{counts['30m']}/{minimums['30m']}根" if counts["30m"] < minimums["30m"] else "等待计算"),
            "15m趋势确认": (f"数据不足：{counts['15m']}/{minimums['15m']}根" if counts["15m"] < minimums["15m"] else "等待价格位置"),
            "5m入场形态": (f"数据不足：{counts['5m']}/{minimums['5m']}根" if counts["5m"] < minimums["5m"] else "等待前置确认"),
            "1m入场确认": (f"数据不足：{counts['1m']}/{minimums['1m']}根" if counts["1m"] < minimums["1m"] else "等待5分钟反转"),
        }
        return {"checks": checks, "side": None, "setup": None, "signal": None,
                "data_error": "；".join(insufficient)}

    price = float(c1[-1][4])
    trend30, ema20_30, ema50_30 = _trend_direction(c30, 20, 50)
    checks = {"30m趋势": ("通过：多头环境" if trend30 == "BUY" else
                          "通过：空头环境" if trend30 == "SELL" else
                          "通过：震荡/方向不明确，按15分钟高低位判断")}

    location = _price_location(c15, price)
    if location is None:
        checks["15m趋势确认"] = "未满足：15分钟区间数据无效"
        side = None
    elif location["position"] <= LOW_ZONE_MAX:
        side = "BUY"
        checks["15m趋势确认"] = f"通过：低位区域（区间位置{location['position']:.0%}），寻找做多"
    elif location["position"] >= HIGH_ZONE_MIN:
        side = "SELL"
        checks["15m趋势确认"] = f"通过：高位区域（区间位置{location['position']:.0%}），寻找做空"
    else:
        side = None
        checks["15m趋势确认"] = f"未满足：价格处于区间中部（{location['position']:.0%}），不追单"

    # A strong opposing 30m regime is a veto; neutral regimes allow a location-based setup.
    if side is not None and trend30 is not None and trend30 != side:
        checks["15m趋势确认"] = "未满足：价格位置与30分钟主趋势冲突，暂不逆势开仓"
        side = None

    side15, ema20_15, ema50_15 = _trend_direction(c15, 20, 50)
    if side is not None and side15 is not None and side15 != side:
        checks["15m趋势确认"] += "；15分钟均线方向背离，等待反转确认"

    setup = None
    ema9_5 = ema21_5 = atr5 = None
    if side is not None:
        setup, ema9_5, ema21_5, atr5 = _five_minute_setup(c5, side)
    checks["5m入场形态"] = ("通过：" + setup if setup else
                           "未满足：等待价格触及EMA9附近并出现反转K线")

    confirmed = False
    ema9_1 = ema21_1 = atr1 = None
    if side is not None and setup:
        confirmed, ema9_1, ema21_1, atr1 = _one_minute_confirm(c1, side)
    checks["1m入场确认"] = ("通过：低位反弹动能确认" if confirmed and side == "BUY" else
                           "通过：高位回落动能确认" if confirmed and side == "SELL" else
                           "未满足：等待1分钟反转动能确认")

    signal_data = None
    target = None
    levels = None
    if side is not None and setup and confirmed and location:
        target = (location["high"] - TP_OFFSET_USD if side == "BUY"
                  else location["low"] + TP_OFFSET_USD)
        levels = execution_levels(side, price, target)
        if levels["valid"]:
            candle_time = int(c1[-1][0])
            signal_data = {
                "symbol": "BTCUSDC", "side": side, "price": price,
                "stop": levels["stop"], "tp": target,
                "distance": levels["riskDistance"],
                "candle_close": candle_time, "setup": setup,
                "setup_id": f"{STRATEGY_VERSION}-{side}-{candle_time}",
                "strategy_version": STRATEGY_VERSION,
                "snapshot": {
                    "ema20_30m": ema20_30, "ema50_30m": ema50_30,
                    "ema20_15m": ema20_15, "ema50_15m": ema50_15,
                    "trend30": trend30, "trend15": side15,
                    "rangeLow15m": location["low"], "rangeHigh15m": location["high"],
                    "rangePosition15m": location["position"], "target15m": target,
                    "stopConfigured": levels["stop"], "entry1m": price,
                    "rewardRisk": levels["rewardRisk"],
                }
            }
            checks["目标方向校验"] = f"通过：目标方向正确，预期盈亏比{levels['rewardRisk']:.2f}:1"
        else:
            checks["目标方向校验"] = "未满足：" + levels["reason"]
    elif side is not None and setup and confirmed:
        checks["目标方向校验"] = "未满足：15分钟价格区间不可用"

    return {"checks": checks, "side": side, "setup": setup, "signal": signal_data,
            "ema20_30m": ema20_30, "ema50_30m": ema50_30,
            "ema20_15m": ema20_15, "ema50_15m": ema50_15,
            "trend15_state": side15 or "NEUTRAL",
            "range_position_15m": location["position"] if location else None,
            "target": target, "execution_levels": levels,
            "ema9_5m": ema9_5, "ema21_5m": ema21_5,
            "ema9_1m": ema9_1, "ema21_1m": ema21_1}


def signal(c30, c15, c5, c1, now_ms=None):
    return _evaluate(c30, c15, c5, c1)["signal"]


def diagnose(c30, c15, c5, c1, now_ms=None):
    now_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    a, b, c, d = [list(rows or []) for rows in (c30, c15, c5, c1)]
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
            "klineCount": counts, "candleCloseAt": closes,
            "candleAgeSeconds": ages,
            "requiredKlines": {"30m": 55, "15m": RANGE_LOOKBACK_15M, "5m": 30, "1m": 25},
            "side": evaluation.get("side"), "setup": evaluation.get("setup"),
            "rangePosition15m": evaluation.get("range_position_15m"),
            "targetPrice": evaluation.get("target"),
            "executionLevels": evaluation.get("execution_levels"),
            "ema20_30m": evaluation.get("ema20_30m"),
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
