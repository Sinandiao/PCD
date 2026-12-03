"""验证全文转换功能。

使用临时文件测试 XML 表格及 PDF 转换相关行为，不操作项目数据库。"""
import sys
import tempfile
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts' / 'fulltext'))
from convert_xml_to_md import convert
from convert_fulltext_to_md import convert_pdf

class ConversionTest(unittest.TestCase):
    def test_article_and_book(self):
        examples = [
            ('<article><front><article-meta><title-group><article-title>Article title</article-title></title-group></article-meta></front><body><sec><title>Methods</title><p>Content paragraph here.</p></sec></body></article>', 'Article title'),
            ('<book-part-wrapper><book-part><book-part-meta><title-group><title>Book title</title></title-group></book-part-meta><body><sec><title>Section</title><p>Chapter paragraph here.</p></sec></body></book-part></book-part-wrapper>', 'Book title')]
        with tempfile.TemporaryDirectory() as d:
            source = Path(d)/'source.xml'; target = Path(d)/'target.md'
            for xml, title in examples:
                source.write_text(xml); convert(source,target); result=target.read_text()
                self.assertIn('# '+title,result); self.assertIn('paragraph here',result); self.assertNotIn('<details>',result)
            convert(source,target,include_xml=True); self.assertIn('<details>',target.read_text())
    def test_merged_cells(self):
        xml = """<article><front><article-meta><title-group><article-title>Table test</article-title></title-group></article-meta></front><body><table-wrap><label>Table 1</label><table><thead><tr><th rowspan="2">Group</th><th colspan="2">Measure</th></tr><tr><th>Before</th><th>After</th></tr></thead><tbody><tr><td rowspan="2">A</td><td>1</td><td>2</td></tr><tr><td>3</td><td>4</td></tr></tbody></table><table-wrap-foot><p>Table note.</p></table-wrap-foot></table-wrap></body></article>"""
        with tempfile.TemporaryDirectory() as d:
            source=Path(d)/'in.xml'; target=Path(d)/'out.md'; source.write_text(xml)
            convert(source,target); text=target.read_text()
            self.assertIn('| Group | Measure | Measure |', text)
            self.assertIn('| Group | Before | After |', text)
            self.assertIn('| A | 1 | 2 |', text)
            self.assertIn('| A | 3 | 4 |', text)
            self.assertIn('Table note.', text)
            self.assertNotIn('```xml', text)

    def test_image_table_reports_limitation(self):
        xml = '<article xmlns:xlink="http://www.w3.org/1999/xlink"><body><table-wrap><label>Table 1</label><graphic xlink:href="table.jpg"/><table-wrap-foot><p>A note.</p></table-wrap-foot></table-wrap><p>Text</p></body></article>'
        with tempfile.TemporaryDirectory() as d:
            source=Path(d)/'in.xml'; target=Path(d)/'out.md'; source.write_text(xml)
            convert(source,target); text=target.read_text()
            self.assertIn('Table content is an image',text)
            self.assertIn('table.jpg',text)
            self.assertIn('A note.',text)
            self.assertNotIn('```xml',text)

    def test_recovered_table_persists_on_regeneration(self):
        root=Path(__file__).resolve().parents[1]
        source=root/'data/fulltext/pmc_xml/PMC8565470.xml'
        sidecar=root/'data/processed/table_ocr/PMC8565470/BIO058812TB1.md'
        if not source.is_file() or not sidecar.is_file(): self.skipTest('Recovered table fixture unavailable')
        with tempfile.TemporaryDirectory() as d:
            result=Path(d)/'out.md';convert(source,result);text=result.read_text()
            self.assertIn('| Protein ID | Gene | LFQ control |',text)
            self.assertIn('biolopen-10-058812-i1.jpg',text)
            self.assertIn('Tesseract',text)

    def test_pdf_extraction(self):
        pdf = Path(__file__).resolve().parents[1]/'data/fulltext/other_oa/10435369.pdf'
        if not pdf.exists(): self.skipTest('Sample PDF unavailable')
        with tempfile.TemporaryDirectory() as d:
            target=Path(d)/'article.md'; convert_pdf(pdf,target)
            self.assertIn('Primary Ciliary Dyskinesia',target.read_text())

if __name__ == '__main__': unittest.main()
