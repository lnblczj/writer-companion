"""Tk three-way review; callers own validation and atomic storage."""
import difflib
import tkinter as tk
from tkinter import ttk
from library import LibraryError
from writing_state import snapshot
from sync_conflicts import STATUS_LABELS, ACTION_LABELS


class SyncConflictDialog(tk.Toplevel):
    def __init__(self, parent, plan, on_commit):
        super().__init__(parent)
        self.title('客户端同步核对')
        self.geometry('1060x760')
        self.plan = snapshot(plan)
        self.entries = self.plan['entries']
        self.on_commit = on_commit
        self.decisions = {}
        self.buffers = {}
        self.index = None
        self.error = tk.StringVar(self)
        self.action = tk.StringVar(self)
        self.associate = tk.BooleanVar(self)
        self.fields = {k: tk.StringVar(self) for k in ('number', 'title', 'part')}
        self.protocol('WM_DELETE_WINDOW', self.cancel)
        self.transient(parent)
        ttk.Label(self, text=plan.get('heading','客户端同步核对'), wraplength=1000).pack(anchor='w', padx=10, pady=4)
        ttk.Label(self, text='逐章核对后确认；暂不处理不会推进基线。客户端未返回的章节保留。').pack(anchor='w', padx=10, pady=6)
        self.listbox = tk.Listbox(self, height=7, exportselection=False)
        self.listbox.pack(fill='x', padx=10)
        for e in self.entries:
            d = e.get('local') or e.get('remote') or {}
            self.listbox.insert('end', f"第{d.get('number', '?')}章 {d.get('title', '')} · {STATUS_LABELS[e['status']]}" + (' · 来源格式变化' if e['format_changed'] else ''))
            self.decisions[e['entry_id']] = {'action': e['default_action']}
            seed = e.get('local') or e.get('association_candidate') or e.get('remote') or {}
            self.buffers[e['entry_id']] = {k: seed.get(k, '') for k in ('number', 'title', 'part', 'content')}
        self.listbox.bind('<<ListboxSelect>>', self._select)
        self.tabs = ttk.Notebook(self)
        self.tabs.pack(fill='both', expand=True, padx=10, pady=5)
        self.views = {}
        for key, label in [('base', 'B 上次客户端基线'), ('local', 'L 本地正式版本'), ('remote', 'R 本次客户端版本'), ('diff', 'L / R 差异')]:
            frame = ttk.Frame(self.tabs)
            self.tabs.add(frame, text=label)
            box = tk.Text(frame, wrap='word')
            scroll = ttk.Scrollbar(frame, command=box.yview)
            box.configure(yscrollcommand=scroll.set)
            scroll.pack(side='right', fill='y'); box.pack(fill='both', expand=True)
            self.views[key] = box
        merge = ttk.Frame(self.tabs)
        self.tabs.add(merge, text='手动合并缓冲')
        row = ttk.Frame(merge); row.pack(fill='x')
        for key, label in [('number', '章号'), ('title', '标题'), ('part', '分卷')]:
            ttk.Label(row, text=label).pack(side='left')
            ttk.Entry(row, textvariable=self.fields[key], width=8 if key == 'number' else 23).pack(side='left', fill='x', expand=key != 'number')
        self.merge_body = tk.Text(merge, wrap='word')
        scroll = ttk.Scrollbar(merge, command=self.merge_body.yview)
        self.merge_body.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right', fill='y'); self.merge_body.pack(fill='both', expand=True)
        self.association = ttk.Checkbutton(self, text='我已核对：将此客户端章节关联到同章号本地候选（见 L 页）', variable=self.associate)
        self.association.pack(anchor='w', padx=10)
        row = ttk.Frame(self); row.pack(fill='x', padx=10)
        ttk.Label(row, text='处理方式').pack(side='left')
        self.chooser = ttk.Combobox(row, textvariable=self.action, state='readonly', width=20)
        self.chooser.pack(side='left')
        ttk.Label(self, textvariable=self.error, foreground='#a02020', wraplength=1000).pack(fill='x', padx=10, pady=5)
        buttons = ttk.Frame(self); buttons.pack(fill='x', padx=10, pady=8)
        ttk.Button(buttons, text='取消整批', command=self.cancel).pack(side='right')
        self.commit_button = ttk.Button(buttons, text='确认所选处理', command=self.submit)
        self.commit_button.pack(side='right', padx=8)
        if self.entries:
            self.listbox.selection_set(0); self.select_entry(0)

    def _select(self, _event=None):
        selection = self.listbox.curselection()
        if selection:
            self.select_entry(selection[0])

    def _stash(self):
        if self.index is None:
            return
        e = self.entries[self.index]; key = e['entry_id']
        actions = {v: k for k, v in ACTION_LABELS.items()}
        choice = {'action': actions.get(self.action.get())}
        if self.associate.get() and e.get('association_candidate'):
            choice['associate_id'] = e['association_candidate']['id']
        self.decisions[key] = choice
        self.buffers[key] = {k: v.get() for k, v in self.fields.items()}
        self.buffers[key]['content'] = self.merge_body.get('1.0', 'end-1c')

    def select_entry(self, index):
        self._stash()
        self.index = index
        e = self.entries[index]; key = e['entry_id']
        for field, widget in self.views.items():
            doc = e.get(field)
            if field == 'local' and doc is None and e.get('association_candidate'):
                doc = e['association_candidate']
                prefix = '【仅关联候选，尚未绑定】\n'
            else:
                prefix = ''
            text = (prefix + f"章号：{doc.get('number')}\n标题：{doc.get('title', '')}\n分卷：{doc.get('part', '')}\n\n" + doc.get('content', '')) if doc else '无此版本；不根据缺失推定删除。'
            if field == 'diff':
                left = e.get('local') or e.get('association_candidate') or {}
                right = e.get('remote') or {}
                metadata = '\n'.join(f"{k}：{left.get(k)!r} → {right.get(k)!r}" for k in ('number', 'title', 'part') if left.get(k) != right.get(k))
                delta = ''.join(difflib.unified_diff(left.get('content', '').splitlines(keepends=True), right.get('content', '').splitlines(keepends=True), fromfile='本地 L', tofile='客户端 R'))
                text = metadata + '\n\n' + (delta or '正文相同。')
            widget.configure(state='normal'); widget.delete('1.0', 'end'); widget.insert('1.0', text); widget.configure(state='disabled')
        self.chooser.configure(values=[ACTION_LABELS[a] for a in e['allowed_actions']])
        self.action.set(ACTION_LABELS.get(self.decisions[key]['action'], ''))
        self.associate.set(bool(self.decisions[key].get('associate_id')))
        self.association.configure(state='normal' if e.get('association_candidate') else 'disabled')
        for k, v in self.fields.items(): v.set(str(self.buffers[key][k]))
        self.merge_body.delete('1.0', 'end'); self.merge_body.insert('1.0', self.buffers[key]['content'])

    def collect_decisions(self):
        self._stash()
        result = {}
        for e in self.entries:
            if e['remote'] is None:
                continue
            key = e['entry_id']; choice = dict(self.decisions[key]); action = choice['action']
            if action not in e['allowed_actions']:
                raise LibraryError('请逐章明确处理方式，或选择暂不处理。')
            if e.get('association_candidate') and not choice.get('associate_id') and action != 'defer':
                raise LibraryError('同章号已存在，请明确确认关联候选，或暂不处理；不能新增重号章节。')
            if action == 'merge':
                merged = dict(self.buffers[key])
                try: merged['number'] = int(merged['number'])
                except (ValueError, TypeError): raise LibraryError('合并章号须为整数。')
                if not 1 <= merged['number'] <= 99999 or not merged['title'].strip():
                    raise LibraryError('合并章号须为 1—99999，标题不能为空。')
                choice['merged'] = merged
            result[key] = choice
        return result

    def submit(self):
        try:
            decisions = self.collect_decisions()
            if self.on_commit(decisions) is False:
                self.error.set('本次未提交，选择与合并文本已保留。')
                return False
        except Exception as exc:
            self.error.set(str(exc))
            return False
        self.destroy()
        return True

    def cancel(self):
        self.destroy()


def show_sync_conflicts(parent, plan, on_commit):
    return SyncConflictDialog(parent, plan, on_commit)
