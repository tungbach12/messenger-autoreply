"""Local fixture: test actual browser sending and verification without touching Messenger."""
import asyncio
import importlib.util
import tempfile
import json
import sys
from unittest.mock import AsyncMock, patch
from pathlib import Path

from playwright.async_api import async_playwright

spec=importlib.util.spec_from_file_location('live',Path(__file__).with_name('messenger-autoreply.py'))
assert spec is not None and spec.loader is not None
live=importlib.util.module_from_spec(spec)
spec.loader.exec_module(live)
THREAD='900000001'

HTML='''<!doctype html><a href="/1234567">Profile</a><div role="log" aria-label="Messages in conversation with An Demo" id="log"></div>
<div role="textbox" contenteditable="true" aria-label="Write to An Demo" id="box" style="min-height:24px"></div>
<script>
function add(sender,message) {const a=document.createElement('div');a.setAttribute('role','article');const l=document.createElement('span');l.setAttribute('aria-label','At 12:30, '+sender+': '+message);const t=document.createElement('div');t.dir='auto';t.style.whiteSpace='pre-wrap';t.textContent=message;a.append(l,t);log.appendChild(a);}
add('You','Đã hẹn');add('An Demo','Ở đâu?');add('An Demo','Mấy giờ?');
box.addEventListener('keydown',e=>{if(e.key==='Enter'){e.preventDefault();add('You',box.innerText);box.innerText='';}});
function reactionTarget(row) {
 const btn=document.createElement('button');btn.setAttribute('aria-label','React with an emoji');btn.textContent='react';row.append(btn);
 btn.onclick=()=>{const m=document.createElement('div');m.setAttribute('role','menu');m.setAttribute('aria-label','Messages reactions');
 const heart=document.createElement('button');heart.setAttribute('role','menuitemradio');heart.setAttribute('aria-checked',String(row.dataset.hearted==='true'));const icon=document.createElement('img');icon.alt='❤';heart.append(icon);
 heart.onclick=()=>{row.dataset.hearted=String(row.dataset.hearted!=='true');m.remove()};m.append(heart);document.body.append(m)};
}
document.addEventListener('keydown',e=>{if(e.key==='Escape')document.querySelector('[role=menu]')?.remove()});
</script>'''

