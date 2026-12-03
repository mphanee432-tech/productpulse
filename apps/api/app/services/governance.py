"""V3-S2: Deterministic governance helpers (SHA-256 payload hashing & AI budget defaults)."""

from __future__ import annotations

import hashlib
import hmac
import json
from typing import Any, Literal

ActionType = Literal[
    "create_github_issue_draft",
    "create_jira_ticket_draft",
    "approve_roadmap_change",
    "create_github_issue",
]
ApprovalStatus = Literal[
    "pending",
    "approved",
    "rejected",
    "executing",
    "executed",
    "execution_failed",
    "needs_reconciliation",
    "expired",
    "superseded",
]
ApprovalDecisionChoice = Literal["approve", "reject"]

DEFAULT_MONTHLY_RUN_LIMIT = 200
DEFAULT_MONTHLY_TOKEN_LIMIT = 1_000_000
DEFAULT_MONTHLY_COST_LIMIT_USD = 5.0
DEFAULT_PER_RUN_TOKEN_LIMIT = 50_000
DEFAULT_PER_RUN_LLM_CALL_LIMIT = 16


class ApprovalPayloadMismatchError(ValueError):
    """Raised when the approver's payload_hash does not match the persisted proposal hash (409)."""


class ApprovalStateConflictError(RuntimeError):
    """Raised when an approval or run is already in a terminal/non-resumable state (409)."""


class BudgetExceededError(RuntimeError):
    """Raised when a workspace AI budget limit would be exceeded by a new run (429)."""


def compute_payload_hash(payload: dict[str, Any]) -> str:
    """Compute a canonical, deterministic SHA-256 hex digest over a JSON-serializable payload."""
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def verify_payload_hash(*, expected_hash: str, provided_hash: str) -> None:
    """Verify constant-time SHA-256 payload hash equality before resuming a governed action."""
    if not expected_hash or not provided_hash:
        raise ApprovalPayloadMismatchError("Payload hash is required to approve or reject an action.")
    if not hmac.compare_digest(expected_hash.strip().lower(), provided_hash.strip().lower()):
        raise ApprovalPayloadMismatchError(
            "Submitted payload_hash does not match the immutable proposal hash."
        )
