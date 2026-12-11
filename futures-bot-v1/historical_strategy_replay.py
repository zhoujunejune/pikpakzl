#!/usr/bin/env python3
"""Deterministic, read-only BTCUSDC V5.6 vs V5.8 replay on Binance public klines.

Entry is modeled at the next 1m candle open. V5.8 applies the production
MAX(0.02 * ATR_5M, 0.005% * signal close) chase gate against that open.
Both versions use TP-only exits: no stop loss and no forced time exit.
An unhit TP remains open at the end of the sample and blocks later entries.
"""
import json
import sys
import time
import urllib.parse
import urllib.request
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import mtf_strategy as strategy

BASE = "https://fapi.binance.com/fapi/v1/klines"
DAYS = 7
LIMIT = 1500
FEE_RATE = 0.0005
SLIPPAGE_RATE = 0.0002
COST_RATE = FEE_RATE + SLIPPAGE_RATE


def fetch_1m(days=DAYS):
    end_ms = int(time.time() * 1000)
    start_ms = end_ms - days * 86400 * 1000
    rows = []
    cursor = start_ms
    while cursor < end_ms:
        query = urllib.parse.urlencode({
            "symbol": "BTCUSDC", "interval": "1m", "startTime": cursor,
            "endTime": end_ms, "limit": LIMIT,
        })
        request = urllib.request.Request(
            BASE + "?" + query,
            headers={"User-Agent": "haipai-readonly-historical-replay/1.0"},
        )
        with urllib.request.urlopen(request, timeout=20) as response:
            batch = json.loads(response.read().decode("utf-8"))
        if not batch:
            break
        rows.extend(batch)
        cursor = int(batch[-1][0]) + 60000
        if len(batch) < LIMIT:
            break
        time.sleep(0.12)
    unique = {int(row[0]): row for row in rows}
    rows = [unique[key] for key in sorted(unique)]
    # Exclude any currently forming candle and reject gaps rather than
    # silently fabricating missing OHLC data.
    now_ms = int(time.time() * 1000)
    rows = [r for r in rows if int(r[6]) < now_ms]
    if len(rows) < 3000:
        raise RuntimeError(f"insufficient 1m history: {len(rows)} rows")
    gaps = sum(1 for a, b in zip(rows, rows[1:])
               if int(b[0]) - int(a[0]) != 60000)
    if gaps:
        raise RuntimeError(f"market data has {gaps} missing 1m intervals; replay aborted")
    return rows


