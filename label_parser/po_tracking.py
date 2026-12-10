"""Generate the 11-column tracking Excel directly from NATco purchase-order PDFs.

The PDFs are purchase orders (Crystal Reports), not production label sheets.
Output columns: CUS, S/NO- TP, PI, So, OS, ITEM, Type, color, SIZE, UPC, QUANTITY.

Rules:
- One data row per item/size with quantity > 0.
- An item without a size breakdown produces a single row with a blank SIZE.
- color prefers the LABEL CODE / ANF CODE line (including a "- ROMPER"/"- HAT"
  suffix), falling back to other customer codes such as ANF#, A&F CODE, or an
  embedded -<code>-.
- S/NO-TP and UPC are only available when the PDF contains a Mat'l Code block.
- When the text layer is missing (scanned PDF), yields no item, or fails the
  per-item quantity check, pages are OCR'd at 300 dpi, normalized back into the
  same line-per-cell layout, and parsed again.  Customer-code lines are re-read
  at 600 dpi.  OCR results carry a warning asking the user to verify quantities,
  sizes and colors.
"""
from __future__ import annotations

import os
import re
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import fitz
import pytesseract
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font
from openpyxl.utils import get_column_letter
from PIL import Image

HEADERS = ["CUS", "S/NO- TP", "PI", "So", "OS", "ITEM", "Type", "color", "SIZE", "UPC", "QUANTITY"]

ITEM_RE = re.compile(
    r"^(?:(?:CTCSI|G)-[A-Z0-9-]+|(?:HDPT|AMPT|ABPT)-RFID_[A-Z0-9]+|POLYBAG-STICKER_[A-Z0-9]+)$"
)
SIZE_RE = re.compile(r"\d{1,3}\s*[SRL](?:=\d{1,3})?\s*-?")
PO_LINE_RE = re.compile(r"^\d{7,}/\d{1,3}/?$")
NUMBER_RE = re.compile(r"^\d[\d,]*$")
LABEL_CODE_RE = re.compile(
    r"^(?:A&F\s*(?:#|CODE\s*:)|ANF\s*(?:#|No\s*:|Code\s*[:#]|CODE\b)|LABEL\s*CODE\s*[:#]?)",
    re.I,
)
EMBEDDED_CODE_RE = re.compile(r"-([A-Z0-9]{8,})(?=[/\s-])")
ALPHA_SIZE_PATTERN = r"(?:XXXS|XXS|XS|XL|XXL|S|M|L)(?:=[A-Z]{1,4})?(?:\s+[A-Z]{1,4})?"
ALPHA_SIZE_RE = re.compile(ALPHA_SIZE_PATTERN)
NEW_SIZE_RE = re.compile(r"(?:NB|\d{1,2}M)")
PREFIX_RE = re.compile(r"[A-Z0-9]{6,}")

OCR_DPI = 300
OCR_LABEL_DPI = 600
OCR_PSM = 6
OCR_TIMEOUT = 120
OCR_ALPHA = r"(?:XXXS|XXS|XS|XL|XXL|S|M|L)"
OCR_ALPHA_SIZES = ("XXXS", "XXS", "XXL", "XS", "XL", "S", "M", "L")
OCR_ITEM_START_RE = re.compile(r"^((?:CTCSI|G)-[A-Z0-9-]+)\s+(.+)$")
OCR_PO_ROW_RE = re.compile(r"^(\d{7,}/\d{1,3}/?)\s+(\S+)\s+(\S+)\s+(.+?)\s+([\d,]+)$")
OCR_PO_ROW_NO_QTY_RE = re.compile(r"^(\d{7,}/\d{1,3}/?)\s+(\S+)\s+(\S+)\s+(.+?)$")
OCR_NEW_SIZE_ROW_RE = re.compile(r"^((?:NB|\d{1,2}M))\s*=\s*(.+?)\s*=\s*([\d,]+)$")
OCR_NUM_SIZE_ROW_RE = re.compile(r"^([0-9Oo]{1,3}[SRLsrl](?:=\d{1,3})?)\s*-?\s+([\d,]+)$")
OCR_SPACED_GROUP_QTY_RE = re.compile(r"^([0-9OoQq]{1,3})\s*([SRLsrl])\s*s?\s*-\s*([\d,]+)$")
OCR_NUMERIC_DASH_QTY_RE = re.compile(r"^([0-9OoQqIl]{1,4})\s*-\s*([\d,]+)$")
OCR_NUM_SIZE_DUP_RE = re.compile(
    r"^([0-9Oo]{1,3}[SRLsrl])\s*-\s*(?:\1|[0-9Oo]{1,3}[SRLsrl]?)\s+([\d,]+)$", re.I
)
OCR_NUMBER_PAIR_RE = re.compile(r"^(\d{1,3})\s+([\d,]+)$")
OCR_ALPHA_QTY_ROW_RE = re.compile(
    rf"^({OCR_ALPHA}(?:=[A-Z]{{1,4}})?)[^A-Za-z0-9]*([\d,]+)$", re.I
)
OCR_ALPHA_GARBLED_ROW_RE = re.compile(
    rf"^({OCR_ALPHA})([A-Za-z=_~.$\-]{{0,3}}?)[^A-Za-z0-9]*([\d,]+)$", re.I
)
OCR_STYLE_ROW_RE = re.compile(r"^S\s*TYLE\s*[:#]?\s*([A-Za-z0-9-]+)$", re.I)
OCR_ALPHA_SPACED_ROW_RE = re.compile(rf"^=\s*({OCR_ALPHA})\s+([\d,]+)$")
OCR_PREFIX_SIZE_ROW_RE = re.compile(rf"^([A-Z0-9]{{6,}})\s+({OCR_ALPHA}(?:=[A-Z]{{1,4}})?\s+[\d,]+)$")
OCR_PREFIX_REST_RE = re.compile(r"^([A-Z0-9]{6,})\s+(.+)$")
OCR_PO_NO_RE = re.compile(r"Purchase\s+Order\s+No\.?\s*[:#]?\s*(?:NVT\s*)?(\d[\d,]*)", re.I)
OCR_NOISE_RE = re.compile(
    r"^(?:Item Code\b|PO\s+SO/PRNo|Ordered Open$|Page\s+\d|NATco|SSS\b|VANZEL LABEL|"
    r"PURCHASE FROM|Customer Acct No|Estimated Total Weight|Authorized Signature|"
    r"All Purchase Orders must|Goods not in accordance|We reserve the right|"
    r"Packing slips must|By accepting this order|federal and state government|"
    r"Backorders that are less|In the event of interruption|God, governmental action)",
    re.I,
)


