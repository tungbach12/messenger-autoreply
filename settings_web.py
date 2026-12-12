"""Private allowlisted settings panel. Bind to loopback only."""
import argparse
import asyncio
import json
import os
import secrets
import sqlite3
from threading import BoundedSemaphore
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import time
from urllib.parse import parse_qs, urlsplit

from reply_settings import Conflict, initialize, load, save
from reply_memory import THREAD
from reply_activity import activity_path, snapshot
from generic_inbox import InboxQueue, effective_due, queue_key, waiting_rows
from reply_history import history_page
from local_config import DB, LABELS, prepare_state

ROOT=Path(__file__).resolve().parent
PREVIEW_SLOTS=BoundedSemaphore(2)

class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args): pass

    def output(self,status,value,kind='application/json'):
        data=json.dumps(value,ensure_ascii=False).encode() if kind=='application/json' else value
        self.send_response(status)
        self.send_header('Content-Type',kind+'; charset=utf-8')
        self.send_header('Content-Length',str(len(data)))
        self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('X-Frame-Options','DENY')
        self.send_header('Referrer-Policy','no-referrer')
        self.send_header('Content-Security-Policy',"default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
        self.end_headers(); self.wfile.write(data)

    def valid_host(self):
        return self.request_origin() is not None

    def request_origin(self):
        h=self.headers.get('Host','')
        if h.startswith('127.0.0.1:') and h.split(':',1)[1].isdigit():
            return 'http://'+h
        # Serve strips externally supplied identity headers before setting its own.
        # Trust this header only on the loopback backend and for the exact Serve host.
        owner=getattr(self.server,'tailnet_owner','')
        if (owner and h==self.server.tailnet_host and
                secrets.compare_digest(self.headers.get('Tailscale-User-Login','').encode(),owner.encode())):
            return 'https://'+h
        return None

    def open_db(self):
        return sqlite3.connect(self.server.db,timeout=4)

    def state(self):
        from contextlib import closing
        with closing(self.open_db()) as db:
            waiting=waiting_rows(db)
            def entry(k,name,slug):
                cfg=load(db,k)
                due=min((effective_due(at,cfg['seconds'],hold,priority) for tid,_,at,hold,priority in waiting
                         if (tid==k if k in THREAD else tid not in THREAD)),default=None) if cfg['enabled'] else None
                return {'id':k,'name':name,'slug':slug,'due':due,**cfg}
            return [entry(k,LABELS[v],v) for k,v in THREAD.items()]+[entry('generic','Chat khác','generic')]

    def do_GET(self):
        if not self.valid_host(): return self.output(403,{'error':'Địa chỉ truy cập không hợp lệ'})
        if self.path=='/':
            return self.output(200,self.server.html,'text/html')
        if self.path=='/api/settings':
            return self.output(200,{'contacts':self.state(),'token':self.server.token})
        path=urlsplit(self.path)
        if self.path=='/api/activity' or path.path=='/api/history':
            if (self.headers.get('Sec-Fetch-Site','same-origin')!='same-origin' or
                    not secrets.compare_digest(self.headers.get('X-Settings-Token',''),self.server.token)):
                return self.output(403,{'error':'Tải lại trang để kết nối'})
            try:
                if path.path=='/api/history':
                    from contextlib import closing
                    args=parse_qs(path.query,keep_blank_values=True,max_num_fields=1)
                    if set(args)-{'before'} or ('before' in args and not args['before'][0].isascii()):
                        raise ValueError('Trang không hợp lệ')
                    before=int(args['before'][0]) if 'before' in args else None
                    _,_,visible=snapshot(activity_path(self.server.db),with_queue=True)
                    with closing(self.open_db()) as db:
                        return self.output(200,history_page(db,before=before,visible=visible))
                return self.output(200,self.activity())
            except ValueError:
                return self.output(400,{'error':'Trang không hợp lệ'})
            except sqlite3.Error:
                return self.output(503,{'error':'Đang bận, thử lại sau'})
        self.output(404,{'error':'Không tìm thấy'})

    def activity(self):
        from contextlib import closing
        now=time.time()
        connected,events,previews=snapshot(activity_path(self.server.db),now,with_queue=True)
        with closing(self.open_db()) as db:
            waiting=waiting_rows(db)
            lanes=[]
            for scope,slug in [*THREAD.items(),('generic','generic')]:
                cfg=load(db,scope)
                queue=[]
                if cfg['enabled']:
                    for tid,fp,observed,hold,priority in waiting:
                        if (tid==scope if scope in THREAD else tid not in THREAD):
                            row=previews.get(tid,{})
                            if row.get('digest')!=json.loads(fp)[0]: row={}
                            queue.append({'name':row.get('name') or LABELS.get(slug,'Cuộc chat đang chờ'),
                                          'preview':row.get('preview'),'due':effective_due(observed,cfg['seconds'],hold,priority),
                                          'priority':priority is not None,
                                          'visible':bool(row),'key':queue_key(tid,fp,observed)})
                queue.sort(key=lambda item:item['due'])
                items=[{k:v for k,v in e.items() if k not in ('thread','scope')} for e in events if e['scope']==scope]
                lanes.append({'slug':slug,'name':LABELS.get(slug,'Chat khác'),'enabled':cfg['enabled'],
                              'waiting':len(queue),'due':queue[0]['due'] if queue else None,'queue':queue,'items':items[:6]})
        return {'connected':connected,'now':now,'lanes':lanes}

    def do_POST(self):
        from contextlib import closing
        origin=self.request_origin()
        if (not origin or self.headers.get('Origin')!=origin or
            self.headers.get('Sec-Fetch-Site','same-origin')!='same-origin' or
            not secrets.compare_digest(self.headers.get('X-Settings-Token',''),self.server.token)):
            return self.output(403,{'error':'Yêu cầu không hợp lệ. Tải lại trang.'})
        if self.path not in ('/api/settings','/api/preview','/api/queue'): return self.output(404,{'error':'Không tìm thấy'})
        if self.headers.get('Content-Type','').split(';')[0]!='application/json': return self.output(415,{'error':'Dữ liệu không hợp lệ'})
        try:
            length=int(self.headers.get('Content-Length','0'))
            if not 0<length<=10000: raise ValueError('Dữ liệu vượt giới hạn')
            d=json.loads(self.rfile.read(length)); assert isinstance(d,dict)
            if self.path=='/api/preview':
                return self.preview(d)
            if self.path=='/api/queue':
                if set(d) not in ({'key','action'},{'key','action','seconds'}): raise ValueError('Thao tác không hợp lệ')
                if d['action']=='retry' and 'seconds' in d: raise ValueError('Thao tác không hợp lệ')
                with closing(self.open_db()) as db:
                    q=InboxQueue(db)
                    if d['action'] in ('reply_now','retry','cancel'):
                        connected,_,previews=snapshot(activity_path(self.server.db),with_queue=True)
                        if d['action']!='cancel' and not connected:
                            raise Conflict('Bot đang mất kết nối. Thử lại khi bot hoạt động.')
                        if d['action']=='retry':
                            result=q.retry_cancelled(d['key'],visible=previews)
                        else:
                            result=q.change_pending(d['key'],d['action'],d.get('seconds'),visible=previews)
                    else:
                        result=q.change_pending(d['key'],d['action'],d.get('seconds'))
                return self.output(200,result)
            unit='seconds' if 'seconds' in d else 'minutes'
            keys={'id','enabled',unit,'style','revision'}
            if not keys<=d.keys()<=keys|{'show_bot_label','reply_mode'} or d['id'] not in {*THREAD,'generic'}: raise ValueError('Cài đặt không hợp lệ')
            if 'reply_mode' in d and d['reply_mode'] not in ('bot','mimic'):
                raise ValueError('Chế độ trả lời không hợp lệ')
            if 'show_bot_label' in d and type(d['show_bot_label']) is not bool:
                raise ValueError('Cài đặt nhãn bot không hợp lệ')
            with closing(self.open_db()) as db:
                cfg=save(db,d['id'],d['enabled'],d[unit],d['style'],expected_revision=d['revision'],unit=unit,show_bot_label=d.get('show_bot_label'),reply_mode=d.get('reply_mode'))
                assert load(db,d['id'])==cfg
            self.output(200,{'contacts':self.state(),'token':self.server.token})
        except Conflict as e: self.output(409,{'error':str(e)})
        except (AssertionError,ValueError,TypeError,KeyError) as e: self.output(400,{'error':str(e) or 'Dữ liệu không hợp lệ'})
        except sqlite3.Error: self.output(503,{'error':'Đang bận, thử lại sau'})

    def preview(self,d):
        from contextlib import closing
        from reply_pipeline import generate_draft, label_reply
        from reply_memory import SECRET
        from live_archive import SENSITIVE
        if set(d)!={'id','text'} or d['id'] not in {*THREAD,'generic'} or not isinstance(d['text'],str) or not 1<=len(d['text'].strip())<=600:
            raise ValueError('Chọn hồ sơ và nhập tin nhắn thử tối đa 600 ký tự')
        text=d['text'].strip()
        if SECRET.search(text) or SENSITIVE.search(text):
            return self.output(200,{'bubbles':[],'sent':False})
        if not PREVIEW_SLOTS.acquire(blocking=False):
            return self.output(429,{'error':'Đang có lượt thử khác'})
        try:
            with closing(self.open_db()) as db: cfg=load(db,d['id'])
            r=asyncio.run(generate_draft(d['id'],[text],delayed=True,owner_style=cfg['style'],reply_mode=cfg['reply_mode']))
            if any(SENSITIVE.search(t) for t in r): r=[]
            self.output(200,{'bubbles':label_reply(r,enabled=cfg['show_bot_label']),'sent':False})
        except Exception:
            self.output(503,{'error':'Không tạo được bản nháp. Thử lại sau.'})
        finally:
            PREVIEW_SLOTS.release()

if __name__=='__main__':
    p=argparse.ArgumentParser(); p.add_argument('--port',type=int,default=16082); p.add_argument('--db',type=Path,default=DB); a=p.parse_args()
    from contextlib import closing
    os.umask(0o077)
    if a.db.resolve()==DB: prepare_state()
    with closing(sqlite3.connect(a.db)) as db:
        initialize(db)
        InboxQueue(db)
    with ThreadingHTTPServer(('127.0.0.1',a.port),Handler) as app:
        app.db=a.db; app.html=(ROOT/'settings.html').read_bytes(); app.token=secrets.token_urlsafe(32)
        app.tailnet_owner=os.getenv('MESSENGER_SETTINGS_TAILNET_OWNER','')
        app.tailnet_host=os.getenv('MESSENGER_SETTINGS_TAILNET_HOST','')
        app.serve_forever()