async def main(*, live_send=True):
    async with async_playwright() as pw:
        profile=tempfile.TemporaryDirectory(dir=Path.home()/'snap/chromium/common',prefix='reply-test-')
        b=await pw.chromium.launch_persistent_context(profile.name,executable_path='/snap/bin/chromium',chromium_sandbox=True)
        page=b.pages[0]
        await page.route('https://www.facebook.com/**', lambda route:route.fulfill(status=200,body=HTML,content_type='text/html; charset=utf-8'))
        v=live.ThreadView(page,THREAD)
        await v.open()
        rows=await v.read()
        await page.evaluate("reactionTarget(log.lastElementChild)")
        assert await v.react_heart(rows[-2]['sig'])=='stale'
        assert await v.react_heart(rows[-1]['sig'])=='reacted'
        assert await v.react_heart(rows[-1]['sig'])=='already_reacted'
        assert await v.log().locator('[role=article]').last.get_attribute('data-hearted')=='true'
        assert live.pending_text(rows[-2:])==['Ở đâu?','Mấy giờ?']
        assert live.pending_text([dict(role='contact',text='OTP 123456')])==[]
        assert live.suffix([r['sig'] for r in rows],[r['sig'] for r in rows])==0
        assert await v.send_batch(['Tin nhắn tự động: Quán cũ.'],'stale')==('stale',0)
        out=await v.send_batch(['Tin nhắn tự động: Quán cũ.','17:30 nha.'],rows[-1]['sig'])
        assert out==('sent',2) and (await v.read())[-1]['text']=='17:30 nha.'
        code='def dem():\n    for i in range(101):\n        print(i)'
        class ModelProcess:
            returncode=0
            async def communicate(self, prompt):
                assert 'đếm' in json.loads(prompt)['incoming'][0]
                event={'type':'result','exit_code':0,'text':json.dumps({'replies':['python nè',code]})}
                return json.dumps(event).encode(), b''
        with patch('reply_pipeline.recall_for_thread',return_value=[]), patch('reply_pipeline.recall_style',return_value=None), patch('reply_pipeline.recall_manual_style',return_value=None), patch('reply_pipeline.asyncio.create_subprocess_exec',new=AsyncMock(return_value=ModelProcess())):
            draft=await live.generate_draft(THREAD,['code 1 hàm đếm từ 0 - 100 cho tui đi'])
        assert draft==['python nè',code]
        outcome=await v.send_batch(draft,(await v.read())[-1]['sig'],initial_role='owner')
        assert outcome==('sent',2),(outcome,await v.composer().inner_text(),await v.composer().text_content())
        assert (await v.read())[-1]['rendered'].replace('\u00a0',' ')==code
        # A virtualized pane exposes only 15 rows per scroll position.
        await page.evaluate('''() => {
            const source=[]; for(let i=0;i<65;i++)source.push({who:i===64?'An Demo':'You',text:'fixture '+i});
            log.textContent='';const box=document.createElement('div');box.style.cssText='height:160px;overflow:auto';log.append(box);
            const track=document.createElement('div');track.style.cssText='height:1300px;position:relative';box.append(track);
            function render(){const start=Math.min(50,Math.floor(box.scrollTop/20));track.textContent='';for(let i=start;i<Math.min(start+15,65);i++){
              const a=document.createElement('div');a.setAttribute('role','article');a.style.cssText=`position:absolute;top:${i*20}px`;
              const l=document.createElement('span');l.setAttribute('aria-label',`At 12:30, ${source[i].who}: ${source[i].text}`);
              const t=document.createElement('div');t.dir='auto';t.textContent=source[i].text;a.append(l,t);track.append(a);
            }}box.onscroll=render;box.scrollTop=1300;render();
        }''')
        tail=await v.read()
        extended=await v.earlier_context(tail,1)
        context=live.recent_reply_context(extended,1,limit=60)
        assert len(context)==60 and context[0]==('owner','fixture 4'),context
        assert (await v.read())[-1]['sig']==tail[-1]['sig']
        # Some Messenger panes use a reversed scroll origin: at the newest end
        # scrollTop is zero. Scrolling to positive scrollHeight is not a reset.
        await page.evaluate('''() => {
            const pane=log.firstElementChild;
            pane.style.flexDirection='column-reverse';
            let top=0;
            Object.defineProperty(pane,'scrollTop',{get:()=>top,set:n=>{
                top=n;
                if(n!==0){
                    log.lastElementChild.querySelector('[role=article]:last-child span').setAttribute('aria-label','Loading');
                }else{
                    log.lastElementChild.querySelector('[role=article]:last-child span').setAttribute('aria-label','At 12:30, An Demo: fixture 64');
                }
            }});
        }''')
        await v.earlier_context(tail,1)
        assert (await v.read())[-1]['sig']==tail[-1]['sig'], 'Reading context did not restore the original scroll origin'
        await page.evaluate('''() => {
            const newest=log.querySelector('[role=article]:last-child span');
            newest.setAttribute('aria-label','Loading');
            setTimeout(()=>newest.setAttribute('aria-label','At 12:30, An Demo: fixture 64'),550);
        }''')
        assert (await v.recheck_context_tail(tail[-1]['sig']))[-1]['sig']==tail[-1]['sig']
        await page.evaluate("log.querySelector('[role=article]:last-child span').setAttribute('aria-label','At 12:31, You: đã rep tay')")
        assert await v.recheck_context_tail(tail[-1]['sig']) is None
        await page.evaluate("const dialog=document.createElement('div');dialog.setAttribute('role','dialog');dialog.textContent='verification fixture';document.body.append(dialog)")
        try:
            await v.recheck_context_tail(tail[-1]['sig'])
        except live.ThreadReadError as exc:
            assert exc.code=='verification_visible'
        else:
            raise AssertionError('Verification dialog was not treated as a hard stop')
        # Messenger can keep the correct log but render zero articles after a scroll.
        # Reloading the verified chat can recover it, but the original anchor must match.
        await v.open()
        expected=(await v.read())[-1]['sig']
        await page.locator('#log').evaluate("e=>e.replaceChildren()")
        assert (await v.recheck_after_context(expected,direct=False))[-1]['sig']==expected
        await page.locator('#log').evaluate("e=>e.replaceChildren()")
        newer=HTML.replace("add('An Demo','Mấy giờ?');","add('An Demo','Mấy giờ?');add('You','đã rep tay');")
        recovery_route=lambda route:route.fulfill(status=200,body=newer,content_type='text/html; charset=utf-8')
        await page.route('https://www.facebook.com/**', recovery_route)
        assert await v.recheck_after_context(expected,direct=False) is None
        await page.unroute('https://www.facebook.com/**',recovery_route)
        await v.open()
        expected=(await v.read())[-1]['sig']
        await page.locator('#box').evaluate("e=>e.addEventListener('input',()=>log.replaceChildren(),{once:true})")
        attempts=[]
        assert await v.send_batch(['fixture recovery'],expected,on_attempt=lambda s,t:attempts.append(t))==('sent',1)
        assert attempts==['fixture recovery']
        await v.open()
        expected=(await v.read())[-1]['sig']
        await page.locator('#box').evaluate("e=>e.addEventListener('input',()=>log.replaceChildren(),{once:true})")
        await page.route('https://www.facebook.com/**',recovery_route)
        assert await v.send_batch(['fixture stale'],expected,on_attempt=lambda s,t:attempts.append(t))==('stale',0)
        assert attempts==['fixture recovery']
        await page.unroute('https://www.facebook.com/**',recovery_route)
        # Once the first bubble is visible, a transient loss of the pane must not
        # throw away the unsent second bubble or submit the first bubble again.
        continuation_bubbles=['fixture first stable','fixture second pending']
        for newer_inbound in (False,True):
            opens=0
            async def continuation_route(route):
                nonlocal opens
                opens+=1
                body=HTML
                if opens>1:
                    extra="add('You','fixture first stable');"
                    if newer_inbound: extra+="add('An Demo','Tin mới');"
                    body=body.replace('</script>',extra+'</script>')
                await route.fulfill(status=200,body=body,content_type='text/html; charset=utf-8')
            await page.route('https://www.facebook.com/**',continuation_route)
            await v.open()
            expected=(await v.read())[-1]['sig']
            await page.locator('#box').evaluate("e=>e.addEventListener('input',()=>{if(e.innerText==='fixture second pending')log.replaceChildren()}, {once:false})")
            submitted=[]
            outcome=await v.send_batch(continuation_bubbles,expected,on_attempt=lambda sig,text:submitted.append(text))
            assert outcome==(('partial',1) if newer_inbound else ('sent',2)),(outcome,submitted,opens)
            assert submitted==(continuation_bubbles[:1] if newer_inbound else continuation_bubbles) and opens==2
            await page.unroute('https://www.facebook.com/**',continuation_route)
        with tempfile.TemporaryDirectory() as d:
            ledger=live.Ledger(Path(d)/'ledger.db'); key=live.target_key(rows)
            assert ledger.claim(THREAD,key) and not ledger.claim(THREAD,key)
            ledger.set(THREAD,key,'sent')
            assert ledger.already_handled(THREAD,key)
            from reply_activity import ReplyActivity, snapshot
            from reply_settings import save
            from live_archive import LiveArchive
            cfg=live.load_settings(ledger.db,THREAD)
            save(ledger.db,THREAD,True,3600,'',expected_revision=cfg['revision'],unit='seconds')
            from generic_inbox import waiting_rows, queue_key

            inbox='''<style>.summary{display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}</style>
            <div role="grid" aria-label="Chats"><div role="row"><a href="/messages/e2ee/t/900000001/">
            <img alt=""><span class="summary">An Demo</span><span class="summary" id="snippet">Tóm tắt cũ</span>
            <span>·</span><span id="age">2m</span></a></div></div>'''
            await b.route('https://www.facebook.com/**',lambda route:route.fulfill(status=200,
                body=inbox if route.request.url.endswith('/messages/') else HTML,content_type='text/html; charset=utf-8'))
            activity_file=Path(d)/'activity.json'; monitor=ReplyActivity(activity_file)
            reached=asyncio.Event()
            async def answer(scope, context, pending, batch, config):
                assert scope==THREAD and batch==['Ở đâu?','Mấy giờ?']
                up,events=snapshot(activity_file)
                assert up and events[0]['state']=='drafting' and events[0]['incoming']==batch
                reached.set()
                return ['17:30 nha.']
            real_open=live.ThreadView.open
            open_calls=0
            async def open_with_transient_failure(view):
                nonlocal open_calls
                open_calls+=1
                if open_calls==1: raise live.ThreadReadError('message_pane_not_rendered',transient=True)
                await real_open(view)
            real_context=live.ThreadView.earlier_context
            async def context_with_stalled_pane(view,tail,n):
                context=await real_context(view,tail,n)
                await view.log().evaluate('e=>e.replaceChildren()')
                return context
            with patch.object(live,'draft_with_context',new=answer),patch.object(live.ThreadView,'open',new=open_with_transient_failure),patch.object(live.ThreadView,'earlier_context',new=context_with_stalled_pane):
                task=asyncio.create_task(live.watch_inbox(b,ledger,LiveArchive(ledger.db),monitor,**({'live_send':True} if live_send else {})))
                try:
                    for _ in range(80):
                        if snapshot(activity_file)[0]:break
                        await asyncio.sleep(.1)
                    inbox_page=next(pg for pg in b.pages if pg.url.endswith('/messages/'))
                    assert not reached.is_set()
                    await inbox_page.locator('#snippet').evaluate("e=>e.textContent='Mấy giờ?'")
                    for _ in range(200):
                        waiting=waiting_rows(ledger.db)
                        if waiting:break
                        await asyncio.sleep(.1)
                    assert len(waiting)==1 and not reached.is_set()
                    assert sum(pg.url.endswith(f'/{THREAD}/') for pg in b.pages)==1, 'Watcher opened the fixture chat before its deadline'
                    key=queue_key(*waiting[0][:3])
                    up,_,visible=snapshot(activity_file,with_queue=True)
                    assert up
                    from reply_history import history_page
                    queue=live.InboxQueue(ledger.db)
                    queue.change_pending(key,'cancel',visible=visible)
                    cancelled=history_page(ledger.db,visible=visible)['items'][0]
                    assert cancelled['can_retry'] and cancelled['incoming']==['Mấy giờ?']
                    assert queue.retry_cancelled(cancelled['id'],visible=visible)['action']=='retry'
                    await asyncio.wait_for(reached.wait(),20)
                    final='sent' if live_send else 'draft_only'
                    count=int(live_send)
                    for _ in range(40):
                        _,events=snapshot(activity_file)
                        if events and events[0]['state']==final:break
                        await asyncio.sleep(.1)
                    assert events[0]['state']==final and events[0]['count']==count and events[0]['replies']==['[bot] 17:30 nha.'],events
                    assert ledger.db.execute('select count(*) from archive_bot_attempt').fetchone()==(count,)
                    assert open_calls==3
                    history=history_page(ledger.db,visible=visible)['items']
                    assert [r['state'] for r in history]==[final,'requeued','cancelled'] and not any(r['can_retry'] for r in history)
                    assert activity_file.stat().st_mode & 0o777==0o600
                    assert snapshot(activity_file,now=events[0]['at']+301)==(False,[])
                    async def read_summary():
                        return (await inbox_page.locator('a[href*="/messages/e2ee/t/"]').evaluate_all(live.INBOX_ROWS))[0]
                    first=await read_summary()
                    await inbox_page.locator('#age').evaluate("e=>e.textContent='3m'")
                    assert first['preview']==(await read_summary())['preview']=='Mấy giờ?'
                    await inbox_page.locator('#snippet').evaluate("e=>e.textContent='You: 17:30 nha.'")
                    assert (await read_summary())['direction']=='owner'
                finally:
                    task.cancel()
                    await asyncio.gather(task,return_exceptions=True)
                print(f'Watcher fixture ({final}): cancelled turn restored, processed once and recorded in history')
        print('Verified local two-bubble send, read-back, stale recipient state, sensitive skip and persistent dedup')
        await b.close()

