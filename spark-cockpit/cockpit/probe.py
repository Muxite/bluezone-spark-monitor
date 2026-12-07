"""Discovery: what is happening on the machine, read from /proc, tmux, docker, ss and sysfs.

Nothing here needs the work to cooperate. `collect()` returns one snapshot for the wall; `Watcher` turns changes in
snapshots (a build starts, a container stops, the GPU gets busy) into board posts, so the message board is never
empty just because nobody posted.
"""
import json, os, re, subprocess, time
from pathlib import Path

CLK = os.sysconf('SC_CLK_TCK')
PAGE = os.sysconf('SC_PAGE_SIZE')
_prev = {}      # last cpu/net/process counters, for rates
_slow = {}      # cached results of the slower probes: name -> (time, value)

BUILD = re.compile(r'^(nvcc|cicc|ptxas|fatbinary|cudafe\+\+|nvlink|ninja|cmake|make|gcc|g\+\+|cc|c\+\+|cc1|cc1plus|ld|ld\.\w+|collect2|clang\+*|rustc|cargo|as|ar|nvrtc)(-\d+)?$')
ENGINE = re.compile(r'(llama|strata|vllm|sglang|trtllm|ollama|tritonserver|torchrun|ds4|engine)', re.I)


def sh(cmd, timeout=6):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ''


def cached(name, ttl, fn):
    t, v = _slow.get(name, (0, None))
    if time.time() - t > ttl:
        v = fn()
        _slow[name] = (time.time(), v)
    return v


def _read(path):
    try:
        return Path(path).read_text()
    except OSError:
        return ''


# ---------- cheap counters, every poll ----------
def cpu_cores(dt_s):
    rows = {}
    for line in _read('/proc/stat').splitlines():
        if line.startswith('cpu'):
            f = line.split()
            v = list(map(int, f[1:9]))
            rows[f[0]] = (sum(v), v[3] + v[4])  # total, idle+iowait
            if f[0] == 'cpu':
                raw = v
    old, _prev['cpu'] = _prev.get('cpu'), rows
    old_raw, _prev['cpu_raw'] = _prev.get('cpu_raw'), raw
    if old_raw:
        d = [max(0, a - b) for a, b in zip(raw, old_raw)]
        tot = max(1, sum(d))
        _prev['modes'] = dict(user=round(100 * (d[0] + d[1]) / tot, 1), system=round(100 * (d[2] + d[5] + d[6]) / tot, 1), iowait=round(100 * d[4] / tot, 1), steal=round(100 * d[7] / tot, 1))
    if not old:
        return None, []
    pct = {k: round(100 * (1 - (rows[k][1] - old[k][1]) / max(1, rows[k][0] - old[k][0])), 1) for k in rows if k in old}
    return pct.get('cpu'), [pct[k] for k in sorted((k for k in pct if k != 'cpu'), key=lambda k: int(k[3:]))]


def mem_detail():
    """Where RAM goes (GiB): applications, file cache, kernel, free. MemAvailable counts reclaimable cache as available."""
    m = {}
    for line in _read('/proc/meminfo').splitlines():
        k, _, v = line.partition(':')
        m[k] = int(v.split()[0]) / 1048576 if v.split() else 0
    kernel = m.get('Slab', 0) + m.get('KernelStack', 0) + m.get('PageTables', 0)
    return dict(apps=round(m.get('AnonPages', 0), 2), cache=round(m.get('Cached', 0) + m.get('Buffers', 0), 2), kernel=round(kernel, 2),
                free=round(m.get('MemFree', 0), 2), shmem=round(m.get('Shmem', 0), 2), dirty=round(m.get('Dirty', 0) * 1024, 1), total=round(m.get('MemTotal', 0), 1))


def disk_extra(dt_s):
    """IOPS and how busy the disk is (io_ticks), over NVMe/SATA devices."""
    cur = {}
    for line in _read('/proc/diskstats').splitlines():
        f = line.split()
        if len(f) > 12 and re.fullmatch(r'nvme\d+n\d+|sd[a-z]', f[2]):
            cur[f[2]] = (int(f[3]), int(f[7]), int(f[12]))
    old, _prev['dx'] = _prev.get('dx'), cur
    if not old or not dt_s:
        return {}
    keys = [k for k in cur if k in old]
    return dict(iops_r=round(sum(cur[k][0] - old[k][0] for k in keys) / dt_s), iops_w=round(sum(cur[k][1] - old[k][1] for k in keys) / dt_s),
                util_pct=round(min(100, max((cur[k][2] - old[k][2]) / (dt_s * 10) for k in keys)), 1) if keys else None)


