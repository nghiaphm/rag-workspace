"""Validate eval/golden_set.jsonl schema, split proportions, and corpus grounding."""

from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import sys
from typing import Any


REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_GOLDEN_SET = REPO_ROOT / "eval" / "golden_set.jsonl"

ALLOWED_CATEGORIES: frozenset[str] = frozenset(
    {
        "single_doc_lookup",
        "multi_doc_synthesis",
        "table_excel_content",
        "multilingual_diacritics",
        "ambiguous_underspecified",
        "out_of_scope",
        "document_version",
    }
)
ALLOWED_SPLITS: frozenset[str] = frozenset({"dev", "test"})
ALLOWED_LANGUAGES: frozenset[str] = frozenset(
    {
        "vi",
        "vi_no_diacritics",
        "en",
    }
)
REQUIRED_KEYS: frozenset[str] = frozenset(
    {
        "id",
        "category",
        "split",
        "question",
        "language",
        "gold_source_docs",
        "key_points",
        "should_refuse",
        "is_decoy",
        "needs_human_review",
    }
)


def validate_golden_set(
    path: Path = DEFAULT_GOLDEN_SET,
    *,
    require_frozen: bool = False,
) -> dict[str, Any]:
    """Validate all rows in golden_set.jsonl and return summary statistics."""
    if not path.is_file():
        raise FileNotFoundError(f"Golden set file not found: {path}")

    errors: list[str] = []
    seen_ids: set[str] = set()
    rows: list[dict[str, Any]] = []

    raw_lines = path.read_text(encoding="utf-8").splitlines()
    for line_no, raw_line in enumerate(raw_lines, start=1):
        stripped = raw_line.strip()
        if not stripped:
            continue
        try:
            item = json.loads(stripped)
        except json.JSONDecodeError as exc:
            errors.append(f"Line {line_no}: invalid JSON ({exc})")
            continue
        if not isinstance(item, dict):
            errors.append(f"Line {line_no}: JSON row must be an object")
            continue

        missing = sorted(REQUIRED_KEYS - set(item.keys()))
        if missing:
            errors.append(f"Line {line_no} ({item.get('id', '?')}): missing keys {missing}")
            continue

        qid = item["id"]
        if not isinstance(qid, str) or not qid.strip():
            errors.append(f"Line {line_no}: 'id' must be a non-empty string")
        elif qid in seen_ids:
            errors.append(f"Line {line_no}: duplicate id '{qid}'")
        else:
            seen_ids.add(qid)

        cat = item["category"]
        if cat not in ALLOWED_CATEGORIES:
            errors.append(f"{qid}: invalid category '{cat}'")

        split = item["split"]
        if split not in ALLOWED_SPLITS:
            errors.append(f"{qid}: invalid split '{split}'")

        lang = item["language"]
        if lang not in ALLOWED_LANGUAGES:
            errors.append(f"{qid}: invalid language '{lang}'")

        question = item["question"]
        if not isinstance(question, str) or not question.strip():
            errors.append(f"{qid}: 'question' must be non-empty")

        should_refuse = item["should_refuse"]
        if not isinstance(should_refuse, bool):
            errors.append(f"{qid}: 'should_refuse' must be boolean")

        is_decoy = item["is_decoy"]
        if not isinstance(is_decoy, bool):
            errors.append(f"{qid}: 'is_decoy' must be boolean")
        elif is_decoy and should_refuse is True:
            errors.append(f"{qid}: decoy questions must be in-scope (should_refuse=false)")

        if not isinstance(item["needs_human_review"], bool):
            errors.append(f"{qid}: 'needs_human_review' must be boolean")

        gold_docs = item["gold_source_docs"]
        key_points = item["key_points"]
        if not isinstance(gold_docs, list):
            errors.append(f"{qid}: 'gold_source_docs' must be a list")
            gold_docs = []
        if not isinstance(key_points, list) or not all(isinstance(kp, str) and kp.strip() for kp in key_points):
            errors.append(f"{qid}: 'key_points' must be a list of non-empty strings")
            key_points = []

        if should_refuse:
            if gold_docs:
                errors.append(f"{qid}: out-of-scope (should_refuse=true) must have empty gold_source_docs")
            if key_points:
                errors.append(f"{qid}: out-of-scope (should_refuse=true) must have empty key_points")
        else:
            if not gold_docs:
                errors.append(f"{qid}: in-scope question must specify >= 1 gold_source_docs entry")
            if not key_points:
                errors.append(f"{qid}: in-scope question must specify >= 1 key_points entry")
            for doc_entry in gold_docs:
                if not isinstance(doc_entry, dict) or not isinstance(doc_entry.get("doc"), str):
                    errors.append(f"{qid}: gold_source_docs entries must be dicts with string 'doc'")
                    continue
                doc_path = REPO_ROOT / doc_entry["doc"]
                if not doc_path.is_file():
                    errors.append(f"{qid}: missing corpus file on disk: {doc_entry['doc']}")

            if cat == "multi_doc_synthesis" and len({d.get("doc") for d in gold_docs if isinstance(d, dict)}) < 2:
                errors.append(f"{qid}: multi_doc_synthesis must cite >= 2 distinct gold_source_docs")

            if cat == "document_version":
                superseded = item.get("superseded_docs")
                if not isinstance(superseded, list) or not superseded:
                    errors.append(f"{qid}: document_version must list superseded_docs")
                else:
                    for old_doc in superseded:
                        if not isinstance(old_doc, str) or not (REPO_ROOT / old_doc).is_file():
                            errors.append(f"{qid}: missing superseded_doc on disk: {old_doc}")

        rows.append(item)

    is_v2 = path.name == "golden_set_v2.jsonl" or any(r.get("set_version") == "v2" for r in rows)
    if is_v2:
        if not (30 <= len(rows) <= 45):
            errors.append(f"Expected 30..45 questions for v2, found {len(rows)}")
        for r in rows:
            if r.get("set_version") != "v2":
                errors.append(f"{r.get('id', '?')}: v2 row must have set_version='v2'")
        if DEFAULT_GOLDEN_SET.is_file() and path.resolve() != DEFAULT_GOLDEN_SET.resolve():
            v1_ids = {
                json.loads(line)["id"]
                for line in DEFAULT_GOLDEN_SET.read_text(encoding="utf-8").splitlines()
                if line.strip()
            }
            overlap = sorted(seen_ids & v1_ids)
            if overlap:
                errors.append(f"v2 IDs overlap with frozen v1 golden_set.jsonl: {overlap}")
    else:
        if not (40 <= len(rows) <= 60):
            errors.append(f"Expected 40..60 questions total, found {len(rows)}")

    unreviewed = [r["id"] for r in rows if r.get("needs_human_review") is True]
    if require_frozen and unreviewed:
        errors.append(
            f"--require-frozen failed: {len(unreviewed)} question(s) still have needs_human_review=true"
        )

    cat_counts = Counter(r["category"] for r in rows)
    split_counts = Counter(r["split"] for r in rows)
    lang_counts = Counter(r["language"] for r in rows)
    cue_counts = Counter(r["cue_type"] for r in rows if r.get("cue_type"))
    oos_subtype_counts = Counter(r["oos_subtype"] for r in rows if r.get("oos_subtype"))
    decoy_count = sum(1 for r in rows if r.get("is_decoy"))
    refuse_count = sum(1 for r in rows if r.get("should_refuse"))

    summary: dict[str, Any] = {
        "path": path.resolve().relative_to(REPO_ROOT).as_posix(),
        "set_version": "v2" if is_v2 else "v1",
        "total": len(rows),
        "splits": dict(split_counts),
        "categories": dict(cat_counts),
        "languages": dict(lang_counts),
        "decoy_count": decoy_count,
        "should_refuse_count": refuse_count,
        "needs_human_review_count": len(unreviewed),
        "errors": errors,
        "ok": len(errors) == 0,
    }
    if cue_counts:
        summary["cue_types"] = dict(cue_counts)
    if oos_subtype_counts:
        summary["oos_subtypes"] = dict(oos_subtype_counts)
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Validate eval/golden_set.jsonl or eval/golden_set_v2.jsonl.")
    parser.add_argument("--path", "--dataset", dest="path", type=Path, default=DEFAULT_GOLDEN_SET)
    parser.add_argument(
        "--require-frozen",
        action="store_true",
        help="Fail if any question still has needs_human_review=true.",
    )
    args = parser.parse_args()

    summary = validate_golden_set(args.path, require_frozen=args.require_frozen)
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    if not summary["ok"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
