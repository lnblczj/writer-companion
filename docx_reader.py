"""Read a deliberately limited, loss-aware subset of DOCX. No external IO."""
from pathlib import Path
import re
import zipfile
import xml.etree.ElementTree as ET

from library import LibraryError

MAX_ZIP_BYTES = 32 * 1024 * 1024
MAX_XML_BYTES = 32 * 1024 * 1024
MAX_EXPANDED_BYTES = 64 * 1024 * 1024
MAX_MEMBERS = 4096
W = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'


def _fail(detail):
    raise LibraryError('DOCX 无法安全导入：' + detail)


def _xml(archive, name):
    info = archive.getinfo(name)
    if info.file_size > MAX_XML_BYTES:
        _fail('XML 内容超过容量上限。')
    with archive.open(info) as stream:
        raw = stream.read(MAX_XML_BYTES + 1)
    if len(raw) > MAX_XML_BYTES:
        _fail('XML 内容超过容量上限。')
    try:
        text = raw.decode('utf-8-sig')
        if '\x00' in text:
            _fail('仅支持 UTF-8 XML。')
        if re.search(r'<!\s*(?:DOCTYPE|ENTITY)\b', text, re.I):
            _fail('不支持 DTD 或实体声明。')
        return ET.fromstring(text)
    except (UnicodeError, ET.ParseError) as exc:
        raise LibraryError('DOCX XML 无效或不是 UTF-8。') from exc


def _outline(properties):
    node = properties.find(W + 'outlineLvl') if properties is not None else None
    if node is None:
        return False, None
    value = node.get(W + 'val')
    if value not in {str(i) for i in range(10)}:
        _fail('标题层级无效。')
    return True, { '0': 1, '1': 2 }.get(value)


def _styles(root):
    styles = {}
    if root is not None:
        if root.tag != W + 'styles':
            _fail('styles.xml 根元素无效。')
        for node in root.findall(W + 'style'):
            key = node.get(W + 'styleId')
            if not key or key in styles:
                _fail('样式编号缺失或重复。')
            styles[key] = node
    cache = {}

    def resolve(key, visiting=()):
        if key in cache:
            return cache[key]
        if key in visiting:
            _fail('样式继承循环。')
        if len(visiting) >= 64:
            _fail('样式继承过深。')
        node = styles.get(key)
        found, result = _outline(node.find(W + 'pPr') if node is not None else None)
        if not found:
            name = node.find(W + 'name') if node is not None else None
            names = [re.sub(r'\s+', '', n) for n in [key, name.get(W + 'val', '') if name is not None else '']]
            result = next((int(n[-1]) for n in names if re.fullmatch(r'heading[12]', n, re.I)), None)
            parent = node.find(W + 'basedOn') if node is not None else None
            if result is None and parent is not None:
                result = resolve(parent.get(W + 'val', ''), visiting + (key,))
        cache[key] = result
        return result

    for key in styles:
        resolve(key)
    return resolve


def _paragraph(node, resolve):
    # Revisions and embedded content require an explicit author decision; never
    # silently flatten them into a seemingly complete manuscript.
    forbidden = {'ins', 'del', 'moveFrom', 'moveTo', 'pPrChange', 'rPrChange',
                 'drawing', 'object', 'pict', 'altChunk', 'tbl', 'numPr'}
    if any(e.tag in {W + n for n in forbidden} for e in node.iter()):
        _fail('正文含表格、对象或修订，请先另存为纯文本段落。')
    properties = node.find(W + 'pPr')
    found, heading = _outline(properties)
    if not found and properties is not None:
        style = properties.find(W + 'pStyle')
        if style is not None:
            heading = resolve(style.get(W + 'val', ''))
    pieces = []

    def children(parent, depth=0):
        if depth > 64:
            _fail('段落结构过深。')
        if parent.text and parent.text.strip():
            _fail('正文包含未识别的文本位置。')
        for child in parent:
            tag = child.tag
            if child.tail and child.tail.strip():
                _fail('正文包含未识别的文本位置。')
            if tag in {W + 'pPr', W + 'rPr'}:
                if any(e.tag == W + 't' for e in child.iter()):
                    _fail('正文属性包含文本内容。')
                continue
            if tag in {W + 'r', W + 'hyperlink'}:
                children(child, depth + 1)
            elif tag == W + 't':
                if len(child):
                    _fail('文本节点结构无效。')
                pieces.append(child.text or '')
            elif tag in {W + 'br', W + 'cr'}:
                pieces.append('\n')
            elif tag == W + 'tab':
                pieces.append('\t')
            elif tag == W + 'noBreakHyphen':
                pieces.append('\u2011')
            elif tag == W + 'softHyphen':
                pieces.append('\u00ad')
            elif tag in {W + 'bookmarkStart', W + 'bookmarkEnd', W + 'proofErr', W + 'lastRenderedPageBreak'} and not len(child):
                continue
            else:
                _fail('正文包含不支持的结构：' + tag.rsplit('}', 1)[-1])
    children(node)
    return {'text': ''.join(pieces), 'heading': heading}


def read_docx(path):
    """Return ordered {text, heading} paragraphs, preserving whitespace/empties."""
    try:
        with Path(path).open('rb') as source:
            source.seek(0, 2)
            if source.tell() > MAX_ZIP_BYTES:
                _fail('压缩文件超过容量上限。')
            source.seek(0)
            with zipfile.ZipFile(source) as archive:
                entries = archive.infolist()
                names = [entry.filename for entry in entries]
                if len(entries) > MAX_MEMBERS or len(names) != len(set(names)):
                    _fail('压缩成员过多或重名。')
                if sum(entry.file_size for entry in entries) > MAX_EXPANDED_BYTES:
                    _fail('解压后内容超过容量上限。')
                if any(entry.flag_bits & 1 for entry in entries):
                    _fail('不支持加密压缩成员。')
                if 'word/document.xml' not in names:
                    _fail('缺少正文 document.xml。')
                document = _xml(archive, 'word/document.xml')
                styles = _xml(archive, 'word/styles.xml') if 'word/styles.xml' in names else None
                if document.tag != W + 'document':
                    _fail('正文根元素无效。')
                bodies = document.findall(W + 'body')
                if len(bodies) != 1 or any(child.tag != W + 'body' for child in document):
                    _fail('正文 body 结构无效。')
                resolve = _styles(styles)
                result = []
                if bodies[0].text and bodies[0].text.strip():
                    _fail('正文段落外包含文本。')
                for child in bodies[0]:
                    if child.tail and child.tail.strip():
                        _fail('正文段落外包含文本。')
                    if child.tag == W + 'p':
                        result.append(_paragraph(child, resolve))
                    elif child.tag != W + 'sectPr':
                        _fail('正文包含不支持的结构：' + child.tag.rsplit('}', 1)[-1])
                return result
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError, ET.ParseError) as exc:
        raise LibraryError('DOCX 压缩内容无效或不受支持。') from exc
