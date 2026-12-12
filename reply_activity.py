"""Short-lived, private watcher snapshots. Never part of the reply/send ledger."""
import json
import logging
import os
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from live_archive import SENSITIVE
from reply_memory import SECRET

HEARTBEAT_TTL = 95
ACTIVE_TTL = 95
RECENT_TTL = 300
ACTIVE = {'opening', 'reading', 'drafting', 'sending'}
OUTCOMES = {'draft_only', 'sent', 'skip', 'partial', 'stale', 'busy', 'uncertain', 'draft_error', 'context_error', 'preflight_error', 'interrupted', 'blocked'}


def activity_path(db):
    db = Path(db).resolve()
    return db.with_suffix('.activity.json')


def excerpt(text, limit):
    if SECRET.search(text) or SENSITIVE.search(text):
        return 'Nội dung nhạy cảm đã ẩn'
    text = ' '.join(text.split())
    return text if len(text) <= limit else text[:limit - 1] + '…'


def recent(items, now):
    return [e for e in items if 0 <= now - e['at'] < (ACTIVE_TTL if e['state'] in ACTIVE else RECENT_TTL)]


def snapshot(path, now=None, *, with_queue=False):
    now = time.time() if now is None else now
    try:
        d = json.loads(path.read_bytes())
        events = recent(d['events'], now)
        heartbeat = d['heartbeat']
        connected = heartbeat is not None and 0 <= now - heartbeat < HEARTBEAT_TTL
        result=connected, [e for e in events if connected or e['state'] not in ACTIVE]
        return (*result,d.get('queue',{}) if connected else {}) if with_queue else result
    except (OSError, ValueError, TypeError, KeyError):
        return (False, [], {}) if with_queue else (False, [])


class ReplyActivity:
    def __init__(self, path):
        self.path = Path(path)
        self.events = {}
        self.queue = {}
        self.heartbeat = None
        self.warned = False

    def beat(self):
        self.heartbeat = time.time()
        self._flush()

    def inbox_unavailable(self):
        self.heartbeat = None
        self.queue = {}
        self._flush()

    def set_queue(self, entries):
        self.queue = {tid:{'name':excerpt(name,96),'preview':excerpt(text,150),'digest':digest}
                      for tid,(name,text,digest) in entries.items()}

    def _flush(self):
        events = sorted(recent(self.events.values(), time.time()), key=lambda e: e['at'], reverse=True)[:18]
        self.events = {e['thread']: e for e in events}
        tmp = None
        try:
            with tempfile.NamedTemporaryFile(dir=self.path.parent, prefix='.reply-activity-', delete=False) as f:
                tmp = Path(f.name)
                f.write(json.dumps({'heartbeat': self.heartbeat, 'events': events,'queue':self.queue}, ensure_ascii=False).encode())
            tmp.replace(self.path)
            self.warned = False
        except OSError:
            if not self.warned:
                logging.warning('Messenger activity snapshot unavailable')
                self.warned = True
        finally:
            if tmp is not None:
                try: tmp.unlink(missing_ok=True)
                except OSError: pass

    @contextmanager
    def track(self, scope, thread, name, incoming, *, event=None):
        event = event or ActivityEvent(self, scope, thread, name, incoming)
        event.set_incoming(incoming)
        event.update('reading')
        try:
            yield event
        finally:
            if event.data['state'] in ACTIVE:
                event.finish('uncertain' if event.data['state'] == 'sending' else 'interrupted', 0)


class ActivityEvent:
    def __init__(self, monitor, scope, thread, name, incoming):
        self.monitor = monitor
        self.data = {'id': uuid4().hex, 'scope':scope, 'thread':thread, 'name':excerpt(name, 96), 'replies':[]}
        self.set_incoming(incoming)

    def set_incoming(self,incoming):
        self.data.update(incoming=[excerpt(t,200) for t in incoming[-4:]],more=max(0,len(incoming)-4))

    def update(self, state, *, replies=None):
        self.data.update(state=state, at=time.time())
        if replies is not None:
            self.data['replies'] = [excerpt(t, 200) for t in replies[:5]]
        self.monitor.events[self.data['thread']] = self.data.copy()
        self.monitor.beat()

    def finish(self, outcome, count):
        self.data['count'] = count
        self.update(outcome if outcome in OUTCOMES else 'interrupted')
