"""Deterministically build synthetic Excel fixtures for Task 5 Text-to-SQL evaluation.

Generates `eval/text2sql/fixtures/hr_departments_budget.xlsx` (sheet `PhongBan` ->
DuckDB table `phongban`) aligned with `data/hr_employees_mock.xlsx` (`nhansu`) so
multi-table JOIN evaluation questions have exact, reproducible ground truth.
"""

from __future__ import annotations

from pathlib import Path

from openpyxl import Workbook


FIXTURES_DIR = Path(__file__).resolve().parent
DEPT_WORKBOOK_PATH = FIXTURES_DIR / "hr_departments_budget.xlsx"

DEPARTMENT_ROWS: list[tuple[object, ...]] = [
    ("dept_code", "department", "manager_id", "annual_budget_million", "cost_center", "headcount_cap"),
    ("HR", "Nhân sự & Hành chính", "NV001", 480, "CC-100", 3),
    ("ENG", "Kỹ thuật & Sản phẩm", "NV002", 1500, "CC-200", 6),
    ("OPS", "Vận hành & CSKH", "NV004", 620, "CC-300", 4),
    ("SALES", "Kinh doanh", "NV005", 850, "CC-400", 5),
    ("MKT", "Marketing & Tăng trưởng", "NV007", 540, "CC-500", 3),
    ("FIN", "Tài chính & Kế toán", "NV008", 420, "CC-600", 2),
]


def build_department_fixture(output_path: Path = DEPT_WORKBOOK_PATH) -> Path:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "PhongBan"
    for row in DEPARTMENT_ROWS:
        ws.append(list(row))
    wb.save(output_path)
    return output_path


if __name__ == "__main__":
    out = build_department_fixture()
    print(f"Wrote fixture workbook: {out}")
