"""Vercel Python ASGI entrypoint exporting the FastAPI `app` instance."""

from __future__ import annotations

import sys
from pathlib import Path

_API_ROOT = str(Path(__file__).resolve().parents[1])
if _API_ROOT not in sys.path:
    sys.path.insert(0, _API_ROOT)

from app.main import app  # noqa: E402

__all__ = ["app"]
