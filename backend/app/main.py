from __future__ import annotations

import os
import re
from io import BytesIO
import secrets
import sqlite3
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response, status
from fastapi.responses import FileResponse, RedirectResponse
from pydantic import BaseModel, Field, field_validator, model_validator
import qrcode
from qrcode.image.svg import SvgImage

SLUG_PATTERN = re.compile(r"^[A-Za-z0-9_-]{3,40}$")


def database_path() -> Path:
    return Path(os.getenv("LINKPULSE_DATABASE_PATH", "data/linkpulse.sqlite3"))


def connect() -> sqlite3.Connection:
    path = database_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA busy_timeout = 10000")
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
                updated_at TEXT NOT NULL DEFAULT '',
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
            CREATE TABLE IF NOT EXISTS link_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                link_id INTEGER NOT NULL REFERENCES links(id) ON DELETE CASCADE,
                event_type TEXT NOT NULL,
                old_target_url TEXT,
                new_target_url TEXT,
                old_is_active INTEGER,
                new_is_active INTEGER,
                occurred_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_link_events_link_time
                ON link_events(link_id, occurred_at);
            """
        )
        columns = {row["name"] for row in db.execute("PRAGMA table_info(links)").fetchall()}
        if "updated_at" not in columns:
            db.execute("ALTER TABLE links ADD COLUMN updated_at TEXT NOT NULL DEFAULT ''")
        db.execute("UPDATE links SET updated_at = created_at WHERE updated_at = ''")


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
        valid = (
            parsed.scheme in {"http", "https"}
            and bool(parsed.hostname)
            and not parsed.username
            and not parsed.password
            and not any(character.isspace() for character in value)
        )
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
    short_url: str | None = None
    created_at: str


class LinkUpdate(BaseModel):
    target_url: str | None = Field(default=None, min_length=8, max_length=2048)
    is_active: bool | None = None

    @field_validator("target_url")
    @classmethod
    def target_must_be_http(cls, value: str | None) -> str | None:
        return validate_target_url(value) if value is not None else None

    @model_validator(mode="after")
    def require_at_least_one_change(self):
        if self.target_url is None and self.is_active is None:
            raise ValueError("Provide target_url, is_active, or both.")
        return self


class LinkUpdated(BaseModel):
    slug: str
    target_url: str
    is_active: bool
    updated_at: str


def configured_public_origin() -> str | None:
    configured = os.getenv("LINKPULSE_PUBLIC_BASE_URL", "").strip()
    if not configured:
        return None
    try:
        parsed = urlsplit(configured)
        _ = parsed.port
        valid_host = bool(parsed.hostname) and not parsed.username and not parsed.password
        secure = parsed.scheme == "https" or (
            parsed.scheme == "http" and parsed.hostname in {"localhost", "127.0.0.1"}
        )
        valid_origin = valid_host and secure and parsed.path in {"", "/"} and not parsed.query and not parsed.fragment
    except ValueError:
        valid_origin = False
    return configured.rstrip("/") if valid_origin else None


def public_short_url(slug: str) -> str | None:
    origin = configured_public_origin()
    return f"{origin}/{slug}" if origin else None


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


DASHBOARD_PATH = Path(__file__).parent / "static" / "dashboard.html"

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
                "INSERT INTO links (slug, target_url, created_at, updated_at) VALUES (?, ?, ?, ?)",
                (slug, payload.target_url, created_at, created_at),
            )
            link_id = db.execute("SELECT id FROM links WHERE slug = ?", (slug,)).fetchone()["id"]
            db.execute(
                """INSERT INTO link_events
                   (link_id, event_type, new_target_url, new_is_active, occurred_at)
                   VALUES (?, 'created', ?, 1, ?)""",
                (link_id, payload.target_url, created_at),
            )
        except sqlite3.IntegrityError as exc:
            raise HTTPException(status_code=409, detail="That short code is already in use.") from exc
    return LinkCreated(
        slug=slug,
        target_url=payload.target_url,
        short_path=f"/{slug}",
        short_url=public_short_url(slug),
        created_at=created_at,
    )


@app.patch(
    "/api/v1/links/{slug}",
    response_model=LinkUpdated,
    dependencies=[Depends(require_api_key)],
)
def update_link(slug: str, payload: LinkUpdate) -> LinkUpdated:
    updated_at = datetime.now(timezone.utc).isoformat()
    with db_session() as db:
        link = db.execute(
            "SELECT id, slug, target_url, is_active, updated_at FROM links WHERE slug = ?",
            (slug,),
        ).fetchone()
        if link is None:
            raise HTTPException(status_code=404, detail="Link not found.")

        old_target = link["target_url"]
        old_active = bool(link["is_active"])
        new_target = payload.target_url if payload.target_url is not None else old_target
        new_active = payload.is_active if payload.is_active is not None else old_active

        if new_target != old_target or new_active != old_active:
            if new_target != old_target and new_active != old_active:
                event_type = "destination_and_status_changed"
            elif new_target != old_target:
                event_type = "destination_changed"
            elif new_active:
                event_type = "reactivated"
            else:
                event_type = "disabled"

            db.execute(
                "UPDATE links SET target_url = ?, is_active = ?, updated_at = ? WHERE id = ?",
                (new_target, int(new_active), updated_at, link["id"]),
            )
            db.execute(
                """INSERT INTO link_events
                   (link_id, event_type, old_target_url, new_target_url,
                    old_is_active, new_is_active, occurred_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (link["id"], event_type, old_target, new_target, int(old_active), int(new_active), updated_at),
            )
        else:
            updated_at = link["updated_at"] or updated_at

    return LinkUpdated(
        slug=slug,
        target_url=new_target,
        is_active=new_active,
        updated_at=updated_at,
    )