def network(dt_s):
    cur, speeds = {}, {}
    for line in _read('/proc/net/dev').splitlines()[2:]:
        name, data = line.split(':', 1)
        name = name.strip()
        if name == 'lo' or re.match(r'(docker|br-|veth)', name) or _read(f'/sys/class/net/{name}/operstate').strip() == 'down':
            continue
        f = data.split()
        cur[name] = (int(f[0]), int(f[8]), int(f[3]) + int(f[11]))  # rx bytes, tx bytes, errors+drops
        try:
            speeds[name] = int(_read(f'/sys/class/net/{name}/speed').strip())  # Mb/s; absent or -1 on virtual links
        except ValueError:
            pass
    old, _prev['net'] = _prev.get('net'), cur
    out = {}
    if old and dt_s:
        for k, (rx, tx, er) in cur.items():
            if k in old:
                out[k] = dict(rx_mb_s=round((rx - old[k][0]) / dt_s / 1e6, 2), tx_mb_s=round((tx - old[k][1]) / dt_s / 1e6, 2), errors=er, err_delta=max(0, er - old[k][2]), speed_mbps=speeds.get(k) if speeds.get(k, -1) > 0 else None)
    return out


def pressure():
    out = {}
    for res in ('cpu', 'memory', 'io'):
        for line in _read(f'/proc/pressure/{res}').splitlines():
            kind, rest = line.split(None, 1)
            out[f'{res}_{kind}'] = float(re.search(r'avg10=([\d.]+)', rest).group(1))
    return out


def temps():
    out = {}
    for h in sorted(Path('/sys/class/hwmon').glob('hwmon*')):
        name = _read(h / 'name').strip()
        for t in sorted(h.glob('temp*_input')):
            try:
                label = _read(str(t).replace('_input', '_label')).strip()
                out[f"{name} {label}".strip() if label else (name if len(list(h.glob('temp*_input'))) == 1 else f"{name} {t.name[4:-6]}")] = round(int(t.read_text()) / 1000, 1)
            except (OSError, ValueError):
                pass
    if not out:
        for z in sorted(Path('/sys/class/thermal').glob('thermal_zone*')):
            try:
                out[(z / 'type').read_text().strip()] = round(int((z / 'temp').read_text()) / 1000, 1)
            except (OSError, ValueError):
                pass
    return out


def vmstat(dt_s):
    """OOM kills (the kernel log is not readable without the adm group, but this counter is) and swap traffic."""
    v = {}
    for line in _read('/proc/vmstat').splitlines():
        k, _, n = line.partition(' ')
        if k in ('oom_kill', 'pswpin', 'pswpout'):
            v[k] = int(n)
    old, _prev['vm'] = _prev.get('vm'), v
    _prev.setdefault('oom0', v.get('oom_kill', 0))
    out = dict(oom_kill_total=v.get('oom_kill', 0), oom_kill_new=v.get('oom_kill', 0) - _prev['oom0'])
    if old and dt_s:
        out.update(swap_in_mb_s=round((v['pswpin'] - old['pswpin']) * PAGE / dt_s / 1e6, 2), swap_out_mb_s=round((v['pswpout'] - old['pswpout']) * PAGE / dt_s / 1e6, 2))
    return out


def uptime_s():
    try:
        return float(_read('/proc/uptime').split()[0])
    except (ValueError, IndexError):
        return None


# ---------- processes, grouped by what they are ----------
def _label(cmd, exe):
    toks = cmd.split()
    if re.match(r'python[\d.]*$', exe):
        for i, t in enumerate(toks[1:], 1):
            if t == '-m' and i + 1 < len(toks):
                return toks[i + 1]
            if t.endswith('.py'):
                return os.path.basename(t)
        return 'python'
    if exe in ('node', 'bash', 'sh', 'zsh') and len(toks) > 1:
        script = next((t for t in toks[1:] if not t.startswith('-')), '')
        return os.path.basename(script) or exe
    return exe


