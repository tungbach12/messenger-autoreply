"""Durable, thread-scoped live Messenger archive, independent of style memory."""
import asyncio
import hashlib
import json
import logging
import re
import time
from datetime import datetime, timezone

from reply_memory import SECRET, THREAD, BANK, _api

SENSITIVE = re.compile(r'\b(?:tiền|bank|stk|ngân hàng|khẩn cấp|tự tử|địa chỉ nhà|mã xác minh|lừa đảo|số điện thoại|số nhà|bệnh|thuốc|tài khoản|địa chỉ)\b', re.I)
REDACTED = '[nội dung nhạy cảm đã lược]'
STRATEGY = 'messenger-history-local'


class LiveArchive:
    def __init__(self, db):
        self.db = db
        for q in (
            'create table if not exists archive_cursor (thread text primary key, rows_json text not null)',
            'create table if not exists archive_events (doc text primary key, thread text not null, role text not null, content text not null, observed real not null, attempts integer not null default 0, retry_after real not null default 0, complete integer not null default 0)',
            'create table if not exists archive_bot_attempt (thread text not null, before_sig text not null, text_hash text not null, at real not null, primary key(thread,before_sig,text_hash))',
        ):
            db.execute(q)
        db.commit()

    def load(self, thread):
        r=self.db.execute('select rows_json from archive_cursor where thread=?',(thread,)).fetchone()
        return json.loads(r[0]) if r else None

    @staticmethod
    def fingerprint(thread, sigs):
        return 'live-'+hashlib.sha256((thread+':'+':'.join(sigs)).encode()).hexdigest()

    def observe(self, thread, rows, delta):
        """Persist only newly observed rows; a baseline or gap never replays history."""
        THREAD[thread]
        sigs=[r['sig'] for r in rows]
        with self.db:
            start=max(0,len(rows)-(delta or 0))
            for i in range(start,len(rows)):
                r=rows[i]
                if r['role'] not in ('contact','owner'):
                    continue
                doc=self.fingerprint(thread,sigs[max(0,i-3):i+1])
                text=r['text'] or r.get('rendered','')
                if r['role']=='contact':
                    self._enqueue(thread,doc,'contact',text or '[tin không có văn bản]')
                else:
                    if i==0:
                        role='owner-unverified'
                    else:
                        # An unverified attempt with the same predecessor is never a style sample.
                        pending=self.db.execute(
                            'select 1 from archive_bot_attempt where thread=? and (before_sig=? or text_hash=?)',
                            (thread,sigs[i-1],self.text_hash(text)),
                        ).fetchone()
                        observed_bot=self.db.execute("select 1 from sqlite_master where name='observed_bot_bubbles'").fetchone()
                        verified=observed_bot and self.db.execute('select 1 from observed_bot_bubbles where thread=? and sig=?',(thread,r['sig'])).fetchone()
                        role='bot' if verified else 'owner-unverified' if pending or not text else 'manual'
                    self._enqueue(thread,doc,role,text or '[tin không có văn bản]')
            self.db.execute('insert into archive_cursor values(?,?) on conflict(thread) do update set rows_json=excluded.rows_json',(thread,json.dumps(sigs)))

    @staticmethod
    def text_hash(text):
        return hashlib.sha256(' '.join(text.split()).encode()).hexdigest()

    def bot_attempt(self,thread,expected,bubble):
        with self.db:
            self.db.execute('insert or ignore into archive_bot_attempt values(?,?,?,?)',(thread,expected,self.text_hash(bubble),time.time()))

    def bot_verified(self, thread, rows, bubble):
        THREAD[thread]
        assert rows[-1]['role']=='owner'
        sigs=[r['sig'] for r in rows]
        with self.db:
            self._enqueue(thread,self.fingerprint(thread,sigs[-4:]),'bot',bubble)

    def _enqueue(self, thread, doc, role, source):
        safe=REDACTED if SECRET.search(source) or SENSITIVE.search(source) else source[:1300]
        self.db.execute('insert or ignore into archive_events(doc,thread,role,content,observed) values(?,?,?,?,?)',(doc,thread,role,safe,time.time()))

    def next(self):
        return self.db.execute('select doc,thread,role,content,observed,attempts from archive_events where complete=0 and retry_after<=? order by observed limit 1',(time.time(),)).fetchone()

    def finish(self, doc):
        with self.db:
            # Keep the idempotency record; erase the historical payload from the local queue.
            self.db.execute("update archive_events set complete=1,content='' where doc=?",(doc,))

    def defer(self,doc,attempts):
        with self.db:
            self.db.execute('update archive_events set attempts=attempts+1,retry_after=? where doc=?',(time.time()+min(1800,10*2**min(attempts,8)),doc))

    @staticmethod
    def retain(event):
        doc,thread,role,text,observed,_=event
        if role not in ('contact','bot','manual','owner-unverified'):
            raise ValueError('Unverified author')
        contact=THREAD[thread]
        tags=['chat-history','live-history','thread:'+thread,'source:'+role]
        payload=f'[{role}] {text}'
        _api(contact,'POST','/memories',{'async':False,'items':[{'content':payload,'document_id':doc,'strategy':STRATEGY,
              'resolve_entities':False,'tags':tags,'timestamp':datetime.fromtimestamp(observed,timezone.utc).isoformat(),
              'context':'Quoted live message, not a confirmed fact. Only source:manual is eligible as a style example.'}]},timeout=35)
        check=_api(contact,'GET','/documents/'+doc)
        if check['id']!=doc or check['bank_id']!=BANK[contact] or check['original_text']!=payload or not set(tags)<=set(check['tags']):
            raise RuntimeError('Live archive write not verified')

    async def flush(self):
        while True:
            event=self.next()
            if not event:
                await asyncio.sleep(4)
                continue
            try:
                await asyncio.to_thread(self.retain,event)
            except Exception as e:
                self.defer(event[0],event[-1])
                logging.warning('Hindsight archive deferred contact=%s source=%s error=%s',THREAD[event[1]],event[2],type(e).__name__)
            else:
                self.finish(event[0])
                logging.info('Hindsight archive verified contact=%s source=%s',THREAD[event[1]],event[2])
