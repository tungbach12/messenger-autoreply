"""Local Hindsight adapter with fixed bank and thread mapping."""
from local_config import BANK, THREAD, COFFEE_CONTACTS, HINDSIGHT_BASE as BASE

import hashlib
import json
import re
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen
from collections import Counter
from statistics import median

SECRET = re.compile(r'(?i)https?://|\b(?:otp|password|pin|token|mật khẩu|chuyển khoản|căn cước|bệnh án)\b|[\w.+-]+@[\w.-]+\.[a-z]{2,}|\d{6,}')


def _api(contact, method, suffix, payload=None, timeout=12):
    req = Request(BASE + '/' + BANK[contact] + suffix, method=method,
                  headers={'Content-Type': 'application/json'},
                  data=None if payload is None else json.dumps(payload, ensure_ascii=False).encode())
    with urlopen(req, timeout=timeout) as response:
        body = response.read()
        return json.loads(body) if body else None


def recall_style(thread_id):
    if not BASE or THREAD.get(thread_id) not in BANK: return None
    contact = THREAD[thread_id]
    try:
        data = _api(contact, 'GET', '/documents/style-' + thread_id)
    except HTTPError as exc:
        if exc.code == 404:
            return None
        raise
    doc = data.get('document', data)
    for field in ('original_text', 'content', 'text'):
        if isinstance(doc.get(field), str):
            return doc[field][:1200]
    return None


def recall_for_thread(thread_id, topic):
    if not BASE or THREAD.get(thread_id) not in BANK: return []
    contact = THREAD[thread_id]
    if not isinstance(topic, str) or not 1 <= len(topic.strip()) <= 220 or SECRET.search(topic):
        return []
    data = _api(contact, 'POST', '/memories/recall', {
        'query': topic.strip(), 'budget': 'low', 'max_tokens': 420, 'types': ['world', 'experience'],
        'tags': ['confirmed-context', 'thread:' + thread_id], 'tags_match': 'all_strict', 'trace': False,
    })
    return [x['text'] for x in data['results'][:4] if isinstance(x.get('text'), str) and not SECRET.search(x['text'])]


def recall_history(thread_id, topic):
    if not BASE or THREAD.get(thread_id) not in BANK: return []
    """Explicit, thread-scoped historical lookup; never used by unattended drafting."""
    contact = THREAD[thread_id]
    if not isinstance(topic, str) or not 1 <= len(topic.strip()) <= 220 or SECRET.search(topic):
        return []
    data = _api(contact, 'POST', '/memories/recall', {
        'query': topic.strip(), 'budget': 'low', 'max_tokens': 550,
        'tags': ['chat-history', 'thread:' + thread_id], 'tags_match': 'all_strict', 'trace': False,
    })
    return [x['text'] for x in data['results'][:3] if isinstance(x.get('text'), str)]


def recall_manual_style(thread_id):
    if not BASE or THREAD.get(thread_id) not in BANK: return None
    """Compute surface-style signals locally from verified manual messages only."""
    contact = THREAD[thread_id]
    filters = urlencode([('tags','source:manual'),('tags','thread:'+thread_id),('tags_match','all_strict'),('limit','16')])
    rows = _api(contact,'GET','/documents?'+filters,timeout=4)['items']
    samples=[]
    for row in rows:
        tags=set(row.get('tags') or ())
        if not {'source:manual','thread:'+thread_id} <= tags:
            continue
        text=row.get('original_text')
        if text is None:
            text=_api(contact,'GET','/documents/'+quote(row['id']),timeout=4).get('original_text')
        if not isinstance(text,str) or not text.startswith('[manual] '):
            continue
        text=text.removeprefix('[manual] ').strip()
        if text and not text.startswith('[') and not SECRET.search(text):
            samples.append(text)
    if not samples:
        return None
    return summarize_style(samples)


