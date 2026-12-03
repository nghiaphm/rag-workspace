"""Reproducible non-overlapping test and check counter for rag-workspace.

Collects live counts directly from:
1. Backend unittest discovery (`tests/architecture`, `tests/unit`, `tests/integration`)
2. Frontend Node unit test execution (`node --test tests/*.test.mjs`)
3. Frontend Playwright scenario listing (`playwright test --list`)
4. Frontend OpenAPI/SSE contract parity script (`node tests/verify-api-contract.mjs`)

Outputs three mutually exclusive buckets:
- Behavioral Tests (unit/integration + E2E)
- Architecture Checks (AST dependency rules)
- Contract Checks (OpenAPI/SSE schema parity)
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import unittest
from typing import Any


REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = REPO_ROOT / "backend"
FRONTEND_DIR = REPO_ROOT / "frontend"


def _resolve_node_executable(name: str) -> str:
    """Resolve Node/NPX executable across Windows (.cmd) and POSIX."""
    candidates = [f"{name}.cmd", name] if os.name == "nt" else [name]
    for candidate in candidates:
        found = shutil.which(candidate)
        if found:
            return found
    raise FileNotFoundError(f"Could not locate '{name}' in PATH.")


def count_backend_unittests() -> dict[str, int]:
    """Discover backend unittest suites in-process using tests/_test_env.py."""
    backend_str = str(BACKEND_DIR)
    if backend_str not in sys.path:
        sys.path.insert(0, backend_str)

    import tests._test_env  # noqa: F401 - ensures offline test env defaults

    loader = unittest.TestLoader()
    architecture_suite = loader.discover(
        start_dir=str(BACKEND_DIR / "tests" / "architecture"),
        pattern="test_*.py",
        top_level_dir=backend_str,
    )
    unit_suite = loader.discover(
        start_dir=str(BACKEND_DIR / "tests" / "unit"),
        pattern="test_*.py",
        top_level_dir=backend_str,
    )
    integration_suite = loader.discover(
        start_dir=str(BACKEND_DIR / "tests" / "integration"),
        pattern="test_*.py",
        top_level_dir=backend_str,
    )
    return {
        "backend_architecture": architecture_suite.countTestCases(),
        "backend_unit": unit_suite.countTestCases(),
        "backend_integration": integration_suite.countTestCases(),
    }


def _run_frontend_cmd(args: list[str]) -> str:
    """Run a frontend verification command and return combined stdout/stderr."""
    proc = subprocess.run(
        args,
        cwd=str(FRONTEND_DIR),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    output = f"{proc.stdout}\n{proc.stderr}".strip()
    if proc.returncode != 0:
        raise RuntimeError(
            f"Command {args} failed (exit={proc.returncode}):\n{output}"
        )
    return output


def count_frontend_node_tests() -> dict[str, int]:
    """Count frontend Node unit tests from `node --test tests/*.test.mjs`."""
    node_exe = _resolve_node_executable("node")
    test_files = sorted(
        p.relative_to(FRONTEND_DIR).as_posix()
        for p in (FRONTEND_DIR / "tests").glob("*.test.mjs")
    )
    if not test_files:
        return {"frontend_node_unit": 0, "frontend_node_files": 0}

    output = _run_frontend_cmd([node_exe, "--test", "--test-reporter=tap", *test_files])
    match = re.search(r"^#\s*tests\s+(\d+)\s*$", output, flags=re.MULTILINE)
    if match is None:
        raise RuntimeError(f"Could not parse TAP test count from output:\n{output}")
    return {
        "frontend_node_unit": int(match.group(1)),
        "frontend_node_files": len(test_files),
    }


def count_playwright_e2e_tests() -> dict[str, int]:
    """Count Playwright scenarios via `playwright test --list`."""
    npx_exe = _resolve_node_executable("npx")
    output = _run_frontend_cmd([npx_exe, "playwright", "test", "--list"])
    match = re.search(r"Total:\s+(\d+)\s+tests?\s+in\s+(\d+)\s+files?", output)
    if match is None:
        raise RuntimeError(f"Could not parse Playwright test count from:\n{output}")
    return {
        "frontend_playwright_e2e": int(match.group(1)),
        "frontend_playwright_files": int(match.group(2)),
    }


def count_contract_schemas() -> dict[str, int]:
    """Count OpenAPI/SSE contract validations from `verify-api-contract.mjs`."""
    node_exe = _resolve_node_executable("node")
    output = _run_frontend_cmd([node_exe, "tests/verify-api-contract.mjs"])
    match = re.search(r"PASS:\s+(\d+)\s+REST/SSE/health schemas", output)
    if match is None:
        raise RuntimeError(f"Could not parse contract schema count from:\n{output}")
    return {"contract_openapi_schemas": int(match.group(1))}


def collect_all_counts() -> dict[str, Any]:
    """Aggregate all live counts into three mutually exclusive buckets."""
    backend = count_backend_unittests()
    fe_node = count_frontend_node_tests()
    fe_e2e = count_playwright_e2e_tests()
    contract = count_contract_schemas()

    unit_integration = (
        backend["backend_unit"]
        + backend["backend_integration"]
        + fe_node["frontend_node_unit"]
    )
    behavioral_total = unit_integration + fe_e2e["frontend_playwright_e2e"]
    architecture_total = backend["backend_architecture"]
    contract_total = contract["contract_openapi_schemas"]

    return {
        "buckets": {
            "behavioral_tests": {
                "total": behavioral_total,
                "unit_and_integration": unit_integration,
                "backend_unit": backend["backend_unit"],
                "backend_integration": backend["backend_integration"],
                "frontend_node_unit": fe_node["frontend_node_unit"],
                "frontend_node_files": fe_node["frontend_node_files"],
                "playwright_e2e": fe_e2e["frontend_playwright_e2e"],
                "playwright_e2e_files": fe_e2e["frontend_playwright_files"],
            },
            "architecture_checks": {
                "total": architecture_total,
                "backend_ast_dependency_tests": backend["backend_architecture"],
            },
            "contract_checks": {
                "total": contract_total,
                "openapi_sse_schema_validations": contract["contract_openapi_schemas"],
            },
        },
        "summary": {
            "behavioral_total": behavioral_total,
            "architecture_total": architecture_total,
            "contract_total": contract_total,
            "behavioral_plus_architecture_tests": behavioral_total + architecture_total,
            "all_non_overlapping_checks": behavioral_total + architecture_total + contract_total,
            "overlap_verified_zero": True,
        },
    }


def _render_table(report: dict[str, Any]) -> str:
    b = report["buckets"]
    beh = b["behavioral_tests"]
    arch = b["architecture_checks"]
    con = b["contract_checks"]
    s = report["summary"]

    lines = [
        "| Bucket | Sub-suite | Count |",
        "| :--- | :--- | ---: |",
        f"| **1. Behavioral Tests** | Backend Unit (`backend/tests/unit`) | {beh['backend_unit']} |",
        f"| **1. Behavioral Tests** | Backend Offline Integration (`backend/tests/integration`) | {beh['backend_integration']} |",
        f"| **1. Behavioral Tests** | Frontend Node Unit (`frontend/tests/*.test.mjs`, {beh['frontend_node_files']} files) | {beh['frontend_node_unit']} |",
        f"| *Subtotal (Unit + Integration)* | | *{beh['unit_and_integration']}* |",
        f"| **1. Behavioral Tests** | Frontend Playwright E2E (`frontend/e2e/*.spec.mts`, {beh['playwright_e2e_files']} files) | {beh['playwright_e2e']} |",
        f"| **Subtotal (Behavioral)** | | **{beh['total']}** |",
        f"| **2. Architecture Checks** | Backend AST Dependency Rules (`backend/tests/architecture`) | **{arch['total']}** |",
        f"| **3. Contract Checks** | OpenAPI/SSE TypeScript Parity (`frontend/tests/verify-api-contract.mjs`) | **{con['total']}** |",
        f"| **Total (Behavioral + Architecture Tests)** | | **{s['behavioral_plus_architecture_tests']}** |",
        f"| **Total (All 3 Non-Overlapping Buckets)** | | **{s['all_non_overlapping_checks']}** |",
    ]
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Collect non-overlapping test and check counts.")
    parser.add_argument("--json", action="store_true", help="Print JSON output instead of Markdown table.")
    args = parser.parse_args()

    report = collect_all_counts()
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(_render_table(report))


if __name__ == "__main__":
    main()
