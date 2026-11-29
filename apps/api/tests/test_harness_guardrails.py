"""Deterministic Development Harness guardrails (Phase 1: Write Critical Rules Twice).

Enforces standing architectural, security, and documentation-map invariants automatically
on every pytest run so drift fails fast.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
AGENTS_MD_PATH = REPO_ROOT / "AGENTS.md"
PROGRESS_MD_PATH = REPO_ROOT / "docs" / "progress.md"
ORCHESTRATION_DIR = REPO_ROOT / "apps" / "api" / "app" / "orchestration"
WEB_SRC_DIR = REPO_ROOT / "apps" / "web" / "src"
MIGRATIONS_DIR = REPO_ROOT / "supabase" / "migrations"

FORBIDDEN_PROVIDER_SDK_PREFIXES: tuple[str, ...] = (
    "openai",
    "google.genai",
    "mistralai",
    "anthropic",
    "langchain_google_genai",
    "langchain_openai",
    "langchain_mistralai",
    "langchain_anthropic",
)

FORBIDDEN_FRONTEND_DB_IMPORT_RE = re.compile(
    r"""(?:import\s+.*?\s+from\s+['"]|require\(\s*['"])(?:psycopg|pg|sqlalchemy|postgres)(?:['"/])""",
    re.IGNORECASE,
)

FORBIDDEN_FRONTEND_SECRET_VARS: tuple[str, ...] = (
    "DATABASE_URL",
    "CHECKPOINT_DATABASE_URL",
    "GEMINI_API_KEY",
    "OPENROUTER_API_KEY",
    "NVIDIA_API_KEY",
    "MISTRAL_API_KEY",
    "SUPABASE_SERVICE_ROLE_KEY",
)

_CREATE_TABLE_BLOCK_RE = re.compile(
    r"CREATE\s+TABLE\s+IF\s+NOT\s+EXISTS\s+([a-zA-Z0-9_.]+)\s*\((.*?)\);",
    re.IGNORECASE | re.DOTALL,
)


class TestDevelopmentHarnessGuardrails:
    """Deterministic checks for AGENTS.md map, docs/progress.md, and boundary rules."""

    def test_agents_md_is_concise_map_under_10kb_with_canonical_pointers(self) -> None:
        assert AGENTS_MD_PATH.exists(), "Root AGENTS.md must exist."
        raw_bytes = AGENTS_MD_PATH.read_bytes()
        assert len(raw_bytes) < 10_000, (
            f"Root AGENTS.md must stay under 10,000 bytes (currently {len(raw_bytes)} bytes)."
        )
        content = raw_bytes.decode("utf-8")
        for required_pointer in (
            "docs/product/prd.md",
            "docs/architecture/",
            "docs/adr/",
            "docs/poc/",
            "docs/progress.md",
        ):
            assert required_pointer in content, (
                f"AGENTS.md map must point to '{required_pointer}'."
            )

    def test_progress_md_exists_with_five_required_sections(self) -> None:
        assert PROGRESS_MD_PATH.exists(), "docs/progress.md must exist."
        content = PROGRESS_MD_PATH.read_text(encoding="utf-8")
        for heading in ("## Goal", "## Tried", "## Known", "## Next", "## Never"):
            assert heading in content, f"docs/progress.md is missing required section '{heading}'."

    def test_orchestration_modules_never_import_provider_sdks(self) -> None:
        py_files = sorted(ORCHESTRATION_DIR.glob("*.py"))
        assert py_files, "Expected Python modules in apps/api/app/orchestration/."

        for py_file in py_files:
            tree = ast.parse(py_file.read_text(encoding="utf-8"))
            imported: list[str] = []
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    imported.extend(alias.name for alias in node.names)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    imported.append(node.module)

            for mod in imported:
                assert not mod.startswith(FORBIDDEN_PROVIDER_SDK_PREFIXES), (
                    f"{py_file.name} directly imports forbidden provider SDK '{mod}'. "
                    "Route all LLM calls through FallbackModelAdapter."
                )

    def test_frontend_has_no_db_drivers_or_backend_secret_references(self) -> None:
        assert WEB_SRC_DIR.exists(), "Expected apps/web/src/ directory."
        source_files = [
            p
            for p in WEB_SRC_DIR.rglob("*")
            if p.is_file() and p.suffix in {".ts", ".tsx", ".js", ".jsx", ".mjs"}
        ]
        assert source_files, "Expected frontend source files under apps/web/src/."

        for src_file in source_files:
            content = src_file.read_text(encoding="utf-8")
            assert not FORBIDDEN_FRONTEND_DB_IMPORT_RE.search(content), (
                f"Frontend file {src_file.name} imports a forbidden database driver."
            )
            for secret_var in FORBIDDEN_FRONTEND_SECRET_VARS:
                assert secret_var not in content, (
                    f"Frontend file {src_file.name} references backend-only secret '{secret_var}'."
                )

    def test_all_tenant_sql_migrations_enforce_enable_and_force_rls(self) -> None:
        sql_files = sorted(MIGRATIONS_DIR.glob("*.sql"))
        assert sql_files, "Expected SQL migrations in supabase/migrations/."

        checked_tables = 0
        for sql_file in sql_files:
            sql = sql_file.read_text(encoding="utf-8")
            for match in _CREATE_TABLE_BLOCK_RE.finditer(sql):
                table_name = match.group(1)
                columns_block = match.group(2)
                if "workspace_id" not in columns_block.lower():
                    continue
                checked_tables += 1
                assert f"ALTER TABLE {table_name} ENABLE ROW LEVEL SECURITY;" in sql, (
                    f"{sql_file.name}: tenant table '{table_name}' missing ENABLE ROW LEVEL SECURITY."
                )
                assert f"ALTER TABLE {table_name} FORCE ROW LEVEL SECURITY;" in sql, (
                    f"{sql_file.name}: tenant table '{table_name}' missing FORCE ROW LEVEL SECURITY."
                )

        assert checked_tables >= 5, (
            f"Expected at least 5 tenant-scoped tables across migrations, found {checked_tables}."
        )