@dataclass
class Detail:
    size: str
    quantity: int
    po_ref: str = ""
    so_ref: str = ""
    material: str = ""
    color: str = ""
    primary: str = ""
    cus: str = ""

    @property
    def sno_tp(self) -> str:
        return self.so_ref or self.primary

    @property
    def upc(self) -> str:
        if not self.po_ref:
            return self.material
        separator = "" if self.po_ref.endswith("/") else "/"
        return f"{self.po_ref}{separator}{self.material}"


@dataclass
class Item:
    code: str
    ordered_qty: int
    block: list[str]
    details: list[Detail] = field(default_factory=list)
    type_code: str = "PL"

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
    engine: str = "text"
    warnings: list[str] = field(default_factory=list)


def parse_number(value: str) -> int | None:
    value = value.strip().replace(",", "")
    return int(value) if value.isdigit() else None


def pdf_lines(path: Path) -> list[str]:
    with fitz.open(path) as doc:
        return [line.rstrip() for page in doc for line in page.get_text().splitlines()]


def tesseract_candidates() -> list[Path]:
    candidates: list[Path] = []
    if sys.platform == "win32":
        for folder in (os.environ.get("PROGRAMFILES"), os.environ.get("PROGRAMFILES(X86)")):
            if folder:
                candidates.append(Path(folder) / "Tesseract-OCR" / "tesseract.exe")
        local = os.environ.get("LOCALAPPDATA")
        if local:
            candidates.append(Path(local) / "Programs" / "Tesseract-OCR" / "tesseract.exe")
    elif sys.platform == "darwin":
        candidates.extend(
            [Path("/opt/homebrew/bin/tesseract"), Path("/usr/local/bin/tesseract")]
        )
    return candidates


def configure_tesseract() -> None:
    """Locate Tesseract for source runs; frozen builds configure it in runtime.py."""
    command = getattr(pytesseract.pytesseract, "tesseract_cmd", "tesseract")
    if command and command != "tesseract":
        return
    found = shutil.which("tesseract")
    if found:
        pytesseract.pytesseract.tesseract_cmd = found
        return
    for candidate in tesseract_candidates():
        if candidate.is_file():
            pytesseract.pytesseract.tesseract_cmd = str(candidate)
            return


def ocr_page_lines(page: fitz.Page, dpi: int) -> list[str]:
    pix = page.get_pixmap(dpi=dpi, colorspace=fitz.csRGB, alpha=False)
    image = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    text = pytesseract.image_to_string(
        image, lang="eng", config=f"--psm {OCR_PSM}", timeout=OCR_TIMEOUT
    )
    return text.splitlines()