async def recovery_fixture():
    async with async_playwright() as pw, asyncio.timeout(35):
        with tempfile.TemporaryDirectory(dir=Path.home()/'snap/chromium/common',prefix='reply-recovery-') as profile, tempfile.TemporaryDirectory() as d:
            b=await pw.chromium.launch_persistent_context(profile,executable_path='/snap/bin/chromium',chromium_sandbox=True,timeout=18000)
            from reply_activity import ReplyActivity, snapshot
            from live_archive import LiveArchive
            inbox='''<style>.summary{display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}</style>
            <div role="grid" aria-label="Chats"><div role="row"><a href="/messages/e2ee/t/900000001/">
            <img alt=""><span class="summary">An Demo</span><span class="summary">Tóm tắt cũ</span></a></div></div>'''
            ledger=live.Ledger(Path(d)/'ledger.db')
            queue=live.InboxQueue(ledger.db)
            queue.observe({THREAD:('old',False)},scope=THREAD)
            queue.observe({THREAD:(queue.digest(['Tóm tắt cũ']),True,'contact')},scope=THREAD)
            initial=ledger.db.execute('select observed from generic_inbox where thread=?',(THREAD,)).fetchone()
            before=len(b.pages)
            loads=0
            async def flaky_inbox(route):
                nonlocal loads
                loads+=1
                await route.fulfill(status=200,body='<!doctype html><p>Loading</p>' if loads==1 else inbox,
                                    content_type='text/html; charset=utf-8')
            await b.route('https://www.facebook.com/**',flaky_inbox)
            status=Path(d)/'activity.json'
            with patch.object(live,'INBOX_GRID_TIMEOUT_MS',250,create=True),patch.object(live,'INBOX_RECOVERY_SECONDS',.15,create=True):
                task=asyncio.create_task(live.watch_inbox(b,ledger,LiveArchive(ledger.db),ReplyActivity(status)))
                try:
                    for _ in range(40):
                        if snapshot(status)[0]:break
                        await asyncio.sleep(.1)
                    assert loads==2 and snapshot(status)[0], f'Inbox did not recover after a same-URL grid timeout (loads={loads})'
                    assert queue.pending()==[(THREAD,json.dumps([queue.digest(['Tóm tắt cũ']),False,'contact']))]
                    assert ledger.db.execute('select observed from generic_inbox where thread=?',(THREAD,)).fetchone()==initial
                    assert len(b.pages)==before+1
                finally:
                    task.cancel(); await asyncio.gather(task,return_exceptions=True)
            print('Watcher recovered a stalled inbox without opening a chat or losing a pending turn')
            await b.close()

