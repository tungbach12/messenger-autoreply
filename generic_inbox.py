"""Forward-only queue for new activity in the main inbox, with no message body storage."""
import hashlib
import json
import re
import time
from urllib.parse import urlsplit

from reply_memory import THREAD
from reply_settings import Conflict, load
from reply_history import TTL, append_outcome, initialize_history

PATH=re.compile(r'/messages/e2ee/t/([1-9]\d{4,24})/?')
EXTENSIONS={300,900,1800,3600}


def queue_key(thread, fp, observed):
    return InboxQueue.digest([thread,json.loads(fp)[0],observed])


def waiting_rows(db):
    exists=lambda table: db.execute("select 1 from sqlite_master where name=?",(table,)).fetchone()
    if not exists('generic_inbox'): return []
    hold=bool(exists('inbox_holds')); priority=bool(exists('inbox_priority'))
    sql='select q.thread,q.fingerprint,q.observed,'+('h.until' if hold else 'null')+','+('p.at' if priority else 'null')+' from generic_inbox q'
    if hold:
        sql+=" left join inbox_holds h on h.thread=q.thread and h.observed=q.observed and h.digest=json_extract(q.fingerprint,'$[0]')"
    if priority:
        sql+=" left join inbox_priority p on p.thread=q.thread and p.observed=q.observed and p.digest=json_extract(q.fingerprint,'$[0]')"
    return db.execute(sql+' where q.done=0 and q.observed is not null').fetchall()


def effective_due(observed, seconds, hold, priority):
    return priority if priority is not None else max(observed+seconds,hold or 0)


def candidate(href, *, include_named=False):
    u=urlsplit(href)
    m=PATH.fullmatch(u.path)
    return m[1] if u.scheme=='https' and u.netloc=='www.facebook.com' and m and not u.query and not u.fragment and (include_named or m[1] not in THREAD) else None


