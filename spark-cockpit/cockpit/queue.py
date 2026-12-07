"""Job queue, memory budget, daemon tick and system sampling for the Spark cockpit (moved from sparkctl)."""
import argparse, datetime as dt, fcntl, getpass, json, os, re, shlex, shutil, signal, socket, subprocess, sys, time
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(os.environ.get('SPARK_COCKPIT_DIR', '/var/tmp/spark-cockpit'))
JOBS, LOGS = ROOT / 'jobs', ROOT / 'logs'
ACTIONS, STATUS, CONFIG, LOCK = ROOT / 'actions.jsonl', ROOT / 'status.json', ROOT / 'config.json', ROOT / '.lock'
DEFAULTS = dict(budget_gb=104, foreign_min_gb=4, poll_s=5, hold=False, hold_by=None, hold_why=None, agent_cmd=None, report_min=30)
LIVE = ('running', 'stopping')
HERE = Path(__file__).resolve().parent.parent / 'sparkctl'


# ---------- storage ----------
def setup():
    os.umask(0)  # shared by several accounts
    for d in (ROOT, JOBS, LOGS):
        d.mkdir(parents=True, exist_ok=True)
        try:
            d.chmod(0o777)
        except PermissionError:
            pass


@contextmanager
def locked():
    setup()
    with open(LOCK, 'a') as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def wjson(path, obj):
    tmp = path.with_name(path.name + f'.{os.getpid()}.tmp')
    tmp.write_text(json.dumps(obj, indent=1, default=str))
    tmp.replace(path)


def cfg():
    c = dict(DEFAULTS)
    if CONFIG.exists():
        c.update(json.loads(CONFIG.read_text()))
    return c


def jobs():
    out = []
    for p in sorted(JOBS.glob('*.json')):
        try:
            out.append(json.loads(p.read_text()))
        except (OSError, ValueError):
            pass
    return out


def job(jid):
    hits = [j for j in jobs() if j['id'] == jid] or [j for j in jobs() if j['id'].startswith(jid) or j['name'] == jid]
    live = [j for j in hits if j['state'] in LIVE + ('queued',)]
    if len(hits) > 1 and len(live) == 1:
        hits = live
    if len(hits) != 1:
        sys.exit(f'{len(hits)} jobs match {jid!r}' + (': ' + ', '.join(j['id'] for j in hits) if hits else ''))
    return hits[0]


def save(j):
    wjson(JOBS / f"{j['id']}.json", j)


def now():
    return dt.datetime.now().isoformat(timespec='seconds')


def act(action, agent, by, jid=None, detail=''):
    setup()
    rec = dict(ts=now(), agent=agent, by=by, action=action, job=jid, detail=detail)
    with open(ACTIONS, 'a') as fh:
        fh.write(json.dumps(rec) + '\n')
    return rec


# ---------- system ----------
def sh(cmd, timeout=10):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ''


def meminfo():
    m = {}
    for line in Path('/proc/meminfo').read_text().splitlines():
        k, v = line.split(':', 1)
        m[k] = int(v.split()[0]) / 1048576  # GiB
    return m


def diskstats():
    out = {}
    for line in Path('/proc/diskstats').read_text().splitlines():
        f = line.split()
        if re.fullmatch(r'nvme\d+n\d+|sd[a-z]', f[2]):
            out[f[2]] = (int(f[5]) * 512, int(f[9]) * 512)  # bytes read, written
    return out


def gpu():
    fields = ('name', 'utilization.gpu', 'temperature.gpu', 'power.draw', 'clocks.sm', 'memory.used', 'memory.total')
    devices = [dict(zip(fields, row)) for line in sh(['nvidia-smi', f'--query-gpu={",".join(fields)}', '--format=csv,noheader,nounits']).splitlines()
               if len(row := [value.strip() for value in line.split(',')]) == len(fields)]
    apps = [a.split(', ') for a in sh(['nvidia-smi', '--query-compute-apps=pid,process_name,used_memory', '--format=csv,noheader,nounits']).splitlines() if a.strip()]
    result = dict(devices[0]) if devices else {}
    if len(devices) > 1:
        names = {device['name'] for device in devices}
        result['name'] = f'{len(devices)} × {devices[0]["name"]}' if len(names) == 1 else f'{len(devices)} GPUs'
        for field in fields[1:]:
            values = []
            for device in devices:
                try:
                    values.append(float(device[field]))
                except ValueError:
                    continue
            if values:
                combined = sum(values) if field in ('power.draw', 'memory.used', 'memory.total') else max(values)
                result[field] = f'{combined:g}'
        result['devices'] = devices
    result['apps'] = [dict(pid=a[0], name=os.path.basename(a[1]), mem_mib=a[2]) for a in apps if len(a) == 3]
    return result


