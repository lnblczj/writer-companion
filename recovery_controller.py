"""Thread-isolated recovery scheduling. Call public methods from the Tk thread."""
import queue
import threading
import time
import uuid
from writing_state import snapshot


class RecoveryController:
    def __init__(self, storage_factory, on_status=None, *, clock=time.monotonic,
                 idle_seconds=3, max_seconds=15, session_id=None):
        self.session_id = session_id or uuid.uuid4().hex
        self.on_status = on_status or (lambda event: None)
        self.clock, self.idle_seconds, self.max_seconds = clock, idle_seconds, max_seconds
        self.current = None
        self.states = {}
        self.jobs, self.results = queue.Queue(), queue.Queue()
        self.closed = False
        self.worker = threading.Thread(target=self._worker, args=(storage_factory,), daemon=True)
        self.worker.start()

    @property
    def edit_seq(self):
        return self.states.get(self.current, {}).get('seq', 0)

    def activate(self, book_id, chapter_id):
        self.current = (book_id, chapter_id) if book_id and chapter_id else None

    def update(self, doc):
        if self.closed:
            raise RuntimeError('恢复控制器已关闭。')
        doc = snapshot(doc)
        key = (doc['book_id'], doc['id'])
        state = self.states.setdefault(key, dict(seq=0, pending=None, last=None, inflight=set(), floor=0))
        if state['last'] == doc:
            return state['seq']
        now = self.clock()
        state['seq'] += 1
        state['last'] = doc
        if state['pending'] is None:
            state['first'] = now
        state.update(pending=doc, changed=now)
        return state['seq']

    def _submit(self, key, state):
        if state['pending'] is None or state['seq'] in state['inflight']:
            return
        seq = state['seq']
        state['inflight'].add(seq)
        self.jobs.put(('put', key, seq, state['pending']))

    def tick(self):
        self.poll()
        now = self.clock()
        for key, state in self.states.items():
            if state['pending'] is not None and (now-state['changed'] >= self.idle_seconds or now-state['first'] >= self.max_seconds):
                self._submit(key, state)

    def poll(self):
        events = []
        while True:
            try:
                operation, key, seq, result, error = self.results.get_nowait()
            except queue.Empty:
                break
            state = self.states.get(key)
            if operation == 'put' and state:
                state['inflight'].discard(seq)
                if seq <= state['floor']:
                    continue
                if error is None and seq == state['seq']:
                    state['pending'] = None
                elif error is not None:
                    # Limit retry rate while retaining the latest immutable pending snapshot.
                    state['first'] = state['changed'] = self.clock()
            event = dict(operation=operation, book_id=key[0], chapter_id=key[1],
                         session_id=self.session_id, edit_seq=seq, result=result,
                         error=error, success=error is None)
            events.append(event)
            if key == self.current and (not state or seq >= state['seq']):
                self.on_status(event)
        return events

    def flush(self):
        if self.closed:
            return []
        for key, state in self.states.items():
            self._submit(key, state)
        self.jobs.join()
        return self.poll()

    def saved(self, up_to_seq=None):
        state = self.states.get(self.current)
        if not state:
            return
        seq = state['seq'] if up_to_seq is None else up_to_seq
        state['floor'] = max(state['floor'], seq)
        if state['seq'] <= seq:
            state['pending'] = None
            state['last'] = None

    def discard_current(self, up_to_seq=None):
        state = self.states.get(self.current)
        if not state:
            return []
        seq = state['seq'] if up_to_seq is None else up_to_seq
        # Serialize discard behind queued writes; failure must retain pending data.
        self.jobs.put(('discard', self.current, seq, None))
        self.jobs.join()
        events = self.poll()
        for event in events:
            if event['operation'] == 'discard' and event['error'] is not None:
                raise event['error']
        if any(e['operation']=='discard' and e['success'] and e['edit_seq']==seq for e in events):
            self.saved(seq)
        return events

    def close(self):
        if self.closed:
            return []
        events = self.flush()
        if any(s['pending'] is not None for s in self.states.values()):
            raise OSError('恢复草稿尚未持久化，请重试或明确放弃编辑。')
        self.jobs.put(None)
        self.jobs.join()
        self.worker.join()
        self.closed = True
        return events

    def _worker(self, factory):
        storage = None
        try:
            while True:
                job = self.jobs.get()
                try:
                    if job is None:
                        return
                    operation, key, seq, doc = job
                    try:
                        if storage is None:
                            storage = factory()
                        if operation == 'put':
                            result = storage.put_recovery(doc, self.session_id, seq, doc['revision'])
                        else:
                            result = storage.discard_recovery(*key, self.session_id, seq)
                        self.results.put((operation, key, seq, result, None))
                    except Exception as exc:
                        self.results.put((operation, key, seq, None, exc))
                finally:
                    self.jobs.task_done()
        finally:
            if storage is not None:
                storage.close()
