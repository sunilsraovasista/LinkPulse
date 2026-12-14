from __future__ import annotations

import os
import re
import secrets
import sqlite3
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, Header, HTTPException, Request, status
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field, field_validator

SLUG_PATTERN = re.compile(r"^[A-Za-z0-9_-]{3,40}$")


def database_path() -> Path:
    return Path(os.getenv("LINKPULSE_DATABASE_PATH", "data/linkpulse.sqlite3"))


def connect() -> sqlite3.Connection:
    path = database_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=10)
    connection.row_factory = sqlite3.Row
    return connection


@contextmanager
def db_session():
    connection = connect()
    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def init_db() -> None:
    with db_session() as db:
        db.executescript(
            """
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS links (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                slug TEXT NOT NULL UNIQUE,
                target_url TEXT NOT NULL,
                created_at TEXT NOT NULL,
                is_active INTEGER NOT NULL DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS clicks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                link_id INTEGER NOT NULL REFERENCES links(id) ON DELETE CASCADE,
                occurred_at TEXT NOT NULL,
                referrer_host TEXT,
                device_class TEXT NOT NULL DEFAULT 'unknown'
            );
            CREATE INDEX IF NOT EXISTS idx_clicks_link_time
                ON clicks(link_id, occurred_at);
            """
        )


def require_api_key(
    x_api_key: Annotated[str | None, Header(alias="X-API-Key")] = None,
) -> None:
    expected = os.getenv("LINKPULSE_ADMIN_KEY", "")
    if len(expected) < 24:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="LinkPulse admin API is not configured. Set LINKPULSE_ADMIN_KEY to a random secret of at least 24 characters.",
        )
    if not x_api_key or not secrets.compare_digest(x_api_key, expected):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid API key.")


def validate_target_url(value: str) -> str:
    try:
        parsed = urlsplit(value.strip())
        valid = parsed.scheme in {"http", "https"} and bool(parsed.hostname)
        # Accessing .port also validates malformed port values.
        _ = parsed.port
    except ValueError:
        valid = False
    if not valid:
        raise ValueError("target_url must be a valid http:// or https:// URL.")
    return value.strip()


class LinkCreate(BaseModel):
    target_url: str = Field(min_length=8, max_length=2048)
    slug: str | None = Field(default=None, min_length=3, max_length=40)

    @field_validator("target_url")
    @classmethod
    def target_must_be_http(cls, value: str) -> str:
        return validate_target_url(value)

    @field_validator("slug")
    @classmethod
    def slug_must_be_safe(cls, value: str | None) -> str | None:
        if value is not None and not SLUG_PATTERN.fullmatch(value):
            raise ValueError("slug must contain 3–40 letters, numbers, hyphens or underscores.")
        return value


class LinkCreated(BaseModel):
    slug: str
    target_url: str
    short_path: str
    created_at: str


def classify_device(user_agent: str) -> str:
    ua = user_agent.lower()
    if any(token in ua for token in ("bot", "spider", "crawler", "preview")):
        return "bot_or_preview"
    if any(token in ua for token in ("iphone", "android", "mobile")):
        return "mobile"
    if ua:
        return "desktop_or_other"
    return "unknown"


def referrer_host(value: str | None) -> str | None:
    if not value:
        return None
    try:
        host = urlsplit(value).hostname
        return host[:255] if host else None
    except ValueError:
        return None


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    yield


app = FastAPI(
    title="LinkPulse API",
    version="0.1.0",
    description="Self-hosted link management and privacy-minimised click measurement.",
    lifespan=lifespan,
)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "service": "linkpulse-api"}


@app.post(
    "/api/v1/links",
    response_model=LinkCreated,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_api_key)],
)
def create_link(payload: LinkCreate) -> LinkCreated:
    created_at = datetime.now(timezone.utc).isoformat()
    with db_session() as db:
        slug = payload.slug
        if slug is None:
            for _ in range(5):
                candidate = secrets.token_urlsafe(6).replace("=", "")
                if not db.execute("SELECT 1 FROM links WHERE slug = ?", (candidate,)).fetchone():
                    slug = candidate
                    break
            if slug is None:
                raise HTTPException(status_code=503, detail="Could not allocate a unique short code.")
        try:
            db.execute(
                "INSERT INTO links (slug, target_url, created_at) VALUES (?, ?, ?)",
                (slug, payload.target_url, created_at),
            )
        except sqlite3.IntegrityError as exc:
            raise HTTPException(status_code=409, detail="That short code is already in use.") from exc
    return LinkCreated(
        slug=slug,
        target_url=payload.target_url,
        short_path=f"/{slug}",
        created_at=created_at,
    )


@app.get("/{slug}", include_in_schema=False)
def redirect_link(slug: str, request: Request) -> RedirectResponse:
    if not SLUG_PATTERN.fullmatch(slug):
        raise HTTPException(status_code=404, detail="Link not found.")
    with connect() as db:
        link = db.execute(
            "SELECT id, target_url FROM links WHERE slug = ? AND is_active = 1",
            (slug,),
        ).fetchone()
        if link is None:
            raise HTTPException(status_code=404, detail="Link not found.")
        db.execute(
            "INSERT INTO clicks (link_id, occurred_at, referrer_host, device_class) VALUES (?, ?, ?, ?)",
            (
                link["id"],
                datetime.now(timezone.utc).isoformat(),
                referrer_host(request.headers.get("referer")),
                classify_device(request.headers.get("user-agent", "")),
            ),
        )
        target_url = link["target_url"]
    return RedirectResponse(url=target_url, status_code=status.HTTP_307_TEMPORARY_REDIRECT)


@app.get(
    "/api/v1/links/{slug}/stats",
    dependencies=[Depends(require_api_key)],
)
def link_stats(slug: str) -> dict[str, object]:
    with connect() as db:
        link = db.execute(
            "SELECT id, slug, target_url, created_at, is_active FROM links WHERE slug = ?",
            (slug,),
        ).fetchone()
        if link is None:
            raise HTTPException(status_code=404, detail="Link not found.")
        total = db.execute(
            "SELECT COUNT(*) AS count FROM clicks WHERE link_id = ?",
            (link["id"],),
        ).fetchone()["count"]
        devices = db.execute(
            "SELECT device_class, COUNT(*) AS count FROM clicks WHERE link_id = ? GROUP BY device_class",
            (link["id"],),
        ).fetchall()
    return {
        "slug": link["slug"],
        "target_url": link["target_url"],
        "created_at": link["created_at"],
        "is_active": bool(link["is_active"]),
        "clicks": total,
        "device_breakdown": {row["device_class"]: row["count"] for row in devices},
        "attribution_status": "clicks_only_no_conversion_events",
    }