def procs(n=10):
    rows = []
    for p in Path('/proc').iterdir():
        if not p.name.isdigit():
            continue
        try:
            st = (p / 'status').read_text()
            rss = int(re.search(r'VmRSS:\s+(\d+)', st).group(1)) / 1048576 if 'VmRSS' in st else 0
            if rss < 0.2:
                continue
            uid = int(re.search(r'Uid:\s+(\d+)', st).group(1))
            cmd = (p / 'cmdline').read_bytes().replace(b'\0', b' ').decode(errors='replace').strip()
            cg = (p / 'cgroup').read_text()
            unit = re.search(r'/(sc-[\w.-]+)\.service', cg)
            rows.append(dict(pid=int(p.name), user=_user(uid), rss_gb=round(rss, 1), cmd=cmd[:160], unit=unit.group(1) if unit else None))
        except (OSError, AttributeError, ValueError):
            pass
    rows.sort(key=lambda r: -r['rss_gb'])
    return rows[:n] if n else rows


_users = {}
def _user(uid):
    if uid not in _users:
        try:
            import pwd
            _users[uid] = pwd.getpwuid(uid).pw_name
        except KeyError:
            _users[uid] = str(uid)
    return _users[uid]


def system(prev=None, dt_s=None):
    m = meminfo()
    disk = diskstats()
    io = {}
    if prev and dt_s:
        for k, (r, w) in disk.items():
            if k in prev:
                io[k] = dict(read_mb_s=round((r - prev[k][0]) / dt_s / 1e6, 1), write_mb_s=round((w - prev[k][1]) / dt_s / 1e6, 1))
    du = shutil.disk_usage('/')
    load = os.getloadavg()
    ps = procs(0)
    from . import probe
    try:
        act = probe.collect(dt_s, _user)
    except Exception as e:  # discovery must never stop the queue
        act = dict(error=repr(e)[:200], groups=[], containers=[], tmux=[], listeners=[], cores=[], net={}, psi={}, temps={}, gpu_extra={})
    return dict(ts=now(), host=socket.gethostname(), act=act, mem_total_gb=round(m['MemTotal'], 1), mem_available_gb=round(m['MemAvailable'], 1),
                page_cache_gb=round(m.get('Cached', 0), 1), swap_used_gb=round(m['SwapTotal'] - m['SwapFree'], 1),
                load=[round(x, 1) for x in load], cpus=os.cpu_count(), disk_free_gb=round(du.free / 1e9), disk_total_gb=round(du.total / 1e9),
                io=io, gpu=gpu(), top=ps[:10], users=sorted(set(l.split()[0] for l in sh(['who']).splitlines() if l.strip())),
                _disk=disk, _procs=ps)


# ---------- job control ----------
def unit_state(unit):
    return sh(['systemctl', '--user', 'is-active', unit]).strip()


def unit_mem(unit):
    out = dict(l.split('=', 1) for l in sh(['systemctl', '--user', 'show', unit, '-p', 'MemoryCurrent', '-p', 'MemoryPeak']).splitlines() if '=' in l)
    gb = lambda v: round(int(v) / 2**30, 1) if v and v.isdigit() else None
    return gb(out.get('MemoryCurrent')), gb(out.get('MemoryPeak'))


