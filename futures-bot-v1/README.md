# Haipai BTCUSDC Futures Paper Bot (experimental)

A standalone Binance USDⓈ-M **BTCUSDC-only** synthetic paper engine. The active strategy uses 30m/15m/5m/1m closed candles and a fresh 50 USDC-equivalent paper ledger. It is isolated from EVENT10 and does not submit live orders. This strategy has **not** demonstrated a positive expected return. It is not connected to the older EDGE/prediction-market system.

## Status

- Alibaba Cloud runs a **paper-only** instance. Live trading is disabled and not production-certified.
- MODE=paper by default. Uses real Binance public market data for paper simulated entries/exits, including an estimated taker fee; does not simulate exchange order-book fills or slippage. Paper results may be optimistic.
- The authenticated console separately labels actual USD-M USDT and USDC futures wallet/available balances from signed read-only exchange APIs. Account data is observed at preflight and then refreshed every 120 seconds (stale if older than 300 seconds; refresh stops on 418/429/451). The same screen shows reserved USDT/USDC-equivalent *simulated* margin and realized BTCUSDC simulated PnL; there is only one simulated U wallet, not a fabricated second USDC wallet. Never print signed account balances to public workflow logs.
- MODE=live provides API integration, but should not be enabled without validating contract filters, account configuration, stop orders, recovery, journal, and Binance account/region permissions. It is **not yet production-certified**.
- Never paste exchange API secrets into GitHub or chat. Put them in Railway encrypted variables. Enable futures only, disable withdrawals, restrict IP if possible.
- Never work around Binance HTTP 451 or other geographic restrictions.

## Strategy

**Paper strategy:** BTCUSDC only. 30m EMA21/EMA55 defines the market regime; 15m EMA21/EMA55 confirms direction; 5m identifies an EMA21 trend pullback or breakout-retest; a closed 1m candle must break the preceding local five-bar structure before entry. Decisions use closed candles only and are symmetric for long/short. Stops are placed beyond the 5m setup structure with an ATR buffer; baseline take-profit is 1.5R. Per-trade risk is capped at 0.25% of simulated equity after estimated round-trip commissions and slippage. The daily loss circuit breaker is 1%; no more than three new entries per UTC day; two consecutive realized losses latch new entries OFF for manual review. No signal quota or profitability claim. A new paper-state file preserves the previous paper ledger separately. Live execution remains disarmed and is not part of this release.

## Reference configuration (not profit forecasts)

| Setting | Default | Purpose |
|---|---|---|
| PAPER_BALANCE | 50 | Fresh synthetic BTCUSDC paper wallet |
| MODE | paper | Real orders remain disabled |
| SYMBOLS | BTCUSDC | Only the BTCUSDC USDⓈ-M perpetual is evaluated |
| LEVERAGE | 30 | Maximum margin leverage, not the risk amount |
| RISK_FRACTION | 0.0025 | Maximum 0.25% equity risk per trade |
| MAX_MARGIN_FRACTION | 0.15 | Margin cap per position |
| MAX_DAILY_LOSS_FRACTION | 0.01 | Pauses new entries after 1% daily loss |
| PAPER_TAKER_FEE | 0.0005 | Estimated per-side taker fee |
| LOOP_SECONDS | 30 | Polling |
| STATE_FILE | ./futures-state.json | Must be durable for live mode |
| KILL_FILE | ./KILL | File presence halts entries, does NOT guarantee liquidation/flatten |

Live-only safeguards:
- MODE=live
- ALLOW_REAL_TRADING=I_ACCEPT_REAL_TRADING
- BINANCE_API_KEY, BINANCE_API_SECRET
- DURABLE_STORAGE_CONFIRMED=YES and absolute STATE_FILE on durable volume.
- Assumes one-way (BOTH) Binance account mode and isolated margin.
- BTCUSDC uses USDC collateral; USDT instruments use USDT. Live sizing reads the corresponding wallet. The combined loss counter models USDT/USDC near parity; do not assume a guaranteed peg. Real trading is still unverified.
- Exchange-side stop placed **before** take profit through 2026 USDT-M algo orders endpoint.
- If order state uncertain, **halts** instead of automatically repeating a live order.
- A **dedicated futures account or subaccount** is strongly preferred: this bot does not adopt pre-existing positions.
- Do not run multiple replicas or parallel bot instances against one account.
- The loop starts new positions only when the system has confirmed no existing owned position. Exceptions halt live entries until manual review.
- A one-way position with an absent stop triggers a best-effort emergency reduce-only market close. There is no guarantee this succeeds.

## Install (local only)

Run: pip install -r requirements.txt
Then: MODE=paper python bot.py

## Deployment and limitations

Do not deploy live unless an authorised human reviews and tests this implementation against Binance futures testnet. API permissions, regional restrictions, Binance symbol filters, minimum order sizes, order triggering, exchange server-side protective orders, network interruptions, partial fills and restart recovery can all prevent correct operation.

The initial version polls REST endpoints and has no live dashboard, mobile kill switch, notification system or complete accounting of all live executions/fees. Do not label it a production-ready unattended trading robot without adding those features.

Independent of leverage, with a 200 USDT wallet and a 1.5% target price risk, **3 USDT** is the approximate planned *price-based* loss per trade before fees, slippage, gaps and liquidation. 20x leverage does not make that a guaranteed maximum.

Source: [Binance USD-M trading API](https://developers.binance.com/en/docs/catalog/core-trading-derivatives-trading-usd-s-m-futures/api/rest-api/trade).

## 2026-10-18 audit (do not use live)

- Render free Singapore service `zl-futures-bot-v1-paper` deployed successfully but Binance USDT-M REST access returned **HTTP 418** with `Retry-After: 103412`. The engine now **stops** on 418/429/451; no IP rotation, repeated probing or access restriction circumvention.
- Read-only Binance futures candlesticks (2026-10-03 through 2026-10-18) were used for an **illustrative** strategy backtest with a 200 USDT starting wallet *for each symbol separately*, 10x position cap, 0.05% per-side fees and 0.03% per-side assumed adverse slippage.
- BTCUSDT: 42 closed, 14 profitable, estimated 180.40 USDT ending balance, **-19.60 USDT**.
- ETHUSDT: 53 closed, 17 profitable, estimated 173.94 USDT ending balance, **-26.06 USDT**.
- Those exploratory results are not independently audited and omit funding, liquidation, exchange order quantity constraints and some opening-bar fill complexities. They **do not establish profitability** and are a reason to **not** authorize live execution with this prototype.
- Free Render web services sleep after inactivity and discard local files on redeploy; **no durable 24/7 production order manager is possible with this exact setup**.
- No authenticated Binance futures account/permission probe was completed: the Render connector does not expose the existing secret environment variables and the separate new service does not inherit them.
