from __future__ import annotations
import argparse,json,sys,traceback,os
from pathlib import Path
from library import Library,read_json,digest,atomic_json,now
from imports import backup_batches
from version import APP_VERSION


def bootstrap(lib,home):
    if lib.books():return
    snapshot=Path(home)/'migration'/'原工作台迁移快照.json'
    if snapshot.exists():
        raw=read_json(snapshot);batches=backup_batches(raw)
        lib.import_batches(batches,raw,digest(json.dumps(raw,ensure_ascii=False,sort_keys=True)))
        for b in lib.books():
            lib.settings(b['id'],{'source_note':'已迁入原工作台第1—16章与7份资料的历史快照。请用作家助手最新导出更新；第12—16章题名据摘要恢复，请核对。'})
    else:lib.create_book('我的新作品')


def main():
    parser=argparse.ArgumentParser(description='作家助手 AI 辅助：本地资料库与上下文准备')
    parser.add_argument('--data-dir',type=Path,help='自定义本地资料目录（测试使用独立目录）')
    parser.add_argument('--self-check',action='store_true',help='只验证运行环境和本地数据库，不打开窗口')
    parser.add_argument('--smoke-ui',action='store_true',help='在独立测试目录启动窗口后自动关闭')
    args=parser.parse_args()
    if args.smoke_ui and not args.data_dir:parser.error('--smoke-ui requires an isolated --data-dir')
    home=Path(__file__).resolve().parent;data=args.data_dir or home/'data'
    lib=Library(data/'library.sqlite3')
    if not args.data_dir:bootstrap(lib,home)
    if args.self_check:
        import tkinter
        print(json.dumps({'ok':True,'version':APP_VERSION,'python':sys.version.split()[0],'tk':tkinter.TkVersion,'books':len(lib.books()),'library':str(lib.path)},ensure_ascii=False));lib.close();return
    import tkinter as tk
    from ui import Companion
    root=tk.Tk();app=Companion(root,lib,home);root.update_idletasks();atomic_json(data/'运行状态.json',dict(ready=True,pid=os.getpid(),title=root.title(),startedAt=now(),library=str(lib.path)))
    if args.smoke_ui:root.after(1500,root.destroy)
    root.mainloop()
    if args.smoke_ui:lib.close();atomic_json(data/'运行状态.json',dict(ready=True,smokePassed=True,pid=os.getpid(),closedAt=now()))

if __name__=='__main__':
    try:main()
    except Exception:
        log=Path(__file__).resolve().parent/'logs';log.mkdir(exist_ok=True);(log/'startup-error.txt').write_text(traceback.format_exc(),encoding='utf-8')
        try:
            import tkinter as tk
            from tkinter import messagebox
            r=tk.Tk();r.withdraw();messagebox.showerror('启动未完成','请查看 logs/startup-error.txt；正文与原始备份仍在本地。');r.destroy()
        except Exception:pass
        raise
