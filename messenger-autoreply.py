"""Watch the signed-in Messenger UI, with verified chat and send checks."""
import asyncio
import hashlib
import json
import logging
import re
import sqlite3
import time
from pathlib import Path
from urllib.parse import urlsplit

from playwright.async_api import Error as BrowserError, async_playwright

from reply_memory import SECRET, THREAD
from reply_pipeline import BOT_PREFIX, COFFEE_WORDS, coffee_ping, generate_draft, label_reply
from reply_settings import initialize as initialize_settings, load as load_settings
from live_archive import LiveArchive, SENSITIVE
from generic_inbox import InboxQueue, candidate
from reply_activity import ActivityEvent, ReplyActivity, activity_path
from reply_history import record_outcome
from local_config import LABELS as CONTACTS, NICKNAMES as NICKNAME_COMPOSER, ALIASES as CONTACT_SENDER_ALIASES, CHROMIUM, BROWSER_PROFILE as PROFILE, DB, LIVE, prepare_state
from reply_memory import BANK, BASE

ROOT = Path(__file__).resolve().parent
# Verified direct thread; stays in the neutral profile, not the personal allowlist.
# Exact thread/title pair, verified against its direct chat and rendered sender metadata.
ORIGIN = 'https://www.facebook.com'
POLL_SECONDS = 4
QUIET_SECONDS = 24 * 60 * 60
GENERIC_CONTEXT_LIMIT = 60
INBOX_GRID_TIMEOUT_MS = 15000
INBOX_RECOVERY_SECONDS = 15
ROWS = r'''(root,limit) => [...root.querySelectorAll('[role=article]')].slice(-limit).map(e=>{
 const label=e.querySelector('[aria-label]:not([role])')?.getAttribute('aria-label')||'';
 const parts=/^At (.+?), (.+?):\s*([\s\S]*)$/i.exec(label);
 const content=[...e.querySelectorAll('div[dir=auto]')].filter(n=>!n.closest('[role=toolbar],[role=button]')).map(n=>n.innerText.trim()).filter(Boolean);
 return {time:parts?.[1]||'',from:parts?.[2]||'',summary:parts?.[3]?.trim()||'',body:content.at(-1)||'',has_text:!!e.querySelector('div[dir=auto]'),media:!!e.querySelector('img[alt*="sticker" i], video, audio'), id:e.getAttribute('data-message-id')||''};
})'''


def normalized(raw, name, *, aliases=()):
    rows=[]
    names={name.casefold(), name.split()[-1].casefold(),*(alias.casefold() for alias in aliases)}
    for r in raw:
        who=r['from'].strip().casefold()
        role='owner' if who=='you' else 'contact' if who in names else 'unknown'
        body=''
        if not r['media'] and r.get('has_text') and (not r['body'] or r['body']==r['summary']):
            body=r['summary']
        clock=re.search(r'\b\d{1,2}:\d{2}(?:\s*[AP]M)?\s*$',r['time'],re.I)
        # Visible day labels can change at midnight; the clock portion remains stable.
        sig=hashlib.sha256(json.dumps([r['id'],role, clock.group(0).strip() if clock else '',r['summary']],ensure_ascii=False).encode()).hexdigest()
        label=' '.join(r['time'].split())[:64] if clock else None
        rows.append(dict(role=role,text=body,rendered=r['body'],sig=sig,time_label=label,today=bool(clock and clock.group(0).strip()==r['time'].strip())))
    return rows


def suffix(old, new):
    if old==new:
        return 0
    for overlap in range(min(len(old),len(new)),1,-1):
        if old[-overlap:]==new[:overlap]:
            return len(new)-overlap
    return None


def pending_text(rows):
    batch=[]
    for row in rows:
        if row['role']!='contact':
            return []
        if row['text']:
            if SECRET.search(row['text']) or SENSITIVE.search(row['text']):
                return []
            batch.append(row['text'])
    return batch[-8:]


def context_rows_for_reply(rows,pending_count,limit):
    if not 0 < pending_count < len(rows):
        return []
    return [r for r in rows[:-pending_count][-limit:] if r['role'] in ('owner','contact') and r['text'] and
            not (SECRET.search(r['text']) or SENSITIVE.search(r['text']))]


def recent_reply_context(rows, pending_count, *, limit=GENERIC_CONTEXT_LIMIT):
    """Use only verified preceding bubbles from the current thread."""
    prior=context_rows_for_reply(rows,pending_count,limit)
    return [('bot' if r['role']=='owner' and (r.get('automated') or BOT_PREFIX.match(r['text'].strip())) else r['role'],r['text'][:240]) for r in prior]


async def draft_generic(rows, pending_count, batch, cfg):
    return await draft_with_context('generic',rows,pending_count,batch,cfg)


