"""FastAPI application entry point for ProductPulse AI (V0 Technical Validation)."""

from __future__ import annotations

import os

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.v1.routes import router as v1_router

ALLOWED_LOCAL_ORIGINS: list[str] = [
    "http://localhost:3000",
    "http://127.0.0.1:3000",
]


def parse_cors_origins(raw: str | None) -> list[str]:
    """Parse comma-separated CORS origins, falling back to local Next.js defaults."""
    if not raw or not raw.strip():
        return list(ALLOWED_LOCAL_ORIGINS)
    parsed = [item.strip().rstrip("/") for item in raw.split(",") if item.strip()]
    return parsed if parsed else list(ALLOWED_LOCAL_ORIGINS)


def create_app() -> FastAPI:
    """Create and configure the versioned V0 FastAPI application."""
    allowed_origins = parse_cors_origins(os.getenv("CORS_ALLOWED_ORIGINS"))
    application = FastAPI(
        title="ProductPulse AI API (V0)",
        version="0.1.0-v0",
        description="Governed analytics (POC-06), Hybrid RAG (POC-07), SSE (POC-10), and Auth (POC-05) V0 API.",
    )
    application.add_middleware(
        CORSMiddleware,
        allow_origins=allowed_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    application.include_router(v1_router)
    return application


app = create_app()
