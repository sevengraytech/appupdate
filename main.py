"""
CryptoVault / StrongNode Capitals — FastAPI Application Entry Point
"""
import logging
import os
from pathlib import Path
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.orm import Session

from backend.core.database import engine, Base, SessionLocal, run_sqlite_auto_migrations
from backend.core.config import settings
from backend.core.visitor_middleware import (
    VisitorLoggingMiddleware,
    start_visitor_log_purge_daemon,
)

from backend.models.models import InvestmentPlan, User, KYCStatus
from backend.core.security import get_password_hash

# ── Logging ──────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

# ── Seed data ────────────────────────────────────────────────────────────────

PLANS_SEED = [
    {"name": "Starter", "daily_roi": 0.8, "min_amount": 50, "max_amount": 999, "duration_days": 30, "description": "Beginner-friendly plan with steady daily returns."},
    {"name": "Growth", "daily_roi": 1.5, "min_amount": 1000, "max_amount": 4999, "duration_days": 60, "description": "Balanced growth for intermediate investors."},
    {"name": "Premium", "daily_roi": 2.2, "min_amount": 5000, "max_amount": 24999, "duration_days": 90, "description": "High-yield premium investment tier."},
    {"name": "Elite", "daily_roi": 3.0, "min_amount": 25000, "max_amount": 1000000, "duration_days": 120, "description": "Elite-level plan for large-scale investors."},
]


def seed_investment_plans():
    """Insert default investment plans if table is empty."""
    db: Session = SessionLocal()
    try:
        existing = db.query(InvestmentPlan).count()
        if existing == 0:
            for plan_data in PLANS_SEED:
                db.add(InvestmentPlan(**plan_data))
            db.commit()
            logger.info("✅ Seeded %d investment plans", len(PLANS_SEED))
        else:
            logger.info("ℹ️  Investment plans already seeded (%d found)", existing)
    except Exception as e:
        db.rollback()
        logger.warning("Seed plans skipped: %s", e)
    finally:
        db.close()


def seed_admin_user():
    """Create default admin user if not exists."""
    db: Session = SessionLocal()
    try:
        admin_email = "strongnodecapital@mailfence.com"
        existing = db.query(User).filter(User.email == admin_email).first()
        if not existing:
            admin = User(
                email=admin_email,
                full_name="Admin StrongNode",
                hashed_password=get_password_hash("Admin@123456"),
                mobile="+1234567890",
                country="US",
                address="123 Admin St",
                city="New York",
                state="NY",
                date_of_birth="1990-01-01",
                wallet_address="0x" + "a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6e7f8a9b0",
                balance=0.0,
                is_active=True,
                is_admin=True,
                email_verified=True,
                registration_completed=True,
                kyc_status=KYCStatus.APPROVED,
                referral_code="ADMIN-REF-001",
            )
            db.add(admin)
            db.commit()
            logger.info("✅ Seeded admin user: %s", admin_email)
        else:
            logger.info("ℹ️  Admin user already exists")
    except Exception as e:
        db.rollback()
        logger.warning("Seed admin skipped: %s", e)
    finally:
        db.close()


def seed_second_admin():
    """Seed second admin email."""
    db: Session = SessionLocal()
    try:
        admin_email2 = "sweetmail@gmail.com"
        existing = db.query(User).filter(User.email == admin_email2).first()
        if not existing:
            admin2 = User(
                email=admin_email2,
                full_name="Admin SweetMail",
                hashed_password=get_password_hash("Admin@123456"),
                mobile="+1987654321",
                country="US",
                address="456 Admin Ave",
                city="Los Angeles",
                state="CA",
                date_of_birth="1992-06-15",
                wallet_address="0x" + "f0e1d2c3b4a5968778695a4b3c2d1e0f",
                balance=0.0,
                is_active=True,
                is_admin=True,
                email_verified=True,
                registration_completed=True,
                kyc_status=KYCStatus.APPROVED,
                referral_code="ADMIN-REF-002",
            )
            db.add(admin2)
            db.commit()
            logger.info("✅ Seeded second admin: %s", admin_email2)
    except Exception as e:
        db.rollback()
        logger.warning("Seed second admin skipped: %s", e)
    finally:
        db.close()


