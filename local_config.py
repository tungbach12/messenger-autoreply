"""Local configuration. Never import the production deployment's state."""
import json
import os
import re
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent
CONFIG = Path(os.environ.get('MESSENGER_CONFIG', ROOT / 'config.local.json'))
DATA = Path(os.environ.get('MESSENGER_DATA_DIR', ROOT / 'state')).expanduser().resolve()
DB = DATA / 'autoreply.sqlite3'
BROWSER_PROFILE = Path(os.environ.get('MESSENGER_BROWSER_PROFILE', Path.home() / 'snap/chromium/common/hermes-messenger-autoreply')).expanduser().resolve()
CHROMIUM = os.environ.get('MESSENGER_CHROMIUM', '/snap/bin/chromium')
HERMES = os.environ.get('MESSENGER_HERMES', str(Path.home() / '.local/bin/hermes'))
LIVE = os.environ.get('MESSENGER_LIVE_SEND') == '1'
if CONFIG.exists():
    config = json.loads(CONFIG.read_text())
else:
    config = {}
if not isinstance(config, dict):
    raise ValueError('Configuration must be a JSON object')
OWNER = config.get('owner_name', 'the account owner')
GENERIC_PROFILE = config.get('generic_profile', 'messengerreply')
HINDSIGHT_BASE = config.get('hindsight_base', '')
if HINDSIGHT_BASE:
    u = urlsplit(HINDSIGHT_BASE)
    if u.scheme not in ('http', 'https') or u.hostname not in ('127.0.0.1', '::1', 'localhost') or u.username or u.password or u.query or u.fragment:
        raise ValueError('Hindsight must use a private loopback URL')
    HINDSIGHT_BASE = HINDSIGHT_BASE.rstrip('/')

THREAD, LABELS, PROFILES, BANK, NICKNAMES, ALIASES = {}, {}, {}, {}, {}, {}
COFFEE_CONTACTS = set()
for row in config.get('contacts', []) + config.get('verified_sender_overrides', []):
    tid,title=row['thread_id'],row['title']
    if not re.fullmatch(r'[1-9][0-9]{4,24}',tid) or not title.strip() or (tid,title) in ALIASES:
        raise ValueError('Invalid or duplicate thread/title')
    if 'slug' in row:
        slug,profile=row['slug'],row['profile']
        if not re.fullmatch(r'[a-z][a-z0-9-]{0,31}',slug) or slug=='generic' or tid in THREAD or slug in LABELS:
            raise ValueError('Invalid or duplicate named contact')
        THREAD[tid], LABELS[slug], PROFILES[slug] = slug, title, profile
        if row.get('bank'): BANK[slug] = row['bank']
        if row.get('coffee_pings'): COFFEE_CONTACTS.add(slug)
    if row.get('nickname_composer'): NICKNAMES[tid] = title
    aliases=row.get('sender_aliases', [])
    if not isinstance(aliases,list) or not all(isinstance(a,str) and a.strip() and a.casefold()!='you' for a in aliases):
        raise ValueError('Invalid sender alias')
    ALIASES[(tid,title)] = tuple(aliases)


def prepare_state():
    os.umask(0o077)
    DATA.mkdir(parents=True, exist_ok=True, mode=0o700)
    if DATA.stat().st_mode & 0o077:
        raise PermissionError('State directory must be private (chmod 700)')
    if DB.exists() and DB.stat().st_mode & 0o077:
        raise PermissionError('Database must be private (chmod 600)')
