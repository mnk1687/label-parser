import tempfile,unittest,copy
from pathlib import Path
from unittest.mock import patch
import fitz
from label_parser.workflow import discover,recognize,build_plan,export_plan,explain
from label_parser.core import scan_batch
import test_batch
from test_batch import A,B

class WorkflowTest(unittest.TestCase):
    def setup_batch(self,root,name):
        parent=root/name;parent.mkdir()
        f=test_batch.BatchTest();f.sheet(parent/'ProdSheet_123.pdf')
        f.label(parent/'FB_MAIN.pdf',A,'5208133300829')
        f.label(parent/'FB_CARE.pdf','', '5208133300829')
        return parent

    def test_discovery_isolation_selection_and_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);self.setup_batch(root,'batch-a');self.setup_batch(root,'batch-b')
            jobs,issues=discover([str(root)],lambda _:None,verify_ocr=False)
            self.assertFalse(issues);self.assertEqual(len(jobs),2)
            self.assertFalse(build_plan(jobs))
            for job in jobs:
                recognize(job,lambda _:None)
                self.assertEqual(len(job.result.matches),2)
                job.models_selected={A}
                job.files_selected={p for p in job.sources if 'CARE' in p}
            plan=build_plan(jobs)
            self.assertEqual(len(plan),2)
            self.assertEqual(len({p.name for p in plan}),2)
            self.assertTrue(all(len(p.matches)==1 for p in plan))
            trace=explain(jobs[0],jobs[0].result.matches[-1])
            for text in ['FB_MAIN.pdf','FB_CARE.pdf','5208133300829','ProdSheet_123.pdf','第 1 页第 1 条']:self.assertIn(text,trace)
            paths=export_plan(plan,root/'out',dpi=100,progress=lambda _:None)
            self.assertEqual({p.suffix for p in paths},{'.pdf'})
            self.assertEqual(len(list((root/'out').iterdir())),2)
            for p in paths:
                with fitz.open(p) as doc:self.assertEqual(len(doc),1)
            with self.assertRaises(FileExistsError):export_plan(plan,root/'out',dpi=100)

    def test_color_sheet_without_labels_then_with_main_and_care(self):
        from label_parser.composition import export_compositions, make_compositions, write_excel
        from label_parser.export_verification import verify_excel
        from openpyxl import load_workbook

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sheet = root/'ProdSheet_new.pdf'
            with fitz.open() as doc:
                page = doc.new_page(width=650, height=400)
                for x, header, value in zip(
                    [20, 145, 280, 330, 430, 560],
                    ['Article', 'TXT2', 'Size', 'Color', 'Barcode', 'Quantity'],
                    ['CARELABEL_1-5-', 'FBL015-100-16B-', 'L', 'COFFEE BEAN', '5208133420763', '43']
                ):
                    page.insert_text((x, 50), header, fontsize=9)
                    page.insert_text((x, 80), value, fontsize=9)
                page.insert_text((145, 92), 'COFFEE BEAN-L', fontsize=9)
                page.insert_text((20, 370), 'Items: 1   Total Order TEST: 43', fontsize=9)
                doc.save(sheet)

            def load():
                jobs, issues = discover([root], lambda _:None, verify_ocr=False)
                self.assertFalse(issues)
                job, = jobs
                recognize(job, lambda _:None)
                return job

            job = load()
            row, = job.batch.details
            self.assertEqual((row.txt1, row.model, row.color, row.txt2),
                             ('', 'FBL015-100-16B', 'COFFEE BEAN', 'FBL015-100-16B-COFFEE BEAN-L'))
            excel = write_excel([row], sheet, root/'manifest.xlsx')
            self.assertTrue(verify_excel(job.batch, excel)[1]['footer_matched'])
            book = load_workbook(excel)
            self.assertEqual(book.active['C1'].value, 'Color')
            self.assertEqual(book.active['C2'].value, row.color)
            book.close()
            self.assertTrue(make_compositions(job)[0].missing)
            fixture = test_batch.BatchTest()
            fixture.label(root/'FB_CARE.pdf', '', row.barcode)
            self.assertIn('MAIN', ' '.join(make_compositions(load())[0].missing))
            fixture.label(root/'FB_MAIN.pdf', row.model, row.barcode)
            job = load()
            self.assertFalse(make_compositions(job)[0].missing)
            output = root/'export'
            export_compositions(job, output, {row.barcode}, lambda _:None)
            self.assertTrue((output/row.model/(row.txt2+'.pdf')).is_file())

    def test_ambiguous_prodsheets_not_guessed(self):
        with tempfile.TemporaryDirectory() as tmp:
            parent=self.setup_batch(Path(tmp),'batch')
            (parent/'ProdSheet_second.pdf').write_bytes((parent/'ProdSheet_123.pdf').read_bytes())
            jobs,issues=discover([str(parent)],lambda _:None,verify_ocr=False)
            self.assertFalse(jobs);self.assertEqual(len(issues),1)

    def test_cache_reuse_and_content_invalidation(self):
        with tempfile.TemporaryDirectory() as tmp:
            source=Path(tmp)/'MAIN.pdf';f=test_batch.BatchTest();f.label(source,A,'5208133300829')
            first=scan_batch([str(source)],[A,B],progress=lambda _:None)
            self.assertEqual(first.cached_files,0)
            with patch('label_parser.core._scan_uncached',side_effect=AssertionError('cache miss')):
                again=scan_batch([str(source)],[A,B],progress=lambda _:None)
                self.assertEqual(again.cached_files,1)
            source.unlink();f.label(source,B,'5208133300836')
            changed=scan_batch([str(source)],[A,B],progress=lambda _:None)
            self.assertEqual(changed.cached_files,0);self.assertEqual(changed.matches[0].model,B)

if __name__=='__main__':unittest.main()
