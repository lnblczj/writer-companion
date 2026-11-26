"""Imports explicit exports and clipboard text. Inputs are data, never instructions."""
from __future__ import annotations
import json,re
from pathlib import Path
from library import LibraryError,digest,uid,KINDS,FORMAT

DIGITS={'零':0,'〇':0,'一':1,'二':2,'两':2,'三':3,'四':4,'五':5,'六':6,'七':7,'八':8,'九':9}
UNITS={'十':10,'百':100,'千':1000,'万':10000}
NUMBER=r'[0-9０-９零〇一二两三四五六七八九十百千万]+'
# 章标题行：章号后必须是行尾/空白/分隔符或换行。正文里“第十一章的测试原稿……”这类句子
# 只是以章号开头，不是新章标题，否则会被切成空正文的假章节。
CHAPTER=re.compile(r'^[ \t]*(?:#{1,3}[ \t]*)?第[ \t]*(?P<num>'+NUMBER+r')[ \t]*章(?=$|[ \t:：、.。·\-—－|｜])(?P<title>[^\r\n]*)$',re.M)
REF_NAMES=[('人物已知','knowledge'),('剧情记忆','knowledge'),('伏笔','threads'),('摘要','summary'),('人物','characters'),('角色','characters'),('细纲','outline'),('分卷大纲','outline'),('总纲','world'),('世界观','world'),('写作约定','workflow'),('写作规则','workflow')]
LABELS={'world':'总纲','outline':'分卷细纲','characters':'人物设定','knowledge':'人物已知信息','threads':'伏笔台账','summary':'前文摘要','workflow':'写作约定','other':'其他资料'}

def number(text):
    text=text.strip()
    if text.isdecimal():return int(text)
    if text and all(c in DIGITS for c in text):return int(''.join(str(DIGITS[c]) for c in text))
    total=section=n=0
    for c in text:
        if c in DIGITS:n=DIGITS[c]
        elif c in UNITS:
            u=UNITS[c]
            if u==10000:total+=(section+n)*u;section=n=0
            else:section+=(n or 1)*u;n=0
        else:raise LibraryError('不能识别章号：'+text)
    return total+section+n

def chapter_number(title,fallback=None):
    m=re.search(r'第\s*('+NUMBER+r')\s*章',title)
    if m:return number(m[1])
    if type(fallback)==int and 1<=fallback<=99999:return fallback
    raise LibraryError('无法确定章节序号，请在文件标题写明“第几章”：'+title)

def text_file(path):
    p=Path(path);before=p.stat()
    if before.st_size>10*1024*1024:raise LibraryError('单份正文超过 10 MB：'+p.name)
    raw=p.read_bytes();after=p.stat()
    if (before.st_size,before.st_mtime_ns)!=(after.st_size,after.st_mtime_ns):raise LibraryError('文件正在保存，请稍后重试：'+p.name)
    if raw.startswith((b'\xff\xfe',b'\xfe\xff')):encs=['utf-16']
    else:encs=['utf-8-sig','gb18030']
    for enc in encs:
        try:
            text=raw.decode(enc)
            if '\x00' in text:continue
            return text.replace('\r\n','\n').replace('\r','\n')
        except UnicodeError:pass
    raise LibraryError('文件编码无法识别，请导出为 UTF-8 TXT：'+p.name)

def chapter_title(match):
    return ('第'+match.group('num')+'章'+(match.group('title') or '')).strip().lstrip('#').strip()

def split_chapters(text,filename='粘贴正文',part='第一部分'):
    hits=list(CHAPTER.finditer(text))
    if not hits:raise LibraryError('正文中没有章节标题，请使用“第1章 标题”格式，或在文件名注明章号。')
    out=[]
    for i,h in enumerate(hits):
        end=hits[i+1].start() if i+1<len(hits) else len(text)
        # 标题行属于元数据，不计入正文；标题行之后的正文（含标题行尾随文字）保留。
        content=text[h.end():end].strip('\n')
        # A volume heading at the end of the previous chapter belongs to the next chapter.
        volume=list(re.finditer(r'^\s*(第'+NUMBER+r'(?:卷|部分)[^\n]*)$',text[:h.start()],re.M))
        current=volume[-1].group(1).strip() if volume else part
        content=re.sub(r'\n\s*第'+NUMBER+r'(?:卷|部分)[^\n]*\s*$', '',content)
        out.append(dict(id=uid('source'),kind='chapter',title=chapter_title(h),number=number(h.group('num')),content=content,part=current,source=filename,status='imported'))
    return out