def refine_label_codes(path: Path, lines: list[str]) -> list[str]:
    """Re-read customer-code lines at 600 dpi while keeping the 300 dpi table layout."""
    indices = [index for index, line in enumerate(lines) if is_label_code(" ".join(line.split()))]
    if not indices:
        return lines
    try:
        refined: list[str] = []
        with fitz.open(path) as doc:
            for page in doc:
                for raw in ocr_page_lines(page, OCR_LABEL_DPI):
                    value = " ".join(raw.split())
                    if value and is_label_code(value):
                        refined.append(repair_ocr_label_codes(value))
    except Exception:  # noqa: BLE001 - label-code refinement is optional
        return lines
    if len(refined) != len(indices):
        return lines
    result = list(lines)
    for index, value in zip(indices, refined):
        result[index] = value
    return result


def ocr_pdf_lines(path: Path) -> list[str]:
    """OCR a scanned PDF: 300 dpi for table structure, 600 dpi for customer codes."""
    configure_tesseract()
    lines: list[str] = []
    with fitz.open(path) as doc:
        for page in doc:
            lines.extend(ocr_page_lines(page, OCR_DPI))
    return refine_label_codes(path, lines)


def repair_ocr_label_codes(line: str) -> str:
    """Repair common Tesseract glyph confusions in customer label codes.

    Observed in this data: '9OGW'/'9YGWR' insert an O/Y between 9 and G, and
    '9GNRO021' reads a zero as O.  Text-layer values are never passed here.
    """

    def fix(match: re.Match[str]) -> str:
        token = match.group(0)
        token = re.sub(r"(?<=[A-Z])O(?=\d)", "0", token)
        token = re.sub(r"(?<=\d)O(?=\d)", "0", token)
        token = re.sub(r"(?<=\d)[OY](?=G)", "", token)
        token = re.sub(r"0{3,}(?=\d)", "00", token)
        return token

    return re.sub(r"[A-Z0-9]{6,}", fix, line)


def repair_alpha_size(token: str) -> str | None:
    """Map an OCR-eroded alpha size to a known size, keeping a trailing descriptor."""
    value = re.sub(r"[^A-Za-z]", "", token).upper()
    if not value:
        return None
    for size in OCR_ALPHA_SIZES:
        if value == size:
            return size
    for size in OCR_ALPHA_SIZES:
        if value.startswith(size):
            rest = value[len(size) :]
            if len(rest) <= 1:
                return size
            return f"{size} {rest}"
    return None


def repair_alpha_rest(value: str) -> tuple[str, str] | None:
    """Repair one OCR line that should be 'SIZE QTY', e.g. 'LTLL - 100' -> ('L TLL', '100')."""
    match = OCR_ALPHA_SPACED_ROW_RE.match(value)
    if match:
        return match.group(1), match.group(2)
    match = OCR_ALPHA_QTY_ROW_RE.match(value)
    if match:
        return match.group(1).upper(), match.group(2)
    match = OCR_ALPHA_GARBLED_ROW_RE.match(value)
    if match:
        size = repair_alpha_size(match.group(1) + match.group(2))
        if size:
            return size, match.group(3)
    return None


def clean_ocr_size(token: str) -> str:
    """Repair one OCR-eroded size token, e.g. 'iS)' -> 'S', 'Xs' -> 'XS'."""
    value = token.strip()
    if SIZE_RE.fullmatch(value):
        return re.sub(r"\s+", "", value).rstrip("-").strip()
    upper = value.upper()
    if ALPHA_SIZE_RE.fullmatch(upper):
        return upper
    if upper.endswith("S") and upper[:-1] in OCR_ALPHA_SIZES:
        return upper[:-1]
    if (
        ALPHA_SIZE_RE.fullmatch(value)
        or NEW_SIZE_RE.fullmatch(value)
        or PO_LINE_RE.fullmatch(value)
        or value.lower() == "generic"
    ):
        return value
    if len(value) <= 5 and not re.search(r"\d", value) and re.search(r"[^A-Za-z0-9]", value):
        match = re.search(r"(XXXS|XXS|XS|XL|XXL|S|M|L)", value, re.I)
        if match:
            return match.group(1).upper()
    return value


