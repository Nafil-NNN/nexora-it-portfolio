"""Serving the built web client from the API's own origin, so there is no CORS and no proxy.

Every path that is not the API or a built file answers with the page itself, which decides what
to show. No path from a request is used to open a file outside the built assets.
"""

from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles


def mount(app: FastAPI, directory: Path) -> None:
    """Add the client's routes. Startup fails if the build is not there."""
    page = directory / "index.html"
    if not page.is_file():
        raise RuntimeError("WEB_DIST_DIR does not hold a built web client")
    app.mount("/assets", StaticFiles(directory=directory / "assets"), name="assets")

    @app.api_route("/{path:path}", methods=["GET", "HEAD"], include_in_schema=False)
    def client(path: str) -> FileResponse:
        if path == "api" or path.startswith("api/"):
            raise HTTPException(404, "Not Found")
        return FileResponse(page, media_type="text/html")
