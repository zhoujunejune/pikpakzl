#!/usr/bin/env python3
"""Deterministic, read-only BTCUSDC V5.6 vs V5.8 replay on Binance public klines.

Entry is modeled at the next 1m candle open. V5.8 applies the production
MAX(0.02 * ATR_5M, 0.005% * signal close) chase gate against that open.
Both versions use TP-only exits: no stop loss and no forced time exit.
An unhit TP remains open at the end of the sample and blocks later entries.
"""
import json
import sys
from bisect import bisect_left
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import mtf_strategy as strategy

BASE = "https://fapi.binance.com/fapi/v1/klines"
DAYS = 28
LIMIT = 1500
FEE_RATE = 0.0005
SLIPPAGE_RATE = 0.0002
COST_RATE = FEE_RATE + SLIPPAGE_RATE


def fetch_1m(days=DAYS):
    # Read immutable Binance fixtures retrieved through the connected market
    # data source. This avoids regional HTTP 451 restrictions in CI and makes
    # the historical sample reproducible.
    fixture_dir = HERE / "replay_data"
    fixtures = sorted(fixture_dir.glob("btcusdc_1m_*.csv"))
    if not fixtures:
        raise RuntimeError("missing BTCUSDC 1m replay fixtures")
    unique = {}
    for fixture in fixtures:
        with fixture.open("r", encoding="utf-8") as handle:
            header = next(handle, "")
            if header.strip() != "open_time,open,high,low,close,close_time":
                raise RuntimeError(f"unexpected replay fixture schema: {fixture.name}")
            for line in handle:
                parts = line.strip().split(",")
                if len(parts) != 6:
                    raise RuntimeError(f"malformed replay fixture row: {fixture.name}")
                opened, op, hi, lo, close, close_time = parts
                unique[int(opened)] = [int(opened), op, hi, lo, close, "0",
                                       int(close_time), "0", 0, "0", "0", "0"]
    rows = [unique[key] for key in sorted(unique)]
    if len(rows) < days * 24 * 60 * 0.95:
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


def collect_candidates(frames):
    one = frames["1m"]
    close_times = {
        tf: [int(row[6]) for row in frames[tf]]
        for tf in ("30m", "15m", "5m", "1m")
    }
    candidates = []
    last_signal_candle = None
    for i, candle in enumerate(one[:-1]):
        decision_ms = int(candle[6]) + 1
        current = {}
        for tf in ("30m", "15m", "5m", "1m"):
            end = bisect_left(close_times[tf], decision_ms)
            current[tf] = frames[tf][max(0, end - 100):end]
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
        next_candle = one[i + 1]
        candidates.append({
            "side": candidate["side"], "setup": candidate["setup"],
            "signal_time": int(candle[6]), "entry_time": int(next_candle[0]),
            "entry_index": i + 1, "signal_price": float(candidate["price"]),
            "entry": float(next_candle[1]), "structural_target": float(candidate["tp"]),
            "atr5": float((candidate.get("snapshot") or {}).get("atr5_5m") or 0),
            # Preserve the strategy's entry-time snapshot for research attribution.
            "snapshot": candidate.get("snapshot") or {},
        })
    return candidates