def start(j):
    unit = f"sc-{j['id']}"
    log, exitf = LOGS / f"{j['id']}.log", LOGS / f"{j['id']}.exit"
    exitf.unlink(missing_ok=True)
    with open(log, 'a') as fh:
        fh.write(f"\n===== {now()} start run {j['restarts'] + 1}: {j['cmd']}\n")
    props = [f"MemoryMax={j['mem_gb']}G", 'MemorySwapMax=0', 'KillSignal=SIGINT', f"TimeoutStopSec={j.get('stop_timeout_s', 300)}",
             f'StandardOutput=append:{log}', f'StandardError=append:{log}', f"WorkingDirectory={j['cwd']}"]
    if j.get('nice') is not None:
        props += [f"Nice={j['nice']}", 'IOSchedulingClass=best-effort', 'IOSchedulingPriority=7']
    cmd = ['systemd-run', '--user', '--collect', f'--unit={unit}', f"--description=sparkctl {j['name']} ({j['agent']} for {j['by']})"]
    cmd += [x for p in props for x in ('-p', p)]
    cmd += [f"--setenv=SC_CMD={j['cmd']}", f'--setenv=SC_EXIT={exitf}', f"--setenv=SPARK_JOB={j['id']}",
            '/bin/bash', '-c', 'bash -lc "$SC_CMD"; echo $? > "$SC_EXIT"']
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode:
        j.update(state='failed', ended=now(), exit=None, error=(r.stderr or r.stdout).strip()[-400:])
        return False
    j.update(state='running', unit=unit, started=now(), ended=None, exit=None, error=None, stop_requested=False)
    return True


def finished(j):
    exitf = LOGS / f"{j['id']}.exit"
    code = int(exitf.read_text().strip()) if exitf.exists() and exitf.read_text().strip().lstrip('-').isdigit() else None
    j.update(exit=code, ended=now())
    if j.get('stop_requested'):
        j['state'] = 'stopped'
    else:
        j['state'] = 'done' if code == 0 else 'failed'
    return code


def pid_alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def tick(state):
    """One daemon pass: reap finished jobs, restart failures, admit queued jobs, write status.json."""
    sysinfo = system(state.get('disk'), time.time() - state['t'] if state.get('t') else None)
    state.update(disk=sysinfo.pop('_disk'), t=time.time())
    ps = sysinfo.pop('_procs')
    with locked():
        c, js = cfg(), jobs()
        for j in js:
            if j['state'] not in LIVE:
                continue
            if j.get('external'):
                if not pid_alive(j['pid']):
                    j.update(state='stopped' if j.get('stop_requested') else 'done', ended=now())
                    act('ended', 'daemon', j['by'], j['id'], 'external process gone')
                    save(j)
                continue
            if unit_state(j['unit']) in ('active', 'activating', 'deactivating', 'reloading'):
                j['mem_now_gb'], j['mem_peak_gb'] = unit_mem(j['unit'])
                save(j)
                continue
            code = finished(j)
            act(j['state'], 'daemon', j['by'], j['id'], f'exit {code}')
            if j['state'] == 'failed':
                _alert(f"job/{j['name']}", 'error', f"{j['name']} failed (exit {code})", j, 'failed')
            if j['state'] == 'failed' and j.get('restart') == 'on-failure' and j['restarts'] < j.get('max_restarts', 0):
                j['restarts'] += 1
                j['state'] = 'queued'
                act('requeued', 'daemon', j['by'], j['id'], f"restart {j['restarts']} of {j['max_restarts']}")
            save(j)
        managed = {f"sc-{j['id']}" for j in js}
        ext_pids = {j['pid'] for j in js if j.get('external') and j['state'] in LIVE}
        foreign = [p for p in ps if p['unit'] not in managed and p['pid'] not in ext_pids and p['rss_gb'] >= c['foreign_min_gb']]
        foreign_gb = round(sum(p['rss_gb'] for p in foreign), 1)
        live = [j for j in js if j['state'] in LIVE]
        committed = sum(j['mem_gb'] for j in live)
        if not c['hold']:
            for j in sorted((j for j in js if j['state'] == 'queued'), key=lambda j: (-j['priority'], j['created'])):
                exclusive_busy = any(x.get('exclusive') for x in live) or (j.get('exclusive') and (live or foreign))
                if exclusive_busy or committed + foreign_gb + j['mem_gb'] > c['budget_gb']:
                    j['waiting_for'] = 'exclusive job' if exclusive_busy else f"memory: {committed + foreign_gb:.0f} of {c['budget_gb']} GB committed"
                    save(j)
                    break  # head of line waits; nothing jumps past it
                j.pop('waiting_for', None)
                ok = start(j)
                act('started' if ok else 'start-failed', 'daemon', j['by'], j['id'], j.get('error') or f"cap {j['mem_gb']} GB, unit {j.get('unit')}")
                save(j)
                if ok:
                    live.append(j)
                    committed += j['mem_gb']
        js = jobs()
        wjson(STATUS, dict(ts=now(), daemon=dict(pid=os.getpid(), user=getpass.getuser(), beat=time.time()), config=c,
                           committed_gb=committed, foreign_gb=foreign_gb, foreign=foreign, sys=sysinfo,
                           jobs=[j for j in js if j['state'] in LIVE + ('queued',)] + sorted((j for j in js if j['state'] not in LIVE + ('queued',)), key=lambda j: j.get('ended') or '')[-15:],
                           actions=tail_actions(25)))
    from . import vitals, probe, board
    vitals.record(sysinfo, committed, foreign_gb, c)
    g = sysinfo.get('gpu', {})
    num = lambda x: float(x) if str(x).replace('.', '', 1).isdigit() else None
    try:
        for post in state.setdefault('watch', probe.Watcher()).step(sysinfo['act'], dict(util=num(g.get('utilization.gpu')), power=num(g.get('power.draw')), temp=num(g.get('temperature.gpu')))):
            board.append(board.validate(post)[0])
    except Exception as e:
        act('daemon-error', 'daemon', '-', None, 'watcher: ' + repr(e)[:250])
    for flag, bad, title in (('disk_low', sysinfo['disk_free_gb'] < 200, f"disk free {sysinfo['disk_free_gb']} GB"),
                             ('gpu_hot', (num(g.get('temperature.gpu')) or 0) >= 85, f"GPU temperature {g.get('temperature.gpu')} C")):
        if bad != state.get(flag, False):
            state[flag] = bad
            _alert('machine/' + flag.split('_')[0], 'warn' if bad else 'info', title + (' - warning' if bad else ' - recovered'), None, 'alert' if bad else 'note')
    low = sysinfo['mem_available_gb'] < 6
    if low != state.get('low_mem', False):
        state['low_mem'] = low
        _alert('machine/memory', 'warn' if low else 'info',
               f"memory available {sysinfo['mem_available_gb']} GiB" + (' - low' if low else ' - recovered'), None, 'alert' if low else 'note')