async def draft_with_context(profile,rows,pending_count,batch,cfg):
    prior=context_rows_for_reply(rows,pending_count,GENERIC_CONTEXT_LIMIT)
    return await generate_draft(profile,batch,recent_reply_context(rows,pending_count),
                                delayed=True,owner_style=cfg['style'],
                                reply_mode=cfg.get('reply_mode','bot'),
                                conversation_times=[r.get('time_label') for r in prior],
                                incoming_time=rows[-1].get('time_label') if rows else None)


def merge_older_context(older, newer):
    a,b=([r['sig'] for r in x] for x in (older,newer))
    # Require a unique contiguous alignment; repeated short messages can be ambiguous.
    starts=[i for i in range(len(a)-1) if min(len(a)-i,len(b))>=2 and
            a[i:i+len(b)]==b[:min(len(a)-i,len(b))]]
    if len(starts)!=1:
        return None
    return older[:starts[0]]+newer


def delayed_text_warranted(batch, *, profile=None):
    return coffee_ping(profile,batch) or any(any(c.isalnum() for c in text) and text.strip().casefold() not in COFFEE_WORDS
               for text in batch)


class Ledger:
    def __init__(self,path):
        self.db=sqlite3.connect(path)
        self.db.execute('create table if not exists handled (thread text not null,event text not null,at real not null,status text not null, primary key(thread,event))')
        self.db.execute('create table if not exists reply_wait (thread text primary key, cursor text not null, due real, pending text not null, event text)')
        self.db.execute('create table if not exists reply_wait_policy (thread text primary key, minutes integer not null, generation integer not null)')
        self.db.execute('create table if not exists observed_bot_bubbles (thread text not null, sig text not null, primary key(thread,sig))')
        initialize_settings(self.db)

    def mark_bot(self,thread,sig):
        with self.db:
            self.db.execute('insert or ignore into observed_bot_bubbles values(?,?)',(thread,sig))

    def mark_context(self,thread,rows):
        known={sig for sig, in self.db.execute('select sig from observed_bot_bubbles where thread=?',(thread,))}
        exists=self.db.execute("select 1 from sqlite_master where name='archive_bot_attempt'").fetchone()
        hashes={h for h, in self.db.execute('select text_hash from archive_bot_attempt where thread=?',(thread,))} if exists else set()
        return [{**r,'automated':True} if r['role']=='owner' and (r['sig'] in known or LiveArchive.text_hash(r['text']) in hashes) else r for r in rows]

    def observe_delay(self,thread,rows,*,now=None):
        """Persist the verified cursor and observe-only deadline, without persisting text."""
        if thread not in THREAD or not rows:
            return None
        now=time.time() if now is None else now
        cfg=load_settings(self.db,thread)
        current=[r['sig'] for r in rows]
        saved=self.db.execute('select cursor,due,pending,event from reply_wait where thread=?',(thread,)).fetchone()
        old_policy=self.db.execute('select minutes,generation from reply_wait_policy where thread=?',(thread,)).fetchone() or (1440,0)
        policy=(cfg['minutes'],cfg['generation'])
        previous,due,pending,event=(json.loads(saved[0]),saved[1],json.loads(saved[2]),saved[3]) if saved else (None,None,[],None)
        delta=suffix(previous,current) if previous is not None else None
        if not cfg['enabled'] or policy[1]!=old_policy[1] or delta is None or rows[-1]['role']!='contact' or (pending and current[-len(pending):]!=pending and not delta):
            due,pending,event=None,[],None
        elif delta:
            if event and self.already_handled(thread,event):
                pending=[]
            for row in rows[-delta:]:
                if row['role']=='contact':
                    pending.append(row['sig'])
                else:
                    pending=[]
            pending=pending[-len(current):]
            due=now+cfg['minutes']*60 if pending else None
            # One claim for the observed burst; do not depend on viewport size at wake-up.
            event=hashlib.sha256(json.dumps([thread,now,current]).encode()).hexdigest() if pending else None
        elif due is not None and policy[0]!=old_policy[0]:
            # Recalculate from the original observation, but never send immediately on a shortening.
            due=max(now+cfg['minutes']*60 if policy[0]<old_policy[0] else now, due+(policy[0]-old_policy[0])*60)
        if previous!=current or (saved and saved[1]!=due) or not saved or policy!=old_policy:
            with self.db:
                self.db.execute('insert or replace into reply_wait values(?,?,?,?,?)',
                                (thread,json.dumps(current),due,json.dumps(pending),event))
                self.db.execute('insert or replace into reply_wait_policy values(?,?,?)',(thread,*policy))
        if (due is None or now<due or not pending or not event or self.already_handled(thread,event) or
                current[-len(pending):]!=pending):
            return None
        return event,len(pending)

    def already_handled(self,thread,key):
        return self.db.execute('select 1 from handled where thread=? and event=?',(thread,key)).fetchone() is not None

    def claim(self,thread,key):
        recent=self.db.execute("select count(*) from handled where thread=? and at>? and status in ('claimed','sent','partial','uncertain','reacted')",(thread,time.time()-3600)).fetchone()[0]
        if recent>=8:
            return False
        with self.db:
            return self.db.execute('insert or ignore into handled values (?,?,?,?)',(thread,key,time.time(),'claimed')).rowcount==1

    def set(self,thread,key,status):
        with self.db:
            self.db.execute('update handled set status=? where thread=? and event=?',(status,thread,key))


