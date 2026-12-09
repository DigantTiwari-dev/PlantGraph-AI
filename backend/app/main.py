from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.auth_routes import auth_router
from app.api.routes import router as api_router
from app.config import settings
from app.database.relate_client import RelateDatabaseError, relate_client

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger("plantgraph")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    try:
        health = relate_client.health_check()
        logger.info(
            "Connected to persistent Relate database at %s (%s nodes, %s relationships)",
            health["database"],
            health["node_count"],
            health["relationship_count"],
        )
    except RelateDatabaseError as exc:
        logger.warning("Relate database check on startup: %s", exc)
    yield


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
app.include_router(api_router)


@app.get("/")
def root():
    return {
        "name": "PlantGraph AI",
        "database": "Relate embedded graph database",
        "docs": "/docs",
        "health": "/api/health",
    }