@app.get(
    "/api/v1/links/{slug}/events",
    dependencies=[Depends(require_api_key)],
)
def link_events(slug: str) -> dict[str, object]:
    with db_session() as db:
        link = db.execute("SELECT id FROM links WHERE slug = ?", (slug,)).fetchone()
        if link is None:
            raise HTTPException(status_code=404, detail="Link not found.")
        rows = db.execute(
            """SELECT event_type, old_target_url, new_target_url,
                      old_is_active, new_is_active, occurred_at
               FROM link_events WHERE link_id = ? ORDER BY id ASC""",
            (link["id"],),
        ).fetchall()
    return {
        "slug": slug,
        "events": [
            {
                "event_type": row["event_type"],
                "old_target_url": row["old_target_url"],
                "new_target_url": row["new_target_url"],
                "old_is_active": None if row["old_is_active"] is None else bool(row["old_is_active"]),
                "new_is_active": None if row["new_is_active"] is None else bool(row["new_is_active"]),
                "occurred_at": row["occurred_at"],
            }
            for row in rows
        ],
    }


@app.get("/", include_in_schema=False)
@app.get("/dashboard", include_in_schema=False)
def dashboard() -> FileResponse:
    if not DASHBOARD_PATH.is_file():
        raise HTTPException(status_code=404, detail="Dashboard asset is unavailable.")
    return FileResponse(DASHBOARD_PATH, media_type="text/html")