def browser_text(text):
    # Chromium uses NBSP to render repeated spaces in contenteditable fields.
    return text.replace('\u00a0',' ').replace('\r\n','\n').strip()


class ThreadReadError(RuntimeError):
    def __init__(self,code,*,transient=False):
        super().__init__(code)
        self.code=code
        self.transient=transient


class ThreadView:
    def __init__(self,page,thread,name=None):
        self.page=page
        self.thread=thread
        resolved=CONTACTS[THREAD[thread]] if thread in THREAD else name
        if not resolved or not resolved.strip(): raise ValueError('Verified chat title is required')
        self.name=resolved
        self.path='/messages/e2ee/t/'+thread+'/'
        self.sender_aliases=CONTACT_SENDER_ALIASES.get((thread,self.name),())
        self.warned_sender_alias=False

    async def open(self):
        r=await self.page.goto(ORIGIN+self.path,wait_until='domcontentloaded',timeout=26000)
        if not r or r.status>=400:
            raise RuntimeError('thread HTTP failure')
        await self.log().locator('[role=article]').last.wait_for(timeout=20000)
        if NICKNAME_COMPOSER.get(self.thread)==self.name:
            for _ in range(24):
                if await self.checked_composer() is not None: break
                await asyncio.sleep(.5)
            else: raise ThreadReadError('composer_not_verified')
        else:
            await self.composer().wait_for(timeout=12000)

    def log(self):
        return self.page.locator('[role=log]').filter(visible=True)

    def composer(self):
        label=json.dumps('Write to '+self.name,ensure_ascii=False)
        return self.page.locator('[role=textbox][contenteditable=true][aria-label='+label+']').filter(visible=True)

    async def check_thread_view(self,*,allow_empty=False):
        url=urlsplit(self.page.url)
        if url.scheme!='https' or url.hostname!='www.facebook.com' or url.path.rstrip('/')!=self.path.rstrip('/'):
            raise ThreadReadError('unexpected_thread_url')
        if await self.page.locator('[role=dialog],[role=alertdialog],input[type=password]').filter(visible=True).count():
            raise ThreadReadError('verification_visible')
        log=self.log()
        logs=await log.count()
        if not logs:
            if allow_empty: return None
            raise ThreadReadError('message_pane_not_rendered',transient=True)
        if logs!=1 or await log.get_attribute('aria-label',timeout=2000)!='Messages in conversation with '+self.name:
            raise ThreadReadError('thread_identity_not_verified')
        return log

    async def checked_composer(self):
        await self.check_thread_view()
        box=self.composer()
        if NICKNAME_COMPOSER.get(self.thread)==self.name:
            box=self.page.locator('[role=textbox][contenteditable=true]').filter(visible=True)
        count=await box.count()
        if count>1: raise ThreadReadError('composer_not_verified')
        return box if count==1 else None

    async def verify_direct_chat(self):
        """Wait for the information sidebar to hydrate before classifying a chat."""
        await self.check_thread_view()
        page=self.page
        members=page.get_by_text(re.compile(r'^(?:Chat members|Members|Add people)$',re.I)).filter(visible=True)
        info=page.get_by_role('button',name='Conversation information',exact=True).filter(visible=True)
        submenu=page.get_by_role('button',name='Chat Info',exact=True).filter(visible=True)
        profile=page.get_by_role('link',name='Profile',exact=True).filter(visible=True)
        opened=False
        expanded=False
        reason='conversation_info_not_rendered'
        deadline=time.monotonic()+8
        while time.monotonic()<deadline:
            if await members.count():
                raise ThreadReadError('group_controls_visible')
            profiles=await profile.count()
            if profiles>1: raise ThreadReadError('profile_link_ambiguous')
            if profiles==1:
                href=await profile.get_attribute('href',timeout=1500)
                if href and re.fullmatch(r'/(?:[1-9]\d{4,24}/?|profile\.php\?id=[1-9]\d{4,24})',href):
                    await self.check_thread_view()
                    if await members.count(): raise ThreadReadError('group_controls_visible')
                    return
                if href: raise ThreadReadError('profile_link_invalid')
            if not opened:
                count=await info.count()
                if count>1: raise ThreadReadError('conversation_info_ambiguous')
                if count==1:
                    await info.click(timeout=2500)
                    opened=True
                    reason='profile_link_not_rendered'
            elif not expanded:
                count=await submenu.count()
                if count>1: raise ThreadReadError('chat_info_ambiguous')
                if count==1 and not await profile.count():
                    open_state=await submenu.get_attribute('aria-expanded',timeout=1500)
                    if open_state!='true': await submenu.click(timeout=2500)
                    expanded=True
            await asyncio.sleep(.2)
        raise ThreadReadError(reason,transient=True)

    async def read(self):
        if await self.checked_composer() is None:
            raise ThreadReadError('composer_not_verified',transient=True)
        log=self.log()
        raw=await log.evaluate(ROWS,96,timeout=2500)
        rows=normalized(raw,self.name,aliases=self.sender_aliases)
        if not rows:
            raise ThreadReadError('message_rows_not_rendered',transient=True)
        if len(rows)<3 or rows[-1]['role']=='unknown':
            raise ThreadReadError('latest_sender_not_verified',transient=True)
        if (not self.warned_sender_alias and rows[-1]['role']=='contact' and
                raw[-1]['from'].strip().casefold() in {a.casefold() for a in self.sender_aliases}):
            logging.warning('Messenger sender label differs from display name; using verified thread alias')
            self.warned_sender_alias=True
        return rows

    async def recheck_context_tail(self,expected):
        """Wait briefly for the virtualized view to render; never accept another anchor."""
        for attempt in range(6):
            try:
                rows=await self.read()
            except ThreadReadError as exc:
                if not exc.transient or attempt==5:
                    raise
                await asyncio.sleep(.4)
            else:
                return rows if rows[-1]['role']=='contact' and rows[-1]['sig']==expected else None

    async def recheck_after_context(self,expected,*,direct):
        """Reload a stranded message pane once, before drafting, with the same anchor."""
        try:
            return await self.recheck_context_tail(expected)
        except ThreadReadError as exc:
            if not exc.transient:
                raise
            logging.info('Messenger reloading after context scope=%s reason=%s',THREAD.get(self.thread,'generic'),exc.code)
        # Revalidate the existing route and reject any verification dialog before navigating.
        await self.check_thread_view(allow_empty=True)
        await self.open()
        if direct:
            await self.verify_direct_chat()
        return await self.recheck_context_tail(expected)

    async def earlier_context(self, tail, pending_count):
        wanted=GENERIC_CONTEXT_LIMIT+pending_count
        if len(tail)>=wanted:
            return tail
        log=self.log()
        find_scroller=r'''root => {
          const first=root.querySelector('[role=article]'); if(!first)return null;
          const nodes=[...root.querySelectorAll('div')].filter(e=>e.clientHeight>100 && e.scrollHeight>e.clientHeight && /auto|scroll/.test(getComputedStyle(e).overflowY) && e.contains(first));
          for(let e=root; e; e=e.parentElement)if(e.clientHeight>100 && e.scrollHeight>e.clientHeight && /auto|scroll/.test(getComputedStyle(e).overflowY))nodes.push(e);
          return nodes.find(e=>e!==root && root.contains(e))||nodes[0]||null;
        }'''
        combined=tail
        handle=await log.evaluate_handle(find_scroller,timeout=2500)
        box=handle.as_element()
        origin=None
        try:
            if box is None:
                return tail
            origin=await box.evaluate('''e=>({top:e.scrollTop, fromBottom:e.scrollHeight-e.clientHeight-e.scrollTop,
                reversed:getComputedStyle(e).flexDirection==='column-reverse'||e.scrollTop<0})''')
            for _ in range(18):
                if len(combined)>=wanted or not await box.evaluate('''e=>{
                    if(!e.isConnected)return false;
                    const top=e.scrollTop;e.scrollTop-=Math.max(90,e.clientHeight*.43);return e.scrollTop!==top;
                }'''):
                    break
                await self.page.wait_for_timeout(650)
                older=normalized(await log.evaluate(ROWS,96,timeout=2500),self.name,aliases=self.sender_aliases)
                merged=merge_older_context(older,combined)
                if merged is not None:
                    combined=merged
        finally:
            try:
                if origin is not None:
                    await box.evaluate('''(e,origin)=>{
                        if(e.isConnected)e.scrollTop=!origin.reversed&&origin.fromBottom<=3?e.scrollHeight-e.clientHeight:origin.top;
                    }''',origin)
                    await self.page.wait_for_timeout(350)
            finally:
                await handle.dispose()
        return combined

    async def react_heart(self, expected):
        menus = self.page.get_by_role('menu', name='Messages reactions', exact=True).filter(visible=True)
        target = self.log().locator('[role=article]').last
        react = target.get_by_role('button', name='React with an emoji', exact=True).filter(visible=True)
        heart = menus.locator('[role=menuitemradio]').filter(has=self.page.locator('img[alt="❤"], img[alt="❤️"]')).filter(visible=True)

        async def current():
            last=(await self.read())[-1]
            return last['sig']==expected and last['role']=='contact' and not browser_text(await self.composer().inner_text())

        async def open_picker():
            if await menus.count() or not await current():
                return False
            await target.hover(timeout=2800)
            if await react.count()!=1 or not await current():
                return False
            await react.click(timeout=2800)
            await menus.wait_for(timeout=3000)
            return await menus.count()==1 and await heart.count()==1 and await current()

        if not await current():
            return 'stale'
        if await menus.count():
            return 'reaction_unavailable'
        try:
            if not await open_picker():
                return 'reaction_unavailable'
            # Never overwrite the owner's existing reaction, including an existing heart.
            checked=await menus.locator('[role=menuitemradio][aria-checked=true]').count()
            if await heart.get_attribute('aria-checked')=='true':
                return 'already_reacted'
            if checked or await heart.get_attribute('aria-checked')!='false' or not await current():
                return 'reaction_unavailable'
            await heart.click(timeout=3000)
            await menus.wait_for(state='hidden',timeout=5000)
            if not await open_picker():
                return 'uncertain'
            return 'reacted' if await heart.get_attribute('aria-checked')=='true' else 'uncertain'
        finally:
            if await menus.count():
                await self.page.keyboard.press('Escape')

    async def prepare_bubble(self,bubble,expected,role,send_check):
        rows=await self.read()
        if not send_check() or (rows[-1]['sig'],rows[-1]['role'])!=(expected,role):
            return 'stale',None
        composer=await self.checked_composer()
        if composer is None:
            raise ThreadReadError('composer_not_verified',transient=True)
        if (await composer.inner_text(timeout=2000)).strip():
            return 'busy',None
        await composer.fill(bubble,timeout=3500)
        check=await self.read()
        contents=browser_text(await composer.inner_text(timeout=2000))
        if not send_check() or (check[-1]['sig'],check[-1]['role'])!=(expected,role):
            if contents==browser_text(bubble):
                await composer.fill('',timeout=2500)
            return 'stale',None
        return ('ready',composer) if contents==browser_text(bubble) else ('busy',None)

    async def send_batch(self, replies, expected, archive=None, send_check=lambda: True, on_verified=None, on_attempt=None, *, direct=False, initial_role='contact'):
        verified=0
        prior_anchor=None
        for n,bubble in enumerate(replies):
            for attempt in range(2):
                try:
                    status,composer=await self.prepare_bubble(bubble,expected,'owner' if n else initial_role,send_check)
                    break
                except ThreadReadError as exc:
                    if attempt or not exc.transient or not send_check():
                        logging.info('Messenger submit precheck stopped scope=%s verified=%d reason=%s',THREAD.get(self.thread,'generic'),verified,exc.code)
                        return ('partial' if verified else 'preflight_error'),verified
                    logging.info('Messenger restoring before next submit scope=%s verified=%d reason=%s',THREAD.get(self.thread,'generic'),verified,exc.code)
                    try:
                        await self.check_thread_view(allow_empty=True)
                        await self.open()
                        if direct:
                            await self.verify_direct_chat()
                        if verified:
                            recent=await self.read()
                            if (recent[-1]['role']!='owner' or recent[-1]['sig']!=expected or
                                    recent[-2]['sig']!=prior_anchor or
                                    browser_text(replies[verified-1]) not in
                                    (browser_text(recent[-1]['text']),browser_text(recent[-1]['rendered']))):
                                logging.info('Messenger remaining bubbles blocked: prior automated reply no longer matches the tail')
                                return 'partial',verified
                    except (RuntimeError,BrowserError):
                        return ('partial' if verified else 'preflight_error'),verified
                except BrowserError:
                    return ('partial' if verified else 'preflight_error'),verified
            if status!='ready' or not send_check():
                return ('partial' if verified else status if status!='ready' else 'stale'),verified
            if archive is not None:
                archive.bot_attempt(self.thread,expected,bubble)
            if on_attempt is not None:
                on_attempt(expected,bubble)
            try:
                await composer.press('Enter',timeout=3500)
            except BrowserError:
                return 'uncertain',verified
            for _ in range(24):
                await self.page.wait_for_timeout(420)
                try:
                    fresh=await self.read()
                except ThreadReadError as exc:
                    if exc.transient: continue
                    return 'uncertain',verified
                except BrowserError:
                    return 'uncertain',verified
                last=fresh[-1]
                # Meta may decorate the accessible summary (emoji/labels); the rendered body
                # is checked only after matching the outbound sender and a changed signature.
                if (last['role']=='owner' and last['sig']!=expected and
                        browser_text(bubble) in (browser_text(last['text']),browser_text(last['rendered']))):
                    prior_anchor=expected
                    expected=last['sig']; verified+=1
                    if on_verified is not None:
                        on_verified(last['sig'])
                    if archive is not None:
                        archive.bot_verified(self.thread,fresh,bubble)
                    break
            else:
                return 'uncertain',verified
            if n+1<len(replies):
                await asyncio.sleep(1.1)
        return 'sent',verified


