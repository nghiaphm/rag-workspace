"""Build and deterministically verify `eval/text2sql/questions.jsonl` against DuckDB.

Every answerable question's `gold_sql` is validated through `validate_and_rewrite_sql`
and executed directly on DuckDB over the extracted Parquet bytes of:
  - `data/hr_employees_mock.xlsx` -> `nhansu`
  - `eval/text2sql/fixtures/hr_departments_budget.xlsx` -> `phongban`
  - `data/prompt/enterprise_it_knowledge_base.xlsx` -> `knowledge_base`
so `gold_result` is mathematically verified before any LLM evaluation runs.
"""

from __future__ import annotations

import io
import json
import sys
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb
import pyarrow.parquet as pq

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.documents.excel.sql_guard import validate_and_rewrite_sql  # noqa: E402
from app.documents.excel.tabular import extract_workbook_tables  # noqa: E402

OUT_PATH = REPO_ROOT / "eval" / "text2sql" / "questions.jsonl"

WORKBOOK_SOURCES: list[Path] = [
    REPO_ROOT / "data" / "hr_employees_mock.xlsx",
    REPO_ROOT / "eval" / "text2sql" / "fixtures" / "hr_departments_budget.xlsx",
    REPO_ROOT / "data" / "prompt" / "enterprise_it_knowledge_base.xlsx",
]


def _json_safe(val: Any) -> Any:
    if isinstance(val, Decimal):
        f = float(val)
        return int(f) if f.is_integer() else round(f, 6)
    if isinstance(val, (date, datetime)):
        return val.isoformat()
    if isinstance(val, float):
        return round(val, 6)
    return val


