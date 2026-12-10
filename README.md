# AAPL Options + Survival Paper Simulator

Educational prototype only. The optional Tradier client submits simulated options and equity orders to a sandbox account only; it cannot place production orders.

## What's included
- `options_paper.py`: long-call/long-put paper account with midpoint fills, fees and slippage.
- `survival_overlay.py`: runway-based risk-reduction illustration.
- `tradier_options_data.py`: read-only Tradier sandbox market-data adapter.
- `tradier_sandbox.py`: explicit Tradier sandbox options limit-order preview and submission client.
- `tests/`: automated unit tests.
- `.github/workflows/tests.yml`: runs tests on pushes and pull requests.

## Run locally
```bash
python -m pip install -r requirements.txt
pytest -q
```

Run the paper strategy using Tradier sandbox data (NVDA by default):

```bash
TRADIER_SANDBOX_TOKEN=your_sandbox_token python paper_live_run.py
```

Choose another ticker with `--symbol`:

```bash
TRADIER_SANDBOX_TOKEN=your_sandbox_token python paper_live_run.py --symbol TSLA
```

The runner requests daily history and option chains for the selected ticker from Tradier, then evaluates the strategy and simulates any trade locally. It never submits broker orders in one-shot mode. Sandbox market data may be delayed; this is not guaranteed real-time data.

To continuously scan and submit eligible option or stock-share limit orders to your Tradier sandbox account:

```bash
export TRADIER_SANDBOX_TOKEN=your_sandbox_token
export TRADIER_SANDBOX_ACCOUNT_ID=your_sandbox_account_id
python paper_live_run.py --watch
```

Watch mode scans the 150 most liquid Nasdaq-listed stocks and ETFs, ranked by average volume, every 15 minutes. Pass `--symbol IOVA` to scan one ticker instead. The combined option/equity position and pending-order budget defaults to $100,000 (`--max-total-budget`); each individual order defaults to a $10,000 cap (`--max-order-budget`). The runner checks sandbox positions and pending orders, manages exits for existing long positions, and excludes tickers held at the start of a scan from new entries for the remainder of that scan—even if their exit fills during it. It also skips symbols with open orders and continues scanning after submitting orders. New option and stock entries start as GTC limit orders at the midpoint. Option quantity sizing and budget reservation remain conservative at the ask, even though local simulated fills use the midpoint. If a bullish call signal has no call contracts in the returned option chain, watch mode instead buys whole shares, subject to the same budget caps. It does not fall back just because returned calls fail the option-selection filters. Bearish signals do not fall back to stock purchases or short-selling.

Between scans, watch mode checks supported open limit orders every 15 seconds and adjusts each by one cent toward execution: buys move up toward the current ask, and sells move down toward the current bid. It stops at those quotes and does not cross them; an order that remains unfilled is left working at the touch and checked again. Buy-side price increases remain subject to the configured per-order and combined budget caps; a step that would exceed either cap is skipped. This applies to supported open limit orders (`buy_to_open`, `buy`, `sell_to_close`, and `sell`) for symbols in the current scan universe and symbols with open positions, including manually placed orders on those symbols—not just orders created by this program. Review open orders before starting watch mode.

Optional AI supervision is available for existing supported sandbox limit orders that remain unfilled at the current quote. Configure an OpenAI-compatible endpoint and explicitly enable the feature:

```bash
export AI_SUPERVISOR_API_KEY=your_model_api_key
export AI_SUPERVISOR_BASE_URL=https://api.openai.com/v1
export AI_SUPERVISOR_MODEL=your_model_name
python paper_live_run.py --watch --ai-supervisor
```

`AI_SUPERVISOR_BASE_URL` defaults to `https://api.openai.com/v1`. The model can recommend holding, canceling an entry, or replacing an entry/exit order, including changing its quantity. A close order cannot be canceled without a replacement. The runner rejects prices outside the current bid/ask, enforces existing account and per-order buy budgets, and caps sell quantities at the current position. Replacements are persisted locally and submitted only after the old order is confirmed canceled; missing, filled, or ambiguous orders are never replaced automatically. AI recommendations do not control strategy signals or create unrelated orders. The configured model endpoint receives the order symbol/contract, side, quantity, price, current quote, and position quantity; do not enable this feature unless that data sharing is acceptable. Model-provider API charges may apply. AI supervision is off unless `--ai-supervisor` is supplied.

