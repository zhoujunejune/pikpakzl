"""Deterministic BTCUSDC four-timeframe closed-candle entry model."""
import time

STRATEGY_VERSION = "BTCUSDC_MTF_V1"


def _num(row, index):
    return float(row[index])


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
    closes = [_num(x, 4) for x in rows]
    true_ranges = []
    for i in range(1, len(rows)):
        high, low = _num(rows[i], 2), _num(rows[i], 3)
        true_ranges.append(max(high-low, abs(high-closes[i-1]), abs(low-closes[i-1])))
    return sum(true_ranges[-period:]) / period


def _trend(rows):
    closes = [_num(x, 4) for x in rows]
    fast, slow = _ema(closes, 21), _ema(closes, 55)
    if fast is None or slow is None:
        return None
    last = closes[-1]
    if fast > slow and last > fast:
        return "BUY", fast, slow
    if fast < slow and last < fast:
        return "SELL", fast, slow
    return None


def signal(c30, c15, c5, c1, now_ms=None):
    """30m regime -> 15m directional confirmation -> 5m setup -> 1m trigger."""
    a, b, c, d = (_closed(x, now_ms) for x in (c30, c15, c5, c1))
    if min(len(a), len(b), len(c), len(d)) < 60:
        return None
    t30, t15 = _trend(a), _trend(b)
    if not t30 or not t15 or t30[0] != t15[0]:
        return None
    side = t30[0]
    close5 = _num(c[-1], 4)
    atr5 = _atr(c)
    ema21_5 = _ema([_num(x, 4) for x in c], 21)
    if not atr5 or not ema21_5 or atr5 <= 0:
        return None

    recent5 = c[-4:]
    previous5 = c[-16:-4]
    if len(previous5) < 12:
        return None
    swing_low = min(_num(x, 3) for x in c[-6:])
    swing_high = max(_num(x, 2) for x in c[-6:])
    setup = None

    if side == "BUY":
        touched = any(_num(x, 3) <= ema21_5 + 0.30 * atr5 for x in recent5[-3:])
        if touched and close5 > ema21_5:
            setup = "EMA21_TREND_PULLBACK"
        else:
            level = max(_num(x, 2) for x in previous5)
            last5 = c[-1]
            if _num(last5, 2) > level and _num(last5, 3) <= level + 0.25 * atr5 and close5 > level:
                setup = "BREAKOUT_RETEST"
        trigger = d[-1]
        local_level = max(_num(x, 2) for x in d[-6:-1])
        confirmed = _num(trigger, 4) > local_level and _num(trigger, 4) > _num(trigger, 1)
        stop = swing_low - 0.15 * atr5
        distance = _num(trigger, 4) - stop
    else:
        touched = any(_num(x, 2) >= ema21_5 - 0.30 * atr5 for x in recent5[-3:])
        if touched and close5 < ema21_5:
            setup = "EMA21_TREND_PULLBACK"
        else:
            level = min(_num(x, 3) for x in previous5)
            last5 = c[-1]
            if _num(last5, 3) < level and _num(last5, 2) >= level - 0.25 * atr5 and close5 < level:
                setup = "BREAKOUT_RETEST"
        trigger = d[-1]
        local_level = min(_num(x, 3) for x in d[-6:-1])
        confirmed = _num(trigger, 4) < local_level and _num(trigger, 4) < _num(trigger, 1)
        stop = swing_high + 0.15 * atr5
        distance = stop - _num(trigger, 4)

    price = _num(trigger, 4)
    if setup is None or not confirmed or price <= 0 or distance <= 0:
        return None
    if not 0.0005 * price <= distance <= 0.015 * price:
        return None

    close_time = int(trigger[6])
    strength = abs(t30[1] / t30[2] - 1.0) + abs(t15[1] / t15[2] - 1.0)
    side_tag = "LONG" if side == "BUY" else "SHORT"
    return {
        "symbol": "BTCUSDC", "side": side, "price": price, "distance": distance,
        "strength": strength, "candle_close": close_time, "setup": setup,
        "setup_id": f"{STRATEGY_VERSION}-{side_tag}-{setup}-{close_time}",
        "strategy_version": STRATEGY_VERSION,
        "snapshot": {
            "trend30m": side, "ema21_30m": round(t30[1], 8), "ema55_30m": round(t30[2], 8),
            "trend15m": side, "ema21_15m": round(t15[1], 8), "ema55_15m": round(t15[2], 8),
            "ema21_5m": round(ema21_5, 8), "atr14_5m": round(atr5, 8),
            "entryTrigger1m": close_time, "localStructureLevel1m": round(local_level, 8),
            "stop": round(stop, 8), "targetR": 1.5
        }
    }