def normalize_ocr_lines(raw: list[str]) -> list[str]:
    """Rebuild the line-per-column layout that parse_details expects.

    Tesseract's --psm 6 keeps table rows intact: an item row, a Mat'l Code row,
    a size row and its quantity can all arrive on one line.  The parser expects
    the same cells one per line, so split and repair those rows first.
    """
    lines: list[str] = []
    for raw_line in raw:
        value = " ".join(raw_line.split())
        if not value or OCR_NOISE_RE.match(value):
            continue

        match = OCR_PO_NO_RE.search(value)
        if match:
            lines.extend(["PURCHASE ORDER", match.group(1).replace(",", "")])
            continue

        if "Remarks:" in value:
            before, _, after = value.partition("Remarks:")
            if before.strip():
                lines.append(before.strip())
            lines.append("Remarks:")
            value = after.strip()
            if not value:
                continue
        if "Document Total" in value:
            before, _, after = value.partition("Document Total")
            if before.strip():
                lines.append(before.strip())
            lines.append("Document Total " + after.strip())
            continue

        match = OCR_STYLE_ROW_RE.match(value)
        if match:
            lines.append(f"STYLE: {match.group(1)}")
            continue

        match = OCR_ITEM_START_RE.match(value)
        if match:
            code, rest = match.groups()
            quantity = re.search(r"\bPL\s+([\d,]+)\s+([\d,]+)\b", rest)
            if quantity or rest.startswith(code + " "):
                lines.append(code)
                if quantity:
                    lines.append(quantity.group(1))
                lines.append(rest)
                continue

        match = OCR_PO_ROW_RE.match(value)
        if match:
            po_ref, so_ref, material, size, quantity = match.groups()
            lines.extend([po_ref, so_ref, material, clean_ocr_size(size), quantity])
            continue
        match = OCR_PO_ROW_NO_QTY_RE.match(value)
        if match:
            po_ref, so_ref, material, size = match.groups()
            lines.extend([po_ref, so_ref, material, clean_ocr_size(size)])
            continue

        match = OCR_NEW_SIZE_ROW_RE.match(value)
        if match:
            size, descriptor, quantity = match.groups()
            descriptor = descriptor.strip().lstrip("~").rstrip("=").strip()
            descriptor = re.sub(r"\b(\d{1,2})\s+M\b", r"\1M", descriptor)
            descriptor = re.sub(r"(?<=\d)(?=[A-Za-z]{2,})", " ", descriptor)
            lines.extend([size, "=", descriptor, "=", quantity])
            continue

        match = OCR_SPACED_GROUP_QTY_RE.match(value)
        if match:
            digits, group, quantity = match.groups()
            digits = re.sub(r"[OoQq]", "0", digits)
            lines.extend([digits + group.upper(), "-", quantity])
            continue

        match = OCR_NUMERIC_DASH_QTY_RE.match(value)
        if match:
            raw, quantity = match.groups()
            if raw.upper() in ("QO", "Q0", "OQ", "0Q"):
                size = "0"
            else:
                size = raw.upper().translate(str.maketrans({"O": "0", "Q": "0", "I": "1", "L": "1"}))
            lines.extend([size, "-", quantity])
            continue

        match = OCR_NUM_SIZE_DUP_RE.match(value)
        if match:
            size, quantity = match.groups()
            size = size.upper()
            if re.search(r"[Oo]", size):
                size = re.sub(r"[Oo]", "0", size)
            lines.extend([size, "-", quantity])
            continue

        match = OCR_NUM_SIZE_ROW_RE.match(value)
        if match:
            size, quantity = match.groups()
            size = size.upper()
            if re.search(r"[Oo]", size):
                size = re.sub(r"[Oo]", "0", size)
            lines.extend([size, "-", quantity])
            continue

        match = OCR_NUMBER_PAIR_RE.match(value)
        if match:
            lines.extend(match.groups())
            continue

        match = OCR_PREFIX_SIZE_ROW_RE.match(value)
        if match:
            lines.extend([match.group(1), match.group(2)])
            continue
        match = OCR_PREFIX_REST_RE.match(value)
        if match and any(ch.isdigit() for ch in match.group(1)) and any(
            ch.isalpha() for ch in match.group(1)
        ):
            prefix, rest = match.groups()
            repaired = repair_alpha_rest(rest)
            if repaired:
                lines.extend([prefix, repaired[0], repaired[1]])
            else:
                lines.extend([prefix, rest])
            continue

        repaired = repair_alpha_rest(value)
        if repaired:
            lines.extend(repaired)
            continue

        lines.append(repair_ocr_label_codes(value))
    return lines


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
    pi_match = (
        re.search(r"\bPI\s*#?\s*(\d{5,})", text, re.I)
        or re.search(r"\bP[lI1|]\s*#?\s*(\d{5,})", text, re.I)
        or re.search(r"Sales\s+Quotations?\s*(\d{5,})", text, re.I)
    )
    so_match = re.search(r"\bSO\s*#?\s*(\d{5,})", text, re.I) or re.search(
        r"Sales\s+Orders?\s*(\d{5,})", text, re.I
    )
    pi = int(pi_match.group(1)) if pi_match else None
    so = int(so_match.group(1)) if so_match else None
    if so is None and pi is not None:
        for line in remarks:
            value = line.strip()
            if re.fullmatch(r"\d{5,}", value):
                so = int(value)
                break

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
                    elif candidate.upper().startswith(
                        ("DOCUMENT TOTAL", "AUTHORIZED SIGNATURE", "INVOICES MUST HAVE")
                    ):
                        continue
                    tail = candidate
                    break
            cus = tail
            break
    if not cus:
        for line in remarks:
            value = re.sub(r"(?<=\d)\s+(?=\d)", "", line.strip())
            match = re.search(
                r"\d{8,}-[A-Z0-9]+-[A-Z0-9]+[-_][A-Za-z0-9]+(?:\s+[A-Za-z]+)?",
                value,
            )
            if match:
                cus = match.group(0)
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
        item.type_code = next(
            (line.strip() for line in block if line.strip() in ("PL", "RFL", "VIS")), "PL"
        )
        if item.code.startswith(RETAIL_ITEM_PREFIXES):
            item.details = parse_retail_details(block)
        else:
            item.details = parse_details(block, ordered)
        items.append(item)
    return items


