"""
Portfolio website  -  Flask + Cloudflare R2

  Public site  ->  /               (no password - share this link with clients)
  Admin panel  ->  /<ADMIN_PATH>   (default /admin, protected by ADMIN_PASSWORD)

Files (full-size originals + a small preview thumbnail) are stored in Cloudflare R2.
The portfolio data (works list, profile text, order) is stored in Neon Postgres.
Uploads go straight from the browser to R2 using short-lived presigned URLs,
so big photos and videos never pass through the web server.

If R2 is not configured the files fall back to a local folder, so you can try
everything on your own computer before deploying. DATABASE_URL is always required.
"""
import copy
import hmac
import json
import os
import re
import secrets
import threading
import time
import uuid
from datetime import datetime, timezone
from functools import wraps
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from flask import (Blueprint, Flask, abort, jsonify, redirect, render_template,
                   request, send_from_directory, session, url_for)
import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool
from werkzeug.middleware.proxy_fix import ProxyFix

BASE_DIR = Path(__file__).resolve().parent


def _load_dotenv():
    """Tiny .env reader for local development (Render uses real env vars)."""
    path = BASE_DIR / ".env"
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_dotenv()

# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #
ON_RENDER = bool(os.environ.get("RENDER"))
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")
ADMIN_PATH = re.sub(r"[^A-Za-z0-9_-]", "", os.environ.get("ADMIN_PATH", "admin")) or "admin"
MAX_UPLOAD_MB = int(os.environ.get("MAX_UPLOAD_MB", "2048"))

CATEGORIES = [
    ("graphic", "Design"),
    ("photo", "Photography"),
    ("video", "Video"),
]
CAT_NAMES = dict(CATEGORIES)

IMAGE_EXT = {"jpg", "jpeg", "png", "webp", "gif", "avif"}
VIDEO_EXT = {"mp4", "mov", "m4v", "webm"}
CONTENT_TYPES = {
    "jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png",
    "webp": "image/webp", "gif": "image/gif", "avif": "image/avif",
    "mp4": "video/mp4", "mov": "video/quicktime", "m4v": "video/x-m4v",
    "webm": "video/webm", "svg": "image/svg+xml",
}
PORTRAIT_EXT = {"jpg", "jpeg", "png", "webp"}
LOGO_EXT = {"png", "jpg", "jpeg", "webp", "svg"}
CACHE_CONTROL = "public, max-age=31536000, immutable"

KEY_RE = re.compile(r"^works/([0-9a-f]{12})/original\.([a-z0-9]{2,5})$")
THUMB_RE = re.compile(r"^works/([0-9a-f]{12})/thumb\.jpg$")
TOOL_RE = re.compile(r"^site/tool-[0-9a-f]{12}\.(png|jpe?g|webp|svg)$")
PORTRAIT_RE = re.compile(r"^site/portrait-[0-9a-f]{12}\.(jpg|jpeg|png|webp)$")

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY") or secrets.token_hex(32)
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=ON_RENDER,
    PERMANENT_SESSION_LIFETIME=60 * 60 * 24 * 14,
    JSON_AS_ASCII=False,
)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)


# --------------------------------------------------------------------------- #
# Storage (Cloudflare R2, or a local folder when R2 is not configured)
# --------------------------------------------------------------------------- #
class R2Storage:
    mode = "r2"

    def __init__(self):
        import boto3
        from botocore.config import Config

        self.bucket = os.environ["R2_BUCKET"]
        self.public_url = os.environ.get("R2_PUBLIC_URL", "").rstrip("/")
        self.client = boto3.client(
            "s3",
            endpoint_url=f"https://{os.environ['R2_ACCOUNT_ID']}.r2.cloudflarestorage.com",
            aws_access_key_id=os.environ["R2_ACCESS_KEY_ID"],
            aws_secret_access_key=os.environ["R2_SECRET_ACCESS_KEY"],
            region_name="auto",
            config=Config(signature_version="s3v4", retries={"max_attempts": 3}),
        )

    def exists(self, key):
        from botocore.exceptions import ClientError
        try:
            self.client.head_object(Bucket=self.bucket, Key=key)
            return True
        except ClientError:
            return False

    def delete(self, keys):
        for key in keys:
            if key:
                try:
                    self.client.delete_object(Bucket=self.bucket, Key=key)
                except Exception:
                    app.logger.exception("Could not delete %s", key)

    def url(self, key):
        if self.public_url:
            return f"{self.public_url}/{key}"
        return self.client.generate_presigned_url(
            "get_object", Params={"Bucket": self.bucket, "Key": key}, ExpiresIn=6 * 3600)

    def upload_target(self, key, content_type):
        url = self.client.generate_presigned_url(
            "put_object",
            Params={"Bucket": self.bucket, "Key": key,
                    "ContentType": content_type, "CacheControl": CACHE_CONTROL},
            ExpiresIn=3600,
        )
        return {"url": url, "headers": {"Content-Type": content_type,
                                        "Cache-Control": CACHE_CONTROL}}


