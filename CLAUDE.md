# BGConnect

A personal diabetes data analysis platform that combines CGM, pump, and activity data into a unified dashboard with controlled variable analysis tools.

## What This App Does

- Fetches CGM and pump data from a live Nightscout instance at `nightscout.bgconnect.io`
- Provides a web dashboard for visualizing BG trends with insulin, site change, and annotation overlays
- Allows manual annotation of variables Nightscout doesn't capture (e.g. infusion site location)
- Enables correlation and segmentation analysis — e.g. "does site location affect BG outcomes?"

## Tech Stack

| Layer | Technology |
|-------|-----------|
| Backend | Python / FastAPI |
| Frontend | React + TypeScript + Recharts |
| Annotation storage | SQLite (phase 1) |
| Data backend | Nightscout REST API |
| Infrastructure | Docker Compose |
| Domain | bgconnect.io (Cloudflare DNS, DigitalOcean Droplet) |

## Project Structure

```
/
├── CLAUDE.md
├── docker-compose.yml        # local dev stack
├── deploy/                   # the app's production config: app.Dockerfile, compose project "bgconnect", .env.example, app.caddy
├── docs/                     # full project documentation
│   └── worklog/              # one file per working session; latest says where to resume
├── backend/
│   ├── main.py               # FastAPI entry point
│   ├── connectors/           # data source connectors
│   │   └── nightscout.py     # Nightscout connector (primary)
│   ├── routes/               # API route handlers
│   ├── models/               # Pydantic data models
│   ├── db/                   # SQLite annotation storage
│   └── tests/
└── frontend/
    ├── src/
    │   ├── components/       # React components
    │   ├── pages/            # page-level components
    │   └── api/              # API client
    └── public/
```

## Environment Variables

Backend reads from `.env` in the `backend/` directory:

```
NIGHTSCOUT_URL=https://nightscout.bgconnect.io
NIGHTSCOUT_API_SECRET=<secret>
APP_PASSWORD=<login password>        # single-user login (ADR-008)
SESSION_SECRET=<long random string>  # signs the session cookie
COOKIE_SECURE=false                  # local http only; leave unset in production
```

Never commit `.env` files.

## Nightscout API

Base URL: `https://nightscout.bgconnect.io/api/v1`

Authentication: header `api-secret: <sha1 hash of secret>`

Key endpoints:
- `GET /entries` — CGM readings (SGV). Params: `count`, `find[dateString][$gte]`, `find[dateString][$lte]`
- `GET /treatments` — bolus, basal, site changes, pump events. Params: `find[eventType]`, date filters
- `GET /profile` — insulin profiles (basal rates, carb ratios, ISF)
- `GET /devicestatus` — pump status, IOB, reservoir
- `POST /treatments` — create a treatment (used for annotations)

All timestamps are UTC. Nightscout's `dateString` field is local time — handle timezone carefully.

## Connector Interface

All data source connectors must implement:

```python
def fetch_glucose(user_id: str, start: datetime, end: datetime) -> List[GlucoseReading]
def fetch_insulin(user_id: str, start: datetime, end: datetime) -> List[InsulinDose]
def fetch_site_changes(user_id: str, start: datetime, end: datetime) -> List[SiteChange]
def fetch_device_status(user_id: str, start: datetime, end: datetime) -> List[DeviceStatus]
```

## Data Models (Normalized)

```python
class GlucoseReading:
    id: str
    user_id: str
    timestamp: datetime  # UTC
    value_mgdl: float
    trend: str           # flat, rising, falling, etc.
    source: str          # nightscout

class InsulinDose:
    id: str
    user_id: str
    timestamp: datetime
    dose_type: str       # bolus, basal, correction
    units: float
    duration_minutes: Optional[int]
    source: str
    metadata: dict

class SiteChange:
    id: str
    user_id: str
    timestamp: datetime
    location: Optional[str]  # annotated manually — not in Nightscout
    source: str
    notes: Optional[str]

class Annotation:
    id: str
    user_id: str
    timestamp: datetime
    category: str        # exercise, illness, stress, food, site_location, other
    value: str
    notes: Optional[str]
```

## Development Conventions

- Python: type hints on all functions, Pydantic models for all API request/response shapes
- All datetimes stored and returned as UTC ISO 8601 strings
- API routes return consistent envelope: `{ data: ..., error: null }`
- Connector errors should raise `ConnectorError` with a descriptive message
- Tests live alongside source in `tests/` — use pytest with fixture data from Nightscout responses
- Frontend: functional components only, no class components
- No hardcoded credentials anywhere — always use environment variables

## Key Decisions & Context

See `docs/` for full documentation:
- `02_architecture_decisions.md` — why we made key technology choices
- `04_api_integration_notes.md` — Nightscout API details and connector interface
- `03_data_model.md` — full schema including future PostgreSQL target
- `05_development_roadmap.md` — current milestone and what's been completed

## Current Status

Infrastructure is complete and running:
- Nightscout at `nightscout.bgconnect.io` with live CGM and pump data. Nightscout is the personal health-data hub; its stack (Nightscout, MongoDB, tconnectsync) is configured in its own repo, `~/Developer/nightscout`, deployed to `/root/nightscout`. BGConnect reads it only through the REST API.
- tconnectsync syncing Tandem Source → Nightscout every 5 minutes
- Dexcom Share bridge syncing G7 CGM data automatically

- The app is live at `app.bgconnect.io` (since Dec 6, 2026). Its production config lives in `deploy/` (its own compose project, run from `/root/bgconnect` with its own `.env`). Every push to `main` deploys it: GitHub Actions builds the image, pushes it to GHCR (public) and deploys it over SSH (`.github/workflows/deploy.yml`; conventions in `~/Developer/droplet/DEPLOY.md`)
- Garmin is not in production yet (no session on the Droplet), so its panels error there
- Cross-project backlog (security, backups, housekeeping): `~/Developer/droplet/BACKLOG.md`
- Caddy runs on the Droplet host, shared by all apps; each app keeps its site file in its own repo (shared config: `~/Developer/droplet`)
- Pump data in Nightscout is complete from Dec 8, 2025 (backfilled Nov 14, 2026)

- Droplet OS updated and rebooted Dec 5, 2026 (kernel 6.8.0-155, Docker 29.10.1)

Milestones 1.1–1.5 are complete. Current priorities are listed at the top of `docs/05_development_roadmap.md`:
- the modeling pipeline walkthrough (`backend/pipeline/`)
- alongside it, Milestone 1.7: single-user hosting on `app.bgconnect.io` with an annotation form. Design is settled (ADR-008: backend-checked password, $6 Droplet, SQLite annotations). The form (`#/log`), login and production image are live, with auto-deploy on push. Left in 1.7: site change markers, data alerting. Annotations backup is a monthly manual copy to the Mac for now (reminder and next due date under "Recurring Reminders" in `docs/05_development_roadmap.md`); the automated fix is backlog D5.

See the latest file in `docs/worklog/` for where to resume.
