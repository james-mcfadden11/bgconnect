# Architecture Decision Record (ADR)

*BGConnect | Version 1.3 | February 2026*

## ADR-001: Backend Framework — FastAPI (Python)

**Status: Accepted**

### Context
The backend needs to handle authentication and data fetching from third-party APIs, data transformation, and serve an analysis API to the frontend.

### Decision
Use FastAPI as the backend framework.

### Rationale
- Native async support suits the pattern of making external API calls
- Automatic OpenAPI/Swagger documentation aids development and onboarding
- Strong ecosystem for data analysis (pandas, numpy, scipy, statsmodels)
- OAuth2 utilities built in for future multi-user auth

---

## ADR-002: No Local Database in Phase 1

**Status: Accepted**

### Context
Adding a full database layer before core analysis features are validated adds significant complexity with little benefit at this stage.

### Decision
Phase 1 uses no local database for health data. Nightscout is the system of record. BGConnect fetches and normalizes data from Nightscout at request time. Annotations are stored in SQLite as they are user-generated data with no upstream source.

### Rationale
- Eliminates the ingest pipeline, deduplication logic, and schema migrations from the initial build
- Avoids storing PHI locally, reducing compliance exposure
- The normalization layer is identical whether data flows to a DB or directly to the API response

### Consequences
- Dashboard response times depend on Nightscout API latency
- No offline access to health data

### Future State
PostgreSQL will be introduced when local storage becomes a clear performance or functionality requirement. See `03_data_model.md` for the target schema.

### Update (Oct 31, 2026): Applies to the modeling pipeline too

The offline modeling pipeline (`backend/pipeline/`) was first built with a local cache of raw Nightscout and Garmin data in `backend/data/`. That broke this decision and wasn't discussed first. It has been reversed.

**Now:** the pipeline fetches data fresh and keeps it in memory for the length of a working session. Nothing is written to the Mac. While walking through the pipeline, work with short date windows (a few weeks) so pulls stay small and results can be checked by hand.
- `pipeline/sources.py` no longer writes to disk.
- Still to rework: `dataset.py` (saves `dataset.parquet`), `autotune.py` (reads the old raw files, writes results to `data/autotune/`), and `backtest.py` (writes to `data/backtests/`).
- The data that was in `backend/data/` was deleted on Dec 5, 2026. `autotune.py` reads raw files that no longer exist, so it won't run until it's reworked.
- **Done (Dec 7, 2026):** `dataset.py` and `backtest.py` were reworked (Dec 6). `autotune.py` was retired rather than reworked, since oref0 only works on files (see `06_modeling_pipeline.md`). Nothing in the pipeline writes to disk now.

**Planned:** a database on the DigitalOcean Droplet, next to Nightscout. This is the PostgreSQL future state above. It would also give Garmin data a permanent home, since Garmin is otherwise only reachable through an unofficial API and pulling months of it is slow and risks rate limits. Design it once the analysis shows which data and access patterns are needed.

**Alternatives considered:**
- Fetch everything fresh on every run: too many repeated Garmin pulls.
- Keep a local copy with safeguards: rejected, because it stores health data on the Mac.

---

## ADR-003: Frontend — React + TypeScript

**Status: Accepted**

### Decision
Use React with TypeScript for the frontend, with Recharts for time-series charting.

### Rationale
- TypeScript catches integration bugs at compile time
- Recharts is well-suited to time-series data visualization
- Aligns with existing JavaScript/TypeScript background

---

## ADR-004: Primary Data Backend — Nightscout

**Status: Accepted & Validated**

### Context
Tidepool was initially considered but its Tandem integration requires manual USB upload. Nightscout combined with tconnectsync provides a fully automatic pipeline for both pump and CGM data.

### Decision
Use Nightscout as the primary data backend. BGConnect reads from Nightscout's REST API.

### Validation
Nightscout is running in production at nightscout.bgconnect.io on a DigitalOcean Droplet. Both CGM and pump data are confirmed flowing automatically.