def summarize_style(samples):
    """Surface statistics only: no chat phrases, identities or sensitive facts."""
    if not samples:
        return None
    allowed={'th','thôi','v','vậy','k','ko','không','dc','đc','r','rồi','tui','t','ông','oke','ok','bùn','buồn','nha','xíu','ủa'}
    forms=Counter(w for s in samples for w in re.findall(r'[^\W\d_]+',s.casefold()) if w in allowed)
    return {'sample_count':len(samples),'median_words':median([len(s.split()) for s in samples]),
            'ending_punctuation_count':sum(bool(re.search(r'[?!.,;]$',s)) for s in samples),
            'emoticon_count':sum(':))' in s for s in samples),
            'mock_sad_emoji_count':sum('🙁' in s for s in samples),
            'affectionate_emoji_count':sum(any(c in s for c in ('😘','🥰','💕','❤️','🫶')) for s in samples),
            'short_forms':dict(forms.most_common(9))}


def read_daily_style(thread_id):
    if not BASE or THREAD.get(thread_id) not in BANK: return None
    contact=THREAD[thread_id]
    try:
        doc=_api(contact,'GET','/documents/daily-manual-style-'+thread_id,timeout=3)
    except HTTPError as exc:
        if exc.code==404:
            return None
        raise
    if doc.get('bank_id')!=BANK[contact] or not {'daily-manual-style','thread:'+thread_id} <= set(doc.get('tags') or []):
        return None
    stats=json.loads(doc['original_text']).get('stats')
    if not isinstance(stats,dict) or type(stats.get('sample_count')) is not int or not 5<=stats['sample_count']<=60:
        return None
    keys={'sample_count','median_words','ending_punctuation_count','emoticon_count','mock_sad_emoji_count','affectionate_emoji_count'}
    result={k:v for k,v in stats.items() if k in keys and type(v) in (int,float) and 0<=v<=600}
    forms=stats.get('short_forms')
    allowed=set('th thôi v vậy k ko không dc đc r rồi tui t ông oke ok bùn buồn nha xíu ủa'.split())
    if isinstance(forms,dict):
        result['short_forms']={k:v for k,v in forms.items() if k in allowed and type(v) is int and 0<=v<=600}
    return result


def read_baseline_style(thread_id):
    if not BASE or THREAD.get(thread_id) not in BANK: return None
    """Read the pinned pre-automation aggregate, not the raw chat archive."""
    contact=THREAD[thread_id]
    try:
        doc=_api(contact,'GET','/documents/manual-baseline-'+thread_id,timeout=3)
    except HTTPError as e:
        if e.code==404:
            return None
        raise
    if not {'manual-style-baseline','thread:'+thread_id} <= set(doc.get('tags') or []):
        return None
    result=json.loads(doc['original_text'])
    return result if isinstance(result,dict) and 'sample_count' in result else None


def recall_banter_style(thread_id):
    if not BASE or THREAD.get(thread_id) not in BANK: return None
    if THREAD[thread_id] not in COFFEE_CONTACTS:
        return None
    try:
        doc=_api(THREAD[thread_id],'GET','/documents/banter-examples-'+thread_id,timeout=3)
    except HTTPError as e:
        if e.code==404:
            return None
        raise
    if not {'manual-banter-style','thread:'+thread_id} <= set(doc.get('tags') or []):
        return None
    result=json.loads(doc['original_text'])
    return result if isinstance(result,dict) and isinstance(result.get('patterns'),list) else None


def retain_owner_confirmed(thread_id, fact_key, fact):
    """Only trusted workflow code may invoke this with an owner-confirmed summary."""
    contact = THREAD[thread_id]
    if not re.fullmatch(r'[a-z0-9-]{1,45}', fact_key) or not isinstance(fact, str):
        raise ValueError('Invalid fact key or value')
    fact = fact.strip()
    if not 1 <= len(fact) <= 220 or '\n' in fact or SECRET.search(fact):
        raise ValueError('Fact not eligible for long-term retention')
    doc = 'note-' + hashlib.sha256((contact + ':' + thread_id + ':' + fact_key).encode()).hexdigest()[:24]
    _api(contact, 'POST', '/memories', {'async': False, 'items': [
        {'content': fact, 'context': 'Owner-confirmed communication context', 'document_id': doc,
         'tags': ['confirmed-context', 'thread:' + thread_id], 'resolve_entities': False},
    ]}, timeout=35)
    verified = _api(contact, 'GET', '/documents/' + quote(doc))
    if verified.get('id') != doc and verified.get('document_id') != doc:
        raise RuntimeError('Could not verify retained document')
    return doc
