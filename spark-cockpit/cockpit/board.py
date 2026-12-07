"""The message board: cockpit.post/1 posts, chat messages, and the views the wall shows.

Agents push posts (one JSON line each) with `sparkctl post`, HTTP POST /api/post or by calling append().
Views are derived from the posts on every read; nothing is stored twice.
"""
import datetime as dt, json, os, re, time, uuid
from .queue import ROOT, locked, now, setup, tail_actions

POSTS, CHAT = ROOT / 'posts.jsonl', ROOT / 'chat.jsonl'
FORMAT = 'cockpit.post/1'
KINDS = ('start', 'progress', 'metric', 'result', 'build', 'test', 'artifact', 'alert', 'note', 'done', 'failed')
STATUSES = ('running', 'waiting', 'blocked', 'pass', 'fail', 'done')
SEVERITIES = ('info', 'warn', 'error')
MAX_BYTES = 64 * 1024
ROTATE_BYTES = 50 * 2**20
STALE_S = 30 * 60
TEXT = dict(agent=64, by=96, task=96, title=200, text=4000, job=96, eta=40)


class Invalid(ValueError):
    def __init__(self, errors, code=400):
        super().__init__('; '.join(errors))
        self.errors, self.code = errors, code


def _num(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and x == x


def validate(p):
    """Return (clean post, warnings). Raises Invalid (code 400, or 413 when too large)."""
    if not isinstance(p, dict):
        raise Invalid(['a post is a JSON object'])
    if len(json.dumps(p, default=str)) > MAX_BYTES:
        raise Invalid([f'post larger than {MAX_BYTES} bytes'], 413)
    err, warn = [], []
    for k in ('agent', 'by', 'task', 'kind', 'title'):
        if not isinstance(p.get(k), str) or not p[k].strip():
            err.append(f'{k} is required' + (' (who asked for the work)' if k == 'by' else ''))
    out = dict(format=FORMAT, id=uuid.uuid4().hex[:12], ts=p.get('ts') or now())
    for k, n in TEXT.items():
        if p.get(k) is not None:
            if not isinstance(p[k], str):
                err.append(f'{k} must be a string')
            else:
                out[k] = p[k].strip()[:n]
    if p.get('kind') is not None and p.get('kind') not in KINDS:
        err.append(f"kind must be one of {', '.join(KINDS)}")
    out['kind'] = p.get('kind')
    if p.get('status') is not None:
        if p['status'] not in STATUSES:
            err.append(f"status must be one of {', '.join(STATUSES)}")
        else:
            out['status'] = p['status']
    if p.get('severity') is not None:
        if p['severity'] not in SEVERITIES:
            err.append(f"severity must be one of {', '.join(SEVERITIES)}")
        else:
            out['severity'] = p['severity']
    if p.get('progress') is not None:
        g = p['progress']
        if not isinstance(g, dict) or not _num(g.get('done')) or (g.get('total') is not None and not _num(g['total'])):
            err.append('progress is {done: number, total: number, unit: text}')
        else:
            out['progress'] = dict(done=g['done'], total=g.get('total'), unit=str(g.get('unit') or '')[:24])
    if p.get('metrics') is not None:
        ms = p['metrics']
        if not isinstance(ms, list) or len(ms) > 40:
            err.append('metrics is a list of at most 40 {name, value, unit, better, ref}')
        else:
            out['metrics'] = []
            for m in ms:
                if not isinstance(m, dict) or not isinstance(m.get('name'), str) or not _num(m.get('value')):
                    err.append('each metric needs name (text) and value (number)')
                    continue
                if m.get('better') not in (None, 'higher', 'lower'):
                    err.append(f"metric {m['name']}: better is higher or lower")
                    continue
                if not m.get('unit'):
                    warn.append(f"metric {m['name']} has no unit")
                mm = dict(name=m['name'][:64], value=m['value'], unit=str(m.get('unit') or '')[:16])
                if m.get('better'):
                    mm['better'] = m['better']
                if _num(m.get('ref')):
                    mm['ref'] = m['ref']
                out['metrics'].append(mm)
    if p.get('links') is not None:
        ls = p['links']
        if not isinstance(ls, list):
            err.append('links is a list of {label, href}')
        else:
            out['links'] = []
            for l in ls[:10]:
                href = str((l or {}).get('href', ''))
                if not re.match(r'^(https?://|/)', href):
                    err.append(f'link {href[:40]!r} must be http(s) or an absolute path')
                    continue
                out['links'].append(dict(label=str(l.get('label') or href)[:80], href=href[:500]))
    if p.get('kind') in ('result', 'metric') and not p.get('job') and not p.get('links'):
        warn.append('a result should name the job id or link the receipt that produced it')
    if err:
        raise Invalid(err)
    return out, warn


def _append(path, rec):
    setup()
    with locked():
        if path.exists() and path.stat().st_size > ROTATE_BYTES:
            path.rename(path.with_name(f"{path.stem}-{time.strftime('%Y%m%d-%H%M%S')}.jsonl"))
        with open(path, 'a') as fh:
            fh.write(json.dumps(rec) + '\n')
    return rec


def append(post):
    return _append(POSTS, post)


def tail(path, n):
    """Last n JSON lines of a file, read from the end."""
    if not path.exists():
        return []
    with open(path, 'rb') as fh:
        fh.seek(0, 2)
        size, block, data = fh.tell(), 1 << 16, b''
        while size > 0 and data.count(b'\n') <= n:
            step = min(block, size)
            size -= step
            fh.seek(size)
            data = fh.read(step) + data
    out = []
    for line in data.splitlines()[-n:]:
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return out


def _age_s(ts):
    try:
        return (dt.datetime.now() - dt.datetime.fromisoformat(ts)).total_seconds()
    except (TypeError, ValueError):
        return None


def views(posts):
    """Task cards, metric series, alerts and builds from a list of posts (oldest first)."""
    tasks, series = {}, {}
    for p in posts:
        t = tasks.setdefault(p['task'], dict(task=p['task'], first=p['ts'], posts=0, metrics={}, links=[], trail=[]))
        t['posts'] += 1
        t.update(last=p['ts'], agent=p['agent'], by=p['by'], title=p['title'], kind=p['kind'])
        t['trail'] = (t['trail'] + [[p['ts'], p['kind'], p['title']]])[-4:]  # what it just did, oldest first
        if p.get('severity') in ('warn', 'error') or p['kind'] in ('alert', 'failed') or p.get('status') in ('fail', 'blocked'):
            t['problem'] = dict(ts=p['ts'], title=p['title'], text=p.get('text'), severity=p.get('severity') or ('error' if p['kind'] == 'failed' else 'warn'))
        elif p.get('status') in ('running', 'pass', 'done') or p['kind'] in ('start', 'progress', 'done'):
            t.pop('problem', None)  # a later healthy post closes the problem
        for k in ('text', 'job', 'progress', 'eta'):
            if k in p:
                t[k] = p[k]
        if p.get('status'):
            t['status'] = p['status']
        elif p['kind'] in ('done', 'failed'):
            t['status'] = 'done' if p['kind'] == 'done' else 'fail'
        elif p['kind'] in ('start', 'progress'):
            t['status'] = 'running'
        if p.get('links'):
            t['links'] = p['links']
        for m in p.get('metrics', []):
            key = (p['task'], m['name'])
            s = series.setdefault(key, dict(task=p['task'], name=m['name'], unit=m['unit'], better=m.get('better'), history=[]))
            s['history'].append([p['ts'], m['value']])
            s['history'] = s['history'][-60:]
            if 'ref' in m:
                s['ref'] = m['ref']
            s['unit'], s['better'] = m['unit'] or s['unit'], m.get('better') or s['better']
            t['metrics'][m['name']] = dict(value=m['value'], unit=s['unit'], better=s['better'], ref=s.get('ref'),
                                           prev=s['history'][-2][1] if len(s['history']) > 1 else None)
    for t in tasks.values():
        age = _age_s(t['last'])
        t['age_s'] = age
        t['stale'] = t.get('status') in ('running', 'waiting', None) and age is not None and age > STALE_S
        t['metrics'] = [dict(name=k, **v) for k, v in list(t['metrics'].items())[-6:]]
    order = {'fail': 0, 'blocked': 1, 'running': 2, 'waiting': 3, None: 4, 'pass': 5, 'done': 6}
    cards = sorted(tasks.values(), key=lambda t: (order.get(t.get('status'), 4), -(_ts(t['last']))))
    for s in series.values():
        s['last'] = s['history'][-1][1]
        s['prev'] = s['history'][-2][1] if len(s['history']) > 1 else None
    done_tasks = {t['task'] for t in tasks.values() if t.get('status') in ('done', 'pass')}
    alerts = [dict(p, resolved=p['task'] in done_tasks and p['kind'] != 'failed') for p in posts
              if (p.get('severity') in ('warn', 'error') or p['kind'] in ('alert', 'failed')) and (_age_s(p['ts']) or 0) < 86400][-20:]
    builds = [p for p in posts if p['kind'] in ('build', 'test', 'artifact')][-20:]
    return dict(tasks=cards, metrics=sorted(series.values(), key=lambda s: -_ts(s['history'][-1][0])), alerts=alerts[::-1], builds=builds[::-1])


def _ts(ts):
    try:
        return dt.datetime.fromisoformat(ts).timestamp()
    except (TypeError, ValueError):
        return 0


# ---------- chat ----------
def say(role, name, text, reply_to=None, actions=None, kind=None):
    if not (name or '').strip():
        raise Invalid(['name is required'])
    if not (text or '').strip():
        raise Invalid(['text is required'])
    rec = dict(id=uuid.uuid4().hex[:12], ts=now(), role=role, name=name.strip()[:64], text=text.strip()[:8000])
    if reply_to:
        rec['reply_to'] = reply_to
    if actions:
        rec['actions'] = actions
    if kind:
        rec['kind'] = kind  # 'report': a status report request, or the agent's report
    return _append(CHAT, rec)


def chat(n=80):
    return tail(CHAT, n)


def pending(msgs):
    """Human messages with no agent reply yet, oldest first."""
    answered = {m.get('reply_to') for m in msgs if m['role'] == 'agent'}
    return [m for m in msgs if m['role'] == 'human' and m['id'] not in answered]


# ---------- tape ----------
def tape(n=150, posts=None, msgs=None):
    items = []
    for p in posts if posts is not None else tail(POSTS, n):
        items.append(dict(ts=p['ts'], src='post', agent=p['agent'], by=p['by'], kind=p['kind'], task=p['task'], text=p['title'],
                          severity=p.get('severity'), status=p.get('status')))
    for a in tail_actions(n):
        items.append(dict(ts=a['ts'], src='queue', agent=a['agent'], by=a['by'], kind=a['action'], task=a.get('job'), text=a.get('detail', '')))
    for m in msgs if msgs is not None else chat(n):
        items.append(dict(ts=m['ts'], src='chat', agent=m['name'], by=m['role'], kind=m['role'], task=None, text=m['text']))
    items.sort(key=lambda x: x['ts'])
    return items[-n:]


def fmt_tape(x):
    task = (x.get('task') or '')[:30]
    return f"{x['ts'][5:16].replace('T', ' ')}  {x['src']:<5} {x['agent'][:14]:<14} {('for ' + x['by'])[:18] if x['src'] != 'chat' else '':<18} {x['kind'][:9]:<9} {task:<30} {x['text'][:160]}"
