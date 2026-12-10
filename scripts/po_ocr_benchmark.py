"""Benchmark the OCR fallback against the text-layer parser on raw PO samples.

Each PDF is rasterized into an image-only PDF (no text layer), converted through
the automatic OCR fallback, and compared with the same PDF parsed from its text
layer.  This is the calibration harness used to tune normalize_ocr_lines(); it is
not part of the unit-test run because it needs Tesseract and the raw samples.

Usage:
    python scripts/po_ocr_benchmark.py 原始数据 "PO 81965 PI 198286" "PO 84976 PI 202857"
"""
from __future__ import annotations

import argparse
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import fitz  # noqa: E402

from label_parser.po_tracking import discover_pdfs, read_order, rows_for  # noqa: E402


def normalize_row(row):
    def text(value):
        return " ".join(str(value).split()) if value is not None else ""

    return tuple(text(value) for value in row)


def rasterize(source: Path, destination: Path) -> None:
    with fitz.open(source) as src, fitz.open() as dst:
        for page in src:
            pix = page.get_pixmap(dpi=300, colorspace=fitz.csRGB, alpha=False)
            target = dst.new_page(width=page.rect.width, height=page.rect.height)
            target.insert_image(target.rect, stream=pix.tobytes("png"))
        dst.save(destination)


def main() -> int:
    parser = argparse.ArgumentParser(description="对比采购单文字层与 OCR 兜底结果")
    parser.add_argument("roots", nargs="+", type=Path, help="包含样例 PDF 的目录")
    args = parser.parse_args()

    pdfs: list[Path] = []
    for root in args.roots:
        if not root.is_dir():
            parser.error(f"目录不存在：{root}")
        pdfs.extend(discover_pdfs(root))
    if not pdfs:
        parser.error("没有找到 PDF 文件。")

    failures = 0
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        for number, pdf in enumerate(pdfs, start=1):
            try:
                text_rows = rows_for(read_order(pdf))
            except Exception as exc:  # noqa: BLE001 - some samples need manual handling
                print(f"[跳过] {pdf.name}: 文字层无法生成基准（{exc}）")
                continue

            scanned = tmp / f"scan_{number}.pdf"
            rasterize(pdf, scanned)
            with fitz.open(scanned) as doc:
                text_length = sum(len(page.get_text().strip()) for page in doc)
            try:
                ocr_order = read_order(scanned)
                ocr_rows = rows_for(ocr_order)
            except Exception as exc:  # noqa: BLE001 - report and continue
                failures += 1
                print(f"[失败] {pdf.name}: OCR 兜底报错（{exc}）")
                continue

            expected = [normalize_row(row) for row in text_rows]
            actual = [normalize_row(row) for row in ocr_rows]
            diffs = [
                (index, expected[index], actual[index])
                for index in range(min(len(expected), len(actual)))
                if expected[index] != actual[index]
            ]
            same = len(expected) == len(actual) and not diffs and ocr_order.engine == "ocr"
            marker = "OK" if same else "差异"
            print(
                f"[{marker}] {pdf.name}: 文字层 {len(expected)} 行 / "
                f"OCR {len(actual)} 行 / 文本层残留 {text_length} 字符 / "
                f"兜底引擎 {ocr_order.engine}"
            )
            if not same:
                failures += 1
                for index, wanted, got in diffs[:5]:
                    columns = [
                        f"列{offset + 1}: {a!r} != {b!r}"
                        for offset, (a, b) in enumerate(zip(wanted, got))
                        if a != b
                    ]
                    print(f"    行 {index + 1}: " + "；".join(columns))

    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
