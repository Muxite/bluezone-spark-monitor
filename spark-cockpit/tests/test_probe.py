import json, os, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault('SPARK_COCKPIT_DIR', '/tmp/spark-cockpit-test-probe')
from cockpit import board, probe  # noqa: E402


def group(**kw):
    g = dict(key='u:python:train.py', user='u', family='python', label='train.py', n=2, cpu=300.0, rss_gb=8.0, age_s=500, tools=[], cmd='python train.py', unit=None)
    return g | kw


def snap(groups=(), containers=()):
    return dict(groups=list(groups), containers=list(containers))


def run(w, snaps, gpu=None, every=5):
    t, out = [1000.0], []
    for s in snaps:
        out.append(w.step(s, gpu or {}, clock=lambda: t[0]))
        t[0] += every
    return out


def test_classify_groups_builds_and_scripts():
    assert probe.classify('/usr/local/cuda/bin/nvcc -c x.cu')[0] == 'build'
    assert probe.classify('/usr/lib/gcc/aarch64/13/cc1plus -quiet')[0] == 'build'
    assert probe.classify('/usr/bin/python3 -m jiuwenswarm.factory.bridge --x') == ('python', 'jiuwenswarm.factory.bridge')
    assert probe.classify('python3 /home/u/run_sweep.py --n 3') == ('python', 'run_sweep.py')
    assert probe.classify('/home/u/.local/bin/codex app-server')[0] == 'agent'
    assert probe.classify('./llama-server -m model.gguf')[0] == 'engine'


def test_watch_announces_after_two_polls_not_one():
    w = probe.Watcher()
    out = run(w, [snap([group()])] * 3)
    assert out[0] == [] and len(out[1]) == 1 and out[2] == []
    p = out[1][0]
    assert p['kind'] == 'start' and p['task'] == 'machine/train.py' and p['by'] == 'u' and p['agent'] == 'cockpit-watch'
    board.validate(p)  # a real post the board accepts


def test_watch_survives_a_short_gap_and_closes_after_four_quiet_polls():
    w = probe.Watcher()
    out = run(w, [snap([group()])] * 2 + [snap()] * 3 + [snap([group()])] * 2)
    assert sum(len(o) for o in out) == 1          # gap of three polls: still the same run
    out = run(w, [snap()] * 4)
    done = [p for o in out for p in o]
    assert len(done) == 1 and done[0]['kind'] == 'done' and 'Peak CPU' in json.dumps(done[0]['metrics']) and 'Duration' in json.dumps(done[0]['metrics'])
    board.validate(done[0])


def test_watch_reports_every_minute_with_metrics():
    w = probe.Watcher()
    out = run(w, [snap([group()])] * 20, every=5)
    prog = [p for o in out for p in o if p['kind'] == 'progress']
    assert len(prog) >= 1 and {m['name'] for m in prog[0]['metrics']} >= {'CPU', 'RAM'}
    board.validate(prog[0])


def test_watch_ignores_quiet_processes_and_follows_gpu_and_containers():
    w = probe.Watcher()
    assert not any(run(w, [snap([group(cpu=2.0, rss_gb=0.4)])] * 4))
    ctr = dict(name='vllm', image='img', cpu=120.0, mem_gb=30.0, pids='40')
    out = run(probe.Watcher(), [snap(containers=[ctr])] * 2, gpu=dict(util=80.0, power=50.0, temp=60.0))
    tasks = {p['task'] for o in out for p in o}
    assert tasks == {'machine/container/vllm', 'machine/gpu'}


def test_container_rates_from_docker_output(monkeypatch):
    ps = json.dumps(dict(Names='web', Image='nginx', Status='Up 2 hours', RunningFor='2 hours ago', Ports='80/tcp', Command='nginx'))
    stats = lambda blk, net: json.dumps(dict(Name='web', CPUPerc='12.5%', MemUsage='1GiB / 8GiB', MemPerc='12.5%', NetIO=net, BlockIO=blk, PIDs='5'))
    times = iter([100.0, 110.0])
    monkeypatch.setattr(probe.time, 'time', lambda: next(times))
    probe._prev.pop('ctr', None)
    monkeypatch.setattr(probe, 'sh', lambda cmd, timeout=6: ps if cmd[1] == 'ps' else stats('0B / 0B', '1MB / 1MB'))
    first = probe.containers()[0]
    assert first['blk_read_mb_s'] is None and first['mem_gb'] == 1.0 and first['mem_limit_gb'] == 8.0
    monkeypatch.setattr(probe, 'sh', lambda cmd, timeout=6: ps if cmd[1] == 'ps' else stats('100MB / 50MB', '11MB / 1MB'))
    second = probe.containers()[0]
    assert second['blk_read_mb_s'] == 10.0 and second['blk_write_mb_s'] == 5.0 and second['net_rx_mb_s'] == 1.0
    assert second['hist'][-1][0] == 12.5


