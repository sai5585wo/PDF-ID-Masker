#!/usr/bin/env python3
"""
一致性验证脚本：对比 PDFProcessor 实时检测结果与 debug_ids_output.json 标准答案。
任何漏检或坐标偏移超阈值均以 exit 1 报错。
"""

import json
import sys
import time
from pathlib import Path

project_root = Path(__file__).parent
sys.path.insert(0, str(project_root))

from pdf_id_eraser.core.pdf_processor import PDFProcessor

GROUND_TRUTH = project_root / "debug_ids_output.json"
PDF_PATH = project_root / "test_pdfs" / "测试文件.pdf"
COORD_TOLERANCE_PT = 20.0


def load_ground_truth():
    with open(GROUND_TRUTH, encoding="utf-8") as f:
        return json.load(f)


def rect_distance(a, b) -> float:
    """两个 rect dict 的最大单边偏移（PDF pt 坐标）。"""
    return max(
        abs(a["x0"] - b["x0"]),
        abs(a["y0"] - b["y0"]),
        abs(a["x1"] - b["x1"]),
        abs(a["y1"] - b["y1"]),
    )


def find_best_match(expected_rect, actual_rects):
    """在 actual_rects 中找到与 expected_rect 偏移最小的，返回 (距离, rect)。"""
    best_dist = float("inf")
    best = None
    for ar in actual_rects:
        d = rect_distance(expected_rect, ar)
        if d < best_dist:
            best_dist = d
            best = ar
    return best_dist, best


def extract_rects_for_id(page_result, target_id):
    """从实时检测的 page_result 中提取某 ID 的所有 PDF rect。"""
    rects = []
    for pos in page_result.get("id_positions", []):
        id_num = None
        rect_obj = None
        if isinstance(pos, tuple) and len(pos) == 2:
            id_num, rect_obj = pos
        elif isinstance(pos, dict):
            id_num = pos.get("id")
            rect_obj = pos.get("rect")

        if id_num != target_id or rect_obj is None:
            continue

        if hasattr(rect_obj, "x0"):
            rects.append({"x0": rect_obj.x0, "y0": rect_obj.y0,
                          "x1": rect_obj.x1, "y1": rect_obj.y1})
        elif isinstance(rect_obj, dict) and "x0" in rect_obj:
            rects.append(rect_obj)
    return rects


def main():
    gt = load_ground_truth()
    gt_pages = {p["page_number"]: p for p in gt["pages"]}

    print(f"标准答案: {gt['total_ids_found']} 次检出, {gt['unique_ids']} 唯一 ID, {gt['total_pages']} 页")
    print(f"PDF: {PDF_PATH}")
    print("-" * 60)

    t0 = time.time()
    processor = PDFProcessor(config={"enable_ocr": True})
    result = processor.detect_ids_in_pdf(str(PDF_PATH))
    elapsed = time.time() - t0

    if not result["success"]:
        print(f"FAIL: 检测失败 — {result.get('error')}")
        sys.exit(1)

    actual_pages = {p["page_number"]: p for p in result["page_results"]}

    failures = []
    warnings = []

    for page_num, gt_page in gt_pages.items():
        gt_ids = set(gt_page["detected_ids"])
        actual_page = actual_pages.get(page_num, {})
        actual_ids = set(actual_page.get("detected_ids", []))

        missing = gt_ids - actual_ids
        if missing:
            failures.append(f"第 {page_num} 页: 漏检 ID {missing}")

        gt_positions = gt_page.get("id_positions", [])
        gt_embed = gt_page.get("embed_positions", [])
        if gt_ids and not gt_positions and not gt_embed:
            warnings.append(f"第 {page_num} 页: 标准答案无坐标，跳过坐标比对")
            continue

        ids_with_gt_positions = set()
        gt_rects_by_id = {}
        for gt_pos in gt_positions:
            gt_id = gt_pos.get("id")
            gt_rect = gt_pos.get("rect")
            if gt_id and gt_rect:
                ids_with_gt_positions.add(gt_id)
                gt_rects_by_id.setdefault(gt_id, []).append(gt_rect)

        for gt_id, gt_rects in gt_rects_by_id.items():
            actual_rects = extract_rects_for_id(actual_page, gt_id)
            if not actual_rects:
                failures.append(
                    f"第 {page_num} 页: ID {gt_id} 标准答案有坐标但实时检测无坐标"
                )
                continue

            best_pair_dist = float("inf")
            for gr in gt_rects:
                d, _ = find_best_match(gr, actual_rects)
                best_pair_dist = min(best_pair_dist, d)

            if best_pair_dist > COORD_TOLERANCE_PT:
                failures.append(
                    f"第 {page_num} 页: ID {gt_id} 最近坐标偏移 {best_pair_dist:.2f}pt > {COORD_TOLERANCE_PT}pt"
                )

    print(f"\n耗时: {elapsed:.1f} 秒")
    print(f"实时检出: {result['total_ids']} 次, {result['unique_ids']} 唯一")

    if warnings:
        print("\n--- WARNINGS ---")
        for w in warnings:
            print(f"  WARN: {w}")

    if failures:
        print("\n--- FAILURES ---")
        for f in failures:
            print(f"  FAIL: {f}")
        print(f"\nRESULT: FAIL ({len(failures)} 项)")
        sys.exit(1)

    print("\nRESULT: PASS")
    sys.exit(0)


if __name__ == "__main__":
    main()