### Consequences
- Nightscout is a single-user system — multi-user requires each user to provide their own Nightscout URL and API secret
- No OAuth flow — authentication is simpler but requires users to manage their own Nightscout credentials

---

## ADR-005: Automatic Pump Data Pipeline — tconnectsync

**Status: Accepted & Validated**

### Decision
Use tconnectsync (github.com/jwoglom/tconnectsync) to automatically sync Tandem Source pump data to Nightscout. Runs as a Docker container with --auto-update flag, polling every 5 minutes.

### Validation
tconnectsync is running in production. On first run it synced 486 pump events and uploaded current insulin profiles. Polling every 5 minutes and confirmed writing to Nightscout.

### Risk
- Uses Tandem's undocumented internal APIs — could break if Tandem changes their backend
- Risk accepted — no official alternative exists for automatic sync
- tconnectsync has a track record of adapting to Tandem API changes

### Update (Nov 14, 2026): The risk materialised
- **What happened:**
  - On Oct 1, Tandem renamed an API parameter.
  - Our container was on a Jul 1 image (v3.0.0), so it crash-looped until Oct 31.
  - Upstream had fixed it the same day, in v3.0.3.
  - The gap was backfilled on Nov 14.
- **Lesson:** nothing alerted us. Data-staleness alerting is now a follow-up item.
- **Image pinning:** the image is now pinned by digest in `deploy/docker-compose.yml`. Upgrades are deliberate, so we must watch upstream for Tandem-breaking changes.
- **`--features` replaces the defaults:**
  - The Jul 4 config listed features explicitly and silently dropped `PROFILES`.
  - The command now lists every wanted feature: `BASAL BOLUS PUMP_EVENTS CGM PROFILES`.
- **Flaky Tandem endpoint:** about 1 in 6 connections from the Droplet to `source.tandemdiabetes.com` time out.
  - Routine syncs mostly get through.
  - Manual backfills need a retry loop, which is safe because fetching happens before any upload.

---

## ADR-006: Integration Plugin Architecture

**Status: Accepted**

### Decision
Define a standard connector interface that all data source integrations must implement. Nightscout is the first implementation.

### Rationale
- Prevents Nightscout-specific logic from leaking into the analysis or API layer
- New integrations require only a new connector module

---

## ADR-007: Containerization — Docker Compose

**Status: Accepted & Validated**

### Decision
Docker Compose for all services. Production on the DigitalOcean Droplet runs as two separate compose projects: the Nightscout data hub (Nightscout, MongoDB, tconnectsync; its own repo, `~/Developer/nightscout`, deployed to `/root/nightscout`) and the BGConnect app (`bgconnect/deploy/`, deployed to `/root/bgconnect`). Caddy was part of the Nightscout stack until Dec 6, 2026; it now runs on the host (see below). Development stack on local Mac: FastAPI, React dev server.

### Validation
Production runs on the bgconnect.io DigitalOcean Droplet: the Nightscout hub (Nightscout, MongoDB, tconnectsync) and, since Dec 6, 2026, the BGConnect app. All containers are healthy and restart automatically on failure.

### Infrastructure Details
- Host: DigitalOcean Droplet, Ubuntu 24.04, $6/month
- Domain: bgconnect.io via Cloudflare
- SSL: Caddy with automatic Let's Encrypt certificates. Since Dec 6, 2026 this is the host Caddy (apt + systemd), not a container; see the Dec 6 update below.
- DNS: nightscout.bgconnect.io and app.bgconnect.io both pointing at Droplet IP
- Docker version 29.2.1, Docker Compose v5.0.2 (upgraded Dec 5, 2026; see below)

### Update (Nov 14, 2026): Production config lives in the repo
*Superseded in part on Dec 6, 2026: the Nightscout stack's config moved to its own repo (see the last update below).*
- `deploy/` holds the production stack:
  - `docker-compose.yml`
  - `Caddyfile`
  - `.env.example`