class LocalStorage:
    mode = "local"

    def __init__(self, root):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def path(self, key):
        p = (self.root / key).resolve()
        if self.root not in p.parents:
            raise ValueError("bad key")
        return p

    def exists(self, key):
        return self.path(key).is_file()

    def delete(self, keys):
        for key in keys:
            if key:
                try:
                    self.path(key).unlink()
                except (FileNotFoundError, ValueError):
                    pass

    def url(self, key):
        return url_for("media", key=key)

    def upload_target(self, key, content_type):
        return {"url": url_for("admin.local_upload", key=key),
                "headers": {"Content-Type": content_type, "X-CSRF-Token": session["csrf"]}}


def make_storage():
    needed = ("R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_BUCKET")
    if all(os.environ.get(k) for k in needed):
        return R2Storage()
    return LocalStorage(os.environ.get("LOCAL_STORAGE_DIR", BASE_DIR / "local_storage"))


storage = make_storage()


# --------------------------------------------------------------------------- #
# Portfolio data (Neon Postgres)
# --------------------------------------------------------------------------- #
DEFAULT_SETTINGS = {
    "name": "Nith Vannoy",
    "tagline": "Graphic designer · Video editor · Photographer",
    "about": "I'm a graphic designer, video editor and photographer based in Phnom Penh, Cambodia.\n\n"
             "I hold a Bachelor's degree in Information Technology and have spent years teaching graphic "
             "design and video production, helping students master professional software and bridging "
             "English and Khmer.\n\n"
             "I enjoy turning ideas into strong visuals, motion and photography.",
    "email": "Vannoynith12@gmail.com", "phone": "096 37 30 734", "location": "Phnom Penh, Cambodia",
    "accent": "#ff5a36",
    "education": "Bachelor's Degree of Information Technology — National University of Management\n"
                 "High School Diploma (Grade 12) — Methodist Highschool Cambodia",
    "experience": "2022-2026 | CITO Computer Center | Teacher & Translator | Taught graphic design and video "
                  "production (Photoshop, Illustrator, Premiere Pro, After Effects, Blender 3D) and translated "
                  "between English and Khmer so students could work with complex software and learning materials.\n"
                  "2020-2021 | UCARE Pharma | Stock Clerk | Kept accurate inventory of pharmaceutical and "
                  "cosmetic products, with organised displays and efficient supply management.",
    "software": "Adobe Photoshop, Adobe Illustrator, Corel Draw, Adobe Premiere Pro, Adobe After Effects, "
                "Cartoon Animator, Blender 3D",
    "tools": None,   # list of {name, logo_key}; when unset the comma list above is used
    "languages": "Khmer : Mother tongue\nEnglish : Good",
    "interests": "Learning, Researching, Skill development, Photography, Video capture",
    "instagram": "", "behance": "", "youtube": "", "facebook": "",
    "linkedin": "", "tiktok": "", "website": "https://vannoynith.github.io/nithvannoy-cv/",
    "portrait_key": "",
}
TEXT_LIMITS = {"name": 80, "tagline": 160, "about": 4000, "email": 120, "location": 80,
               "phone": 40, "education": 2000, "software": 800, "interests": 600,
               "experience": 4000, "languages": 400}
