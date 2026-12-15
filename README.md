# LinkPulse

**Open-source campaign, conversion and business-event intelligence.**

LinkPulse helps teams understand what happens after someone clicks a campaign link. It combines link management, privacy-conscious click measurement, QR campaigns, and verified downstream business events into one self-hostable analytics platform.

> **Core promise:** connect campaign touchpoints to measurable outcomes—with transparent attribution and data ownership.

## Product principles

- **Open source and self-hostable:** the core product should run on infrastructure controlled by its users, without mandatory subscriptions or artificial self-hosted limits.
- **Evidence before attribution:** clicks are not conversions. Revenue or conversion claims require verified business events.
- **Privacy by design:** data minimisation, configurable retention, consent-aware tracking, and no covert fingerprinting.
- **Portable data:** documented APIs and straightforward exports.
- **Industry-aware, not industry-locked:** a common event and funnel engine supports different business models.

## Planned capabilities

1. **Link management** — short links, custom aliases, UTM parameters, expiry, password protection, QR codes, and bulk CSV operations.
2. **Click intelligence** — aggregated campaign performance, referrers, coarse device/browser insights, bot filtering, and deduplication.
3. **Business events** — receive events such as signup, order paid, demo attended, refund, or settlement through an API, SDK, or webhook.
4. **Funnels and attribution** — configurable conversion windows and transparent attribution rules, with clear treatment of missing or unverified events.
5. **Reporting and exports** — campaign dashboards, scheduled evidence-backed reports, CSV exports, and integrations.
6. **Developer platform** — documented REST API, webhooks, and lightweight SDKs.

## Example workflows

- **Education:** campaign click → lead → demo booked → demo attended → enrolment.
- **Food delivery:** campaign click → menu view → checkout → paid order → fulfilled order.
- **Cross-border payments:** campaign click → payment initiated → authorised/failed → refund → settlement. LinkPulse is analytics infrastructure, not a payment processor.
- **Devotional services:** campaign click → service view → booking → payment → completed service.

These are illustrative workflows, not claims about integrations or verified customer pain points. Real company integrations require authorised access to their event data. Demo data must be labelled as synthetic.

## Architecture direction

- Frontend: Next.js + TypeScript
- API: Python + FastAPI
- Data: PostgreSQL
- Background processing: Redis + worker queue
- Deployment: Docker / Docker Compose
- Analytics: SQL-first event model with export-friendly reporting

Technology choices will be validated as implementation progresses.

## Development status

The current implementation is an early, reviewable API vertical slice—not a production launch.

Implemented in the active API and dashboard branch:
- API-key-protected link creation with custom or generated slugs.
- Protected link listing with click totals and pagination parameters.
- HTTP/HTTPS destination validation and duplicate-slug handling.
- Public redirects with click timestamp, referrer host and coarse device class; raw IP addresses are not stored.
- Protected per-link statistics with daily clicks, device and referrer breakdowns, and an explicit clicks-only/no-conversion status.
- Destination updates, link disable/reactivation and a protected lifecycle event history.
- Responsive admin dashboard served at `/` and `/dashboard`: create, list, copy, inspect stats and disable/reactivate links.
- Admin key is held in browser memory only; SQLite local development persistence and automated API tests.

Not implemented yet: multi-user workspaces/roles, managed PostgreSQL deployment, QR generation/management, expiry/password links, robust bot filtering, verified business conversion events, funnels, attribution models, rate limiting and production operations. The current global API key is an admin gate, not a tenant identity model. Do not use real customer data or describe conversion impact until the required controls and integrations exist.

See [Product vision](docs/PRODUCT_VISION.md), [Architecture](docs/ARCHITECTURE.md), [Roadmap](docs/ROADMAP.md), and [Security and privacy](SECURITY.md).

## Run locally

From `backend/`:

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
export LINKPULSE_ADMIN_KEY="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
uvicorn app.main:app --reload
```

Open `http://127.0.0.1:8000/dashboard`. The same service also exposes the API documented at `/docs`. Use a secure secret and HTTPS outside local development. This is still a single-admin development dashboard, not a multi-tenant production workspace.

## License

License selection is **not yet final**. Review AGPL-3.0 and Apache-2.0 trade-offs before publishing a license file.