def _docx_chapters(paragraphs,path,allow_unmapped):
    """Use exported heading structure; never infer arbitrary titles from body text."""
    out=[];current=None;body=[];part=path.parent.name;ordinal=0;pending_volume=False
    def finish():
        if current is not None:
            out.append({**current,'content':'\n'.join(body)})
    for paragraph in paragraphs:
        text=paragraph['text'];heading=paragraph['heading']
        if heading==1:
            if pending_volume:raise LibraryError("DOCX 分卷没有章节，请调整导出范围："+path.name)
            finish();current=None;body=[];part=text.strip();pending_volume=True
            if not part:raise LibraryError('DOCX 分卷标题为空：'+path.name)
        elif heading==2:
            finish();body=[];title=text.strip();pending_volume=False
            if not title:raise LibraryError('DOCX 章节标题为空：'+path.name)
            match=CHAPTER.fullmatch(title)
            n=number(match['num']) if match else None
            if n is None and not allow_unmapped:
                raise LibraryError('DOCX 章节缺少章号，请通过导入窗口确认对应章号：'+title)
            current=dict(id=uid('source'),kind='chapter',title=title,number=n,part=part,source=str(path),status='imported')
            if n is None:current['_number_key']=digest(str(path.resolve())+'\n'+str(ordinal)+'\n'+part+'\n'+title)
            ordinal+=1
        elif current is not None:
            body.append(text)
        elif text.strip():
            raise LibraryError('DOCX 章节标题之外存在正文，无法无损分章；请整理二级章节标题，或按“资料”导入：'+path.name)
    finish()
    if pending_volume:raise LibraryError('DOCX 末尾分卷没有章节，请调整导出范围：'+path.name)
    return out

def read_exports(paths, *, kind="auto", allow_unmapped=False):
    if kind not in {"auto","chapter","reference"}:raise LibraryError("导入类型须为自动识别、正文或资料。")
    result=[]
    for p in sorted(map(Path,paths),key=lambda p:str(p)):
        if p.suffix.lower() not in {'.txt','.md','.docx'}:raise LibraryError('请选择 TXT、Markdown 或 DOCX 章节/资料。')
        paragraphs=None
        if p.suffix.lower()=='.docx':
            from docx_reader import read_docx
            paragraphs=read_docx(p)
            text='\n'.join(row['text'] for row in paragraphs)
        else:text=text_file(p)
        stem=p.stem
        ref=next((type_ for key,type_ in REF_NAMES if key in stem),None)
        hits=list(CHAPTER.finditer(text))
        structured=paragraphs is not None and any(row['heading']==2 for row in paragraphs)
        if kind=='auto' and ref and (structured or hits or re.search(r'第\s*'+NUMBER+r'\s*章',stem)):
            raise LibraryError('文件同时包含资料关键词和章节标题，请明确选择“正文”或“资料”后重试：'+p.name)
        if kind=='reference' or (kind=='auto' and ref):
            result.append(dict(id=uid('source'),kind='reference',title=stem,content=text,type=ref or 'other',part=p.parent.name if ref=='outline' else '',through=None,confirmed=False,source=str(p)))
            continue
        if structured:
            result.extend(_docx_chapters(paragraphs,p,allow_unmapped));continue
        if paragraphs is not None and any(row['heading']==1 for row in paragraphs):
            raise LibraryError('DOCX 有分卷标题但没有二级章节标题，请核对文档结构或按“资料”导入：'+p.name)
        if paragraphs is not None and hits and text[:hits[0].start()].strip():
            raise LibraryError('DOCX 首章之前存在正文，无法无损分章；请整理章节标题，或按“资料”导入：'+p.name)
        if paragraphs is not None and hits:
            plain=[]
            for row in paragraphs:
                matched=CHAPTER.fullmatch(row['text'])
                if not matched and CHAPTER.search(row['text']):
                    raise LibraryError('DOCX 章标题须独立成段，请调整文档结构或按“资料”导入：'+p.name)
                plain.append({**row,'heading':2 if matched else None})
            result.extend(_docx_chapters(plain,p,allow_unmapped));continue
        if len(hits)>1 or (hits and hits[0].start()<100):result.extend(split_chapters(text,str(p),p.parent.name))
        else:
            n=chapter_number(stem)
            result.append(dict(id=uid('source'),kind='chapter',title=stem,number=n,part=p.parent.name,content=text,source=str(p),status='imported'))
    if not result:raise LibraryError('没有找到 TXT/Markdown/DOCX 文件。')
    return result