def target_key(rows):
    return hashlib.sha256(''.join(r['sig'] for r in rows[-7:]).encode()).hexdigest()


async def watch(view, ledger, opened=False, archive=None):
    name=THREAD[view.thread]
    if not opened:
        await view.open()
    await asyncio.sleep(2)
    for attempt in range(9):
        try:
            rows=await view.read()
            break
        except RuntimeError:
            if attempt==8:
                logging.error('startup guard contact=%s',name)
                raise
            await asyncio.sleep(2)
    old=[r['sig'] for r in rows]
    if archive is not None:
        prior=archive.load(view.thread)
        archive.observe(view.thread, rows, suffix(prior,old) if prior is not None else None)
    ledger.observe_delay(view.thread,rows)
    logging.info('ready contact=%s mode=live archive=%s wait_seconds=%d existing=%d',name,archive is not None,load_settings(ledger.db,view.thread)['minutes']*60,len(rows))
    while True:
        await asyncio.sleep(POLL_SECONDS)
        try:
            rows=await view.read()
        except Exception as e:
            logging.warning('paused contact=%s reason=%s',name,type(e).__name__)
            await asyncio.sleep(20)
            try:
                rows=await view.read()
                recovered=[r['sig'] for r in rows]
                if archive is not None:
                    archive.observe(view.thread,rows,suffix(old,recovered))
                old=recovered
            except Exception:
                continue
            continue
        now=[r['sig'] for r in rows]
        delta=suffix(old,now)
        if archive is not None and delta!=0:
            archive.observe(view.thread,rows,delta)
        if delta is None:
            logging.warning('rebaseline contact=%s reason=no-continuity',name)
        elif delta:
            logging.info('new activity contact=%s bubbles=%d last_role=%s',name,delta,rows[-1]['role'])
        old=now
        policy=load_settings(ledger.db,view.thread)
        eligible=ledger.observe_delay(view.thread,rows)
        if eligible is None or load_settings(ledger.db,view.thread)!=policy:
            continue
        key,new_count=eligible
        expected=rows[-1]['sig']
        batch=pending_text(rows[-new_count:])
        context=recent_reply_context(rows,new_count)
        if not ledger.claim(view.thread,key):
            continue
        if not delayed_text_warranted(batch,profile=view.thread):
            ledger.set(view.thread,key,'skip')
            logging.info('skipped contact=%s reason=ineligible',name)
            continue
        phase='draft'
        if not policy['enabled']:
            ledger.set(view.thread,key,'skip')
            continue
        try:
            replies=await generate_draft(view.thread,batch,context,delayed=True,owner_style=policy['style'],reply_mode=policy['reply_mode'])
            if not replies or any(SENSITIVE.search(s) for s in replies):
                status,sent='skip',0
            else:
                phase='send'
                status,sent=await view.send_batch(label_reply(replies,enabled=policy['show_bot_label']),expected,archive=archive,
                    send_check=lambda: load_settings(ledger.db,view.thread)==policy,
                    on_verified=lambda sig: ledger.mark_bot(view.thread,sig))
        except Exception as e:
            status,sent=('draft_error' if phase=='draft' else 'uncertain'),0
            logging.warning('batch failure contact=%s phase=%s error=%s',name,phase,type(e).__name__)
        ledger.set(view.thread,key,status)
        logging.info('outcome contact=%s status=%s verified_bubbles=%d',name,status,sent)