async def nickname_fixture():
    from reply_activity import ActivityEvent, ReplyActivity, snapshot
    tid='900000003'; name='Chat Demo'
    async with async_playwright() as pw, asyncio.timeout(32):
        with tempfile.TemporaryDirectory(dir=Path.home()/'snap/chromium/common',prefix='reply-nickname-') as profile, tempfile.TemporaryDirectory() as d:
            b=await pw.chromium.launch_persistent_context(profile,executable_path='/snap/bin/chromium',chromium_sandbox=True,timeout=18000)
            page=b.pages[0]
            html=HTML.replace('<a href="/1234567">Profile</a>','').replace('An Demo',name).replace('Write to '+name,'Write to full name')
            await page.route('https://www.facebook.com/**',lambda route:route.fulfill(status=200,body=html,content_type='text/html; charset=utf-8'))
            view=live.ThreadView(page,tid,name)
            await page.goto(live.ORIGIN+view.path)
            assert await view.checked_composer() is not None, 'Known nickname thread must accept the sole editable composer with a different label'
            assert (await view.read())[-1]['role']=='contact'
            await page.evaluate('''() => setTimeout(()=>{
                const button=document.createElement('button');button.textContent='Conversation information';document.body.append(button);
                button.onclick=()=>setTimeout(()=>{
                    const info=document.createElement('button');info.textContent='Chat Info';document.body.append(info);
                    info.onclick=()=>setTimeout(()=>{
                        const link=document.createElement('a');link.textContent='Profile';link.href='/1234567';document.body.append(link);
                    },250);
                },300);
            },300)''')
            await view.verify_direct_chat()
            await page.evaluate("document.body.append(Object.assign(document.createElement('button'), {textContent:'Chat members'}))")
            try: await view.verify_direct_chat()
            except live.ThreadReadError as exc: assert exc.code=='group_controls_visible' and not exc.transient
            else: raise AssertionError('A group was accepted as a direct chat')
            await page.locator('#log').evaluate("e=>e.setAttribute('aria-label','Wrong chat')")
            try: await view.checked_composer()
            except live.ThreadReadError as exc: assert exc.code=='thread_identity_not_verified'
            else: raise AssertionError('Wrong log accepted')
            await page.locator('#log').evaluate("(e,label)=>e.setAttribute('aria-label',label)",'Messages in conversation with '+name)
            await page.locator('#box').evaluate('e=>e.after(e.cloneNode())')
            try: await view.checked_composer()
            except live.ThreadReadError as exc: assert exc.code=='composer_not_verified'
            else: raise AssertionError('Ambiguous composer accepted')
            monitor=ReplyActivity(Path(d)/'activity.json'); monitor.beat()
            event=ActivityEvent(monitor,'generic',tid,name,['Mấy giờ?']); event.update('opening')
            assert snapshot(monitor.path)[1][0]['state']=='opening'
            event.finish('blocked',0)
            assert snapshot(monitor.path)[1][0]['state']=='blocked'
            nhu='900000004'
            async def nhu_page(route):
                body=HTML.replace('An Demo','Chi Demo').replace("add('Chi Demo',", "add('Chi',")

                await route.fulfill(status=200,body=body,content_type='text/html; charset=utf-8')
            await page.route('https://www.facebook.com/**',nhu_page)
            nhu_view=live.ThreadView(page,nhu,'Chi Demo')
            await nhu_view.open()
            await nhu_view.verify_direct_chat()
            current=await nhu_view.read()
            assert current[-1]['role']=='contact' and current[-1]['text']=='Mấy giờ?'
            assert await nhu_view.recheck_context_tail(current[-1]['sig'])
            assert await nhu_view.send_batch(['chưa rõ giờ'],current[-1]['sig'],direct=True)==('sent',1)
            another=live.ThreadView(page,'900000005','Chi Demo')
            await another.open()
            try: await another.read()
            except live.ThreadReadError as exc: assert exc.code=='latest_sender_not_verified'
            else: raise AssertionError('An unverified thread borrowed a verified sender alias')
            await b.close()
    print('Verified nickname routing and sender-alias read/recheck/send in the local fixture')

if __name__=='__main__':
    if '--draft-only' in sys.argv:
        asyncio.run(main(live_send=False))
    elif '--nickname' in sys.argv:
        asyncio.run(nickname_fixture())
    else:
        if '--recovery' not in sys.argv: asyncio.run(main())
        asyncio.run(recovery_fixture())
        if '--recovery' not in sys.argv: asyncio.run(nickname_fixture())
