"""FastAPI application entry point for ProductPulse AI (V0 Technical Validation)."""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.v1.routes import router as v1_router

ALLOWED_LOCAL_ORIGINS: list[str] = [
    "http://localhost:3000",
    "http://127.0.0.1:3000",
]


def create_app() -> FastAPI:
    """Create and configure the versioned V0 FastAPI application."""
    application = FastAPI(
        title="ProductPulse AI API (V0)",
        version="0.1.0-v0",
        description="Governed analytics (POC-06) and Hybrid RAG (POC-07) V0 API.",
    )
    application.add_middleware(
        CORSMiddleware,
        allow_origins=ALLOWED_LOCAL_ORIGINS,
        allow_credentials=False,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Content-Type", "Authorization"],
    )
    application.include_router(v1_router)
    return application


app = create_app()