def classify(cmd):
    exe = os.path.basename(cmd.split()[0]).lstrip('-')
    if BUILD.match(exe):
        return 'build', 'build'
    if exe in ('codex', 'claude') or '/codex' in cmd.split()[0]:
        return 'agent', exe
    if exe.startswith(('containerd', 'dockerd', 'docker', 'runc')):
        return 'container', exe
    if exe in ('tmux', 'sshd', 'ssh', 'sshd-session', 'sftp-server', 'systemd', '(sd-pam)', 'login', 'dbus-daemon', 'tailscaled'):
        return 'session', exe
    if exe in ('bash', 'sh', 'zsh', 'fish') and len(cmd.split()) == 1:
        return 'session', exe
    label = _label(cmd, exe)
    return ('engine' if ENGINE.search(cmd[:300]) else 'python' if re.match(r'python', exe) else 'other'), label


def processes(dt_s):
    boot = next((int(l.split()[1]) for l in _read('/proc/stat').splitlines() if l.startswith('btime')), time.time())
    now, rows, ticks = time.time(), [], {}
    old = _prev.get('ticks', {})
    for p in Path('/proc').iterdir():
        if not p.name.isdigit():
            continue
        try:
            raw = (p / 'stat').read_text()
            f = raw[raw.rindex(')') + 2:].split()
            t, start, rss = int(f[11]) + int(f[12]), int(f[19]), int(f[21]) * PAGE
            io = dict(re.findall(r'(read_bytes|write_bytes): (\d+)', _read(p / 'io')))  # own processes only; empty for others
            rb, wb = int(io.get('read_bytes', 0)), int(io.get('write_bytes', 0))
            cmd = (p / 'cmdline').read_bytes().replace(b'\0', b' ').decode(errors='replace').strip()
            if not cmd:
                continue
            age = max(0.0, now - (boot + start / CLK))
            pid = int(p.name)
            key = (pid, start)
            ticks[key] = (t, rb, wb)
            span = dt_s if key in old else min(age, dt_s or age)
            o = old.get(key, (0, 0, 0))
            cpu = (t - o[0]) / CLK / span * 100 if span and (key in old or dt_s) else 0.0
            rd = (rb - o[1]) / span / 1e6 if span and key in old else 0.0
            wr = (wb - o[2]) / span / 1e6 if span and key in old else 0.0
            cg = _read(p / 'cgroup')
            unit = re.search(r'/(sc-[\w.-]+)\.service', cg)
            rows.append(dict(pid=pid, uid=p.stat().st_uid, cpu=cpu, rd=max(rd, 0), wr=max(wr, 0), rss=rss / 2**30, age=age, cmd=cmd[:200], unit=unit.group(1) if unit else None,
                             ppid=int(f[1])))
        except (OSError, ValueError, IndexError):
            pass
    _prev['ticks'] = ticks
    return rows


def by_user(rows, users):
    out = {}
    for r in rows:
        u = out.setdefault(users(r['uid']), dict(user=users(r['uid']), cpu=0.0, rss_gb=0.0, procs=0))
        u['cpu'] += r['cpu']
        u['rss_gb'] += r['rss']
        u['procs'] += 1
    return sorted((dict(u, cpu=round(u['cpu'], 1), rss_gb=round(u['rss_gb'], 2)) for u in out.values()), key=lambda u: -u['cpu'])[:8]


def top_procs(rows, users, n=14):
    out = []
    for r in sorted(rows, key=lambda r: (-r['cpu'], -r['rss']))[:n]:
        fam, label = classify(r['cmd'])
        out.append(dict(pid=r['pid'], user=users(r['uid']), cpu=round(r['cpu'], 1), rss_gb=round(r['rss'], 2), age_s=int(r['age']), family=fam, label=label, cmd=r['cmd'][:120],
                        read_mb_s=round(r['rd'], 2), write_mb_s=round(r['wr'], 2)))
    return out