def is_label_code(line: str) -> bool:
    return bool(LABEL_CODE_RE.match(line.strip()))


def canonical_color(line: str) -> str:
    value = " ".join(line.split())
    value = re.sub(r"\s+:", ":", value)
    value = re.sub(r"([:#])\s+", r"\1 ", value)
    return value.strip()


def choose_color(candidates: list[str]) -> str:
    for line in candidates:
        upper = line.upper()
        if "LABEL CODE" in upper or "ANF CODE" in upper:
            return line
    return candidates[0] if candidates else ""


def is_prefix_line(line: str) -> bool:
    value = line.strip()
    return bool(PREFIX_RE.fullmatch(value)) and any(ch.isdigit() for ch in value) and any(
        ch.isalpha() for ch in value
    )


def parse_alpha_size(lines: list[str], index: int) -> tuple[str, int, int] | None:
    value = clean_ocr_size(lines[index].strip().rstrip("-").strip())
    inline = re.fullmatch(rf"({ALPHA_SIZE_PATTERN})\s+([\d,]+)", value)
    if inline:
        quantity = parse_number(inline.group(2))
        if quantity is not None:
            return inline.group(1), quantity, 1
    if not ALPHA_SIZE_RE.fullmatch(value):
        return None
    cursor = index + 1
    if cursor < len(lines) and lines[cursor].strip() == "-":
        cursor += 1
    if cursor < len(lines):
        quantity = parse_number(lines[cursor])
        if quantity is not None:
            return value, quantity, cursor - index + 1
    return value, 0, 1


def parse_new_size(lines: list[str], index: int) -> tuple[str, int, int] | None:
    value = lines[index].strip()
    if value.endswith("="):
        size = value.rstrip("=").strip()
        if not NEW_SIZE_RE.fullmatch(size):
            return None
        if index + 2 >= len(lines):
            return None
        descriptor = lines[index + 1].strip()
        cursor = index + 2
        if cursor < len(lines) and lines[cursor].strip() == "=":
            cursor += 1
        if cursor >= len(lines):
            return None
        quantity = parse_number(lines[cursor])
        if quantity is None:
            return None
        return f"{size}={descriptor}", quantity, cursor - index + 1

    if not NEW_SIZE_RE.fullmatch(value):
        return None
    if index + 4 >= len(lines):
        return None
    if lines[index + 1].strip() != "=" or lines[index + 3].strip() != "=":
        return None
    descriptor = lines[index + 2].strip()
    quantity = parse_number(lines[index + 4])
    if quantity is None:
        return None
    return f"{value}={descriptor}", quantity, 5


def parse_numeric_quantity(lines: list[str], index: int, size: str) -> tuple[int, int]:
    cursor = index + 1
    if cursor < len(lines):
        inline = re.fullmatch(re.escape(size) + r"\s+([\d,]+)", lines[cursor].strip())
        if inline:
            quantity = parse_number(inline.group(1))
            if quantity is not None:
                return quantity, 1
    if cursor < len(lines) and lines[cursor].strip() == "-":
        if cursor + 1 < len(lines):
            quantity = parse_number(lines[cursor + 1])
            if quantity is not None:
                return quantity, 2
        return 0, 1
    base = re.match(r"\d+", size)
    if cursor < len(lines) and base and lines[cursor].strip() == base.group(0):
        if cursor + 1 < len(lines):
            quantity = parse_number(lines[cursor + 1])
            if quantity is not None:
                return quantity, 2
        return 0, 1
    if cursor < len(lines):
        quantity = parse_number(lines[cursor])
        if quantity is not None:
            return quantity, 1
    return 0, 0


