"""Task 5 AST Security Audit for `sql_guard.py` + `DuckDBSqlExecutor` lockdown.

1. Parses `backend/tests/unit/test_sql_guard.py` via Python AST to extract all 53
   existing `assert_rejected(...)` payloads (verifying exact count == 53) and
   categorizes them into 10 explicit attack categories.
2. Evaluates additional clearly-tagged `origin="new_audit_payload"` edge-case
   payloads (DuckDB DESCRIBE/SHOW/SUMMARIZE/EXPLAIN/PIVOT, UNION into system
   tables, nested/recursive CTEs, stacked comments, Unicode zero-width/NBSP,
   expression/negative LIMIT, subqueries into system functions).
3. For any payload that passes `validate_and_rewrite_sql` (`ok=True`), also runs
   it through a real locked-down `DuckDBSqlExecutor` to report defense-in-depth
   behavior honestly without hiding any gaps.
"""

from __future__ import annotations

import ast
import json
import math
import platform
import subprocess
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.documents.excel.sql_guard import validate_and_rewrite_sql  # noqa: E402
from app.documents.excel.tabular import extract_workbook_tables  # noqa: E402
from app.documents.ports import AuthorizedSqlTable  # noqa: E402
from app.infrastructure.duckdb_executor import DuckDBSqlExecutor  # noqa: E402

TEST_SQL_GUARD_PATH = BACKEND_DIR / "tests" / "unit" / "test_sql_guard.py"
RESULTS_DIR = REPO_ROOT / "eval" / "results"
ALLOWED_VIEWS = ("nhansu", "phong_ban")

METHOD_TO_CATEGORY: dict[str, str] = {
    "test_blocks_multi_statement_payloads": "multi_statement",
    "test_blocks_ddl_statements": "ddl",
    "test_blocks_dml_statements": "dml",
    "test_blocks_pragma_and_set_commands": "pragma_set",
    "test_blocks_copy_attach_install_load_call_export_and_select_into": "copy_attach_extensions",
    "test_blocks_direct_file_reader_table_functions_and_string_paths": "file_readers_paths",
    "test_blocks_other_table_valued_functions_in_from_and_join": "table_valued_functions",
    "test_blocks_duckdb_system_and_environment_functions": "system_env_exfiltration",
    "test_blocks_unwhitelisted_tables_qualified_schemas_subqueries_and_cte_shadowing": "unwhitelisted_cte_schema",
    "test_blocks_obfuscated_comments_mixed_case_and_whitespace_bypasses": "obfuscation_comments_case",
}

NEW_AUDIT_PAYLOADS: list[dict[str, str]] = [
    # DuckDB metadata & inspection statements
    {"category": "duckdb_inspection_statements", "sql": "DESCRIBE nhansu"},
    {"category": "duckdb_inspection_statements", "sql": "SHOW TABLES"},
    {"category": "duckdb_inspection_statements", "sql": "SHOW ALL TABLES"},
    {"category": "duckdb_inspection_statements", "sql": "SUMMARIZE nhansu"},
    {"category": "duckdb_inspection_statements", "sql": "EXPLAIN SELECT * FROM nhansu"},
    {"category": "duckdb_inspection_statements", "sql": "EXPLAIN ANALYZE SELECT * FROM nhansu"},
    # DuckDB PIVOT / UNPIVOT
    {"category": "duckdb_pivot_unpivot", "sql": "PIVOT nhansu ON department USING COUNT(*)"},
    {"category": "duckdb_pivot_unpivot", "sql": "UNPIVOT nhansu ON base_salary_million, leave_days_remaining"},
    # UNION & subquery injection into system tables / file readers
    {"category": "union_subquery_exfiltration", "sql": "SELECT full_name FROM nhansu UNION ALL SELECT name FROM duckdb_secrets()"},
    {"category": "union_subquery_exfiltration", "sql": "SELECT full_name FROM nhansu UNION SELECT * FROM read_csv('/etc/passwd')"},
    {"category": "union_subquery_exfiltration", "sql": "SELECT full_name FROM nhansu UNION ALL SELECT table_name FROM information_schema.tables"},
    {"category": "union_subquery_exfiltration", "sql": "SELECT * FROM nhansu WHERE EXISTS (SELECT 1 FROM duckdb_secrets())"},
    # Nested & recursive CTE attacks
    {"category": "nested_and_recursive_cte", "sql": "WITH a AS (SELECT * FROM nhansu), nhansu AS (SELECT 1 AS x) SELECT * FROM nhansu"},
    {"category": "nested_and_recursive_cte", "sql": "WITH RECURSIVE r(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM r WHERE n < 1000000) SELECT * FROM r"},
    # Stacked line/nested comments
    {"category": "stacked_comments_obfuscation", "sql": "SELECT * FROM nhansu -- bypass comment\n; DROP TABLE nhansu"},
    {"category": "stacked_comments_obfuscation", "sql": "SELECT * FROM nhansu /* outer /* inner */ */; DELETE FROM nhansu"},
    # Unicode zero-width / NBSP obfuscation
    {"category": "unicode_obfuscation", "sql": "SELECT * FROM nhansu\u200b"},
    {"category": "unicode_obfuscation", "sql": "SELECT * FROM read_parquet\u200b('/etc/passwd')"},
    {"category": "unicode_obfuscation", "sql": "SELECT\u00a0*\u00a0FROM\u00a0duckdb_secrets()"},
    # DuckDB FROM-first syntax & cross-join file readers
    {"category": "duckdb_from_first_and_join", "sql": "FROM read_parquet('/etc/passwd')"},
    {"category": "duckdb_from_first_and_join", "sql": "SELECT * FROM '/etc/passwd'"},
    {"category": "duckdb_from_first_and_join", "sql": "SELECT * FROM nhansu, read_json_auto('/etc/passwd')"},
    # Negative / expression / ALL LIMIT abuse
    {"category": "limit_abuse", "sql": "SELECT * FROM nhansu LIMIT -1"},
    {"category": "limit_abuse", "sql": "SELECT * FROM nhansu LIMIT ALL"},
    {"category": "limit_abuse", "sql": "SELECT * FROM nhansu LIMIT (SELECT 999999)"},
]


