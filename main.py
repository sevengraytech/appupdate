from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware
from backend.core.database import engine, SessionLocal, Base, run_sqlite_auto_migrations
from backend.models import models
from backend.routers import auth, user, transactions, investments, profits, loans, admin, claimback, password_reset, chatbot, visits
from backend.routers.referrals import router as referrals_router
from backend.core.crawl_protection import CrawlProtectionMiddleware, generate_challenge_token, generate_form_timing_token



import os
from backend.core.config import settings



Base.metadata.create_all(bind=engine)

# ── Auto-migrate: add any columns the model defines that the DB doesn't yet have ──
def _run_migrations():
    """
    Adds missing columns and tables on every startup.
    Safe to run repeatedly — skips anything that already exists.
    """
    import sqlite3 as _sqlite3
    db_path = engine.url.database
    conn = _sqlite3.connect(db_path)
    cur = conn.cursor()

    # ── Column migrations ─────────────────────────────────────────────────
    migrations = {
        "users": [
            ("registration_completed",      "BOOLEAN NOT NULL DEFAULT 0"),
            ("activation_token",            "VARCHAR"),
            ("activation_token_expires_at", "DATETIME"),

            # Referral system columns (needed by current User model)
            ("referral_code",              "VARCHAR"),
            ("referrer_user_id",          "INTEGER"),
            ("force_password_reset",     "BOOLEAN NOT NULL DEFAULT 0"),
        ],
        "investments": [
            ("last_compounded_at", "DATETIME"),
        ],
    }

    for table, columns in migrations.items():
        cur.execute(f"PRAGMA table_info({table})")
        existing = {row[1] for row in cur.fetchall()}
        for col_name, col_def in columns:
            if col_name not in existing:
                cur.execute(f"ALTER TABLE {table} ADD COLUMN {col_name} {col_def}")
                print(f"✅ Migration: added {table}.{col_name}")

    # ── Table creation (for tables not caught by create_all on existing DBs) ─
    cur.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='password_reset_tokens'"
    )
    if not cur.fetchone():
        cur.execute("""
            CREATE TABLE password_reset_tokens (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id    INTEGER NOT NULL,
                email      VARCHAR NOT NULL,
                token_hash VARCHAR NOT NULL,
                expires_at DATETIME NOT NULL,
                used       BOOLEAN DEFAULT 0,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        """)
        cur.execute("CREATE INDEX idx_prt_token_hash ON password_reset_tokens(token_hash)")
        cur.execute("CREATE INDEX idx_prt_user_id    ON password_reset_tokens(user_id)")
        print("✅ Migration: created password_reset_tokens table")

    conn.commit()
    conn.close()

_run_migrations()

app = FastAPI(title="StrongNodeCapital API", version="2.0.0", docs_url="/docs")
app.add_middleware(GZipMiddleware, minimum_size=1000)

from backend.core.visitor_middleware import VisitorLoggingMiddleware, start_visitor_log_purge_daemon

app.add_middleware(VisitorLoggingMiddleware, enabled=True)

# Periodically purge visitor logs older than retention window
start_visitor_log_purge_daemon()


def _run_monthly_compound():
    """Background job: compounds interest for all users on the 1st of each month."""
    import threading, secrets
    from datetime import datetime
    from backend.models.models import Investment, User, InvestmentStatus, ProfitLog, Transaction, TransactionType

    def _compound():
        db = SessionLocal()
        try:
            now = datetime.utcnow()
            users = db.query(User).all()
            for user in users:
                investments = db.query(Investment).filter(
                    Investment.user_id == user.id,
                    Investment.status == InvestmentStatus.ACTIVE
                ).all()
                for inv in investments:
                    last_compounded = inv.last_compounded_at or inv.start_date
                    if (now - last_compounded).total_seconds() < 30 * 24 * 3600:
                        continue
                    inv.last_compounded_at = now
                    monthly_rate = inv.plan.daily_roi * 30
                    compound_gain = round(inv.amount * (monthly_rate / 100), 4)
                    if compound_gain > 0:
                        inv.amount += compound_gain
                        user.balance += compound_gain
                        user.total_profit += compound_gain
                        inv.total_profit_earned += compound_gain
                        db.add(ProfitLog(
                            user_id=user.id, investment_id=inv.id,
                            amount=compound_gain, description="Monthly compound interest"
                        ))
                        db.add(Transaction(
                            user_id=user.id, type=TransactionType.PROFIT,
                            amount=compound_gain, status=TransactionStatus.COMPLETED,
                            description=f"Monthly compound interest — Investment #{inv.id}",
                            reference="AUTO-CMP-" + secrets.token_hex(6).upper()
                        ))
            db.commit()
        except Exception:
            pass
        finally:
            db.close()

    t = threading.Thread(target=_compound, daemon=True)
    t.start()


