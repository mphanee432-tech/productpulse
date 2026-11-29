"""Shared pytest fixtures for offline unit tests and live FreeLLMAPI POC tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.core.config import LLMGatewaySettings, load_gateway_settings
from app.core.exceptions import GatewayConfigError
from app.integrations.llm.adapter import ModelAdapter

API_ROOT = Path(__file__).resolve().parents[1]
ENV_FILE = API_ROOT / ".env"


@pytest.fixture(scope="session")
def live_settings() -> LLMGatewaySettings:
    if not ENV_FILE.exists():
        pytest.skip(f"Local .env file not found at {ENV_FILE}")
    try:
        settings = load_gateway_settings(env_file=ENV_FILE)
    except GatewayConfigError:
        pytest.skip("Legacy FreeLLMAPI settings are not configured in apps/api/.env.")
    if settings.llm_provider != "freellmapi":
        pytest.skip(
            f"Live POC tests only run against local FreeLLMAPI (found LLM_PROVIDER={settings.llm_provider})."
        )
    return settings


@pytest.fixture()
def live_adapter(live_settings: LLMGatewaySettings):
    adapter = ModelAdapter(live_settings)
    try:
        yield adapter
    finally:
        adapter.close()