def parse_details(block: list[str], ordered: int | None = None) -> list[Detail]:
    start = None
    for index, line in enumerate(block[1:], start=1):
        value = line.strip()
        if is_label_code(value) or EMBEDDED_CODE_RE.search(value) or PO_LINE_RE.fullmatch(value):
            start = index
            break
    if start is None:
        return []

    lines = block[start:]
    details: list[Detail] = []
    color = ""
    color_candidates: list[str] = []
    has_details = False
    primary = ""
    index = 0
    while index < len(lines):
        value = lines[index].strip()
        if not value:
            index += 1
            continue
        if value.startswith("Document Total") or value == "Remarks:" or value.startswith("Invoices must have"):
            break

        if is_label_code(value):
            code_color = canonical_color(value)
            if has_details:
                color = code_color
                color_candidates = [code_color]
                has_details = False
            else:
                color_candidates.append(code_color)
                color = choose_color(color_candidates)
            index += 1
            continue

        embedded = EMBEDDED_CODE_RE.search(value)
        if embedded and not color:
            color = embedded.group(1)
            index += 1
            continue

        new_size = parse_new_size(lines, index)
        if new_size:
            size, quantity, consumed = new_size
            details.append(Detail(size, quantity, color=color, primary=primary))
            has_details = True
            index += consumed
            continue

        if PO_LINE_RE.fullmatch(value):
            following: list[str] = []
            cursor = index + 1
            while cursor < len(lines) and len(following) < 4:
                candidate = lines[cursor].strip()
                if candidate:
                    if len(following) < 3 and PO_LINE_RE.fullmatch(candidate):
                        break
                    following.append(candidate)
                cursor += 1
            if len(following) == 4:
                so_ref, material, size, quantity_text = following
                # Some POs put the full code in SO/PR No. and the base code in
                # Mat'l Code; UPC must use whichever carries the suffix.
                full_material = material if len(material) >= len(so_ref) else so_ref
                quantity = parse_number(quantity_text)
                if quantity is not None:
                    details.append(
                        Detail(
                            clean_ocr_size(size),
                            quantity,
                            po_ref=value,
                            so_ref=so_ref,
                            material=full_material,
                            color=color,
                            primary=primary,
                        )
                    )
                    has_details = True
                    index = cursor
                    continue
            index += 1
            continue

        if is_prefix_line(value) and index + 1 < len(lines):
            alpha = parse_alpha_size(lines, index + 1)
            if alpha:
                size, quantity, consumed = alpha
                if quantity or size not in ("S", "R", "L"):
                    details.append(Detail(size, quantity, color=color, primary=value))
                    has_details = has_details or bool(quantity)
                index += 1 + consumed
                continue

        alpha = parse_alpha_size(lines, index)
        if alpha:
            size, quantity, consumed = alpha
            if quantity or size not in ("S", "R", "L"):
                details.append(Detail(size, quantity, color=color, primary=primary))
                has_details = has_details or bool(quantity)
            index += consumed
            continue

        if SIZE_RE.fullmatch(value):
            size = re.sub(r"\s+", "", value).rstrip("-").strip()
            quantity, consumed = parse_numeric_quantity(lines, index, size)
            details.append(Detail(size, quantity, color=color, primary=primary))
            has_details = True
            index += 1 + consumed
            continue

        index += 1

    if not details:
        pairs: list[Detail] = []
        cursor = 0
        while cursor < len(lines):
            value = lines[cursor].strip()
            if not value:
                cursor += 1
                continue
            if value.startswith("Document Total") or value == "Remarks:" or value.startswith("Invoices must have"):
                break
            if value == "Page" or re.fullmatch(r"\d+\s+of\s+\d+", value):
                break
            if "PURCHASE ORDER" in value or value.startswith("Total Open Units"):
                break

            combined = re.fullmatch(r"(\d{1,3})\s+(\d[\d,]*)", value)
            if combined:
                quantity = parse_number(combined.group(2))
                if quantity is not None:
                    pairs.append(
                        Detail(combined.group(1), quantity, color=color, primary=primary)
                    )
                    cursor += 1
                    continue

            dashed = re.fullmatch(r"(\d{1,3})\s*-", value)
            if dashed:
                size = dashed.group(1)
                look = cursor + 1
                while look < len(lines) and (not lines[look].strip() or lines[look].strip() == "-"):
                    look += 1
                if look < len(lines):
                    quantity = parse_number(lines[look].strip())
                    if quantity is not None:
                        pairs.append(Detail(size, quantity, color=color, primary=primary))
                        cursor = look + 1
                        continue
                cursor += 1
                continue

            plain = re.fullmatch(r"(\d{1,3})", value)
            if plain:
                size = plain.group(1)
                look = cursor + 1
                if look < len(lines) and lines[look].strip() == "-":
                    look += 1
                if look < len(lines):
                    quantity = parse_number(lines[look].strip())
                    if quantity is not None:
                        pairs.append(Detail(size, quantity, color=color, primary=primary))
                        cursor = look + 1
                        continue
                cursor += 1
                continue

            cursor += 1

        previous_zero: str | None = None
        for detail in pairs:
            if detail.size and set(detail.size) <= {"0"}:
                if previous_zero is not None and detail.size == previous_zero and len(detail.size) > 1:
                    detail.size = detail.size[:-1]
                previous_zero = detail.size
            else:
                previous_zero = None

        if ordered is not None and pairs and all(detail.quantity > 0 for detail in pairs) and sum(
            detail.quantity for detail in pairs
        ) == ordered:
            return pairs
    return details


