"""Local author-owned library. Never opens or writes Yuewen's databases."""
from __future__ import annotations
import json, sqlite3, uuid, hashlib, os, tempfile
from pathlib import Path
from datetime import datetime, timezone

FORMAT='writer-companion-v2'
JSON_MAX_BYTES=128*1024*1024
KINDS={'chapter','reference','draft'}
REF_TYPES={'world','outline','characters','knowledge','threads','summary','workflow','other'}

class LibraryError(ValueError): pass
class Conflict(LibraryError): pass

def now(): return datetime.now(timezone.utc).isoformat()
def uid(prefix): return prefix+'-'+uuid.uuid4().hex
def digest(text): return hashlib.sha256(text.encode('utf-8')).hexdigest()
def read_json(p):
    path=Path(p)
    if path.stat().st_size>JSON_MAX_BYTES: raise LibraryError('JSON 备份超过容量上限（'+str(JSON_MAX_BYTES)+' 字节）。')
    # Recheck actual bytes: the file may grow after stat(). Never read it unbounded.
    with path.open('rb') as f: raw=f.read(JSON_MAX_BYTES+1)
    if len(raw)>JSON_MAX_BYTES: raise LibraryError('JSON 备份超过容量上限（'+str(JSON_MAX_BYTES)+' 字节）。')
    try: return json.loads(raw.decode('utf-8-sig'))
    except (UnicodeError,json.JSONDecodeError) as e: raise LibraryError('JSON 备份无法解析。') from e

def atomic_json(path,value):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    fd,tmp=tempfile.mkstemp(prefix=path.name+'.',suffix='.tmp',dir=path.parent)
    try:
        with os.fdopen(fd,'wb') as f:
            size=0
            encoder=json.JSONEncoder(ensure_ascii=False,indent=2)
            for chunk in encoder.iterencode(value):
                data=chunk.encode('utf-8');size+=len(data)
                # Reserve the final newline so every successful output can be read.
                if size+1>JSON_MAX_BYTES: raise LibraryError('JSON 备份超过容量上限（'+str(JSON_MAX_BYTES)+' 字节），原备份未替换。')
                f.write(data)
            if size+1>JSON_MAX_BYTES: raise LibraryError('JSON 备份超过容量上限，原备份未替换。')
            f.write(b'\n');f.flush();os.fsync(f.fileno())
        os.replace(tmp,path)
    finally:
        if Path(tmp).exists(): Path(tmp).unlink()

from writing_state import WritingStateMixin