def groups(rows, users):
    out = {}
    for r in rows:
        fam, label = classify(r['cmd'])
        user = users(r['uid'])
        g = out.setdefault(f'{user}:{fam}:{label}', dict(key=f'{user}:{fam}:{label}', user=user, family=fam, label=label, n=0, cpu=0.0, rss_gb=0.0, rd=0.0, wr=0.0,
                                                      age_s=0, pids=[], tools={}, cmd=r['cmd'], unit=r['unit']))
        g['n'] += 1
        g['cpu'] += r['cpu']
        g['rd'] += r['rd']
        g['wr'] += r['wr']
        g['rss_gb'] += r['rss']
        g['age_s'] = max(g['age_s'], r['age'])
        if len(g['pids']) < 4:
            g['pids'].append(r['pid'])
        if fam == 'build':
            tool = os.path.basename(r['cmd'].split()[0])
            g['tools'][tool] = g['tools'].get(tool, 0) + 1
        if r['unit']:
            g['unit'] = r['unit']
        if r['age'] >= g['age_s']:
            g['cmd'] = r['cmd']
    res = []
    for g in out.values():
        g.update(cpu=round(g['cpu'], 1), rss_gb=round(g['rss_gb'], 2), age_s=int(g['age_s']), read_mb_s=round(g.pop('rd'), 2), write_mb_s=round(g.pop('wr'), 2))
        g['hist'] = remember('g:' + g['key'], g['cpu'], g['rss_gb'], g['read_mb_s'] + g['write_mb_s'])
        g['tools'] = [k for k, _ in sorted(g['tools'].items(), key=lambda kv: -kv[1])][:6]
        if g['family'] == 'session' and g['cpu'] < 1:
            continue
        if g['cpu'] >= 0.2 or g['rss_gb'] >= 0.08 or g['family'] == 'build':
            res.append(g)
    res.sort(key=lambda g: (-g['cpu'], -g['rss_gb']))
    return res[:30]


_hist = {}
def remember(key, *vals, keep=90):
    h = _hist.setdefault(key, [])
    h.append(list(vals))
    del h[:-keep]
    return h


# ---------- slower probes, cached ----------
def tmux_sessions():
    fmt = '#{session_name}|#{session_windows}|#{session_attached}|#{session_created}|#{session_activity}'
    rows = []
    for line in sh(['tmux', 'list-sessions', '-F', fmt]).splitlines():
        n, w, a, c, act = (line.split('|') + [''] * 5)[:5]
        rows.append(dict(name=n, windows=int(w or 0), attached=int(a or 0), created=int(c or 0), active=int(act or 0), running=[]))
    by = {r['name']: r for r in rows}
    for line in sh(['tmux', 'list-panes', '-a', '-F', '#{session_name}|#{pane_current_command}|#{pane_current_path}']).splitlines():
        n, cmd, path = (line.split('|') + ['', ''])[:3]
        if n in by and cmd not in by[n]['running'] and cmd not in ('bash', 'zsh', 'sh'):
            by[n]['running'].append(cmd)
    return rows


UNIT = {'b': 1, 'kb': 1e3, 'mb': 1e6, 'gb': 1e9, 'tb': 1e12, 'kib': 2**10, 'mib': 2**20, 'gib': 2**30, 'tib': 2**40}


def _bytes(txt):
    m = re.match(r'\s*([\d.]+)\s*([A-Za-z]*)', txt or '')
    return float(m.group(1)) * UNIT.get(m.group(2).lower() or 'b', 1) if m else 0.0


def _pair(txt):
    a, _, b = (txt or '').partition('/')
    return _bytes(a), _bytes(b)


def containers():
    ps = [json.loads(l) for l in sh(['docker', 'ps', '--format', '{{json .}}']).splitlines() if l.strip().startswith('{')]
    if not ps:
        return []
    stats = {}
    for l in sh(['docker', 'stats', '--no-stream', '--format', '{{json .}}'], timeout=12).splitlines():
        try:
            s = json.loads(l)
            stats[s['Name']] = s
        except (ValueError, KeyError):
            pass
    t, out = time.time(), []
    old = _prev.get('ctr', {})
    cur = {}
    for c in ps:
        n, s = c['Names'], stats.get(c['Names'], {})
        used, limit = _pair(s.get('MemUsage'))
        nrx, ntx = _pair(s.get('NetIO'))
        br, bw = _pair(s.get('BlockIO'))
        cur[n] = (t, nrx, ntx, br, bw)
        o = old.get(n)
        rate = (lambda i: round(max(0, cur[n][i] - o[i]) / (t - o[0]) / 1e6, 2)) if o and t > o[0] else (lambda i: None)
        cpu = float((s.get('CPUPerc') or '0').strip('%') or 0)
        d = dict(name=n, image=c['Image'], status=c['Status'], running_for=c.get('RunningFor', ''), ports=c.get('Ports', '')[:120], cpu=cpu,
                 mem_gb=round(used / 2**30, 2), mem_limit_gb=round(limit / 2**30, 1), mem_pct=float((s.get('MemPerc') or '0').strip('%') or 0),
                 net_rx_mb_s=rate(1), net_tx_mb_s=rate(2), blk_read_mb_s=rate(3), blk_write_mb_s=rate(4),
                 net_total=s.get('NetIO'), blk_total=s.get('BlockIO'), pids=s.get('PIDs'), command=c.get('Command', '')[:60])
        d['hist'] = remember('c:' + n, cpu, d['mem_gb'], (d['blk_read_mb_s'] or 0) + (d['blk_write_mb_s'] or 0), (d['net_rx_mb_s'] or 0) + (d['net_tx_mb_s'] or 0))
        out.append(d)
    _prev['ctr'] = cur
    return out


