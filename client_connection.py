"""Author-triggered, read-only client connection. No client launch or writes."""
import json
import queue
import threading
import tkinter as tk
from tkinter import ttk, simpledialog

from library import LibraryError, digest
import client_reader


def snapshot_fingerprint(snapshot):
    rows = [{k: d.get(k) for k in ('client_chapter_id', 'client_book_id', 'title', 'part', 'number', 'content', 'client_raw_content')}
            for d in snapshot['chapters']]
    return digest(json.dumps(dict(book=snapshot['id'],title=snapshot['title'],rows=rows), ensure_ascii=False, sort_keys=True))


class ClientConnectionMixin:
    def _client_job(self, owner, work, done):
        """Only the main thread touches Tk. Closing a selector discards its result."""
        mailbox = queue.Queue()
        def run():
            try: mailbox.put((True, work()))
            except Exception as exc: mailbox.put((False, exc))
        threading.Thread(target=run, daemon=True).start()
        def poll():
            try:
                if not owner.winfo_exists(): return
                ok, result = mailbox.get_nowait()
            except queue.Empty:
                owner.after(100, poll)
                return
            except tk.TclError:
                return
            if ok: self.run(lambda: done(result))
            else: self.run(lambda: _raise(result))
        owner.after(100, poll)

    def connect_client(self):
        if not self.book_id:
            self.run(lambda: _raise(LibraryError('请先新建或选择本地作品。')))
            return
        if not self.unsaved(): return
        target = self.book_id
        win = tk.Toplevel(self.root)
        win.title('直接连接作家助手')
        win.geometry('600x310')
        win.transient(self.root)
        win.grab_set()
        frame = ttk.Frame(win, padding=16)
        frame.pack(fill='both', expand=True)
        ttk.Label(frame, text='接入到本地作品：' + self.lib.book(target)['title']).pack(anchor='w')
        ttk.Label(frame, text='读取客户端已保存在本机的章节，随后预览确认；不需要导出文件。', wraplength=560).pack(anchor='w', pady=8)
        account_pick = ttk.Combobox(frame, state='readonly')
        account_pick.pack(fill='x')
        book_pick = ttk.Combobox(frame, state='readonly')
        book_pick.pack(fill='x', pady=8)
        note = tk.StringVar(value='正在识别本机账号…')
        ttk.Label(frame, textvariable=note, wraplength=560).pack(anchor='w')
        accounts, books = [], []
        generation = [0]
        def load_books(_=None):
            if account_pick.current() < 0: return
            generation[0] += 1
            expected = generation[0]
            account = accounts[account_pick.current()]
            books.clear()
            book_pick.set('')
            book_pick['values'] = []
            note.set('正在读取作品目录…')
            def loaded(rows):
                if expected != generation[0]: return
                books.extend(rows)
                book_pick['values'] = [b['title'] + ' · ' + str(b['id'])[-6:] for b in rows]
                if rows: book_pick.current(0)
                note.set('请选择整部作品，然后预览章节。' if rows else '此账号没有可读取的本地作品。')
            self._client_job(win, lambda: client_reader.list_books(account['db_path'], account['user_id']), loaded)
        def set_accounts(rows):
            accounts[:] = rows
            account_pick['values'] = [a['label'] for a in rows]
            if rows:
                account_pick.current(0)
                load_books()
            else: note.set('未自动识别账号。可点击“填写账号 ID”进行一次连接配置；无需密码。')
        def manual():
            value = simpledialog.askstring('作家账号 ID', '填写客户端账号的 ywGuid（数字账号 ID，不是手机号或密码）：', parent=win)
            if value:
                self._client_job(win, lambda: [client_reader.find_account(value.strip())], set_accounts)
        def preview():
            if account_pick.current() < 0 or book_pick.current() < 0: return
            if self.book_id != target:
                self.run(lambda: _raise(LibraryError('本地作品已改变，请重新连接。')))
                return
            account = dict(accounts[account_pick.current()])
            book = dict(books[book_pick.current()])
            note.set('正在读取已保存正文…')
            def loaded(snapshot):
                if self.book_id != target:
                    self.run(lambda: _raise(LibraryError('本地作品已改变，请重新连接。')))
                    return
                win.destroy()
                self._preview_client_snapshot(account, book['id'], snapshot)
            self._client_job(win, lambda: client_reader.read_book(account['db_path'], account['user_id'], book['id']), loaded)
        account_pick.bind('<<ComboboxSelected>>', load_books)
        row = ttk.Frame(frame)
        row.pack(side='bottom', fill='x')
        ttk.Button(row, text='填写账号 ID', command=manual).pack(side='left')
        ttk.Button(row, text='取消', command=win.destroy).pack(side='right')
        ttk.Button(row, text='预览整部作品', command=preview).pack(side='right', padx=6)
        self._client_job(win, client_reader.discover_accounts, set_accounts)

    def _preview_client_snapshot(self, account, source_book_id, snapshot):
        if snapshot.get('missing'):
            raise LibraryError('客户端有未缓存的章节正文，请在客户端下载/打开保存后重试。')
        if not snapshot['chapters']:
            raise LibraryError('该作品没有可读取的已保存章节。')
        current = self.lib.docs(self.book_id, 'chapter')
        for candidate in snapshot['chapters']:
            linked = next((d for d in current if d.get('client_chapter_id') and d['client_chapter_id'] == candidate.get('client_chapter_id')), None)
            if linked and candidate.get('number') is not None and linked['number'] != candidate['number']:
                raise LibraryError('同一客户端章节的章号与本地不一致，请先核对本地章号，避免同步成重复章节。')
        before = snapshot_fingerprint(snapshot)
        binding = dict(db_path=account['db_path'], user_id=account['user_id'], book_id=source_book_id,
                       title=snapshot['title'])
        def guard():
            latest = client_reader.read_book(binding['db_path'], binding['user_id'], binding['book_id'])
            if latest.get('missing') or snapshot_fingerprint(latest) != before:
                raise LibraryError('作家助手正文或章节目录在预览后已改变，请重新读取并核对。')
        self.preview_sync(snapshot['chapters'], client_binding=binding, source_guard=guard)

    def sync_client(self):
        if not self.book_id:
            self.run(lambda: _raise(LibraryError('请先选择本地作品。')))
            return
        binding = self.lib.book(self.book_id)['settings'].get('client_binding')
        if not isinstance(binding, dict):
            self.connect_client()
            return
        if not self.unsaved(): return
        target = self.book_id
        def loaded(snapshot):
            if self.book_id != target:
                self.status.set('读取期间切换了作品，请在目标作品重新同步。')
                return
            self.run(lambda: self._preview_client_snapshot(binding, binding['book_id'], snapshot))
        self.status.set('正在读取作家助手已保存章节…')
        self._client_job(self.root,
                         lambda: client_reader.read_book(binding['db_path'], binding['user_id'], binding['book_id']), loaded)


def _raise(exc):
    if isinstance(exc, (LibraryError, OSError, ValueError)): raise exc
    raise LibraryError('客户端读取失败，请核对安装版本和本机账号。') from exc