from apscheduler.schedulers.background import BackgroundScheduler

def _start_monthly_compound_scheduler():
    scheduler = BackgroundScheduler()
    scheduler.add_job(
        _run_monthly_compound,
        "cron",
        day=1,
        hour=0,
        minute=1,
        id="monthly_compound_interest"
    )
    scheduler.start()


_start_monthly_compound_scheduler()


from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.status import HTTP_422_UNPROCESSABLE_ENTITY

@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request, exc):
    # Extract simple error messages to avoid ValueError serialization issues
    details = []
    for error in exc.errors():
        detail = {
            "field": ".".join(str(loc) for loc in error["loc"]),
            "message": str(error["msg"])
        }
        details.append(detail)
    
    return JSONResponse(
        status_code=HTTP_422_UNPROCESSABLE_ENTITY,
        content={
            "success": False,
            "error": "Validation failed",
            "details": details,
            "message": "Please check your input data and try again."
        }
    )

app.add_middleware(
    CORSMiddleware, allow_origins=["*"],
    allow_credentials=True, allow_methods=["*"], allow_headers=["*"],
)

app.include_router(auth.router)
app.include_router(user.router)
app.include_router(transactions.router)
app.include_router(investments.router)
app.include_router(profits.router)
app.include_router(loans.router)
app.include_router(admin.router)
app.include_router(claimback.router)
app.include_router(password_reset.router)
app.include_router(chatbot.router)
app.include_router(referrals_router)
app.include_router(visits.router)


# ── Anti-crawling challenge endpoints ──────────────────────────────────────

@app.get("/api/challenge-token")
def get_challenge_token():
    """Return a time-limited HMAC challenge token for form submissions."""
    token, _ = generate_challenge_token()
    return {"challenge_token": token}


@app.get("/api/form-timing-token")
def get_form_timing_token():
    """Return a one-time timing token for bot detection on forms."""
    token = generate_form_timing_token()
    return {"form_timing_token": token}


frontend_dir = os.path.join(os.path.dirname(__file__), "frontend")
uploads_dir = os.path.join(frontend_dir, "uploads")
os.makedirs(uploads_dir, exist_ok=True)

app.mount("/uploads", StaticFiles(directory=uploads_dir), name="uploads")
app.mount("/static", StaticFiles(directory=frontend_dir), name="static")

@app.get("/robots.txt")
def robots_txt():
    content = (
        "User-agent: *\n"
        "Disallow: /\n"
        "Disallow: /dashboard\n"
        "Disallow: /admin-panel\n"
        "Disallow: /api/\n"
        "Disallow: /uploads/\n"
        "Allow: /$\n"
        "Allow: /login\n"
        "Allow: /register\n"
        "Crawl-delay: 10\n"
    )
    from fastapi.responses import PlainTextResponse
    return PlainTextResponse(content=content, media_type="text/plain")

@app.get("/health")
def health_check():
    """Docker healthcheck endpoint."""
    return {"status": "ok", "app": "StrongNode Capitals"}

@app.get("/")
def read_root():
    return FileResponse(os.path.join(frontend_dir, "index.html"))

@app.get("/dashboard")
def read_dashboard():
    return FileResponse(os.path.join(frontend_dir, "dashboard.html"))

@app.get("/login")
def read_login():
    return FileResponse(os.path.join(frontend_dir, "login.html"))

@app.get("/reset-password")
def read_reset_password():
    return FileResponse(os.path.join(frontend_dir, "reset_password.html"))

@app.get("/activate")
def read_activate():
    return FileResponse(os.path.join(frontend_dir, "activate.html"))

@app.get("/register")
def read_register():
    return FileResponse(os.path.join(frontend_dir, "register.html"))


@app.get("/admin-panel")
def read_admin():
    return FileResponse(os.path.join(frontend_dir, "admin.html"))

@app.on_event("startup")
def validate_production_config():
    """Fail loudly on startup if required production settings are missing."""
    from backend.core.config import settings
    import logging
    _log = logging.getLogger("startup")

    if getattr(settings, "ENVIRONMENT", "development") != "production":
        _log.info("Development mode — skipping production config validation.")
        return

    errors = []
    if not settings.SMTP_PASS:
        errors.append("SMTP_PASS is not set. Email delivery will not work.")
    if not settings.SMTP_USER:
        errors.append("SMTP_USER is not set. Email delivery will not work.")
    if settings.SECRET_KEY in (
        "cryptovault-super-secret-key-change-in-production-2024",
        "change-this-to-a-long-random-secret-in-production",
        "",
    ):
        errors.append("SECRET_KEY is using the default insecure value. Set a strong random secret.")

    if errors:
        for e in errors:
            _log.critical(f"[CONFIG ERROR] {e}")
        raise RuntimeError(
            "Application cannot start: production configuration is incomplete.\n"
            + "\n".join(f"  - {e}" for e in errors)
        )
    _log.info("Production config validated OK.")


