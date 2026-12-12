"""Browser round trip through an isolated HTTP server and SQLite store."""
import json,os,re,subprocess,sys,tempfile,time,urllib.request
from pathlib import Path
from playwright.sync_api import sync_playwright
from reply_memory import THREAD
from generic_inbox import InboxQueue
import sqlite3
root=Path(__file__).parent
with tempfile.TemporaryDirectory() as scratch:
    data=Path(scratch)/'settings.db'
    activity=data.with_suffix('.activity.json')
    srv=subprocess.Popen([sys.executable,str(root/'settings_web.py'),'--port','16083','--db',str(data)])
    try:
        url='http://127.0.0.1:16083'
        for _ in range(40):
            if srv.poll() is not None: raise RuntimeError('Isolated server exited')
            try:
                with urllib.request.urlopen(url+'/api/settings',timeout=1) as res: baseline=json.load(res)
                break
            except OSError: time.sleep(.1)
        else: raise RuntimeError('Isolated server not ready')
        assert [x['minutes'] for x in baseline['contacts']]==[1440,1440,60]
        req=urllib.request.Request(url+'/api/activity',headers={'X-Settings-Token':baseline['token']})
        with urllib.request.urlopen(req,timeout=2) as res:
            assert res.headers['Cache-Control']=='no-store' and not json.load(res)['connected']
        for headers in ({},{'X-Settings-Token':baseline['token'],'Sec-Fetch-Site':'cross-site'}):
            try: urllib.request.urlopen(urllib.request.Request(url+'/api/activity',headers=headers),timeout=2)
            except urllib.error.HTTPError as e: assert e.code==403
            else: raise AssertionError('Private activity read was allowed')
        with tempfile.TemporaryDirectory(dir=Path.home()/'snap/chromium/common',prefix='settings-test-') as profile, sync_playwright() as p:
            browser=p.chromium.launch_persistent_context(profile,executable_path='/snap/bin/chromium',chromium_sandbox=True)
            try:
                page=browser.pages[0]; errors=[]; page.on('pageerror',lambda e: errors.append(str(e)))
                page.goto(url)
                page.get_by_role('heading',name='Tự trả lời · An Demo').wait_for()
                q,k=THREAD
                with sqlite3.connect(data) as db:
                    queue=InboxQueue(db)
                    queue.observe({k:('initial',False)},scope=k)
                    queue.observe({k:('fixture',True)},scope=k)
                page.get_by_role('link',name='Trực tiếp',exact=True).click()
                page.locator('#live-status').get_by_text('Chưa có tín hiệu từ bot').wait_for()
                from reply_activity import ReplyActivity
                monitor=ReplyActivity(activity)
                monitor.set_queue({k:('Bình Demo','Gặp ở đâu?', 'fixture')})
                monitor.beat()
                inbound='Ở thư viện hả? <em>fixture</em>'
                with monitor.track(q,q,'An Demo',[inbound,'Mấy giờ?']) as event:
                    lane=page.locator('[data-lane="contact-a"]')
                    lane.get_by_text('Đang đọc ngữ cảnh',exact=True).wait_for()
                    lane.get_by_text(inbound,exact=True).wait_for()
                    assert lane.locator('em').count()==0
                    page.locator('[data-lane="contact-b"]').get_by_text('1 lượt đang chờ',exact=True).wait_for()
                    countdown=page.locator('[data-lane="contact-b"] .queue-countdown')
                    page.locator('[data-lane="contact-b"]').get_by_text('Gặp ở đâu?',exact=True).wait_for()
                    countdown.wait_for()
                    shown=countdown.inner_text()
                    page.wait_for_function("previous=>document.querySelector('[data-lane=\"contact-b\"] .queue-countdown').textContent!==previous",arg=shown,timeout=2500)
                    queued=page.locator('[data-lane="contact-b"] .queue-preview')
                    due=float(countdown.get_attribute('data-due'))
                    queued.get_by_role('combobox',name='Thời gian hoãn').select_option('900')
                    queued.get_by_role('button',name='Hoãn thêm',exact=True).click()
                    page.get_by_text('Đã hoãn lượt này.',exact=True).wait_for()
                    page.wait_for_function("due=>Number(document.querySelector('[data-lane=\"contact-b\"] .queue-countdown')?.dataset.due)===due",arg=due+900)
                    event.update('drafting')
                    lane.get_by_text('Đang soạn',exact=True).wait_for()
                    dot=lane.locator('.live-pulse').first
                    assert dot.evaluate('x=>getComputedStyle(x).animationName')!='none'
                    page.emulate_media(reduced_motion='reduce')
                    assert dot.evaluate('x=>getComputedStyle(x).animationName')=='none'
                    event.update('sending',replies=['ở thư viện nha'])
                    lane.get_by_text('Đang gửi',exact=True).wait_for()
                    lane.get_by_text('ở thư viện nha',exact=True).wait_for()
                    event.finish('sent',1)
                lane.locator('.live-state').get_by_text('Đã hiện trong chat',exact=True).wait_for()
                with monitor.track('generic','1000111','Chat kiểm thử',['OTP 123456']) as other:
                    other.finish('uncertain',0)
                generic=page.locator('[data-lane="generic"]')
                generic.get_by_text('Chưa xác nhận gửi',exact=True).wait_for()
                assert not page.get_by_text('OTP 123456').count()
                with monitor.track('generic','1000112','Chat một phần',['Tin thử']) as other:
                    other.update('sending',replies=['Phần đã hiện','Phần còn nháp'])
                    other.finish('partial',1)
                generic.locator('.reply-group').filter(has_text='Đã hiện trong chat').get_by_text('Phần đã hiện',exact=True).wait_for()
                generic.locator('.reply-group').filter(has_text='Bản soạn chưa gửi').get_by_text('Phần còn nháp',exact=True).wait_for()
                delay_change=page.evaluate('''async ()=>{
                    const current=await (await fetch('/api/settings')).json();
                    const k=current.contacts.find(c=>c.slug==='contact-b');
                    const set=async (seconds,revision)=>{
                        const r=await fetch('/api/settings',{method:'POST',headers:{'Content-Type':'application/json','X-Settings-Token':current.token},
                          body:JSON.stringify({id:k.id,enabled:k.enabled,seconds,style:k.style,revision})});
                        if(!r.ok)throw Error(await r.text());return (await r.json()).contacts.find(c=>c.id===k.id);
                    };
                    const changed=await set(k.seconds+960,k.revision);
                    const a=await (await fetch('/api/activity',{headers:{'X-Settings-Token':current.token}})).json();
                    const next=a.lanes.find(l=>l.slug===k.slug).queue[0];
                    await set(k.seconds,changed.revision);
                    return {before:k.due,after:next.due,preview:next.preview};
                }''')
                assert delay_change['after']-delay_change['before']==60 and delay_change['preview']=='Gặp ở đâu?',delay_change
                from reply_history import record_outcome
                with sqlite3.connect(data) as db:
                    for i in range(12):
                        record_outcome(db,q,'historical',i,{'state':'sent','name':'An Demo',
                            'incoming':[f'Tin giả lập {i}'],'replies':['Đã đọc'],'count':1})
                reply_now=queued.get_by_role('button',name='Trả lời ngay',exact=True)
                page.once('dialog',lambda dialog: dialog.dismiss())
                reply_now.click()
                assert reply_now.is_enabled()
                page.once('dialog',lambda dialog: dialog.accept())
                reply_now.click()
                page.get_by_text('Đã yêu cầu bot trả lời ngay.',exact=True).wait_for()
                queued.get_by_text('Chờ bot xử lý ngay',exact=True).wait_for()
                assert reply_now.is_disabled()
                stale=page.evaluate('''async ()=>{
                    const s=await (await fetch('/api/settings')).json();
                    if(s.contacts.find(l=>l.slug==='contact-b').seconds!==86400)throw Error('Reply now changed the profile delay');
                    const a=await (await fetch('/api/activity',{headers:{'X-Settings-Token':s.token}})).json();
                    const turn=a.lanes.find(l=>l.slug==='contact-b').queue[0];
                    if(!turn.priority||turn.due>a.now)throw Error('Turn is not due');
                    return turn.key;
                }''')
                page.once('dialog',lambda dialog: dialog.accept())
                queued.get_by_role('button',name='Hủy lượt',exact=True).click()
                page.get_by_text('Đã hủy lượt này.',exact=True).wait_for()
                queued.wait_for(state='detached')
                assert page.evaluate('''async key=>{
                    const s=await (await fetch('/api/settings')).json();
                    const write=token=>fetch('/api/queue',{method:'POST',headers:{'Content-Type':'application/json',...(token?{'X-Settings-Token':token}:{})},body:JSON.stringify({key,action:'cancel'})});
                    return [(await write(s.token)).status,(await write()).status];
                }''',stale)==[409,403]
                page.get_by_role('link',name='Lịch sử',exact=True).click()
                cancelled=page.locator('.history-entry').filter(has_text='Đã hủy')
                cancelled.get_by_text('Tin đến: Gặp ở đâu?',exact=True).wait_for()
                assert page.locator('.history-entry').count()==10
                first=page.locator('.history-entry').all_inner_texts()
                page.get_by_role('button',name='Trang sau',exact=True).click()
                page.get_by_text('Trang 2',exact=True).wait_for()
                assert page.locator('.history-entry').count()==3
                assert not set(first)&set(page.locator('.history-entry').all_inner_texts())
                page.get_by_role('button',name='Trang trước',exact=True).click()
                cancelled.get_by_text('Đã hủy',exact=True).wait_for()
                page.once('dialog',lambda dialog: dialog.accept())
                cancelled.get_by_role('button',name='Trả lời lại',exact=True).click()
                page.get_by_text('Đã yêu cầu trả lời lại',exact=True).wait_for()
                assert not cancelled.get_by_role('button',name='Trả lời lại',exact=True).count()
                assert page.evaluate("async()=> (await fetch('/api/history')).status")==403
                page.set_viewport_size({'width':320,'height':568})
                assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
                page.get_by_role('link',name='Trực tiếp',exact=True).click()
                queued.get_by_text('Chờ bot xử lý ngay',exact=True).wait_for()
                print('Persistent history pages, cancelled preview, retry and private read: PASS (isolated DB)')
                for width,height in [(320,568),(844,390),(1440,900)]:
                    page.set_viewport_size({'width':width,'height':height})
                    assert page.evaluate('document.documentElement.scrollWidth<=innerWidth'),width
                    assert generic.is_visible()
                if os.getenv('MESSENGER_TEST_SCREENSHOT'):
                    page.screenshot(path=os.environ['MESSENGER_TEST_SCREENSHOT'],full_page=True)
                print('Live activity lanes, real HTTP refresh, reduced motion, and sensitive filtering: PASS (isolated DB)')
                page.emulate_media(reduced_motion='no-preference')
                page.get_by_role('link',name='Cài đặt',exact=True).click()
                page.get_by_role('heading',name='Tự trả lời · An Demo').wait_for()
                page.locator('#preview-text').fill('☕')
                page.get_by_role('button',name='Xem bot rep',exact=True).click()
                page.get_by_text(re.compile(r'^An Demo:\s*\[bot\] ☕{1,5}$')).wait_for(timeout=5000)
                assert page.evaluate('''() => {
                    const rect=s=>document.querySelector(s).getBoundingClientRect();
                    const a=rect('.stage'), e=rect('.editor'), p=rect('#preview-form');
                    return Math.abs(a.top-e.top)<2 && a.width<e.width*.8 &&
                           Math.abs(p.left-a.left)<2 && p.top>=a.bottom && p.bottom<=innerHeight &&
                           document.querySelector('#deadline').hidden &&
                           !document.body.innerText.includes('Mascot minh họa');
                }'''), 'Wide settings should pair a compact left preview with a wider editor'
                page.get_by_role('button',name='1 giờ',exact=True).click()
                page.locator('#style').fill('ít trêu')
                page.locator('#enabled').uncheck()
                page.locator('#show-bot-label').uncheck()
                page.locator('#reply-mode').select_option('mimic')
                page.get_by_role('button',name='Lưu cài đặt').click()
                page.get_by_text('Đã lưu',exact=True).wait_for()
                page.reload(); page.get_by_role('heading',name='Tự trả lời · An Demo').wait_for()
                assert page.locator('#minutes').input_value()=='60' and page.locator('#style').input_value()=='ít trêu'
                assert not page.locator('#enabled').is_checked()
                assert not page.locator('#show-bot-label').is_checked()
                assert page.locator('#reply-mode').input_value()=='mimic'
                page.get_by_role('button',name='Bình Demo',exact=True).click()
                assert page.locator('#avatar').get_attribute('data-slug')=='contact-b' and page.locator('#minutes').input_value()=='1440'
                assert page.locator('#enabled').is_checked() and not page.locator('#style').input_value()
                assert page.locator('#show-bot-label').is_checked()
                assert page.locator('#reply-mode').input_value()=='bot'
                reject=page.evaluate("async()=> (await fetch('/api/settings',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'})).status")
                assert reject==403
                page.get_by_role('button',name='Chat khác',exact=True).click()
                assert page.locator('#minutes').input_value()=='60'
                for button,seconds in [('15 giây',15),('Ngay lập tức',0)]:
                    page.get_by_role('button',name=button,exact=True).click()
                    page.get_by_role('button',name='Lưu cài đặt').click()
                    page.get_by_text('Đã lưu',exact=True).wait_for()
                    page.reload(); page.get_by_role('button',name='Chat khác',exact=True).click()
                    assert page.locator('#unit').input_value()=='seconds'
                    assert page.locator('#minutes').input_value()==str(seconds)
                page.locator('#preview-text').fill('OTP 123456')
                page.get_by_role('button',name='Xem bot rep',exact=True).click()
                page.get_by_text('Bot chọn không rep.',exact=False).wait_for()
                page.get_by_role('button',name='An Demo',exact=True).click()
                assert not page.locator('#preview-output').inner_text() and not page.locator('#preview-text').input_value(), 'Do not show another chat’s test under the selected profile'
                page.get_by_role('button',name='Chat khác',exact=True).click()
                for width,height,mode in [(320,568,'phone'),(375,667,'phone'),(390,844,'phone'),(430,932,'phone'),(600,800,'tablet'),(768,1024,'tablet'),(820,1180,'tablet'),(667,375,'landscape'),(844,390,'landscape'),(1024,768,'desktop'),(1366,768,'desktop'),(1440,900,'desktop'),(1920,1080,'desktop')]:
                    page.set_viewport_size({'width':width,'height':height})
                    page.evaluate('window.scrollTo(0,0)')
                    metrics=page.evaluate('''() => {
                       const sel=s=>document.querySelector(s).getBoundingClientRect();
                       const a=sel('.stage'), e=sel('.editor'), v=sel('.figure'), title=sel('#title');
                       return {overflow:document.documentElement.scrollWidth>innerWidth, beside:e.left>a.right-1 && Math.abs(e.top-a.top)<2,
                           stacked:e.top>=a.bottom, figure:v.height, title:title.bottom, firstPreset:sel('.preset').bottom, presets:[...document.querySelectorAll('.preset')].every(b=>b.getBoundingClientRect().height>=44)};
                    }''')
                    assert not metrics['overflow'] and metrics['presets'],(width,height,metrics)
                    if mode=='desktop':
                        assert metrics['beside'],(width,height,metrics)
                    elif mode=='landscape':
                        assert metrics['beside'] and metrics['firstPreset']<=height,(width,height,metrics)
                    elif mode=='tablet':
                        assert metrics['stacked'] and 110<=metrics['figure']<=190 and metrics['title']<=height,(width,height,metrics)
                    else:
                        assert metrics['stacked'] and metrics['figure']<=105 and metrics['title']<=height,(width,height,metrics)
                    page.locator('#save').scroll_into_view_if_needed()
                    assert page.locator('#save').is_visible()
                    print(f'{width}x{height}: {mode} PASS')
                page.emulate_media(reduced_motion='reduce'); assert page.locator('.orb').evaluate('x=>getComputedStyle(x).animationName')=='none'
                for width,height in [(844,390),(390,650),(320,568)]:
                    page.set_viewport_size({'width':width,'height':height})
                    page.evaluate("window.scrollTo(0,document.documentElement.scrollHeight)")
                    m=page.evaluate('''() => {
                        const stage=document.querySelector('.stage').getBoundingClientRect();
                        const tabs=document.querySelector('#tabs').getBoundingClientRect();
                        const test=document.querySelector('#preview-button').getBoundingClientRect();
                        return {y:scrollY, top:stage.top, tabsTop:tabs.top, tabsBottom:tabs.bottom,
                                testTop:test.top, testBottom:test.bottom, stageBottom:stage.bottom};
                    }''')
                    assert m['y']>35 and 0<=m['top']<=20 and 0<=m['tabsTop']<m['tabsBottom']<=height,(width,m)
                    assert 0<=m['testTop']<m['testBottom']<=height,(width,m)
                    if width<650:
                        assert m['stageBottom']<m['testTop'],(width,m)
                    print(f'{width}x{height}: chat selector remains visible at bottom')
                if os.getenv('MESSENGER_SETTINGS_SHOTS'):
                    for width,height in [(1440,900),(390,844)]:
                        page.set_viewport_size({'width':width,'height':height})
                        page.get_by_role('button',name='Bình Demo',exact=True).click()
                        page.evaluate('window.scrollTo(0,0)')
                        page.screenshot(path=f"{os.environ['MESSENGER_SETTINGS_SHOTS']}/messenger-settings-{width}.png",full_page=True)
                assert not errors,errors
            finally: browser.close()
        print('Browser save, reload, separate SVGs/settings, denied tokenless write, mobile and reduced motion: PASS (isolated DB)')
    finally:
        srv.terminate(); srv.wait(timeout=5)
