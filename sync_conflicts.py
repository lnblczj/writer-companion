"""Pure three-way client sync classification. No database or client access."""
from library import LibraryError
from writing_state import COMPARISON_VERSION, comparable, snapshot

STATUS_LABELS = {
    'unchanged': '无变化', 'remote_updated': '客户端更新',
    'local_updated': '本地更新', 'converged': '双方已一致',
    'conflict': '双方冲突', 'first_review': '首次核对',
    'remote_new': '客户端新章', 'local_only': '本地独有／客户端未返回',
}
ACTION_LABELS = {'keep': '保留本地', 'remote': '采用客户端', 'merge': '手动合并',
                 'defer': '暂不处理', 'confirm': '确认一致'}


def build_sync_plan(context):
    if context.get('comparison_version') != COMPARISON_VERSION:
        raise LibraryError('同步比较版本不支持，请重新读取。')
    plan = snapshot(context)
    seen = set()
    for entry in plan['entries']:
        key = entry['entry_id']
        if key in seen:
            raise LibraryError('同步条目身份重复。')
        seen.add(key)
        base, local, remote = (entry.get(k) for k in ('base', 'local', 'remote'))
        candidate = entry.get('association_candidate')
        b, l, r = map(comparable, (base, local, remote))
        default = None
        if remote is None:
            status, actions = 'local_only', ()
        elif candidate is not None and local is None:
            status, actions = 'first_review', ('keep', 'remote', 'merge', 'defer', 'confirm')
        elif local is None:
            status, default, actions = 'remote_new', 'remote', ('remote', 'merge', 'defer')
        elif base is None:
            status, actions = 'first_review', ('keep', 'remote', 'merge', 'defer', 'confirm')
            if l == r:
                default = 'confirm'
        elif l == b and r == b:
            status, default, actions = 'unchanged', 'confirm', ('confirm', 'defer')
        elif l == b:
            status, default, actions = 'remote_updated', 'remote', ('remote', 'keep', 'merge', 'defer')
        elif r == b:
            status, default, actions = 'local_updated', 'keep', ('keep', 'remote', 'merge', 'defer')
        elif l == r:
            status, default, actions = 'converged', 'confirm', ('confirm', 'keep', 'defer')
        else:
            status, actions = 'conflict', ('keep', 'remote', 'merge', 'defer')
        reference = base or local or candidate
        raw_changed = (remote is not None and reference is not None and
                       remote.get('client_raw_content') != reference.get('client_raw_content'))
        entry.update(status=status, default_action=default, allowed_actions=list(actions),
                     format_changed=bool(raw_changed and comparable(reference) == r),
                     changed_fields=[k for k in ('number', 'title', 'part', 'content')
                                     if l is not None and r is not None and l[k] != r[k]])
    return plan
