"""FastAPI application entrypoint for TallyFlow Enterprise."""

from __future__ import annotations

import logging
from pathlib import Path
import sys
from fastapi import FastAPI, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, FileResponse
from fastapi.staticfiles import StaticFiles

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from backend.app.config import settings
from src.version import __version__
from backend.app.routers import (
    health,
    auth,
    companies,
    masters,
    bills,
    payments,
    vendors,
    audit,
    users,
    tally,
    pending,
    attachments,
    settings as settings_router,
    reports,
    vouchers,
    customers,
    tds,
    imports,
    banking,
    journals,
    contra,
    licence as licence_router,
)
from backend.app.services import licence
from starlette.concurrency import run_in_threadpool

# Configure logging
logging.basicConfig(level=getattr(logging, settings.LOG_LEVEL, logging.INFO))
logger = logging.getLogger("tallyflow_api")


def _attach_error_log() -> Path | None:
    """Write API errors (with tracebacks) to <data dir>/logs/errors.log.

    Uvicorn reconfigures logging when it starts, and the desktop build has no
    console, so errors used to vanish: the user saw only "Server Error".
    """
    try:
        from logging.handlers import RotatingFileHandler
        from src.app_paths import get_data_dir
        log_dir = get_data_dir() / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        path = log_dir / "errors.log"
        if not any(getattr(h, "baseFilename", None) == str(path) for h in logger.handlers):
            handler = RotatingFileHandler(path, maxBytes=2 * 1024 * 1024, backupCount=2, encoding="utf-8")
            handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
            handler.setLevel(logging.WARNING)
            logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        return path
    except Exception:
        return None


ERROR_LOG = _attach_error_log()

app = FastAPI(
    title="TallyFlow API",
    description="Statutory MCA-Compliant ERP Automation Gateway for Tally Prime Port 9000",
    version=__version__,
    docs_url="/docs",
    redoc_url="/redoc",
    openapi_url="/openapi.json",
)

# Usable without a licensed Tally: signing in, choosing / starting Tally, and the licence check itself.
OPEN_WITHOUT_LICENCE = ("/api/health", "/api/auth", "/api/licence", "/api/tally")


# Added before CORS, so the refusal still carries the CORS headers.
@app.middleware("http")
async def licensed_tally_only(request: Request, call_next):
    path = request.url.path
    if (path.startswith("/api/") and request.method != "OPTIONS"
            and not any(path == p or path.startswith(p + "/") for p in OPEN_WITHOUT_LICENCE)):
        max_age = 30.0 if request.method == "GET" else 2.0      # ask again before anything is saved
        if await run_in_threadpool(licence.blocked, max_age):
            return JSONResponse(status_code=423, content={"detail": {"code": licence.CODE, "message": licence.MESSAGE}})
    return await call_next(request)


# Restrictive CORS Configuration
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["*"],
)


# Exception handler to prevent stack traces leaking to clients (Ground Rule 8)
@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    import uuid
    ref = uuid.uuid4().hex[:6].upper()
    logger.error("Unhandled error [ref %s] %s %s", ref, request.method, request.url.path, exc_info=exc)
    for h in logger.handlers:
        try:
            h.flush()
        except Exception:
            pass
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={"detail": (f"Something went wrong in TallyFlow ({type(exc).__name__}, ref {ref}). "
                            "Details are saved in logs\\errors.log in the TallyFlow data folder; "
                            f"please send that file to support.")},
    )


# Register API Routers
app.include_router(health.router)
app.include_router(licence_router.router)
app.include_router(auth.router)
app.include_router(companies.router)
app.include_router(masters.router)
app.include_router(bills.router)
app.include_router(payments.router)
app.include_router(vendors.router)
app.include_router(audit.router)
app.include_router(users.router)
app.include_router(tally.router)
app.include_router(pending.router)
app.include_router(attachments.router)
app.include_router(settings_router.router)
app.include_router(reports.router)
app.include_router(vouchers.router)
app.include_router(customers.router)
app.include_router(tds.router)
app.include_router(imports.router)
app.include_router(banking.router)
app.include_router(journals.router)
app.include_router(contra.router)


def _grant_permission_once(db, perm: str, if_any: set) -> None:
    """A newly added permission is granted once to limited users who already had
    `if_any` of the related permissions, so nobody loses access on update."""
    from backend.app.models import AppSetting, User
    key = f"perm_{perm}_granted"
    if db.get(AppSetting, key):
        return
    for u in db.query(User).all():
        perms = [p.strip() for p in (u.permissions or "").split(",") if p.strip()]
        if (u.permissions or "ALL") != "ALL" and perm not in perms and (if_any & set(perms)):
            u.permissions = ",".join(perms + [perm])
    db.add(AppSetting(key=key, value="true"))
    db.commit()


def _grant_pending_permission_once(db) -> None:
    """v2.0.10: Pending screen, for users who could add or pay bills."""
    _grant_permission_once(db, "pending", {"add_bill", "pay_bill"})


def _grant_invoice_permission_once(db) -> None:
    """v2.0.15: Add Invoice, for users who could already receive payments from customers."""
    _grant_permission_once(db, "add_invoice", {"receive_payment"})


def _grant_bank_permission_once(db) -> None:
    """v2.1.11: Bank reconciliation, for users who could already see the reports (GST, TDS, bills and payments)."""
    _grant_permission_once(db, "bank_reconcile", {"reports"})


def _grant_reports_permission_once(db) -> None:
    """v2.0.11: Reports, for users who could already see supplier statements."""
    _grant_permission_once(db, "reports", {"all_suppliers"})


