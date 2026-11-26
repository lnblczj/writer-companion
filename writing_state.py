"""Daily-writing storage contracts, v1. No client database access."""
import copy
import json
import sqlite3
from contextlib import closing
from pathlib import Path

COMPARISON_VERSION = 1
STATE_TABLES = ('sync_baselines', 'recoveries', 'recovery_watermarks', 'transfers')


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def comparable(doc):
    if doc is None:
        return None
    return {k: (doc.get(k, '').replace('\r\n', '\n') if k == 'content' else doc.get(k))
            for k in ('number', 'title', 'part', 'content')}


def source_key(binding, doc):
    from library import LibraryError, digest
    cid = doc.get('client_chapter_id')
    if not cid or not binding.get('user_id') or not binding.get('book_id'):
        raise LibraryError('客户端来源身份不完整。')
    return canonical([digest(str(binding['user_id'])), str(binding['book_id']), str(cid)])


def snapshot(doc):
    """JSON detached snapshot; retains raw HTML and editing number strings."""
    return json.loads(canonical(doc))


class WritingStateMixin:
    def _init_writing_state(self):
        # Back up the old SQLite using SQLite's snapshot API before schema changes.
        version = self.db.execute("SELECT value FROM meta WHERE key='daily_writing_schema'").fetchone()
        if version:
            if version[0] != '1':
                from library import LibraryError
                raise LibraryError('不支持的日常写作数据库版本。')
            return
        if self.db.execute('SELECT 1 FROM books LIMIT 1').fetchone():
            backup = self.path.with_name(self.path.name + '.before-daily-writing.sqlite3')
            if not backup.exists():
                # Exclusive creation avoids replacing an earlier upgrade backup.
                with backup.open('xb'):
                    pass
                try:
                    with closing(sqlite3.connect(backup)) as dst:
                        self.db.backup(dst)
                except Exception:
                    backup.unlink(missing_ok=True)
                    raise
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            self.db.execute('CREATE TABLE IF NOT EXISTS sync_baselines(book_id TEXT NOT NULL,chapter_id TEXT NOT NULL,source_key TEXT NOT NULL,data TEXT NOT NULL,PRIMARY KEY(book_id,chapter_id),UNIQUE(book_id,source_key))')
            self.db.execute('CREATE TABLE IF NOT EXISTS recoveries(book_id TEXT NOT NULL,chapter_id TEXT NOT NULL,session_id TEXT NOT NULL,data TEXT NOT NULL,PRIMARY KEY(book_id,chapter_id,session_id))')
            self.db.execute('CREATE TABLE IF NOT EXISTS recovery_watermarks(book_id TEXT NOT NULL,chapter_id TEXT NOT NULL,session_id TEXT NOT NULL,edit_seq INTEGER NOT NULL,PRIMARY KEY(book_id,chapter_id,session_id))')
            self.db.execute('CREATE TABLE IF NOT EXISTS transfers(id TEXT PRIMARY KEY,book_id TEXT NOT NULL,chapter_id TEXT NOT NULL,data TEXT NOT NULL)')
            self.db.execute("INSERT INTO meta VALUES('daily_writing_schema','1')")

    def writing_export(self):
        return {t: [dict(r) for r in self.db.execute('SELECT * FROM ' + t)] for t in STATE_TABLES}

    def writing_restore(self, original, bookmap, docmap):
        from library import LibraryError, uid
        state = original.get('writing_state')
        if original.get('format') == 'writer-companion-v2' and not isinstance(state, dict):
            raise LibraryError('完整备份缺少日常写作状态。')
        if state is None:
            return
        if not isinstance(state, dict) or set(state) != set(STATE_TABLES):
            raise LibraryError('日常写作备份结构无效。')
        for table in STATE_TABLES:
            if not isinstance(state[table], list):
                raise LibraryError('日常写作备份条目无效。')
            for row in state[table]:
                if not isinstance(row, dict) or row.get('book_id') not in bookmap or row.get('chapter_id') not in docmap:
                    raise LibraryError('日常写作状态关联缺失。')
                b, c = bookmap[row['book_id']], docmap[row['chapter_id']]
                target = self.doc(c, b)
                if target['kind'] != 'chapter':
                    raise LibraryError('日常写作状态必须关联章节。')
                if table == 'recovery_watermarks':
                    if type(row.get('edit_seq')) != int or row['edit_seq'] < 0 or not isinstance(row.get('session_id'), str):
                        raise LibraryError('恢复清理水位无效。')
                    self.db.execute('INSERT INTO recovery_watermarks VALUES(?,?,?,?)', (b,c,row['session_id'],row['edit_seq']))
                    continue
                try:
                    data = json.loads(row['data'])
                    if not isinstance(data, dict): raise ValueError()
                except (KeyError, TypeError, ValueError) as exc:
                    raise LibraryError('日常写作状态无法解析。') from exc
                if data.get('book_id')!=row['book_id'] or data.get('chapter_id')!=row['chapter_id']:
                    raise LibraryError('日常写作状态内外关联矛盾。')
                data['book_id'], data['chapter_id'] = b,c
                if table == 'sync_baselines':
                    remote = data.get('remote')
                    if (not isinstance(remote,dict) or not isinstance(remote.get('content'),str)
                        or data.get('comparison_version') != COMPARISON_VERSION
                        or not isinstance(row.get('source_key'),str) or data.get('source_key')!=row['source_key']):
                        raise LibraryError('同步基线格式不正确。')
                    try:
                        key=json.loads(row['source_key'])
                        if not isinstance(key,list) or len(key)!=3 or any(not isinstance(x,str) or not x for x in key):raise ValueError()
                        if str(remote.get('client_chapter_id'))!=key[2]:raise ValueError()
                    except ValueError as exc:raise LibraryError('同步来源身份无效。') from exc
                    data['remote'] = {**remote,'book_id':b,'id':c,'revision':target['revision']}
                    self.db.execute('INSERT INTO sync_baselines VALUES(?,?,?,?)',(b,c,row['source_key'],canonical(data)))
                elif table == 'recoveries':
                    if type(data.get('edit_seq')) != int or data['edit_seq'] < 1 or not isinstance(row.get('session_id'),str):
                        raise LibraryError('恢复草稿序号无效。')
                    if data.get('session_id') != row['session_id'] or not isinstance(data.get('snapshot'),dict):
                        raise LibraryError('恢复草稿会话或正文无效。')
                    for field in ('snapshot','previous'):
                        if data.get(field) is not None:
                            if (not isinstance(data[field],dict) or any(not isinstance(data[field].get(k),str) for k in ('content','title','part'))
                                or data[field].get('id')!=row['chapter_id'] or data[field].get('book_id')!=row['book_id']):
                                raise LibraryError('恢复草稿正文无效。')
                            data[field].update(book_id=b,id=c)
                    if data.get('base_snapshot') is not None and not isinstance(data['base_snapshot'],dict):raise LibraryError('恢复起始版本无效。')
                    data['base_revision'] = target['revision'] if comparable(data.get('base_snapshot')) == comparable(target) else -1
                    if data.get('base_snapshot') is not None:
                        data['base_snapshot'].update(book_id=b,id=c)
                    self.db.execute('INSERT INTO recoveries VALUES(?,?,?,?)',(b,c,row['session_id'],canonical(data)))
                else:
                    # Preserve historical output; a restore is not fresh proof of client equality.
                    if (not isinstance(data.get('snapshot'),dict) or not isinstance(data['snapshot'].get('content'),str)
                        or data.get('kind') not in {'copied','exported','author_marked'}):
                        raise LibraryError('传递记录正文无效。')
                    data['snapshot'].update(book_id=b,id=c)
                    data.update(revision=-1,verification='unverified',restored=True)
                    self.db.execute('INSERT INTO transfers VALUES(?,?,?,?)',(uid('transfer'),b,c,canonical(data)))

    def sync_bases(self, book_id):
        self.book(book_id)
        return {r['chapter_id']:json.loads(r['data']) for r in self.db.execute('SELECT * FROM sync_baselines WHERE book_id=?',(book_id,))}

    def make_sync_context(self, book_id, remote, binding, source_token):
        """Capture identity matches only; same-number candidates require explicit association."""
        from library import LibraryError, digest
        local = self.docs(book_id,'chapter')
        bases = self.sync_bases(book_id)
        by_source = {v['source_key']:c for c,v in bases.items()}
        entries=[];seen=set();matched=set()
        for raw in remote:
            key=source_key(binding,raw)
            if key in seen: raise LibraryError('客户端章节身份重复。')
            seen.add(key)
            linked=next((d for d in local if d['id']==by_source.get(key)),None)
            if linked is None:
                # Old source strings encode the full account/book/chapter identity.
                matches=[d for d in local if d.get('source')==raw.get('source') and str(d.get('source','')).startswith('client://')]
                if len(matches)>1:raise LibraryError('客户端章节关联重复。')
                linked=matches[0] if matches else None
            if linked:matched.add(linked['id'])
            candidate=next((d for d in local if d['number']==raw['number']),None) if linked is None else None
            entries.append(dict(entry_id=key,source_key=key,base=(bases.get(linked['id'],{}).get('remote') if linked else None),local=snapshot(linked) if linked else None,remote=snapshot(raw),association_candidate=snapshot(candidate) if candidate else None))
        for d in local:
            if d['id'] not in matched:
                entries.append(dict(entry_id='local:'+d['id'],source_key=None,base=bases.get(d['id'],{}).get('remote'),local=snapshot(d),remote=None,association_candidate=None))
        return dict(book_id=book_id,comparison_version=COMPARISON_VERSION,source_token=source_token,binding=snapshot(binding),expected_binding=snapshot(self.book(book_id)['settings'].get('client_binding')),local_token=digest(canonical(local)),base_token=digest(canonical(bases)),entries=entries)

    def commit_sync(self,plan,decisions,source_guard,number_map=None):
        """decisions entry_id -> {action: keep|remote|merge|defer|confirm, merged?, associate_id?}."""
        from library import LibraryError,Conflict,digest,uid,now
        source_guard()  # performs a fresh read before acquiring local write lock
        b=plan['book_id'];written=0
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            if (self.book(b)['settings'].get('client_binding') != plan['expected_binding'] or digest(canonical(self.docs(b,'chapter'))) != plan['local_token'] or digest(canonical(self.sync_bases(b))) != plan['base_token']):
                raise Conflict('预览后正文、关联或同步基线改变，请重新预览；原选择仍保留。')
            used=set();processed=0
            for e in plan['entries']:
                if e['remote'] is None:continue
                choice=decisions.get(e['entry_id'],{})
                action=choice.get('action')
                if action not in {'keep','remote','merge','defer','confirm'}:raise LibraryError('请逐章选择处理方式。')
                if action=='defer':continue
                old=e['local'];raw=e['remote'];key=e['source_key']
                if not old and choice.get('associate_id'):
                    old=self.doc(choice['associate_id'],b)
                    existing=self.sync_bases(b).get(old['id'])
                    if old['kind']!='chapter' or (existing and existing['source_key']!=key):raise LibraryError('不能重新挂接已有来源章节。')
                    if old.get('source','').startswith('client://') and old['source']!=raw.get('source'):raise LibraryError('该章已有其他客户端来源。')
                if old and old['id'] in used:raise LibraryError('同一本地章节不能关联多个来源。')
                if not old and action in {'keep','confirm'}:raise LibraryError('客户端新章需要导入或明确关联。')
                if action=='confirm' and comparable(old)!=comparable(raw):raise LibraryError('内容不同，不能标为一致。')
                if action=='merge':
                    merged=choice.get('merged')
                    if not isinstance(merged,dict) or not all(k in merged for k in ('number','title','part','content')):raise LibraryError('合并结果缺少章节字段。')
                else:merged=raw
                d=dict(old or {},**{})
                if action in {'remote','merge'}:d.update({k:v for k,v in (merged if action=='merge' else raw).items() if k not in {'id','book_id','revision'}})
                if action in {'keep','confirm'}:d=dict(old)
                d.update(id=old['id'] if old else uid('chapter'),book_id=b,kind='chapter',revision=old['revision'] if old else -1)
                d.update(source=raw.get('source'),client_chapter_id=raw.get('client_chapter_id'),client_book_id=raw.get('client_book_id'),client_raw_content=raw.get('client_raw_content'))
                if not old or any(d.get(k)!=old.get(k) for k in ('number','title','part','content')):
                    d=self._write(d,d['revision']);written+=1
                elif any(d.get(k)!=old.get(k) for k in ('source','client_chapter_id','client_book_id','client_raw_content')):
                    # Binding and source-format metadata are not an author-text revision.
                    self.db.execute('UPDATE docs SET data=? WHERE id=?',(canonical(d),d['id']))
                used.add(d['id']);processed+=1
                baseline=dict(book_id=b,chapter_id=d['id'],source_key=key,comparison_version=COMPARISON_VERSION,remote=snapshot(raw),handled_at=now())
                self.db.execute('INSERT INTO sync_baselines VALUES(?,?,?,?) ON CONFLICT(book_id,chapter_id) DO UPDATE SET source_key=excluded.source_key,data=excluded.data',(b,d['id'],key,canonical(baseline)))
                self._verify_transfers(b,d['id'],key,raw)
            if processed:
                settings=self.book(b)['settings'];settings['client_binding']=plan['binding'];settings.pop('client_binding_needs_confirmation',None)
                if number_map:settings['chapter_number_map']={**settings.get('chapter_number_map',{}),**number_map}
                self.db.execute('UPDATE books SET settings=? WHERE id=?',(canonical(settings),b))
        return written

    def put_recovery(self, doc, session_id, edit_seq, base_revision):
        from library import LibraryError, now
        b,c=doc['book_id'],doc['id']
        if not isinstance(session_id,str) or not session_id or type(edit_seq)!=int or edit_seq<1:raise LibraryError('恢复会话或序号无效。')
        if any(not isinstance(doc.get(k),str) for k in ('content','title','part')):raise LibraryError('恢复内容须为文本。')
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            current=self.doc(c,b)
            if current['kind']!='chapter':raise LibraryError('只能恢复章节编辑。')
            mark=self.db.execute('SELECT edit_seq FROM recovery_watermarks WHERE book_id=? AND chapter_id=? AND session_id=?',(b,c,session_id)).fetchone()
            row=self.db.execute('SELECT data FROM recoveries WHERE book_id=? AND chapter_id=? AND session_id=?',(b,c,session_id)).fetchone()
            old=json.loads(row[0]) if row else None
            if edit_seq<=max(mark[0] if mark else 0,old['edit_seq'] if old else 0):return None
            data=dict(book_id=b,chapter_id=c,session_id=session_id,edit_seq=edit_seq,base_revision=base_revision,base_snapshot=snapshot(current) if current['revision']==base_revision else None,snapshot=snapshot(doc),previous=old['snapshot'] if old else None,saved_at=now())
            self.db.execute('INSERT INTO recoveries VALUES(?,?,?,?) ON CONFLICT(book_id,chapter_id,session_id) DO UPDATE SET data=excluded.data',(b,c,session_id,canonical(data)))
        return data

    def list_recovery(self,book_id=None):
        rows=self.db.execute('SELECT data FROM recoveries'+(' WHERE book_id=?' if book_id else ''),(book_id,) if book_id else ())
        return [json.loads(r[0]) for r in rows]

    def _discard_recovery(self,b,c,session,seq):
        self.doc(c,b)
        self.db.execute('INSERT INTO recovery_watermarks VALUES(?,?,?,?) ON CONFLICT(book_id,chapter_id,session_id) DO UPDATE SET edit_seq=MAX(edit_seq,excluded.edit_seq)',(b,c,session,seq))
        row=self.db.execute('SELECT data FROM recoveries WHERE book_id=? AND chapter_id=? AND session_id=?',(b,c,session)).fetchone()
        if row and json.loads(row[0])['edit_seq']<=seq:self.db.execute('DELETE FROM recoveries WHERE book_id=? AND chapter_id=? AND session_id=?',(b,c,session))

    def discard_recovery(self,book_id,chapter_id,session_id,up_to_seq):
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            self._discard_recovery(book_id,chapter_id,session_id,up_to_seq)

    def save_chapter_with_recovery_cleanup(self,doc,session_id,up_to_seq,recovered=None):
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            saved=self._write(doc,doc['revision'])
            self._discard_recovery(doc['book_id'],doc['id'],session_id,up_to_seq)
            if recovered:
                from library import LibraryError
                if (recovered['book_id'],recovered['chapter_id'])!=(doc['book_id'],doc['id']):raise LibraryError('恢复草稿关联不一致。')
                self._discard_recovery(doc['book_id'],doc['id'],recovered['session_id'],recovered['edit_seq'])
            return saved

    def record_transfer(self,doc,kind):
        from library import LibraryError,uid,now,digest
        if kind not in {'copied','exported','author_marked'}:raise LibraryError('回流记录类型无效。')
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            self._revision_guard(doc['id'],doc['book_id'],doc['revision'])
            base=self.sync_bases(doc['book_id']).get(doc['id'],{})
            data=dict(book_id=doc['book_id'],chapter_id=doc['id'],revision=doc['revision'],kind=kind,content_fingerprint=digest(canonical(comparable(doc))),source_key=base.get('source_key'),snapshot=snapshot(doc),created_at=now(),verification='author_marked' if kind=='author_marked' else 'unverified')
            self.db.execute('INSERT INTO transfers VALUES(?,?,?,?)',(uid('transfer'),doc['book_id'],doc['id'],canonical(data)))
        return data

    def _verify_transfers(self,b,c,key,remote):
        from library import now
        for row in self.db.execute('SELECT id,data FROM transfers WHERE book_id=? AND chapter_id=?',(b,c)).fetchall():
            data=json.loads(row['data'])
            if data.get('source_key') not in (None,key):continue
            data.update(source_key=key,verification='matched' if comparable(data.get('snapshot'))==comparable(remote) else 'different',verified_at=now())
            self.db.execute('UPDATE transfers SET data=? WHERE id=?',(canonical(data),row['id']))

    def transfer_records(self,book_id,chapter_id):
        self.doc(chapter_id,book_id)
        return [json.loads(r[0]) for r in self.db.execute('SELECT data FROM transfers WHERE book_id=? AND chapter_id=? ORDER BY rowid DESC',(book_id,chapter_id))]