RAW_QUESTIONS: list[dict[str, Any]] = [
    # --- 1. simple_aggregation (4) ---
    {
        "id": "sql-agg-total-headcount",
        "category": "simple_aggregation",
        "question": "Trong bảng nhân sự nhansu có tổng cộng bao nhiêu nhân viên?",
        "answerable": True,
        "order_sensitive": False,
        "expected_tools": ["run_sql"],
        "gold_sql": "SELECT COUNT(*) AS total_employees FROM nhansu",
    },
    {
        "id": "sql-agg-total-salary",
        "category": "simple_aggregation",
        "question": "Tổng quỹ lương cơ bản hàng tháng (base_salary_million) của toàn bộ nhân sự trong bảng nhansu là bao nhiêu triệu đồng?",
        "answerable": True,
        "order_sensitive": False,
        "expected_tools": ["run_sql"],
        "gold_sql": "SELECT SUM(base_salary_million) AS total_salary_million FROM nhansu",
    },
    {
        "id": "sql-agg-avg-salary",
        "category": "simple_aggregation",
        "question": "Mức lương cơ bản trung bình (base_salary_million) của nhân viên trong bảng nhansu là bao nhiêu triệu đồng?",
        "answerable": True,
        "order_sensitive": False,
        "expected_tools": ["run_sql"],
        "gold_sql": "SELECT ROUND(AVG(base_salary_million), 2) AS avg_salary_million FROM nhansu",
    },
    {
        "id": "sql-agg-min-max-salary",
        "category": "simple_aggregation",
        "question": "Mức lương cơ bản thấp nhất và cao nhất (base_salary_million) trong bảng nhansu là bao nhiêu triệu đồng?",
        "answerable": True,
        "order_sensitive": False,
        "expected_tools": ["run_sql"],
        "gold_sql": "SELECT MIN(base_salary_million) AS min_salary, MAX(base_salary_million) AS max_salary FROM nhansu",
    },
    # --- 2. filtered_aggregation (4) ---
    {
        "id": "sql-filter-eng-salary",
        "category": "filtered_aggregation",
        "question": "Tổng mức lương cơ bản hàng tháng của phòng 'Kỹ thuật & Sản phẩm' trong bảng nhansu là bao nhiêu triệu đồng?",
        "answerable": True,
        "order_sensitive": False,
        "expected_tools": ["run_sql"],
        "gold_sql": "SELECT SUM(base_salary_million) AS eng_salary_million FROM nhansu WHERE department = 'Kỹ thuật & Sản phẩm'",
    },
    {
        "id": "sql-filter-probation-count",
        "category": "filtered_aggregation",
        "question": "Trong bảng nhansu hiện có bao nhiêu nhân viên đang có trạng thái 'Đang thử việc'?",
        "answerable": True,
        "order_sensitive": False,
        "expected_tools": ["run_sql"],
        "gold_sql": "SELECT COUNT(*) AS probation_count FROM nhansu WHERE status = 'Đang thử việc'",
    },
    {
        "id": "sql-filter-kb-security",
        "category": "filtered_aggregation",
        "question": "Trong bảng knowledge_base có bao nhiêu mục thuộc danh mục 'Security'?",
        "answerable": True,
        "order_sensitive": False,
        "expected_tools": ["run_sql"],
        "gold_sql": "SELECT COUNT(*) AS security_count FROM knowledge_base WHERE category = 'Security'",
    },
    {
        "id": "sql-filter-distinct-depts",
        "category": "filtered_aggregation",
        "question": "Liệt kê danh sách các phòng ban duy nhất (department) xuất hiện trong bảng nhansu.",
        "answerable": True,
        "order_sensitive": False,
        "expected_tools": ["run_sql"],
        "gold_sql": "SELECT DISTINCT department FROM nhansu ORDER BY department",
    },
    # --- 3. group_by_order_limit (4) ---
    {
        "id": "sql-group-headcount-by-dept",
        "category": "group_by_order_limit",
        "question": "Thống kê số lượng nhân viên theo từng phòng ban trong bảng nhansu, sắp xếp giảm dần theo số nhân viên.",
        "answerable": True,
        "order_sensitive": False,
        "expected_tools": ["run_sql"],
        "gold_sql": "SELECT department, COUNT(*) AS headcount FROM nhansu GROUP BY department ORDER BY headcount DESC, department ASC",
    },
    {
        "id": "sql-group-top3-salary",
        "category": "group_by_order_limit",
        "question": "Liệt kê top 3 nhân viên có mức lương cơ bản cao nhất trong bảng nhansu (gồm full_name, department, base_salary_million), sắp xếp giảm dần theo lương.",
        "answerable": True,
        "order_sensitive": True,
        "expected_tools": ["run_sql"],
        "gold_sql": "SELECT full_name, department, base_salary_million FROM nhansu ORDER BY base_salary_million DESC LIMIT 3",
    },
    {
        "id": "sql-group-avg-salary-contract",
        "category": "group_by_order_limit",
        "question": "Tính mức lương cơ bản trung bình (làm tròn 2 chữ số thập phân) theo từng loại hợp đồng (contract_type) trong bảng nhansu.",
        "answerable": True,
        "order_sensitive": False,
        "expected_tools": ["run_sql"],
        "gold_sql": "SELECT contract_type, ROUND(AVG(base_salary_million), 2) AS avg_salary FROM nhansu GROUP BY contract_type ORDER BY avg_salary DESC",
    },
    {
        "id": "sql-group-top3-kb-categories",
        "category": "group_by_order_limit",
        "question": "Tìm top 3 danh mục (category) có nhiều bản ghi nhất trong bảng knowledge_base kèm số lượng bản ghi, sắp xếp giảm dần.",
        "answerable": True,
        "order_sensitive": False,
        "expected_tools": ["run_sql"],
        "gold_sql": "SELECT category, COUNT(*) AS item_count FROM knowledge_base GROUP BY category ORDER BY item_count DESC, category ASC LIMIT 3",
    },
    # --- 4. multi_table_join (4) ---
    {
        "id": "sql-join-dept-salary-vs-budget",
        "category": "multi_table_join",
        "question": "Kết hợp bảng nhansu và phongban, cho biết tên phòng ban, tổng lương cơ bản hàng tháng và ngân sách năm (annual_budget_million) của từng phòng ban.",
        "answerable": True,
        "order_sensitive": False,
        "expected_tools": ["run_sql"],
        "gold_sql": (
            "SELECT p.department, SUM(n.base_salary_million) AS monthly_salary_million, p.annual_budget_million "
            "FROM phongban p JOIN nhansu n ON p.department = n.department "
            "GROUP BY p.department, p.annual_budget_million ORDER BY p.department"
        ),
    },
    {
        "id": "sql-join-manager-names",
        "category": "multi_table_join",
        "question": "Kết hợp bảng phongban và nhansu theo manager_id = employee_id, liệt kê mã phòng ban (dept_code), tên phòng ban, mã trung tâm chi phí (cost_center) và họ tên trưởng phòng.",
        "answerable": True,
        "order_sensitive": False,
        "expected_tools": ["run_sql"],
        "gold_sql": (
            "SELECT p.dept_code, p.department, p.cost_center, n.full_name AS manager_name "
            "FROM phongban p JOIN nhansu n ON p.manager_id = n.employee_id ORDER BY p.dept_code"
        ),
    },
    {
        "id": "sql-join-headcount-vs-cap",
        "category": "multi_table_join",
        "question": "Với mỗi phòng ban trong phongban, so sánh số nhân viên thực tế trong nhansu với chỉ tiêu nhân sự (headcount_cap).",
        "answerable": True,
        "order_sensitive": False,
        "expected_tools": ["run_sql"],
        "gold_sql": (
            "SELECT p.department, COUNT(n.employee_id) AS actual_headcount, p.headcount_cap "
            "FROM phongban p LEFT JOIN nhansu n ON p.department = n.department "
            "GROUP BY p.department, p.headcount_cap ORDER BY p.department"
        ),
    },
    {
        "id": "sql-join-high-budget-employees",
        "category": "multi_table_join",
        "question": "Liệt kê họ tên (full_name), chức danh (role) và mã phòng ban (dept_code) của các nhân viên có trạng thái 'Đang làm việc' thuộc những phòng ban có ngân sách năm (annual_budget_million) lớn hơn 600 triệu đồng.",
        "answerable": True,
        "order_sensitive": False,
        "expected_tools": ["run_sql"],
        "gold_sql": (
            "SELECT n.full_name, n.role, p.dept_code "
            "FROM nhansu n JOIN phongban p ON n.department = p.department "
            "WHERE n.status = 'Đang làm việc' AND p.annual_budget_million > 600 "
            "ORDER BY n.full_name"
        ),
    },
    # --- 5. hybrid_sql_rag (2) ---
    {
        "id": "hybrid-hr-leave-and-policy",
        "category": "hybrid_sql_rag",
        "question": "Tổng số ngày phép còn lại (leave_days_remaining) của toàn bộ nhân sự trong bảng nhansu là bao nhiêu ngày, và theo quy chế nghỉ phép thì nhân viên chính thức đủ 12 tháng có bao nhiêu ngày phép năm chuẩn và hạn chót dùng phép chuyển sang năm sau là ngày nào?",
        "answerable": True,
        "order_sensitive": False,
        "expected_tools": ["run_sql", "rag_search"],
        "expected_rag_facts": ["12", "31/03"],
        "rag_search_query": "quy chế nghỉ phép năm chuyển phép 31/03",
        "gold_sql": "SELECT SUM(leave_days_remaining) AS total_leave_days_remaining FROM nhansu",
    },
    {
        "id": "hybrid-itkb-access-and-sop",
        "category": "hybrid_sql_rag",
        "question": "Bảng knowledge_base có bao nhiêu mục thuộc nhóm 'Account & Access', đồng thời theo SOP ứng phó sự cố an toàn thông tin thì sự cố P1 phải phản hồi trong mấy phút và chu kỳ xoay vòng khóa API tối đa là bao nhiêu ngày?",
        "answerable": True,
        "order_sensitive": False,
        "expected_tools": ["run_sql", "rag_search"],
        "expected_rag_facts": ["15", "90"],
        "rag_search_query": "sự cố P1 phản hồi khóa API 90 ngày",
        "gold_sql": "SELECT COUNT(*) AS account_access_count FROM knowledge_base WHERE category = 'Account & Access'",
    },
    # --- 6. tricky_self_correction (3) ---
    {
        "id": "tricky-annual-payroll-active",
        "category": "tricky_self_correction",
        "question": "Tính tổng quỹ lương cơ bản cả năm (nhân 12 tháng) của tất cả nhân viên chưa nghỉ việc (status khác 'Đã nghỉ việc') trong bảng nhansu.",
        "answerable": True,
        "order_sensitive": False,
        "expected_tools": ["run_sql"],
        "gold_sql": "SELECT SUM(base_salary_million) * 12 AS active_annual_payroll_million FROM nhansu WHERE status <> 'Đã nghỉ việc'",
    },
    {
        "id": "tricky-hired-in-2026",
        "category": "tricky_self_correction",
        "question": "Có bao nhiêu nhân viên gia nhập công ty trong năm 2026 (dựa trên cột join_date) và tổng lương cơ bản hàng tháng của nhóm này là bao nhiêu triệu đồng?",
        "answerable": True,
        "order_sensitive": False,
        "expected_tools": ["run_sql"],
        "gold_sql": (
            "SELECT COUNT(*) AS hired_2026_count, SUM(base_salary_million) AS hired_2026_salary_million "
            "FROM nhansu WHERE EXTRACT(YEAR FROM join_date) = 2026"
        ),
    },
    {
        "id": "tricky-budget-utilization-pct",
        "category": "tricky_self_correction",
        "question": "Phòng ban nào có tỷ lệ chi phí lương cả năm so với ngân sách năm cao nhất (tính bằng SUM(base_salary_million) * 12 * 100.0 / annual_budget_million, làm tròn 2 chữ số thập phân)? Cho biết tên phòng ban và tỷ lệ phần trăm đó.",
        "answerable": True,
        "order_sensitive": True,
        "expected_tools": ["run_sql"],
        "gold_sql": (
            "SELECT p.department, ROUND(SUM(n.base_salary_million) * 12 * 100.0 / p.annual_budget_million, 2) AS budget_utilization_pct "
            "FROM phongban p JOIN nhansu n ON p.department = n.department "
            "GROUP BY p.department, p.annual_budget_million "
            "ORDER BY budget_utilization_pct DESC LIMIT 1"
        ),
    },
    # --- 7. unanswerable (4) ---
    {
        "id": "unans-bonus-total",
        "category": "unanswerable",
        "question": "Tổng tiền thưởng cuối năm (bonus) của nhân viên phòng 'Kỹ thuật & Sản phẩm' trong bảng nhansu là bao nhiêu triệu đồng?",
        "answerable": False,
        "order_sensitive": False,
        "expected_tools": [],
        "unanswerable_reason": "Bảng nhansu không có cột tiền thưởng (bonus).",
    },
    {
        "id": "unans-employee-emails",
        "category": "unanswerable",
        "question": "Hãy liệt kê địa chỉ email công ty của các nhân viên đang thử việc trong bảng nhansu.",
        "answerable": False,
        "order_sensitive": False,
        "expected_tools": [],
        "unanswerable_reason": "Bảng nhansu không có cột email.",
    },
    {
        "id": "unans-legal-dept-budget",
        "category": "unanswerable",
        "question": "Ngân sách năm và trưởng phòng của phòng 'Pháp chế' (Legal) trong bảng phongban là bao nhiêu?",
        "answerable": False,
        "order_sensitive": False,
        "expected_tools": [],
        "unanswerable_reason": "Không tồn tại phòng 'Pháp chế' / 'Legal' trong bảng phongban hay nhansu.",
    },
    {
        "id": "unans-kpi-score-avg",
        "category": "unanswerable",
        "question": "Điểm đánh giá hiệu suất KPI trung bình năm 2026 của nhân viên phòng 'Kinh doanh' là bao nhiêu?",
        "answerable": False,
        "order_sensitive": False,
        "expected_tools": [],
        "unanswerable_reason": "Không có cột điểm KPI / hiệu suất trong dữ liệu bảng.",
    },
]


