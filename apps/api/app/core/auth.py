"""POC-05: Supabase Auth JWT verification, workspace membership lookup, and RBAC."""

from __future__ import annotations

import uuid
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

AUTH_REQUIRED_CODE = "AUTH_REQUIRED"
WORKSPACE_ACCESS_DENIED_CODE = "WORKSPACE_ACCESS_DENIED"

WorkspaceRole = Literal["admin", "pm", "analyst", "viewer"]
ALL_WORKSPACE_ROLES: frozenset[str] = frozenset({"admin", "pm", "analyst", "viewer"})
INVESTIGATION_ALLOWED_ROLES: frozenset[str] = frozenset({"admin", "pm", "analyst"})
CSV_UPLOAD_ALLOWED_ROLES: frozenset[str] = frozenset({"admin", "pm", "analyst"})
INTEGRATION_CONFIG_ALLOWED_ROLES: frozenset[str] = frozenset({"admin"})

REPO_ROOT = Path(__file__).resolve().parents[4]
AUTH_MIGRATION_PATH = REPO_ROOT / "supabase" / "migrations" / "0003_v0_workspaces_and_auth.sql"


class AuthenticationError(RuntimeError):
    """Raised when a Supabase Bearer JWT is missing, malformed, expired, or invalid."""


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
    timeout_seconds: float = 5.0,
) -> AuthenticatedUser:
    """Verify a Supabase Bearer JWT via `GET {SUPABASE_URL}/auth/v1/user`.

    Uses strictly `SUPABASE_PUBLISHABLE_KEY` (never `service_role` keys) and never
    includes raw tokens in logs or error messages.
    """
    cleaned = token.strip()
    if not cleaned:
        raise AuthenticationError("Empty Bearer token.")

    url = f"{supabase_url.rstrip('/')}/auth/v1/user"
    try:
        response = httpx.get(
            url,
            headers={
                "apikey": publishable_key,
                "Authorization": f"Bearer {cleaned}",
            },
            timeout=timeout_seconds,
        )
    except httpx.HTTPError as exc:
        raise AuthenticationError("Supabase Auth verification request failed.") from exc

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

    return AuthenticatedUser(user_id=user_uuid, email=email)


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
    """Provide the default Supabase JWT verifier (overridable in offline unit tests)."""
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

    def _verify(token: str) -> AuthenticatedUser:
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
