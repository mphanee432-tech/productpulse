"""Offline unit tests for POC-09 (Vercel FastAPI & Next.js Deployment Prep)."""

from __future__ import annotations

import importlib.util
import json
import tomllib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import ALLOWED_LOCAL_ORIGINS, create_app, parse_cors_origins

API_ROOT = Path(__file__).resolve().parents[1]
VERCEL_JSON_PATH = API_ROOT / "vercel.json"
VERCEL_ENTRYPOINT_PATH = API_ROOT / "api" / "index.py"
PYPROJECT_PATH = API_ROOT / "pyproject.toml"


class TestPoc09VercelDeploymentPrep:
    """Verify dynamic CORS, Vercel Python entrypoint, vercel.json, and prod dep hygiene."""

    def test_parse_cors_origins_defaults_and_custom_values(self) -> None:
        assert parse_cors_origins(None) == ALLOWED_LOCAL_ORIGINS
        assert parse_cors_origins("   ") == ALLOWED_LOCAL_ORIGINS
        assert parse_cors_origins(
            " https://productpulse-web.vercel.app , , http://localhost:3000 "
        ) == [
            "https://productpulse-web.vercel.app",
            "http://localhost:3000",
        ]

    def test_create_app_accepts_custom_cors_allowed_origins_env(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv(
            "CORS_ALLOWED_ORIGINS",
            "https://productpulse-web.vercel.app, http://localhost:3000",
        )
        client = TestClient(create_app())
        resp = client.get(
            "/api/v1/health",
            headers={"Origin": "https://productpulse-web.vercel.app"},
        )
        assert resp.status_code == 200
        assert (
            resp.headers.get("access-control-allow-origin")
            == "https://productpulse-web.vercel.app"
        )

    def test_vercel_entrypoint_serves_health_endpoint(self) -> None:
        assert VERCEL_ENTRYPOINT_PATH.exists(), "apps/api/api/index.py must exist."
        spec = importlib.util.spec_from_file_location("vercel_api_index", VERCEL_ENTRYPOINT_PATH)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        assert hasattr(module, "app")
        client = TestClient(module.app)
        resp = client.get("/api/v1/health")
        assert resp.status_code == 200
        assert resp.json()["status"] == "ok"

    def test_vercel_json_routes_region_and_max_duration(self) -> None:
        assert VERCEL_JSON_PATH.exists(), "apps/api/vercel.json must exist."
        config = json.loads(VERCEL_JSON_PATH.read_text(encoding="utf-8"))
        assert config.get("regions") == ["bom1"]
        functions = config.get("functions", {})
        assert "api/index.py" in functions
        assert 1 <= int(functions["api/index.py"]["maxDuration"]) <= 60

        # Verify catch-all rewrite or route to /api/index.py
        rewrites = config.get("rewrites") or config.get("routes") or []
        assert any(
            "/api/index.py" in str(entry.get("destination") or entry.get("dest") or "")
            for entry in rewrites
        )

    def test_pyproject_excludes_dev_packages_from_prod_dependencies(self) -> None:
        data = tomllib.loads(PYPROJECT_PATH.read_text(encoding="utf-8"))
        prod_deps = [str(d).lower() for d in data.get("project", {}).get("dependencies", [])]
        for dev_pkg in ("pytest", "ruff", "mypy", "respx"):
            assert not any(dep.startswith(dev_pkg) for dep in prod_deps), (
                f"Dev-only package '{dev_pkg}' must not appear in [project.dependencies]."
            )
