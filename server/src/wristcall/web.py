"""The call client (PWA): static files from `server.web_dir`, on the same origin as the API.

Hashed files under `assets/` are cached for a year; `index.html`, `sw.js` and the manifest are revalidated every time,
so a new build reaches browsers at once. A missing file under `assets/` and a path that cannot name a file are 404;
any other path that is not a file (and not the API) gets `index.html`.
"""

from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response

TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".webmanifest": "application/manifest+json",
    ".json": "application/json",
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
}


def NOT_FOUND() -> Response:
    return JSONResponse({"error": "not_found"}, status_code=404, headers={"Cache-Control": "no-store"})


def install(app: FastAPI, web_dir: Path) -> None:
    root = web_dir.resolve()
    index = root / "index.html"
    if not index.is_file():
        raise FileNotFoundError(f"no index.html in {web_dir}")

    def file(path: Path) -> Response:
        cache = "public, max-age=31536000, immutable" if path.parent.name == "assets" else "no-cache"
        media = TYPES.get(path.suffix, "application/octet-stream")
        return FileResponse(path, media_type=media, headers={"Cache-Control": cache})

    @app.api_route("/{path:path}", methods=["GET", "HEAD"], include_in_schema=False)
    async def static(path: str, request: Request) -> Response:
        if path == "v1" or path.startswith("v1/"):
            return JSONResponse({"error": "not_found"}, status_code=404)
        try:
            target = (root / path).resolve()
            found = bool(path) and target.is_relative_to(root) and target.is_file()
        except (ValueError, OSError):  # a NUL byte, a name too long: no such file
            return NOT_FOUND()
        if found:
            return file(target)
        # A hashed asset that is not there (an old page after a new build) is a 404, never the app's HTML.
        if path.startswith("assets/"):
            return NOT_FOUND()
        return file(index)
