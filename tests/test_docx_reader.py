import tempfile
import unittest
import warnings
import zipfile
from pathlib import Path
from unittest.mock import patch

import docx_reader as reader
from library import LibraryError

NS = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'


class DocxReaderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)

    def make(self, body='', styles=None, raw=None, extra=()):
        path = self.root / 'sample.docx'
        xml = raw if raw is not None else f'<w:document xmlns:w="{NS}"><w:body>{body}</w:body></w:document>'
        with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as archive:
            archive.writestr('word/document.xml', xml)
            if styles is not None:
                archive.writestr('word/styles.xml', f'<w:styles xmlns:w="{NS}">{styles}</w:styles>')
            for name, content in extra:
                archive.writestr(name, content)
        return path

    def test_runs_whitespace_tabs_breaks_empty_paragraphs(self):
        path = self.make('<w:p><w:r><w:t xml:space="preserve">  中文 </w:t></w:r>'
                         '<w:r><w:tab/><w:t>尾</w:t><w:br/><w:cr/><w:t>行</w:t></w:r></w:p><w:p/>')
        self.assertEqual(reader.read_docx(path), [dict(text='  中文 \t尾\n\n行', heading=None), dict(text='', heading=None)])

    def test_heading_ids_and_explicit_outline_override(self):
        path = self.make('<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>卷</w:t></w:r></w:p>'
                         '<w:p><w:pPr><w:pStyle w:val="Heading2"/></w:pPr><w:r><w:t>章</w:t></w:r></w:p>'
                         '<w:p><w:pPr><w:pStyle w:val="Heading1"/><w:outlineLvl w:val="9"/></w:pPr></w:p>')
        self.assertEqual([x['heading'] for x in reader.read_docx(path)], [1, 2, None])

    def test_custom_styles_inherit_outline_and_named_heading(self):
        styles = ('<w:style w:styleId="base"><w:pPr><w:outlineLvl w:val="0"/></w:pPr></w:style>'
                  '<w:style w:styleId="volume"><w:basedOn w:val="base"/></w:style>'
                  '<w:style w:styleId="custom"><w:name w:val="heading 2"/></w:style>'
                  '<w:style w:styleId="chapter"><w:basedOn w:val="custom"/></w:style>')
        body = ''.join(f'<w:p><w:pPr><w:pStyle w:val="{s}"/></w:pPr></w:p>' for s in ('volume', 'chapter'))
        self.assertEqual([x['heading'] for x in reader.read_docx(self.make(body, styles))], [1, 2])

    def test_invalid_style_cycles_duplicates_and_outline_rejected(self):
        cases = ['<w:style w:styleId="a"><w:basedOn w:val="b"/></w:style><w:style w:styleId="b"><w:basedOn w:val="a"/></w:style>',
                 '<w:style w:styleId="a"/><w:style w:styleId="a"/>',
                 '<w:style w:styleId="a"><w:pPr><w:outlineLvl w:val="invalid"/></w:pPr></w:style>']
        for styles in cases:
            with self.subTest(styles=styles), self.assertRaises(LibraryError):
                reader.read_docx(self.make('<w:p/>', styles))

    def test_hyperlink_text_without_loading_external_relationship(self):
        path = self.make('<w:p><w:hyperlink><w:r><w:t>链接文字</w:t></w:r></w:hyperlink></w:p>',
                         extra=[('word/_rels/document.xml.rels', '<not-valid-xml>')])
        self.assertEqual(reader.read_docx(path), [dict(text='链接文字', heading=None)])

    def test_section_headers_are_not_main_body(self):
        path = self.make('<w:p><w:r><w:t>正文</w:t></w:r></w:p><w:sectPr><w:headerReference/></w:sectPr>',
                         extra=[('word/header1.xml', 'not parsed')])
        self.assertEqual(reader.read_docx(path)[0]['text'], '正文')

    def test_unsupported_body_structures_never_drop_text(self):
        cases = ['<w:tbl/>', '<w:sdt><w:p/></w:sdt>', '<w:altChunk/>',
                 '<w:p><w:r><w:drawing/></w:r></w:p>', '<w:p><w:r><w:object/></w:r></w:p>',
                 '<w:p><w:ins><w:r><w:t>修订</w:t></w:r></w:ins></w:p>',
                 '<w:p><w:r><w:delText>旧字</w:delText></w:r></w:p>',
                 '<w:p><w:pPr><w:numPr/></w:pPr><w:r><w:t>自动编号</w:t></w:r></w:p>',
                 '<w:p><w:r>不在文本节点</w:r></w:p>', '<w:p/>段落外的字',
                 '<w:p><w:r><w:fldChar/></w:r></w:p>', '<w:p><w:unknown><w:r><w:t>不可丢</w:t></w:r></w:unknown></w:p>']
        for body in cases:
            with self.subTest(body=body), self.assertRaises(LibraryError):
                reader.read_docx(self.make(body))

    def test_invalid_xml_dtd_entity_utf16_and_missing_body(self):
        cases = ['<bad', '<!DOCTYPE x [<!ENTITY x "bad">]><x/>',
                 '<!ENTITY x "bad"><x/>', '<x/>',
                 f'<w:document xmlns:w="{NS}"><w:body/><w:body/></w:document>',
                 '<x/>'.encode('utf-16')]
        for raw in cases:
            with self.subTest(raw=str(raw)), self.assertRaises(LibraryError):
                reader.read_docx(self.make(raw=raw))

    def test_duplicate_zip_member_rejected(self):
        with warnings.catch_warnings():
            warnings.simplefilter('ignore', UserWarning)
            path = self.make('<w:p/>', extra=[('word/document.xml', 'second')])
        with self.assertRaises(LibraryError):
            reader.read_docx(path)

    def test_not_zip_and_missing_document(self):
        path = self.root / 'bad.docx'
        path.write_bytes(b'not zip')
        with self.assertRaises(LibraryError):
            reader.read_docx(path)
        with zipfile.ZipFile(path, 'w') as archive:
            archive.writestr('other.xml', '<x/>')
        with self.assertRaises(LibraryError):
            reader.read_docx(path)

    def test_zip_size_boundary(self):
        path = self.make('<w:p/>')
        size = path.stat().st_size
        with patch.object(reader, 'MAX_ZIP_BYTES', size):
            self.assertEqual(len(reader.read_docx(path)), 1)
        with patch.object(reader, 'MAX_ZIP_BYTES', size - 1), self.assertRaises(LibraryError):
            reader.read_docx(path)

    def test_expanded_xml_and_member_count_boundaries(self):
        path = self.make('<w:p><w:r><w:t>' + '字' * 2000 + '</w:t></w:r></w:p>')
        with zipfile.ZipFile(path) as archive:
            size = archive.getinfo('word/document.xml').file_size
        with patch.object(reader, 'MAX_XML_BYTES', size), patch.object(reader, 'MAX_EXPANDED_BYTES', size), patch.object(reader, 'MAX_MEMBERS', 1):
            self.assertEqual(reader.read_docx(path)[0]['text'], '字' * 2000)
        for key, limit in [('MAX_XML_BYTES', size - 1), ('MAX_EXPANDED_BYTES', size - 1), ('MAX_MEMBERS', 0)]:
            with self.subTest(key=key), patch.object(reader, key, limit), self.assertRaises(LibraryError):
                reader.read_docx(path)


if __name__ == '__main__':
    unittest.main()