def folder_exports(folder, *, kind="auto", allow_unmapped=False):
    root=Path(folder).resolve()
    if not root.is_dir():raise LibraryError('导出目录不存在。')
    files=[p for p in root.rglob('*') if p.is_file() and p.suffix.lower() in {'.txt','.md','.docx'} and not p.is_symlink() and not p.name.startswith('~$')]
    if len(files)>2000:raise LibraryError('文件超过 2000 份，请选择某一本作品的导出目录。')
    # A folder is user-selected; never follows live application databases or guesses from timestamps.
    return read_exports(files,kind=kind,allow_unmapped=allow_unmapped)

def part_title(d,parts):
    # Empty part explicitly means an unassigned/global reference; preserve it on restore.
    part=d.get('part')
    return parts.get(d.get('partId'),part if isinstance(part,str) else '第一部分')
def explicit_chapter_number(raw):
    """本工具自己保存的章号：只有真正的整数才可用，且必须落在合法范围。"""
    for key in ('number','chapterNumber','order'):
        if key in raw and raw.get(key) is not None:return raw[key]
    return None

def normalize_doc(raw,parts,local=False):
    if not isinstance(raw,dict) or raw.get('kind') not in KINDS:raise LibraryError('备份中有不支持的文稿类型。')
    if not isinstance(raw.get('id'),str) or not raw['id'] or not isinstance(raw.get('title'),str) or not raw['title'].strip() or not isinstance(raw.get('content'),str):raise LibraryError('备份文稿缺少标题或正文。')
    d=dict(raw)
    d['id']=str(raw.get('id') or uid('source'))
    d['part']=part_title(raw,parts)
    if d['kind']=='chapter':
        explicit=explicit_chapter_number(raw)
        if local:
            # 本工具格式以自己保存的章号为准：标题可能是“第十二章是上一章标题的说明”这类说明文字，
            # 重新按标题提取会把明确保存的章号改掉；缺失/非法章号直接报错，不猜测。
            if explicit is None:raise LibraryError(f"备份章节缺少章号：{d['title']}")
            if type(explicit)!=int:raise LibraryError(f"备份章节章号须为整数：{d['title']}")
            if not 1<=explicit<=99999:raise LibraryError(f"备份章节章号超出范围：{explicit}")
            d['number']=explicit
        else:
            # 旧工作台导入没有独立章号字段，按标题提取；显式字段仅作后备。
            d['number']=chapter_number(d['title'],explicit)
    if d['kind']=='reference':
        d['type']=raw.get('type') or raw.get('referenceType') or {'world':'world','outline':'outline','memory':'knowledge','threads':'threads','summaries':'summary','workflow':'workflow'}.get(d['id'],'other')
        # 缺覆盖章号时保持 None，交给资料包组装提示；不替作者假定“整理到第11章”。
        d['through']=raw.get('through',raw.get('throughChapter'))
        d['confirmed']=bool(raw.get('confirmed',False))
    d['target_id']=raw.get('target_id') or raw.get('targetDocId')
    d['source']=raw.get('source','导入备份')
    return d