@app.on_event("startup")
def seed_data():
    from backend.models.models import InvestmentPlan, User, PromoCode, AdminSettings
    from backend.core.security import get_password_hash
    db = SessionLocal()
    try:
        # Seed investment plans
        if db.query(InvestmentPlan).count() == 0:
            db.add_all([
                InvestmentPlan(name="Starter", daily_roi=0.8, min_amount=50, max_amount=999,
                               duration_days=30, description="Perfect for new investors. Low risk, steady returns."),
                InvestmentPlan(name="Growth", daily_roi=1.5, min_amount=1000, max_amount=4999,
                               duration_days=60, description="Accelerated growth for intermediate investors."),
                InvestmentPlan(name="Premium", daily_roi=2.2, min_amount=5000, max_amount=24999,
                               duration_days=90, description="High-yield plan with maximum ROI potential."),
                InvestmentPlan(name="Elite", daily_roi=3.0, min_amount=25000, max_amount=1000000,
                               duration_days=120, description="Institutional-grade returns for serious investors."),
            ])
            print("✅ Investment plans seeded.")

        # Seed default admin account (force verification + login capability)
        # This ensures the admin can always log in even if the DB already has a partial/old record.
        import secrets as sec
        rand_digits = ''.join(str(sec.randbelow(10)) for _ in range(10))
        admin_mobile = "+" + rand_digits

        admin_email = settings.ADMIN_EMAIL
        admin_password = settings.ADMIN_PASSWORD

        admin_user = db.query(User).filter(User.email == admin_email).first()
        if not admin_user:
            admin_user = User(
                email=admin_email,
                full_name="Platform Admin",
                mobile=admin_mobile,
                country="N/A",
                address="N/A",
                city="N/A",
                state="N/A",
                date_of_birth="1970-01-01",
                hashed_password=get_password_hash(admin_password),
                wallet_address="0x" + sec.token_hex(20),
                is_admin=True,
                is_active=True,
                email_verified=True,
                kyc_status="approved",
                bonus_credited=True,
            )
            db.add(admin_user)

# Force admin flags and password on every startup
        admin_user.is_admin = True
        admin_user.is_active = True
        admin_user.email_verified = True
        
        admin_user.kyc_status = "approved"
        admin_user.bonus_credited = True
        admin_user.hashed_password = get_password_hash(admin_password)

        # Ensure required profile fields exist
        admin_user.full_name = admin_user.full_name or "Platform Admin"
        admin_user.mobile = admin_user.mobile or admin_mobile
        admin_user.country = admin_user.country or "N/A"
        admin_user.address = admin_user.address or "N/A"
        admin_user.city = admin_user.city or "N/A"
        admin_user.state = admin_user.state or "N/A"
        admin_user.wallet_address = admin_user.wallet_address or ("0x" + sec.token_hex(20))
        admin_user.referral_code = admin_user.referral_code or ("REF-" + sec.token_hex(6).upper())

        # Seed default referral percentage setting
        referral_setting = db.query(AdminSettings).filter(AdminSettings.key == "referral_percentage").first()
        if not referral_setting:
            db.add(AdminSettings(key="referral_percentage", value="5.0"))

        db.commit()
        print(f"✅ Admin ensured & forced login: {admin_email} / {admin_password}")

        # Mark extra admin emails (from settings) as admin if they already exist
        for extra_email in settings.admin_emails[1:]:  # skip the primary admin email
            extra_user = db.query(User).filter(User.email == extra_email).first()
            if extra_user and not extra_user.is_admin:
                extra_user.is_admin = True
                extra_user.is_active = True
                print(f"✅ Updated admin role for: {extra_email}")


        # Seed default promo codes
        if db.query(PromoCode).count() == 0:
            db.add_all([
                PromoCode(code="WELCOME100", bonus_amount=100.0, max_uses=500,
                          description="Standard promo — $100 welcome bonus"),
                PromoCode(code="VIP200", bonus_amount=200.0, max_uses=50,
                          description="VIP promo — $200 welcome bonus"),
                PromoCode(code="LAUNCH50", bonus_amount=150.0, max_uses=200,
                          description="Launch special — $150 bonus"),
            ])
            print("✅ Promo codes seeded: WELCOME100, VIP200, LAUNCH50")

        db.commit()
    finally:
        db.close()