def listeners():
    out = []
    for line in sh(['ss', '-ltnHp']).splitlines():
        f = line.split(None, 5)
        if len(f) < 5:
            continue
        addr, _, port = f[3].rpartition(':')
        proc = re.search(r'\(\("([^"]+)",pid=(\d+)', f[5]) if len(f) > 5 else None
        out.append(dict(port=int(port), addr=addr.strip('[]'), local=addr.startswith(('127.', '[::1]')), proc=proc.group(1) if proc else None,
                        pid=int(proc.group(2)) if proc else None))
    return sorted({(o['port'], o['addr']): o for o in out}.values(), key=lambda o: o['port'])


THROTTLE = ((0x4, 'power cap', 'warn'), (0x20, 'thermal (software)', 'warn'), (0x8, 'hardware slowdown', 'bad'),
            (0x40, 'thermal (hardware)', 'bad'), (0x80, 'power brake', 'bad'))


def tmux_panes():
    out = {}
    for line in sh(['tmux', 'list-panes', '-a', '-F', '#{pane_pid} #{session_name}']).splitlines():
        pid, _, name = line.partition(' ')
        if pid.isdigit():
            out[int(pid)] = name
    return out


AGENT_KINDS = ((re.compile(r'(^|/)codex( |$)'), 'codex'), (re.compile(r'(^|/)claude( |$)'), 'claude'), (re.compile(r'-m [\w.]*factory\.(controller|bridge|manager)\b|jiuwenswarm-factory (run|controller)'), 'factory controller'),
               (re.compile(r'sparkctl agent'), 'cockpit agent'))  # services that only live under a jiuwenswarm path (job workers, demo web servers) are not agents


def agent_sessions(rows, users, home):
    """Agents running on the machine: what they are, where they work (cwd), which tmux session holds them, whether they are busy."""
    by_pid = {r['pid']: r for r in rows}
    panes = cached('panes', 15, tmux_panes)
    out = []
    for r in rows:
        cmd = r['cmd']
        head = cmd.split(' -', 1)[0] + ' '
        kind = next((k for rx, k in AGENT_KINDS if rx.search(head if k in ('codex', 'claude') else cmd[:200])), None)
        if not kind or 'app-server' in cmd or 'pytest' in cmd:
            continue
        try:
            cwd = os.readlink(f"/proc/{r['pid']}/cwd")
        except OSError:
            cwd = ''
        if home and cwd.startswith(home):
            cwd = '~' + cwd[len(home):]
        session, p, hops = None, r['pid'], 0
        while p and hops < 8:
            if p in panes:
                session = panes[p]
                break
            p, hops = (by_pid.get(p) or {}).get('ppid'), hops + 1
        out.append(dict(pid=r['pid'], user=users(r['uid']), kind=kind, cwd=cwd, session=session, cpu=round(r['cpu'], 1), rss_gb=round(r['rss'], 2), age_s=int(r['age']),
                        state='active' if r['cpu'] >= 3 else 'idle', cmd=cmd[:140]))
    out.sort(key=lambda a: (a['state'] != 'active', -a['cpu'], a['age_s']))
    return out[:14]