def replay(candidates, one, use_chase_gate, margin_usdc, minimum_net_profit):
    trades = []
    chase_rejected = 0
    occupied_until = -1
    for candidate in candidates:
        entry_index = candidate["entry_index"]
        if entry_index <= occupied_until:
            continue
        entry = candidate["entry"]
        signal_price = candidate["signal_price"]
        deviation = abs(entry - signal_price)
        chase_limit = max(candidate["atr5"] * 0.02, signal_price * 0.00005)
        if use_chase_gate and deviation > chase_limit:
            chase_rejected += 1
            continue

        # Match live_engine.enter(): rebase the structural distance to the
        # actual fill, then extend the target if needed to meet the $0.50
        # estimated net-profit floor. Quantity is derived from the scenario
        # margin and the configured 30x leverage.
        quantity = margin_usdc * 30.0 / entry
        distance = (candidate["structural_target"] - signal_price
                    if candidate["side"] == "BUY"
                    else signal_price - candidate["structural_target"])
        if distance <= 0:
            continue
        structural_target = (entry + distance if candidate["side"] == "BUY"
                             else entry - distance)
        cost = COST_RATE
        if candidate["side"] == "BUY":
            min_target = (minimum_net_profit / quantity + entry * (1 + cost)) / (1 - cost)
            target = max(structural_target, min_target)
        else:
            min_target = (entry * (1 - cost) - minimum_net_profit / quantity) / (1 + cost)
            target = min(structural_target, min_target)
        if target <= 0 or (candidate["side"] == "BUY" and target <= entry) or (
                candidate["side"] == "SELL" and target >= entry):
            continue

        exit_index = None
        for j in range(entry_index + 1, len(one)):
            future = one[j]
            touched = (float(future[2]) >= target if candidate["side"] == "BUY"
                       else float(future[3]) <= target)
            if touched:
                exit_index = j
                break
        if exit_index is None:
            status = "OPEN_AT_SAMPLE_END"
            occupied_until = len(one) - 1
            net = None
            exit_time = None
        else:
            status = "TP_HIT"
            occupied_until = exit_index
            net = net_per_btc(candidate["side"], entry, target) * quantity
            exit_time = int(one[exit_index][6])
        trades.append({
            **candidate, "quantity": quantity, "target": target,
            "minimumNetProfitTarget": min_target,
            "structuralTargetRebased": structural_target,
            "chaseDeviation": deviation, "chaseLimit": chase_limit,
            "status": status, "exit_time": exit_time, "net_pnl_usdc": net,
        })

    closed = [t for t in trades if t["status"] == "TP_HIT"]
    unresolved = [t for t in trades if t["status"] == "OPEN_AT_SAMPLE_END"]
    pnl = sum(t["net_pnl_usdc"] for t in closed)
    hold_minutes = [(t["exit_time"] - t["entry_time"]) / 60000 for t in closed]
    extensions = [
        abs(t["target"] - t["structuralTargetRebased"]) / t["entry"] * 100
        for t in trades
    ]
    extended_count = sum(
        1 for t in trades
        if abs(t["target"] - t["structuralTargetRebased"]) > 1e-9
    )
    return {
        "version": "V5.8" if use_chase_gate else "V5.6",
        "scenarioMarginUSDC": margin_usdc,
        "minimumNetProfitFloorUSDC": minimum_net_profit,
        "candidateSignalsAcrossSample": len(candidates),
        "chaseRejectedWhileFlat": chase_rejected,
        "executedEntries": len(trades),
        "tpHit": len(closed),
        "openAtSampleEnd": len(unresolved),
        "tpHitRateOfEntriesPct": round(len(closed) / len(trades) * 100, 2)
            if trades else None,
        "netPnlUSDC": round(pnl, 4),
        "averageNetPnlPerClosedTradeUSDC": round(pnl / len(closed), 4)
            if closed else None,
        "averageHoldingMinutes": round(sum(hold_minutes) / len(hold_minutes), 2)
            if hold_minutes else None,
        "maximumHoldingHours": round(max(hold_minutes) / 60, 2) if hold_minutes else None,
        "netFloorExtendedEntries": extended_count,
        "netFloorExtendedPct": round(extended_count / len(trades) * 100, 2)
            if trades else None,
        "averageTargetDistancePct": round(sum(
            abs(t["target"] - t["entry"]) / t["entry"] * 100 for t in trades
        ) / len(trades), 4) if trades else None,
        "averageNetFloorExtensionPct": round(
            sum(extensions) / len(extensions), 4) if extensions else None,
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
    candidates = collect_candidates(frames)
    scenarios = []
    for margin in (1.0, 5.0, 10.0):
        for profit_floor in (0.10, 0.25, 0.50):
            v56 = replay(candidates, rows, False, margin, profit_floor)
            v58 = replay(candidates, rows, True, margin, profit_floor)
            scenarios.append({
                "marginUSDC_assumption_not_account_setting": margin,
                "minimumNetProfitFloorUSDC": profit_floor,
                "V5.6": {k: v for k, v in v56.items() if k != "trades"},
                "V5.8": {k: v for k, v in v58.items() if k != "trades"},
            })
    report = {
        "symbol": "BTCUSDC", "market": "Binance USD-M perpetual",
        "sampleDaysRequested": DAYS, "oneMinuteCandles": len(rows),
        "eligibleSignalCandidates": len(candidates),
        "firstOpenTime": int(rows[0][0]), "lastCloseTime": int(rows[-1][6]),
        "feeRatePerSide": FEE_RATE, "slippageRatePerSide": SLIPPAGE_RATE,
        "leverageAssumption": 30,
        "exitModel": "TP_ONLY_NO_SL; no forced exit; unresolved positions stay open",
        "entryModel": "next 1m open; V5.8 applies production ATR chase gate",
        "targetModel": "structural target rebased to fill; sensitivity-tested against $0.10/$0.25/$0.50 estimated net-profit floors",
        "limitations": [
            "margin scenarios are sensitivities, not a read of the user's current app setting",
            "next 1m open is a proxy for live mark-price execution",
            "TP touch is inferred from 1m high/low; actual order fills may differ",
            "one open position at a time; no liquidation or funding simulation",
            "sample is short and is not a claim of long-run expectancy",
        ],
        "scenarios": scenarios,
    }
    print("HAIPAI_REPLAY_REPORT_BEGIN")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print("HAIPAI_REPLAY_REPORT_END")

if __name__ == "__main__":
    main()
