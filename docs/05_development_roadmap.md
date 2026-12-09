# Development Roadmap

*BGConnect | Version 1.6 | December 2026*

## Current Priorities (set Dec 5, 2026)

The aim is an advisory tool for the user's own diabetes management: real ISF, carb ratio and basal by time of day, the effect of context such as site location, exercise and sleep, and which pump profile to activate.

1. **Cleanup.**
   - ✓ Deleted `backend/data/`, the local health-data cache that broke ADR-002 (Dec 5).
   - ✓ Droplet maintenance: updates and reboot, old backups with secrets deleted (Dec 5).
2. **Finish the modeling pipeline walkthrough, steps 2–6.**
   - ✓ ADR-002 rework so nothing writes to disk: `dataset.py` and `backtest.py` (Dec 6), and the dataset build checked end to end against Nightscout (Dec 7). Autotune was retired instead of reworked (Dec 7; reasons in `06_modeling_pipeline.md`).
   - ✓ Carbs live in the `carbs` field of `Combo Bolus` records (confirmed Dec 6).
   - ✓ Site Change settled (Dec 6): tconnectsync's `Site Change` events are cartridge changes. Site changes without a cartridge change aren't in Tandem's data at all, so site age and location come only from the app's annotations. Correction (Dec 7): Nightscout also holds 41 `Cannula Filled` records since Dec 2025, next to 116 `Tubing Filled` (`Cartridge Filled` records are lost because Nightscout keeps one record per timestamp and type, and they share the tubing fill's time). A cannula fill may mark a site change, but not every one: there's none near the logged site changes of Dec 2 and Dec 5. Input for the site-change backfill.
   - ✓ Step 3, insulin curve (Dec 7): Humalog, 75-min peak, DIA 5 h (forced by Tandem). Extended boluses are now spread over their duration.
   - ✓ Step 4, settings (Dec 7): the dataset relies on delivered insulin only. Profile-derived columns were removed; `profile_name` is kept as approximate context, and `basal_reason` was added.
   - ✓ Step 5, autotune: retired (Dec 7).
   - ✓ Step 6, backtest: harness updated (Dec 7: per-source data lags, a fixed-profile reference model). Pump lag measured (Dec 8): median 45 min, p95 77 min; Share CGM is real time. Run on real data, Dec 8, 2025 → now, at no lag (Dec 8): nothing beats persistence yet (RMSE 28.9 / 42.7 / 55.2 mg/dL at 30 / 60 / 120 min). Two oddities checked or open: the linear-trend model's large errors (Dec 8: not a data bug; a 15-min slope barely predicts 30+ min ahead, and CGM compression lows add sudden spikes), and the settings model's low bias (open). Dataset now uses Share first for CGM, and flags compression lows (`cgm_artifact`, thresholds in `pipeline/config.py`), which the backtest doesn't score. Results in the Dec 8 worklog.
   - See `06_modeling_pipeline.md` and the latest `worklog/` entry.
3. **Personal hosting and annotations (Milestone 1.7), alongside 2.**
   - Site location can only be logged as it happens, from a phone. Every unlogged site change is lost for the site-location analysis, so this runs in parallel rather than after.
   - ✓ Design choices settled (Dec 6, ADR-008).
   - ✓ Annotation form and single-user login built and tested locally (Dec 6).
   - ✓ Production image built and tested locally (Dec 6).
   - ✓ Host-Caddy cutover done by the GeoSports migration work (Dec 6), so nothing blocks the first deploy.
   - ✓ `deploy/` is now app-only: the Nightscout stack moved to its own repo (`~/Developer/nightscout`); the app's compose project, `.env.example` and `app.caddy` are in place (Dec 6).
   - ✓ First deploy: live at `app.bgconnect.io`, auto-deploying on push to `main` (Dec 6).
   - Next: site change markers, data alerting. Open item, not blocking: backfill past site changes with heuristics (see Milestone 1.7). Garmin stays out of production for now.
   - Annotations backup: a manual copy to the Mac once a month for now (see Recurring Reminders below). The automated fix stays in the backlog (D5).
4. **Modeling.**
   - First, a forecaster that beats persistence.
   - Then settings estimation that accounts for Control-IQ feedback, and the profile recommendation.
   - The LLM layer comes last.
   - **End state (set Dec 7, 2026): 2–3 models running side by side in real time, each giving its own recommendation.** The user picks which one to follow, moment to moment. Every recommendation, and the user's choice, is logged so each model's accuracy can be assessed and refined over time.
   - **One of those models is an LLM (Claude).** It reads reports generated from the data, not raw CGM streams, plus heuristics the user provides, and gives its own recommendation. This changes the LLM's role: it's a recommender alongside the others, not only an interpretation layer on top.
   - Decisions for later, not now: where the models run in real time (the $6 Droplet's memory is tight), what the reports contain, how the heuristics are written down, the API cost, and whether health-data reports may be sent to an LLM API (ADR-002 is about storage, but the same privacy concern applies).

Later: multi-user (Phase 2), the database on the Droplet (ADR-002 option 3), and Garmin history before Jun 1.

## Recurring Reminders

### One-off, due Jan 7, 2027: stale files in `/root/nightscout` on the Droplet

- Decide whether to delete `Caddyfile`, `Caddyfile.pre-repo-2026-11-14`, `docker-compose.yml.pre-step3` and `docker-compose.yml.pre-step6`. They are rollback copies from the Dec 6 host-Caddy cutover and the Nov 14 repo move. The live config is in `~/Developer/nightscout`.
- Also there: one empty, unused anonymous Docker volume `d399b1a8…` (Feb 22). Keep `ca6de5b2…`, which belongs to the running mongo container.
- Handy to do it alongside the Jan 6 annotations backup below.

### Monthly: copy the annotations database to the Mac

- **Next due: Jan 6, 2027.** After each copy, move this date forward a month.
- **Why:** the Droplet volume `bgconnect_annotations-data` holds the only copy of the annotations, and site locations can't be reconstructed later. This manual copy stands in until the permanent fix (backlog D5 in `~/Developer/droplet/BACKLOG.md`).
- **Where it goes:** `~/Documents/bgconnect-backups/`, which Time Machine covers. Keep it out of the repo.
- **How**, one command at a time:
  1. Take a consistent snapshot inside the container. SQLite's backup API is safe while the app is running, unlike copying the live file:
     ```bash
     ssh root@167.71.110.107 "docker exec bgconnect-app python -c \"import sqlite3; s=sqlite3.connect('/data/annotations.db'); d=sqlite3.connect('/tmp/annotations-backup.db'); s.backup(d); d.close(); s.close()\""
     ```
  2. Copy the snapshot from the container to the Droplet host:
     ```bash
     ssh root@167.71.110.107 "docker cp bgconnect-app:/tmp/annotations-backup.db /root/annotations-backup.db"
     ```
  3. Copy it to the Mac, with the date in the name:
     ```bash
     mkdir -p ~/Documents/bgconnect-backups && scp root@167.71.110.107:/root/annotations-backup.db ~/Documents/bgconnect-backups/annotations-$(date +%F).db
     ```
  4. Check it opens and has the expected number of rows:
     ```bash
     sqlite3 ~/Documents/bgconnect-backups/annotations-$(date +%F).db "select count(*) from annotations;"
     ```

## ✓ Pre-Development: Infrastructure Setup — COMPLETE

*Completed February 22, 2026*

- ✓ Registered bgconnect.io on Cloudflare
- ✓ Provisioned DigitalOcean Droplet (Ubuntu 24.04, $6/month, NYC region)
- ✓ Configured DNS: nightscout.bgconnect.io and app.bgconnect.io pointing at Droplet
- ✓ Installed Docker 29.2.1 and Docker Compose v5.0.2 on Droplet
- ✓ Deployed Nightscout via Docker Compose with MongoDB
- ✓ Configured Dexcom Share bridge — CGM data confirmed flowing
- ✓ Deployed tconnectsync — pump data confirmed flowing (486 events synced on first run, polling every 5 minutes)
- ✓ Deployed Caddy reverse proxy with automatic SSL certificate for nightscout.bgconnect.io
- ✓ Verified Nightscout accessible at https://nightscout.bgconnect.io with live CGM and pump data

### Infrastructure Maintenance — Nov 14, 2026

See `docs/worklog/2026-11-14.md` for details.

- ✓ Pump data backfilled from Tandem Source:
  - Dec 8, 2025 → Feb 21, 2026 (pump CGM included, since Share wasn't set up yet)
  - Oct 1–29, 2026 (tconnectsync outage)
  - Every day since starting the Tandem now has pump data and CGM.
- ✓ tconnectsync `PROFILES` feature re-enabled. Settings history before this date is incomplete, and the user has accepted that.
- ✓ Production config moved into the repo (`deploy/`):
  - images pinned by digest
  - secrets in a gitignored `.env` on the Droplet
- [ ] Data alerting: notify when Share or pump data goes stale (moved to Milestone 1.7)
- ✓ Auto-deploy to the Droplet (done in Milestone 1.7, Dec 6; the Nightscout stack now auto-deploys from its own repo)
- ✓ Droplet OS updates and reboot (Dec 5: 95 packages, kernel 6.8.0-155, Docker 29.10.1; all services came back on their own)
- ✓ Deleted old Droplet compose backups that contained inline secrets (Dec 5)
- [ ] Backups: deprioritised for Nightscout, since nearly all its data can be re-pulled from Tandem/Dexcom. Annotations now live on the Droplet and need one. For now they're copied to the Mac by hand once a month (Recurring Reminders, above); the automated fix is backlog D5 in `~/Developer/droplet/BACKLOG.md`.

---

## Phase 1 — Personal Tool (Local, No DB)

Goal: A working local stack that fetches data from Nightscout on demand and provides a web dashboard for exploration and analysis.

### ✓ Milestone 1.1 — Project Setup — COMPLETE

*Completed March 1, 2026*

- ✓ Confirmed Garmin data access via python-garminconnect (official Garmin Health API is enterprise-only)
- ✓ Initialized Git repository and pushed to GitHub (james-mcfadden11/bgconnect)
- ✓ Defined local Docker Compose stack: FastAPI backend + Vite/React dev server
- ✓ Set up Python dependency management via requirements.txt in Docker
- ✓ Set up React + TypeScript frontend scaffolding with Vite
- ✓ Configured environment variable management (backend/.env + python-dotenv)
- ✓ Verified local stack connects to Nightscout API at nightscout.bgconnect.io

### ✓ Milestone 1.2 — Nightscout Connector — COMPLETE

*Completed March 1, 2026*

- ✓ Implemented Nightscout API client (auth, base request handling, error handling)
- ✓ Implemented connector interface: fetch_glucose, fetch_insulin, fetch_carbs, fetch_site_changes, fetch_device_status
- ✓ Implemented normalization layer (Nightscout format -> internal schema)
- ✓ Added CarbEntry model and fetch_carbs — carb data synced from Tandem via tconnectsync
- ✓ Handles Tandem-specific event types: Combo Bolus, Temp Basal, Sleep (Control-IQ)
- ✓ 33 unit tests against live fixture data — all passing
- ✓ End-to-end verified: 496 glucose readings, 523 insulin doses, 15 carb entries over 2-day window

### ✓ Milestone 1.3 — Garmin Connector — COMPLETE

*Completed March 1, 2026*

- ✓ Implemented Garmin connector using python-garminconnect (cyberjunky library)
- ✓ Implemented connector interface: fetch_activities, fetch_heart_rate, fetch_sleep, fetch_stress
- ✓ Mapped Garmin activity data to normalized activity schema
- ✓ Intraday heart rate: ~349 samples/day, every ~2 min, parsed from [[timestamp_ms, bpm], ...] format
- ✓ Written unit tests for all normalization logic (activity, heart rate, sleep, stress)
- ✓ OAuth token storage handled via ~/.garth, mounted into Docker via volume

### ✓ Milestone 1.4 — FastAPI Routes — COMPLETE

*Completed March 1, 2026*

- ✓ GET /api/glucose — normalized CGM readings for a date range
- ✓ GET /api/insulin — bolus, correction, and temp basal data for a date range
- ✓ GET /api/carbs — carb entries for a date range
- ✓ GET /api/site-changes — site change events
- ✓ GET /api/activities — Garmin activity data for a date range
- ✓ GET /api/heart-rate — intraday Garmin heart rate samples for a date range
- ✓ GET /api/annotations — manually logged annotations
- ✓ POST /api/annotations — create a new annotation (stored in SQLite)

### ✓ Milestone 1.5 — Dashboard MVP — COMPLETE

*Completed March 1, 2026*

- ✓ Combined time-series chart: BG, heart rate, and insulin boluses overlaid on a shared x-axis
- ✓ Dual Y-axis: mg/dL (left) and bpm (right)
- ✓ Reference lines at 70 mg/dL (low) and 180 mg/dL (high)
- ✓ Date selector with previous/next day navigation — supports viewing any historical day
- ✓ Chart x-axis fixed to the selected calendar day (local midnight to midnight)
- ✓ Stats summary: BG reading count, bolus count, HR sample count

Deferred to Milestone 1.6:
- [ ] Carb entry overlay on BG chart
- [ ] Site change markers on the timeline
- [ ] Manual annotation entry form (category, value, notes, timestamp)

### Milestone 1.6 — Dashboard Continued + Analysis Tools (v1)

- [ ] Carb entry overlay on BG chart
- [ ] Site change markers on the timeline
- [ ] Manual annotation entry form (category, value, notes, timestamp)
- [ ] Time-in-range summary (by day, week, month)
- [ ] Aggregate metrics (e.g. TIR) by day of the week — identify patterns like "Mondays tend to be worse"
- [ ] Segment BG data by site location — compare mean BG and TIR across locations
- [ ] Basic correlation view: select two variables (including Garmin activity variables), see scatter plot
- [ ] Export data to CSV

The annotation form and site change markers are pulled forward into Milestone 1.7.

### Milestone 1.7 — Personal Hosting + Annotations (single user)

*Added Dec 5, 2026. Runs alongside the pipeline walkthrough.*

Goal: the app at `app.bgconnect.io`, usable from a phone by the user alone, so site location and other annotations can be logged as they happen.

**Design decisions (Dec 6, 2026; see ADR-008):**
- Login: one password checked by the backend, held in `.env` on the Droplet. A successful login sets a long-lived signed cookie. Rate-limit the login route.
- Droplet: stay on the $6 plan with no swap for now, and watch memory after the app is deployed. Resize or add swap only if it gets tight.
- Annotations: the existing SQLite storage (`backend/db/`), as a file on a persistent Docker volume on the Droplet. Site-location entries are the record of site changes on their own: pump Site Change events are cartridge fills and miss site changes without a cartridge change (Dec 6).
- Hosting (updated Dec 6, with the GeoSports domain migration): Caddy now runs on the host and is shared by every app (cutover completed Dec 6). The backend serves the built frontend itself on `127.0.0.1:5001`, and the host Caddy reverse-proxies `app.bgconnect.io` to it. See the ADR-008 update.

- ✓ Manual annotation entry form, mobile-friendly (category, value, notes, timestamp), site location first (Dec 6, `#/log`; tested locally)
- [ ] Site change markers on the timeline
- [ ] Open item (Dec 7, not blocking): backfill past site changes with heuristics the user will provide. Site location can't be recovered, but the times of past site changes might be. Pump Site Change events alone aren't enough: most are tubing fills. The 41 `Cannula Filled` records (Dec 7 finding) are a candidate signal, but they miss at least the Dec 2 and Dec 5 site changes. Do this only if it starts blocking more important work.
  - The user's heuristics (Dec 7): a cannula fill is logged only when cartridge and site change together. A site change without a cartridge change usually gets a manual 0.7 U bolus. Changes happen every 3 days, about 95% at night (8–11 PM ET), otherwise mornings (7–10 AM), with occasional exceptions to handle by hand.
  - First test (Dec 7, Dec 2025 → now): 130 candidates (41 cannula fills, 89 manual 0.7 U boluses with no carbs, mostly "Standard Bolus (Override)"). Both logged site changes match a 0.7 U bolus (Dec 2 22:00 vs logged 22:16; Dec 5 22:21 vs 22:16). Recent candidates are spaced about 3 days apart, with a few extras (e.g. Dec 6 11:02, half a day after a real one). Only 61% of candidates fall at 8–11 PM, so the time window and the 3-day cadence are needed to filter them.
  - Review under way (Dec 8). Rules v3: 103 changes (43 confirmed, 60 likely). Decided: the pairs rule (a 0.7 U bolus the evening before a cannula fill is the change), G1, Jan 4, G2, and the rules for gaps of about 6 and 9 days. Open: the near-48 h boluses, G3 and mid-March (a BG over 250 mg/dL check), and the clock time for inferred changes. Then a check of the user's paper planner. Results go into the annotations table with a new `source` column. Details in `docs/worklog/2026-12-08.md`.
- ✓ Production build: a two-stage backend image (stage 1 builds the Vite frontend; FastAPI serves it at `/` next to `/api`), with no source mount and no `--reload` (Dec 6, `deploy/app.Dockerfile`; built and tested locally)
- ✓ Single-user login: backend-checked password, signed long-lived cookie, rate-limited login route (no accounts or registration; multi-user stays in Phase 2) (Dec 6; tested locally)
- ✓ Annotations SQLite file on a persistent Droplet volume (Dec 6, `bgconnect_annotations-data`, started empty)
- ✓ App compose project in `deploy/docker-compose.yml` (project `bgconnect`, run from `/root/bgconnect`, own `.env`), publishing `127.0.0.1:5001` only, annotations on the `bgconnect_annotations-data` volume (Dec 6)
- ✓ `deploy/app.caddy` (`app.bgconnect.io` → `localhost:5001`), installed by each deploy through `install-caddy-site` (Dec 6). (`nightscout.caddy` lives in the nightscout repo now.) The obsolete `deploy/Caddyfile` is gone, and the old Docker Caddy volumes were removed from the Droplet (Dec 7).
- ✓ First deploy (Dec 6, Actions run 47696059129): `.env` created on the Droplet, image pulled from GHCR, live at `https://app.bgconnect.io`
- [ ] Monitor Droplet memory after deploying the app (434 MB free before it, about 250 MB after, with the app using about 65 MB; no swap; 70–110 MB free during the Nov 14 backfill); resize or add swap if needed (backlog H4)
- ✓ Auto-deploy on push to `main` (Dec 6): GitHub Actions builds the image, pushes it to GHCR (public), deploys over SSH with this repo's own deploy key; `.env` stays on the Droplet. Kill switch: repo variable `DEPLOY_ENABLED`. See `~/Developer/droplet/DEPLOY.md`.
- [ ] Data alerting: notify when Share or pump data goes stale
- [ ] Back up annotations, now that they live on the Droplet (they can't be re-pulled; backlog D5)
- [ ] Use a read-only Nightscout token instead of the API secret (backlog S1)
- [ ] Garmin in production (decided Dec 6: not for now; backlog D2). Consider hiding the Garmin panels there.

---

## Phase 2 — Shared Tool (Hosted)

Goal: Deploy the app so other users can connect their own Nightscout instances.

### Milestone 2.1 — Multi-User Support

- [ ] Add user accounts with JWT-based session management
- [ ] Each user stores their Nightscout URL and API secret (encrypted at rest)
- [ ] All API routes and annotation storage scoped to authenticated user
- [ ] User registration and login UI

### Milestone 2.2 — Cloud Deployment

Single-user hosting, Caddy routing and auto-deploy are done in Milestone 1.7. What's left for other users:

- [ ] Hosting sized for multiple users (bigger Droplet or separate app host)
- [ ] Per-user secrets handling in production

---

## Phase 3 — Local Data Storage (Optional)

Introduce PostgreSQL if performance or offline access becomes a genuine requirement.

- [ ] Add PostgreSQL to Docker Compose
- [ ] Implement SQLAlchemy models and Alembic migrations per the data model document
- [ ] Add ingest pipeline: connector fetches from Nightscout, writes to DB
- [ ] Switch API routes to query DB instead of calling Nightscout directly
- [ ] Compliance review before accepting third-party user data

---

## [DRAFT] Analysis North Star — Personalized ISF Modeling

*This is a working concept, not yet scoped into milestones. Captured here to inform architecture decisions as the project evolves.*

The goal is a personalized, continuously updating model of insulin sensitivity (ISF) as a function of real-world variables.

Rather than looking for clean isolated events, we model every 5-minute CGM interval across the full time series. The pharmacokinetic relationships between insulin, carbs, and BG are used as the structural foundation — IOB curves, COB curves, basal activity — and ISF is treated as a parameter that varies based on contextual factors like recent activity, exercise intensity, sleep quality, time of day, and days into an infusion site.

### Pipeline

**Layer 1 — Data Assembly**
Joins CGM, pump, and Garmin data into a unified time series with consistent timestamps and no gaps.

**Layer 2 — Feature Engineering**
Computes derived variables: IOB at each timestep, COB curves, trailing activity load windows, sleep debt, site age, sensor age.

**Layer 3 — Modeling**
Fits a Bayesian or mixed-effects model where ISF is a latent variable estimated from observed BG response after accounting for all known factors. Uncertainty is explicit — the model knows what it doesn't know, and confidence tightens as data accumulates.

**Layer 4 — Output**
Surfaces actionable insights: how ISF varies by time of day, activity load, sleep quality, site location. Not just charts but concrete, personalized relationships you can act on.

### Implications for the Roadmap

Everything in Phase 1 — the Nightscout connector, Garmin integration, data model, dashboard — is infrastructure that feeds this layer. Key prerequisites before modeling work begins:

- Reliable, gap-free time series for CGM, insulin (including temp basal), and carbs
- Garmin intraday HR and activity data aligned to CGM timestamps
- Site change and annotation data to enable site-age and contextual features
- Local data storage (Phase 3) to support offline feature engineering at scale

---

## Tech Stack Summary

| Layer | Technology |
|-------|-----------|
| Backend | Python / FastAPI |
| Annotation storage (phase 1) | SQLite |
| Health data storage (phase 3) | PostgreSQL + SQLAlchemy + Alembic |
| Frontend | React + TypeScript + Recharts |
| Infrastructure | Docker Compose — DigitalOcean Droplet (bgconnect.io) |
| Domain & DNS | bgconnect.io via Cloudflare |
| SSL & Routing | Caddy on the host, shared by all apps (automatic Let's Encrypt) |
| CI/CD | GitHub Actions (phase 2) |
| Primary data backend | Nightscout REST API (nightscout.bgconnect.io) |
| Pump data bridge | tconnectsync (Tandem Source -> Nightscout) |
| CGM data bridge | Dexcom Share -> Nightscout bridge |
| Activity data | python-garminconnect (unofficial OAuth wrapper) |