class Library(WritingStateMixin):
    def __init__(self,path):
        self.path=Path(path);self.path.parent.mkdir(parents=True,exist_ok=True)
        self.db=sqlite3.connect(self.path,timeout=10)
        self.db.row_factory=sqlite3.Row
        self.db.execute('PRAGMA foreign_keys=ON')
        self.db.executescript('''
        CREATE TABLE IF NOT EXISTS books(id TEXT PRIMARY KEY,title TEXT NOT NULL,settings TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS docs(id TEXT PRIMARY KEY,book_id TEXT NOT NULL REFERENCES books(id),kind TEXT NOT NULL,data TEXT NOT NULL,revision INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS versions(id INTEGER PRIMARY KEY AUTOINCREMENT,doc_id TEXT NOT NULL,book_id TEXT NOT NULL,data TEXT NOT NULL,saved_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS imports(fingerprint TEXT PRIMARY KEY,book_ids TEXT NOT NULL,original TEXT NOT NULL,imported_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
        ''')
        self._init_writing_state()
    def close(self): self.db.close()
    def books(self):
        return [dict(id=r['id'],title=r['title'],settings=json.loads(r['settings'])) for r in self.db.execute('SELECT * FROM books ORDER BY rowid')]
    def book(self,book_id):
        r=self.db.execute('SELECT * FROM books WHERE id=?',(book_id,)).fetchone()
        if not r: raise LibraryError('作品不存在。')
        return dict(id=r['id'],title=r['title'],settings=json.loads(r['settings']))
    def create_book(self,title,settings=None):
        title=title.strip()
        if not title: raise LibraryError('请输入作品名称。')
        b=dict(id=uid('book'),title=title,settings=settings or {})
        with self.db: self.db.execute('INSERT INTO books VALUES(?,?,?)',(b['id'],title,json.dumps(b['settings'],ensure_ascii=False)))
        return b
    def settings(self,book_id,patch):
        b=self.book(book_id);b['settings'].update(patch)
        with self.db: self.db.execute('UPDATE books SET settings=? WHERE id=?',(json.dumps(b['settings'],ensure_ascii=False),book_id))
    def docs(self,book_id,kind=None):
        sql='SELECT data FROM docs WHERE book_id=?';args=[book_id]
        if kind: sql+=' AND kind=?';args.append(kind)
        out=[json.loads(r[0]) for r in self.db.execute(sql,args)]
        return sorted(out,key=lambda d:(d.get('number',999999),d.get('order',0),d['title']))
    def doc(self,doc_id,book_id=None):
        r=self.db.execute('SELECT data FROM docs WHERE id=?',(doc_id,)).fetchone()
        if not r: raise LibraryError('文稿不存在。')
        d=json.loads(r[0])
        if book_id and d['book_id']!=book_id: raise LibraryError('不能读取其他作品的文稿。')
        return d
    def _validate(self,d):
        if d.get('kind') not in KINDS: raise LibraryError('文稿类型不正确。')
        if not isinstance(d.get('title'),str) or not d['title'].strip(): raise LibraryError('文稿标题不能为空。')
        if not isinstance(d.get('content'),str): raise LibraryError('文稿正文须为文本。')
        self.book(d['book_id'])
        if d['kind']=='chapter':
            n=d.get('number')
            if type(n)!=int or not 1<=n<=99999: raise LibraryError('章节号须为 1—99999 的整数。')
            for x in self.docs(d['book_id'],'chapter'):
                if x['id']!=d['id'] and x['number']==n: raise LibraryError(f'第{n}章已经存在，请从同步预览更新该章。')
        if d['kind']=='reference' and d.get('type','other') not in REF_TYPES: raise LibraryError('资料分类不正确。')
        if d.get('target_id'):
            target=self.doc(d['target_id'],d['book_id'])
            if target['kind'] not in {'chapter','reference'}: raise LibraryError('草稿目标不正确。')
    def _write(self,d,expected=None):
        d=dict(d);d.setdefault('id',uid('doc'));d.setdefault('revision',-1);self._validate(d)
        row=self.db.execute('SELECT data,revision FROM docs WHERE id=?',(d['id'],)).fetchone()
        if row:
            old=json.loads(row['data'])
            if old['book_id']!=d['book_id'] or old['kind']!=d['kind']: raise LibraryError('文稿不能更换作品或类型。')
            rev=d.get('revision') if expected is None else expected
            if rev!=row['revision']: raise Conflict('这份资料已更新，请重新打开后再保存。')
            self.db.execute('INSERT INTO versions(doc_id,book_id,data,saved_at) VALUES(?,?,?,?)',(d['id'],d['book_id'],row['data'],now()))
            d['revision']=row['revision']+1
        else:
            if expected not in (None,-1): raise Conflict('文稿已不存在，请重新载入。')
            d['revision']=0
        d['updated_at']=now()
        self.db.execute('INSERT INTO docs VALUES(?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET data=excluded.data,revision=excluded.revision',(d['id'],d['book_id'],d['kind'],json.dumps(d,ensure_ascii=False),d['revision']))
        return d
    def _revision_guard(self,doc_id,book_id,expected):
        """只核对版本，不写任何内容；用于整批同步预览的过期检查。"""
        row=self.db.execute('SELECT data,revision FROM docs WHERE id=?',(doc_id,)).fetchone()
        if not row:
            if expected not in (None,-1):raise Conflict('文稿已不存在，请重新载入。')
            return
        old=json.loads(row['data'])
        if old['book_id']!=book_id:raise LibraryError('同步预览的作品不匹配。')
        rev=row['revision'] if expected is None else expected
        if rev!=row['revision']:raise Conflict('预览后这份文稿已被改动，请重新预览后再同步。')
    def _archive_object(self,value):
        """把档案内容还原成逻辑对象。支持的原始导入备份是JSON对象，因此解码后必须是 dict；
        解析失败、或解出 null/列表/字符串/数字/布尔等非对象，一律报错交调用方整批回滚。"""
        if isinstance(value,dict):return value
        if isinstance(value,str):
            try:obj=json.loads(value)
            except ValueError as e:raise LibraryError('导入档案的原始内容不是有效JSON。') from e
            if not isinstance(obj,dict):raise LibraryError('导入档案的原始内容不是JSON对象。')
            return obj
        raise LibraryError('导入档案的原始内容格式不正确。')
    def _archive_id(self,value):
        return digest(json.dumps(self._archive_object(value),ensure_ascii=False,sort_keys=True))
    def _archive_text(self,value):
        return json.dumps(self._archive_object(value),ensure_ascii=False,sort_keys=True)
    def _archive_rows(self,fingerprint):
        return [dict(r) for r in self.db.execute('SELECT book_ids,original FROM imports WHERE fingerprint=?',(fingerprint,))]
    def _book_links(self,row,fingerprint):
        """解析一行既有档案的作品关联；损坏或指向不存在的作品都算冲突。"""
        end='导入档案 fingerprint='+fingerprint
        try:ids=json.loads(row.get('book_ids') or '[]')
        except (TypeError,ValueError):return None,end+'的作品关联损坏，请先核对备份。'
        if not isinstance(ids,list) or any(not isinstance(b,str) for b in ids):return None,end+'的作品关联格式不正确。'
        if not ids:return None,end+'的作品关联为空，无法确认是同一档案。'
        for b in ids:
            if not self.db.execute('SELECT 1 FROM books WHERE id=?',(b,)).fetchone():
                return None,end+'关联的作品已不存在，无法确认是同一档案。'
        return ids,None
    def _links(self,value):
        """备份自带档案的作品关联：必须是非空的字符串列表。

        空关联会让重试返回 ([],False) 这种“成功但没有作品”的结果，并在窗口导入回调里变成
        IndexError，所以缺字段、空字符串、[]、null 一律按损坏备份拒绝。
        """
        try:ids=json.loads(value or '[]')
        except (TypeError,ValueError) as e:
            raise LibraryError('备份中的原始导入档案作品关联损坏。') from e
        if not isinstance(ids,list) or any(not isinstance(b,str) for b in ids):
            raise LibraryError('备份中的原始导入档案作品关联格式不正确。')
        if not ids:raise LibraryError('备份中的原始导入档案作品关联为空，无法映射到作品。')
        return ids
    def _prior_archive(self,fingerprint,original):
        """目标库已有同指纹档案时的一致性规则：逻辑原文相同且关联非空有效才幂等，否则拒绝且不写任何表。"""
        rows=self._archive_rows(fingerprint)
        if not rows:return None
        want=self._archive_id(original);linked=None
        for row in rows:
            if self._archive_id(row['original'])!=want:
                raise LibraryError('导入档案 fingerprint='+fingerprint+'与本地已保存档案的原始内容矛盾，已拒绝导入。')
            ids,error=self._book_links(row,fingerprint)
            if error:raise LibraryError(error)
            if linked is None:linked=ids
        return linked
    def _check_archives(self,original):
        """本份备份自带的原始导入档案：先全部核对再写入，冲突整批拒绝。

        规则：同一 fingerprint 重复出现时，逻辑原文与作品关联都必须一致（完全一致可去重）；
        矛盾即 LibraryError。作品关联解析成旧作品编号列表，写入时再映射到新作品。
        """
        if not isinstance(original,dict):return []
        rows=original.get('imports') or []
        if not isinstance(rows,list):raise LibraryError('备份中的原始导入档案格式不正确。')
        seen={};checked=[];prior_cache={}
        for row in rows:
            if not isinstance(row,dict) or not isinstance(row.get('fingerprint'),str) or not row['fingerprint']:
                raise LibraryError('备份中的原始导入档案无效。')
            fp=row['fingerprint']
            # 逻辑原文与作品关联都先校验，坏JSON、非对象与空关联都在写入前报错。
            obj=self._archive_object(row.get('original'))
            linked=self._links(row.get('book_ids'))
            key=(digest(json.dumps(obj,ensure_ascii=False,sort_keys=True)),tuple(sorted(linked)))
            if fp in seen:
                if seen[fp]==key:continue
                raise LibraryError('备份中含 fingerprint='+fp+' 的矛盾重复档案，已拒绝恢复。')
            seen[fp]=key
            prior_cache[fp]=self._prior_archive(fp,row.get('original'))
            checked.append(dict(fingerprint=fp,book_ids=linked,original=row.get('original'),imported_at=row.get('imported_at') or now()))
        return checked,prior_cache
    def save(self,d,expected=None):
        with self.db: return self._write(d,expected)
    def versions(self,doc_id):
        return [dict(id=r['id'],doc=json.loads(r['data']),saved_at=r['saved_at']) for r in self.db.execute('SELECT * FROM versions WHERE doc_id=? ORDER BY id DESC',(doc_id,))]
    def backup(self,path):
        # Save the logical library, including histories and original imported archives.
        # 档案按规范文本写出：同一逻辑原文每轮备份字节一致，恢复时 json.loads 一次即等于原件。
        with self.db:
            self.db.execute('BEGIN')
            payload=dict(format=FORMAT,exportedAt=now(),books=self.books(),docs=[json.loads(r[0]) for r in self.db.execute('SELECT data FROM docs')],versions=[dict(r) for r in self.db.execute('SELECT * FROM versions')],imports=[dict(r,original=self._archive_text(r['original'])) for r in self.db.execute('SELECT * FROM imports')])
            payload['writing_state']=self.writing_export()
        atomic_json(path,payload)
        return payload
    def import_batches(self,batches,original,fingerprint):
        prior=self._prior_archive(fingerprint,original)
        if prior is not None: return prior,False
        # See this snapshot's own archives before writing anything; contradictions reject the whole batch.
        archives,prior_cache=self._check_archives(original)
        # Validate everything before committing; retries of exactly the same snapshot are idempotent.
        ids=[];idmap={};book_idmap={}
        with self.db:
            for batch in batches:
                b_id=uid('book');ids.append(b_id)
                if batch.get('id'):
                    if batch['id'] in book_idmap:raise LibraryError('备份中的作品编号重复。')
                    book_idmap[batch['id']]=b_id
                restored_settings=dict(batch.get('settings',{}))
                if restored_settings.get('client_binding'):restored_settings['client_binding_needs_confirmation']=True
                self.db.execute('INSERT INTO books VALUES(?,?,?)',(b_id,batch['title'],json.dumps(restored_settings,ensure_ascii=False)))
                fresh={d['id']:uid('doc') for d in batch['docs']}
                if len(fresh)!=len(batch['docs']) or set(fresh)&set(idmap):raise LibraryError('备份中的文稿编号重复。')
                idmap.update(fresh)
                book_ids=set(fresh)
                # Targets must exist before drafts. References and chapters preserve their own type.
                for raw in sorted(batch['docs'],key=lambda d:d['kind']=='draft'):
                    d={**raw,'id':fresh[raw['id']],'book_id':b_id,'revision':-1}
                    if raw.get('target_id'):
                        if raw['target_id'] not in book_ids: raise LibraryError('备份的草稿目标缺失或跨作品。')
                        d['target_id']=fresh[raw['target_id']]
                    # 当前来源与历史来源同样严格：同一本书内必须存在，缺失或跨作品一律拒绝整批。
                    sources=raw.get('sources') or []
                    if not isinstance(sources,list) or any(x.get('id') not in book_ids for x in sources):
                        raise LibraryError('备份中资料的正文来源缺失或跨作品，已拒绝恢复。')
                    d['sources']=[{**x,'id':fresh[x['id']]} for x in sources]
                    if d['kind']=='draft':
                        hashes=raw.get('source_hashes') or {}
                        if not isinstance(hashes,dict) or any(k not in book_ids for k in hashes):
                            raise LibraryError('备份中草稿的来源正文缺失或跨作品，已拒绝恢复。')
                        d['source_hashes']={fresh[k]:v for k,v in hashes.items()}
                    self._write(d,-1)
                for v in batch.get('versions',[]):
                    doc=v['doc'];mapped=fresh.get(doc['id'])
                    if not mapped: raise LibraryError('历史版本缺少对应的文稿。')
                    copy={**doc,'id':mapped,'book_id':b_id}
                    # Histories share the restored book's IDs, just like current documents.
                    if doc.get('target_id'):
                        if doc['target_id'] not in book_ids: raise LibraryError('历史版本的草稿目标缺失或跨作品。')
                        copy['target_id']=fresh[doc['target_id']]
                    sources=doc.get('sources') or [];hashes=doc.get('source_hashes') or {}
                    if any(x.get('id') not in book_ids for x in sources) or any(k not in book_ids for k in hashes):
                        raise LibraryError('历史版本的正文来源缺失或跨作品。')
                    if 'sources' in doc:copy['sources']=[{**x,'id':fresh[x['id']]} for x in sources]
                    if 'source_hashes' in doc:copy['source_hashes']={fresh[k]:v for k,v in hashes.items()}
                    self.db.execute('INSERT INTO versions(doc_id,book_id,data,saved_at) VALUES(?,?,?,?)',(mapped,b_id,json.dumps(copy,ensure_ascii=False),v.get('saved_at') or now()))
            self.writing_restore(original,book_idmap,idmap)
            # 本份备份自身的档案：规范文本存放，逻辑原文与元数据都保留。
            self.db.execute('INSERT INTO imports VALUES(?,?,?,?)',(fingerprint,json.dumps(ids),self._archive_text(original),now()))
            # 完整备份里的原始导入档案同样恢复：保留原指纹、导入时间与重映射后的作品关系，
            # 否则恢复后重试同一份原始JSON会重复创建作品。矛盾档案已在 _check_archives 报错。
            for row in archives:
                linked=row['book_ids']
                if any(b not in book_idmap for b in linked):
                    raise LibraryError('备份中的原始导入档案引用了缺失的作品，已拒绝恢复。')
                if prior_cache.get(row['fingerprint']) is None:
                    mapped=[book_idmap[b] for b in linked]
                    self.db.execute('INSERT INTO imports VALUES(?,?,?,?)',(row['fingerprint'],json.dumps(mapped),self._archive_text(row['original']),row['imported_at']))
        return ids,True
    def preview_sync(self,book_id,candidates):
        self.book(book_id);existing=self.docs(book_id);ops=[];used=set()
        for raw in candidates:
            key=('chapter',raw['number']) if raw['kind']=='chapter' else ('reference',raw['title'])
            if key in used: raise LibraryError('导入中有重复章号或资料标题，请先整理文件：'+str(key))
            used.add(key)
            old=next((d for d in existing if (d['kind']=='chapter' and raw['kind']=='chapter' and d['number']==raw['number']) or (d['kind']=='reference' and raw['kind']=='reference' and d['title']==raw['title'])),None)
            same=old and all(old.get(k)==raw.get(k) for k in ['content','title','part','type','through'])
            current={**(old or {}),**raw,'book_id':book_id,'id':old['id'] if old else uid('doc'),'revision':old['revision'] if old else -1}
            # File sync is not author review: changed/new references need fresh confirmation.
            # Unchanged imports are skipped by apply_sync and retain the saved review state.
            if raw['kind']=='reference' and not same:current['confirmed']=False
            ops.append(dict(action='unchanged' if same else 'updated' if old else 'added',doc=current,expected=old['revision'] if old else -1))
        return dict(book_id=book_id,ops=ops)
    def apply_sync(self,plan):
        with self.db:
            for op in plan['ops']:
                d=op['doc']
                if d['book_id']!=plan['book_id']:raise LibraryError('同步预览的作品不匹配。')
                # R-002：整批预览都要在写入前核对版本，含预览时判定为“未变化”的条目；
                # 任一已展示条目在确认前被改动，整批拒绝，新增/更新都不写入。
                self._revision_guard(d['id'],d['book_id'],op['expected'])
                if op['action']!='unchanged':self._write(d,op['expected'])
        return sum(op['action']!='unchanged' for op in plan['ops'])
    def save_draft(self,book_id,target,mode,content,context=None,title=''):
        self.doc(target,book_id)
        if not content.strip():raise LibraryError('请先粘贴 AI 返回的内容。')
        return self.save(dict(id=uid('draft'),kind='draft',book_id=book_id,title=title or 'AI '+mode+' · '+now()[:16],content=content,mode=mode,target_id=target,status='draft',source='AI 返回，未采纳',source_hashes=(context or {}).get('source_hashes',{}),source_numbers=(context or {}).get('source_numbers',[]),through=(context or {}).get('through'),revision=-1))
    def apply_memory(self,draft_id,references):
        draft=self.doc(draft_id)
        if draft.get('status')=='accepted':raise LibraryError('这份记忆更新已采纳。')
        if draft.get('mode')!='memory' or not draft.get('source_hashes'):raise LibraryError('请先生成“整理记忆”资料包，再把对应 AI 结果保存为草稿。')
        if not references:raise LibraryError('更新资料不能为空。')
        with self.db:
            for doc_id,sha in draft['source_hashes'].items():
                if digest(self.doc(doc_id,draft['book_id'])['content'])!=sha:raise Conflict('来源正文已改变，请重新准备资料并核对更新。')
            existing=self.docs(draft['book_id'],'reference')
            for r in references:
                if r['type'] not in {'characters','knowledge','threads','summary'}:raise LibraryError('记忆更新只能包含人物、已知信息、伏笔与摘要。')
                if not r.get('sources') or not set(r['sources']).issubset(set(draft['source_numbers'])):raise LibraryError('更新的来源章号不在本次完整正文范围内。')
                if type(r.get('throughChapter'))!=int or not max(r['sources'])<=r['throughChapter']<=draft['through']:raise LibraryError('资料覆盖章号超过本次目标章。')
                old=next((d for d in existing if d.get('type')==r['type'] and d['title']==r['title']),None)
                d=dict(old or {},id=old['id'] if old else uid('ref'),kind='reference',book_id=draft['book_id'],title=r['title'],content=r['content'],type=r['type'],through=r['throughChapter'],confirmed=True,source='作者确认的 AI 资料更新',sources=[dict(id=k,hash=v) for k,v in draft['source_hashes'].items()],revision=old['revision'] if old else -1)
                self._write(d)
            self._write({**draft,'status':'accepted'})
        return len(references)