URL_FIELDS = ("instagram", "behance", "youtube", "facebook", "linkedin", "tiktok", "website")

DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = "postgresql://" + DATABASE_URL[len("postgres://"):]

SCHEMA = """
CREATE TABLE IF NOT EXISTS works (
    id          text PRIMARY KEY,
    position    integer NOT NULL DEFAULT 0,
    title       text NOT NULL,
    category    text NOT NULL,
    description text NOT NULL DEFAULT '',
    type        text NOT NULL,
    key         text,
    thumb_key   text,
    embed_url   text,
    embed_thumb text,
    width       integer,
    height      integer,
    size        bigint,
    created     timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS works_position_idx ON works (position, created DESC);
CREATE TABLE IF NOT EXISTS settings (
    id   integer PRIMARY KEY CHECK (id = 1),
    data jsonb NOT NULL DEFAULT '{}'::jsonb
);
"""

_pool = None
_pool_lock = threading.Lock()
_cache = {"data": None, "t": 0.0}
_cache_lock = threading.Lock()
CACHE_TTL = 10  # seconds the public page may serve a cached copy (per worker)


def get_pool():
    """Open the connection pool on first use and make sure the tables exist."""
    global _pool
    if _pool is None:
        with _pool_lock:
            if _pool is None:
                if not DATABASE_URL:
                    raise RuntimeError("DATABASE_URL is not set (use your Neon connection string).")
                pool = ConnectionPool(
                    DATABASE_URL, min_size=1, max_size=6, open=False,
                    check=ConnectionPool.check_connection,   # Neon closes idle connections
                    max_idle=240, timeout=30,
                    kwargs={"row_factory": dict_row, "connect_timeout": 20})
                pool.open(wait=True, timeout=30)
                with pool.connection() as conn:
                    conn.execute(SCHEMA)
                _pool = pool
    return _pool


def db():
    return get_pool().connection()   # use as: with db() as conn:  (commits on success)


def row_to_work(r):
    w = dict(r)
    if w.get("created") is not None:
        w["created"] = w["created"].isoformat(timespec="seconds")
    return w


def load(fresh=False):
    with _cache_lock:
        if not fresh and _cache["data"] is not None and time.time() - _cache["t"] < CACHE_TTL:
            return _cache["data"]
    try:
        with db() as conn:
            rows = conn.execute("SELECT * FROM works ORDER BY position, created DESC").fetchall()
            srow = conn.execute("SELECT data FROM settings WHERE id = 1").fetchone()
    except Exception:
        app.logger.exception("Could not read portfolio data")
        if _cache["data"] is not None:
            return _cache["data"]          # serve the last good copy
        raise
    settings = dict(DEFAULT_SETTINGS)
    settings.update((srow or {}).get("data") or {})
    data = {"works": [row_to_work(r) for r in rows], "settings": settings}
    with _cache_lock:
        _cache.update(data=data, t=time.time())
    return data


def invalidate():
    with _cache_lock:
        _cache.update(data=None, t=0.0)


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def clean(value, limit):
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", str(value or "")).strip()
    return text[:limit]


def clean_url(value):
    value = clean(value, 300)
    if not value:
        return ""
    if not re.match(r"^https?://", value, re.I):
        value = "https://" + value
    parsed = urlparse(value)
    return value if parsed.netloc and "." in parsed.netloc else ""


def size_int(value):
    try:
        n = int(value)
        return n if 0 < n < 2**40 else None
    except (TypeError, ValueError):
        return None


def pos_int(value):
    try:
        n = int(value)
        return n if 0 < n < 100000 else None
    except (TypeError, ValueError):
        return None


