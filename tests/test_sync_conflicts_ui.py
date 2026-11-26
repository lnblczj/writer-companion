import tkinter as tk
import unittest
from library import Conflict
from sync_conflicts import build_sync_plan, ACTION_LABELS
from sync_conflicts_ui import show_sync_conflicts
from test_sync_conflicts import context, doc


class DialogTests(unittest.TestCase):
    def setUp(self):
        self.root=tk.Tk();self.root.withdraw();self.calls=[]
    def tearDown(self):self.root.destroy()
    def dialog(self, ctx=None, callback=None):
        return show_sync_conflicts(self.root,build_sync_plan(ctx or context(doc(),doc('l'),doc('r'))), callback or (lambda d:self.calls.append(d)))
    def choose(self,d,action):d.action.set(ACTION_LABELS[action])

    def test_conflict_requires_explicit_choice(self):
        d=self.dialog();self.assertFalse(d.submit());self.assertEqual(self.calls,[]);self.assertTrue(d.winfo_exists())

    def test_all_decisions_callback(self):
        for action in ('keep','remote','merge','defer'):
            d=self.dialog();self.choose(d,action)
            if action=='merge':
                d.fields['number'].set('2');d.fields['title'].set('合并标题');d.fields['part'].set('第二卷')
                d.merge_body.delete('1.0','end');d.merge_body.insert('1.0',' 合并\n\n正文 ')
            self.assertTrue(d.submit());self.assertEqual(self.calls[-1]['source1']['action'],action)
            if action=='merge':self.assertEqual(self.calls[-1]['source1']['merged'],dict(number=2,title='合并标题',part='第二卷',content=' 合并\n\n正文 '))

    def test_cancel_has_no_commit(self):
        d=self.dialog();self.choose(d,'remote');d.cancel();self.assertEqual(self.calls,[])

    def test_error_preserves_merge(self):
        def fail(_):raise Conflict('过期')
        d=self.dialog(callback=fail);self.choose(d,'merge');d.merge_body.insert('end',' 保留\n')
        before=d.merge_body.get('1.0','end-1c')
        self.assertFalse(d.submit());self.assertEqual(d.error.get(),'过期');self.assertEqual(d.merge_body.get('1.0','end-1c'),before)
        self.assertEqual(d.decisions['source1']['action'],'merge')

    def test_false_preserves_window(self):
        d=self.dialog(callback=lambda _:False);self.choose(d,'keep');self.assertFalse(d.submit());self.assertTrue(d.winfo_exists())

    def test_candidate_needs_explicit_association(self):
        d=self.dialog(context(None,None,doc('r'),doc('l')));self.choose(d,'remote')
        self.assertFalse(d.submit());self.assertIn('仅关联候选',d.views['local'].get('1.0','end'))
        d.associate.set(True);self.assertTrue(d.submit());self.assertEqual(self.calls[-1]['source1']['associate_id'],'c1')

    def test_candidate_can_defer_without_association(self):
        d=self.dialog(context(None,None,doc('r'),doc('l')));self.choose(d,'defer');self.assertTrue(d.submit());self.assertNotIn('associate_id',self.calls[-1]['source1'])

    def test_selection_preserves_buffers(self):
        ctx=context(doc(),doc('l'),doc('r'));second=dict(ctx['entries'][0],entry_id='source2');ctx['entries'].append(second)
        d=self.dialog(ctx);self.choose(d,'merge');d.merge_body.insert('end',' edited');d.select_entry(1);self.choose(d,'defer');d.select_entry(0)
        self.assertEqual(d.action.get(),ACTION_LABELS['merge']);self.assertEqual(d.merge_body.get('1.0','end-1c'),'l edited')

    def test_long_text_not_truncated(self):
        text='中文\n\n '*50000;d=self.dialog(context(doc(text),doc(text),doc(text)))
        for field in ('base','local','remote'):self.assertTrue(d.views[field].get('1.0','end-1c').endswith(text))
        self.assertEqual(d.merge_body.get('1.0','end-1c'),text)

    def test_local_only_no_decision(self):
        d=self.dialog(context(doc(),doc(),None));self.assertTrue(d.submit());self.assertEqual(self.calls,[{}])

    def test_invalid_merge_keeps_window(self):
        d=self.dialog();self.choose(d,'merge');d.fields['number'].set('xx');self.assertFalse(d.submit());self.assertEqual(self.calls,[])

    def test_diff_includes_metadata_and_body(self):
        d=self.dialog(context(doc(),doc('left'),{**doc('right'),'title':'新标题'}))
        text=d.views['diff'].get('1.0','end');self.assertIn('新标题',text);self.assertIn('-left',text);self.assertIn('+right',text)


if __name__=='__main__':unittest.main()