RETAIL_ITEM_PREFIXES = ("HDPT-", "AMPT-", "ABPT-", "POLYBAG-")
RETAIL_UPC_RE = re.compile(r"^(\d{7}[A-Z0-9]{3,4})(?:\s+(.+))?$")
RETAIL_QTY_RE = re.compile(r"^(\d{7})\s+([\d,]+)$")


def parse_retail_details(block: list[str]) -> list[Detail]:
    """Parse price-ticket / polybag sub-lines: UPC, description, 7-digit code, qty."""
    details: list[Detail] = []
    cursor = 0
    while cursor < len(block):
        value = block[cursor].strip()
        match = RETAIL_UPC_RE.match(value)
        if not match:
            cursor += 1
            continue
        upc = match.group(1)
        description = (match.group(2) or "").strip()
        look = cursor + 1
        while look < len(block) and not block[look].strip():
            look += 1
        if not description and look < len(block) and not RETAIL_QTY_RE.match(block[look].strip()):
            description = block[look].strip()
            look += 1
            while look < len(block) and not block[look].strip():
                look += 1
        numeric = ""
        quantity: int | None = None
        quantity_match = RETAIL_QTY_RE.match(block[look].strip()) if look < len(block) else None
        if quantity_match:
            numeric = quantity_match.group(1)
            quantity = parse_number(quantity_match.group(2))
            cursor = look + 1
        else:
            cus_match = (
                re.fullmatch(r"\d{7}", block[look].strip()) if look < len(block) else None
            )
            if cus_match:
                numeric = cus_match.group(0)
                qty_look = look + 1
                while qty_look < len(block) and not block[qty_look].strip():
                    qty_look += 1
                if qty_look < len(block):
                    qty_match = re.match(r"(\d[\d,]*)\b", block[qty_look].strip())
                    if qty_match:
                        quantity = parse_number(qty_match.group(1))
                        cursor = qty_look + 1
            if quantity is None:
                cursor += 1
                continue
        if quantity is not None:
            if upc.startswith("7000009"):
                # This PO family labels the 7000009... code as S/NO- TP and
                # carries no color/UPC; the 7-digit code is CUS.
                details.append(Detail("", quantity, so_ref=upc, cus=numeric))
            else:
                details.append(
                    Detail(
                        "",
                        quantity,
                        so_ref=numeric,
                        material=upc,
                        color=description,
                        cus=numeric,
                    )
                )
    return details


def secondary_description(block: list[str]) -> str:
    for index, line in enumerate(block):
        if not is_label_code(line.strip()):
            continue
        for cursor in range(index + 1, min(index + 4, len(block))):
            value = block[cursor].strip()
            if not value or is_label_code(value):
                continue
            if value in ("PO", "SO/PR No.", "Mat'l Code", "Size", "Qty"):
                return ""
            if value.upper().startswith("STYLE:") or value.upper().startswith("COO"):
                return ""
            if (
                parse_new_size(block, cursor)
                or parse_alpha_size(block, cursor)
                or is_prefix_line(value)
                or SIZE_RE.fullmatch(value)
                or ALPHA_SIZE_RE.fullmatch(value)
                or PO_LINE_RE.fullmatch(value)
            ):
                return ""
            if len(value) > 10 and " " in value:
                return value
            return ""
    return ""


def display_item_code(item: Item) -> str:
    description = secondary_description(item.block)
    return f"{item.code}\n{description}" if description else item.code


def extract_color(text: str) -> str:
    candidates = [
        canonical_color(line.strip()) for line in text.splitlines() if is_label_code(line.strip())
    ]
    if candidates:
        return choose_color(candidates)
    for line in text.splitlines():
        embedded = EMBEDDED_CODE_RE.search(line.strip())
        if embedded:
            return embedded.group(1)
    return ""


def parse_order_lines(lines: list[str], engine: str = "text") -> Order:
    po = parse_po(lines)
    pi, so, cus = parse_remarks(lines)
    return Order(po, pi, so, cus, parse_items(lines), engine=engine)


def po_from_filename(path: Path) -> str | None:
    matches = re.findall(r"(?<!\d)(\d{5})(?!\d)", path.stem)
    return matches[0] if matches else None


def pi_so_from_filename(path: Path) -> tuple[int | None, int | None]:
    pi_match = re.search(r"\bPI\s*#?\s*(\d{5,})", path.stem, re.I)
    so_match = re.search(r"\bSO\s*#?\s*(\d{5,})", path.stem, re.I)
    return (
        int(pi_match.group(1)) if pi_match else None,
        int(so_match.group(1)) if so_match else None,
    )


