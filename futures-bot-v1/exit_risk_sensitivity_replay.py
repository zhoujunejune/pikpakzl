#!/usr/bin/env python3
"""Read-only exit-risk sensitivity replay. Does not place orders or alter live strategy."""
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import historical_strategy_replay as base


MARGIN = 5.0
LEVERAGE = 30.0
LOSS_FRACTION = 0.25
NET_FLOOR = 0.50
MAX_HOLD_MINUTES = (30, 60, 120)


def pnl(side, entry, exit_price, quantity):
    direction = 1.0 if side == "BUY" else -1.0
    gross = (exit_price - entry) * direction * quantity
    costs = (entry + exit_price) * base.COST_RATE * quantity
    return gross - costs


def stop_price(side, entry, quantity):
    # Solve for the exit price where net loss, including modeled round-trip
    # fees and slippage, equals 25% of the posted margin.
    loss = MARGIN * LOSS_FRACTION
    c = base.COST_RATE
    if side == "BUY":
        return (entry * (1 + c) - loss / quantity) / (1 - c)
    return (entry * (1 - c) + loss / quantity) / (1 + c)


def replay(candidates, one, chase, exit_mode):
    trades = []
    occupied_until = -1
    rejected = 0
    for candidate in candidates:
        i = candidate["entry_index"]
        if i <= occupied_until:
            continue
        entry = candidate["entry"]
        if chase:
            deviation = abs(entry - candidate["signal_price"])
            limit = max(candidate["atr5"] * 0.02, candidate["signal_price"] * 0.00005)
            if deviation > limit:
                rejected += 1
                continue

        qty = MARGIN * LEVERAGE / entry
        distance = (candidate["structural_target"] - candidate["signal_price"]
                    if candidate["side"] == "BUY"
                    else candidate["signal_price"] - candidate["structural_target"])
        if distance <= 0:
            continue
        structural_tp = (entry + distance if candidate["side"] == "BUY"
                         else entry - distance)
        c = base.COST_RATE
        if candidate["side"] == "BUY":
            min_tp = (NET_FLOOR / qty + entry * (1 + c)) / (1 - c)
            tp = max(structural_tp, min_tp)
        else:
            min_tp = (entry * (1 - c) - NET_FLOOR / qty) / (1 + c)
            tp = min(structural_tp, min_tp)

        sl = stop_price(candidate["side"], entry, qty)
        outcome, exit_idx, exit_px = "OPEN_AT_SAMPLE_END", None, None
        start_ms = int(candidate["entry_time"])
        for j in range(i + 1, len(one)):
            bar = one[j]
            op, hi, lo, cl = map(float, (bar[1], bar[2], bar[3], bar[4]))
            elapsed = (int(bar[0]) - start_ms) / 60000.0
            if candidate["side"] == "BUY":
                sl_hit = exit_mode != "TP_ONLY" and lo <= sl
                tp_hit = hi >= tp
                # Conservative gap handling; stop wins if both levels touched.
                if sl_hit:
                    outcome, exit_idx = "SL", j
                    exit_px = min(op, sl)
                    break
                if tp_hit:
                    outcome, exit_idx, exit_px = "TP", j, tp
                    break
            else:
                sl_hit = exit_mode != "TP_ONLY" and hi >= sl
                tp_hit = lo <= tp
                if sl_hit:
                    outcome, exit_idx = "SL", j
                    exit_px = max(op, sl)
                    break
                if tp_hit:
                    outcome, exit_idx, exit_px = "TP", j, tp
                    break

            if exit_mode in ("TIME_30M", "TIME_60M", "TIME_120M"):
                max_m = int(exit_mode.split("_")[1][:-1])
                if elapsed >= max_m:
                    outcome, exit_idx, exit_px = "TIME_EXIT", j, cl
                    break

        if exit_idx is None:
            occupied_until = len(one) - 1
            net = None
            hold = None
        else:
            occupied_until = exit_idx
            net = pnl(candidate["side"], entry, exit_px, qty)
            hold = (int(one[exit_idx][6]) - start_ms) / 60000.0

        snapshot = candidate.get("snapshot") or {}
        trades.append({
            "side": candidate["side"], "entry_time": start_ms,
            "entry": entry, "tp": tp, "sl": sl, "outcome": outcome,
            "exit_time": int(one[exit_idx][6]) if exit_idx is not None else None,
            "exit_price": exit_px, "net_pnl": net, "hold_minutes": hold,
            "setup": candidate.get("setup"),
            "trend30": snapshot.get("trend30"),
            "trend15": snapshot.get("trend15"),
            "trendContext": snapshot.get("trendContext"),
            "setupGrade": snapshot.get("setupGrade"),
            "bbPosition30m": snapshot.get("bbPosition30m"),
            "bbPosition15m": snapshot.get("bbPosition15m"),
        })

    closed = [t for t in trades if t["net_pnl"] is not None]
    wins = [t for t in closed if t["net_pnl"] > 0]
    losses = [t for t in closed if t["net_pnl"] < 0]
    total = sum(t["net_pnl"] for t in closed)
    gross_profit = sum(t["net_pnl"] for t in wins)
    gross_loss = -sum(t["net_pnl"] for t in losses)
    equity = peak = max_dd = 0.0
    for t in closed:
        equity += t["net_pnl"]
        peak = max(peak, equity)
        max_dd = max(max_dd, peak - equity)
    holds = [t["hold_minutes"] for t in closed]
    return {
        "version": "V5.8" if chase else "V5.6",
        "marginUSDC": MARGIN, "leverage": LEVERAGE,
        "netProfitFloorUSDC": NET_FLOOR, "exitMode": exit_mode,
        "entries": len(trades), "tp": sum(t["outcome"] == "TP" for t in trades),
        "sl": sum(t["outcome"] == "SL" for t in trades),
        "timeExit": sum(t["outcome"] == "TIME_EXIT" for t in trades),
        "openAtSampleEnd": sum(t["outcome"] == "OPEN_AT_SAMPLE_END" for t in trades),
        "closedTrades": len(closed),
        "winRateClosedPct": round(len(wins) / len(closed) * 100, 2) if closed else None,
        "netPnlUSDC": round(total, 4),
        "profitFactor": round(gross_profit / gross_loss, 3) if gross_loss else None,
        "maxDrawdownUSDC": round(max_dd, 4),
        "averageNetPerClosedUSDC": round(total / len(closed), 4) if closed else None,
        "averageHoldingMinutes": round(sum(holds) / len(holds), 2) if holds else None,
        "maximumHoldingHours": round(max(holds) / 60, 2) if holds else None,
        "chaseRejected": rejected,
        "tradeDiagnostics": trades,
    }