- On the Droplet, these run from `/root/nightscout/`. The real `.env` there is mode 600 and never committed.
- Compose project name is fixed as `nightscout`, so the existing `nightscout_mongo-data` volume keeps being used. (`nightscout_caddy-data` was used too, until the Docker Caddy was removed on Dec 6.)
- All images are pinned by digest. To upgrade one, change its digest in the repo, deploy, then `docker compose up -d`.
- Deploying is manual for now: `scp` the files, then `docker compose up -d`. Auto-deploy is a follow-up.
- The Droplet also hosts the user's unrelated geosports app (Caddy proxied `geosports.bgconnect.io` to host port 5000; since Dec 6 it is `geosports.jamesmcfadden.dev` on the host Caddy).

### Update (Dec 5, 2026): OS updates, reboot, auto-deploy timing
- Installed 95 pending Ubuntu packages and rebooted (first reboot in 286 days). Now on:
  - kernel 6.8.0-155
  - Docker Engine 29.10.1, containerd 2.4, Docker Compose 5.8.1
- What starts at boot (confirmed):
  - Docker and containerd are enabled, and the four containers have `restart: unless-stopped`.
  - geosports runs as `geosports.service` (systemd, `/opt/geosports`), enabled. Its scraper runs from root's crontab.
- Security updates install themselves (unattended-upgrades), but kernel and `libc6` updates only take effect after a reboot. Check `/var/run/reboot-required` now and then.
- The old compose backups that contained inline secrets were deleted, including the `.pre-repo-2026-11-14` rollback file. `deploy/` in the repo is now the only copy of the production config.
- Auto-deploy is deferred to Milestone 1.7. The Nightscout stack is pinned third-party images that change a few times a year, so manual deploys are enough until the BGConnect app itself runs on the Droplet.
- Memory: 434 MB available after the reboot, no swap. Revisit before adding the app.

### Update (Dec 6, 2026): Caddy moved to the host
Done by the GeoSports domain-migration work, with the user's approval. Plan: `~/Developer/geosports/docs/domain_migration_plan.md`; shared config and port registry: `~/Developer/droplet`.
- Caddy now runs on the host (apt + systemd) and is shared by every app. `/etc/caddy/Caddyfile` only imports `/etc/caddy/sites/*.caddy`; each app keeps its site file in its own repo and it is copied there by hand, then `caddy validate` and `systemctl reload caddy`.
- `nightscout.caddy` (installed as `/etc/caddy/sites/nightscout.caddy`) now lives in the nightscout repo; bgconnect owns `deploy/app.caddy`.
- `deploy/docker-compose.yml` no longer has a `caddy` service or the `caddy-data`/`caddy-config` volumes. Nightscout publishes `127.0.0.1:1337:1337` for the host Caddy. Container ports are published on `127.0.0.1` only, because Docker-published ports bypass `ufw`.
- The host Caddy has served `nightscout.bgconnect.io` since 18:43 UTC (1:43 PM ET) on Dec 6. CGM readings and tconnectsync uploads were confirmed flowing through it afterwards. Nightscout, Mongo and tconnectsync were not recreated at this step.
- `deploy/Caddyfile` is marked obsolete and nothing reads it. Deleting it, and the leftover `nightscout_caddy-data`/`nightscout_caddy-config` volumes on the Droplet, is the user's call.
- Deploys of the nightscout stack are still manual (`scp` + `docker compose up -d`). Previous compose files are kept on the Droplet as `docker-compose.yml.pre-step3` etc.

