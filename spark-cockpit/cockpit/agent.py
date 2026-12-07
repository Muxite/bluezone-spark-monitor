"""The resident agent: answers chat about the machine and changes it only through allowlisted cockpit actions.

Each human message goes to a headless agent (Codex by default) with a snapshot of the machine. The agent runs
read-only; it returns {reply, actions}. The cockpit, not the agent, carries out each action through the queue,
under POLICY, recorded as agent=cockpit-agent, by=<human> via chat.
"""
import argparse, contextlib, io, json, os, shlex, subprocess, tempfile, time, traceback
from pathlib import Path
from . import board, queue, vitals

NAME = 'cockpit-agent'
SKILL = Path(__file__).resolve().parent.parent / 'skill' / 'SKILL.md'
DEFAULT_CMD = 'codex exec -s read-only --skip-git-repo-check --output-schema {schema} -o {out} -C {cwd} -'
VERBS = ('submit', 'stop', 'restart', 'retry', 'cancel', 'hold', 'release', 'register', 'note', 'post')
_S = {'type': ['string', 'null']}
_N = {'type': ['number', 'null']}
SCHEMA = {
    'type': 'object', 'additionalProperties': False, 'required': ['reply', 'actions'],
    'properties': {
        'reply': {'type': 'string'},
        'actions': {'type': 'array', 'items': {
            'type': 'object', 'additionalProperties': False,
            'required': ['verb', 'why', 'job', 'name', 'mem_gb', 'cmd', 'cwd', 'exclusive', 'pid', 'stop_file', 'text', 'task', 'kind'],
            'properties': {'verb': {'type': 'string', 'enum': list(VERBS)}, 'why': {'type': 'string'}, 'job': _S, 'name': _S,
                           'mem_gb': _N, 'cmd': _S, 'cwd': _S, 'exclusive': {'type': ['boolean', 'null']}, 'pid': _N,
                           'stop_file': _S, 'text': _S, 'task': _S, 'kind': _S}}}}}

ROLE = """You are the resident operations agent of one shared NVIDIA DGX Spark (128 GB unified memory, GB10).
Several people and agents use it. Your job: answer questions about what is happening on the machine, and when a
person asks you to change something, propose cockpit actions. You run read-only: you may read files and logs on the
machine to answer, but you cannot change anything yourself. The cockpit carries out the actions you return,
recorded in your name for the person who asked.

Allowed actions (anything else is refused): submit (name, mem_gb, cmd, cwd, exclusive, stop_file), stop/restart/retry/cancel (job),
hold/release (queue admission), register (name, pid, mem_gb, stop_file), note (text), post (task, kind, text: a board post).
The cockpit carries out the actions you return as soon as you answer and lists each result under your reply, so
write the reply as if they are done ("I held the queue"), and say what you did not do and why.
Rules: every job runs under its memory cap; never propose a cap above the budget; never stop a job without the person
asking for that job or for a quiet box; say plainly what you did and what you did not do and why; quote numbers
with units and the job id or file they came from; keep replies short (under 12 lines). Fill unused action fields with null.
"""