def resample(rows, minutes):
    width = minutes * 60000
    groups = defaultdict(list)
    for row in rows:
        groups[(int(row[0]) // width) * width].append(row)
    result = []
    for opened in sorted(groups):
        chunk = groups[opened]
        # A frame is eligible only if every constituent 1m candle exists.
        if len(chunk) != minutes or int(chunk[0][0]) != opened:
            continue
        if any(int(row[0]) != opened + i * 60000 for i, row in enumerate(chunk)):
            continue
        first, last = chunk[0], chunk[-1]
        result.append([
            opened, first[1],
            str(max(float(x[2]) for x in chunk)),
            str(min(float(x[3]) for x in chunk)),
            last[4], str(sum(float(x[5]) for x in chunk)),
            int(last[6]), str(sum(float(x[7]) for x in chunk)),
            sum(int(x[8]) for x in chunk),
            str(sum(float(x[9]) for x in chunk)),
            str(sum(float(x[10]) for x in chunk)), "0",
        ])
    return result


def net_per_btc(side, entry, target):
    direction = 1.0 if side == "BUY" else -1.0
    gross = (target - entry) * direction
    costs = (entry + target) * COST_RATE
    return gross - costs


def replay(rows, frames, use_chase_gate):
    trades = []
    open_trade = None
    signals_seen = 0
    chase_rejected = 0
    last_signal_candle = None
    # The live engine consumes at most the latest 100 candles per timeframe.
    one = frames["1m"]
    by_open = {int(r[0]): i for i, r in enumerate(one)}
    for i, candle in enumerate(one):
        decision_ms = int(candle[6]) + 1
        if i + 1 >= len(one):
            break
        # Resolve an existing TP before considering a new signal.
        if open_trade is not None:
            for future in one[open_trade["entry_index"] + 1:i + 1]:
                if open_trade["side"] == "BUY":
                    touched = float(future[2]) >= open_trade["target"]
                else:
                    touched = float(future[3]) <= open_trade["target"]
                if touched:
                    open_trade["exit_time"] = int(future[6])
                    open_trade["exit_price"] = open_trade["target"]
                    open_trade["status"] = "TP_HIT"
                    open_trade["net_per_btc"] = net_per_btc(
                        open_trade["side"], open_trade["entry"], open_trade["target"])
                    trades.append(open_trade)
                    open_trade = None
                    break
        if open_trade is not None:
            continue
        current = {}
        for tf in ("30m", "15m", "5m", "1m"):
            eligible = [r for r in frames[tf] if int(r[6]) < decision_ms]
            current[tf] = eligible[-100:]
        if any(len(current[tf]) < n for tf, n in
               (("30m", 55), ("15m", 23), ("5m", 22), ("1m", 22))):
            continue
        found = strategy.signals(current["30m"], current["15m"],
                                 current["5m"], current["1m"],
                                 now_ms=decision_ms)
        if not found:
            continue
        candidate = found[0]
        candle_id = int(candidate["candle_close"])
        if candle_id == last_signal_candle:
            continue
        last_signal_candle = candle_id
        signals_seen += 1
        next_candle = one[i + 1]
        entry = float(next_candle[1])
        signal_price = float(candidate["price"])
        chase_limit = strategy.max_entry_deviation(candidate)
        deviation = abs(entry - signal_price)
        if use_chase_gate and (chase_limit is None or deviation > chase_limit):
            chase_rejected += 1
            continue
        target = float(candidate["tp"])
        # Entry must still be on the profitable side of the structural target.
        if (candidate["side"] == "BUY" and target <= entry) or (
                candidate["side"] == "SELL" and target >= entry):
            continue
        open_trade = {
            "side": candidate["side"], "setup": candidate["setup"],
            "signal_time": int(candle[6]), "entry_time": int(next_candle[0]),
            "entry_index": i + 1, "signal_price": signal_price,
            "entry": entry, "target": target, "chase_deviation": deviation,
            "chase_limit": chase_limit, "status": "OPEN",
        }
    if open_trade is not None:
        open_trade["status"] = "OPEN_AT_SAMPLE_END"
        open_trade["net_per_btc"] = None
        trades.append(open_trade)
    closed = [t for t in trades if t["status"] == "TP_HIT"]
    unresolved = [t for t in trades if t["status"] == "OPEN_AT_SAMPLE_END"]
    pnl = sum(t["net_per_btc"] for t in closed)
    wins = sum(1 for t in closed if t["net_per_btc"] > 0)
    losses = sum(1 for t in closed if t["net_per_btc"] < 0)
    hold_minutes = [
        (t["exit_time"] - t["entry_time"]) / 60000 for t in closed
    ]
    return {
        "version": "V5.8" if use_chase_gate else "V5.6",
        "candidateSignals": signals_seen,
        "chaseRejected": chase_rejected,
        "executedEntries": len(trades),
        "tpHit": len(closed),
        "openAtSampleEnd": len(unresolved),
        "closedWinRatePct": round(wins / len(closed) * 100, 2) if closed else None,
        "wins": wins, "losses": losses,
        "netPnlPer1BTC_USDC": round(pnl, 4),
        "averageHoldingMinutes": round(sum(hold_minutes) / len(hold_minutes), 2)
            if hold_minutes else None,
        "tpHitRateOfEntriesPct": round(len(closed) / len(trades) * 100, 2)
            if trades else None,
        "trades": trades,
    }


def main():
    rows = fetch_1m()
    frames = {
        "1m": rows,
        "5m": resample(rows, 5),
        "15m": resample(rows, 15),
        "30m": resample(rows, 30),
    }
    v56 = replay(rows, frames, False)
    v58 = replay(rows, frames, True)
    report = {
        "symbol": "BTCUSDC", "market": "Binance USD-M perpetual",
        "sampleDaysRequested": DAYS, "oneMinuteCandles": len(rows),
        "firstOpenTime": int(rows[0][0]), "lastCloseTime": int(rows[-1][6]),
        "feeRatePerSide": FEE_RATE, "slippageRatePerSide": SLIPPAGE_RATE,
        "exitModel": "TP_ONLY_NO_SL; no forced exit; unresolved positions stay open",
        "entryModel": "next 1m open; V5.8 applies production ATR chase gate",
        "limitations": [
            "next 1m open is a proxy for live mark-price execution",
            "TP touch is inferred from 1m high/low; actual order fills may differ",
            "one open position at a time; no leverage or margin liquidation simulation",
            "sample is short and is not a claim of long-run expectancy",
        ],
        "V5.6": {k: v for k, v in v56.items() if k != "trades"},
        "V5.8": {k: v for k, v in v58.items() if k != "trades"},
        "tradeDetails": {"V5.6": v56["trades"], "V5.8": v58["trades"]},
    }
    print("HAIPAI_REPLAY_REPORT_BEGIN")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print("HAIPAI_REPLAY_REPORT_END")


if __name__ == "__main__":
    main()