def test_by_user_sums_and_sorts():
    rows = [dict(uid=1, cpu=10.0, rss=1.0), dict(uid=2, cpu=50.0, rss=2.0), dict(uid=1, cpu=5.0, rss=0.5)]
    out = probe.by_user(rows, lambda uid: {1: 'a', 2: 'b'}[uid])
    assert [u['user'] for u in out] == ['b', 'a'] and out[1]['cpu'] == 15.0 and out[1]['procs'] == 2 and out[1]['rss_gb'] == 1.5


def test_gpu_throttle_bits_map_to_levels(monkeypatch):
    def fake(cmd, timeout=6):
        return '0x000000000000000c' if 'reasons' in cmd[1] else 'P0, 3003, [N/A], [N/A], [N/A], [N/A], 40'
    monkeypatch.setattr(probe, 'sh', fake)
    out = probe.gpu_extra()
    assert {(t['name'], t['level']) for t in out['throttle']} == {('power cap', 'warn'), ('hardware slowdown', 'bad')}


def test_mounts_lists_real_filesystems_only():
    ms = probe.mounts()
    assert all(m['total_gb'] > 0 and m['device'].startswith('/dev/') for m in ms)


def test_top_procs_ranks_by_cpu():
    rows = [dict(pid=1, uid=0, cpu=5.0, rss=1.0, age=10, cmd='python a.py', rd=0, wr=0), dict(pid=2, uid=0, cpu=90.0, rss=0.1, age=5, cmd='nvcc x.cu', rd=0, wr=0)]
    out = probe.top_procs(rows, lambda uid: 'u')
    assert [p['pid'] for p in out] == [2, 1] and out[0]['family'] == 'build' and out[1]['label'] == 'a.py'


def test_vmstat_counts_oom_kills_since_start(monkeypatch):
    vm = lambda oom, i, o: f'oom_kill {oom}\npswpin {i}\npswpout {o}\n'
    probe._prev.pop('vm', None); probe._prev.pop('oom0', None)
    monkeypatch.setattr(probe, '_read', lambda path: vm(3, 0, 0))
    first = probe.vmstat(5.0)
    assert first['oom_kill_total'] == 3 and first['oom_kill_new'] == 0 and 'swap_out_mb_s' not in first
    monkeypatch.setattr(probe, '_read', lambda path: vm(4, 0, 1000))
    second = probe.vmstat(5.0)
    assert second['oom_kill_new'] == 1 and second['swap_out_mb_s'] == round(1000 * probe.PAGE / 5.0 / 1e6, 2)


def test_report_due_schedule():
    from cockpit import agent
    mk = lambda role, kind, ts, i: dict(id=str(i), role=role, kind=kind, ts=ts, name='x', text='t')
    t0 = board._ts('2026-11-30T10:00:00')
    post_after = [dict(ts='2026-11-30T10:20:00')]
    prior = [mk('human', 'report', '2026-11-30T10:00:00', 1), dict(mk('agent', 'report', '2026-11-30T10:01:00', 2), reply_to='1')]
    assert agent.report_due([], [], 30, t0) is True                     # no report yet: write the first one
    assert agent.report_due(prior, [], 30, t0 + 3600) is False         # quiet: nothing happened since
    assert agent.report_due(prior, post_after, 30, t0 + 3600) is True  # something happened and 30 min passed
    assert agent.report_due(prior, post_after, 30, t0 + 600) is False  # too soon
    assert agent.report_due([], [], 0, t0) is False                    # disabled


def test_board_views_keep_trail_and_open_problem():
    mk = lambda ts, kind, title, **kw: board.validate(dict(agent='a1', by='u', task='proj/x', kind=kind, title=title, ts=ts, **kw))[0]
    posts = [mk('2026-11-30T10:00:00', 'start', 'started', status='running'), mk('2026-11-30T10:05:00', 'failed', 'check failed: no tests', severity='error')]
    t = board.views(posts)['tasks'][0]
    assert t['problem']['title'] == 'check failed: no tests' and [x[1] for x in t['trail']] == ['start', 'failed']
    posts.append(mk('2026-11-30T10:10:00', 'progress', 'retrying', status='running'))
    t = board.views(posts)['tasks'][0]
    assert 'problem' not in t and len(t['trail']) == 3  # a later healthy post closes the problem


def test_agent_snapshot_leads_with_agents_and_tasks(monkeypatch, tmp_path):
    from cockpit import agent
    board.append(board.validate(dict(agent='planner', by='ana', task='proj/plan', kind='failed', title='plan check failed', severity='error'))[0])
    text = agent.snapshot()
    assert 'AGENTS AND THEIR TASKS' in text and 'planner' in text and 'PROBLEM' in text
    assert 'Problems:' in agent.REPORT and 'Working on:' in agent.REPORT and 'ONE short line' in agent.REPORT