def snapshot():
    st = json.loads(queue.STATUS.read_text()) if queue.STATUS.exists() else None
    posts = board.tail(board.POSTS, 400)
    v = board.views(posts)
    lines = []
    if st:
        lines += [queue.fmt_sys(st['sys'], st), '', 'QUEUE', queue.fmt_jobs(st['jobs'], True)]
    act = (st or {}).get('sys', {}).get('act') or {}
    if act:
        lines += ['', f"DISCOVERED ACTIVITY (cpu busy {act.get('cpu_pct')}%, stall cpu/mem/io {act.get('psi', {}).get('cpu_some')}/{act.get('psi', {}).get('memory_some')}/{act.get('psi', {}).get('io_some')}%)"]
        lines += [f"- {g['family']} {g['label']} ({g['user']}): {g['n']} procs, {g['cpu']}% CPU, {g['rss_gb']} GB, disk r/w {g.get('read_mb_s')}/{g.get('write_mb_s')} MB/s, up {g['age_s']}s" for g in act.get('groups', [])[:15]]
        lines += [f"- container {c['name']} ({c['image']}): {c['cpu']}% CPU, {c['mem_gb']} GB, net {c.get('net_rx_mb_s')}/{c.get('net_tx_mb_s')} MB/s, disk {c.get('blk_read_mb_s')}/{c.get('blk_write_mb_s')} MB/s" for c in act.get('containers', [])]
        lines += [f"- tmux {t['name']}: {', '.join(t['running']) or 'idle'}" for t in act.get('tmux', [])]
    sessions = act.get('agents', [])
    if sessions:
        lines += ['', 'AGENT SESSIONS ON THIS MACHINE (discovered from processes)']
        lines += [f"- {s['kind']} ({s['user']}) pid {s['pid']} in {s['cwd'] or '?'}{', tmux ' + s['session'] if s['session'] else ''}, up {s['age_s'] // 3600}h, {s['state']} ({s['cpu']}% CPU)" for s in sessions]
    lines += ['', 'AGENTS AND THEIR TASKS (from board posts; cockpit-watch is auto-discovered machine activity, not an agent)']
    by_agent = {}
    for t in v['tasks']:
        by_agent.setdefault(t['agent'], []).append(t)
    for agent, ts in sorted(by_agent.items(), key=lambda kv: (kv[0] == 'cockpit-watch', kv[0])):
        if agent == 'cockpit-watch':
            running = [t for t in ts if t.get('status') == 'running' and not t['stale']]
            lines.append(f"- cockpit-watch: {len(running)} machine activities running, {len(ts) - len(running)} finished" + ''.join(f"; running: {t['task']} {t['title']}" for t in running[:4]))
            continue
        lines.append(f"- agent {agent}:")
        for t in ts[:8]:
            prog = f" {t['progress']['done']}/{t['progress'].get('total')} {t['progress'].get('unit', '')}" if t.get('progress') else ''
            trail = ' > '.join(f"{x[1]}: {x[2]}" for x in t.get('trail', [])[-3:])
            prob = f" PROBLEM [{t['problem']['severity']}] {t['problem']['title']} ({t['problem']['ts']})" if t.get('problem') else ''
            lines.append(f"    {t['task']} [{t.get('status')}{' STALE' if t['stale'] else ''}]{prog} for {t['by']}; started {t['first']}, last post {t['last']}; now: {t['title']}; recent: {trail}{prob}")
    lines += ['', 'ALERTS'] + [f"- {a['ts']} {a.get('severity')} {a['task']}: {a['title']}{' (resolved)' if a['resolved'] else ''}" for a in v['alerts'][:10]]
    lines += ['', 'TAPE (last 50)'] + [board.fmt_tape(x) for x in board.tape(50)]
    return '\n'.join(lines)


REPORT = """Write a status report for the people watching the wall. It is about WORK: what the agents are doing, where each one is, and what is going wrong.
Performance is secondary: mention it only in the last line, or where it limits an agent. This is a report, not a conversation: return actions as an empty list.
Plain text, no markdown, at most 16 lines, exactly this shape:
Line 1: one sentence, the verdict about the work (who is doing what, and whether anything is stuck).
Problems: one line per open problem, as "<agent or task>: what is wrong, since when, what it needs", or "none". Failed or stale tasks, warnings, halts, queue jobs waiting, anything blocked.
Working on: one line per agent or session: "<agent> (<user>): <what it is doing> | where it is: <stage or progress, the last thing it did, how long ago> | next/blocked on: <if known>".
Finished since the last report: one line each: what completed, the outcome (passed or failed), how long it took.
Idle or waiting: agents and sessions that are up but doing nothing, with how long.
Machine: ONE short line (CPU, GPU, RAM, disk), only the numbers that matter.
Use the agent sessions, the board tasks and their recent posts. Name the project from the working directory when you can. Never invent a stage: if you do not know where an agent is, say so.
Say "peak" for peaks and "final" for end-of-run readings; do not mix them."""


def last_report(history):
    r = [m for m in history if m['role'] == 'agent' and m.get('kind') == 'report']
    return r[-1] if r else None


def report_due(history, posts, minutes, now_ts):
    """True when a scheduled report should be requested: none pending, the last one is older than `minutes`, and something happened since."""
    if not minutes or board.pending(history):
        return False
    last = max((board._ts(m['ts']) for m in history if m.get('kind') == 'report' and m['role'] == 'human'), default=0)
    if now_ts - last < minutes * 60:
        return False
    return last == 0 or any(board._ts(p['ts']) > last for p in posts)


def prompt_for(msg, history):
    convo = '\n'.join(f"{m['name']} ({m['role']}): {m['text']}" for m in history[-12:] if m['id'] != msg['id'] and m.get('kind') != 'report')
    skill = SKILL.read_text() if SKILL.exists() else ''
    if msg.get('kind') == 'report':
        prev = last_report(history)
        return (f"{ROLE}\n\n# Machine now ({queue.now()})\n{snapshot()}\n\n# Previous report ({prev['ts'] if prev else 'none yet'})\n{prev['text'] if prev else '(none)'}\n\n"
                f"# Task\n{REPORT}\n\nAnswer with JSON: {{reply, actions}} where actions is [].")
    return (f"{ROLE}\n\n# How people use this machine (cockpit skill)\n{skill}\n\n# Machine now ({queue.now()})\n{snapshot()}\n\n"
            f"# Conversation so far\n{convo or '(none)'}\n\n# New message from {msg['name']}\n{msg['text']}\n\n"
            "Answer with JSON: {reply, actions}.")


