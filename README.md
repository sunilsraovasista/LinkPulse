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

The current implementation is a reviewable API + dashboard vertical slice—not a production launch.

Implemented:
- API-key-protected link creation, custom/generated slugs, HTTP(S) destination validation and duplicate-slug handling.
- Public redirects with timestamp, referrer host and coarse device class; raw IP addresses are not stored.
- Protected destination/status updates and lifecycle history.
- Protected paginated link listing, summary metrics and per-link click statistics.
- 7–90-day UTC analytics endpoint with complete daily series and aggregated top referrer hosts.
- Protected SVG QR generation for active links; requires explicitly configured public HTTPS origin (localhost HTTP only for development).
- Create/list responses include a canonical `short_url` only when `LINKPULSE_PUBLIC_BASE_URL` is a valid public HTTPS origin; the dashboard refuses to copy a guessed host when it is missing or invalid.
- Responsive dashboard at `/` and `/dashboard`: create, list, copy, inspect stats and enable/disable links.
- Admin key held in browser memory; QR preview/download and CSV export for summary, daily, device and referrer aggregates.
- SQLite local-development persistence and automated API/dashboard tests.

Not implemented yet: multi-user workspaces/roles, tenant isolation, managed PostgreSQL deployment, expiry/password links, robust bot filtering, verified business conversion events, funnels, attribution models, rate limiting and production operations. The global API key is an admin gate, not a tenant identity model. Do not use real customer data or describe conversion impact until controls and integrations are production-hardened.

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

Open `http://127.0.0.1:8000/dashboard`. The API is documented at `/docs`. Use HTTPS and a secure secret outside local development. This remains a single-admin development dashboard, not a multi-tenant production workspace.

## License

License selection is **not yet final**. Review AGPL-3.0 and Apache-2.0 trade-offs before publishing a license file.