def _alert(task, severity, title, j, kind):
    from . import board
    post = dict(agent='daemon', by=(j or {}).get('by', '-'), task=task, kind=kind, severity=severity, title=title,
                status='fail' if kind == 'failed' else None, job=(j or {}).get('id'))
    try:
        board.append(board.validate({k: v for k, v in post.items() if v is not None})[0])
    except Exception as e:
        act('daemon-error', 'daemon', '-', None, f'alert post: {e!r}'[:300])


def tail_actions(n):
    if not ACTIONS.exists():
        return []
    lines = ACTIONS.read_text().splitlines()[-n:]
    return [json.loads(l) for l in lines if l.strip()]


# ---------- formatting ----------
def age(ts):
    if not ts:
        return ''
    s = int((dt.datetime.now() - dt.datetime.fromisoformat(ts)).total_seconds())
    return f'{s // 3600}h{s % 3600 // 60:02d}m' if s >= 3600 else f'{s // 60}m{s % 60:02d}s'


def fmt_jobs(js, wide=False):
    rows = [('ID', 'STATE', 'NAME', 'MEM cap/now/peak', 'AGENT', 'FOR', 'TIME', 'WHY')]
    for j in js:
        t = age(j.get('started')) if j['state'] in LIVE else age(j['created']) if j['state'] == 'queued' else (j.get('ended') or '')[5:16]
        mem = f"{j['mem_gb']}/{j.get('mem_now_gb') or '-'}/{j.get('mem_peak_gb') or '-'}"
        state = j['state'] + ('*' if j.get('exclusive') else '') + (f" x{j['restarts']}" if j.get('restarts') else '') + (f" ({j['exit']})" if j['state'] == 'failed' else '')
        why = j.get('waiting_for') if j['state'] == 'queued' and j.get('waiting_for') else j.get('why', '')
        rows.append((j['id'], state, j['name'], mem, j['agent'], j['by'], t, why if wide else why[:48]))
    w = [max(len(str(r[i])) for r in rows) for i in range(7)]
    return '\n'.join('  '.join(str(v).ljust(w[i]) for i, v in enumerate(r[:7])) + '  ' + str(r[7]) for r in rows)