# ── Lifecycle ────────────────────────────────────────────────────────────────

@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application startup / shutdown lifecycle."""
    logger.info("🚀 CryptoVault starting up...")

    # 1. Create tables
    Base.metadata.create_all(bind=engine)
    logger.info("✅ Database tables created / verified")

    # 2. Run auto-migrations for missing columns
    run_sqlite_auto_migrations()
    logger.info("✅ Auto-migrations applied")

    # 3. Seed data
    seed_investment_plans()
    seed_admin_user()
    seed_second_admin()

    # 4. Start visitor log purge daemon
    start_visitor_log_purge_daemon()
    logger.info("✅ Visitor log purge daemon started")

    yield

    logger.info("🛑 CryptoVault shutting down...")


# ── FastAPI App ──────────────────────────────────────────────────────────────

app = FastAPI(
    title="CryptoVault API",
    description="Crypto Investment Platform Backend",
    version="2.0.0",
    lifespan=lifespan,
)

# ── CORS ─────────────────────────────────────────────────────────────────────
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# ── Visitor Logging Middleware ──────────────────────────────────────────────
app.add_middleware(VisitorLoggingMiddleware)

# ── Static Files (frontend) ─────────────────────────────────────────────────
frontend_path = Path(__file__).parent / "frontend"
if frontend_path.exists():
    assets_path = frontend_path / "assets"
    if assets_path.exists():
        app.mount("/static", StaticFiles(directory=str(assets_path)), name="frontend-assets")
        logger.info("✅ Frontend assets mounted at /static")

    uploads_path = frontend_path / "uploads"
    if uploads_path.exists():
        app.mount("/uploads", StaticFiles(directory=str(uploads_path)), name="frontend-uploads")
        logger.info("✅ Frontend uploads mounted at /uploads")

    @app.get("/favicon.ico", include_in_schema=False)
    async def favicon():
        ico = frontend_path / "favicon.ico"
        if ico.exists():
            return FileResponse(ico)
        raise HTTPException(status_code=404)

    logger.info("✅ Frontend static files served from: %s", frontend_path)
else:
    logger.warning("⚠️  Frontend directory not found at: %s", frontend_path)

# ── Import & include routers ────────────────────────────────────────────────
from backend.routers import auth
from backend.routers import user
from backend.routers import transactions
from backend.routers import investments
from backend.routers import profits
from backend.routers import loans
from backend.routers import admin as admin_router
from backend.routers import claimback
from backend.routers import chatbot
from backend.routers import password_reset
from backend.routers import referrals
from backend.routers import visits

app.include_router(auth.router)
app.include_router(user.router)
app.include_router(transactions.router)
app.include_router(investments.router)
app.include_router(profits.router)
app.include_router(loans.router)
app.include_router(admin_router.router)
app.include_router(claimback.router)
app.include_router(chatbot.router)
app.include_router(password_reset.router)
app.include_router(referrals.router)
app.include_router(visits.router)


# ── Health Check ─────────────────────────────────────────────────────────────

@app.get("/health")
def health_check():
    return {"status": "healthy", "version": "2.0.0"}


@app.get("/api/health")
def api_health():
    return {"status": "healthy", "version": "2.0.0"}


# ── Frontend HTML fallback ───────────────────────────────────────────────────

@app.get("/", include_in_schema=False)
async def serve_index():
    if (frontend_path / "index.html").exists():
        return FileResponse(frontend_path / "index.html")
    raise HTTPException(status_code=404)

@app.get("/{page_name}", include_in_schema=False)
async def serve_frontend_page(page_name: str = "index"):
    if page_name in ("health", "api", "docs", "redoc", "openapi.json"):
        raise HTTPException(status_code=404)
    file_path = frontend_path / f"{page_name}.html"
    if file_path.exists():
        return FileResponse(file_path)
    if (frontend_path / "index.html").exists():
        return FileResponse(frontend_path / "index.html")
    raise HTTPException(status_code=404)


# ── Entry point ──────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=int(os.environ.get("PORT", 8080)), reload=True)

