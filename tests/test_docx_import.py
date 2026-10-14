"""Synthetic OOXML matching observed heading1/heading2 export structure."""
import tempfile
import unittest
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

from imports import read_exports, folder_exports
from library import Library, LibraryError

NS = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'


def make_docx(path, paragraphs):
    parts = []
    for heading, text in paragraphs:
        style = f'<w:pPr><w:pStyle w:val="Heading{heading}"/></w:pPr>' if heading else ''
        parts.append(f'<w:p>{style}<w:r><w:t xml:space="preserve">{escape(text)}</w:t></w:r></w:p>')
    xml = f'<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w="{NS}"><w:body>{"".join(parts)}<w:sectPr/></w:body></w:document>'
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('word/document.xml', xml)
        z.writestr('word/styles.xml', f'<w:styles xmlns:w="{NS}"><w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/></w:style><w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/></w:style></w:styles>')
    return path


class DocxImportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_structural_headings_preserve_custom_volumes_and_body(self):
        path = make_docx(self.root/'全书.docx', [(1,'黎明之卷'), (2,'第11章 初遇'), (None,'　　中文 & 原文  '), (None,''), (None,'第90章 这只是正文里的引用'), (1,'暮色之卷'), (2,'第12章 归途'), (None,'后文。')])
        docs = read_exports([path])
        self.assertEqual([d['number'] for d in docs], [11,12])
        self.assertEqual([d['part'] for d in docs], ['黎明之卷','暮色之卷'])
        self.assertEqual(docs[0]['content'], '　　中文 & 原文  \n\n第90章 这只是正文里的引用')
        self.assertNotIn('暮色之卷', docs[0]['content'])
        self.assertEqual(docs[1]['content'], '后文。')

    def test_unknown_numbers_strict_default_and_explicit_mapping_protocol(self):
        path = make_docx(self.root/'全书.docx', [(1,'黎明'),(2,'初遇'),(None,'甲'),(2,'归途'),(None,'乙')])
        with self.assertRaisesRegex(LibraryError,'章号'):
            read_exports([path])
        docs = read_exports([path], allow_unmapped=True)
        self.assertEqual([d['number'] for d in docs], [None,None])
        self.assertEqual(len({d['_number_key'] for d in docs}),2)
        before = [d['_number_key'] for d in docs]
        make_docx(path, [(1,'黎明'),(2,'初遇'),(None,'甲更新'),(2,'归途'),(None,'乙更新')])
        self.assertEqual([d['_number_key'] for d in read_exports([path],allow_unmapped=True)],before)
        make_docx(path, [(1,'黎明'),(2,'新标题'),(None,'甲更新'),(2,'归途'),(None,'乙更新')])
        self.assertNotEqual(read_exports([path],allow_unmapped=True)[0]['_number_key'],before[0])

    def test_mixed_known_unknown_numbers_are_not_inferred(self):
        path = make_docx(self.root/'全书.docx', [(2,'第9章 旧章'),(None,'甲'),(2,'新的一天'),(None,'乙')])
        docs = read_exports([path], allow_unmapped=True)
        self.assertEqual([d['number'] for d in docs],[9,None])
        self.assertNotIn('_number_key',docs[0])

    def test_ambiguous_book_name_requires_kind_and_reference_keeps_all_text(self):
        path = make_docx(self.root/'人物的命运.docx',[(1,'自定义卷'),(2,'初遇'),(None,'正文')])
        with self.assertRaisesRegex(LibraryError,'明确选择'):
            read_exports([path],allow_unmapped=True)
        self.assertEqual(len(read_exports([path],kind='chapter',allow_unmapped=True)),1)
        refs = read_exports([path],kind='reference')
        self.assertEqual(refs[0]['content'],'自定义卷\n初遇\n正文')
        self.assertEqual(refs[0]['type'],'characters')

    def test_prologue_outside_chapters_is_not_silently_discarded(self):
        path = make_docx(self.root/'全书.docx',[(None,'不能丢失的前言'),(2,'第1章 开篇'),(None,'正文')])
        with self.assertRaisesRegex(LibraryError,'章节标题之外'):
            read_exports([path])

    def test_plain_docx_prologue_is_not_discarded(self):
        path = make_docx(self.root/'全书.docx',[(None,'前言不可丢'),(None,'第1章 开篇'),(None,'正文')])
        with self.assertRaises(LibraryError):
            read_exports([path])

    def test_empty_volume_is_not_discarded(self):
        path = make_docx(self.root/'全书.docx',[(1,'空卷'),(1,'实卷'),(2,'第1章 开篇'),(None,'正文')])
        with self.assertRaises(LibraryError):
            read_exports([path])

    def test_plain_docx_volume_like_body_is_preserved(self):
        path = make_docx(self.root/'全书.docx',[(None,'第1章 开篇'),(None,'甲正文'),(None,'第二卷 这个短语属于正文结尾'),(None,'第2章 续篇'),(None,'乙正文')])
        docs = read_exports([path])
        self.assertEqual(docs[0]['content'],'甲正文\n第二卷 这个短语属于正文结尾')
        self.assertEqual(docs[1]['part'],self.root.name)

    def test_empty_chapter_heading_is_rejected(self):
        path = make_docx(self.root/'全书.docx',[(2,''),(None,'正文')])
        with self.assertRaises(LibraryError):
            read_exports([path],allow_unmapped=True)

    def test_volume_without_chapter_is_not_guessed(self):
        path = make_docx(self.root/'全书.docx',[(1,'第1章 实为一级标题'),(None,'正文')])
        with self.assertRaises(LibraryError):
            read_exports([path])

    def test_folder_supports_docx_and_ignores_word_owner_file(self):
        make_docx(self.root/'全书.docx',[(2,'第1章 开篇'),(None,'正文')])
        (self.root/'~$全书.docx').write_bytes(b'not a zip')
        self.assertEqual(len(folder_exports(self.root)),1)

    def test_numbered_plain_docx_still_supported(self):
        path=make_docx(self.root/'全书.docx',[(None,'第1章 开篇'),(None,'正文')])
        self.assertEqual(read_exports([path])[0]['content'],'正文')

    def test_duplicate_numbers_fail_before_database_changes(self):
        path=make_docx(self.root/'全书.docx',[(2,'第1章 甲'),(None,'甲'),(2,'第1章 乙'),(None,'乙')])
        lib=Library(self.root/'test.sqlite3')
        try:
            book=lib.create_book('测试')['id']
            with self.assertRaises(LibraryError):
                lib.preview_sync(book,read_exports([path]))
            self.assertFalse(lib.docs(book))
        finally:
            lib.close()


if __name__ == '__main__':
    unittest.main()