@app.get(
    "/api/v1/links",
    dependencies=[Depends(require_api_key)],
)
def list_links(
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> dict[str, object]:
    with db_session() as db:
        rows = db.execute(
            """SELECT l.id, l.slug, l.target_url, l.created_at, l.updated_at, l.is_active,
                      COUNT(c.id) AS clicks
               FROM links l
               LEFT JOIN clicks c ON c.link_id = l.id
               GROUP BY l.id
               ORDER BY l.created_at DESC, l.id DESC
               LIMIT ? OFFSET ?""",
            (limit, offset),
        ).fetchall()
        total = db.execute("SELECT COUNT(*) AS count FROM links").fetchone()["count"]
        summary = db.execute(
            """SELECT COUNT(*) AS total_links,
                      COALESCE(SUM(is_active), 0) AS active_links
               FROM links"""
        ).fetchone()
        total_clicks = db.execute("SELECT COUNT(*) AS total_clicks FROM clicks").fetchone()["total_clicks"]
    return {
        "summary": {
            "total_links": summary["total_links"],
            "active_links": summary["active_links"],
            "total_clicks": total_clicks,
        },
        "items": [
            {
                "slug": row["slug"],
                "target_url": row["target_url"],
                "short_url": public_short_url(row["slug"]),
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
                "is_active": bool(row["is_active"]),
                "clicks": row["clicks"],
            }
            for row in rows
        ],
        "total": total,
        "limit": limit,
        "offset": offset,
    }


@app.get(
    "/api/v1/links",
    dependencies=[Depends(require_api_key)],
)
def list_links(
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> dict[str, object]:
    with db_session() as db:
        rows = db.execute(
            """SELECT l.id, l.slug, l.target_url, l.created_at, l.updated_at, l.is_active,
                      COUNT(c.id) AS clicks
               FROM links l
               LEFT JOIN clicks c ON c.link_id = l.id
               GROUP BY l.id
               ORDER BY l.created_at DESC, l.id DESC
               LIMIT ? OFFSET ?""",
            (limit, offset),
        ).fetchall()
        total = db.execute("SELECT COUNT(*) AS count FROM links").fetchone()["count"]
        summary = db.execute(
            """SELECT COUNT(*) AS total_links,
                      COALESCE(SUM(is_active), 0) AS active_links
               FROM links"""
        ).fetchone()
        total_clicks = db.execute("SELECT COUNT(*) AS total_clicks FROM clicks").fetchone()["total_clicks"]
    return {
        "summary": {
            "total_links": summary["total_links"],
            "active_links": summary["active_links"],
            "total_clicks": total_clicks,
        },
        "items": [
            {
                "slug": row["slug"],
                "target_url": row["target_url"],
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
                "is_active": bool(row["is_active"]),
                "clicks": row["clicks"],
            }
            for row in rows
        ],
        "total": total,
        "limit": limit,
        "offset": offset,
    }

@app.get("/{slug}", include_in_schema=False)
def redirect_link(slug: str, request: Request) -> RedirectResponse:
    if not SLUG_PATTERN.fullmatch(slug):
        raise HTTPException(status_code=404, detail="Link not found.")
    with db_session() as db:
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
    since = (datetime.now(timezone.utc) - timedelta(days=29)).date().isoformat()
    with db_session() as db:
        link = db.execute(
            "SELECT id, slug, target_url, created_at, updated_at, is_active FROM links WHERE slug = ?",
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
        change_events = db.execute(
            "SELECT COUNT(*) AS count FROM link_events WHERE link_id = ?",
            (link["id"],),
        ).fetchone()["count"]
        daily = db.execute(
            """SELECT substr(occurred_at, 1, 10) AS day, COUNT(*) AS clicks
               FROM clicks WHERE link_id = ? AND occurred_at >= ?
               GROUP BY substr(occurred_at, 1, 10) ORDER BY day ASC""",
            (link["id"], since),
        ).fetchall()
        referrers = db.execute(
            """SELECT COALESCE(referrer_host, 'Direct / unknown') AS referrer, COUNT(*) AS clicks
               FROM clicks WHERE link_id = ? GROUP BY referrer_host
               ORDER BY clicks DESC LIMIT 10""",
            (link["id"],),
        ).fetchall()
    return {
        "slug": link["slug"],
        "target_url": link["target_url"],
        "created_at": link["created_at"],
        "updated_at": link["updated_at"],
        "is_active": bool(link["is_active"]),
        "change_events": change_events,
        "clicks": total,
        "device_breakdown": {row["device_class"]: row["count"] for row in devices},
        "clicks_by_day": [{"date": row["day"], "clicks": row["clicks"]} for row in daily],
        "referrer_breakdown": [{"referrer": row["referrer"], "clicks": row["clicks"]} for row in referrers],
        "attribution_status": "clicks_only_no_conversion_events",
    }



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
                "INSERT INTO links (slug, target_url, created_at, updated_at) VALUES (?, ?, ?, ?)",
                (slug, payload.target_url, created_at, created_at),
            )
            link_id = db.execute("SELECT id FROM links WHERE slug = ?", (slug,)).fetchone()["id"]
            db.execute(
                """INSERT INTO link_events
                   (link_id, event_type, new_target_url, new_is_active, occurred_at)
                   VALUES (?, 'created', ?, 1, ?)""",
                (link_id, payload.target_url, created_at),
            )
        except sqlite3.IntegrityError as exc:
            raise HTTPException(status_code=409, detail="That short code is already in use.") from exc
    return LinkCreated(
        slug=slug,
        target_url=payload.target_url,
        short_path=f"/{slug}",
        created_at=created_at,
    )


@app.patch(
    "/api/v1/links/{slug}",
    response_model=LinkUpdated,
    dependencies=[Depends(require_api_key)],
)
def update_link(slug: str, payload: LinkUpdate) -> LinkUpdated:
    updated_at = datetime.now(timezone.utc).isoformat()
    with db_session() as db:
        link = db.execute(
            "SELECT id, slug, target_url, is_active, updated_at FROM links WHERE slug = ?",
            (slug,),
        ).fetchone()
        if link is None:
            raise HTTPException(status_code=404, detail="Link not found.")

        old_target = link["target_url"]
        old_active = bool(link["is_active"])
        new_target = payload.target_url if payload.target_url is not None else old_target
        new_active = payload.is_active if payload.is_active is not None else old_active

        if new_target != old_target or new_active != old_active:
            if new_target != old_target and new_active != old_active:
                event_type = "destination_and_status_changed"
            elif new_target != old_target:
                event_type = "destination_changed"
            elif new_active:
                event_type = "reactivated"
            else:
                event_type = "disabled"

            db.execute(
                "UPDATE links SET target_url = ?, is_active = ?, updated_at = ? WHERE id = ?",
                (new_target, int(new_active), updated_at, link["id"]),
            )
            db.execute(
                """INSERT INTO link_events
                   (link_id, event_type, old_target_url, new_target_url,
                    old_is_active, new_is_active, occurred_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (link["id"], event_type, old_target, new_target, int(old_active), int(new_active), updated_at),
            )
        else:
            updated_at = link["updated_at"] or updated_at

    return LinkUpdated(
        slug=slug,
        target_url=new_target,
        is_active=new_active,
        updated_at=updated_at,
    )


@app.get(
    "/api/v1/links/{slug}/events",
    dependencies=[Depends(require_api_key)],
)
def link_events(slug: str) -> dict[str, object]:
    with db_session() as db:
        link = db.execute("SELECT id FROM links WHERE slug = ?", (slug,)).fetchone()
        if link is None:
            raise HTTPException(status_code=404, detail="Link not found.")
        rows = db.execute(
            """SELECT event_type, old_target_url, new_target_url,
                      old_is_active, new_is_active, occurred_at
               FROM link_events WHERE link_id = ? ORDER BY id ASC""",
            (link["id"],),
        ).fetchall()
    return {
        "slug": slug,
        "events": [
            {
                "event_type": row["event_type"],
                "old_target_url": row["old_target_url"],
                "new_target_url": row["new_target_url"],
                "old_is_active": None if row["old_is_active"] is None else bool(row["old_is_active"]),
                "new_is_active": None if row["new_is_active"] is None else bool(row["new_is_active"]),
                "occurred_at": row["occurred_at"],
            }
            for row in rows
        ],
    }


@app.get(
    "/api/v1/links/{slug}/qr.svg",
    dependencies=[Depends(require_api_key)],
)
def link_qr_svg(slug: str) -> Response:
    """Return a downloadable SVG QR for an active short link; never guess its public host."""
    if not SLUG_PATTERN.fullmatch(slug):
        raise HTTPException(status_code=404, detail="Link not found.")
    configured = configured_public_origin()
    if not configured:
        raise HTTPException(
            status_code=503,
            detail="Set LINKPULSE_PUBLIC_BASE_URL to a valid HTTPS public short-link origin (HTTP is allowed only for localhost development).",
        )
    with connect() as db:
        link = db.execute("SELECT is_active FROM links WHERE slug = ?", (slug,)).fetchone()
    if link is None:
        raise HTTPException(status_code=404, detail="Link not found.")
    if not link["is_active"]:
        raise HTTPException(status_code=409, detail="Link is disabled; re-enable it before generating a QR.")
    short_url = f"{configured}/{slug}"
    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=6, border=4)
    qr.add_data(short_url)
    qr.make(fit=True)
    image = qr.make_image(image_factory=SvgImage)
    output = BytesIO()
    image.save(output)
    return Response(
        content=output.getvalue(),
        media_type="image/svg+xml",
        headers={"Content-Disposition": f'inline; filename="{slug}.svg"', "Cache-Control": "no-store"},
    )


@app.get("/{slug}", include_in_schema=False)
def redirect_link(slug: str, request: Request) -> RedirectResponse:
    if not SLUG_PATTERN.fullmatch(slug):
        raise HTTPException(status_code=404, detail="Link not found.")
    with db_session() as db:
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
            "SELECT id, slug, target_url, created_at, updated_at, is_active FROM links WHERE slug = ?",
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
        change_events = db.execute(
            "SELECT COUNT(*) AS count FROM link_events WHERE link_id = ?",
            (link["id"],),
        ).fetchone()["count"]
    return {
        "slug": link["slug"],
        "target_url": link["target_url"],
        "created_at": link["created_at"],
        "updated_at": link["updated_at"],
        "is_active": bool(link["is_active"]),
        "change_events": change_events,
        "clicks": total,
        "device_breakdown": {row["device_class"]: row["count"] for row in devices},
        "attribution_status": "clicks_only_no_conversion_events",
    }


@app.get(
    "/api/v1/links/{slug}/analytics",
    dependencies=[Depends(require_api_key)],
)
def link_analytics(
    slug: str,
    days: Annotated[int, Query(ge=7, le=90)] = 30,
) -> dict[str, object]:
    """Privacy-minimised dashboard data: UTC daily clicks and referrer-host totals."""
    from datetime import date, timedelta

    end_day = datetime.now(timezone.utc).date()
    start_day = end_day - timedelta(days=days - 1)
    with connect() as db:
        link = db.execute("SELECT id FROM links WHERE slug = ?", (slug,)).fetchone()
        if link is None:
            raise HTTPException(status_code=404, detail="Link not found.")
        daily_rows = db.execute(
            """SELECT substr(occurred_at, 1, 10) AS day, COUNT(*) AS clicks
               FROM clicks WHERE link_id = ? AND occurred_at >= ? AND occurred_at < ?
               GROUP BY day ORDER BY day ASC""",
            (link["id"], start_day.isoformat(), (end_day + timedelta(days=1)).isoformat()),
        ).fetchall()
        referrer_rows = db.execute(
            """SELECT COALESCE(referrer_host, 'direct_or_unavailable') AS host, COUNT(*) AS clicks
               FROM clicks WHERE link_id = ? AND occurred_at >= ? AND occurred_at < ?
               GROUP BY host ORDER BY clicks DESC, host ASC LIMIT 10""",
            (link["id"], start_day.isoformat(), (end_day + timedelta(days=1)).isoformat()),
        ).fetchall()

    by_day = {row["day"]: row["clicks"] for row in daily_rows}
    daily = [
        {"date": (start_day + timedelta(days=offset)).isoformat(),
         "clicks": by_day.get((start_day + timedelta(days=offset)).isoformat(), 0)}
        for offset in range(days)
    ]
    return {
        "slug": slug,
        "window_days": days,
        "timezone": "UTC",
        "from": start_day.isoformat(),
        "to": end_day.isoformat(),
        "daily_clicks": daily,
        "top_referrer_hosts": [{"host": row["host"], "clicks": row["clicks"]} for row in referrer_rows],
        "measurement_note": "Click-level counts only; no conversion events or user-level tracking.",
    }
