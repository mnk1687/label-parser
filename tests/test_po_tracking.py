"""OCR fallback and row-normalization tests for the purchase-order converter."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from label_parser import po_tracking as pt
from label_parser.po_tracking import Detail, Item, Order


OCR_HEADER = [
    "Purchase Order No. :NVT 12345",
    "Item Code Item Description Type Qty Qty UOM Unit Price Total",
]


class NormalizeOcrLinesTest(unittest.TestCase):
    def normalize(self, lines):
        return pt.normalize_ocr_lines(lines)

    def test_zero_and_letter_o_in_numeric_sizes(self):
        self.assertEqual(
            self.normalize(["000S - 2,690", "OOOR - 3,640", "os - 2,320"]),
            ["000S", "-", "2,690", "000R", "-", "3,640", "0S", "-", "2,320"],
        )

    def test_material_row_is_split_into_cells(self):
        self.assertEqual(
            self.normalize(["5920392654/30/ 5V2508310 5V2508310-S02 Generic 7,362"]),
            ["5920392654/30/", "5V2508310", "5V2508310-S02", "Generic", "7,362"],
        )
        self.assertEqual(
            self.normalize(["5920392654/10/ 5V2508310 5V2508310-S03 XS=ECH"]),
            ["5920392654/10/", "5V2508310", "5V2508310-S03", "XS=ECH"],
        )

    def test_baby_size_row_is_split_and_spaced(self):
        self.assertEqual(
            self.normalize(["3M = 3M=3Meses = 147"]),
            ["3M", "=", "3M=3 Meses", "=", "147"],
        )
        self.assertEqual(
            self.normalize(["NB = UNITALLA = 33"]),
            ["NB", "=", "UNITALLA", "=", "33"],
        )

    def test_eroded_prefix_sizes_are_repaired(self):
        self.assertEqual(
            self.normalize(["8V2611418 S$ 235", "8V2611418 = L 83"]),
            ["8V2611418", "S", "235", "8V2611418", "L", "83"],
        )

    def test_numeric_size_repeats_and_pairs(self):
        self.assertEqual(self.normalize(["24R - 24 80"]), ["24R", "-", "80"])
        self.assertEqual(self.normalize(["34R - 34R 60"]), ["34R", "-", "60"])
        self.assertEqual(self.normalize(["24 180"]), ["24", "180"])

    def test_garbled_alpha_sizes_are_repaired(self):
        self.assertEqual(
            self.normalize(["8V2603271 LTLL - 100", "8V2603272 SS - 732"]),
            ["8V2603271", "L TLL", "100", "8V2603272", "S", "732"],
        )

    def test_style_split_by_ocr_is_repaired(self):
        self.assertEqual(self.normalize(["S TYLE 278260029"]), ["STYLE: 278260029"])

    def test_style_line_is_not_secondary_description(self):
        block = [
            "G-SSW-A-8-FOLD",
            "LABEL CODE 9GW100PPED197 - ROMPER",
            "STYLE: 278260029",
            "NB",
            "=",
            "UNITALLA",
            "=",
            "33",
        ]
        item = Item("G-SSW-A-8-FOLD", 33, block)
        self.assertEqual(pt.display_item_code(item), "G-SSW-A-8-FOLD")

    def test_item_row_is_split_and_description_is_not_an_item(self):
        raw = [
            "CTCSI-SSW-A-4 CTCSI-SSW-A-4 ADULTS 4 INCH CARE AND PL 45,300 45,300 PIECE",
            "CTCSI-23NRW 9GW 23MM Care Label",
        ]
        lines = self.normalize(raw)
        self.assertEqual(lines[0], "CTCSI-SSW-A-4")
        self.assertEqual(lines[1], "45,300")
        self.assertTrue(lines[2].startswith("CTCSI-SSW-A-4 ADULTS 4 INCH"))
        self.assertEqual(lines[3], "CTCSI-23NRW 9GW 23MM Care Label")

    def test_remarks_and_document_total_are_terminators(self):
        lines = self.normalize(
            [
                "Remarks: SOPHIA - PI 198286 SO 180573 Document Total VND 355,168.80",
                "PO# 5920392654",
            ]
        )
        self.assertEqual(lines[0], "Remarks:")
        self.assertEqual(lines[1], "SOPHIA - PI 198286 SO 180573")
        self.assertTrue(lines[2].startswith("Document Total"))
        self.assertEqual(lines[3], "PO# 5920392654")

    def test_normalized_lines_parse_into_order_and_details(self):
        raw = OCR_HEADER + [
            "G-SSW-A-4 G-SSW-A-4 ADULTS 4 INCH CARE PL 100 100 PIECE",
            "Label code: ABRASIVEWASH9GWR2652ED155",
            "000L=000 - 40",
            "2L - 60",
            "Remarks:",
            "PI#123456 SO#654321",
            "Document Total VND 1.00",
        ]
        order = pt.parse_order_lines(self.normalize(raw), engine="ocr")
        self.assertEqual(order.engine, "ocr")
        self.assertEqual(order.po, "12345")
        self.assertEqual((order.pi, order.so), (123456, 654321))
        self.assertEqual(len(order.items), 1)
        self.assertEqual(
            [(detail.size, detail.quantity) for detail in order.items[0].details],
            [("000L=000", 40), ("2L", 60)],
        )
        self.assertEqual(order.items[0].details[0].color, "Label code: ABRASIVEWASH9GWR2652ED155")


class RemarksParsingTest(unittest.TestCase):
    def test_cus_skips_document_total_before_po_number(self):
        lines = [
            "Remarks:",
            "SELENA PI#160998/SO#143783. CUS",
            "Document Total VND 5,247,633.60",
            "PO#5920392654",
        ]
        self.assertEqual(pt.parse_remarks(lines), (160998, 143783, "5920392654"))

    def test_so_number_on_following_line(self):
        lines = [
            "Remarks:",
            "SOPHIA - PI 174919 SO",
            "Document Total VND 1,589,414.40",
            "157547",
        ]
        self.assertEqual(pt.parse_remarks(lines), (174919, 157547, ""))

    def test_cus_with_space_inside_reference(self):
        lines = [
            "Remarks:",
            "PI 174151 SO 156703",
            "QUYNH SAMPLE 5PCS/SIZE/ITEM",
            "623800561 1-6V2603077-S261550121_6020 JOYCE",
        ]
        self.assertEqual(
            pt.parse_remarks(lines),
            (174151, 156703, "6238005611-6V2603077-S261550121_6020 JOYCE"),
        )


class OcrFallbackRoutingTest(unittest.TestCase):
    def valid_ocr_lines(self):
        return OCR_HEADER + [
            "G-SSW-A-4 G-SSW-A-4 ADULTS 4 INCH CARE PL 100 100 PIECE",
            "Label code: CODE12345678",
            "2L - 100",
            "Remarks:",
            "PI#123456 SO#654321",
            "Document Total VND 1.00",
        ]

    def test_text_layer_is_preferred_when_it_parses(self):
        text_lines = [
            "PURCHASE ORDER",
            "12345",
            "G-SSW-A-4",
            "100",
            "Label code: CODE12345678",
            "2L",
            "-",
            "100",
            "Remarks:",
            "PI#123456 SO#654321",
        ]
        with patch.object(pt, "pdf_lines", return_value=text_lines), patch.object(
            pt, "ocr_pdf_lines"
        ) as ocr:
            order = pt.read_order(Path("dummy.pdf"))
        self.assertEqual(order.engine, "text")
        self.assertEqual(order.warnings, [])
        ocr.assert_not_called()

    def test_missing_text_layer_falls_back_to_ocr(self):
        with patch.object(pt, "pdf_lines", return_value=[]), patch.object(
            pt, "ocr_pdf_lines", return_value=self.valid_ocr_lines()
        ):
            order = pt.read_order(Path("dummy.pdf"))
        self.assertEqual(order.engine, "ocr")
        self.assertEqual(order.po, "12345")
        self.assertTrue(any("OCR 兜底" in warning for warning in order.warnings))

    def test_both_engines_failing_reports_both_errors(self):
        with patch.object(pt, "pdf_lines", return_value=[]), patch.object(
            pt, "ocr_pdf_lines", return_value=[]
        ):
            with self.assertRaises(ValueError) as caught:
                pt.read_order(Path("dummy.pdf"))
        message = str(caught.exception)
        self.assertIn("未找到 Purchase Order No.", message)
        self.assertIn("OCR 兜底也失败", message)

    def test_quantity_mismatch_retries_with_ocr(self):
        text_order = Order(
            "12345", 123456, 654321, "", [Item("G-SSW-A-4", 100, ["x"], [Detail("2L", 50)])]
        )
        ocr_order = Order(
            "12345",
            123456,
            654321,
            "",
            [Item("G-SSW-A-4", 100, ["x"], [Detail("2L", 100)])],
            engine="ocr",
        )
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            pt, "read_order", side_effect=[text_order, ocr_order]
        ):
            result = pt.convert_pdf(Path("dummy.pdf"), Path(tmp))
        self.assertEqual(result["engine"], "ocr")
        self.assertEqual(result["quantity"], 100)
        self.assertTrue(any("数量校验失败" in warning for warning in result["warnings"]))


if __name__ == "__main__":
    unittest.main()
