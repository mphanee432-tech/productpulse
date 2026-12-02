"""POC-05: Supabase Auth JWT verification, workspace membership lookup, and RBAC."""

from __future__ import annotations

import hashlib
import logging
import threading
import time
import uuid
from collections import OrderedDict
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Literal

import httpx
import psycopg
from fastapi import Depends, Header, HTTPException, status
from fastapi import Path as FastApiPath
from pydantic import BaseModel

from app.core.db_config import DatabaseConfigError, load_database_settings
from app.db.rls_poc import tenant_scoped_cursor

logger = logging.getLogger(__name__)

AUTH_REQUIRED_CODE = "AUTH_REQUIRED"
AUTH_SERVICE_UNAVAILABLE_CODE = "AUTH_SERVICE_UNAVAILABLE"
WORKSPACE_ACCESS_DENIED_CODE = "WORKSPACE_ACCESS_DENIED"

DEFAULT_AUTH_TIMEOUT_SECONDS = 10.0
DEFAULT_JWT_CACHE_TTL_SECONDS = 30.0
DEFAULT_JWT_CACHE_MAX_SIZE = 512

WorkspaceRole = Literal["admin", "pm", "analyst", "viewer"]
ALL_WORKSPACE_ROLES: frozenset[str] = frozenset({"admin", "pm", "analyst", "viewer"})
INVESTIGATION_ALLOWED_ROLES: frozenset[str] = frozenset({"admin", "pm", "analyst"})
CSV_UPLOAD_ALLOWED_ROLES: frozenset[str] = frozenset({"admin", "pm", "analyst"})
INTEGRATION_CONFIG_ALLOWED_ROLES: frozenset[str] = frozenset({"admin"})
OPPORTUNITY_MUTATION_ALLOWED_ROLES: frozenset[str] = frozenset({"admin", "pm"})
COMPETITOR_MUTATION_ALLOWED_ROLES: frozenset[str] = frozenset({"admin", "pm"})
ARTIFACT_MUTATION_ALLOWED_ROLES: frozenset[str] = frozenset({"admin", "pm"})
BUDGET_ADMIN_ALLOWED_ROLES: frozenset[str] = frozenset({"admin"})
APPROVAL_DECISION_ALLOWED_ROLES: frozenset[str] = frozenset({"admin", "pm"})

REPO_ROOT = Path(__file__).resolve().parents[4]
AUTH_MIGRATION_PATH = REPO_ROOT / "supabase" / "migrations" / "0003_v0_workspaces_and_auth.sql"


class AuthenticationError(RuntimeError):
    """Raised when a Supabase Bearer JWT is missing, malformed, expired, or invalid."""


class AuthServiceUnavailableError(RuntimeError):
    """Raised when Supabase Auth is transiently unreachable, timed out, or rate-limited."""


class _VerifiedTokenCache:
    """Thread-safe, bounded TTL cache keyed by SHA-256 token hash (never stores raw JWTs)."""

    def __init__(
        self,
        *,
        ttl_seconds: float = DEFAULT_JWT_CACHE_TTL_SECONDS,
        max_size: int = DEFAULT_JWT_CACHE_MAX_SIZE,
    ) -> None:
        self._ttl_seconds = ttl_seconds
        self._max_size = max_size
        self._lock = threading.Lock()
        self._entries: OrderedDict[str, tuple[float, AuthenticatedUser]] = OrderedDict()

    @staticmethod
    def _hash_key(supabase_url: str, token: str) -> str:
        raw = f"{supabase_url.rstrip('/')}\n{token}".encode()
        return hashlib.sha256(raw).hexdigest()

    def get(
        self,
        *,
        supabase_url: str,
        token: str,
        now: float,
    ) -> AuthenticatedUser | None:
        key = self._hash_key(supabase_url, token)
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            expires_at, user = entry
            if now >= expires_at:
                self._entries.pop(key, None)
                return None
            self._entries.move_to_end(key)
            return user

    def set(
        self,
        *,
        supabase_url: str,
        token: str,
        user: AuthenticatedUser,
        now: float,
        ttl_seconds: float | None = None,
    ) -> None:
        ttl = self._ttl_seconds if ttl_seconds is None else ttl_seconds
        if ttl <= 0:
            return
        key = self._hash_key(supabase_url, token)
        with self._lock:
            self._entries[key] = (now + ttl, user)
            self._entries.move_to_end(key)
            while len(self._entries) > self._max_size:
                self._entries.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()


_JWT_CACHE = _VerifiedTokenCache()


def clear_jwt_verification_cache() -> None:
    """Clear the in-memory verified JWT cache (for tests or forced revocation)."""
    _JWT_CACHE.clear()


class AuthenticatedUser(BaseModel):
    """Verified Supabase Auth user identity (never stores raw JWTs)."""

    user_id: uuid.UUID
    email: str | None = None