INBOX_ROWS=r'''links=>links.filter(e=>e.getClientRects().length).map(e=>{
 const r=e.closest('[role=row]')||e;
 const marks=[...r.querySelectorAll('[aria-label],[title],[role=status]')].map(x=>x.getAttribute('aria-label')||x.getAttribute('title')||x.textContent||'');
 const unread=marks.some(s=>/^(?:Unread|Unread message|Mark as read|Chưa đọc|Đánh dấu là đã đọc)$/i.test(s.trim()));
 const leaves=[...e.querySelectorAll('span')].filter(n=>!n.children.length&&n.getClientRects().length&&getComputedStyle(n).textOverflow==='ellipsis'&&n.innerText.trim());
 const lines=(e.innerText||'').split('\n').map(s=>s.trim()).filter(Boolean);
 const name=leaves[0]?.innerText.trim()||lines[0]||'';
 const line=leaves[1]?.innerText.trim()||(leaves.length===0?lines[1]:'')||'';
 const owner=/^(?:You|Bạn)\s*:/i.test(line);
 const prefix=line.indexOf(':');
 const senderMatches=prefix>0&&line.slice(0,prefix).trim().toLocaleLowerCase()===name.toLocaleLowerCase();
 // In a one-avatar direct inbox row, a real preview from the first two ellipsized spans
 // is unprefixed for inbound and has "You:" for outbound. Verify sender again inside chat.
 const images=r.querySelectorAll('img').length;
 const direction=owner?'owner':line&&(senderMatches||(leaves.length>=2&&images===1))?'contact':null;
 const preview=(senderMatches?line.slice(prefix+1):line).replace(/[\s\u00a0]+/g,' ').trim();
 return {href:e.href,name,text:e.innerText,preview,direction,images,unread};
})'''


