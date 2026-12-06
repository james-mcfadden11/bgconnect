"""
Serves the built frontend in production (ADR-008 update, Dec 6).

The production image copies the Vite build into STATIC_DIR. When that folder has an
index.html, main.py mounts it at "/" after every API route, so /api and /health are
matched first. Locally there is no build, nothing is mounted, and the Vite dev
server serves the frontend as before.
"""

import os

from starlette.responses import Response
from starlette.staticfiles import StaticFiles
from starlette.types import Scope

_DEFAULT_DIR = os.path.join(os.path.dirname(__file__), "static")


def static_dir() -> str | None:
    path = os.getenv("STATIC_DIR") or _DEFAULT_DIR
    return path if os.path.isfile(os.path.join(path, "index.html")) else None


class FrontendFiles(StaticFiles):
    """StaticFiles with cache headers suited to a Vite build.

    Files under /assets/ have a content hash in their names, so they never change
    and can be cached for a year. Everything else (index.html) is revalidated on
    each load, so a new deploy shows up straight away.
    """

    async def get_response(self, path: str, scope: Scope) -> Response:
        response = await super().get_response(path, scope)
        if response.status_code == 200:
            if path.startswith("assets/"):
                response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
            else:
                response.headers["Cache-Control"] = "no-cache"
        return response
