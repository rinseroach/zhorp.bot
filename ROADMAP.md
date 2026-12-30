# zhorp.bot Product Roadmap

## Product direction

**Business model:** public self-serve subscriptions  
**Target price:** $9.99 USD per month  
**Access:** anyone can create an account and subscribe  
**Product:** Bitcoin 15-minute UP/DOWN market intelligence and signals  
**Execution:** signals and analytics only; no automated trading or custody of customer funds

## Phase 0 — Stabilize the private product

**Goal:** make the existing dashboard reliable before opening registration.

- [ ] Deploy the FastAPI app on a host that supports persistent storage and WebSockets.
- [ ] Configure HTTPS, secure environment variables, persistent SQLite storage for the initial private deployment, and backups.
- [ ] Verify login, session expiry, API authorization, and WebSocket authorization in a live HTTPS environment.
- [ ] Verify Binance market data, Polymarket market discovery, CLOB quote display, prediction logging, and service restart recovery.
- [ ] Add operational health checks, structured logs, and basic rate limits.
- [ ] Keep admin-only history sync and model training endpoints unavailable to ordinary users.

**Exit criteria:** the owner can use the dashboard reliably; no public signup or billing yet.

## Phase 1 — Validate signal quality

**Goal:** establish honest, reproducible evidence before selling signals.

- [ ] Store each opening prediction and each continuous update with market slug, timestamp, model version, probability, direction, and confidence.
- [ ] Capture the actual resolved Polymarket UP/DOWN outcome for each market when available.
- [ ] Report results against resolved Polymarket outcomes, not only Binance spot-price proxy labels.
- [ ] Track accuracy, coverage, calibration, sample size, and results by confidence band and elapsed time.
- [ ] Keep proxy-training performance clearly labeled as proxy performance.
- [ ] Add a minimum sample-size warning and avoid marketing claims based on tiny samples.
- [ ] Record missing or ambiguous settlements rather than guessing a winner.

**Exit criteria:** enough resolved markets exist to publish a transparent, reproducible performance report with limitations.

## Phase 2 — Public subscriber foundation

**Goal:** allow anyone to register and access the service after subscribing.

- [ ] Move from the initial SQLite setup to managed PostgreSQL before public launch.
- [ ] Add customer accounts, email verification, password reset, secure sessions, and account deletion.
- [ ] Add Stripe Checkout for a $9.99/month subscription.
- [ ] Add Stripe customer portal for payment-method updates and cancellation.
- [ ] Process signed Stripe webhooks idempotently; subscription access must be based on verified server-side subscription status, not a browser redirect.
- [ ] Gate live signals, detailed history, and subscriber features on an active entitlement.
- [ ] Define access behavior for trials if introduced later, failed payments, cancellations, refunds, and grace periods.
- [ ] Add admin tools for account lookup, subscription status, support actions, and service status.
- [ ] Add rate limiting, abuse protection, audit logs, backups, and restore testing.

**Exit criteria:** a new customer can register, pay, sign in, view subscriber content, manage billing, and cancel without owner intervention.

## Phase 3 — Public website and launch

**Goal:** explain the service clearly and acquire customers.

- [ ] Create a public landing page with product explanation, screenshots, pricing, FAQ, and signup CTA.
- [ ] Show one clear plan: **$9.99/month**. Avoid confusing tiers at launch.
- [ ] Publish Terms of Service, Privacy Policy, refund/cancellation policy, risk disclosure, and contact/support details.
- [ ] Explain that signals are informational, probabilities are model estimates, and outcomes are uncertain.
- [ ] Do not promise profits, guaranteed wins, or a specific accuracy level.
- [ ] Add onboarding that explains UP/DOWN, confidence, strong-signal threshold, and NO TRADE/WAIT states.
- [ ] Add basic analytics for visitor-to-signup, checkout conversion, churn, and support issues.

**Exit criteria:** public registration and billing work end-to-end, support and legal pages are live, and operational monitoring is active.

## Phase 4 — Improve the paid product

**Goal:** improve retention through reliability and useful analysis.

- [ ] Add configurable alerts for strong signals, with user-controlled notification settings.
- [ ] Add a subscriber performance dashboard with resolved-market outcomes and transparent sample sizes.
- [ ] Add filters for date, confidence, direction, and market status.
- [ ] Add model-version history and release notes.
- [ ] Evaluate model changes using chronological out-of-sample testing and resolved Polymarket outcomes.
- [ ] Add customer feedback and support workflows.

## Initial launch scope

The first paid release should stay deliberately small:

1. Public landing page.
2. Email/password accounts.
3. One $9.99/month Stripe subscription.
4. Live Bitcoin 15-minute signal dashboard.
5. Resolved-outcome performance history with transparent limitations.
6. Account and billing management.
7. Admin-only model training and data synchronization.

## Important technical and product guardrails

- The existing model uses Binance BTCUSDT spot candles as proxy training labels. That is not equivalent to the Polymarket oracle's resolved outcome. Do not market proxy accuracy as Polymarket win rate.
- A 65% strong-signal threshold is a model display threshold, not proof that a signal has a 65% chance of winning.
- No automatic order placement, wallet connection, or custody of customer funds is in scope.
- Do not expose the current admin training and history-sync endpoints to subscribers.
- Do not launch public paid access until authentication, authorization, billing-webhook verification, persistence, backups, monitoring, and legal disclosures have been checked.