def fmt_action(a):
    return f"{a['ts'][5:16].replace('T', ' ')}  {a['agent']:<12} for {a['by']:<14} {a['action']:<12} {a.get('job') or '':<28} {a.get('detail', '')}"


def fmt_sys(s, st=None):
    g = s['gpu']
    out = [f"{s['host']}  {s['ts'][11:]}   users on: {', '.join(s['users']) or '-'}",
           f"MEM  {s['mem_total_gb'] - s['mem_available_gb']:.1f} / {s['mem_total_gb']:.1f} GiB used   available {s['mem_available_gb']:.1f}   page cache {s['page_cache_gb']:.1f}   swap {s['swap_used_gb']:.1f}",
           f"GPU  {g.get('name', '?')}  util {g.get('utilization.gpu', '?')}%  {g.get('temperature.gpu', '?')}C  {g.get('power.draw', '?')} W  SM {g.get('clocks.sm', '?')} MHz",
           f"CPU  load {' '.join(map(str, s['load']))} on {s['cpus']} cores    DISK /  {s['disk_free_gb']} GB free of {s['disk_total_gb']}"]
    for k, v in s['io'].items():
        out.append(f"IO   {k}  read {v['read_mb_s']} MB/s  write {v['write_mb_s']} MB/s")
    if st:
        c = st['config']
        out.append(f"QUEUE budget {c['budget_gb']} GB   committed {st['committed_gb']} GB   unmanaged {st['foreign_gb']} GB" +
                   (f"   HELD by {c['hold_by']}: {c['hold_why']}" if c['hold'] else '') +
                   ('' if time.time() - st['daemon']['beat'] < 4 * c['poll_s'] else '   !! DAEMON NOT RUNNING'))
    if g.get('apps'):
        out.append('GPU procs ' + '  '.join(f"{a['pid']}:{a['name']}" for a in g['apps']))
    out.append(f"{'PID':>8} {'USER':<8} {'RSS GB':>6}  {'QUEUE JOB':<26} CMD")
    for p in s['top']:
        out.append(f"{p['pid']:>8} {p['user']:<8} {p['rss_gb']:>6}  {(p['unit'] or '-')[3:] if p['unit'] else '-':<26} {p['cmd'][:110]}")
    return '\n'.join(out)


def watch(fn, every):
    try:
        while True:
            text = fn()
            sys.stdout.write('\x1b[H\x1b[2J' + text + '\n')
            sys.stdout.flush()
            time.sleep(every)
    except KeyboardInterrupt:
        pass


# ---------- commands ----------
def who(a, need_by=True):
    agent = a.agent or os.environ.get('SPARK_AGENT') or getpass.getuser()
    by = a.by or os.environ.get('SPARK_REQUESTED_BY')
    if need_by and not by:
        sys.exit('say who asked for this: --by "<person or agent>" (or set SPARK_REQUESTED_BY)')
    return agent, by or '-'


def c_submit(a):
    agent, by = who(a)
    cmd = a.cmd
    if not cmd:
        sys.exit('give the command after --')
    name = re.sub(r'[^\w.-]', '-', a.name)[:40]
    jid = time.strftime('%m%d-%H%M%S-') + name
    j = dict(id=jid, name=name, cmd=cmd[0] if len(cmd) == 1 else shlex.join(cmd), cwd=os.path.abspath(a.cwd), mem_gb=a.mem_gb,
             exclusive=a.exclusive, priority=a.priority, restart=a.restart, max_restarts=a.max_restarts, restarts=0,
             stop_file=a.stop_file and os.path.abspath(a.stop_file), nice=a.nice, agent=agent, by=by, why=a.why or '',
             submitted_as=getpass.getuser(), state='queued', created=now(), log=str(LOGS / f'{jid}.log'))
    with locked():
        save(j)
        act('submitted', agent, by, jid, f"cap {a.mem_gb} GB{' exclusive' if a.exclusive else ''}: {j['cmd'][:120]}")
    print(jid)


