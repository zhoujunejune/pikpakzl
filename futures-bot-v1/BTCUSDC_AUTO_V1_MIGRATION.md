# BTCUSDC Auto Trading V1 — Migration Plan

## Scope and isolation
- Reuse the existing `futures-bot-v1/` codebase on a dedicated work branch.
- Target only Binance USDⓈ-M `BTCUSDC` perpetual for this release.
- Do not change or deploy the BTC 10-minute event-contract service, its database, app, strategy, or alerts.
- Preserve the existing live-order owner switch as OFF after every process start/restart. First live enablement must be an explicit authenticated owner action.
- No deployment or real order is part of this branch until review and acceptance tests pass.

## Requested strategy contract
- 30m: market regime and trend.
- 15m: directional confirmation.
- 5m: setup identification (trend pullback or breakout-retest).
- 1m: entry trigger.
- Main setup: trend pullback to EMA21, structure intact, then 1m local-structure break.
- Secondary setup: 5m breakout of prior range, retest/hold, then 1m confirmation.
- Long and short rules are symmetric.
- Use closed candles only. Never use an unfinished candle to make a decision.
- Record setup ID, candle close time, inputs/indicator snapshot, entry, stop, target, and strategy version.
- No signal-frequency quota; no forced trades.

## Risk contract
- Per-trade risk budget: 0.25% of the USDC wallet equity allocated to this strategy.
- Daily loss circuit breaker: 1% of start-of-day strategy equity; disable new entries, continue managing existing positions.
- Stop after two consecutive realized losing trades; manual review/reset required.
- Maximum three entries per UTC day.
- Maximum leverage: 30x, but leverage is only a margin ceiling. Position size is derived from stop distance and risk budget.
- Quantity must obey current exchange LOT_SIZE / MARKET_LOT_SIZE, tick size, min notional, available margin, isolated margin and leverage brackets.
- Reject a trade if minimum notional would force risk above budget, if stop distance is invalid, or if projected liquidation price is too close to the stop.
- Target baseline: 1.5R; all fees and estimated slippage included in risk/reward checks.

## Execution contract
- BTCUSDC is the only symbol in the live allowlist for this release.
- Do not adopt manual/pre-existing positions or orders.
- Persist an idempotent order intent before submission; reconcile by client order ID after timeouts; never blind-retry.
- Confirm actual fill quantity/average price, then place and verify exchange-hosted protective stop before any take-profit order.
- If stop placement/verification fails, immediately attempt reduce-only emergency close and latch the engine OFF for manual review.
- Reconcile position and algo orders at startup and every cycle. Restart/deploy must never arm live trading.
- One-way/hedge mode must be explicitly supported and tested, or the bot must reject unsupported mode without changing account-wide settings.
- Kill switch stops new entries; position monitoring and protective orders remain active. Emergency flatten is a separate explicit action.

## Release gates
1. Static review and unit tests for strategy, sizing, filters, risk limits, idempotency, partial fills, and recovery.
2. Historical walk-forward backtest with fees/slippage; report sample size, expectancy, drawdown and per-setup breakdown. No profitability claim based on a small sample.
3. Binance test environment / no-real-order integration tests where available.
4. Production preflight: account region/access, BTCUSDC trading permission, account mode, isolated margin, leverage bracket, wallet availability, server clock, durable journal and network reachability.
5. Human review of the exact configuration and explicit first-live-enable confirmation.
6. Deploy only to the existing Alibaba Cloud futures-bot host after its billing/service state and safe-restart conditions are confirmed. Do not modify event-contract services.

## Audit findings from existing branch
- Existing `bot.py` strategy is 5m breakout + 1h EMA, not the requested 30m/15m/5m/1m system.
- Existing global config allows multiple symbols; live engine can track multiple symbol positions. This release must scope to BTCUSDC only.
- Existing global leverage assertion and UI controls cap at 20x; must be changed consistently to a maximum of 30x, subject to exchange leverage brackets.
- Existing live sizing and account risk settings do not match the requested 0.25% per-trade / 1% daily loss / 2-loss stop / 3 trades per day.
- Existing control files and dashboard have separate paper/live paths; both must display the effective live config without exposing secrets.
- Existing live engine already has an owner-controlled live switch that is OFF at startup. Preserve and strengthen this behavior.
- The existing deployment installer writes a live-capable systemd service. It must not be run until the release gates pass.