def tailnet():
    """Who is on the tailnet right now, and the node's own health warnings."""
    try:
        d = json.loads(sh(['tailscale', 'status', '--json'], timeout=8) or '{}')
    except ValueError:
        return {}
    peers = list((d.get('Peer') or {}).values())
    on = [dict(name=p.get('HostName', '?'), os=p.get('OS', ''), active=bool(p.get('Active')), path='direct' if p.get('CurAddr') else (p.get('Relay') or 'relay')) for p in peers if p.get('Online')]
    return dict(total=len(peers), online=on[:10], health=[str(x)[:140] for x in (d.get('Health') or [])][:4], state=d.get('BackendState'))


def gpu_extra():
    q = 'pstate,clocks.max.sm,clocks.mem,power.limit,memory.used,memory.total,utilization.memory'
    row = sh(['nvidia-smi', f'--query-gpu={q}', '--format=csv,noheader,nounits']).strip().split(', ')
    out = dict(zip(q.split(','), row)) if len(row) == len(q.split(',')) else {}
    for field in ('clocks_event_reasons.active', 'clocks_throttle_reasons.active'):
        values = sh(['nvidia-smi', f'--query-gpu={field}', '--format=csv,noheader,nounits']).splitlines()
        masks = [int(v.strip(), 16) for v in values if re.fullmatch(r'0x[0-9a-fA-F]+', v.strip())]
        if masks:
            bits = 0
            for mask in masks:
                bits |= mask
            out['throttle'] = [dict(name=n, level=lv) for bit, n, lv in THROTTLE if bits & bit]
            break
    return out


def failed_units():
    out = []
    for scope, cmd in (('system', ['systemctl']), ('user', ['systemctl', '--user'])):
        for line in sh(cmd + ['--failed', '--no-legend', '--plain']).splitlines():
            f = line.split(None, 4)
            if f:
                out.append(dict(unit=f[0], scope=scope, desc=f[4][:80] if len(f) > 4 else ''))
    return out[:10]


def mounts():
    seen, out = set(), []
    for line in _read('/proc/mounts').splitlines():
        dev, mp, fs = line.split()[:3]
        if not dev.startswith('/dev/') or dev in seen or fs in ('squashfs', 'iso9660') or mp.startswith(('/snap', '/boot/efi')):
            continue
        seen.add(dev)
        try:
            v = os.statvfs(mp)
        except OSError:
            continue
        total = v.f_blocks * v.f_frsize
        if total:
            out.append(dict(mount=mp, device=dev, fs=fs, total_gb=round(total / 1e9), free_gb=round(v.f_bavail * v.f_frsize / 1e9),
                            inodes_pct=round(100 * (1 - v.f_favail / v.f_files)) if v.f_files else None))
    return out


def exited_containers():
    rows = [json.loads(l) for l in sh(['docker', 'ps', '-a', '--filter', 'status=exited', '--filter', 'status=dead', '--format', '{{json .}}']).splitlines() if l.strip().startswith('{')]
    return [dict(name=c['Names'], image=c['Image'], status=c['Status']) for c in rows[:6]]


def collect(dt_s, users):
    cpu, cores = cpu_cores(dt_s)
    rows = processes(dt_s)
    return dict(cpu_pct=cpu, cpu_modes=_prev.get('modes'), mem=mem_detail(), disk=disk_extra(dt_s), cores=cores, net=network(dt_s), psi=pressure(), temps=temps(), uptime_s=uptime_s(),
                groups=groups(rows, users), nprocs=len(rows),
                tmux=cached('tmux', 15, tmux_sessions), containers=cached('docker', 8, containers),
                listeners=cached('ss', 20, listeners), gpu_extra=cached('gpu', 15, gpu_extra),
                users=by_user(rows, users), top=top_procs(rows, users), agents=agent_sessions(rows, users, str(Path.home())), vm=vmstat(dt_s), tailnet=cached('tailnet', 30, tailnet), failed_units=cached('failed', 30, failed_units), mounts=cached('mounts', 60, mounts),
                exited=cached('exited', 30, exited_containers))


# ---------- from snapshots to board posts ----------
def notable(g):
    return g['cpu'] >= 30 or g['rss_gb'] >= 2 or (g['family'] in ('build', 'engine') and g['cpu'] >= 5)


def _dur(s):
    return f'{s / 3600:.1f} h' if s >= 3600 else f'{s / 60:.0f} min' if s >= 90 else f'{s:.0f} s'