def c_register(a):
    agent, by = who(a)
    if not pid_alive(a.pid):
        sys.exit(f'no process {a.pid}')
    name = re.sub(r'[^\w.-]', '-', a.name)[:40]
    jid = time.strftime('%m%d-%H%M%S-') + name
    cmd = Path(f'/proc/{a.pid}/cmdline').read_bytes().replace(b'\0', b' ').decode(errors='replace').strip()
    j = dict(id=jid, name=name, cmd=cmd, cwd=os.getcwd(), mem_gb=a.mem_gb, exclusive=a.exclusive, priority=0, restart='no', restarts=0,
             external=True, pid=a.pid, stop_file=a.stop_file and os.path.abspath(a.stop_file), agent=agent, by=by, why=a.why or '',
             submitted_as=getpass.getuser(), state='running', created=now(), started=now(), log=a.log or '')
    with locked():
        save(j)
        act('registered', agent, by, jid, f'pid {a.pid}, counted as {a.mem_gb} GB')
    print(jid)


def request_stop(j, agent, by, why):
    j['stop_requested'] = True
    if j.get('stop_file'):
        Path(j['stop_file']).touch()
        how = f"touched {j['stop_file']}"
    elif j.get('external'):
        try:
            os.kill(j['pid'], signal.SIGINT)
            how = f"SIGINT to pid {j['pid']}"
        except PermissionError:
            sys.exit(f"pid {j['pid']} belongs to another account; ask its owner")
    else:
        subprocess.run(['systemctl', '--user', 'stop', '--no-block', j['unit']])
        how = 'SIGINT, SIGKILL after the stop timeout'
    j['state'] = 'stopping'
    act('stop', agent, by, j['id'], f"{how}. {why or ''}".strip())


def c_stop(a):
    agent, by = who(a)
    with locked():
        j = job(a.id)
        if j['state'] == 'queued':
            j['state'] = 'cancelled'
            act('cancelled', agent, by, j['id'], a.why or '')
        elif j['state'] in LIVE:
            request_stop(j, agent, by, a.why)
        else:
            sys.exit(f"{j['id']} is {j['state']}")
        save(j)
    print(j['id'], j['state'])


def c_requeue(a, restart):
    agent, by = who(a)
    with locked():
        j = job(a.id)
        if j.get('external'):
            sys.exit('registered jobs were started outside the queue; restart them where they were started')
        if restart and j['state'] in LIVE:
            request_stop(j, agent, by, a.why)
            j['requeue_after_stop'] = True
        elif j['state'] in ('done', 'failed', 'stopped', 'cancelled'):
            if j.get('stop_file'):
                Path(j['stop_file']).unlink(missing_ok=True)
            j.update(state='queued', stop_requested=False, restarts=j['restarts'] + 1)
            act('requeued', agent, by, j['id'], a.why or '')
        else:
            sys.exit(f"{j['id']} is {j['state']}")
        save(j)
    print(j['id'], j['state'])


def c_hold(a, hold):
    agent, by = who(a)
    with locked():
        c = cfg()
        c.update(hold=hold, hold_by=by if hold else None, hold_why=a.why if hold else None)
        wjson(CONFIG, {k: c[k] for k in DEFAULTS})
        act('hold' if hold else 'release', agent, by, None, a.why or '')


def c_config(a):
    agent, by = who(a)
    with locked():
        c = cfg()
        for kv in a.set:
            k, v = kv.split('=', 1)
            if k not in DEFAULTS:
                sys.exit(f'unknown setting {k}; settings: {", ".join(DEFAULTS)}')
            c[k] = json.loads(v) if v[:1] in '0123456789-tfn[{"' else v
            act('config', agent, by, None, f'{k}={v}')
        wjson(CONFIG, {k: c[k] for k in DEFAULTS})
    print(json.dumps({k: c[k] for k in DEFAULTS}, indent=1))


def load_status():
    if not STATUS.exists():
        sys.exit('no status yet: is the daemon running? (sparkctl install)')
    return json.loads(STATUS.read_text())


