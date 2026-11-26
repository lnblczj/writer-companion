"""Small native Windows companion for Yuewen's desktop editor."""
from __future__ import annotations
import ctypes,ctypes.wintypes,json,os,subprocess,traceback,time,difflib
from pathlib import Path
import tkinter as tk
from tkinter import ttk,filedialog,messagebox,simpledialog
from tkinter.scrolledtext import ScrolledText
from library import Library,LibraryError,uid,read_json,digest,now
from imports import backup_batches,read_exports,folder_exports,split_chapters,memory_proposal,LABELS
from context import build_packet,MODES
from client_connection import ClientConnectionMixin
from transfer import TransferMixin
from recovery_controller import RecoveryController
from recovery_ui import show_recovery
from sync_conflicts import build_sync_plan
from sync_conflicts_ui import show_sync_conflicts
from version import APP_VERSION

IMPORT_KINDS={'自动识别':'auto','正文':'chapter','资料':'reference'}

CLIENT=Path(r'C:\Program Files\YuewenEdit\program\yuewenedit.exe')

CLIP_CF_UNICODETEXT=13
CLIP_GMEM_MOVEABLE=0x0002
_user32=ctypes.windll.user32
_kernel32=ctypes.windll.kernel32
_user32.OpenClipboard.argtypes=[ctypes.wintypes.HWND];_user32.OpenClipboard.restype=ctypes.wintypes.BOOL
_user32.EmptyClipboard.restype=ctypes.wintypes.BOOL
_user32.CloseClipboard.restype=ctypes.wintypes.BOOL
_user32.GetClipboardData.argtypes=[ctypes.wintypes.UINT];_user32.GetClipboardData.restype=ctypes.wintypes.HANDLE
_user32.SetClipboardData.argtypes=[ctypes.wintypes.UINT,ctypes.wintypes.HANDLE];_user32.SetClipboardData.restype=ctypes.wintypes.HANDLE
_kernel32.GlobalAlloc.argtypes=[ctypes.wintypes.UINT,ctypes.c_size_t];_kernel32.GlobalAlloc.restype=ctypes.wintypes.HANDLE
_kernel32.GlobalLock.argtypes=[ctypes.wintypes.HANDLE];_kernel32.GlobalLock.restype=ctypes.c_void_p
_kernel32.GlobalUnlock.argtypes=[ctypes.wintypes.HANDLE];_kernel32.GlobalUnlock.restype=ctypes.wintypes.BOOL
_kernel32.GlobalFree.argtypes=[ctypes.wintypes.HANDLE];_kernel32.GlobalFree.restype=ctypes.wintypes.HANDLE

def _clip_open():
    """打开系统剪贴板。别的进程持有时会失败，重试后给出可理解错误，不静默当成功。"""
    for attempt in range(8):
        if _user32.OpenClipboard(None):return True
        if attempt<7:time.sleep(0.15)
    raise LibraryError('系统剪贴板正被其他程序占用，本次没有写入。请稍后重试。')
def _clip_close():
    try:_user32.CloseClipboard()
    except Exception:pass
def read_system_clipboard():
    """真实读取系统 CF_UNICODETEXT；读不到返回 None，不使用Tk自身缓存。"""
    _clip_open()
    try:
        handle=_user32.GetClipboardData(CLIP_CF_UNICODETEXT)
        if not handle:return None
        ptr=_kernel32.GlobalLock(handle)
        if not ptr:return None
        try:return ctypes.wstring_at(ptr)
        finally:_kernel32.GlobalUnlock(handle)
    finally:_clip_close()
def _same_clipboard_text(expected,actual):
    if actual is None:return False
    if actual==expected:return True
    # Windows惯例允许换行在存储时归一；逐字比较为主，归一比较仅作换行差异兜底。
    return actual.replace('\r\n','\n')==expected.replace('\r\n','\n')
def system_read_clipboard(retries=15):
    """按重试读取系统剪贴板文字；读不到返回 None。供回读确认与回归检查使用。"""
    for attempt in range(retries):
        try:return read_system_clipboard()
        except LibraryError:
            if attempt<retries-1:time.sleep(0.1)
    return None
def write_system_clipboard(text):
    """写入系统剪贴板并回读确认；只有本次全文确实在系统剪贴板里才算成功。"""
    payload=(text+'\0').encode('utf-16-le')
    handle=_kernel32.GlobalAlloc(CLIP_GMEM_MOVEABLE,len(payload))
    if not handle:raise LibraryError('系统剪贴板内存分配失败，本次没有写入。')
    handed=False
    try:
        ptr=_kernel32.GlobalLock(handle)
        if not ptr:raise LibraryError('系统剪贴板内存锁定失败，本次没有写入。')
        try:ctypes.memmove(ptr,payload,len(payload))
        finally:_kernel32.GlobalUnlock(handle)
        _clip_open()
        try:
            if not _user32.EmptyClipboard():raise LibraryError('清空系统剪贴板失败，本次没有写入。')
            if not _user32.SetClipboardData(CLIP_CF_UNICODETEXT,handle):
                raise LibraryError('写入系统剪贴板失败，本次没有写入。')
            handed=True
        finally:_clip_close()
        back=system_read_clipboard()
        if not _same_clipboard_text(text,back):
            raise LibraryError('系统剪贴板回读与本次内容不一致，未确认写入成功。请重试。')
    finally:
        if not handed:
            try:_kernel32.GlobalFree(handle)
            except Exception:pass

