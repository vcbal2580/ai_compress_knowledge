import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from ..core.database import init_db
from ..core.exceptions import QuotaExceededError
from .routes import chat, memory, keys, admin

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("AI Warehouse starting up...")
    await init_db()
    logger.info("Database ready.")
    yield
    logger.info("AI Warehouse shut down.")


def create_app() -> FastAPI:
    app = FastAPI(
        title="AI Warehouse",
        description=(
            "Multi-tenant AI conversation history: structural compression + "
            "adaptive retrieval. Provide long-term memory for any LLM application."
        ),
        version="0.1.0",
        lifespan=lifespan,
        docs_url="/docs",
        redoc_url="/redoc",
    )

    # ── Global exception handlers ─────────────────────────────────────────────
    @app.exception_handler(QuotaExceededError)
    async def _quota_handler(request: Request, exc: QuotaExceededError):
        return JSONResponse(
            status_code=429,
            content={
                "error": "quota_exceeded",
                "message": str(exc),
                "reset_at": exc.reset_at,
            },
        )

    # ── Routers ───────────────────────────────────────────────────────────────
    app.include_router(chat.router, prefix="/v1", tags=["Chat"])
    app.include_router(memory.router, prefix="/v1", tags=["Memory"])
    app.include_router(keys.router, prefix="/v1", tags=["API Keys"])
    app.include_router(admin.router, tags=["Admin"])

    # ── Health ────────────────────────────────────────────────────────────────
    @app.get("/health", tags=["Infra"])
    async def health():
        return {"status": "ok", "version": "0.1.0"}

    return app


app = create_app()