def parse_embed(raw):
    """Turn a YouTube/Vimeo link into a safe embed URL (no arbitrary iframes)."""
    try:
        u = urlparse(clean(raw, 300))
    except ValueError:
        return None
    host = (u.hostname or "").lower().removeprefix("www.")
    vid = None
    if host in ("youtube.com", "m.youtube.com", "music.youtube.com"):
        if u.path == "/watch":
            vid = (parse_qs(u.query).get("v") or [None])[0]
        else:
            parts = u.path.strip("/").split("/")
            if len(parts) >= 2 and parts[0] in ("shorts", "embed", "live"):
                vid = parts[1]
    elif host == "youtu.be":
        vid = u.path.strip("/").split("/")[0]
    if vid and re.fullmatch(r"[\w-]{11}", vid):
        return {"embed": f"https://www.youtube-nocookie.com/embed/{vid}?rel=0",
                "thumb": f"https://img.youtube.com/vi/{vid}/hqdefault.jpg"}
    if host in ("vimeo.com", "player.vimeo.com"):
        m = re.search(r"/(\d{6,})", u.path)
        if m:
            return {"embed": f"https://player.vimeo.com/video/{m.group(1)}", "thumb": None}
    return None


def public_work(w):
    out = {k: w.get(k) for k in ("id", "title", "category", "description",
                                 "type", "width", "height", "size", "created")}
    cover = storage.url(w["thumb_key"]) if w.get("thumb_key") else None
    if w["type"] == "embed":
        out["full_url"] = w["embed_url"]
        out["thumb_url"] = cover or w.get("embed_thumb")
    else:
        full = storage.url(w["key"])
        out["full_url"] = full
        out["thumb_url"] = cover or (full if w["type"] == "image" else None)
    return out


def tools_list(s):
    """Tools as [{name, logo_key}] - from the saved list, else from the comma-separated text."""
    t = s.get("tools")
    if isinstance(t, list):
        items = [{"name": str(x.get("name", "")).strip(), "logo_key": x.get("logo_key") or ""}
                 for x in t if isinstance(x, dict)]
    else:
        items = [{"name": n.strip(), "logo_key": ""} for n in re.split(r"[,\n]", s.get("software") or "")]
    return [i for i in items if i["name"]][:40]


def settings_out(s):
    out = dict(s)
    out["portrait_url"] = storage.url(s["portrait_key"]) if s.get("portrait_key") else None
    out["tools"] = [dict(i, logo_url=storage.url(i["logo_key"]) if i["logo_key"] else None)
                    for i in tools_list(s)]
    return out


# --------------------------------------------------------------------------- #
# Public site
# --------------------------------------------------------------------------- #
@app.get("/")
def index():
    data = load()
    s = data["settings"]
    works = [public_work(w) for w in data["works"]]
    counts = {k: sum(1 for w in works if w["category"] == k) for k, _ in CATEGORIES}
    phone_href = re.sub(r"[^0-9+]", "", s.get("phone", ""))
    education = [ln.strip() for ln in s.get("education", "").splitlines() if ln.strip()]
    interests = [t.strip() for t in re.split(r"[,\n]", s.get("interests", "")) if t.strip()][:30]
    experience = []
    for ln in s.get("experience", "").splitlines():
        p = [x.strip() for x in ln.split("|")]
        if len(p) >= 3 and p[1] and p[2]:
            experience.append({"when": p[0], "org": p[1], "role": p[2], "text": " | ".join(p[3:]).strip()})
    languages = []
    for ln in s.get("languages", "").splitlines():
        name, _, level = ln.partition(":")
        if name.strip():
            languages.append({"name": name.strip(), "level": level.strip()})
    og = next((w["thumb_url"] for w in works if w["thumb_url"]), None)
    if og and og.startswith("/"):
        og = request.url_root.rstrip("/") + og
    return render_template(
        "index.html", s=s, works=works, categories=CATEGORIES, cat_names=CAT_NAMES,
        counts=counts, portrait=settings_out(s)["portrait_url"], og_image=og,
        phone_href=phone_href, education=education, tools=settings_out(s)["tools"], experience=experience,
        languages=languages, interests=interests,
        year=datetime.now().year)


@app.get("/media/<path:key>")
def media(key):
    if storage.mode != "local":
        abort(404)
    return send_from_directory(storage.root, key, max_age=3600)


@app.get("/healthz")
def healthz():
    return "ok"


@app.after_request
def security_headers(resp):
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    return resp


# --------------------------------------------------------------------------- #
# Admin
# --------------------------------------------------------------------------- #
admin = Blueprint("admin", __name__, url_prefix=f"/{ADMIN_PATH}")
_fails = {}  # ip -> [count, last_time]  (basic brute-force protection)


