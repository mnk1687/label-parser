"""CLI wrapper for the PO PDF -> 11-column tracking Excel converter.

Usage:
    python scripts/po_to_tracking.py 原始数据 --output 输出数据
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from label_parser.po_tracking import convert_targets  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="根据采购单 PDF 生成 11 列跟踪 Excel")
    parser.add_argument("root", type=Path, help="包含各 PO 文件夹的根目录")
    parser.add_argument("--output", type=Path, default=Path("输出数据"), help="输出目录")
    args = parser.parse_args()

    if not args.root.is_dir():
        parser.error(f"目录不存在：{args.root}")

    results, errors = convert_targets(
        [args.root],
        args.output,
        progress=lambda text: print(text, file=sys.stderr),
    )
    for result in results:
        engine = "  [OCR]" if result.get("engine") == "ocr" else ""
        print(
            f"PO {result['po']}  PI {result['pi']}  SO {result['so']}  "
            f"items={result['item_count']}  rows={result['rows']}  -> {result['destination']}{engine}"
        )
        for warning in result.get("warnings", []):
            print(f"  注意：{warning}", file=sys.stderr)
    for error in errors:
        print(f"失败：{error}", file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