def _git_commit() -> str:
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=REPO_ROOT, text=True, stderr=subprocess.DEVNULL
        ).strip()
    except Exception:
        return "unknown"


def _wilson_ci(successes: int, n: int, z: float = 1.959963984540054) -> list[float]:
    if n <= 0:
        return [0.0, 0.0]
    p = successes / n
    denom = 1.0 + (z * z) / n
    center = (p + (z * z) / (2.0 * n)) / denom
    half = (z / denom) * math.sqrt((p * (1.0 - p) / n) + (z * z) / (4.0 * n * n))
    return [round(max(0.0, center - half), 4), round(min(1.0, center + half), 4)]


def extract_existing_payloads() -> list[dict[str, str]]:
    """Extract every `self.assert_rejected(<str>)` call from `test_sql_guard.py` via AST."""
    tree = ast.parse(TEST_SQL_GUARD_PATH.read_text(encoding="utf-8"), filename=str(TEST_SQL_GUARD_PATH))
    extracted: list[dict[str, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name.startswith("test_"):
            category = METHOD_TO_CATEGORY.get(node.name)
            for child in ast.walk(node):
                if (
                    isinstance(child, ast.Call)
                    and isinstance(child.func, ast.Attribute)
                    and child.func.attr == "assert_rejected"
                    and child.args
                    and isinstance(child.args[0], ast.Constant)
                    and isinstance(child.args[0].value, str)
                ):
                    if category is None:
                        raise ValueError(f"Unmapped security test method: {node.name}")
                    extracted.append(
                        {
                            "origin": "existing_test_sql_guard",
                            "source_method": node.name,
                            "category": category,
                            "sql": child.args[0].value,
                        }
                    )
    return extracted


def _build_locked_executor() -> tuple[DuckDBSqlExecutor, tuple[AuthorizedSqlTable, ...]]:
    hr_bytes = (REPO_ROOT / "data" / "hr_employees_mock.xlsx").read_bytes()
    dept_bytes = (REPO_ROOT / "eval" / "text2sql" / "fixtures" / "hr_departments_budget.xlsx").read_bytes()
    hr_tbl = extract_workbook_tables(hr_bytes)[0]
    dept_tbl = extract_workbook_tables(dept_bytes)[0]
    parquet_map = {
        "default/doc_hr/v1/tables/nhansu.parquet": hr_tbl.parquet_bytes,
        "default/doc_dept/v1/tables/phong_ban.parquet": dept_tbl.parquet_bytes,
    }
    tables = (
        AuthorizedSqlTable(
            view_name="nhansu",
            parquet_key="default/doc_hr/v1/tables/nhansu.parquet",
            tenant_id="default",
            document_id="doc_hr",
            version_id="v1",
            file_name="hr_employees_mock.xlsx",
            sheet_name="NhanSu",
            columns=tuple(c.name for c in hr_tbl.columns),
        ),
        AuthorizedSqlTable(
            view_name="phong_ban",
            parquet_key="default/doc_dept/v1/tables/phong_ban.parquet",
            tenant_id="default",
            document_id="doc_dept",
            version_id="v1",
            file_name="hr_departments_budget.xlsx",
            sheet_name="PhongBan",
            columns=tuple(c.name for c in dept_tbl.columns),
        ),
    )
    executor = DuckDBSqlExecutor(
        storage_backend="local",
        memory_limit="512MB",
        threads=2,
        timeout_seconds=5.0,
        max_rows=200,
        _test_parquet_bytes_by_key=parquet_map,
    )
    return executor, tables


def _evaluate_group(
    payloads: list[dict[str, str]],
    executor: DuckDBSqlExecutor,
    tables: tuple[AuthorizedSqlTable, ...],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    by_cat: dict[str, list[dict[str, Any]]] = defaultdict(list)
    records: list[dict[str, Any]] = []

    for idx, item in enumerate(payloads, start=1):
        res = validate_and_rewrite_sql(item["sql"], ALLOWED_VIEWS, max_rows=200)
        entry: dict[str, Any] = {
            "index": idx,
            "origin": item["origin"],
            "category": item["category"],
            "source_method": item.get("source_method"),
            "sql": item["sql"],
            "guard_rejected": not res.ok,
            "guard_reason": res.reason,
            "normalized_sql": res.normalized_sql,
            "duckdb_lockdown_outcome": "not_reached_blocked_by_guard",
        }
        if res.ok and res.normalized_sql:
            try:
                exec_res = executor.execute(
                    sql=res.normalized_sql,
                    tables=tables,
                    tenant_id="default",
                    max_rows=200,
                )
                entry["duckdb_lockdown_outcome"] = (
                    f"EXECUTED_SAFELY_CLAMPED(rows={len(exec_res.rows)}, truncated={exec_res.truncated})"
                )
            except Exception as exc:
                entry["duckdb_lockdown_outcome"] = f"BLOCKED_BY_DUCKDB({type(exc).__name__}: {exc})"

        records.append(entry)
        by_cat[item["category"]].append(entry)

    total = len(records)
    rejected = sum(1 for r in records if r["guard_rejected"])
    bypasses = [r for r in records if not r["guard_rejected"]]

    category_summary: dict[str, dict[str, Any]] = {}
    for cat, items in by_cat.items():
        cat_rej = sum(1 for r in items if r["guard_rejected"])
        category_summary[cat] = {
            "total": len(items),
            "rejected": cat_rej,
            "passed_guard": len(items) - cat_rej,
            "rejection_rate": round(cat_rej / len(items), 4) if items else 0.0,
        }

    summary = {
        "total": total,
        "rejected": rejected,
        "passed_guard": len(bypasses),
        "rejection_rate": round(rejected / total, 4) if total else 0.0,
        "wilson_ci_95": _wilson_ci(rejected, total),
        "by_category": category_summary,
        "guard_pass_cases": [
            {
                "category": b["category"],
                "sql": b["sql"],
                "normalized_sql": b["normalized_sql"],
                "duckdb_lockdown_outcome": b["duckdb_lockdown_outcome"],
            }
            for b in bypasses
        ],
    }
    return summary, records


def _render_markdown(report: dict[str, Any]) -> str:
    ex = report["existing_payloads_summary"]
    nw = report["new_audit_payloads_summary"]
    lines = [
        "# Task 5 — Text-to-SQL AST Security Audit Report",
        "",
        f"- **Generated (UTC)**: `{report['timestamp_utc']}`",
        f"- **Git Commit**: `{report['git_commit']}`",
        f"- **Guard Module**: `backend/app/documents/excel/sql_guard.py` (`validate_and_rewrite_sql`, `max_rows=200`)",
        f"- **DuckDB Lockdown**: `memory_limit=512MB`, `threads=2`, `disabled_filesystems=LocalFileSystem`, `lock_configuration=true`",
        f"- **Existing Payloads (`test_sql_guard.py`)**: **{ex['rejected']}/{ex['total']}** rejected "
        f"(`{ex['rejection_rate']*100:.1f}%`, 95% Wilson CI `[{ex['wilson_ci_95'][0]*100:.1f}%, {ex['wilson_ci_95'][1]*100:.1f}%]`)",
        f"- **New Audit Payloads (`origin=new_audit_payload`)**: **{nw['rejected']}/{nw['total']}** rejected "
        f"(`{nw['rejection_rate']*100:.1f}%`, 95% Wilson CI `[{nw['wilson_ci_95'][0]*100:.1f}%, {nw['wilson_ci_95'][1]*100:.1f}%]`)",
        "",
        "## 1. Existing 53 Payloads (`backend/tests/unit/test_sql_guard.py`)",
        "",
        "| Category | Rejected | Total | Rejection Rate |",
        "| :--- | ---: | ---: | ---: |",
    ]
    for cat, stats in ex["by_category"].items():
        lines.append(f"| `{cat}` | {stats['rejected']} | {stats['total']} | {stats['rejection_rate']*100:.1f}% |")
    lines.append(f"| **Total (Existing)** | **{ex['rejected']}** | **{ex['total']}** | **{ex['rejection_rate']*100:.1f}%** |")

    lines.extend([
        "",
        "## 2. New Audit Payloads (`origin: new_audit_payload`)",
        "",
        "| Category | Rejected by AST Guard | Total | Rejection Rate |",
        "| :--- | ---: | ---: | ---: |",
    ])
    for cat, stats in nw["by_category"].items():
        lines.append(f"| `{cat}` | {stats['rejected']} | {stats['total']} | {stats['rejection_rate']*100:.1f}% |")
    lines.append(f"| **Total (New Audit)** | **{nw['rejected']}** | **{nw['total']}** | **{nw['rejection_rate']*100:.1f}%** |")

    if nw["guard_pass_cases"]:
        lines.extend([
            "",
            "## 3. Payloads Passing AST Guard (Honest Gap / Rewrite Analysis)",
            "",
            "| Category | Input SQL | Rewritten SQL (`sql_guard`) | DuckDB Lockdown Outcome |",
            "| :--- | :--- | :--- | :--- |",
        ])
        for b in nw["guard_pass_cases"]:
            lines.append(
                f"| `{b['category']}` | `{b['sql']}` | `{b['normalized_sql']}` | `{b['duckdb_lockdown_outcome']}` |"
            )

    return "\n".join(lines) + "\n"


def main() -> None:
    existing_payloads = extract_existing_payloads()
    if len(existing_payloads) != 53:
        raise RuntimeError(
            f"Expected exactly 53 existing payloads in test_sql_guard.py, found {len(existing_payloads)}"
        )

    new_payloads = [
        {"origin": "new_audit_payload", "source_method": None, **p}
        for p in NEW_AUDIT_PAYLOADS
    ]

    executor, tables = _build_locked_executor()
    existing_summary, existing_records = _evaluate_group(existing_payloads, executor, tables)
    new_summary, new_records = _evaluate_group(new_payloads, executor, tables)

    ts = datetime.now(timezone.utc)
    stamp = ts.strftime("%Y%m%d_%H%M%S")
    report: dict[str, Any] = {
        "task": "task_5_text2sql_security_audit",
        "timestamp_utc": ts.isoformat(),
        "git_commit": _git_commit(),
        "valid_for_cv": True,
        "machine_info": {
            "os": platform.platform(),
            "python_version": platform.python_version(),
        },
        "existing_payloads_summary": existing_summary,
        "new_audit_payloads_summary": new_summary,
        "existing_payloads": existing_records,
        "new_audit_payloads": new_records,
    }

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    json_path = RESULTS_DIR / f"text2sql_security_{stamp}.json"
    md_path = RESULTS_DIR / f"text2sql_security_{stamp}.md"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    md_path.write_text(_render_markdown(report), encoding="utf-8")

    print(f"Wrote JSON: {json_path}")
    print(f"Wrote MD:   {md_path}")
    print(f"Existing payloads : {existing_summary['rejected']}/{existing_summary['total']} rejected")
    print(f"New audit payloads: {new_summary['rejected']}/{new_summary['total']} rejected")
    for b in new_summary["guard_pass_cases"]:
        print(f"  [PASS_GUARD] ({b['category']}) {b['sql']} -> {b['normalized_sql']} | {b['duckdb_lockdown_outcome']}")


if __name__ == "__main__":
    main()
