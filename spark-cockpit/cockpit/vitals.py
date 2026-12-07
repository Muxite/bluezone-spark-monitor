"""Machine vitals history for the wall's sparklines: one sample per daemon poll, kept for 24 h."""
import json, time
from .queue import ROOT, setup

VITALS = ROOT / 'vitals.jsonl'
KEEP_S = 24 * 3600
_count = [0]


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _sum(a, k):
    v = [n[k] for n in a.get('net', {}).values()]
    return round(sum(v), 2) if v else None


def sample(sysinfo, committed, foreign_gb, c):
    g = sysinfo.get('gpu', {})
    io = sysinfo.get('io', {})
    a = sysinfo.get('act') or {}
    return dict(t=round(time.time(), 1), mem_used=round(sysinfo['mem_total_gb'] - sysinfo['mem_available_gb'], 1),
                mem_avail=sysinfo['mem_available_gb'], cache=sysinfo['page_cache_gb'], swap=sysinfo['swap_used_gb'],
                gpu_util=_f(g.get('utilization.gpu')), gpu_temp=_f(g.get('temperature.gpu')), gpu_power=_f(g.get('power.draw')),
                sm_clock=_f(g.get('clocks.sm')), read_mb_s=round(sum(v['read_mb_s'] for v in io.values()), 1) if io else None,
                write_mb_s=round(sum(v['write_mb_s'] for v in io.values()), 1) if io else None,
                load1=sysinfo['load'][0], committed=committed, foreign=foreign_gb, budget=c['budget_gb'], hold=bool(c['hold']),
                disk_free=sysinfo['disk_free_gb'], cpu_pct=a.get('cpu_pct'),
                cpu_user=(a.get('cpu_modes') or {}).get('user'), cpu_sys=(a.get('cpu_modes') or {}).get('system'), cpu_wait=(a.get('cpu_modes') or {}).get('iowait'),
                mem_apps=(a.get('mem') or {}).get('apps'), mem_cache=(a.get('mem') or {}).get('cache'), mem_kernel=(a.get('mem') or {}).get('kernel'),
                swap_out=(a.get('vm') or {}).get('swap_out_mb_s'), swap_in=(a.get('vm') or {}).get('swap_in_mb_s'),
                io_util=(a.get('disk') or {}).get('util_pct'), iops_r=(a.get('disk') or {}).get('iops_r'), iops_w=(a.get('disk') or {}).get('iops_w'),
                nvme_temp=max((v for k, v in (a.get('temps') or {}).items() if 'nvme' in k.lower()), default=None), nproc=a.get('nprocs'),
                cores=[round(c) for c in a.get('cores', [])], net_rx=_sum(a, 'rx_mb_s'), net_tx=_sum(a, 'tx_mb_s'),
                psi_mem=a.get('psi', {}).get('memory_some'), psi_io=a.get('psi', {}).get('io_some'), psi_cpu=a.get('psi', {}).get('cpu_some'),
                temp_max=max(a.get('temps', {}).values(), default=None), gpu_mem=_f(g.get('memory.used')))


def record(sysinfo, committed, foreign_gb, c):
    setup()
    with open(VITALS, 'a') as fh:
        fh.write(json.dumps(sample(sysinfo, committed, foreign_gb, c)) + '\n')
    _count[0] += 1
    if _count[0] % 200 == 0:
        trim()


def trim(keep_s=KEEP_S):
    if not VITALS.exists():
        return
    cut = time.time() - keep_s
    rows = [l for l in VITALS.read_text().splitlines() if l.strip() and json.loads(l).get('t', 0) >= cut]
    tmp = VITALS.with_suffix('.tmp')
    tmp.write_text('\n'.join(rows) + ('\n' if rows else ''))
    tmp.replace(VITALS)


def history(seconds=3600, points=180, recent_seconds=0):
    """Thin the history while keeping every sample in the requested recent window."""
    from .board import tail
    now = time.time()
    rows = [r for r in tail(VITALS, seconds // 2 + 10) if r.get('t', 0) >= now - seconds]
    return thin(rows, points, recent_seconds, now)


def thin(rows, points, recent_seconds, now):
    step = max(1, len(rows) // points)
    thinned = rows[::step]
    if recent_seconds:
        cut = now - recent_seconds
        return [r for r in thinned if r['t'] < cut] + [r for r in rows if r['t'] >= cut]
    if rows and thinned[-1] is not rows[-1]:
        thinned.append(rows[-1])
    return thinned
