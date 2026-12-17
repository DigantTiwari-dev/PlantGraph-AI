from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.api.auth_routes import auth_router, workspace_router
from app.api.routes import router as api_router
from app.config import settings
from app.database.relate_client import RelateDatabaseError, relate_client
from app.services.batch_service import batch_manager

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger("plantgraph")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    if "change-in-production" in settings.jwt_secret_key:
        logger.warning(
            "JWT_SECRET_KEY is using the development default. Set JWT_SECRET_KEY in .env before production deployment."
        )
    try:
        health = relate_client.validate_storage_on_startup()
        logger.info(
            "Relate storage check (mode=%s, status=%s) at %s (%s nodes, %s relationships)",
            health["storage_mode"],
            health["status"],
            health["database"],
            health["node_count"],
            health["relationship_count"],
        )
    except RelateDatabaseError as exc:
        logger.warning("Relate database check on startup: %s", exc)
    try:
        batch_manager.start()
        cleaned = batch_manager.cleanup_abandoned_uploads()
        if cleaned:
            logger.info("Cleaned up %s abandoned temporary batch directory/directories.", cleaned)
        resumed = batch_manager.recover_interrupted_batches()
        if resumed:
            logger.info("Resumed %s interrupted batch document job(s) after startup.", resumed)
    except Exception as exc:
        logger.warning("Batch recovery skipped on startup: %s", exc)
    yield
    batch_manager.shutdown(wait=False)


app = FastAPI(
    title="PlantGraph AI API",
    description="Industrial plant knowledge graph & LangGraph intelligence backed by Relate embedded graph database.",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth_router)
app.include_router(workspace_router)
app.include_router(api_router)


FRONTEND_DIST_DIR = settings.resolve_path("./frontend/dist")
FRONTEND_INDEX = FRONTEND_DIST_DIR / "index.html"

if FRONTEND_INDEX.is_file():
    assets_dir = FRONTEND_DIST_DIR / "assets"
    if assets_dir.is_dir():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="frontend-assets")

    @app.get("/", include_in_schema=False)
    def serve_spa_root():
        return FileResponse(str(FRONTEND_INDEX))

    @app.get("/{full_path:path}", include_in_schema=False)
    def serve_spa_fallback(full_path: str):
        if full_path == "api" or full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="API endpoint not found.")
        dist_root = FRONTEND_DIST_DIR.resolve()
        candidate = (dist_root / full_path).resolve()
        if candidate.is_file() and dist_root in candidate.parents:
            return FileResponse(str(candidate))
        return FileResponse(str(FRONTEND_INDEX))
else:
    @app.get("/")
    def root():
        return {
            "name": "PlantGraph AI",
            "database": "Relate embedded graph database",
            "docs": "/docs",
            "health": "/api/health",
        }