def init_system_database() -> None:
    """Ensure database directories, tables, and default admin account exist on any fresh PC setup."""
    try:
        from backend.app.db import engine, Base, SessionLocal
        from backend.app.models import User, PendingEntry, AppSetting, Attachment, VoucherRecord, TdsSection, VendorTaxProfile, JournalEntry  # noqa: F401  (registers tables)
        from src.audit_service import init_audit_db
        from src.auth_service import hash_password

        Base.metadata.create_all(bind=engine)
        try:  # v2.1.2: one new column on an existing table (create_all does not add columns)
            from sqlalchemy import inspect, text
            if "tds_default" not in {c["name"] for c in inspect(engine).get_columns("vendor_tax_profiles")}:
                with engine.begin() as conn:
                    conn.execute(text("ALTER TABLE vendor_tax_profiles ADD COLUMN tds_default VARCHAR"))
        except Exception as e:
            logger.warning(f"vendor_tax_profiles.tds_default column check skipped: {e}")
        try:  # v2.1.8: TDS challan details on tds_deposits
            from sqlalchemy import inspect, text
            have = {c["name"] for c in inspect(engine).get_columns("tds_deposits")}
            new_cols = {"challan_no": "VARCHAR", "bank_account": "VARCHAR", "paid_on": "VARCHAR", "amount": "FLOAT", "tally_ref": "VARCHAR", "supplier": "VARCHAR"}
            with engine.begin() as conn:
                for col, typ in new_cols.items():
                    if col not in have:
                        conn.execute(text(f"ALTER TABLE tds_deposits ADD COLUMN {col} {typ}"))
        except Exception as e:
            logger.warning(f"tds_deposits column check skipped: {e}")
        try:  # bank reconciliation: the finished month's snapshot (databases made before it was added)
            from sqlalchemy import inspect, text
            if "snapshot" not in {c["name"] for c in inspect(engine).get_columns("bank_recons")}:
                with engine.begin() as conn:
                    conn.execute(text("ALTER TABLE bank_recons ADD COLUMN snapshot TEXT"))
        except Exception as e:
            logger.warning(f"bank_recons.snapshot column check skipped: {e}")
        try:  # v2.1.8: the readable `entries` view over voucher_records (open the database in any SQLite tool)
            from backend.app.services import entries as _entries
            _entries.ensure_view(engine)
        except Exception as e:
            logger.warning(f"entries view skipped: {e}")
        init_audit_db()

        with SessionLocal() as db:
            try:
                from backend.app.services import tds_master
                tds_master.seed_missing(db)  # v2.1.0: TDS master (adds missing built-in rows, never edits existing ones)
            except Exception as e:  # never let the TDS master stop the rest of start-up (e.g. creating the admin)
                db.rollback()
                logger.warning(f"TDS master seeding skipped: {e}")
            _grant_pending_permission_once(db)
            _grant_reports_permission_once(db)
            _grant_invoice_permission_once(db)
            _grant_bank_permission_once(db)
            admin_user = db.query(User).filter(User.username == "admin").first()
            if not admin_user:
                admin_user = User(
                    username="admin",
                    password_hash=hash_password("Admin@2026Secure"),
                    role="admin",
                    full_name="System Administrator",
                    email="admin@tallyflow.local",
                    assigned_companies="ALL",
                    permissions="ALL",
                    is_active=1,
                    created_by="system",
                )
                db.add(admin_user)
                db.commit()
    except Exception as e:
        logger.warning(f"Database auto-init notice: {e}")


@app.on_event("startup")
def on_startup() -> None:
    init_system_database()


# Trigger initial table setup on import
init_system_database()


# ------------------------------------------------------------------------------
# Production SPA Serving: Serve Compiled React App from frontend/dist
# ------------------------------------------------------------------------------
from src.app_paths import get_frontend_dist
FRONTEND_DIST = get_frontend_dist()

NO_CACHE_HEADERS = {
    "Cache-Control": "no-cache, no-store, must-revalidate, max-age=0",
    "Pragma": "no-cache",
    "Expires": "0",
    "Clear-Site-Data": '"cache"',
}

if FRONTEND_DIST.exists() and (FRONTEND_DIST / "index.html").is_file():
    assets_dir = FRONTEND_DIST / "assets"
    if assets_dir.exists():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

    @app.get("/favicon.svg", include_in_schema=False)
    def favicon():
        fav = FRONTEND_DIST / "favicon.svg"
        if fav.exists():
            return FileResponse(fav)
        return JSONResponse(status_code=404, content={"detail": "Not found"})

    @app.get("/", include_in_schema=False)
    def serve_index():
        return FileResponse(FRONTEND_DIST / "index.html", headers=NO_CACHE_HEADERS)

    @app.get("/{full_path:path}", include_in_schema=False)
    def serve_spa(full_path: str):
        # Do not catch API or Swagger documentation routes
        if full_path.startswith("api/") or full_path in ("docs", "redoc", "openapi.json"):
            return JSONResponse(status_code=404, content={"detail": "Not found"})
        target_file = FRONTEND_DIST / full_path
        if full_path and target_file.is_file():
            return FileResponse(target_file)
        return FileResponse(FRONTEND_DIST / "index.html", headers=NO_CACHE_HEADERS)
else:
    @app.get("/")
    def root():
        return {
            "name": "TallyFlow API",
            "version": __version__,
            "docs": "/docs",
            "status": "active",
        }
