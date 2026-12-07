# AAPL Options + Survival Paper Simulator

Educational prototype only. It does not place orders or connect to a brokerage account for trading.

## What's included
- `options_paper.py`: long-call/long-put paper account with conservative bid/ask fills, fees and slippage.
- `survival_overlay.py`: runway-based risk-reduction illustration.
- `tradier_options_data.py`: read-only Tradier market-data adapter.
- `tests/`: automated unit tests.
- `.github/workflows/tests.yml`: runs tests on pushes and pull requests.

## Run locally
```bash
python -m pip install -r requirements.txt
pytest -q
```

The Tradier adapter is optional and is not needed for the tests. If you later use its read-only data features, provide a sandbox market-data token via the `TRADIER_SANDBOX_TOKEN` environment variable. Do not commit tokens or other credentials.

## Important limitations
This is a starter simulator, not a complete trading strategy or an automated runner. It does not connect AAPL stock signals to option entries, manage live orders, or schedule trades. Keep it paper-only while developing and testing.