def fill_filename_refs(order: Order, path: Path) -> None:
    file_pi, file_so = pi_so_from_filename(path)
    if order.pi is None and file_pi is not None:
        order.pi = file_pi
    if order.so is None and file_so is not None:
        order.so = file_so


def read_order(path: Path, prefer_ocr: bool = False) -> Order:
    text_error: Exception | None = None
    if not prefer_ocr:
        lines = pdf_lines(path)
        try:
            order = parse_order_lines(lines)
        except Exception as exc:  # noqa: BLE001 - any text-layer parse failure falls back to OCR
            text_error = exc
        else:
            if order.items:
                fill_filename_refs(order, path)
                return order
            text_error = ValueError("文字层没有识别到 item")

    try:
        order = parse_order_lines(normalize_ocr_lines(ocr_pdf_lines(path)), engine="ocr")
        if not order.items:
            raise ValueError("OCR 没有识别到 item")
    except Exception as ocr_error:  # noqa: BLE001 - report both failures at once
        if prefer_ocr or text_error is None:
            raise
        raise ValueError(f"{text_error}；OCR 兜底也失败：{ocr_error}") from ocr_error

    fill_filename_refs(order, path)

    file_po = po_from_filename(path)
    if order.engine == "ocr" and file_po and len(order.po) == 5 and file_po != order.po:
        order.warnings.append(f"OCR 单号 {order.po} 与文件名 {file_po} 不一致，已采用文件名。")
        order.po = file_po

    if text_error is None:
        order.warnings.append("已使用 OCR 兜底，请核对数量、尺码和颜色。")
    else:
        order.warnings.append(
            f"文字层解析失败（{text_error}），已改用 OCR 兜底，请核对数量、尺码和颜色。"
        )
    return order


def rows_for(order: Order) -> list[list[object]]:
    rows: list[list[object]] = []
    for item in order.items:
        fallback_color = extract_color(item.text)
        code = display_item_code(item)
        details = [detail for detail in item.details if detail.quantity > 0]
        if details:
            for detail in details:
                rows.append(
                    [
                        detail.cus,
                        detail.sno_tp,
                        order.pi,
                        order.so,
                        int(order.po),
                        code,
                        item.type_code,
                        detail.color or fallback_color,
                        detail.size,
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
                    "",
                    order.pi,
                    order.so,
                    int(order.po),
                    code,
                    item.type_code,
                    fallback_color,
                    "",
                    "",
                    item.ordered_qty,
                ]
            )
    return rows


def item_summaries(order: Order) -> list[dict[str, object]]:
    summaries: list[dict[str, object]] = []
    for item in order.items:
        fallback_color = extract_color(item.text)
        code = display_item_code(item)
        details = [detail for detail in item.details if detail.quantity > 0]
        if not details:
            summaries.append(
                {
                    "code": code,
                    "color": fallback_color,
                    "rows": 1,
                    "quantity": item.ordered_qty,
                }
            )
            continue
        groups: dict[str, list[Detail]] = {}
        for detail in details:
            groups.setdefault(detail.color or fallback_color, []).append(detail)
        for color, group in groups.items():
            summaries.append(
                {
                    "code": code,
                    "color": color,
                    "rows": len(group),
                    "quantity": sum(detail.quantity for detail in group),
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

    widths = [24, 14, 10, 10, 10, 20, 8, 30, 14, 34, 12]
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
    try:
        rows = rows_for(order)
    except ValueError as exc:
        if order.engine == "ocr":
            raise
        try:
            ocr_order = read_order(pdf, prefer_ocr=True)
            ocr_rows = rows_for(ocr_order)
        except Exception:  # noqa: BLE001 - keep the original text-layer error
            raise exc from None
        ocr_order.warnings.append(f"文字层数量校验失败（{exc}），已改用 OCR 兜底，请核对。")
        order, rows = ocr_order, ocr_rows

    destination = write_workbook(order, rows, Path(output_dir) / f"PO{order.po}.xlsx")
    return {
        "pdf": pdf,
        "po": order.po,
        "pi": order.pi,
        "so": order.so,
        "rows": len(rows),
        "quantity": sum(int(row[10]) for row in rows),
        "item_count": len(order.items),
        "engine": order.engine,
        "warnings": list(order.warnings),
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
                ocr = "（OCR 兜底，请核对）" if result.get("engine") == "ocr" else ""
                progress(
                    f"完成 PO {result['po']}：{result['rows']} 行 / "
                    f"{int(result['quantity']):,} 件{ocr}"
                )
        except Exception as exc:  # noqa: BLE001 - report per file and continue
            errors.append(f"{pdf}: {exc}")
            if progress:
                progress(f"失败 {pdf.name}：{exc}")
    return results, errors
