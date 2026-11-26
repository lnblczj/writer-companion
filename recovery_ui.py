"""Recovery preview only: restoring never writes the official chapter."""
import tkinter as tk
from tkinter import ttk, messagebox
from writing_state import snapshot


class RecoveryDialog(tk.Toplevel):
    def __init__(self, parent, rows, get_current, on_restore, on_discard):
        super().__init__(parent)
        self.title('恢复未保存的编辑')
        self.geometry('1000x650')
        self.transient(parent)
        self.rows = snapshot(rows)
        self.get_current, self.on_restore, self.on_discard = get_current, on_restore, on_discard
        self.selected = None
        self.pick = ttk.Combobox(self, state='readonly', values=[
            f"{r['book_id']} / {r['snapshot'].get('title','')} · {r['saved_at']} · 会话 {r['session_id'][:8]}" for r in rows])
        self.pick.pack(fill='x', padx=12, pady=8)
        self.pick.bind('<<ComboboxSelected>>', self.choose)
        self.info = tk.StringVar()
        ttk.Label(self, textvariable=self.info, wraplength=950).pack(fill='x', padx=12)
        self.version = ttk.Combobox(self, state='readonly', values=['最新恢复稿', '上一完整恢复稿'])
        self.version.pack(anchor='w', padx=12, pady=6)
        self.version.bind('<<ComboboxSelected>>', self.load_version)
        metadata = ttk.Frame(self)
        metadata.pack(fill='x', padx=12)
        self.fields = {}
        for name, label in [('number','章号'),('title','标题'),('part','分卷')]:
            ttk.Label(metadata, text=label).pack(side='left')
            variable = tk.StringVar()
            self.fields[name] = variable
            ttk.Entry(metadata, textvariable=variable, width=10 if name=='number' else 25).pack(side='left', padx=5)
        panels = ttk.Panedwindow(self, orient='horizontal')
        panels.pack(fill='both', expand=True, padx=12, pady=8)
        self.current_text = self._text_panel(panels, '当前正式版本（只读）')
        self.editor = self._text_panel(panels, '恢复内容／人工合并（不会自动正式保存）')
        actions = ttk.Frame(self)
        actions.pack(fill='x', padx=12, pady=12)
        ttk.Button(actions, text='恢复到编辑器', command=self.restore).pack(side='left')
        ttk.Button(actions, text='丢弃此会话恢复稿', command=self.discard).pack(side='left', padx=8)
        ttk.Button(actions, text='暂不处理', command=self.destroy).pack(side='right')
        if self.rows:
            self.pick.current(0)
            self.choose()
        else:
            self.info.set('没有待恢复的编辑。')

    @staticmethod
    def _text_panel(parent, label):
        frame = ttk.Frame(parent)
        parent.add(frame, weight=1)
        ttk.Label(frame, text=label).pack(anchor='w')
        text = tk.Text(frame, wrap='word', undo=True)
        scroll = ttk.Scrollbar(frame, command=text.yview)
        text.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right', fill='y')
        text.pack(fill='both', expand=True)
        return text

    @staticmethod
    def _set(text, content, readonly=False):
        text.configure(state='normal')
        text.delete('1.0','end')
        text.insert('1.0',content)
        if readonly:
            text.configure(state='disabled')

    def choose(self, event=None):
        index = self.pick.current()
        if index < 0 or index >= len(self.rows):
            return
        self.selected = self.rows[index]
        try:
            self.current_doc = snapshot(self.get_current(self.selected))
        except Exception as exc:
            self.current_doc = None
            self.info.set('无法读取正式版本：'+str(exc))
            self._set(self.current_text, '', True)
            return
        row = self.selected
        conflict = self.current_doc['revision'] != row['base_revision']
        self.info.set(('正式版本已改变，请比较两栏并人工合并。' if conflict else '恢复只装载到编辑器，确认后仍需正式保存。') +
                      f" 起始版本 {row['base_revision']}；当前版本 {self.current_doc['revision']}；编辑序号 {row['edit_seq']}。")
        current = self.current_doc
        self._set(self.current_text, f"第{current['number']}章 {current['title']}\n分卷：{current.get('part','')}\n\n{current['content']}", True)
        self.version['values'] = ['最新恢复稿','上一完整恢复稿'] if row.get('previous') else ['最新恢复稿']
        self.version.current(0)
        self.load_version()

    def load_version(self, event=None):
        if not self.selected:
            return
        doc = self.selected.get('previous') if self.version.current()==1 else self.selected['snapshot']
        if not doc:
            return
        self.edit_doc = snapshot(doc)
        for name, variable in self.fields.items():
            variable.set(str(doc.get(name,'')))
        self._set(self.editor,doc['content'])

    def edited_doc(self):
        doc = snapshot(self.edit_doc)
        doc.update({name: variable.get() for name,variable in self.fields.items()})
        doc['content'] = self.editor.get('1.0','end-1c')
        return doc

    def restore(self):
        if self.selected is None or self.current_doc is None:
            return False
        try:
            # Callback must recheck current revision before changing editor buffers.
            row = snapshot(self.selected)
            row['preview_revision'] = self.current_doc['revision']
            result = self.on_restore(row, self.edited_doc())
            if result is False:
                return False
            self.destroy()
            return True
        except Exception as exc:
            messagebox.showerror('未恢复',str(exc),parent=self)
            return False

    def discard(self):
        if self.selected is None:
            return False
        if not messagebox.askokcancel('丢弃恢复稿','只丢弃所选会话的此章恢复稿（含上一完整版本），不会修改正式正文。',parent=self):
            return False
        try:
            if self.on_discard(snapshot(self.selected)) is False:
                return False
            self.destroy()
            return True
        except Exception as exc:
            messagebox.showerror('未丢弃',str(exc),parent=self)
            return False


def show_recovery(parent, rows, get_current, on_restore, on_discard):
    """get_current(row)->formal doc; callbacks returning False leave preview intact."""
    return RecoveryDialog(parent, rows, get_current, on_restore, on_discard)