def _bb_bucket(value):
    if value is None:
        return "NA"
    value = float(value)
    if value <= 0.20:
        return "LOW_0_20"
    if value <= 0.35:
        return "LOW_MID_20_35"
    if value < 0.65:
        return "MID_35_65"
    if value < 0.80:
        return "HIGH_MID_65_80"
    return "HIGH_80_100"


def attribution(trades):
    """Descriptive, one-variable-at-a-time groups; not a fitted model."""
    closed = [t for t in trades if t["net_pnl"] is not None]
    dimensions = {
        "side": lambda t: t.get("side"),
        "setup": lambda t: t.get("setup"),
        "trend30": lambda t: t.get("trend30") or "NEUTRAL",
        "trend15": lambda t: t.get("trend15") or "NEUTRAL",
        "trendContext": lambda t: t.get("trendContext") or "UNKNOWN",
        "setupGrade": lambda t: t.get("setupGrade") or "UNKNOWN",
        "bbPosition30m": lambda t: _bb_bucket(t.get("bbPosition30m")),
        "bbPosition15m": lambda t: _bb_bucket(t.get("bbPosition15m")),
    }
    result = {}
    for dimension, getter in dimensions.items():
        groups = {}
        keys = sorted({getter(t) for t in closed}, key=str)
        for key in keys:
            subset = [t for t in closed if getter(t) == key]
            wins = sum(t["net_pnl"] > 0 for t in subset)
            gross_profit = sum(t["net_pnl"] for t in subset if t["net_pnl"] > 0)
            gross_loss = -sum(t["net_pnl"] for t in subset if t["net_pnl"] < 0)
            groups[str(key)] = {
                "closed": len(subset),
                "tp": sum(t["outcome"] == "TP" for t in subset),
                "sl": sum(t["outcome"] == "SL" for t in subset),
                "winRatePct": round(wins / len(subset) * 100, 2) if subset else None,
                "netPnlUSDC": round(sum(t["net_pnl"] for t in subset), 4),
                "profitFactor": round(gross_profit / gross_loss, 3) if gross_loss else None,
                "averageNetUSDC": round(sum(t["net_pnl"] for t in subset) / len(subset), 4) if subset else None,
            }
        result[dimension] = groups
    return result

def main():
    rows = base.fetch_1m()
    frames = {"1m": rows, "5m": base.resample(rows, 5),
              "15m": base.resample(rows, 15), "30m": base.resample(rows, 30)}
    candidates = base.collect_candidates(frames)
    results = []
    for chase in (False, True):
        results.append(replay(candidates, rows, chase, "TP_ONLY"))
        sl_result = replay(candidates, rows, chase, "SL_25PCT_MARGIN")
        sl_result["attribution"] = attribution(sl_result.pop("tradeDiagnostics"))
        results.append(sl_result)
        for minutes in MAX_HOLD_MINUTES:
            results.append(replay(candidates, rows, chase, f"TIME_{minutes}M"))
    report = {
        "symbol": "BTCUSDC", "sampleDays": base.DAYS,
        "oneMinuteCandles": len(rows), "candidateSignals": len(candidates),
        "assumptions": {
            "marginUSDC": MARGIN, "leverage": LEVERAGE,
            "lossThresholdUSDC": MARGIN * LOSS_FRACTION,
            "stopDistanceApproxPctBeforeCosts": round(LOSS_FRACTION / LEVERAGE * 100, 4),
            "roundTripFeeAndSlippageRatePerSide": base.COST_RATE,
            "sameCandleTPandSL": "SL_FIRST",
            "entry": "next 1m open; first exit check begins next 1m candle",
            "target": "structural target rebased to fill with 0.50 USDC modeled net-profit floor",
            "timeExit": "close of first 1m candle at or after threshold",
            "unresolved": "marked open; not force-settled at sample end",
        },
        "limitations": [
            "historical proxy, not actual exchange fills or private account trades",
            "no funding, liquidation, maintenance margin, or partial fills modeled",
            "stop execution gap modeled conservatively using candle open when worse than stop",
            "single position at a time; exit scenarios are research-only, not production settings",
        ],
        "diagnosticMethod": "one-variable descriptive grouping of executed SL_25PCT_MARGIN trades; no fitted model or causal claim",
        "results": results,
    }
    print("HAIPAI_EXIT_RISK_REPORT_BEGIN")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print("HAIPAI_EXIT_RISK_REPORT_END")


if __name__ == "__main__":
    main()