def run_agent(prompt, cmd_template, timeout=300):
    with tempfile.TemporaryDirectory() as tmp:
        schema, out = Path(tmp) / 'schema.json', Path(tmp) / 'out.json'
        schema.write_text(json.dumps(SCHEMA))
        cmd = [part.format(schema=schema, out=out, cwd=str(Path.home())) for part in shlex.split(cmd_template)]
        r = subprocess.run(cmd, input=prompt, capture_output=True, text=True, timeout=timeout)
        text = out.read_text() if out.exists() else r.stdout
        try:
            return json.loads(text[text.index('{'):text.rindex('}') + 1])
        except ValueError:
            raise RuntimeError(f'agent gave no JSON (exit {r.returncode}): {(r.stderr or text)[-400:]}')


def _ns(**kw):
    base = dict(agent=NAME, by=None, why=None, priority=0, cwd=str(Path.home()), restart='no', max_restarts=2, stop_file=None,
                nice=None, exclusive=False, cmd=[], log=None)
    base.update({k: v for k, v in kw.items() if v is not None})
    return argparse.Namespace(**base)


def execute(action, human):
    """Carry out one action under the policy. Returns (ok, text)."""
    v, by = action.get('verb'), f'{human} via chat'
    why = action.get('why') or ''
    if v not in VERBS:
        return False, f'refused: {v} is not an allowed action'
    budget = queue.cfg()['budget_gb']
    try:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            if v == 'submit':
                mem = action.get('mem_gb')
                if not action.get('name') or not action.get('cmd') or not mem:
                    return False, 'refused: submit needs name, cmd and mem_gb'
                if mem > budget:
                    return False, f'refused: cap {mem} GB is above the {budget} GB budget'
                cwd = action.get('cwd') or str(Path.home())
                if not Path(cwd).is_dir():
                    return False, f'refused: no directory {cwd}'
                queue.c_submit(_ns(by=by, why=why, name=action['name'], mem_gb=int(mem), cmd=[action['cmd']], cwd=cwd,
                                   exclusive=bool(action.get('exclusive')), stop_file=action.get('stop_file')))
            elif v in ('stop', 'cancel'):
                queue.c_stop(_ns(by=by, why=why, id=action.get('job') or ''))
            elif v in ('restart', 'retry'):
                queue.c_requeue(_ns(by=by, why=why, id=action.get('job') or ''), v == 'restart')
            elif v in ('hold', 'release'):
                queue.c_hold(_ns(by=by, why=why), v == 'hold')
            elif v == 'register':
                if not action.get('pid') or not action.get('mem_gb'):
                    return False, 'refused: register needs pid and mem_gb'
                queue.c_register(_ns(by=by, why=why, name=action.get('name') or 'external', pid=int(action['pid']),
                                     mem_gb=int(action['mem_gb']), stop_file=action.get('stop_file')))
            elif v == 'note':
                queue.act('note', NAME, by, action.get('job'), action.get('text') or why)
            elif v == 'post':
                post, _ = board.validate(dict(agent=NAME, by=by, task=action.get('task') or 'machine/notes', kind=action.get('kind') or 'note',
                                              title=(action.get('text') or why)[:200], text=action.get('text')))
                board.append(post)
        return True, (out.getvalue().strip() or 'done')
    except SystemExit as e:
        return False, f'not done: {e}'
    except board.Invalid as e:
        return False, f'not done: {e}'


def handle(msg, cmd_template, history):
    try:
        res = run_agent(prompt_for(msg, history), cmd_template)
    except Exception as e:
        board.say('agent', NAME, f'I could not answer: {e}', reply_to=msg['id'], kind=msg.get('kind'))
        return
    if msg.get('kind') == 'report':  # a report never changes the machine
        board.say('agent', NAME, res.get('reply') or '(no report)', reply_to=msg['id'], kind='report')
        return
    done = []
    for a in (res.get('actions') or [])[:8]:
        ok, text = execute(a, msg['name'])
        done.append(dict(verb=a.get('verb'), job=a.get('job') or a.get('name'), ok=ok, result=text[:300]))
    board.say('agent', NAME, res.get('reply') or '(no reply)', reply_to=msg['id'], actions=done or None)


def loop(once=False, cmd_template=None):
    cmd_template = cmd_template or os.environ.get('SPARK_COCKPIT_AGENT_CMD') or queue.cfg().get('agent_cmd') or DEFAULT_CMD
    queue.act('agent-start', NAME, '-', None, cmd_template.split()[0])
    while True:
        try:
            msgs = board.chat(200)
            if report_due(msgs, board.tail(board.POSTS, 60), queue.cfg().get('report_min', 30), time.time()):
                msgs.append(board.say('human', 'scheduled', 'Status report requested.', kind='report'))
            for m in board.pending(msgs)[:1]:
                handle(m, cmd_template, msgs)
        except Exception:
            queue.act('agent-error', NAME, '-', None, traceback.format_exc()[-300:])
        if once:
            return
        time.sleep(3)