class Companion(ClientConnectionMixin,TransferMixin,ttk.Frame):
    def __init__(self,root,library,home):
        super().__init__(root);self.root=root;self.lib=library;self.home=Path(home);self.book_id=None;self.target_id=None;self.ref_id=None;self.ref_baseline='';self.saved_response='';self.packet=None;self.packet_revision=None;self.packet_draft_revision=None;self.draft_id=None;self.chapter_loaded=None
        root.title(f'作家助手 AI 辅助 v{APP_VERSION}');root.geometry('1100x760');root.minsize(900,620)
        style=ttk.Style(root);style.theme_use('clam')
        root.option_add('*Font',('Microsoft YaHei UI',10));style.configure('TFrame',background='#f4f7f8');style.configure('TLabel',background='#f4f7f8',foreground='#203740');style.configure('TButton',padding=(10,6));style.configure('Title.TLabel',font=('Microsoft YaHei UI',17,'bold'));style.configure('Accent.TButton',foreground='white',background='#246778');style.map('Accent.TButton',background=[('active','#327d90')]);style.configure('Treeview',rowheight=29);style.configure('Treeview.Heading',font=('Microsoft YaHei UI',10,'bold'))
        self.pack(fill='both',expand=True);self.columnconfigure(1,weight=1);self.rowconfigure(1,weight=1)
        head=ttk.Frame(self,padding=(16,12));head.grid(row=0,column=0,columnspan=2,sticky='ew');head.columnconfigure(1,weight=1)
        ttk.Label(head,text='作家助手 AI 辅助',style='Title.TLabel').grid(row=0,column=0,sticky='w')
        ttk.Label(head,text='准备资料 → AI 草稿 → 核对 → 回到作家助手',foreground='#57717a').grid(row=0,column=1,padx=20,sticky='w')
        ttk.Button(head,text='打开作家助手',command=self.open_client).grid(row=0,column=2)
        self.topmost=tk.BooleanVar(value=False);ttk.Checkbutton(head,text='窗口置顶',variable=self.topmost,command=lambda:root.attributes('-topmost',self.topmost.get())).grid(row=0,column=3,padx=8)
        left=ttk.Frame(self,padding=(12,0,10,10));left.grid(row=1,column=0,sticky='nsew');left.rowconfigure(8,weight=1);left.columnconfigure(0,weight=1)
        ttk.Label(left,text='当前作品').grid(row=0,column=0,sticky='w')
        self.book_pick=ttk.Combobox(left,state='readonly',width=26);self.book_pick.grid(row=1,column=0,sticky='ew',pady=(5,8));self.book_pick.bind('<<ComboboxSelected>>',self.on_book)
        row=ttk.Frame(left);row.grid(row=2,column=0,sticky='ew');ttk.Button(row,text='新建作品',command=self.new_book).pack(side='left');ttk.Button(row,text='导入 JSON',command=self.import_backup).pack(side='left',padx=4)
        row=ttk.Frame(left);row.grid(row=3,column=0,sticky='ew',pady=(10,4))
        choice=ttk.Frame(row);choice.pack(fill='x')
        ttk.Label(choice,text='导入类型').pack(side='left');self.import_kind=ttk.Combobox(choice,state='readonly',values=list(IMPORT_KINDS),width=8);self.import_kind.set('自动识别');self.import_kind.pack(side='left',padx=3)
        ttk.Button(row,text='导入 TXT / MD / DOCX',command=self.import_text).pack(fill='x',pady=(4,0))
        ttk.Button(row,text='直接连接作家助手',command=self.connect_client).pack(fill='x',pady=(4,0))
        ttk.Button(row,text='读取客户端并预览同步',command=self.sync_client).pack(fill='x',pady=(4,0))
        ttk.Button(left,text='绑定导出文件夹',command=self.bind_folder).grid(row=4,column=0,sticky='ew',pady=4)
        ttk.Button(left,text='预览并同步文件夹',command=self.sync_folder).grid(row=5,column=0,sticky='ew',pady=4)
        self.watch_note=tk.StringVar(value='尚未绑定导出文件夹');ttk.Label(left,textvariable=self.watch_note,wraplength=230,foreground='#6f6f54').grid(row=6,column=0,sticky='ew',pady=5)
        ttk.Label(left,text='本地章节（可新建、编辑）').grid(row=7,column=0,sticky='w',pady=(8,5))
        self.chapters=ttk.Treeview(left,show='tree',selectmode='browse',height=13);self.chapters.grid(row=8,column=0,sticky='nsew');self.chapters.bind('<<TreeviewSelect>>',self.on_chapter)
        ttk.Button(left,text='从剪贴板导入 / 更新一章',command=self.capture_chapter).grid(row=9,column=0,sticky='ew',pady=8)
        ttk.Button(left,text='备份本地全部资料与历史',command=self.export_backup).grid(row=10,column=0,sticky='ew')
        self.tabs=ttk.Notebook(self);self.tabs.grid(row=1,column=1,sticky='nsew',padx=(0,12),pady=(0,10))
        self.make_snapshot();self.make_refs();self.make_writing();self.make_drafts();self.make_settings()
        self.status=tk.StringVar(value='本地离线运行。先导入最新稿件，或选择一章准备资料。');ttk.Label(self,textvariable=self.status,wraplength=1050,padding=(12,8)).grid(row=2,column=0,columnspan=2,sticky='ew')
        root.protocol('WM_DELETE_WINDOW',self.close);root.report_callback_exception=self.callback_error
        self.refresh_books();self.watch_job=self.root.after(60000,self.watch_tick)
        self.recovery_loaded=None
        self.recovery=RecoveryController(lambda:Library(self.lib.path),self._recovery_status)
        self.recovery_job=self.root.after(250,self._recovery_tick)
        self.recovery_startup_job=self.root.after_idle(self.open_recovery) if self.lib.list_recovery() else None
        self.root.bind('<Destroy>',self._recovery_destroy,add='+')
    def run(self,func):
        try:return func()
        except (LibraryError,OSError,ValueError,KeyError,TypeError,tk.TclError) as e:messagebox.showerror('操作未完成',str(e),parent=self.root);self.status.set(str(e));return None
    def callback_error(self,kind,error,tb):
        self.home.joinpath('logs').mkdir(exist_ok=True);self.home.joinpath('logs','ui-error.txt').write_text(''.join(traceback.format_exception(kind,error,tb)),encoding='utf-8');messagebox.showerror('操作未完成','本次操作遇到错误，已记录到 logs/ui-error.txt。',parent=self.root)
    def box(self,parent,height=12,readonly=False):
        w=ScrolledText(parent,wrap='word',undo=True,height=height,font=('Microsoft YaHei UI',11),relief='flat',padx=12,pady=10,background='white',foreground='#22353d')
        if readonly:w.configure(state='disabled')
        return w
    def set_text(self,w,text,readonly=False):
        w.configure(state='normal');w.delete('1.0','end');w.insert('1.0',text)
        if readonly:w.configure(state='disabled')
    def text(self,w):return w.get('1.0','end-1c')
    def _invalidate_packet(self):
        self.packet=None;self.packet_revision=None;self.packet_draft_revision=None
    def _recovery_status(self,event):
        if event.get('success'):
            result=event.get('result') or {}
            if result.get('saved_at'):self.recovery_note.set('恢复草稿已保存于 '+result['saved_at'][:19])
        else:self.recovery_note.set('恢复草稿保存失败：'+str(event.get('error','请重试')))
    def _recovery_tick(self):
        try:
            self._capture_recovery()
            self.recovery.tick();self.recovery.poll()
        except (OSError,LibraryError,RuntimeError) as exc:self.recovery_note.set('恢复草稿保存失败：'+str(exc))
        self.recovery_job=self.root.after(250,self._recovery_tick)
    def _capture_recovery(self):
        if not hasattr(self,'recovery'):return
        self.recovery.activate(self.book_id,self.target_id)
        if self.chapter_changed():
            self.recovery.update({**self.chapter_loaded,'number':self.chapter_number.get(),'title':self.chapter_title.get(),'part':self.chapter_part.get(),'content':self.text(self.body)})
        elif self.recovery.states.get(self.recovery.current,{}).get('last') is not None:
            self.recovery.discard_current()
            self.recovery_note.set('编辑已回到正式版本；本会话恢复稿已清理。')
    def _discard_editor_recovery(self):
        if hasattr(self,'recovery'):
            self._capture_recovery();self.recovery.discard_current()
        row=getattr(self,'recovery_loaded',None)
        if row:
            self.lib.discard_recovery(row['book_id'],row['chapter_id'],row['session_id'],row['edit_seq'])
            self.recovery_loaded=None
    def open_recovery(self):
        def act():
            rows=self.lib.list_recovery()
            if not rows:
                self.recovery_note.set('没有待恢复草稿。');return
            def current(row):return self.lib.doc(row['chapter_id'],row['book_id'])
            def restore(row,edited):
                if not self.unsaved():return False
                saved=current(row)
                if saved['revision']!=row.get('preview_revision',saved['revision']):raise LibraryError('恢复预览后正式版本已变，请重新打开恢复窗口。')
                self.load_book(row['book_id']);self.show_chapter(row['chapter_id'])
                self.chapter_number.set(str(edited['number']));self.chapter_title.set(edited['title']);self.chapter_part.set(edited['part']);self.set_text(self.body,edited['content'])
                self.recovery_loaded=row;self._capture_recovery();self.tabs.select(self.snapshot_tab)
                self.recovery_note.set('已恢复到编辑器，尚未正式保存。');return True
            def discard(row):
                self.lib.discard_recovery(row['book_id'],row['chapter_id'],row['session_id'],row['edit_seq'])
                return True
            return show_recovery(self.root,rows,current,restore,discard)
        return self.run(act)
    def _recovery_destroy(self,event):
        if event.widget is self.root and hasattr(self,'recovery'):
            try:self.recovery.close()
            except (OSError,RuntimeError):pass
    def _stop_watch(self):
        startup=getattr(self,'recovery_startup_job',None)
        if startup:
            try:self.root.after_cancel(startup)
            except tk.TclError:pass
            self.recovery_startup_job=None
        recovery_job=getattr(self,'recovery_job',None)
        if recovery_job:
            try:self.root.after_cancel(recovery_job)
            except tk.TclError:pass
            self.recovery_job=None
        if hasattr(self,'recovery'):self.recovery.close()
        # 窗口关闭后定时器不得再触发，否则会重复打印“invalid command name”错误。
        job=getattr(self,'watch_job',None)
        if job:
            try:self.root.after_cancel(job)
            except tk.TclError:pass
            self.watch_job=None
    def _packet_stale_reason(self):
        """资料包只对“准备时的目标章及其当时正文版本”有效；任一处变化都必须重新准备。"""
        if not self.packet:return '尚未准备资料包'
        if self.packet.get('book_id')!=self.book_id:return '当前作品与资料包不一致'
        if self.packet.get('target_id')!=self.target_id:return '当前选中的章节与资料包的目标章不一致'
        target=self.lib.doc(self.packet['target_id'],self.book_id)
        if target['revision']!=self.packet_revision:return f"目标章《{target['title']}》的正文在准备资料包之后已更新"
        if self.packet_draft_revision is not None:
            draft=self.lib.doc(self.packet['draft_id'],self.book_id)
            if draft['revision']!=self.packet_draft_revision:return f'作为检查对象的草稿《{draft["title"]}》已改动'
        return None
    def toolbar(self,parent):
        f=ttk.Frame(parent);f.pack(fill='x',pady=(5,8));return f
    def tab(self,title):
        f=ttk.Frame(self.tabs,padding=12);self.tabs.add(f,text=title);return f
    def make_snapshot(self):
        f=self.tab('章节正文');self.snapshot_tab=f
        self.snapshot_title=tk.StringVar();ttk.Label(f,textvariable=self.snapshot_title,style='Title.TLabel').pack(anchor='w')
        self.snapshot_info=tk.StringVar();ttk.Label(f,textvariable=self.snapshot_info,wraplength=750).pack(anchor='w',pady=8)
        row=self.toolbar(f);self.chapter_number=tk.StringVar();self.chapter_title=tk.StringVar();self.chapter_part=tk.StringVar()
        for label,var,width in [('章号',self.chapter_number,6),('标题',self.chapter_title,25),('分卷',self.chapter_part,18)]:
            ttk.Label(row,text=label).pack(side='left');ttk.Entry(row,textvariable=var,width=width).pack(side='left',padx=4)
        self.body=self.box(f);self.body.pack(fill='both',expand=True)
        self.recovery_note=tk.StringVar();ttk.Label(f,textvariable=self.recovery_note,wraplength=750).pack(anchor='w')
        ttk.Button(f,text='查看恢复草稿',command=self.open_recovery).pack(anchor='w')
        self.transfer_note=tk.StringVar();ttk.Label(f,textvariable=self.transfer_note,wraplength=750).pack(anchor='w')
        extra=self.toolbar(f);ttk.Button(extra,text='复制标题与正文',command=self.copy_chapter_transfer).pack(side='left');ttk.Button(extra,text='批量导出章节',command=self.export_chapters_transfer).pack(side='left',padx=4);ttk.Button(extra,text='标记已转回',command=self.mark_chapter_returned).pack(side='left')
        row=self.toolbar(f);ttk.Button(row,text='新建章节',command=self.new_chapter).pack(side='left');ttk.Button(row,text='保存正文（保留旧版）',command=self.save_chapter).pack(side='left',padx=6);ttk.Button(row,text='导出本章 TXT',command=self.export_chapter).pack(side='left')
        r=self.toolbar(f);ttk.Button(r,text='复制本章正文',command=lambda:self.copy(self.text(self.body))).pack(side='left');ttk.Button(r,text='查看本地旧版本',command=self.show_versions).pack(side='left',padx=6)
        ttk.Label(f,text='本地章节可直接编写与保存。导入章节保留来源；本地保存不会自动写回作家助手。',wraplength=750).pack(anchor='w')
    def make_refs(self):
        f=self.tab('资料库');self.refs_tab=f
        row=self.toolbar(f);ttk.Label(row,text='资料').pack(side='left');self.ref_pick=ttk.Combobox(row,state='readonly',width=39);self.ref_pick.pack(side='left',padx=5);self.ref_pick.bind('<<ComboboxSelected>>',self.on_ref);ttk.Button(row,text='新建资料',command=self.new_ref).pack(side='left')
        row=self.toolbar(f);self.ref_title=tk.StringVar();ttk.Entry(row,textvariable=self.ref_title,width=32).pack(side='left',fill='x',expand=True)
        self.ref_type=ttk.Combobox(row,state='readonly',values=list(LABELS.values()),width=13);self.ref_type.pack(side='left',padx=5)
        row=self.toolbar(f);ttk.Label(row,text='所属分卷').pack(side='left');self.ref_part=tk.StringVar();ttk.Entry(row,textvariable=self.ref_part,width=20).pack(side='left',padx=5);ttk.Label(row,text='覆盖到第几章').pack(side='left');self.ref_through=tk.StringVar();ttk.Entry(row,textvariable=self.ref_through,width=7).pack(side='left',padx=5);self.ref_confirmed=tk.BooleanVar(value=False);ttk.Checkbutton(row,text='作者已核对',variable=self.ref_confirmed).pack(side='left')
        ttk.Label(f,text='分卷细纲需与章节的分卷名称一致。人物、已知信息、伏笔、摘要请注明覆盖章号。',wraplength=750).pack(anchor='w',pady=5)
        self.ref_editor=self.box(f);self.ref_editor.pack(fill='both',expand=True)
        row=self.toolbar(f);ttk.Button(row,text='保存资料（保留旧版）',style='Accent.TButton',command=self.save_ref).pack(side='left');ttk.Button(row,text='复制资料',command=lambda:self.copy(self.text(self.ref_editor))).pack(side='left',padx=8)
    def make_writing(self):
        f=self.tab('续写与检查');self.writing_tab=f
        row=self.toolbar(f);ttk.Label(row,text='本次任务').pack(side='left');self.mode=ttk.Combobox(row,state='readonly',values=list(MODES.values()),width=18);self.mode.set(MODES['continue']);self.mode.pack(side='left',padx=5);ttk.Label(row,text='完整正文').pack(side='left');self.recent=ttk.Combobox(row,state='readonly',values=[1,2,3,5,8],width=4);self.recent.set('3');self.recent.pack(side='left',padx=5);ttk.Label(row,text='章；目标字数').pack(side='left');self.length=tk.StringVar(value='1500');ttk.Entry(row,textvariable=self.length,width=6).pack(side='left')
        ttk.Label(f,text='你的要求（按作品保存）').pack(anchor='w');self.goal=self.box(f,height=3);self.goal.pack(fill='x',pady=5)
        row=self.toolbar(f);self.prepare_button=ttk.Button(row,text='准备并预览资料包',style='Accent.TButton',command=self.prepare);self.prepare_button.pack(side='left');ttk.Button(row,text='复制资料包给 AI',command=self.copy_packet).pack(side='left',padx=6);ttk.Button(row,text='导出资料包 TXT',command=self.export_packet).pack(side='left')
        self.packet_info=tk.StringVar(value='包含本书总纲、当前卷细纲、人物与伏笔、前文摘要及最近正文。');ttk.Label(f,textvariable=self.packet_info,wraplength=750).pack(anchor='w',pady=5)
        self.packet_text=self.box(f,readonly=True);self.packet_text.pack(fill='both',expand=True)
        ttk.Label(f,text='复制到你正在使用的 AI 对话。返回内容在“AI 返回与草稿”中保存、核对。',wraplength=750).pack(anchor='w',pady=5)
    def make_drafts(self):
        f=self.tab('AI 返回与草稿');self.drafts_tab=f
        row=self.toolbar(f);self.draft_pick=ttk.Combobox(row,state='readonly',width=45);self.draft_pick.pack(side='left',fill='x',expand=True);self.draft_pick.bind('<<ComboboxSelected>>',self.on_draft);ttk.Button(row,text='新返回内容',command=self.clear_response).pack(side='left',padx=5)
        row=self.toolbar(f);ttk.Button(row,text='粘贴 AI 返回',command=self.paste_response).pack(side='left');ttk.Button(row,text='存为独立草稿',style='Accent.TButton',command=self.save_response).pack(side='left',padx=5);ttk.Button(row,text='复制回作家助手',command=lambda:self.copy(self.text(self.response))).pack(side='left');ttk.Button(row,text='导出新稿 TXT',command=self.export_response).pack(side='left',padx=5)
        self.response=self.box(f);self.response.pack(fill='both',expand=True)
        row=self.toolbar(f);ttk.Button(row,text='用资料包检查这份草稿',command=self.check_draft).pack(side='left');ttk.Button(row,text='预览并确认记忆更新',command=self.apply_memory).pack(side='left',padx=5)
        ttk.Label(f,text='续写稿由你复制回作家助手采纳。“记忆更新”先预览，再写入本地资料库；旧资料保留版本。',wraplength=750).pack(anchor='w')
    def make_settings(self):
        f=self.tab('作品设置与帮助');self.settings_tab=f
        self.settings_vars={}
        for key,label in [('genre','题材'),('pov','视角'),('style','文风'),('rules','写作规则与禁忌')]:
            ttk.Label(f,text=label).pack(anchor='w');w=self.box(f,height=2);w.pack(fill='x',pady=(3,8));self.settings_vars[key]=w
        row=self.toolbar(f);ttk.Button(row,text='保存本书设置',command=self.save_settings).pack(side='left');ttk.Button(row,text='打开本地资料目录',command=self.open_data_dir).pack(side='left',padx=6)
        ttk.Label(f,text=f'版本 {APP_VERSION} · 本地离线运行\n使用步骤\n1. 在作家助手保存后直接连接并预览整书；也可直接新建本地章节。\n2. 确认同步或保存本地正文，选择本次章节并核对纲要与人物记忆。\n3. 准备资料包并复制到 AI 对话，再把返回内容存成独立草稿。\n4. 核对新稿后复制回作家助手；整理记忆任务的 JSON 可预览后确认。\n\n直接连接只读客户端已保存且本机缓存的正文，不运行客户端迁移或写回。TXT/MD/DOCX与剪贴板仍可导入。所有本地资料和历史保存在 data/library.sqlite3。',wraplength=750,justify='left').pack(anchor='w',pady=6)
    def open_data_dir(self):
        """打开当前实际使用的资料目录：默认启动是 home/data，传 --data-dir 时是该目录。"""
        def act():
            folder=self.lib.path.resolve().parent
            folder.mkdir(parents=True,exist_ok=True)
            os.startfile(folder)
        return self.run(act)
    def refresh_books(self,wanted=None):
        self.books=self.lib.books();self.book_pick['values']=[b['title']+'  · '+b['id'][-5:] for b in self.books]
        if not self.books:return
        index=next((i for i,b in enumerate(self.books) if b['id']==(wanted or self.book_id)),0);self.book_pick.current(index);self.load_book(self.books[index]['id'])
    def load_book(self,bid):
        self.book_id=bid;self.chapter_loaded=None;self._invalidate_packet();self.draft_id=None;self.target_id=None;self.ref_id=None;self.ref_baseline='';self.saved_response='';self.set_text(self.response,'');self.set_text(self.ref_editor,'');self.set_text(self.packet_text,'',True)
        b=self.lib.book(bid);self.set_text(self.goal,b['settings'].get('goal',''))
        stored_kind=b['settings'].get('watch_import_kind','auto');self.import_kind.set(next((label for label,value in IMPORT_KINDS.items() if value==stored_kind),'自动识别'))
        for k,w in self.settings_vars.items():self.set_text(w,b['settings'].get(k,''))
        self.refresh_docs();self.update_watch_note();self.status.set(b['settings'].get('source_note') or '当前作品：'+b['title'])
    def refresh_docs(self,select_target=None):
        self.chapters.delete(*self.chapters.get_children())
        docs=self.lib.docs(self.book_id,'chapter')
        for d in docs:self.chapters.insert('','end',iid=d['id'],text=d['title'])
        target=select_target or self.target_id or (docs[-1]['id'] if docs else None)
        if target and self.chapters.exists(target):self.chapters.selection_set(target);self.chapters.see(target);self.show_chapter(target)
        else:self.chapter_loaded=None;self.target_id=None;self.set_text(self.body,'',True);self.chapter_number.set('');self.chapter_title.set('');self.chapter_part.set('');self.snapshot_title.set('新建章节或导入稿件开始写作');self.snapshot_info.set('')
        self.refs=self.lib.docs(self.book_id,'reference');self.ref_pick['values']=[LABELS.get(d.get('type'),'资料')+' · '+d['title'] for d in self.refs]
        self.drafts=self.lib.docs(self.book_id,'draft');self.draft_pick['values']=[d['title']+('（记忆已确认）' if d.get('status')=='accepted' else '') for d in self.drafts]
    def on_book(self,_=None):
        chosen=self.books[self.book_pick.current()]['id']
        if chosen==self.book_id:return
        if not self.unsaved():self.book_pick.current(next(i for i,b in enumerate(self.books) if b['id']==self.book_id));return
        self.save_settings();self.load_book(chosen)
    def new_book(self):
        if not self.unsaved():return
        if self.book_id:self.save_settings()
        title=simpledialog.askstring('新建作品','作品名称：',parent=self.root)
        if title:self.run(lambda:self.refresh_books(self.lib.create_book(title)['id']))
    def chapter_changed(self):
        d=self.chapter_loaded
        return bool(d and (self.text(self.body)!=d['content'] or self.chapter_number.get()!=str(d['number']) or self.chapter_title.get()!=d['title'] or self.chapter_part.get()!=d.get('part','第一部分')))
    def confirm_chapter(self):
        answer=messagebox.askyesnocancel('正文有未保存修改','是否保存当前章节的正文、标题和分卷？',parent=self.root)
        if answer is None:return False
        if answer:return bool(self.save_chapter())
        try:self._discard_editor_recovery()
        except (OSError,LibraryError) as exc:
            self.status.set(str(exc));messagebox.showerror('未放弃编辑',str(exc),parent=self.root);return False
        self.display_chapter(self.chapter_loaded)
        return True
    def display_chapter(self,d):
        restored=getattr(self,'recovery_loaded',None)
        if restored and (restored['book_id'],restored['chapter_id'])!=(d['book_id'],d['id']):self.recovery_loaded=None
        self.chapter_loaded=dict(d);self.target_id=d['id']
        if hasattr(self,'recovery'):self.recovery.activate(d['book_id'],d['id'])
        if hasattr(self,'recovery_note'):self.recovery_note.set('正式保存于 '+d.get('updated_at','')[:19])
        self.chapter_number.set(str(d['number']));self.chapter_title.set(d['title']);self.chapter_part.set(d.get('part','第一部分'))
        self.snapshot_title.set(d['title']);self.snapshot_info.set(f"{d.get('part','第一部分')} · 第{d['number']}章 · {len(d['content']):,}字符 · 本地版本 {d['revision']}\n来源：{d.get('source','')}\n保存：{d.get('updated_at','')[:19]}");self.set_text(self.body,d['content'])
        self.refresh_transfer_note()
    def show_chapter(self,id):
        if self.chapter_changed():
            if id==self.target_id:return True
            if not self.confirm_chapter():return False
        d=self.lib.doc(id,self.book_id)
        if self.packet and self.packet.get('target_id')!=id:self._invalidate_packet()
        self.display_chapter(d);return True
    def on_chapter(self,_=None):
        selection=self.chapters.selection()
        if selection and not self.show_chapter(selection[0]) and self.target_id:self.chapters.selection_set(self.target_id)
    def save_chapter(self):
        def act():
            if not self.chapter_loaded:raise LibraryError('请先新建或选择章节。')
            if not self.chapter_changed():return True
            if not self.chapter_part.get().strip():raise LibraryError('请填写章节所属分卷。')
            try:n=int(str(self.chapter_number.get()).strip())
            except (TypeError,ValueError):raise LibraryError('章号须为 1—99999 的整数。') from None
            if not 1<=n<=99999:raise LibraryError('章号须为 1—99999 的整数。')
            old=self.chapter_loaded
            metadata_changed=(n!=old['number'] or self.chapter_title.get()!=old['title'] or self.chapter_part.get()!=old.get('part','第一部分'))
            if metadata_changed and (old.get('client_chapter_id') or old.get('source')!='作者本地章节'):
                if not messagebox.askokcancel('确认修改导入章节信息','修改章号、标题或分卷会保留原来源关联。再次导入可能按原客户端章号匹配；请核对同步预览后再确认。是否保存本次修改？',parent=self.root):return False
            self._capture_recovery()
            changed={**old,'number':n,'title':self.chapter_title.get(),'part':self.chapter_part.get(),'content':self.text(self.body)}
            d=self.lib.save_chapter_with_recovery_cleanup(changed,self.recovery.session_id,self.recovery.edit_seq,recovered=self.recovery_loaded)
            self.recovery.saved();self.recovery_loaded=None
            self.display_chapter(d);self._invalidate_packet();self.refresh_docs(d['id']);self.status.set('章节已保存，旧版本保留；需要 AI 协作时请重新准备资料包。');return True
        return self.run(act)
    def new_chapter(self):
        def act():
            if not self.book_id:raise LibraryError('请先新建作品。')
            if not self.unsaved():return
            docs=self.lib.docs(self.book_id,'chapter');suggestion=min(max((d['number'] for d in docs),default=0)+1,99999)
            n=simpledialog.askinteger('新建章节','请确认章号：',initialvalue=suggestion,minvalue=1,maxvalue=99999,parent=self.root)
            if n is None:return
            title=simpledialog.askstring('新建章节','请确认章节标题：',initialvalue=f'第{n}章',parent=self.root)
            if title is None:return
            part=simpledialog.askstring('新建章节','请确认所属分卷：',initialvalue=(self.chapter_loaded or {}).get('part','第一部分'),parent=self.root)
            if part is None:return
            if not part.strip():raise LibraryError('请填写章节所属分卷。')
            d=self.lib.save(dict(id=uid('chapter'),book_id=self.book_id,kind='chapter',number=n,title=title,part=part,content='',source='作者本地章节',status='local',revision=-1))
            self._invalidate_packet();self.refresh_docs(d['id']);self.tabs.select(self.snapshot_tab);self.body.focus_set();self.status.set('新章节已建立，请编写正文后保存。');return True
        return self.run(act)
    def export_chapter(self):
        def act():
            if not self.chapter_loaded:raise LibraryError('请先选择章节。')
            if self.chapter_changed() and not self.confirm_chapter():return
            d=self.lib.doc(self.target_id,self.book_id)
            self.export_text(d['content'],f"第{d['number']}章.txt")
        return self.run(act)
    def import_backup(self):
        path=filedialog.askopenfilename(parent=self.root,title='选择小说工作台或辅助工具备份',filetypes=[('JSON 备份','*.json')])
        if not path:return
        def act():
            if not self.unsaved():return
            if self.book_id:self.save_settings()
            raw=read_json(path);batches=backup_batches(raw)
            text='\n'.join(f"《{b['title']}》：{sum(d['kind']=='chapter' for d in b['docs'])}章，{sum(d['kind']=='reference' for d in b['docs'])}份资料，{sum(d['kind']=='draft' for d in b['docs'])}份草稿，{len(b['versions'])}份历史" for b in batches)
            if not messagebox.askokcancel('导入预览',text+'\n\n将恢复为本地新作品，原始备份完整保存。相同备份重复导入不会重复创建。',parent=self.root):return
            ids,fresh=self.lib.import_batches(batches,raw,digest(json.dumps(raw,ensure_ascii=False,sort_keys=True)));self.refresh_books(ids[0]);self.status.set('已导入本地资料库。' if fresh else '该备份已导入，已打开对应作品。')
        self.run(act)
    def number_candidates(self,candidates):
        """章号建议不等于确认；所有选择仅暂存，最终确认同步后才保存映射。"""
        saved=self.lib.book(self.book_id)['settings'].get('chapter_number_map',{})
        saved=saved if isinstance(saved,dict) else {}
        pending={};resolved=[];previous=None
        for raw in candidates:
            doc=dict(raw);key=doc.pop('_number_key',None)
            if doc['kind']=='chapter':
                n=doc.get('number')
                if n is None:
                    if not isinstance(key,str) or not key:raise LibraryError('无号章节缺少来源标识，请重新导入。')
                    n=pending.get(key,saved.get(key))
                    if type(n)!=int or not 1<=n<=99999:
                        suggestion=min(previous+1,99999) if previous is not None else 1
                        n=simpledialog.askinteger('确认导入章号',f"分卷：{doc.get('part','')}\n标题：{doc['title']}\n来源：{doc.get('source','')}\n请确认这是第几章（建议值不会自动采用）：",initialvalue=suggestion,minvalue=1,maxvalue=99999,parent=self.root)
                        if n is None:return None
                        if type(n)!=int or not 1<=n<=99999:raise LibraryError('章号须为 1—99999 的整数。')
                    pending[key]=n;doc['number']=n
                previous=n if type(n)==int and 1<=n<=99999 else None
            resolved.append(doc)
        return resolved,pending
    def preview_client_sync(self,candidates,binding,source_guard):
        if not self.book_id:raise LibraryError('请先选择作品。')
        if not self.unsaved():return
        resolved=self.number_candidates(candidates)
        if resolved is None:return
        candidates,number_map=resolved;book_id=self.book_id
        context=self.lib.make_sync_context(book_id,candidates,binding,'fresh-read-guard')
        plan=build_sync_plan(context)
        plan['heading']='客户端作品：'+binding['title']+' → 本地作品：'+self.lib.book(book_id)['title']
        def commit(decisions):
            if self.book_id!=book_id:raise LibraryError('当前作品已改变，请重新预览。')
            if not self.unsaved():return False
            n=self.lib.commit_sync(plan,decisions,source_guard,number_map)
            if n:self._invalidate_packet()
            self.refresh_docs();self.refresh_transfer_note()
            self.status.set(f'同步完成：{n}章有变化；暂缓章节保留原状。')
            return True
        return show_sync_conflicts(self.root,plan,commit)

    def preview_sync(self,candidates,folder=None, *, kind="auto", client_binding=None, source_guard=None):
        if client_binding:return self.preview_client_sync(candidates,client_binding,source_guard)
        if not self.book_id:raise LibraryError('请先新建一部作品。')
        if not self.unsaved():return
        resolved=self.number_candidates(candidates)
        if resolved is None:return
        candidates,number_map=resolved;book_id=self.book_id
        if client_binding:
            existing=self.lib.docs(book_id,'chapter')
            for candidate in candidates:
                linked=next((d for d in existing if d.get('client_chapter_id') and d['client_chapter_id']==candidate.get('client_chapter_id')),None)
                if linked and linked['number']!=candidate['number']:raise LibraryError('客户端章节章号与本地不一致，请先核对章号，避免重复同步。')
        plan=self.lib.preview_sync(book_id,candidates)
        if client_binding:
            for op in plan['ops']:
                if op['action']=='unchanged':
                    old=self.lib.doc(op['doc']['id'],book_id)
                    if any(old.get(k)!=op['doc'].get(k) for k in ('client_chapter_id','client_book_id','client_raw_content')):op['action']='updated'
        lines=[];remaining=120000;truncated=False
        for x in plan['ops']:
            doc=x['doc'];label=('正文 · 第'+str(doc['number'])+'章 · '+doc.get('part','')) if doc['kind']=='chapter' else ('资料 · '+LABELS.get(doc.get('type'),'其他资料'))
            header=('新增' if x['action']=='added' else '更新（保留旧版）' if x['action']=='updated' else '未变化')+' · '+label+' · '+doc['title']+' · '+str(len(doc['content']))+'字符'
            detail=''
            if x['action']=='added':detail='新增全文：\n'+doc['content']
            elif x['action']=='updated':
                old=self.lib.doc(doc['id'],book_id)
                detail='正文差异（- 原文，+ 新文）：\n'+'\n'.join(difflib.unified_diff(old['content'].splitlines(),doc['content'].splitlines(),fromfile='本地旧正文',tofile='待导入正文',lineterm=''))
                if old['content']==doc['content']:detail='正文未变；标题、分卷或资料属性有更新。'
                elif old['content'].splitlines()==doc['content'].splitlines():detail='正文字符相同，但换行或段落边界有变化；将保存导入文件的完整原文。'
            if len(detail)>remaining:detail=detail[:remaining];truncated=True
            remaining-=len(detail);lines.append(header+'\n'+detail)
        if truncated:lines.append('【预览过长，正文展示已截取；确认后保存完整原文，不截断保存。】')
        def commit():
            if self.book_id!=book_id:raise LibraryError('当前作品已改变，请重新预览同步。')
            if not self.unsaved():return False
            if source_guard:source_guard()
            patch={}
            if client_binding:patch['client_binding']=client_binding
            if folder:patch.update(watch_folder=str(folder),watch_signature=self.folder_signature(folder),watch_import_kind=kind)
            if number_map:
                saved=self.lib.book(book_id)['settings'].get('chapter_number_map',{})
                patch['chapter_number_map']={**(saved if isinstance(saved,dict) else {}),**number_map}
            n=self.lib.apply_sync(plan)
            if patch:self.lib.settings(book_id,patch)
            touched=any(op['action']!='unchanged' and op['doc']['id']==(self.packet or {}).get('target_id') for op in plan['ops'])
            if touched:self._invalidate_packet()
            self.refresh_docs();self.update_watch_note()
            self.status.set(f'同步完成：{n}份文稿有变化。删除的导出文件不会删除资料库内容。' if not touched else f'同步完成：{n}份文稿有变化。目标章正文已更新，原资料包已失效，请重新准备。')
        heading=('客户端作品：'+client_binding['title']+' → 本地作品：'+self.lib.book(book_id)['title']+'\n\n') if client_binding else ''
        self.preview_dialog('同步预览',heading+'\n\n'.join(lines),'确认同步',commit)
    def import_text(self):
        paths=filedialog.askopenfilenames(parent=self.root,title='选择章节或资料（可多选）',filetypes=[('正文与资料','*.txt *.md *.docx')])
        if paths:self.run(lambda:self.preview_sync(read_exports(paths,kind=IMPORT_KINDS[self.import_kind.get()],allow_unmapped=True)))
    def bind_folder(self):
        folder=filedialog.askdirectory(parent=self.root,title='选择这一本书的专用导出文件夹')
        if folder:self.run(lambda:self.preview_sync(folder_exports(folder,kind=IMPORT_KINDS[self.import_kind.get()],allow_unmapped=True),folder,kind=IMPORT_KINDS[self.import_kind.get()]))
    def sync_folder(self):
        def act():
            folder=self.lib.book(self.book_id)['settings'].get('watch_folder')
            if not folder:raise LibraryError('请先绑定这本书的导出文件夹。')
            kind=self.lib.book(self.book_id)['settings'].get('watch_import_kind','auto')
            self.preview_sync(folder_exports(folder,kind=kind,allow_unmapped=True),folder,kind=kind)
        self.run(act)
    def folder_signature(self,folder):
        root=Path(folder)
        if not root.is_dir():raise LibraryError('导出文件夹已不存在，请重新绑定。')
        paths=[p for p in root.rglob('*') if p.is_file() and not p.is_symlink() and p.suffix.lower() in {'.txt','.md','.docx'} and not p.name.startswith('~$')]
        if len(paths)>2000:raise LibraryError('导出目录过大，请按作品单独绑定。')
        return digest(json.dumps(sorted((str(p.relative_to(root)),p.stat().st_size,p.stat().st_mtime_ns) for p in paths)))
    def update_watch_note(self):
        if not self.book_id:return
        s=self.lib.book(self.book_id)['settings'];label=next((k for k,v in IMPORT_KINDS.items() if v==s.get('watch_import_kind','auto')),'自动识别');self.watch_note.set('导出文件夹（'+label+'）：'+s['watch_folder'] if s.get('watch_folder') else '尚未绑定导出文件夹')
    def watch_tick(self):
        try:
            if self.book_id:
                s=self.lib.book(self.book_id)['settings'];folder=s.get('watch_folder')
                if folder and self.folder_signature(folder)!=s.get('watch_signature'):self.watch_note.set('导出目录有变化，点击“预览并同步文件夹”更新。')
        except OSError:self.watch_note.set('导出目录暂不可访问，请重新绑定。')
        except LibraryError as e:self.watch_note.set(str(e))
        self.watch_job=self.root.after(60000,self.watch_tick)
    def capture_chapter(self):
        def act():
            if not self.book_id:raise LibraryError('请先新建作品。')
            text=self.clipboard_text()
            if not text.strip():raise LibraryError('剪贴板没有正文。')
            n=simpledialog.askinteger('从作家助手复制正文','这是第几章？',initialvalue=self.lib.doc(self.target_id)['number'] if self.target_id else 1,minvalue=1,maxvalue=99999,parent=self.root)
            if n is None:return
            old=next((d for d in self.lib.docs(self.book_id,'chapter') if d['number']==n),None)
            title=simpledialog.askstring('章节标题','标题（可以包含章号）：',initialvalue=old['title'] if old else f'第{n}章',parent=self.root)
            if not title:return
            part=simpledialog.askstring('所属分卷','所属分卷名称：',initialvalue=old.get('part','第一部分') if old else '第一部分',parent=self.root)
            if part is None:return
            candidate=dict(kind='chapter',title=title,number=n,content=text,part=part,source='作者从作家助手剪贴板导入',status='imported')
            self.preview_sync([candidate])
        self.run(act)
    def on_ref(self,_=None):
        index=self.ref_pick.current()
        if index<0:return
        wanted=self.refs[index]['id']
        if self.ref_id and self.ref_changed():
            if not self.confirm_ref():
                self.ref_pick.current(next((i for i,r in enumerate(self.refs) if r['id']==self.ref_id),0));return
        d=self.lib.doc(wanted,self.book_id);self.show_ref(d)
    def show_ref(self,d):
        self.ref_id=d['id'];self.ref_revision=d['revision'];self.ref_title.set(d['title']);self.ref_type.set(LABELS.get(d.get('type'),'其他资料'));self.ref_part.set(d.get('part',''));self.ref_through.set('' if d.get('through') is None else str(d['through']));self.ref_confirmed.set(d.get('confirmed',False));self.set_text(self.ref_editor,d['content']);self.ref_baseline=self.ref_value()
    def ref_value(self):return json.dumps([self.ref_title.get(),self.ref_type.get(),self.ref_part.get(),self.ref_through.get(),self.ref_confirmed.get(),self.text(self.ref_editor)],ensure_ascii=False)
    def ref_changed(self):return bool(self.ref_id and self.ref_value()!=self.ref_baseline)
    def confirm_ref(self):
        answer=messagebox.askyesnocancel('资料有未保存修改','是否保存当前资料？',parent=self.root)
        if answer is None:return False
        if answer:return bool(self.save_ref())
        return True
    def new_ref(self):
        if not self.book_id:return
        if self.ref_changed() and not self.confirm_ref():return
        title=simpledialog.askstring('新建资料','资料标题：',parent=self.root)
        if title:
            d=self.run(lambda:self.lib.save(dict(id=uid('ref'),kind='reference',book_id=self.book_id,title=title,content='',type='other',through=None,confirmed=False,source='作者本地资料',revision=-1)))
            if d:self.refresh_docs();self.show_ref(d)
    def save_ref(self):
        def act():
            if not self.ref_id:raise LibraryError('先选择或新建一份资料。')
            old=self.lib.doc(self.ref_id,self.book_id);through=int(self.ref_through.get()) if self.ref_through.get().strip() else None
            if through is not None and not 0<=through<=99999:raise LibraryError('覆盖章号须为 0—99999。')
            type_=next(k for k,v in LABELS.items() if v==self.ref_type.get())
            d=self.lib.save({**old,'revision':self.ref_revision,'title':self.ref_title.get().strip(),'content':self.text(self.ref_editor),'type':type_,'part':self.ref_part.get().strip(),'through':through,'confirmed':self.ref_confirmed.get()})
            self.refresh_docs();self.show_ref(d);self.status.set('资料已保存，旧版本保留。');return True
        return self.run(act)
    def save_settings(self):
        def act():
            if not self.book_id:raise LibraryError('请先选择作品。')
            patch={k:self.text(w) for k,w in self.settings_vars.items()};patch['goal']=self.text(self.goal);self.lib.settings(self.book_id,patch);self.status.set('本书写作规则已保存。')
        return self.run(act)
    def prepare(self,draft_id=None):
        def act():
            if not self.target_id:raise LibraryError('请先新建或导入并选择一个章节。')
            if self.chapter_changed() and not self.confirm_chapter():return
            if self.ref_changed() and not self.confirm_ref():return
            self.save_settings();mode=next(k for k,v in MODES.items() if v==self.mode.get())
            self.packet=build_packet(self.lib,self.book_id,self.target_id,self.text(self.goal),mode,int(self.recent.get()),int(self.length.get()),draft_id=draft_id)
            if draft_id:self.packet['draft_id']=draft_id
            self.packet_revision=self.lib.doc(self.packet['target_id'],self.book_id)['revision']
            self.packet_draft_revision=self.lib.doc(draft_id,self.book_id)['revision'] if draft_id else None
            self.set_text(self.packet_text,self.packet['text'],True);self.packet_info.set(f"{self.packet['chars']:,}字符 · {len(self.packet['source_numbers'])}章完整正文 · {len(self.packet['reference_ids'])}份资料 · {len(self.packet['warnings'])}项待核对（详见资料包）");self.tabs.select(self.writing_tab);self.status.set('资料包已准备，请预览后复制给 AI。');return True
        return self.run(act)
    def clipboard_text(self):
        try:return self.root.clipboard_get()
        except tk.TclError as e:raise LibraryError('剪贴板没有可读的文字。请先在作家助手复制正文，或复制 AI 返回内容。') from e
    def copy(self,text):
        def act():
            if not text.strip():raise LibraryError('没有可复制的内容。')
            write_system_clipboard(text)
            self.status.set(f'已复制 {len(text):,}字符到系统剪贴板。')
        return self.run(act)
    def copy_packet(self):
        if self.prepare((self.packet or {}).get('draft_id')):self.copy(self.packet['text'])
    def export_packet(self):
        if self.prepare((self.packet or {}).get('draft_id')):self.export_text(self.packet['text'],'续写资料包.txt')
    def export_text(self,text,name):
        p=filedialog.asksaveasfilename(parent=self.root,initialfile=name,defaultextension='.txt',filetypes=[('文本','*.txt')])
        if p:
            def act():
                Path(p).write_text(text,encoding='utf-8-sig');self.status.set('已导出：'+p)
            self.run(act)
    def export_response(self):self.export_text(self.text(self.response),'AI待核对草稿.txt')
    def paste_response(self):
        def act():
            text=self.clipboard_text()
            if self.text(self.response)!=self.saved_response and self.text(self.response).strip():
                if not messagebox.askokcancel('替换返回内容','当前输入尚未存为草稿。确认替换？',parent=self.root):return
            self.draft_id=None;self.saved_response='';self.set_text(self.response,text);self.tabs.select(self.drafts_tab)
        self.run(act)
    def clear_response(self):
        if self.text(self.response)!=self.saved_response and self.text(self.response).strip():
            if not self.confirm_response():return
        self.draft_id=None;self.saved_response='';self.set_text(self.response,'');self.draft_pick.set('')
    def save_response(self):
        def act():
            if not self.target_id:raise LibraryError('先选择该草稿对应的章节。')
            stale=self._packet_stale_reason()
            if stale:raise LibraryError(stale+'；请重新准备资料包后再保存这份返回，避免把返回绑定到别的章节或过时正文。')
            if self.draft_id:
                old=self.lib.doc(self.draft_id,self.book_id);d=self.lib.save({**old,'revision':self.draft_revision,'content':self.text(self.response)})
            else:
                d=self.lib.save_draft(self.book_id,self.target_id,self.packet['mode'],self.text(self.response),self.packet)
            self.draft_id=d['id'];self.draft_revision=d['revision'];self.saved_response=d['content'];self.refresh_docs();self.status.set('已保存独立草稿，正文没有改变。');return True
        return self.run(act)
    def confirm_response(self):
        answer=messagebox.askyesnocancel('AI 返回尚未保存','是否存为独立草稿？',parent=self.root)
        if answer is None:return False
        if answer:return bool(self.save_response())
        return True
    def on_draft(self,_=None):
        index=self.draft_pick.current()
        if index<0:return
        wanted=self.drafts[index]['id']
        if self.text(self.response)!=self.saved_response and self.text(self.response).strip():
            if not self.confirm_response():
                if self.draft_id:self.draft_pick.current(next((i for i,d in enumerate(self.drafts) if d['id']==self.draft_id),0))
                else:self.draft_pick.set('')
                return
        if self.chapter_changed() and not self.confirm_chapter():
            if self.draft_id:self.draft_pick.current(next((i for i,d in enumerate(self.drafts) if d['id']==self.draft_id),0))
            else:self.draft_pick.set('')
            return
        d=self.lib.doc(wanted,self.book_id);self.draft_id=d['id'];self.draft_revision=d['revision'];self.saved_response=d['content'];self.set_text(self.response,d['content'])
        if self.chapters.exists(d.get('target_id','')):self.chapters.selection_set(d['target_id']);self.show_chapter(d['target_id'])
    def check_draft(self):
        if self.text(self.response)!=self.saved_response or not self.draft_id:
            if not self.save_response():return
        self.mode.set(MODES['check']);self.prepare(self.draft_id)
    def apply_memory(self):
        def act():
            if self.text(self.response)!=self.saved_response or not self.draft_id:
                if not self.save_response():return
            stale=self._packet_stale_reason()
            if stale:raise LibraryError(stale+'；为避免把记忆写错作品或误用旧来源，请重新准备“整理人物与伏笔”资料包。')
            draft=self.lib.doc(self.draft_id,self.book_id)
            if draft.get('mode')!='memory':raise LibraryError('请先选择“整理人物与伏笔”准备资料包，再保存对应 JSON 返回。')
            refs=memory_proposal(draft['content']);preview='\n\n'.join(f"【{LABELS[r['type']]}】{r['title']} · 覆盖至第{r['throughChapter']}章 · 来源 {r['sources']}\n{r['content']}" for r in refs)
            def commit():
                n=self.lib.apply_memory(self.draft_id,refs);self.refresh_docs();self.status.set(f'作者已确认 {n}份记忆资料更新，旧资料保留版本。')
            self.preview_dialog('核对记忆更新',preview,'确认写入本地资料库',commit)
        self.run(act)
    def preview_dialog(self,title,text,button,commit):
        win=tk.Toplevel(self.root);win.title(title);win.geometry('760x560');win.transient(self.root);win.grab_set();f=ttk.Frame(win,padding=14);f.pack(fill='both',expand=True)
        ttk.Label(f,text=title,style='Title.TLabel').pack(anchor='w');w=self.box(f,readonly=True);w.pack(fill='both',expand=True,pady=10);self.set_text(w,text,True)
        def done():
            try:
                if commit() is not False:win.destroy()
            except (LibraryError,OSError,ValueError,KeyError,TypeError) as e:messagebox.showerror('未写入',str(e),parent=win)
        row=self.toolbar(f);ttk.Button(row,text='取消',command=win.destroy).pack(side='right');ttk.Button(row,text=button,style='Accent.TButton',command=done).pack(side='right',padx=8)
    def show_versions(self):
        def act():
            if not self.target_id:raise LibraryError('先选择一个章节。')
            vs=self.lib.versions(self.target_id)
            if not vs:messagebox.showinfo('本地旧版本','本章尚无本地修改历史。导入前的原始备份也保存在资料库中。',parent=self.root);return
            win=tk.Toplevel(self.root);win.title('本地旧版本（可复制或导出）');win.geometry('800x580');f=ttk.Frame(win,padding=12);f.pack(fill='both',expand=True);pick=ttk.Combobox(f,state='readonly',values=[v['saved_at'][:19]+' · '+str(len(v['doc']['content']))+'字符' for v in vs]);pick.pack(fill='x');body=self.box(f,readonly=True);body.pack(fill='both',expand=True,pady=10)
            def choose(_=None):self.set_text(body,vs[pick.current()]['doc']['content'],True)
            pick.bind('<<ComboboxSelected>>',choose);pick.current(0);choose();row=self.toolbar(f);ttk.Button(row,text='复制旧正文',command=lambda:self.copy(self.text(body))).pack(side='left');ttk.Button(row,text='导出旧正文',command=lambda:self.export_text(self.text(body),'旧正文.txt')).pack(side='left',padx=5)
        self.run(act)
    def export_backup(self):
        if not self.unsaved():return
        if self.book_id:self.save_settings()
        p=filedialog.asksaveasfilename(parent=self.root,initialfile='作家助手AI辅助-完整备份.json',defaultextension='.json',filetypes=[('JSON','*.json')])
        if p:
            def act():self.lib.backup(p);self.status.set('全部作品、资料、草稿和本地历史已备份：'+p)
            self.run(act)
    def open_client(self):
        def act():
            if not CLIENT.exists():raise LibraryError('未找到默认客户端路径，请从桌面打开作家助手。')
            subprocess.Popen([str(CLIENT)],cwd=CLIENT.parent)
        self.run(act)
    def unsaved(self):
        if self.text(self.response)!=self.saved_response and self.text(self.response).strip():
            if not self.confirm_response():return False
        if self.chapter_changed() and not self.confirm_chapter():return False
        if self.ref_changed() and not self.confirm_ref():return False
        return True
    def close(self):
        if not self.unsaved():return
        if self.book_id:self.save_settings()
        try:
            self._capture_recovery();self._stop_watch()
        except (OSError,LibraryError) as exc:
            self.status.set(str(exc));messagebox.showerror('尚未关闭',str(exc),parent=self.root)
            if not self.recovery_job:self.recovery_job=self.root.after(250,self._recovery_tick)
            return
        self.lib.close();self.root.destroy()