class WorkspaceAuthContext(BaseModel):
    """Verified user + active workspace membership + RBAC role."""

    user: AuthenticatedUser
    workspace_id: uuid.UUID
    role: WorkspaceRole


JwtVerifierFn = Callable[[str], AuthenticatedUser]
MembershipLookupFn = Callable[..., str | None]


def load_auth_migration_sql() -> str:
    """Read the idempotent V0 POC-05 workspaces & memberships SQL migration."""
    return AUTH_MIGRATION_PATH.read_text(encoding="utf-8")


def apply_auth_migration(database_url: str) -> None:
    """Apply `0003_v0_workspaces_and_auth.sql` using `psycopg.ClientCursor`."""
    migration_sql = load_auth_migration_sql()
    with psycopg.connect(
        database_url,
        autocommit=True,
        cursor_factory=psycopg.ClientCursor,
    ) as conn:
        with conn.cursor() as cur:
            cur.execute(migration_sql)


def verify_supabase_jwt(
    token: str,
    *,
    supabase_url: str,
    publishable_key: str,
    timeout_seconds: float = DEFAULT_AUTH_TIMEOUT_SECONDS,
    use_cache: bool = True,
    cache_ttl_seconds: float = DEFAULT_JWT_CACHE_TTL_SECONDS,
    clock_fn: Callable[[], float] = time.monotonic,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> AuthenticatedUser:
    """Verify a Supabase Bearer JWT via `GET {SUPABASE_URL}/auth/v1/user`.

    Uses strictly `SUPABASE_PUBLISHABLE_KEY` (never `service_role` keys) and never
    includes raw tokens in logs, cache keys, or error messages.
    Separates invalid/expired tokens (`AuthenticationError` -> 401) from transient
    Supabase Auth network/timeout/5xx/429 errors (`AuthServiceUnavailableError` -> 503).
    """
    cleaned = token.strip()
    if not cleaned:
        raise AuthenticationError("Empty Bearer token.")

    now = clock_fn()
    if use_cache:
        cached = _JWT_CACHE.get(supabase_url=supabase_url, token=cleaned, now=now)
        if cached is not None:
            return cached

    url = f"{supabase_url.rstrip('/')}/auth/v1/user"
    headers = {
        "apikey": publishable_key,
        "Authorization": f"Bearer {cleaned}",
    }

    response: httpx.Response | None = None
    last_exc: httpx.HTTPError | None = None
    for attempt in range(2):
        try:
            response = httpx.get(url, headers=headers, timeout=timeout_seconds)
            last_exc = None
            break
        except (httpx.TimeoutException, httpx.ConnectError) as exc:
            last_exc = exc
            if attempt == 0:
                logger.warning(
                    "Transient Supabase Auth %s on attempt 1; retrying once.",
                    type(exc).__name__,
                )
                sleep_fn(0.25)
                continue
        except httpx.HTTPError as exc:
            last_exc = exc
            break

    if last_exc is not None or response is None:
        logger.warning(
            "Supabase Auth verification unavailable due to %s.",
            type(last_exc).__name__ if last_exc is not None else "unknown_error",
        )
        raise AuthServiceUnavailableError(
            "Supabase Auth verification service is temporarily unavailable."
        ) from last_exc

    if response.status_code in (401, 403):
        raise AuthenticationError("Supabase Auth rejected the Bearer token.")
    if response.status_code == 429 or response.status_code >= 500:
        logger.warning(
            "Supabase Auth returned transient HTTP %s during token verification.",
            response.status_code,
        )
        raise AuthServiceUnavailableError(
            f"Supabase Auth temporarily unavailable (HTTP {response.status_code})."
        )
    if response.status_code != 200:
        raise AuthenticationError("Supabase Auth rejected the Bearer token.")

    try:
        payload = response.json()
        raw_id = payload.get("id")
        if not raw_id:
            raise ValueError("Missing user id in Supabase Auth response.")
        user_uuid = uuid.UUID(str(raw_id))
        email = str(payload["email"]) if payload.get("email") else None
    except (ValueError, TypeError, AttributeError) as exc:
        raise AuthenticationError("Malformed user payload from Supabase Auth.") from exc

    user = AuthenticatedUser(user_id=user_uuid, email=email)
    if use_cache:
        _JWT_CACHE.set(
            supabase_url=supabase_url,
            token=cleaned,
            user=user,
            now=clock_fn(),
            ttl_seconds=cache_ttl_seconds,
        )
    return user


def lookup_active_workspace_role(
    db_url: str,
    *,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID,
) -> str | None:
    """Look up the user's active RBAC role in `workspace_memberships` under RLS."""
    with tenant_scoped_cursor(db_url, workspace_id=workspace_id) as cur:
        cur.execute("SET TRANSACTION READ ONLY")
        cur.execute(
            """
            SELECT role
            FROM public.workspace_memberships
            WHERE workspace_id = %s::uuid
              AND user_id = %s::uuid
              AND status = 'active'
            """,
            (str(workspace_id), str(user_id)),
        )
        row = cur.fetchone()
    if row is None:
        return None
    role = str(row["role"])
    return role if role in ALL_WORKSPACE_ROLES else None


def ensure_demo_workspace_membership(
    db_url: str,
    *,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID,
    role: WorkspaceRole = "admin",
) -> None:
    """Idempotently ensure the demo workspace exists and enroll the authenticated user."""
    with tenant_scoped_cursor(db_url, workspace_id=workspace_id) as cur:
        cur.execute(
            """
            INSERT INTO public.workspaces (id, name, workspace_type)
            VALUES (%s::uuid, %s, 'synthetic')
            ON CONFLICT (id) DO NOTHING
            """,
            (str(workspace_id), "TaskFlow Synthetic Demo Workspace"),
        )
        cur.execute(
            """
            INSERT INTO public.workspace_memberships (workspace_id, user_id, role, status)
            VALUES (%s::uuid, %s::uuid, %s, 'active')
            ON CONFLICT (workspace_id, user_id)
            DO UPDATE SET role = EXCLUDED.role, status = 'active'
            """,
            (str(workspace_id), str(user_id), role),
        )


def get_jwt_verifier() -> JwtVerifierFn:
    """Provide a lazy Supabase JWT verifier (overridable in offline unit tests).

    Resolves Supabase Auth settings only when a Bearer token is actually verified,
    ensuring missing/empty Authorization headers always return 401 AUTH_REQUIRED
    before touching environment configuration.
    """

    def _verify(token: str) -> AuthenticatedUser:
        try:
            settings = load_database_settings()
        except DatabaseConfigError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Supabase Auth configuration is unavailable.",
            ) from exc

        supabase_url = settings.supabase_url
        pub_key = (
            settings.supabase_publishable_key.get_secret_value().strip()
            if settings.supabase_publishable_key is not None
            else ""
        )
        if not supabase_url or not pub_key:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="SUPABASE_URL and SUPABASE_PUBLISHABLE_KEY are required for authentication.",
            )

        return verify_supabase_jwt(
            token,
            supabase_url=supabase_url,
            publishable_key=pub_key,
        )

    return _verify


