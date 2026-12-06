import hashlib
import os
from contextlib import asynccontextmanager

import httpx
from dotenv import load_dotenv
from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware

from auth import AuthError, auth_error_handler, require_auth
from db.database import init_db
from routes.auth import router as auth_router
from static_files import FrontendFiles, static_dir
from routes.glucose import router as glucose_router
from routes.insulin import router as insulin_router
from routes.carbs import router as carbs_router
from routes.site_changes import router as site_changes_router
from routes.activities import router as activities_router
from routes.annotations import router as annotations_router
from routes.heart_rate import router as heart_rate_router

load_dotenv()


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


app = FastAPI(title="BGConnect API", lifespan=lifespan)
app.add_exception_handler(AuthError, auth_error_handler)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# Login routes are open; every other /api route needs a valid session cookie.
app.include_router(auth_router, prefix="/api")

_protected = [Depends(require_auth)]
app.include_router(glucose_router, prefix="/api", dependencies=_protected)
app.include_router(insulin_router, prefix="/api", dependencies=_protected)
app.include_router(carbs_router, prefix="/api", dependencies=_protected)
app.include_router(site_changes_router, prefix="/api", dependencies=_protected)
app.include_router(activities_router, prefix="/api", dependencies=_protected)
app.include_router(annotations_router, prefix="/api", dependencies=_protected)
app.include_router(heart_rate_router, prefix="/api", dependencies=_protected)


@app.get("/health")
async def health() -> dict:
    return {"data": {"status": "ok"}, "error": None}


# Returns the latest CGM reading, so it needs a login too.
@app.get("/health/nightscout", dependencies=_protected)
async def nightscout_health() -> dict:
    url = os.getenv("NIGHTSCOUT_URL")
    secret = os.getenv("NIGHTSCOUT_API_SECRET")
    api_secret = hashlib.sha1(secret.encode()).hexdigest()

    async with httpx.AsyncClient() as client:
        response = await client.get(
            f"{url}/api/v1/entries.json",
            headers={"api-secret": api_secret},
            params={"count": 1},
            timeout=10,
        )
        response.raise_for_status()
        try:
            entries = response.json()
        except Exception:
            return {
                "data": None,
                "error": f"Non-JSON response (status {response.status_code}): {response.text[:300]}",
            }

    return {
        "data": {
            "status": "ok",
            "latest_entry": entries[0] if entries else None,
        },
        "error": None,
    }


# The built frontend, in production only. Mounted last so every route above wins.
_static = static_dir()
if _static:
    app.mount("/", FrontendFiles(directory=_static, html=True), name="frontend")
