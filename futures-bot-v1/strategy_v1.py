"""Deterministic BTCUSDC multi-timeframe strategy primitives.

Pure functions only: no network, account access, order submission, or hidden state.
Input rows use Binance kline array format. Only fully closed candles are considered.
"""
from __future__ import annotations

from typing import Any


def _closed(rows: list[list[Any]]) -> list[list[Any]]:
    if len(rows) < 2:
        return []
    # The final row is treated as the currently forming candle.
    return rows[:-1]


def _ema(values: list[float], period: int) -> float:
    if len(values) < period:
        raise ValueError("not enough values for EMA")
    value = sum(values[:period]) / period
    alpha = 2.0 / (period + 1.0)
    for item in values[period:]:
        value = alpha * item + (1.0 - alpha) * value
    return value


def _atr(rows: list[list[Any]], period: int = 14) -> float:
    if len(rows) < period + 1:
        raise ValueError("not enough candles for ATR")
    closes = [float(row[4]) for row in rows]
    true_ranges = []
    for index in range(1, len(rows)):
        high, low = float(rows[index][2]), float(rows[index][3])
        true_ranges.append(max(high - low,
                               abs(high - closes[index - 1]),
                               abs(low - closes[index - 1])))
    return sum(true_ranges[-period:]) / period


def _trend(rows: list[list[Any]]) -> str | None:
    candles = _closed(rows)
    if len(candles) < 55:
        return None
    closes = [float(row[4]) for row in candles]
    fast, slow = _ema(closes, 9), _ema(closes, 21)
    baseline = _ema(closes, 50)
    last = closes[-1]
    if fast > slow > baseline and last > slow:
        return "LONG"
    if fast < slow < baseline and last < slow:
        return "SHORT"
    return None


def _entry_confirmation(rows: list[list[Any]], side: str) -> bool:
    candles = _closed(rows)
    if len(candles) < 8:
        return False
    last = candles[-1]
    previous = candles[-5:-1]
    if side == "LONG":
        return float(last[4]) > max(float(row[2]) for row in previous)
    return float(last[4]) < min(float(row[3]) for row in previous)


def _pullback_setup(rows: list[list[Any]], side: str, atr_value: float) -> bool:
    candles = _closed(rows)
    if len(candles) < 30:
        return False
    closes = [float(row[4]) for row in candles]
    ema21 = _ema(closes, 21)
    last = candles[-1]
    tolerance = 0.25 * atr_value
    if side == "LONG":
        return (float(last[3]) <= ema21 + tolerance
                and float(last[4]) > ema21
                and float(last[4]) >= float(last[1]))
    return (float(last[2]) >= ema21 - tolerance
            and float(last[4]) < ema21
            and float(last[4]) <= float(last[1]))


def _breakout_retest_setup(rows: list[list[Any]], side: str) -> bool:
    candles = _closed(rows)
    if len(candles) < 30:
        return False
    # A breakout must have occurred in one of the previous three closed bars;
    # the latest closed bar must retest and hold the broken range boundary.
    for offset in (3, 2, 1):
        breakout_index = len(candles) - 1 - offset
        history = candles[max(0, breakout_index - 12):breakout_index]
        if len(history) < 12:
            continue
        level = (max(float(row[2]) for row in history) if side == "LONG"
                 else min(float(row[3]) for row in history))
        breakout = candles[breakout_index]
        avg_volume_rows = candles[max(0, breakout_index - 20):breakout_index]
        if len(avg_volume_rows) < 20:
            continue
        avg_volume = sum(float(row[5]) for row in avg_volume_rows) / 20.0
        if avg_volume <= 0 or float(breakout[5]) < 1.3 * avg_volume:
            continue
        if side == "LONG" and float(breakout[4]) <= level:
            continue
        if side == "SHORT" and float(breakout[4]) >= level:
            continue
        retest = candles[-1]
        if side == "LONG" and float(retest[3]) <= level * 1.001 and float(retest[4]) > level:
            return True
        if side == "SHORT" and float(retest[2]) >= level * 0.999 and float(retest[4]) < level:
            return True
    return False


def evaluate(candles_30m: list[list[Any]],
             candles_15m: list[list[Any]],
             candles_5m: list[list[Any]],
             candles_1m: list[list[Any]]) -> dict[str, Any] | None:
    """Return a deterministic candidate signal or None.

    The caller must still apply freshness, exchange filters, risk sizing, account
    limits, order-book/flow checks, and live-owner authorization before trading.
    """
    trend30, trend15 = _trend(candles_30m), _trend(candles_15m)
    if not trend30 or trend30 != trend15:
        return None
    side = trend30
    c5, c1 = _closed(candles_5m), _closed(candles_1m)
    if len(c5) < 55 or len(c1) < 10:
        return None
    price = float(c5[-1][4])
    atr_value = _atr(c5)
    if price <= 0 or atr_value <= 0 or not _entry_confirmation(candles_1m, side):
        return None

    setup = None
    if _pullback_setup(candles_5m, side, atr_value):
        setup = "TREND_PULLBACK"
    elif _breakout_retest_setup(candles_5m, side):
        setup = "BREAKOUT_RETEST"
    if setup is None:
        return None

    distance = max(1.5 * atr_value, price * 0.004)
    stop = price - distance if side == "LONG" else price + distance
    target = price + 1.5 * distance if side == "LONG" else price - 1.5 * distance
    return {
        "symbol": "BTCUSDC",
        "side": "BUY" if side == "LONG" else "SELL",
        "setup": setup,
        "price": price,
        "distance": distance,
        "stop": stop,
        "target": target,
        "candle_close": int(c5[-1][6]),
        "strategy_version": "BTCUSDC_AUTO_V1",
        "strength": abs(_ema([float(row[4]) for row in _closed(candles_15m)], 9) / _ema([float(row[4]) for row in _closed(candles_15m)], 21) - 1.0),
    }
