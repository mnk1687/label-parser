"""Generate the 11-column tracking Excel directly from NATco purchase-order PDFs.

The PDFs are purchase orders (Crystal Reports), not production label sheets.
Output columns: S/NO- TP, PI, So, OS, ITEM, Type, color, SIZE, STYLE, UPC, QUANTITY.

Rules:
- One data row per item/size with quantity > 0.
- An item without a size breakdown produces a single row with a blank SIZE.
- color is the customer code printed in the item description:
  ANF#..., ANF No: #..., ANF Code: #..., Label code: ..., or -<code>-.
- STYLE uses "STYLE: X" from the description when present, otherwise it is
  derived from the customer reference (CUS) in the Remarks block.
- S/NO-TP and UPC are only available when the PDF contains a Mat'l Code block.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import fitz
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font
from openpyxl.utils import get_column_letter

HEADERS = ["S/NO- TP", "PI", "So", "OS", "ITEM", "Type", "color", "SIZE", "STYLE", "UPC", "QUANTITY"]

ITEM_RE = re.compile(r"^(?:CTCSI|G)-[A-Z0-9-]+$")
SIZE_RE = re.compile(r"\d{1,3}[SRL](?:=\d{1,3})?\s*-?")
PO_LINE_RE = re.compile(r"^\d+/\d+/$")
NUMBER_RE = re.compile(r"^\d[\d,]*$")


@dataclass
class Detail:
    size: str
    quantity: int
    po_ref: str = ""
    so_ref: str = ""
    material: str = ""

    @property
    def sno_tp(self) -> str:
        return self.so_ref

    @property
    def upc(self) -> str:
        return f"{self.po_ref}{self.material}" if self.po_ref else ""


@dataclass
class Item:
    code: str
    ordered_qty: int
    block: list[str]
    details: list[Detail] = field(default_factory=list)

    @property
    def text(self) -> str:
        return "\n".join(self.block)


@dataclass
class Order:
    po: str
    pi: int | None
    so: int | None
    cus: str
    items: list[Item]


def parse_number(value: str) -> int | None:
    value = value.strip().replace(",", "")
    return int(value) if value.isdigit() else None


def pdf_lines(path: Path) -> list[str]:
    with fitz.open(path) as doc:
        return [line.rstrip() for page in doc for line in page.get_text().splitlines()]


def parse_po(lines: list[str]) -> str:
    for index, line in enumerate(lines):
        if line.strip() == "PURCHASE ORDER":
            for candidate in lines[index + 1 : index + 10]:
                if NUMBER_RE.fullmatch(candidate.strip()):
                    return candidate.strip()
    raise ValueError("未找到 Purchase Order No.")


def remarks_lines(lines: list[str]) -> list[str]:
    starts = [index for index, line in enumerate(lines) if line.strip() == "Remarks:"]
    if not starts:
        return []
    return lines[starts[-1] + 1 :]


def parse_remarks(lines: list[str]) -> tuple[int | None, int | None, str]:
    remarks = remarks_lines(lines)
    text = "\n".join(remarks)
    pi_match = re.search(r"PI#\s*(\d+)", text)
    so_match = re.search(r"SO#\s*(\d+)", text)
    pi = int(pi_match.group(1)) if pi_match else None
    so = int(so_match.group(1)) if so_match else None

    cus = ""
    for line in remarks:
        stripped = line.strip()
        if stripped.startswith("S#") and not stripped.startswith("SO#"):
            cus = stripped[2:].strip()
            break
    if not cus:
        for index, line in enumerate(remarks):
            if "CUS" not in line:
                continue
            tail = line.split("CUS", 1)[1].strip().lstrip(".").strip()
            if tail.upper().startswith("PO#"):
                tail = tail[3:].strip()
            if not tail:
                for following in remarks[index + 1 : index + 4]:
                    candidate = following.strip()
                    if not candidate:
                        continue
                    if candidate.upper().startswith("PO#"):
                        candidate = candidate[3:].strip()
                    tail = candidate
                    break
            cus = tail
            break
    return pi, so, cus


def parse_items(lines: list[str]) -> list[Item]:
    headers = [index for index, line in enumerate(lines) if ITEM_RE.fullmatch(line.strip())]
    items: list[Item] = []
    for position, start in enumerate(headers):
        end = headers[position + 1] if position + 1 < len(headers) else len(lines)
        block = lines[start:end]
        ordered = None
        for line in block[1:]:
            if NUMBER_RE.fullmatch(line.strip()):
                ordered = parse_number(line)
                break
        if ordered is None:
            continue
        item = Item(lines[start].strip(), ordered, block)
        item.details = parse_details(block)
        items.append(item)
    return items


def parse_details(block: list[str]) -> list[Detail]:
    material_groups: list[Detail] = []
    for index, line in enumerate(block):
        if not PO_LINE_RE.fullmatch(line.strip()):
            continue
        following = [block[index + offset].strip() for offset in range(1, 5) if index + offset < len(block)]
        if len(following) != 4:
            continue
        so_ref, material, size, quantity_text = following
        quantity = parse_number(quantity_text)
        if quantity is None:
            continue
        material_groups.append(
            Detail(size.strip(), quantity, po_ref=line.strip(), so_ref=so_ref, material=material)
        )
    if material_groups:
        return material_groups

    details: list[Detail] = []
    for index, line in enumerate(block):
        token = line.strip()
        if not SIZE_RE.fullmatch(token):
            continue
        cursor = index + 1
        if cursor < len(block) and block[cursor].strip() == "-":
            cursor += 1
        quantity = 0
        if cursor < len(block):
            parsed = parse_number(block[cursor])
            if parsed is not None:
                quantity = parsed
        details.append(Detail(token.rstrip("-").strip(), quantity))
    return details


def extract_color(text: str) -> str:
    patterns = [
        r"ANF#\s*([A-Za-z0-9]+)",
        r"ANF No:\s*#?\s*([A-Za-z0-9]+)",
        r"ANF Code:\s*#?\s*([A-Za-z0-9]+)",
        r"Label code:\s*([A-Za-z0-9]+)",
        r"-([A-Z0-9]{8,})-",
    ]
    for pattern in patterns:
        match = re.search(pattern, text)
        if match:
            return match.group(1)
    return ""


def derive_style(text: str, cus: str) -> str:
    explicit = re.search(r"STYLE:\s*([A-Za-z0-9-]+)", text)
    if explicit:
        return explicit.group(1)
    if not cus:
        return ""
    return cus.split("_", 1)[0].rsplit("-", 1)[-1].strip()


def read_order(path: Path) -> Order:
    lines = pdf_lines(path)
    po = parse_po(lines)
    pi, so, cus = parse_remarks(lines)
    return Order(po, pi, so, cus, parse_items(lines))


def rows_for(order: Order) -> list[list[object]]:
    rows: list[list[object]] = []
    for item in order.items:
        color = extract_color(item.text)
        style = derive_style(item.text, order.cus)
        details = [detail for detail in item.details if detail.quantity > 0]
        if details:
            for detail in details:
                rows.append(
                    [
                        detail.sno_tp,
                        order.pi,
                        order.so,
                        int(order.po),
                        item.code,
                        "PL",
                        color,
                        detail.size,
                        style,
                        detail.upc,
                        detail.quantity,
                    ]
                )
            total = sum(detail.quantity for detail in details)
            if total != item.ordered_qty:
                raise ValueError(
                    f"{order.po} {item.code}: 尺码数量合计 {total} != Ordered Qty {item.ordered_qty}"
                )
        else:
            rows.append(
                [
                    "",
                    order.pi,
                    order.so,
                    int(order.po),
                    item.code,
                    "PL",
                    color,
                    "",
                    style,
                    "",
                    item.ordered_qty,
                ]
            )
    return rows


def item_summaries(order: Order) -> list[dict[str, object]]:
    summaries: list[dict[str, object]] = []
    for item in order.items:
        details = [detail for detail in item.details if detail.quantity > 0]
        summaries.append(
            {
                "code": item.code,
                "color": extract_color(item.text),
                "style": derive_style(item.text, order.cus),
                "rows": len(details) if details else 1,
                "quantity": sum(detail.quantity for detail in details) if details else item.ordered_qty,
            }
        )
    return summaries


def write_workbook(order: Order, rows: list[list[object]], destination: Path) -> Path:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = f"PO{order.po}"
    sheet.append(HEADERS)
    for cell in sheet[1]:
        cell.font = Font(bold=True)
        cell.alignment = Alignment(horizontal="center", vertical="center")
    for row in rows:
        sheet.append(row)

    widths = [14, 10, 10, 10, 20, 8, 30, 14, 30, 34, 12]
    for index, width in enumerate(widths, start=1):
        sheet.column_dimensions[get_column_letter(index)].width = width
    sheet.freeze_panes = "A2"

    destination.parent.mkdir(parents=True, exist_ok=True)
    workbook.save(destination)
    return destination


def discover_pdfs(root: Path) -> list[Path]:
    return sorted(root.rglob("*.pdf"))


def convert_pdf(pdf: Path, output_dir: Path) -> dict[str, object]:
    order = read_order(pdf)
    rows = rows_for(order)
    destination = write_workbook(order, rows, Path(output_dir) / f"PO{order.po}.xlsx")
    return {
        "pdf": pdf,
        "po": order.po,
        "pi": order.pi,
        "so": order.so,
        "rows": len(rows),
        "quantity": sum(int(row[10]) for row in rows),
        "destination": destination,
        "items": item_summaries(order),
    }


def expand_targets(targets: list[Path]) -> list[Path]:
    pdfs: list[Path] = []
    seen: set[Path] = set()
    for target in targets:
        candidates = discover_pdfs(target) if target.is_dir() else [target]
        for pdf in candidates:
            if pdf.suffix.lower() != ".pdf":
                continue
            resolved = pdf.resolve()
            if resolved in seen:
                continue
            seen.add(resolved)
            pdfs.append(pdf)
    return pdfs


def convert_targets(
    targets: list[Path],
    output_dir: Path,
    progress: Callable[[str], None] | None = None,
) -> tuple[list[dict[str, object]], list[str]]:
    pdfs = expand_targets([Path(target) for target in targets])
    results: list[dict[str, object]] = []
    errors: list[str] = []
    if not pdfs:
        return results, ["没有找到 PDF 文件。"]
    for pdf in pdfs:
        if progress:
            progress(f"正在处理 {pdf.name} …")
        try:
            result = convert_pdf(pdf, output_dir)
            results.append(result)
            if progress:
                progress(
                    f"完成 PO {result['po']}：{result['rows']} 行 / "
                    f"{int(result['quantity']):,} 件"
                )
        except Exception as exc:  # noqa: BLE001 - report per file and continue
            errors.append(f"{pdf}: {exc}")
            if progress:
                progress(f"失败 {pdf.name}：{exc}")
    return results, errors
