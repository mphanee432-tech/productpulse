"""POC-08: Bounded public market research providers with SSRF guardrails.

Supports Firecrawl (/v1/scrape) when `FIRECRAWL_API_KEY` is configured and a zero-signup
`$0` `PublicHttpResearchProvider` fallback. Never transmits confidential workspace data.
"""

from __future__ import annotations

import ipaddress
import os
import re
from datetime import UTC, datetime
from html.parser import HTMLParser
from typing import Protocol
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, Field

MAX_EXTRACTED_TEXT_CHARS = 12_000
FIRECRAWL_SCRAPE_ENDPOINT = "https://api.firecrawl.dev/v1/scrape"
DEFAULT_USER_AGENT = "ProductPulse-MarketResearch/1.0 (+https://productpulse.local/bot)"

_BLOCKED_HOST_SUFFIXES = (".localhost", ".local", ".internal", ".home.arpa", ".lan")
_WHITESPACE_RE = re.compile(r"\s+")


class InvalidResearchUrlError(ValueError):
    """Raised when a target URL violates public HTTPS or SSRF guardrails (maps to HTTP 422)."""


class MarketResearchProviderError(RuntimeError):
    """Raised when fetching a public URL fails due to network or upstream provider errors."""


class MarketResearchSnapshot(BaseModel):
    """Dated, sanitized public web extract returned by a MarketResearchProvider."""

    source_url: str
    provider: str
    title: str = ""
    extracted_text: str = Field(default="")
    http_status: int | None = None
    fetched_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class MarketResearchProvider(Protocol):
    """Protocol implemented by Firecrawl and Public HTTP market research providers."""

    def fetch_url(self, url: str) -> MarketResearchSnapshot: ...


def validate_public_https_url(url: str) -> str:
    """Strictly validate that `url` is a public HTTPS URL with zero SSRF indicators."""
    cleaned = (url or "").strip()
    if not cleaned:
        raise InvalidResearchUrlError("Research URL must not be empty.")

    parsed = urlsplit(cleaned)
    if parsed.scheme.lower() != "https":
        raise InvalidResearchUrlError("Only public https:// URLs are permitted for market research.")

    if parsed.username is not None or parsed.password is not None:
        raise InvalidResearchUrlError("URLs containing embedded credentials are not permitted.")

    hostname = (parsed.hostname or "").strip().lower().rstrip(".")
    if not hostname:
        raise InvalidResearchUrlError("Research URL must include a valid public hostname.")

    if hostname == "localhost" or any(hostname.endswith(sfx) for sfx in _BLOCKED_HOST_SUFFIXES):
        raise InvalidResearchUrlError(f"Host '{hostname}' is blocked by SSRF guardrails.")

    try:
        ip_obj = ipaddress.ip_address(hostname)
    except ValueError:
        # Not an IP literal: require a public multi-label domain name (e.g. example.com)
        if "." not in hostname:
            raise InvalidResearchUrlError(
                f"Host '{hostname}' must be a public fully-qualified domain name."
            ) from None
    else:
        if not ip_obj.is_global:
            raise InvalidResearchUrlError(
                f"Non-public IP address '{hostname}' is blocked by SSRF guardrails."
            )

    return cleaned


