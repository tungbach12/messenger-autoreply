"""Shared, allowlisted watcher settings; no browser session or chat access."""
from reply_memory import THREAD
MAX_SECONDS=604800
REPLY_MODES=('bot','mimic')

DEFAULT={'enabled':True,'minutes':1440,'style':'','revision':0,'generation':0}

class Conflict(ValueError):
    pass

def initialize(db):
    db.execute('create table if not exists reply_settings (thread text primary key, enabled integer not null, minutes integer not null, style text not null, revision integer not null, generation integer not null)')
    db.execute('create table if not exists reply_seconds (thread text primary key, seconds integer not null)')
    db.execute('create table if not exists reply_labels (thread text primary key, enabled integer not null)')
    db.execute('create table if not exists reply_modes (thread text primary key, mode text not null)')
    db.commit()

def load(db, thread):
    if thread not in THREAD and thread!='generic':
        raise KeyError('Unknown conversation')
    row=db.execute('select enabled,minutes,style,revision,generation from reply_settings where thread=?',(thread,)).fetchone()
    result=dict(zip(DEFAULT,(bool(row[0]),*row[1:]))) if row else {**DEFAULT,'minutes':60} if thread=='generic' else DEFAULT.copy()
    override=db.execute('select seconds from reply_seconds where thread=?',(thread,)).fetchone()
    result['seconds']=override[0] if override else result['minutes']*60
    label=db.execute('select enabled from reply_labels where thread=?',(thread,)).fetchone()
    result['show_bot_label']=bool(label[0]) if label else True
    mode=db.execute('select mode from reply_modes where thread=?',(thread,)).fetchone()
    result['reply_mode']=mode[0] if mode else 'bot'
    return result

def save(db, thread, enabled, duration, style, *, expected_revision, unit='minutes', show_bot_label=None,reply_mode=None):
    if reply_mode is not None and reply_mode not in REPLY_MODES:
        raise ValueError('Chế độ trả lời không hợp lệ')
    if show_bot_label is not None and type(show_bot_label) is not bool:
        raise ValueError('Cài đặt nhãn bot không hợp lệ')
    if type(enabled) is not bool or type(duration) is not int or unit not in ('minutes','seconds'):
        raise ValueError('Thời gian chờ không hợp lệ')
    seconds=duration*(60 if unit=='minutes' else 1)
    if not 0<=seconds<=MAX_SECONDS:
        raise ValueError('Thời gian chờ phải từ 0 giây đến 7 ngày')
    if not isinstance(style,str) or len(style)>1200 or any(ord(c)<32 and c not in '\n\t' for c in style):
        raise ValueError('Ghi chú tối đa 1200 ký tự')
    if type(expected_revision) is not int or expected_revision<0:
        raise ValueError('Phiên bản cài đặt không hợp lệ')
    initialize(db)
    with db:
        db.execute('begin immediate')
        old=load(db,thread)
        if old['revision']!=expected_revision:
            raise Conflict('Cài đặt đã đổi ở nơi khác. Tải lại trước khi lưu.')
        style=style.strip()
        show_bot_label=old['show_bot_label'] if show_bot_label is None else show_bot_label
        reply_mode=old['reply_mode'] if reply_mode is None else reply_mode
        if (enabled,seconds,style,show_bot_label,reply_mode)!=(old['enabled'],old['seconds'],old['style'],old['show_bot_label'],old['reply_mode']):
            db.execute('insert or replace into reply_settings values(?,?,?,?,?,?)',
                       (thread,int(enabled),(seconds+59)//60,style,old['revision']+1,old['generation']+int(enabled!=old['enabled'])))
            db.execute('insert or replace into reply_seconds values(?,?)',(thread,seconds))
            db.execute('insert or replace into reply_labels values(?,?)',(thread,int(show_bot_label)))
            db.execute('insert or replace into reply_modes values(?,?)',(thread,reply_mode))
        return load(db,thread)