class InboxQueue:
    def __init__(self,db):
        self.db=db
        db.execute('create table if not exists generic_inbox (thread text primary key, fingerprint text not null, observed real, done int not null default 0)')
        db.execute('create table if not exists generic_state (id int primary key, generation int not null)')
        db.execute('create table if not exists inbox_named_state (thread text primary key, generation int not null)')
        db.execute('create table if not exists inbox_wait_policy (scope text primary key, minutes int not null)')
        db.execute('create table if not exists inbox_wait_seconds (scope text primary key, seconds int not null)')
        db.execute('create table if not exists inbox_holds (thread text primary key, digest text not null, observed real not null, until real not null)')
        db.execute('create table if not exists inbox_priority (thread text primary key, digest text not null, observed real not null, at real not null)')
        initialize_history(db)
        db.commit()

    def observe(self, rows, now=None, *, scope='generic', legacy=None, baseline=False):
        now=time.time() if now is None else now
        cfg=load(self.db,scope)
        named=scope in THREAD
        rows={t:value for t,value in rows.items() if (t==scope if named else t not in THREAD)}
        if named and not rows:
            # A thread not rendered yet is not an established startup baseline.
            return []
        prev=(self.db.execute('select generation from inbox_named_state where thread=?',(scope,)) if named else
              self.db.execute('select generation from generic_state where id=1')).fetchone()
        forward=prev is not None and prev[0]==cfg['generation'] and cfg['enabled']
        seconds=cfg['seconds']
        previous=self.db.execute('select seconds from inbox_wait_seconds where scope=?',(scope,)).fetchone()
        if previous is None:
            old=self.db.execute('select minutes from inbox_wait_policy where scope=?',(scope,)).fetchone()
            previous=(old[0]*60,) if old else None
        with self.db:
            self.db.execute('begin immediate')
            if not forward:
                if named:
                    self.db.execute('update generic_inbox set observed=null,done=0 where thread=?',(scope,))
                else:
                    self.db.execute('update generic_inbox set observed=null,done=0 where thread not in (select thread from inbox_named_state)')
            if named:
                self.db.execute('insert or replace into inbox_named_state values(?,?)',(scope,cfg['generation']))
            else:
                self.db.execute('insert or replace into generic_state values(1,?)',(cfg['generation'],))
            if previous and seconds<previous[0]:
                # Zero means fresh events only, not releasing a pending backlog right now.
                restart_at=now if seconds else None
                scope_clause='thread=?' if named else 'thread not in (select thread from inbox_named_state)'
                if restart_at is not None:
                    self.db.execute(f'''update inbox_holds set observed=? where {scope_clause}
                        and exists(select 1 from generic_inbox q where q.thread=inbox_holds.thread and q.done=0
                        and q.observed=inbox_holds.observed and json_extract(q.fingerprint,'$[0]')=inbox_holds.digest)''',
                        (restart_at,scope) if named else (restart_at,))
                if named:
                    self.db.execute('update generic_inbox set observed=? where thread=? and done=0 and observed is not null',(restart_at,scope))
                else:
                    self.db.execute('update generic_inbox set observed=? where done=0 and observed is not null and thread not in (select thread from inbox_named_state)',(restart_at,))
            self.db.execute('insert or replace into inbox_wait_seconds values(?,?)',(scope,seconds))
            for thread,digest in rows.items():
                old=self.db.execute('select fingerprint,observed,done from generic_inbox where thread=?',(thread,)).fetchone()
                if old is not None and json.loads(old[0])==list(digest): continue
                fp,unread=digest[:2]
                direction=digest[2] if len(digest)>2 else None
                old_digest=json.loads(old[0]) if old is not None else []
                same=bool(old_digest) and (old_digest[0]==fp or
                      (len(old_digest)==2 and legacy and old_digest[0]==legacy.get(thread)))
                migrating=bool(old_digest) and len(old_digest)==2 and len(digest)>2 and legacy is not None
                if direction=='owner':
                    observed=None
                    done=0
                elif same:
                    # Seen and mark-as-unread are UI state only, not new messages.
                    observed=old[1]
                    done=old[2]
                else:
                    # A positive sender match on a changed, already tracked row is sufficient
                    # even if the latest message was read before this poll. Never infer that
                    # a pre-existing read row is new merely because it just entered the view.
                    observed=now if forward and not baseline and not migrating and (unread or (old and direction=='contact')) else None
                    done=0
                self.db.execute('insert or replace into generic_inbox values(?,?,?,?)',(thread,json.dumps(digest),observed,done))
            self.db.execute('''delete from inbox_holds where not exists(select 1 from generic_inbox q
                where q.thread=inbox_holds.thread and q.observed=inbox_holds.observed and q.done=0
                and json_extract(q.fingerprint,'$[0]')=inbox_holds.digest)''')
            self.db.execute('''delete from inbox_priority where not exists(select 1 from generic_inbox q
                where q.thread=inbox_priority.thread and q.observed=inbox_priority.observed and q.done=0
                and json_extract(q.fingerprint,'$[0]')=inbox_priority.digest)''')
        if not forward: return []
        eligible=sorted((priority is None,effective_due(at,seconds,hold,priority),t,fp)
                        for t,fp,at,hold,priority in waiting_rows(self.db) if t in rows)
        return [(t,fp) for _,due,t,fp in eligible if due<=now][:3]

    def claim(self,thread,fp,*,now=None):
        now=time.time() if now is None else now
        with self.db:
            return self.db.execute('''update generic_inbox as q set done=1
                where thread=? and fingerprint=? and done=0 and observed is not null
                and not exists(select 1 from inbox_holds h where h.thread=q.thread and h.observed=q.observed
                    and h.digest=json_extract(q.fingerprint,'$[0]') and h.until>?)''',(thread,fp,now)).rowcount==1

    def change_pending(self,key,action,seconds=None,*,now=None,visible=None):
        now=time.time() if now is None else now
        if not isinstance(key,str) or not re.fullmatch(r'[0-9a-f]{64}',key): raise ValueError('Lượt chờ không hợp lệ')
        if not ((action in ('cancel','reply_now') and seconds is None) or
                (action=='delay' and type(seconds) is int and seconds in EXTENSIONS)):
            raise ValueError('Thao tác không hợp lệ')
        with self.db:
            self.db.execute('begin immediate')
            for thread,fp,observed,hold,priority in waiting_rows(self.db):
                if queue_key(thread,fp,observed)==key: break
            else: raise Conflict('Lượt này đã đổi hoặc bot đã bắt đầu xử lý.')
            cfg=load(self.db,thread if thread in THREAD else 'generic')
            if not cfg['enabled']: raise Conflict('Hồ sơ này đã tạm dừng.')
            if action=='reply_now':
                if visible is not None and visible.get(thread,{}).get('digest')!=json.loads(fp)[0]:
                    raise Conflict('Bot chưa xác minh được lượt này. Thử lại khi đoạn tin hiện lại.')
                if priority is None:
                    self.db.execute('delete from inbox_holds where thread=?',(thread,))
                    self.db.execute('insert or replace into inbox_priority values(?,?,?,?)',(thread,json.loads(fp)[0],observed,now))
                    assert self.db.execute('select at from inbox_priority where thread=?',(thread,)).fetchone()==(now,)
                return {'action':action,'due':now if priority is None else priority}
            self.db.execute('delete from inbox_priority where thread=?',(thread,))
            if action=='cancel':
                digest=json.loads(fp)[0]
                row=(visible or {}).get(thread,{})
                if row.get('digest')!=digest: row={}
                append_outcome(self.db,thread,digest,observed,{'state':'cancelled','name':row.get('name',''),
                    'incoming':[row['preview']] if row.get('preview') else []},now)
                self.db.execute('update generic_inbox set done=1 where thread=?',(thread,))
                self.db.execute('delete from inbox_holds where thread=?',(thread,))
                assert self.db.execute('select done from generic_inbox where thread=?',(thread,)).fetchone()==(1,)
                return {'action':action}
            due=max(now,effective_due(observed,cfg['seconds'],hold,None))+seconds
            self.db.execute('insert or replace into inbox_holds values(?,?,?,?)',(thread,json.loads(fp)[0],observed,due))
            assert self.db.execute('select until from inbox_holds where thread=?',(thread,)).fetchone()==(due,)
            return {'action':action,'due':due}

    def pending(self):
        return self.db.execute('select thread,fingerprint from generic_inbox where done=0 and observed is not null').fetchall()

    def cancelled_current(self):
        return self.db.execute('''select q.thread,q.fingerprint from generic_inbox q where q.done=1 and exists(
            select 1 from inbox_history h where h.thread=q.thread and h.observed=q.observed and h.state='cancelled'
              and h.digest=json_extract(q.fingerprint,'$[0]') and h.at>=?)''',(time.time()-TTL,)).fetchall()

    def retry_cancelled(self,item,*,visible,now=None):
        now=time.time() if now is None else now
        if not isinstance(item,str) or not re.fullmatch(r'[0-9a-f]{32}',item): raise ValueError('Lượt lịch sử không hợp lệ')
        with self.db:
            self.db.execute('begin immediate')
            row=self.db.execute('''select h.thread,h.digest,h.observed,h.name,h.incoming,q.fingerprint
                from inbox_history h join generic_inbox q on q.thread=h.thread and q.observed=h.observed
                where h.id=? and h.state='cancelled' and h.at>=? and q.done=1
                and h.digest=json_extract(q.fingerprint,'$[0]')''',(item,now-TTL)).fetchone()
            if not row: raise Conflict('Lượt đã đổi hoặc không thể trả lời lại.')
            thread,digest,observed,name,incoming,fp=row
            if visible.get(thread,{}).get('digest')!=digest:
                raise Conflict('Bot chưa xác minh được tin này vẫn là tin mới nhất.')
            named=thread in THREAD
            cfg=load(self.db,thread if named else 'generic')
            generation=(self.db.execute('select generation from inbox_named_state where thread=?',(thread,)) if named else
                self.db.execute('select generation from generic_state where id=1')).fetchone()
            if not cfg['enabled'] or generation!=(cfg['generation'],): raise Conflict('Hồ sơ đã tạm dừng hoặc vừa đổi trạng thái.')
            self.db.execute('update generic_inbox set observed=?,done=0 where thread=?',(now,thread))
            self.db.execute('insert or replace into inbox_priority values(?,?,?,?)',(thread,digest,now,now))
            append_outcome(self.db,thread,digest,now,{'state':'requeued','name':name,'incoming':json.loads(incoming)},now)
            assert self.db.execute('select observed,done from generic_inbox where thread=?',(thread,)).fetchone()==(now,0)
            return {'action':'retry','due':now}

    @staticmethod
    def digest(parts):
        return hashlib.sha256(json.dumps(parts,ensure_ascii=False).encode()).hexdigest()