def logged_in():
    return session.get("admin") is True


def api(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not logged_in():
            return jsonify(error="Please sign in again."), 401
        if request.method not in ("GET", "HEAD"):
            token = request.headers.get("X-CSRF-Token", "")
            if not hmac.compare_digest(token, session.get("csrf", "")):
                return jsonify(error="Security token mismatch - reload the page."), 403
        return fn(*args, **kwargs)
    return wrapper


def fail(message, status=400):
    return jsonify(error=message), status


@admin.after_request
def admin_headers(resp):
    resp.headers["X-Robots-Tag"] = "noindex, nofollow"
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["X-Frame-Options"] = "DENY"
    return resp


@admin.route("/login", methods=["GET", "POST"])
def login():
    if logged_in():
        return redirect(url_for("admin.dashboard"))
    error = None
    if request.method == "POST":
        ip = request.remote_addr or "?"
        count, last = _fails.get(ip, [0, 0.0])
        recent = time.time() - last < 300
        if count >= 5 and recent:
            error = "Too many attempts. Try again in a few minutes."
        elif ADMIN_PASSWORD and hmac.compare_digest(
                request.form.get("password", "").encode(), ADMIN_PASSWORD.encode()):
            _fails.pop(ip, None)
            session.clear()
            session.update(admin=True, csrf=secrets.token_hex(16))
            session.permanent = True
            return redirect(url_for("admin.dashboard"))
        else:
            _fails[ip] = [count + 1 if recent else 1, time.time()]
            error = "Wrong password." if ADMIN_PASSWORD else \
                "ADMIN_PASSWORD is not set on the server yet."
    return render_template("login.html", error=error)


@admin.post("/logout")
def logout():
    if logged_in() and hmac.compare_digest(request.form.get("csrf", ""), session.get("csrf", "")):
        session.clear()
    return redirect(url_for("admin.login"))


@admin.get("/")
def dashboard():
    if not logged_in():
        return redirect(url_for("admin.login"))
    return render_template("admin.html", csrf=session["csrf"],
                           api_base=f"/{ADMIN_PATH}/api")


@admin.get("/api/state")
@api
def state():
    data = load(fresh=True)
    return jsonify(
        settings=settings_out(data["settings"]),
        works=[public_work(w) for w in data["works"]],
        categories=CATEGORIES, mode=storage.mode, on_render=ON_RENDER,
        max_mb=MAX_UPLOAD_MB)


@admin.post("/api/presign")
@api
def presign():
    """Hand the browser a short-lived URL to upload straight into R2."""
    b = request.get_json(silent=True) or {}
    kind = b.get("kind", "work")
    name = str(b.get("filename", ""))
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    size = size_int(b.get("size")) or 0
    if size > MAX_UPLOAD_MB * 1024 * 1024:
        return fail(f"File is larger than {MAX_UPLOAD_MB} MB.", 413)

    wid = uuid.uuid4().hex[:12]
    out = {"id": wid}
    if kind == "work":
        if ext not in IMAGE_EXT | VIDEO_EXT:
            return fail("Unsupported file type.")
        out["key"] = f"works/{wid}/original.{ext}"
        out["upload"] = storage.upload_target(out["key"], CONTENT_TYPES[ext])
    elif kind == "portrait":
        if ext not in PORTRAIT_EXT:
            return fail("Portrait must be a JPG, PNG or WebP image.")
        out["key"] = f"site/portrait-{wid}.{ext}"
        out["upload"] = storage.upload_target(out["key"], CONTENT_TYPES[ext])
    elif kind == "toollogo":
        if ext not in LOGO_EXT:
            return fail("Logo must be PNG, SVG, JPG or WebP.")
        if size > 3 * 1024 * 1024:
            return fail("Logo is larger than 3 MB.", 413)
        out["key"] = f"site/tool-{wid}.{ext}"
        out["upload"] = storage.upload_target(out["key"], CONTENT_TYPES[ext])
    elif kind != "cover":
        return fail("Unknown upload kind.")

    if kind in ("work", "cover") and (b.get("thumb") or kind == "cover"):
        out["thumb_key"] = f"works/{wid}/thumb.jpg"
        out["thumb_upload"] = storage.upload_target(out["thumb_key"], "image/jpeg")
    return jsonify(out)


@admin.put("/api/local-upload/<path:key>")
@api
def local_upload(key):
    """Only used in local test mode (no R2): receives the file instead of R2."""
    if storage.mode != "local":
        abort(404)
    if not (KEY_RE.match(key) or THUMB_RE.match(key) or PORTRAIT_RE.match(key) or TOOL_RE.match(key)):
        return fail("Bad file name.")
    path = storage.path(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    limit, written = MAX_UPLOAD_MB * 1024 * 1024, 0
    with open(path, "wb") as f:
        while chunk := request.stream.read(1 << 20):
            written += len(chunk)
            if written > limit:
                f.close()
                path.unlink(missing_ok=True)
                return fail("File too large.", 413)
            f.write(chunk)
    return "", 204


WORK_COLS = ("id", "position", "title", "category", "description", "type", "key", "thumb_key",
             "embed_url", "embed_thumb", "width", "height", "size")


@admin.post("/api/works")
@api
def create_work():
    b = request.get_json(silent=True) or {}
    category = b.get("category")
    if category not in CAT_NAMES:
        return fail("Choose a category.")
    work = {
        "title": clean(b.get("title"), 120) or "Untitled",
        "category": category,
        "description": clean(b.get("description"), 2000),
        "key": None, "embed_url": None, "embed_thumb": None,
        "width": None, "height": None, "size": None,
    }

    thumb_key = b.get("thumb_key") or None
    thumb_match = THUMB_RE.match(thumb_key) if thumb_key else None
    if thumb_key and not (thumb_match and storage.exists(thumb_key)):
        thumb_key, thumb_match = None, None

    if b.get("type") == "embed":
        embed = parse_embed(b.get("embed_url"))
        if not embed:
            return fail("Paste a valid YouTube or Vimeo link.")
        work.update(id=thumb_match.group(1) if thumb_match else uuid.uuid4().hex[:12],
                    type="embed", embed_url=embed["embed"], embed_thumb=embed["thumb"],
                    thumb_key=thumb_key)
    else:
        key = b.get("key") or ""
        m = KEY_RE.match(key)
        if not m or m.group(2) not in CONTENT_TYPES:
            return fail("Invalid file.")
        if not storage.exists(key):
            return fail("The file did not arrive in storage - the upload may have failed.")
        if thumb_match and thumb_match.group(1) != m.group(1):
            thumb_key = None
        work.update(id=m.group(1), type="video" if m.group(2) in VIDEO_EXT else "image",
                    key=key, thumb_key=thumb_key, size=size_int(b.get("size")),
                    width=pos_int(b.get("width")), height=pos_int(b.get("height")))

    try:
        with db() as conn:
            row = conn.execute(
                """INSERT INTO works (id, position, title, category, description, type, key, thumb_key,
                                      embed_url, embed_thumb, width, height, size)
                   VALUES (%(id)s, (SELECT COALESCE(MIN(position), 0) - 1 FROM works), %(title)s,
                           %(category)s, %(description)s, %(type)s, %(key)s, %(thumb_key)s,
                           %(embed_url)s, %(embed_thumb)s, %(width)s, %(height)s, %(size)s)
                   RETURNING *""", work).fetchone()
    except psycopg.errors.UniqueViolation:
        return fail("This file was already added.", 409)
    invalidate()
    return jsonify(work=public_work(row_to_work(row))), 201


@admin.put("/api/works/<wid>")
@api
def update_work(wid):
    b = request.get_json(silent=True) or {}
    if "category" in b and b["category"] not in CAT_NAMES:
        return fail("Choose a category.")
    with db() as conn:
        cur = conn.execute("SELECT * FROM works WHERE id = %s FOR UPDATE", (wid,)).fetchone()
        if not cur:
            return fail("Not found.", 404)
        title = (clean(b["title"], 120) or "Untitled") if "title" in b else cur["title"]
        category = b["category"] if "category" in b else cur["category"]
        desc = clean(b["description"], 2000) if "description" in b else cur["description"]
        row = conn.execute(
            "UPDATE works SET title=%s, category=%s, description=%s WHERE id=%s RETURNING *",
            (title, category, desc, wid)).fetchone()
    invalidate()
    return jsonify(work=public_work(row_to_work(row)))


@admin.delete("/api/works/<wid>")
@api
def delete_work(wid):
    with db() as conn:
        removed = conn.execute(
            "DELETE FROM works WHERE id = %s RETURNING key, thumb_key", (wid,)).fetchone()
    if not removed:
        return fail("Not found.", 404)
    invalidate()
    storage.delete([removed["key"], removed["thumb_key"]])   # remove the files from R2
    return jsonify(ok=True)


@admin.post("/api/reorder")
@api
def reorder():
    ids = (request.get_json(silent=True) or {}).get("ids")
    if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
        return fail("Bad request.")
    with db() as conn:
        with conn.cursor() as cur:
            cur.executemany("UPDATE works SET position = %s WHERE id = %s",
                            [(n, i) for n, i in enumerate(ids)])
            # works not in the list keep their relative order after the listed ones
            cur.execute(
                """UPDATE works w SET position = %s + r.rn
                   FROM (SELECT id, row_number() OVER (ORDER BY position, created DESC) AS rn
                         FROM works WHERE id <> ALL(%s)) r
                   WHERE w.id = r.id""", (len(ids), ids))
    invalidate()
    return jsonify(ok=True)


@admin.put("/api/settings")
@api
def update_settings():
    b = request.get_json(silent=True) or {}
    new = {k: clean(b[k], n) for k, n in TEXT_LIMITS.items() if k in b}
    if "phone" in new:
        new["phone"] = re.sub(r"[^0-9+()\-.\s]", "", new["phone"]).strip()
    if "name" in new and not new["name"]:
        new["name"] = DEFAULT_SETTINGS["name"]
    if "accent" in b:
        new["accent"] = b["accent"] if re.fullmatch(r"#[0-9a-fA-F]{6}", str(b["accent"])) \
            else DEFAULT_SETTINGS["accent"]
    for k in URL_FIELDS:
        if k in b:
            new[k] = clean_url(b[k])
    if "tools" in b:
        raw = b["tools"]
        if not isinstance(raw, list):
            return fail("Bad tools list.")
        tools = []
        for x in raw[:40]:
            if not isinstance(x, dict):
                continue
            name = clean(x.get("name"), 60)
            if not name:
                continue
            lk = x.get("logo_key") or ""
            if lk and not (TOOL_RE.match(lk) and storage.exists(lk)):
                return fail(f"Logo for {name} was not found - upload it again.")
            tools.append({"name": name, "logo_key": lk})
        new["tools"] = tools
    if "portrait_key" in b:
        pk = b["portrait_key"] or ""
        if pk and not (PORTRAIT_RE.match(pk) and storage.exists(pk)):
            return fail("Portrait upload not found - try again.")
        new["portrait_key"] = pk

    with db() as conn:
        conn.execute("INSERT INTO settings (id, data) VALUES (1, '{}') ON CONFLICT (id) DO NOTHING")
        old = conn.execute("SELECT data FROM settings WHERE id = 1 FOR UPDATE").fetchone()["data"]
        merged = conn.execute(
            "UPDATE settings SET data = data || %s WHERE id = 1 RETURNING data",
            (Jsonb(new),)).fetchone()["data"]
    invalidate()
    if "portrait_key" in new and old.get("portrait_key") and old["portrait_key"] != new["portrait_key"]:
        storage.delete([old["portrait_key"]])
    if "tools" in new:
        gone = {i["logo_key"] for i in tools_list(old) if i["logo_key"]} - \
               {i["logo_key"] for i in new["tools"] if i["logo_key"]}
        storage.delete(sorted(gone))
    result = dict(DEFAULT_SETTINGS)
    result.update(merged)
    return jsonify(settings=settings_out(result))


app.register_blueprint(admin)

if __name__ == "__main__":
    app.run(debug=True, port=int(os.environ.get("PORT", 5000)))