def c_ls(a):
    js = jobs()
    if not a.all:
        js = [j for j in js if j['state'] in LIVE + ('queued',)] + [j for j in js if j['state'] not in LIVE + ('queued',)][-8:]
    if a.json:
        print(json.dumps(js, indent=1))
        return
    print(fmt_jobs(js, a.wide) if js else 'no jobs')


def c_status(a):
    def text():
        st = load_status()
        if a.json:
            return json.dumps(st, indent=1)
        return fmt_sys(st['sys'], st) + '\n\n' + fmt_jobs(st['jobs']) + '\n\n' + '\n'.join(fmt_action(x) for x in st['actions'][-8:])
    watch(text, a.watch) if a.watch else print(text())


def c_sys(a):
    def text():
        try:
            st = load_status()
        except SystemExit:
            st = None
        d0 = diskstats()
        time.sleep(1)
        s = system(d0, 1.0)
        return fmt_sys(s, st)
    watch(text, max(a.watch - 1, 1)) if a.watch else print(text())


def c_jobs_watch(a):
    def text():
        st = load_status() if STATUS.exists() else None
        head = ''
        if st:
            c = st['config']
            stale = time.time() - st['daemon']['beat'] > 4 * c['poll_s']
            head = (f"QUEUE  budget {c['budget_gb']} GB  committed {st['committed_gb']} GB  unmanaged {st['foreign_gb']} GB"
                    + (f"  HELD by {c['hold_by']}: {c['hold_why']}" if c['hold'] else '') + ('  !! DAEMON NOT RUNNING' if stale else '') + '\n')
            for p in st.get('foreign', []):
                head += f"  unmanaged: pid {p['pid']} {p['user']} {p['rss_gb']} GB {p['cmd'][:80]}\n"
        js = jobs()
        js = [j for j in js if j['state'] in LIVE + ('queued',)] + [j for j in js if j['state'] not in LIVE + ('queued',)][-6:]
        return head + '\n' + (fmt_jobs(js) if js else 'no jobs')
    watch(text, a.watch) if a.watch else print(text())


def c_show(a):
    j = job(a.id)
    print(json.dumps(j, indent=1))
    hist = [x for x in tail_actions(100000) if x.get('job') == j['id']]
    print('\n'.join(fmt_action(x) for x in hist))


def c_log(a):
    j = job(a.id) if a.id else next((x for x in sorted(jobs(), key=lambda x: x.get('started') or '', reverse=True) if x['state'] in LIVE), None)
    if not j:
        sys.exit('no running job')
    log = j.get('log')
    if not log or not Path(log).exists():
        sys.exit(f"{j['id']}: no log file")
    os.execvp('tail', ['tail', '-n', str(a.n)] + (['-F'] if a.follow else []) + [log])


def c_follow(a):
    """Follow the log of the newest running job, switching when it changes (for the cockpit pane)."""
    cur, proc = '', None
    try:
        while True:
            j = next((x for x in sorted(jobs(), key=lambda x: x.get('started') or '', reverse=True) if x['state'] in LIVE and x.get('log')), None)
            if (j and j['id']) != cur:
                if proc:
                    proc.terminate()
                cur = j and j['id']
                print(f"\n----- {cur or 'no running job'} -----", flush=True)
                proc = subprocess.Popen(['tail', '-n', '30', '-F', j['log']]) if j and Path(j['log']).exists() else None
            time.sleep(5)
    except KeyboardInterrupt:
        if proc:
            proc.terminate()


def c_note(a):
    agent, by = who(a)
    act('note', agent, by, a.job, ' '.join(a.text))


def c_actions(a):
    for x in tail_actions(a.n):
        print(fmt_action(x))
    if a.follow:
        with open(ACTIONS) as fh:
            fh.seek(0, 2)
            try:
                while True:
                    line = fh.readline()
                    if line:
                        print(fmt_action(json.loads(line)), flush=True)
                    else:
                        time.sleep(1)
            except KeyboardInterrupt:
                pass