### Update (Dec 6, 2026): Nightscout config moved to its own repo
At the user's request, Nightscout is now treated as the personal health-data hub and BGConnect as an app that works with that data. The only link between them is Nightscout's REST API.
- The Nightscout stack's config (`docker-compose.yml` for Nightscout + MongoDB + tconnectsync, `.env.example`, `nightscout.caddy`) moved, unchanged, to `~/Developer/nightscout`. It still deploys to `/root/nightscout` as compose project `nightscout`. Nothing changed on the Droplet and no container restarted.
- `bgconnect/deploy/` now holds only the app: `app.Dockerfile`, `docker-compose.yml` (compose project `bgconnect`, run from `/root/bgconnect`), `.env.example` (the app's own secrets) and `app.caddy`.
- `bgconnect/deploy/Caddyfile` is obsolete; deleting it is the user's call.
- Still open (the user's call): whether the hub should also hold Garmin data and annotations. That decides where the planned PostgreSQL (ADR-002) goes.

### Update (Dec 6, 2026): Auto-deploy on push
Supersedes the manual-deploy notes above (`scp` + `docker compose up -d`, site files "copied there by hand").
- Every repo on the Droplet deploys itself on push to `main` through GitHub Actions over SSH: `droplet` (main Caddyfile and the `install-caddy-site` helper), `geosports`, `nightscout` and `bgconnect`. Conventions, key setup and rollback: `~/Developer/droplet/DEPLOY.md`.
- One ed25519 deploy key per repo (secret `DEPLOY_SSH_KEY`), the Droplet's host key pinned in each workflow, and a per-repo kill switch (variable `DEPLOY_ENABLED`). The keys still log in as root; limiting each to its own deploy is backlog S2 in `~/Developer/droplet/BACKLOG.md`.
- Site files are installed by each app's deploy through `/usr/local/bin/install-caddy-site`, which validates the whole Caddy config with the new file in place before reloading, so one app can't break Caddy for the others.
- The nightscout deploy validates the compose file, keeps the previous one as `docker-compose.yml.prev`, then runs `docker compose pull && up -d`. Its first run changed nothing and restarted no containers.
- Secrets stay in each app's `.env` on the Droplet; GitHub holds only the deploy keys.
- Still open: whether the hub covers Garmin data and annotations (backlog D1).

---

## ADR-008: Single-User Hosting of the App (Milestone 1.7)

**Status: Accepted (Dec 6, 2026)**

### Context
Site location can only be logged at the time of a site change, from a phone, so the app has to be reachable at `app.bgconnect.io` before multi-user work (Phase 2). It will run on the existing Droplet next to Nightscout, MongoDB, tconnectsync, the host Caddy and geosports.

### Decision
1. **Login:** one password, checked by the backend. It lives in `.env` on the Droplet. A successful login sets a long-lived, signed, HttpOnly cookie so the phone stays logged in. The login route is rate-limited. No accounts or registration.
2. **Droplet size:** stay on the $6 plan with no swap. Watch memory once the app is deployed, and resize or add a swap file only if it gets tight.
3. **Annotation storage:** SQLite, as already implemented in `backend/db/` (consistent with ADR-002). In production the file lives on a persistent Docker volume. Site-location annotations are the record of site changes on their own. *(Dec 6 update: they were going to be matched to pump Site Change events, but those are cartridge fills, and site changes without a cartridge change aren't in Tandem's data at all.)* *(Dec 7 correction: Tandem does log cannula fills, and 41 reached Nightscout as `Cannula Filled` Site Change records. They don't mark every site change, so annotations stay the record; cannula fills may help backfill past ones.)*

### Rationale
- Backend password: no dependency on Cloudflare proxy settings, no bypass route through the Droplet's IP, and Phase 2's login builds on it.
- Droplet: the only new process is the FastAPI backend, which also serves the built frontend (see the update below). It should use about 80–150 MB, which fits in the 434 MB available but is close enough to monitor.
- SQLite: already built, keeps manually entered data apart from synced data, and backs up as a single file.

### Alternatives considered
- Cloudflare Access in front of `app.bgconnect.io`: no app code, but it needs the Cloudflare proxy, and direct requests to the Droplet IP skip it unless the backend also checks Cloudflare's token or the firewall only admits Cloudflare.
- Caddy basic auth: one line of config, but phone browsers handle it poorly.
- Moving up to the $12 plan now, or adding swap up front: deferred until memory use is measured.
- Storing annotations as Nightscout treatments: one system of record, but manual entries would sit in the collection tconnectsync writes to, a structured location field is awkward there, and a Nightscout wipe and backfill would lose them.

### Consequences
- Annotations are the first data on the Droplet that can't be pulled again from Tandem or Dexcom, so they need a backup (tracked in Milestone 1.7).
- The login password is a production secret: in the Droplet's `.env` only, never committed.

### Update (Dec 6, 2026): Caddy moves to the host; the backend serves the frontend
Decided in the GeoSports domain-migration work and approved by the user. Plan: `~/Developer/geosports/docs/domain_migration_plan.md`. Shared droplet config and port registry: `~/Developer/droplet` (README).

- Caddy leaves the nightscout Compose stack and runs on the host (apt + systemd), shared by every app on the Droplet. `/etc/caddy/Caddyfile` only imports `/etc/caddy/sites/*.caddy`. Each app keeps its own site file in its repo, copied there by hand.
- **The backend serves the frontend.** The backend image builds in two stages: the first builds the Vite frontend, then FastAPI serves the built files at `/` alongside `/api`. Hash routing (`#/log`) means page links need no fallback rules. It is still one new process, so the memory estimate above holds.
- The backend container publishes `127.0.0.1:5001` only. Port 5001 is registered for it in the droplet repo.
- (Dec 6, later) The app is its own compose project, `bgconnect`, in `deploy/docker-compose.yml`, run from `/root/bgconnect` with its own `.env`, separate from the Nightscout hub (ADR-007, last update). Annotations live in the volume `bgconnect_annotations-data`. The image is built on the Mac for `linux/amd64` and copied to the Droplet (`docker save | ssh … docker load`); GitHub Actions + GHCR comes later with auto-deploy.
- bgconnect owns two site files:
  - `deploy/app.caddy`: `app.bgconnect.io { reverse_proxy localhost:5001 }`
  - `deploy/nightscout.caddy`: `nightscout.bgconnect.io { reverse_proxy localhost:1337 }` (moved to the nightscout repo later on Dec 6)
- No new entries go in `deploy/Caddyfile`, which is now obsolete. **Status (Dec 6): the host-Caddy cutover is complete** (ADR-007 Dec 6 update), so the app can deploy straight onto it with no interim Caddyfile entry.
- Deploying `app.caddy`: originally a manual copy plus `caddy validate` and reload. Since auto-deploy (update below), each deploy installs it with `install-caddy-site`.
- The login (above) is unaffected. The host Caddy still sets `X-Forwarded-For` and ignores any value the client sends, so per-IP rate limiting still works. With the port bound to `127.0.0.1`, Caddy remains the only way in.
- Local development is unchanged: the Vite dev server proxies `/api` to the backend.

### Update (Dec 6, 2026): First deploy and auto-deploy
- The image is built by GitHub Actions for `linux/amd64` and pushed to GHCR as `ghcr.io/james-mcfadden11/bgconnect-app` (public, like the repo), tagged with the commit SHA and `latest`. This replaces building on the Mac and copying it over. The Droplet never builds (the Vite build may not fit in its memory).
- On push to `main`, the deploy job copies `deploy/docker-compose.yml` and `deploy/app.caddy` to `/root/bgconnect`, pulls that commit's image (`BGCONNECT_IMAGE`), runs `docker compose up -d`, waits for `/health`, installs `app.caddy` with `install-caddy-site`, checks the public site (with retries, since a new name's certificate can take a few seconds), and keeps the three newest images for rollback (re-run an earlier deploy job).
- **Live at `https://app.bgconnect.io` since Dec 6** (Actions run 47696059129). The annotations volume started empty. `/root/bgconnect/.env` holds the app password (set by the user), a generated session secret, and the Nightscout API secret.
- Memory after the deploy: about 250 MB available, the app using about 65 MB. Still on the $6 plan with no swap; watch it (backlog H4).
- Follow-ups, in `~/Developer/droplet/BACKLOG.md`: back up annotations (D5), a read-only Nightscout token instead of the admin API secret (S1), Garmin in production (D2: not for now; its panels error there).
