from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse
from slowapi.middleware import SlowAPIMiddleware
from slowapi.errors import RateLimitExceeded

import threading

from sqlalchemy import inspect, text

from app.config import settings
from app.database import engine, Base
from app.limiter import limiter
from app.routers.auth  import router as auth_router
from app.routers.data  import router as data_router
from app.routers.audit import router as audit_router
from app.routers.admin import router as admin_router
from app.routers.assistant import router as assistant_router

# Auto-create all tables on startup (idempotent — safe to run repeatedly)
Base.metadata.create_all(bind=engine)

# create_all never adds columns to a table that already exists — add any
# introduced after the first deploy here (idempotent).
_NEW_USER_COLUMNS = {"whatsapp_phone": "VARCHAR(20)"}
_existing = {c["name"] for c in inspect(engine).get_columns("users")}
for _col, _type in _NEW_USER_COLUMNS.items():
    if _col not in _existing:
        try:
            with engine.begin() as _conn:
                _conn.execute(text(f"ALTER TABLE users ADD COLUMN {_col} {_type}"))
        except Exception:
            pass  # another worker added it first


# ─── Warm the in-memory dataset caches ─────────────────────────────────────────
# Fetching the current dataset from the database can take a minute or more
# (~260MB from AWS), longer than the dashboard waits. Do it once, in the
# background, as soon as the app starts — the dashboard's /data/latest and the
# assistant then answer from memory instead of the first visitor timing out.
def _warm_caches():
    import logging
    from app import assistant_data
    from app.database import SessionLocal
    from app.models import UploadSession
    from app.routers.data import fill_latest_cache
    try:
        db = SessionLocal()
        try:
            session = (db.query(UploadSession).filter(UploadSession.is_active == True)
                       .order_by(UploadSession.uploaded_at.desc()).first())
        finally:
            db.close()
        if session is None:
            return
        loaded = fill_latest_cache(str(session.id))
        if loaded:
            s, rows = loaded
            with assistant_data._lock:
                if assistant_data._cache["session_id"] != str(s.id):
                    assistant_data._cache["dataset"] = assistant_data.Dataset(rows, s.file_name, s.uploaded_at)
                    assistant_data._cache["session_id"] = str(s.id)
        logging.getLogger("uvicorn.error").info("Dataset caches warmed")
    except Exception:
        logging.getLogger("uvicorn.error").exception("Warming dataset caches failed (pages will load it on demand)")


threading.Thread(target=_warm_caches, name="warm-caches", daemon=True).start()

# ─── App ──────────────────────────────────────────────────────────────────────
app = FastAPI(
    title="NIA Antigravity API",
    description="Secure backend for NIA Subscription Intelligence Platform",
    version="1.0.0",
    docs_url="/docs"         if settings.environment == "development" else None,
    redoc_url="/redoc"       if settings.environment == "development" else None,
    openapi_url="/openapi.json" if settings.environment == "development" else None,
)

# ─── Rate Limiting ────────────────────────────────────────────────────────────
# Global: 300 req/minute. Login endpoint has its own 5/minute limit (in auth router).
app.state.limiter = limiter
app.add_middleware(SlowAPIMiddleware)


@app.exception_handler(RateLimitExceeded)
async def _rate_limit_handler(request: Request, exc: RateLimitExceeded):
    return JSONResponse(
        status_code=429,
        content={"detail": "Too many requests — please wait a moment and try again."},
    )


# ─── Security Headers ─────────────────────────────────────────────────────────
@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    response = await call_next(request)
    # Prevent browsers from rendering the page inside a frame (clickjacking)
    response.headers["X-Frame-Options"] = "DENY"
    # Prevent MIME-type sniffing
    response.headers["X-Content-Type-Options"] = "nosniff"
    # Force HTTPS for 1 year once served over TLS
    response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    # Referrer policy — don't leak URL to external sites
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    # Restrict powerful browser features
    response.headers["Permissions-Policy"] = "geolocation=(), microphone=(), camera=()"
    # Content Security Policy — only allow resources from same origin
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; "
        "script-src 'self' 'unsafe-inline'; "   # React build needs inline scripts
        "style-src 'self' 'unsafe-inline'; "    # Inline styles used by Recharts/UI
        "img-src 'self' data:; "
        "font-src 'self'; "
        "connect-src 'self' http://localhost:8020 https://localhost:8020; "
        "frame-ancestors 'none';"
    )
    return response


# ─── Middleware ───────────────────────────────────────────────────────────────
app.add_middleware(GZipMiddleware, minimum_size=1000)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins,
    # Allow localhost/127.0.0.1 on any port (the dev server is on 5190) and
    # any device on the same local WiFi network (192.168.x.x, 10.x.x.x, 172.16-31.x.x)
    allow_origin_regex=r"http://(localhost|127\.0\.0\.1|(192\.168|10\.\d+|172\.(1[6-9]|2\d|3[01]))\.\d+\.\d+):\d+",
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
)

# ─── Routers ─────────────────────────────────────────────────────────────────
app.include_router(auth_router,  prefix="/auth",  tags=["Authentication"])
app.include_router(data_router,  prefix="/data",  tags=["Data"])
app.include_router(audit_router, prefix="/audit", tags=["Audit"])
app.include_router(admin_router, prefix="/admin", tags=["Admin"])
app.include_router(assistant_router, prefix="/assistant", tags=["Assistant"])


# ─── Health ───────────────────────────────────────────────────────────────────
@app.get("/health", tags=["Health"])
def health():
    return {"status": "ok", "service": "nia-antigravity-api", "version": "1.0.0"}