class _SafeHtmlTextExtractor(HTMLParser):
    """Stdlib HTML-to-text extractor that strips <script>, <style>, and <noscript> content."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._in_title = False
        self._title_parts: list[str] = []
        self._text_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lowered = tag.lower()
        if lowered in {"script", "style", "noscript", "svg"}:
            self._skip_depth += 1
        elif lowered == "title" and self._skip_depth == 0:
            self._in_title = True

    def handle_endtag(self, tag: str) -> None:
        lowered = tag.lower()
        if lowered in {"script", "style", "noscript", "svg"}:
            self._skip_depth = max(0, self._skip_depth - 1)
        elif lowered == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        stripped = data.strip()
        if not stripped:
            return
        if self._in_title:
            self._title_parts.append(stripped)
        else:
            self._text_parts.append(stripped)

    @property
    def title(self) -> str:
        return _WHITESPACE_RE.sub(" ", " ".join(self._title_parts)).strip()[:240]

    @property
    def text(self) -> str:
        return _WHITESPACE_RE.sub(" ", " ".join(self._text_parts)).strip()[:MAX_EXTRACTED_TEXT_CHARS]


def _extract_html_title_and_text(html_body: str) -> tuple[str, str]:
    parser = _SafeHtmlTextExtractor()
    parser.feed(html_body)
    parser.close()
    return parser.title, parser.text


class FirecrawlResearchProvider:
    """Firecrawl /v1/scrape provider (used when FIRECRAWL_API_KEY is configured)."""

    def __init__(
        self,
        *,
        api_key: str,
        timeout_seconds: float = 20.0,
        http_client: httpx.Client | None = None,
    ) -> None:
        if not api_key.strip():
            raise ValueError("FirecrawlResearchProvider requires a non-empty API key.")
        self._api_key = api_key.strip()
        self._timeout_seconds = timeout_seconds
        self._http_client = http_client

    def fetch_url(self, url: str) -> MarketResearchSnapshot:
        validated_url = validate_public_https_url(url)
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
            "User-Agent": DEFAULT_USER_AGENT,
        }
        # Strict privacy boundary: send ONLY the approved public URL + format request
        payload = {"url": validated_url, "formats": ["markdown"]}

        try:
            if self._http_client is not None:
                resp = self._http_client.post(
                    FIRECRAWL_SCRAPE_ENDPOINT,
                    headers=headers,
                    json=payload,
                    timeout=self._timeout_seconds,
                )
            else:
                with httpx.Client(timeout=self._timeout_seconds) as client:
                    resp = client.post(
                        FIRECRAWL_SCRAPE_ENDPOINT,
                        headers=headers,
                        json=payload,
                    )
        except httpx.HTTPError as exc:
            raise MarketResearchProviderError(
                f"Firecrawl request failed for {validated_url}."
            ) from exc

        if resp.status_code >= 400:
            raise MarketResearchProviderError(
                f"Firecrawl returned HTTP {resp.status_code} for {validated_url}."
            )

        body = resp.json()
        raw_data = body.get("data") if isinstance(body, dict) else None
        data: dict[str, object] = raw_data if isinstance(raw_data, dict) else {}
        raw_meta = data.get("metadata")
        metadata: dict[str, object] = raw_meta if isinstance(raw_meta, dict) else {}
        markdown = str(data.get("markdown") or data.get("content") or "").strip()
        title = str(metadata.get("title") or "").strip()[:240]
        raw_status = metadata.get("statusCode")
        status_code = int(raw_status) if isinstance(raw_status, int) else resp.status_code

        return MarketResearchSnapshot(
            source_url=validated_url,
            provider="firecrawl",
            title=title,
            extracted_text=markdown[:MAX_EXTRACTED_TEXT_CHARS],
            http_status=status_code,
            fetched_at=datetime.now(UTC),
        )


class PublicHttpResearchProvider:
    """Zero-signup `$0` public HTTPS fallback with post-redirect SSRF re-validation."""

    def __init__(
        self,
        *,
        timeout_seconds: float = 15.0,
        http_client: httpx.Client | None = None,
    ) -> None:
        self._timeout_seconds = timeout_seconds
        self._http_client = http_client

    def fetch_url(self, url: str) -> MarketResearchSnapshot:
        validated_url = validate_public_https_url(url)
        headers = {"User-Agent": DEFAULT_USER_AGENT, "Accept": "text/html, text/plain, */*;q=0.5"}

        try:
            if self._http_client is not None:
                resp = self._http_client.get(
                    validated_url,
                    headers=headers,
                    timeout=self._timeout_seconds,
                    follow_redirects=True,
                )
            else:
                with httpx.Client(
                    timeout=self._timeout_seconds,
                    follow_redirects=True,
                ) as client:
                    resp = client.get(validated_url, headers=headers)
        except httpx.HTTPError as exc:
            raise MarketResearchProviderError(
                f"Public HTTP fetch failed for {validated_url}."
            ) from exc

        # Post-redirect SSRF re-validation: block redirects onto private/loopback targets
        final_url = validate_public_https_url(str(resp.url))

        if resp.status_code >= 400:
            raise MarketResearchProviderError(
                f"Public HTTP fetch returned HTTP {resp.status_code} for {final_url}."
            )

        content_type = (resp.headers.get("content-type") or "").lower()
        raw_text = resp.text or ""
        if "html" in content_type or "<html" in raw_text[:512].lower():
            title, extracted = _extract_html_title_and_text(raw_text)
        else:
            title = ""
            extracted = _WHITESPACE_RE.sub(" ", raw_text).strip()[:MAX_EXTRACTED_TEXT_CHARS]

        return MarketResearchSnapshot(
            source_url=final_url,
            provider="public_http",
            title=title,
            extracted_text=extracted,
            http_status=resp.status_code,
            fetched_at=datetime.now(UTC),
        )


def select_market_research_provider(
    *,
    firecrawl_api_key: str | None = None,
) -> MarketResearchProvider:
    """Return FirecrawlResearchProvider when FIRECRAWL_API_KEY is set, else PublicHttpResearchProvider."""
    resolved_key = (
        firecrawl_api_key.strip()
        if firecrawl_api_key is not None
        else os.getenv("FIRECRAWL_API_KEY", "").strip()
    )
    if resolved_key:
        return FirecrawlResearchProvider(api_key=resolved_key)
    return PublicHttpResearchProvider()