async def watch_inbox(ctx,ledger,archive,activity,*,live_send=False):
    """Watch the list only; open a verified conversation only when its wait ends."""
    queue=InboxQueue(ledger.db)
    inbox=await ctx.new_page()
    ready=False
    failures=0
    while True:
        page=None
        stage='inbox_navigation'
        try:
            if inbox.is_closed():
                inbox=await ctx.new_page()
            if inbox.url!=ORIGIN+'/messages/' or failures:
                await inbox.goto(ORIGIN+'/messages/',wait_until='domcontentloaded',timeout=25000)
            if inbox.url!=ORIGIN+'/messages/':
                raise RuntimeError('unexpected_inbox_location')
            stage='inbox_grid'
            grid=inbox.get_by_role('grid',name='Chats',exact=True)
            await grid.wait_for(timeout=INBOX_GRID_TIMEOUT_MS)
            stage='inbox_rows'
            raw=await grid.locator('a[href*="/messages/e2ee/t/"]').evaluate_all(INBOX_ROWS)
            found={}
            visible=set()
            for row in raw:
                tid=candidate(row['href'],include_named=True)
                if tid and row['images']==1 and 0<len(row['name'])<=120:
                    visible.add(tid)
                    if row['preview']:
                        found[tid]=row
            rows={t:(queue.digest([x['preview']]),x['unread'],x['direction']) for t,x in found.items()}
            legacy={t:queue.digest([x['name'],x['text']]) for t,x in found.items()}
            scopes=(*THREAD,'generic')
            configs={s:load_settings(ledger.db,s) for s in scopes}
            due=[(scope,tid,fp) for scope in scopes for tid,fp in queue.observe(rows,scope=scope,legacy=legacy,
                   baseline=not ready or bool(failures))]
            activity.set_queue({tid:(found[tid]['name'],found[tid]['preview'],rows[tid][0])
                                for tid,fp in queue.pending()+queue.cancelled_current()
                                if tid in found and rows[tid][0]==json.loads(fp)[0] and rows[tid][2]!='owner'})
            activity.beat()
            if found and (not ready or failures):
                logging.info('inbox-list %s generic_candidates=%d named_visible=%d named_previews=%d unread_markers=%d',
                    'recovered' if failures else 'ready',sum(t not in THREAD for t in visible),
                    sum(t in THREAD for t in visible),sum(t in THREAD for t in found),sum(x['unread'] for x in found.values()))
            ready=ready or bool(found)
            failures=0
            stage='due_turn'
            for scope,tid,fp in due:
                cfg=configs[scope]
                if load_settings(ledger.db,scope)!=cfg or not queue.claim(tid,fp):
                    continue
                observed=ledger.db.execute('select observed from generic_inbox where thread=?',(tid,)).fetchone()[0]
                history={'state':'blocked','name':found[tid]['name'],'incoming':[found[tid]['preview']]}
                event=ActivityEvent(activity,scope,tid,history['name'],history['incoming'])
                event.update('opening')
                turn_stage='new_page'
                try:
                    for attempt in range(2):
                        turn_stage='new_page'
                        page=await ctx.new_page()
                        view=ThreadView(page,tid,found[tid]['name'])
                        try:
                            turn_stage='open_thread'
                            await view.open()
                            turn_stage='verify_direct_chat'
                            await view.verify_direct_chat()
                            turn_stage='read_thread'
                            tail=await view.read()
                            break
                        except (ThreadReadError, BrowserError) as exc:
                            if attempt or (isinstance(exc,ThreadReadError) and not exc.transient): raise
                            reason=exc.code if isinstance(exc,ThreadReadError) else type(exc).__name__
                            logging.info('Messenger retry before drafting scope=%s stage=%s reason=%s',THREAD.get(tid,'generic'),turn_stage,reason)
                            await page.close(); page=None
                            event.update('opening')
                    scoped_archive=archive if BASE and THREAD.get(scope) in BANK else None
                    if scoped_archive is not None:
                        sigs=[r['sig'] for r in tail]
                        prior=scoped_archive.load(tid)
                        scoped_archive.observe(tid,tail,suffix(prior,sigs) if prior is not None else None)
                    if tail[-1]['role']!='contact':
                        history['state']='stale'
                        continue
                    n=0
                    for r in reversed(tail):
                        if r['role']!='contact':break
                        n+=1
                    batch=pending_text(tail[-n:])
                    if not delayed_text_warranted(batch,profile=scope):
                        history['state']='skip'
                        continue
                    # Opening the chat is not permission to answer a message different from the one observed.
                    expected_text=' '.join(tail[-1]['text'].split()).casefold()
                    if not expected_text or expected_text!=found[tid]['preview'].casefold():
                        history['state']='stale'
                        continue
                    with activity.track(scope,tid,view.name,batch,event=event):
                        turn_stage='context'
                        expected=tail[-1]['sig']
                        try:
                            context_rows=await view.earlier_context(tail,n)
                        except BrowserError as exc:
                            logging.warning('Context expansion unavailable scope=%s error=%s',THREAD.get(tid,'generic'),type(exc).__name__)
                            context_rows=tail
                        try:
                            latest=await view.recheck_after_context(expected,direct=True)
                        except (ThreadReadError,BrowserError) as exc:
                            reason=exc.code if isinstance(exc,ThreadReadError) else type(exc).__name__
                            event.finish('context_error',0)
                            logging.warning('Context recheck stopped scope=%s reason=%s',THREAD.get(tid,'generic'),reason)
                            continue
                        if latest is None or load_settings(ledger.db,scope)!=cfg:
                            event.finish('stale',0)
                            continue
                        context_rows=ledger.mark_context(tid,context_rows)
                        turn_stage='draft'
                        event.update('drafting')
                        try:
                            replies=await draft_with_context(scope,context_rows,n,batch,cfg)
                        except Exception:
                            event.finish('draft_error',0)
                            raise
                        if not replies or any(SENSITIVE.search(t) for t in replies):
                            event.finish('skip',0)
                            continue
                        labeled=label_reply(replies,enabled=cfg['show_bot_label'])
                        if not live_send:
                            event.update('drafting',replies=labeled)
                            event.finish('draft_only',0)
                            continue
                        turn_stage='send'
                        event.update('sending',replies=labeled)
                        status,count=await view.send_batch(labeled,tail[-1]['sig'],archive=scoped_archive,
                            send_check=lambda: load_settings(ledger.db,scope)==cfg,
                            on_verified=lambda sig: ledger.mark_bot(tid,sig),
                            on_attempt=lambda sig,text: archive.bot_attempt(tid,sig,text) if scoped_archive is None else None,
                            direct=True)
                        event.finish(status,count)
                        logging.info('inbox outcome=%s contact=%s verified_bubbles=%d',status,THREAD.get(tid,'generic'),count)
                except (ThreadReadError,BrowserError) as exc:
                    reason=exc.code if isinstance(exc,ThreadReadError) else type(exc).__name__
                    logging.warning('Messenger turn stopped scope=%s stage=%s reason=%s',THREAD.get(tid,'generic'),turn_stage,reason)
                finally:
                    if event.data['state']=='opening':
                        event.finish(history['state'],0)
                    try:
                        record_outcome(ledger.db,tid,json.loads(fp)[0],observed,event.data)
                    except sqlite3.Error as exc:
                        logging.warning('Reply history write failed: %s',type(exc).__name__)
                    if page is not None:
                        await page.close(); page=None
        except Exception as exc:
            logging.warning('Messenger pass deferred stage=%s error=%s',stage,type(exc).__name__)
            if stage!='due_turn':
                failures+=1
                activity.inbox_unavailable()
                if failures%3==0 and not inbox.is_closed():
                    try: await asyncio.wait_for(inbox.close(),timeout=5)
                    except (TimeoutError,BrowserError): pass
                await asyncio.sleep(min(60,INBOX_RECOVERY_SECONDS*failures))
                continue
        await asyncio.sleep(15)


async def main():
    prepare_state()
    path=DB
    ledger=Ledger(path)
    archive=LiveArchive(ledger.db)
    activity=ReplyActivity(activity_path(path))
    async with async_playwright() as p:
        ctx=await p.chromium.launch_persistent_context(str(PROFILE),executable_path=CHROMIUM,chromium_sandbox=True,headless=True,args=['--disable-sync'],timeout=35000)
        try:
            sandbox=ctx.pages[0]
            await sandbox.goto('chrome://sandbox/',wait_until='domcontentloaded')
            if not await sandbox.get_by_text('You are adequately sandboxed.',exact=True).is_visible():
                raise RuntimeError('Browser sandbox not verified')
            await sandbox.close()
            async with asyncio.TaskGroup() as group:
                if BASE and BANK: group.create_task(archive.flush())
                group.create_task(watch_inbox(ctx,ledger,archive,activity,live_send=LIVE))
        finally:
            await ctx.close()


if __name__=='__main__':
    logging.basicConfig(level=logging.INFO,format='%(levelname)s %(message)s')
    asyncio.run(main())