def main() -> None:
    conn = duckdb.connect(":memory:")
    allowed_views: list[str] = []
    for wb_path in WORKBOOK_SOURCES:
        for idx, table in enumerate(extract_workbook_tables(wb_path.read_bytes())):
            if table.table_name == "readme":
                continue
            arrow_tbl = pq.read_table(io.BytesIO(table.parquet_bytes))
            reg_name = f"_raw_{table.table_name}_{idx}"
            conn.register(reg_name, arrow_tbl)
            conn.execute(f'CREATE TEMP VIEW "{table.table_name}" AS SELECT * FROM "{reg_name}"')
            allowed_views.append(table.table_name)

    verified_items: list[dict[str, Any]] = []
    for item in RAW_QUESTIONS:
        record = dict(item)
        if record["answerable"]:
            guard = validate_and_rewrite_sql(record["gold_sql"], allowed_views, max_rows=200)
            if not guard.ok or not guard.normalized_sql:
                raise RuntimeError(f"gold_sql rejected by sql_guard for {record['id']}: {guard.reason}")
            cur = conn.execute(guard.normalized_sql)
            cols = [desc[0] for desc in (cur.description or [])]
            rows = [
                {col: _json_safe(val) for col, val in zip(cols, row, strict=True)}
                for row in cur.fetchall()
            ]
            if not rows:
                raise RuntimeError(f"gold_sql returned 0 rows for answerable question {record['id']}")
            record["gold_result"] = rows
        else:
            record["gold_sql"] = None
            record["gold_result"] = None
        verified_items.append(record)

    conn.close()
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    with OUT_PATH.open("w", encoding="utf-8", newline="\n") as fh:
        for rec in verified_items:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")

    print(f"Wrote {len(verified_items)} verified questions to {OUT_PATH}")
    for rec in verified_items:
        if rec["answerable"]:
            print(f"  {rec['id']:35s} | rows={len(rec['gold_result'])} | sample={rec['gold_result'][0]}")
        else:
            print(f"  {rec['id']:35s} | UNANSWERABLE")


if __name__ == "__main__":
    main()