class Watcher:
    """Announces activity that has persisted for two polls, reports every minute, and closes it after four quiet polls."""
    UP, DOWN, EVERY = 2, 4, 60

    def __init__(self):
        self.live = {}   # key -> dict(first, seen, miss, last_post, peak_cpu, peak_gb, ann)

    def step(self, act, gpu, clock=time.time):
        """act: probe snapshot; gpu: {util, power, temp}. Returns a list of posts (dicts for board.validate)."""
        t, posts = clock(), []
        cur = {}
        for g in act['groups']:
            if notable(g):
                name = 'build' if g['family'] == 'build' else g['label']
                what = f"build ({', '.join(g['tools'][:4])})" if g['family'] == 'build' else f"{g['family']}: {g['label']}"
                cur[f"proc:{g['key']}"] = dict(task=f"machine/{name}", user=g['user'], what=what, n=g['n'], cpu=g['cpu'], gb=g['rss_gb'], age=g['age_s'], link=None)
        for c in act['containers']:
            cur[f"ctr:{c['name']}"] = dict(task=f"machine/container/{c['name']}", user='docker', what=f"container {c['name']} ({c['image'][:50]})",
                                           n=int(c['pids'] or 1), cpu=c['cpu'], gb=c['mem_gb'], age=0, link=None)
        if gpu.get('util') is not None and gpu['util'] >= 10:
            cur['gpu'] = dict(task='machine/gpu', user='gpu', what='GPU busy', n=0, cpu=gpu['util'], gb=0.0, age=0, gpu=gpu)
        for key, c in cur.items():
            s = self.live.setdefault(key, dict(first=t, seen=0, miss=0, last_post=0, peak_cpu=0, peak_gb=0, ann=False, info=c))
            s.update(seen=s['seen'] + 1, miss=0, info=c, peak_cpu=max(s['peak_cpu'], c['cpu']), peak_gb=max(s['peak_gb'], c['gb']))
            if s['seen'] >= self.UP and not s['ann']:
                s.update(ann=True, last_post=t)
                posts.append(self._post(c, 'start', 'running', f"{c['what']} started" if c['age'] < 120 else f"{c['what']} seen running ({_dur(c['age'])} old)"))
            elif s['ann'] and t - s['last_post'] >= self.EVERY:
                s['last_post'] = t
                posts.append(self._post(c, 'progress', 'running', self._line(c)))
        for key in [k for k in self.live if k not in cur]:
            s = self.live[key]
            s['miss'] += 1
            if s['miss'] >= self.DOWN:
                del self.live[key]
                if s['ann']:
                    c = s['info']
                    posts.append(self._post(c, 'done', 'done', f"{c['what']} ended after {_dur(t - s['first'])}; peak {s['peak_cpu']:.0f}% {'GPU' if key == 'gpu' else 'CPU'}"
                                            + (f", {s['peak_gb']:.1f} GB" if s['peak_gb'] else ''), peak=dict(s, dur=t - s['first'])))
        return posts

    @staticmethod
    def _line(c):
        if c.get('gpu'):
            g = c['gpu']
            return f"GPU {g['util']:.0f}% util, {g.get('power') or 0:.0f} W, {g.get('temp') or 0:.0f} C"
        return f"{c['what']}: {c['n']} procs, {c['cpu']:.0f}% CPU" + (f", {c['gb']:.1f} GB" if c['gb'] else '')

    @staticmethod
    def _post(c, kind, status, title, peak=None):
        post = dict(agent='cockpit-watch', by=c['user'], task=c['task'], kind=kind, status=status, title=title[:200])
        if kind == 'progress':
            g = c.get('gpu')
            post['metrics'] = ([dict(name='GPU util', value=g['util'], unit='%'), dict(name='GPU power', value=g.get('power') or 0, unit='W')] if g else
                               [dict(name='CPU', value=round(c['cpu'], 1), unit='%'), dict(name='RAM', value=round(c['gb'], 2), unit='GB'), dict(name='Processes', value=c['n'], unit='')])
        if peak:
            post['metrics'] = [dict(name='Duration', value=round(peak['dur']), unit='s'), dict(name='Peak CPU' if not c.get('gpu') else 'Peak GPU util', value=round(peak['peak_cpu'], 1), unit='%')] + \
                              ([dict(name='Peak RAM', value=round(peak['peak_gb'], 2), unit='GB')] if peak['peak_gb'] else [])
        post['text'] = 'Discovered by the cockpit watcher from /proc, docker and nvidia-smi; no agent posted this.'
        return post
