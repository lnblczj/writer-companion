"""Mounts real Tk widgets; dialogs/clipboard are injected. No desktop input automation."""
import unittest,tempfile,json
from pathlib import Path
from unittest.mock import patch
import tkinter as tk
import ui
from library import Library
from ui import Companion
from context import MODES

class TkTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.lib=Library(Path(self.tmp.name)/'test.sqlite3');self.a=self.lib.create_book('甲书');self.b=self.lib.create_book('乙书');self.ca=self.lib.save(dict(id='c-a',book_id=self.a['id'],kind='chapter',title='第1章 甲书',number=1,part='第一部分',content='甲书的正文事实',revision=-1));self.cb=self.lib.save(dict(id='c-b',book_id=self.b['id'],kind='chapter',title='第1章 乙书',number=1,part='第二卷',content='乙书的正文事实',revision=-1));self.root=tk.Tk();self.root.withdraw();self.app=Companion(self.root,self.lib,self.tmp.name);self.root.update();self.errors=[];self.error_patch=patch('ui.messagebox.showerror',side_effect=lambda *args,**kw:self.errors.append(args));self.error_patch.start()
 def tearDown(self):
  self.error_patch.stop();self.app._stop_watch();self.root.destroy();self.lib.close();self.tmp.cleanup()
 def test_real_widgets_build_packet_and_copy(self):
  self.assertEqual(len(self.app.tabs.tabs()),5);self.app.set_text(self.app.goal,'沿着甲书线索推进');self.app.prepare_button.invoke();self.assertEqual(self.errors,[]);self.assertIn('甲书的正文事实',self.app.text(self.app.packet_text));self.assertNotIn('乙书的正文事实',self.app.text(self.app.packet_text))
  # F-T003-001：复制走真实系统剪贴板，必须以系统回读为准，不看 Tk 缓存。
  self.app.copy_packet()
  self.assertEqual(ui.system_read_clipboard(),self.app.packet['text']);self.assertIn('沿着甲书线索推进',ui.system_read_clipboard())
 def test_book_settings_and_goal_survive_switch_and_restart(self):
  self.app.set_text(self.app.goal,'甲书要求');self.app.set_text(self.app.settings_vars['rules'],'甲书禁忌');self.app.book_pick.current(1);self.app.on_book();self.assertEqual(self.lib.book(self.a['id'])['settings']['rules'],'甲书禁忌');self.assertEqual(self.app.text(self.app.goal),'')
  self.app.set_text(self.app.goal,'乙书要求');self.app.book_pick.current(0);self.app.on_book();self.assertEqual(self.app.text(self.app.goal),'甲书要求');self.assertEqual(self.lib.book(self.b['id'])['settings']['goal'],'乙书要求')
 def test_reference_real_save_preserves_old(self):
  r=self.lib.save(dict(id='r',book_id=self.a['id'],kind='reference',title='人物信息',content='旧内容',type='knowledge',through=1,part='',revision=-1));self.app.refresh_docs();self.app.show_ref(r);self.app.set_text(self.app.ref_editor,'作者确认后的内容');self.app.ref_confirmed.set(True);self.assertTrue(self.app.save_ref());self.assertFalse(self.app.ref_changed());self.assertTrue(self.lib.doc('r')['confirmed']);self.assertEqual(self.lib.versions('r')[0]['doc']['content'],'旧内容');self.assertEqual(self.errors,[])
 def test_ai_response_stays_draft_and_memory_confirmation(self):
  self.app.mode.set(MODES['memory']);self.app.prepare();payload=json.dumps(dict(references=[dict(type='knowledge',title='人物已知',content='基于第一章的事实',throughChapter=1,sources=[1])]),ensure_ascii=False)
  with patch.object(self.root,'clipboard_get',return_value=payload):self.app.paste_response()
  self.assertTrue(self.app.save_response());self.assertEqual(self.lib.doc('c-a')['content'],'甲书的正文事实');self.assertEqual(len(self.lib.docs(self.a['id'],'reference')),0)
  previews=[]
  with patch.object(self.app,'preview_dialog',side_effect=lambda title,text,label,callback:previews.append(callback)):self.app.apply_memory()
  self.assertEqual(len(previews),1);self.assertEqual(len(self.lib.docs(self.a['id'],'reference')),0);previews[0]();self.assertEqual(len(self.lib.docs(self.a['id'],'reference')),1);self.assertEqual(self.errors,[])
 def test_clipboard_chapter_preview_then_sync(self):
  callbacks=[]
  with patch.object(self.root,'clipboard_get',return_value='作家助手最新保存的正文'),patch('ui.simpledialog.askinteger',return_value=1),patch('ui.simpledialog.askstring',side_effect=['第1章 甲书新题','第一部分']),patch.object(self.app,'preview_dialog',side_effect=lambda t,s,b,c:callbacks.append(c)):self.app.capture_chapter()
  self.assertEqual(self.lib.doc('c-a')['content'],'甲书的正文事实');self.assertEqual(len(callbacks),1);callbacks[0]();self.assertEqual(self.lib.doc('c-a')['content'],'作家助手最新保存的正文');self.assertEqual(self.lib.versions('c-a')[0]['doc']['content'],'甲书的正文事实');self.assertEqual(self.errors,[])
 def test_unsaved_return_blocks_switch_when_cancelled(self):
  self.app.prepare();self.app.set_text(self.app.response,'不能丢的未存返回');self.app.book_pick.current(1)
  with patch('ui.messagebox.askyesnocancel',return_value=None):self.app.on_book()
  self.assertEqual(self.app.book_id,self.a['id']);self.assertEqual(self.app.text(self.app.response),'不能丢的未存返回')
 def test_return_to_other_chapter_than_packet_is_refused(self):
  self.lib.save(dict(id='c-a2',book_id=self.a['id'],kind='chapter',title='第2章 甲书',number=2,part='第一部分',content='第二章正文',revision=-1));self.app.refresh_docs('c-a')
  self.app.prepare();self.app.set_text(self.app.response,'针对第1章的返回')
  self.app.chapters.selection_set('c-a2');self.app.on_chapter()
  self.assertEqual(self.app.text(self.app.response),'针对第1章的返回','换章不得丢弃未存返回')
  self.assertIsNone(self.app.packet,'换到别的章后，原资料包必须失效')
  self.assertFalse(self.app.save_response())
  self.assertEqual(len(self.lib.docs(self.a['id'],'draft')),0,'不得把第1章的返回静默绑定到第2章')
  self.assertTrue(any('重新准备资料包' in str(e) for e in self.errors),self.errors)
 def test_return_refused_after_packet_target_text_changes(self):
  self.app.prepare();self.app.set_text(self.app.response,'基于旧正文的返回')
  self.lib.save({**self.lib.doc('c-a'),'content':'作者改过的正文'})
  self.assertFalse(self.app.save_response())
  self.assertEqual(len(self.lib.docs(self.a['id'],'draft')),0)
  self.assertTrue(any('已更新' in str(e) for e in self.errors),self.errors)
  self.assertTrue(self.app.prepare(),'重新准备后应可保存')
  self.assertTrue(self.app.save_response())
  self.assertEqual(len(self.lib.docs(self.a['id'],'draft')),1)
  self.assertEqual(self.lib.doc('c-a')['content'],'作者改过的正文','保存草稿不得改动正文')
 def test_return_refused_when_book_changed_since_packet(self):
  self.app.prepare();self.app.set_text(self.app.response,'甲书返回')
  self.app.book_pick.current(1)
  with patch('ui.messagebox.askyesnocancel',return_value=True):self.app.on_book()
  self.assertEqual(self.app.book_id,self.b['id'])
  self.assertEqual(self.app.text(self.app.response),'','换书后不得把甲书返回留在界面上冒充乙书返回')
  self.assertFalse(self.app.save_response())
  self.assertEqual(len(self.lib.docs(self.b['id'],'draft')),0,'不得把甲书返回存成乙书草稿')
  self.assertFalse(self.app.apply_memory())
  self.assertEqual(len(self.lib.docs(self.b['id'],'reference')),0)
 def test_apply_memory_requires_current_packet(self):
  self.app.mode.set(MODES['memory']);self.assertTrue(self.app.prepare())
  self.lib.save({**self.lib.doc('c-a'),'content':'记忆来源已变'})
  payload=json.dumps(dict(references=[dict(type='knowledge',title='人物已知',content='新知识',throughChapter=1,sources=[1])]),ensure_ascii=False)
  with patch.object(self.root,'clipboard_get',return_value=payload):self.app.paste_response()
  self.assertFalse(self.app.apply_memory())
  self.assertEqual(len(self.lib.docs(self.a['id'],'reference')),0,'来源失效时不得写入记忆')
  self.assertTrue(any('重新准备' in str(e) for e in self.errors),self.errors)

if __name__=='__main__':unittest.main()
