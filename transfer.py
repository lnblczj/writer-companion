"""Explicit, versioned transfer to clipboard or a fresh TXT package."""
import json
import os
import re
import tempfile
import uuid
from pathlib import Path
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from library import LibraryError, digest, now
from writing_state import snapshot, comparable, canonical


def build_transfer(doc):
    title=doc['title']
    from imports import chapter_number
    try:has_number=bool(re.match(r'^第\s*',title)) and chapter_number(title)==doc['number']
    except LibraryError:has_number=False
    heading=title if has_number else f"第{doc['number']}章"+(' '+title if title else '')
    return heading+'\n\n'+doc['content']


def export_package(docs,parent):
    if not docs:raise LibraryError('请至少选择一章。')
    docs=sorted(map(snapshot,docs),key=lambda d:d['number'])
    if len({d['book_id'] for d in docs})!=1 or len({d['id'] for d in docs})!=len(docs):raise LibraryError('导出章节重复或跨作品。')
    parent=Path(parent)
    if not parent.is_dir():raise LibraryError('导出目录不存在。')
    suffix=uuid.uuid4().hex[:12];final=parent/('章节导出-'+suffix)
    temp=Path(tempfile.mkdtemp(prefix='.未完成章节导出-',dir=parent))
    try:
        files=[]
        for d in docs:
            label=re.sub(r'[<>:"/\\|?*\x00-\x1f]','_',d['title']).strip(' .')[:48]
            name=f"{d['number']:05d}-{label}-{digest(d['id'])[:12]}.txt"
            path=temp/name
            if len(str(path.resolve()))>240:raise LibraryError('导出路径过长，请选择更短的目录。')
            text=build_transfer(d)
            with path.open('x',encoding='utf-8',newline='') as f:
                f.write(text);f.flush();os.fsync(f.fileno())
            files.append(dict(file=name,chapter_id=d['id'],book_id=d['book_id'],number=d['number'],title=d['title'],part=d.get('part'),revision=d['revision'],sha256=digest(text)))
        with (temp/'清单.json').open('x',encoding='utf-8') as f:
            json.dump(dict(format='writer-chapter-transfer-v1',created_at=now(),files=files),f,ensure_ascii=False,indent=2);f.flush();os.fsync(f.fileno())
        # Rename to a new, never reused directory. Windows rename refuses an existing target.
        temp.rename(final)
        return final
    except Exception:
        # An interrupted package remains visibly incomplete, never masquerading as final output.
        raise


def transfer_label(lib,doc):
    rows=lib.transfer_records(doc['book_id'],doc['id'])
    current=[r for r in rows if r.get('revision')==doc['revision'] and comparable(r.get('snapshot'))==comparable(doc)]
    if not current:return '当前版本：尚未传递 · 客户端待核对'+('（有旧版本记录）' if rows else '')
    row=current[0]
    kinds={'copied':'已复制','exported':'已导出','author_marked':'作者标记已转回'}
    checks={'unverified':'客户端待核对','author_marked':'作者记录，尚未读取核对','matched':'已读取核对一致','different':'读取后不一致'}
    return f"当前版本：{kinds[row['kind']]} {row.get('created_at','')[:19]} · {checks.get(row.get('verification'),'无法核对')}"+(' · 核对 '+row['verified_at'][:19] if row.get('verified_at') else '')


class TransferMixin:
    def _transfer_current(self):
        if not self.target_id:raise LibraryError('请先选择章节。')
        if self.chapter_changed() and not self.confirm_chapter():return None
        return self.lib.doc(self.target_id,self.book_id)

    def refresh_transfer_note(self):
        if hasattr(self,'transfer_note'):
            self.transfer_note.set(transfer_label(self.lib,self.lib.doc(self.target_id,self.book_id)) if self.target_id else '')

    def copy_chapter_transfer(self):
        def act():
            doc=self._transfer_current()
            if doc is None:return
            if not doc['content'] and not messagebox.askokcancel('正文为空','只复制标题，继续？',parent=self.root):return
            text=build_transfer(doc)
            def commit():
                self.lib._revision_guard(doc['id'],doc['book_id'],doc['revision'])
                from ui import write_system_clipboard
                write_system_clipboard(text)
                self.lib.record_transfer(doc,'copied')
                self.refresh_transfer_note();self.status.set('标题与正文已复制并回读确认；客户端仍待核对。')
            self.preview_dialog('复制本章标题与正文（正式保存版本）',text,'确认复制',commit)
        return self.run(act)

    def mark_chapter_returned(self):
        def act():
            doc=self._transfer_current()
            if doc is None:return
            if messagebox.askokcancel('作者标记','将当前保存版本标记为你已转回客户端？这不是程序读取核对。',parent=self.root):
                self.lib.record_transfer(doc,'author_marked');self.refresh_transfer_note()
        return self.run(act)

    def export_chapters_transfer(self):
        def act():
            if not self.book_id:raise LibraryError('请先选择作品。')
            if self.chapter_changed() and not self.confirm_chapter():return
            book_id=self.book_id;docs=self.lib.docs(book_id,'chapter')
            if not docs:raise LibraryError('当前作品没有章节。')
            win=tk.Toplevel(self.root);win.title('选择要导出的章节');win.geometry('540x480');win.transient(self.root);win.grab_set()
            ttk.Label(win,text='导出正式保存版本；复制/导出不代表已转回客户端。').pack(pady=8)
            pick=tk.Listbox(win,selectmode='extended',exportselection=False)
            for d in docs:pick.insert('end',f"第{d['number']}章 · {d['part']} · {d['title']}")
            pick.pack(fill='both',expand=True,padx=12)
            ttk.Button(win,text='选择整部作品',command=lambda:pick.selection_set(0,'end')).pack()
            if self.target_id:
                for i,d in enumerate(docs):
                    if d['id']==self.target_id:pick.selection_set(i)
            def export():
                def do():
                    if self.book_id!=book_id:raise LibraryError('当前作品已改变，请重新选择。')
                    chosen=[docs[i] for i in pick.curselection()]
                    if not chosen:raise LibraryError('请至少选择一章。')
                    for d in chosen:self.lib._revision_guard(d['id'],book_id,d['revision'])
                    if any(not d['content'] for d in chosen) and not messagebox.askokcancel('含空正文','选中章节含空正文，仍导出？',parent=win):return
                    directory=filedialog.askdirectory(parent=win,title='选择导出包的保存目录')
                    if not directory:return
                    if not messagebox.askokcancel('确认导出',f"共 {len(chosen)} 章，保存到 {directory} 下的新目录。",parent=win):return
                    output=export_package(chosen,directory)
                    # Files are real even if a concurrent edit prevents recording their revision.
                    try:
                        for d in chosen:self.lib.record_transfer(d,'exported')
                    except LibraryError:
                        self.status.set('文件已生成，但正文版本已变化，未全部登记为当前版本：'+str(output));win.destroy();return
                    self.refresh_transfer_note();self.status.set('章节已导出，客户端仍待核对：'+str(output));win.destroy()
                self.run(do)
            row=ttk.Frame(win);row.pack(fill='x',pady=8)
            ttk.Button(row,text='取消',command=win.destroy).pack(side='right',padx=8)
            ttk.Button(row,text='导出选中章节',command=export).pack(side='right')
        return self.run(act)