def c_daemon(a):
    setup()
    state = {}
    if not a.once:
        act('daemon-start', 'daemon', getpass.getuser(), None, f'pid {os.getpid()}')
    while True:
        try:
            tick(state)
            for j in jobs():  # restart requested while running: requeue once it has stopped
                if j.get('requeue_after_stop') and j['state'] == 'stopped':
                    with locked():
                        j.update(state='queued', stop_requested=False, requeue_after_stop=False, restarts=j['restarts'] + 1)
                        if j.get('stop_file'):
                            Path(j['stop_file']).unlink(missing_ok=True)
                        save(j)
                        act('requeued', 'daemon', j['by'], j['id'], 'restart')
        except Exception as e:  # keep the cockpit up; the error shows in the feed
            act('daemon-error', 'daemon', '-', None, repr(e)[:300])
        if a.once:
            return
        time.sleep(cfg()['poll_s'])


SERVICES = {'spark-cockpit': ('cockpit daemon (shared job queue)', 'daemon'),
            'spark-cockpit-web': ('cockpit wall and chat (web)', 'web'),
            'spark-cockpit-agent': ('cockpit resident agent (Codex)', 'agent')}


def c_install(a):
    names = [n for n in SERVICES if n != 'spark-cockpit-agent' or not a.no_agent]
    d = Path.home() / '.config/systemd/user'
    d.mkdir(parents=True, exist_ok=True)
    path = os.environ.get('PATH', '/usr/bin:/bin')
    for n in names:
        desc, cmd = SERVICES[n]
        (d / f'{n}.service').write_text(f"""[Unit]
Description={desc}
[Service]
Environment=SPARK_COCKPIT_DIR={ROOT}
Environment=PATH={path}
ExecStart={sys.executable} {HERE} {cmd}{' --host ' + a.host if cmd == 'web' else ''}
Restart=always
RestartSec=5
[Install]
WantedBy=default.target
""")
    subprocess.run(['systemctl', '--user', 'daemon-reload'], check=True)
    for n in names:
        subprocess.run(['systemctl', '--user', 'enable', '--now', f'{n}.service'], check=True)
        subprocess.run(['systemctl', '--user', 'restart', f'{n}.service'], check=True)
    print(f"running as {getpass.getuser()}: {', '.join(names)}; state in {ROOT}")
    if 'Linger=yes' not in sh(['loginctl', 'show-user', getpass.getuser(), '-p', 'Linger']):
        print('warning: lingering is off, so the daemon stops at logout: loginctl enable-linger')


def c_tmux(a):
    s, me = a.session, f'env SPARK_COCKPIT_DIR={ROOT} {sys.executable} {HERE}'
    if subprocess.run(['tmux', 'has-session', '-t', s], capture_output=True).returncode == 0:
        os.execvp('tmux', ['tmux', 'attach', '-t', s]) if not a.no_attach else sys.exit(0)
    top = 'dgxtop' if shutil.which('dgxtop') else f'{me} sys --watch 3'
    t = lambda *x: subprocess.run(['tmux', *x], check=True)
    t('new-session', '-d', '-s', s, '-n', 'cockpit', '-x', '240', '-y', '60', top)
    t('split-window', '-t', f'{s}:cockpit', '-h', '-l', '55%', f'{me} jobs --watch 5')
    t('split-window', '-t', f'{s}:cockpit.0', '-v', '-l', '45%', f'{me} tape -n 60 -f')
    t('split-window', '-t', f'{s}:cockpit.2', '-v', '-l', '55%', f'{me} follow')
    t('split-window', '-t', f'{s}:cockpit.3', '-v', '-l', '30%')
    t('send-keys', '-t', f'{s}:cockpit.4', f"alias sparkctl='{me}'; {me} --help | head -20", 'Enter')
    for i, title in enumerate(('system', 'tape: posts, actions, chat', 'queue', 'newest running job log', 'shell')):
        t('select-pane', '-t', f'{s}:cockpit.{i}', '-T', title)
    t('set', '-t', s, 'pane-border-status', 'top')
    t('set', '-t', s, 'mouse', 'on')
    t('new-window', '-t', s, '-n', 'chat', f'{me} chat -n 40 -f')
    t('split-window', '-t', f'{s}:chat', '-v', '-l', '20%')
    t('send-keys', '-t', f'{s}:chat.1', f"alias sparkctl='{me}'; echo 'talk to the resident agent: sparkctl ask \"...\" --by <your name>'", 'Enter')
    t('select-window', '-t', f'{s}:cockpit')
    if not a.no_attach:
        os.execvp('tmux', ['tmux', 'attach', '-t', s])
