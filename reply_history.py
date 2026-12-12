"""Bounded history of bot turns, not a copy of the Messenger inbox."""
import json
import time
from uuid import uuid4

from reply_activity import excerpt, OUTCOMES
from reply_memory import THREAD
from reply_settings import load

TTL=30*86400
PAGE_SIZE=10
STATES=OUTCOMES|{'cancelled','requeued','blocked'}


def initialize_history(db):
    db.execute('''create table if not exists inbox_history (
      seq integer primary key autoincrement, id text not null unique, thread text not null,
      digest text not null, observed real not null, at real not null, state text not null,
      name text not null, incoming text not null, replies text not null, count integer not null)''')
    db.execute('create index if not exists inbox_history_turn on inbox_history(thread,observed,digest,state)')
    db.execute('create index if not exists inbox_history_at on inbox_history(at)')


def append_outcome(db,thread,digest,observed,event,now):
    state=event['state']
    if state not in STATES: raise ValueError('Invalid history outcome')
    item=uuid4().hex
    db.execute('insert into inbox_history(id,thread,digest,observed,at,state,name,incoming,replies,count) values(?,?,?,?,?,?,?,?,?,?)',(
      item,thread,digest,observed,now,state,excerpt(event.get('name',''),96),
      json.dumps([excerpt(t,200) for t in event.get('incoming',[])[-4:]],ensure_ascii=False),
      json.dumps([excerpt(t,200) for t in event.get('replies',[])[:4]],ensure_ascii=False),
      event.get('count',0)))
    db.execute('delete from inbox_history where at<?',(now-TTL,))
    return item


def record_outcome(db,thread,digest,observed,event,*,now=None):
    with db:
        return append_outcome(db,thread,digest,observed,event,time.time() if now is None else now)


def history_page(db,*,before=None,visible=None,now=None):
    if before is not None and (type(before) is not int or not 0<before<2**63): raise ValueError('Trang không hợp lệ')
    now=time.time() if now is None else now
    rows=db.execute('''select h.seq,h.id,h.thread,h.digest,h.observed,h.at,h.state,h.name,h.incoming,h.replies,h.count,
        q.done,q.observed,json_extract(q.fingerprint,'$[0]')
        from inbox_history h left join generic_inbox q on q.thread=h.thread
        where h.at>=? and (? is null or h.seq<?) order by h.seq desc limit ?''',
        (now-TTL,before,before,PAGE_SIZE+1)).fetchall()
    items=[]
    for seq,item,thread,digest,observed,at,state,name,incoming,replies,count,done,current_at,current_digest in rows[:PAGE_SIZE]:
        named=thread in THREAD
        scope=thread if named else 'generic'
        eligible=False
        if (state=='cancelled' and done==1 and current_at==observed and current_digest==digest and
                (visible or {}).get(thread,{}).get('digest')==digest):
            cfg=load(db,scope)
            gen=(db.execute('select generation from inbox_named_state where thread=?',(scope,)) if named else
                 db.execute('select generation from generic_state where id=1')).fetchone()
            eligible=cfg['enabled'] and gen==(cfg['generation'],)
        items.append({'id':item,'scope':THREAD.get(thread,'generic'),'name':name,'at':at,'state':state,
                      'incoming':json.loads(incoming),'replies':json.loads(replies),'count':count,'can_retry':eligible})
    return {'items':items,'next':rows[PAGE_SIZE-1][0] if len(rows)>PAGE_SIZE else None}