To receive a weekday end-of-day email with fills, estimated realized P&L, and a separate open-position estimate, configure SMTP and the AI-compatible model, then add `--daily-email-report`:

```bash
export EMAIL_SMTP_HOST=smtp.example.com
export EMAIL_SMTP_PORT=587
export EMAIL_SMTP_USERNAME=your_email_username
export EMAIL_SMTP_PASSWORD=your_email_app_password
export EMAIL_FROM=paper@example.com
export EMAIL_TO=you@example.com
export DAILY_REPORT_TIME=16:15
export DAILY_REPORT_TIMEZONE=America/New_York
python paper_live_run.py --watch --daily-email-report
```

For implicit TLS on port 465, set `EMAIL_SMTP_USE_SSL=true`. The report is sent once per weekday after the configured local time (default 4:15 PM Eastern); numeric totals are calculated locally, while AI adds commentary and cannot change the figures. It counts fill increases observed after reporting starts, so start watch mode before the trades you want included; fills made while the process is offline may be attributed when next observed. Realized P&L is labeled incomplete if cost basis is unavailable. Email delivery and AI commentary require their respective external services; credentials are read from environment variables and are not written to report state.

Watch mode's +5%, +10%, +15%, +25%, and retracement triggers use the net return of the remaining position against its allocated original cost basis, after estimating $0.65 in option closing fees per remaining contract. It submits a day limit close at the bid when that return reaches -5%, or sells tranches at +5%, +10%, and +15% using a midpoint limit; the close order then works down toward the bid. Open positions are checked every 15 seconds between universe scans. After the remaining-position return reaches +5%, +10%, +15%, or +25%, a fall to +4%, +8%, +12%, or +22% respectively triggers a close of the remaining position. Reaching +25% arms the +22% retracement exit; it does not immediately close the remainder. Separately, after any partial sale, the runner closes the remainder if estimated total campaign P&L (including realized sale proceeds and estimated option exit fees) falls to zero or below.

Option and share quantities must be whole units. For one option contract, the whole contract is sold at +5%; for two, one is sold at +5% and the other at +15%; for three, one is sold at +5%, one at +10%, and the last is held for the +25% retracement rule. For four or more contracts, each of the first three tranches is one quarter of the original quantity rounded down, with the remainder held for the +25% rule. Limit orders may not fill at the trigger price or at all; the runner tracks pending orders and avoids submitting a duplicate close while one is outstanding. Position-exit milestones and fill tracking are persisted in the local, ignored `position_exit_state.json`; keep it while positions are open. Uncertain submissions and irreconcilable fills quarantine the affected position and do not authorize a duplicate order. These exits do not guarantee profit or cap losses.

GTC entry orders remain open until filled or cancelled. An accepted response does not guarantee a fill. Tradier may reject orders if sandbox buying power is insufficient. Long options can lose their entire premium, and stock prices can fall. This integration is sandbox-only and cannot place production orders.

For sandbox order testing, also set `TRADIER_SANDBOX_ACCOUNT_ID`. Keep both credentials out of source control. The order client always targets `https://sandbox.tradier.com/v1`; it has no production endpoint. Start with a preview:

```python
from tradier_sandbox import TradierSandbox

broker = TradierSandbox()
result = broker.preview_option_limit_order(
    symbol="NVDA",
    option_symbol="NVDA270115C00150000",
    side="buy_to_open",
    quantity=1,
    limit_price=2.50,
)
print(result)
```

Only call `submit_option_limit_order(...)` after confirming the preview and checking the contract details. That submits a simulated order to the sandbox, not the paper account in this project. The client supports `buy_to_open` and `sell_to_close` options limit orders and long-only equity limit buys and sells, with day or GTC durations. Watch mode can submit sandbox orders automatically as signals appear.

## Important limitations
This is a starter simulator, not a complete trading strategy. Automatic exits operate only in watch mode, depend on the sandbox broker's quotes and fill reporting, and are not suitable for live production trading.