def backup_batches(raw):
    if not isinstance(raw,dict) or not isinstance(raw.get('docs'),list):raise LibraryError('请选择工作台 JSON 备份或辅助工具备份。')
    fmt=raw.get('format')
    if fmt not in {FORMAT,'writer-companion-v1','novel-workbench-backup-v1','novel-workbench-v1','novel-workbench-v2',None}:raise LibraryError('不支持的备份格式。')
    if len(raw['docs'])>5000:raise LibraryError('文稿数量超过导入上限。')
    local=fmt in {FORMAT,'writer-companion-v1'}
    books=raw.get('books') or ([raw['book']] if raw.get('book') else [d for d in raw['docs'] if d.get('kind')=='book'])
    if not books:books=[dict(id='book-main',title='茧（导入快照）')]
    if not isinstance(books,list) or len(books)>100:raise LibraryError('作品信息格式不正确。')
    ids=[b.get('id') for b in books]
    if len(set(ids))!=len(ids) or any(not isinstance(x,str) for x in ids):raise LibraryError('作品编号重复或无效。')
    copies=raw.get('workingCopies',[])
    if not isinstance(copies,list):raise LibraryError('未保存稿格式不正确。')
    original_docs=[d for d in raw['docs'] if d.get('kind') not in {'part','book'}]
    mapped={d.get('id'):d for d in original_docs}
    if len(mapped)!=len(original_docs) or None in mapped:raise LibraryError('备份中的文稿编号重复或缺失。')
    saved_baselines=[];copy_ids=set()
    for c in copies:
        if not isinstance(c,dict) or not isinstance(c.get('id'),str) or c['id'] in copy_ids:raise LibraryError('未保存稿编号无效或重复。')
        copy_ids.add(c['id'])
        if c['id'] in mapped:
            before=mapped[c['id']]
            if before.get('kind')!=c.get('kind') or before.get('book_id',before.get('bookId','book-main'))!=c.get('book_id',c.get('bookId','book-main')):raise LibraryError('未保存稿不能更换作品或文稿类型。')
        if c.get('id') in mapped:saved_baselines.append(mapped[c['id']])
        mapped[c['id']]=c
    batch=[]
    owner=lambda d:d.get('book_id',d.get('bookId','book-main'))
    for b in books:
        parts={d['id']:d['title'] for d in raw['docs'] if d.get('kind')=='part' and owner(d)==b['id']}
        settings=b.get('settings',{}) if local else dict(genre=b.get('genre',''),pov=b.get('pov',''),style=b.get('writingStyle',''),rules=b.get('writingRules',''))
        if not isinstance(settings,dict):raise LibraryError('作品设置须为对象。')
        docs=[normalize_doc(d,parts,local) for d in mapped.values() if owner(d)==b['id']]
        nums=[d['number'] for d in docs if d['kind']=='chapter']
        if len(set(nums))!=len(nums):raise LibraryError('同一作品中有重复章号。')
        docids={d['id'] for d in docs}
        for d in docs:
            if d.get('target_id') and d['target_id'] not in docids:raise LibraryError('草稿含缺失或跨作品的目标。')
        versions=[]
        for v in raw.get('versions',[]):
            if local:
                try: vd=json.loads(v['data'])
                except (KeyError,TypeError,json.JSONDecodeError) as e:raise LibraryError('历史版本无法解析。') from e
            else:vd=v.get('doc')
            if vd and owner(vd)==b['id'] and vd.get('kind') in KINDS:
                if vd.get('id') not in docids:raise LibraryError('历史版本的文稿已缺失。')
                versions.append(dict(doc=normalize_doc(vd,parts,local),saved_at=v.get('saved_at') or v.get('createdAt','')))
        for saved in saved_baselines:
            if owner(saved)==b['id']:versions.append(dict(doc=normalize_doc(saved,parts,local),saved_at=raw.get('exportedAt','')))
        for v in raw.get('history',[]):
            if owner(v)==b['id'] and v.get('id') in docids:versions.append(dict(doc=normalize_doc(v,parts,local),saved_at=v.get('createdAt') or v.get('updatedAt','')))
        batch.append(dict(id=b['id'],title=b.get('title') or '导入作品',settings=settings,docs=docs,versions=versions))
    recognized={d['id'] for x in batch for d in x['docs']}
    if recognized!=set(mapped):raise LibraryError('备份里有文稿未关联到有效作品。')
    return batch

def memory_proposal(text):
    text=text.strip()
    if text.startswith('```'):
        lines=text.splitlines();text='\n'.join(lines[1:-1]) if len(lines)>=3 and lines[-1].strip()=='```' else text
    try:payload=json.loads(text)
    except json.JSONDecodeError as e:raise LibraryError('记忆更新须使用资料包要求的 JSON 格式；普通文本可以先保留为草稿。') from e
    refs=payload.get('references') if isinstance(payload,dict) else None
    if not isinstance(refs,list) or not refs or len(refs)>30:raise LibraryError('请提供 references 资料列表（1—30 项）。')
    seen=set()
    for r in refs:
        if not isinstance(r,dict) or r.get('type') not in {'characters','knowledge','threads','summary'}:raise LibraryError('资料分类不正确。')
        if not isinstance(r.get('title'),str) or not r['title'].strip() or not isinstance(r.get('content'),str):raise LibraryError('资料缺少标题或文本内容。')
        key=(r['type'],r['title'])
        if key in seen:raise LibraryError('记忆更新含重复资料。')
        seen.add(key)
        if not isinstance(r.get('sources'),list) or any(type(n)!=int or n<1 for n in r['sources']):raise LibraryError('sources 须为来源章号的整数列表。')
    return refs
