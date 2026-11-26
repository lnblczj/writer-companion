"""The initial watcher must be cancellable before its first tick."""
import tempfile
import tkinter as tk
import unittest
from pathlib import Path

from library import Library
from ui import Companion


class WatchLifecycleTests(unittest.TestCase):
    def test_close_before_first_tick_cancels_pending_callback(self):
        with tempfile.TemporaryDirectory() as folder:
            library = Library(Path(folder) / 'test.sqlite3')
            library.create_book('定时器测试')
            root = tk.Tk()
            root.withdraw()
            app = Companion(root, library, folder)
            try:
                pending = root.tk.call('after', 'info')
                self.assertIn(app.watch_job,pending)
                self.assertIn(app.recovery_job,pending)
                app.close()
                self.assertFalse(root.tk.call('after', 'info'))
            finally:
                library.close()
                try:
                    root.destroy()
                except tk.TclError:
                    pass