def get_membership_lookup() -> MembershipLookupFn:
    """Provide the default RLS-scoped membership lookup (overridable in unit tests)."""
    return lookup_active_workspace_role


def get_current_user(
    authorization: Annotated[str | None, Header()] = None,
    verifier: JwtVerifierFn = Depends(get_jwt_verifier),  # noqa: B008
) -> AuthenticatedUser:
    """Extract and verify the Supabase Bearer JWT from the Authorization header."""
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={
                "code": AUTH_REQUIRED_CODE,
                "message": "Authorization Bearer token is required.",
            },
        )
    token = authorization[7:].strip()
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={
                "code": AUTH_REQUIRED_CODE,
                "message": "Authorization Bearer token is empty.",
            },
        )
    try:
        return verifier(token)
    except AuthServiceUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": AUTH_SERVICE_UNAVAILABLE_CODE,
                "message": "Authentication service temporarily unavailable. Please retry.",
            },
        ) from exc
    except AuthenticationError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={
                "code": AUTH_REQUIRED_CODE,
                "message": "Invalid or expired Supabase session token.",
            },
        ) from exc


def build_workspace_auth_dependency(
    *,
    db_url_dependency: Callable[[], str],
    allowed_roles: frozenset[str] = ALL_WORKSPACE_ROLES,
) -> Callable[..., WorkspaceAuthContext]:
    """Create a FastAPI dependency enforcing active workspace membership + RBAC."""

    def _dependency(
        workspace_id: uuid.UUID = FastApiPath(description="Authorized workspace UUID"),  # noqa: B008
        current_user: AuthenticatedUser = Depends(get_current_user),  # noqa: B008
        db_url: str = Depends(db_url_dependency),  # noqa: B008
        membership_lookup: MembershipLookupFn = Depends(get_membership_lookup),  # noqa: B008
    ) -> WorkspaceAuthContext:
        role = membership_lookup(db_url, workspace_id=workspace_id, user_id=current_user.user_id)
        if role is None or role not in ALL_WORKSPACE_ROLES:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={
                    "code": WORKSPACE_ACCESS_DENIED_CODE,
                    "message": "Active membership in this workspace is required.",
                },
            )
        if role not in allowed_roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={
                    "code": WORKSPACE_ACCESS_DENIED_CODE,
                    "message": f"Role '{role}' is not permitted to perform this action.",
                },
            )
        typed_role: WorkspaceRole = role  # type: ignore[assignment]
        return WorkspaceAuthContext(
            user=current_user,
            workspace_id=workspace_id,
            role=typed_role,
        )

    return _dependency
