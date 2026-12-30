# zhorp.bot — version 2

Signal-only Bitcoin 15-minute UP/DOWN prediction dashboard. The application includes a chronological feature pipeline, a logistic-regression probability model, historical sync, grouped walk-forward validation, prediction logging, and a live dashboard. It does not connect a wallet or place trades.

## Run locally

Requires Python 3.11+.

```bash
python -m venv .venv
# macOS/Linux: source .venv/bin/activate
# Windows PowerShell: .venv\\Scripts\\Activate.ps1
pip install -r requirements.txt
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

Open http://127.0.0.1:8000. Click **Sync 30d + train**. The first sync downloads up to 30 days of Binance BTCUSDT 1-minute candles. The app trains on the resulting examples and reports 3-fold expanding chronological validation metrics. It then uses the trained model for opening and continuously refreshed predictions.

## Model design

- 18 features: 1/3/5/10/15/30-minute returns, EMA spreads, RSI, realized volatility, relative volume, taker-buy ratio, candle range, distance from market strike proxy, elapsed/remaining time, and momentum acceleration.
- Training examples are created at each minute of a 15-minute UTC bucket. The label is whether Binance BTCUSDT close at the end of the bucket is greater than or equal to the Binance candle open at the beginning.
- Validation splits by complete 15-minute market bucket, so samples from the same market cannot leak between training and test folds.
- Metrics include accuracy, Brier score, log loss, strong-signal precision at the 65% confidence threshold, and signal coverage.
- The final live model is retrained on all available historical samples after walk-forward evaluation.

## Important settlement limitation

The training labels are **Binance BTCUSDT spot proxies**, not exact Polymarket outcomes. Polymarket's individual market rules and designated reference/oracle determine settlement; the designated reference can differ from Binance spot. The app only records an actual prediction outcome when Gamma marks the prior market closed and exposes a resolved UP/DOWN outcome. The app must not treat the proxy backtest as verified Polymarket win rate.

Before risking money, collect enough live predictions and compare them against Gamma-confirmed settlements. The displayed model probability is not automatically calibrated just because it is produced by logistic regression. Check Brier score, log loss, calibration by probability bucket, fees, spreads, latency, and actual executable prices.

## API

- `GET /api/state` — dashboard state, recent candles, predictions, and accuracy ledger.
- `POST /api/history/sync?days=30` — sync 2–90 days of public Binance 1m candles.
- `POST /api/train` — grouped chronological walk-forward evaluation, then train final model.
- `GET /api/metrics` — model validation metrics and prediction ledger.
- `GET /api/backtest` — latest stored metrics.
- `WS /ws` — live state stream.

## Configuration

Copy `.env.example` to `.env` and adjust endpoints or `STRONG_THRESHOLD` if needed. No secrets are required. Keep the server private until you add authentication and deployment hardening. The default server is local-only.


## Private dashboard authentication

The dashboard now requires a password session for the homepage, API endpoints, and WebSocket feed. Before starting the service, configure both environment variables:

- `ZHORP_PASSWORD`: a long, unique dashboard password.
- `ZHORP_SECRET`: a separate random secret used to sign login sessions (use at least 32 random characters).

Example for local development (replace both values with your own; do not commit real secrets):

```bash
export ZHORP_PASSWORD='replace-with-a-long-unique-password'
export ZHORP_SECRET='replace-with-a-separate-random-secret'
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Use your hosting provider's secret/environment-variable settings for production. Never put either value in the repository or frontend. The login cookie is HTTP-only and uses Secure automatically when served over HTTPS.

The app still requires persistent storage for SQLite. If deployed with SQLite, attach a persistent disk and ensure the app data directory is stored on it. Do not use an ephemeral filesystem for the database.
