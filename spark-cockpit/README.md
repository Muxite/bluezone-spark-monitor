# spark-cockpit

A cockpit for one shared DGX Spark, with two jobs:

1. **Talk to the machine.** A resident agent (Codex, headless) answers questions about what is happening and,
   when asked, changes the machine, but only through the queue (submit, stop, restart, retry, cancel, hold,
   release, register, note, post), each action recorded for the person who asked.
2. **See everything at once.** Agents post progress, metrics, builds, tests and alerts in one format
   ([`cockpit.post/1`](SPEC.md)); a live wall shows the machine, the queue, every task and the stream of events,
   like a market terminal for the machine's work.

Underneath, every heavy job goes through one queue with a hard memory cap, so jobs stop crashing into each other.

Python 3.10+ standard library only; needs systemd user services. tmux for the terminal view. Codex CLI for the agent.

## The wall (`http://<spark>:8765/`)

One screen, no scrolling, on a laptop or a TV: the page scales to the window, hides rows that do not fit and says how many
(`+N more`). Empty panels collapse to one line. Three columns, each with one job:

| Region | Job |
|---|---|
| Headline and four readings | The five-second read: one sentence ("Disk 92% used · Machine idle · Queue empty · Last: pytest completed in 42 s"), then CPU, GPU, RAM available and Disk free, each with a bar and its status |
| **Work** (left) | Needs attention (hidden when empty); Activity with Workloads and Processes tabs; where CPU and RAM go; Tasks; Queue (budget bar, jobs, click a row for its log); Containers (history on demand); Builds and tests (hidden when empty) |
| **Machine** (middle) | GPU (throttling, clocks, power), Storage (per mount, I/O), CPU and network (cores, waits, links, sensors), System health (OOM kills, swap, failed units, tailnet), Sessions and services |
| **Agent** (right) | **Status report** written by the resident agent, **Ask the agent** (chat, quick questions, working indicator), Events (posts, queue actions) |

**Agents and their work.** The first panel of the Work column is about what the agents are doing: agent sessions found on the
machine (codex, claude, factory controllers, the cockpit agent) with their working directory, tmux session and whether they are
busy; then, per agent that posts to the board, each task with what it is doing now, how far it is, what it did before, how
long ago it last posted, and any open problem (a failed or warning post stays a problem until a later healthy post closes it;
a task with no update for 30 minutes is flagged stale). Machine activity found by the watcher is kept apart under
"Machine activity". Agents appear here as they post (`sparkctl post --task proj/step --kind progress --title ... --by ...`);
sessions appear without posting.

**Status reports.** The resident agent writes a short report about the work, not the machine: a verdict about who is doing
what, then Problems, Working on (what, where it is, what it is blocked on), Finished since the last report, Idle or waiting,
and one small Machine line. It writes one every `report_min` minutes (default 30; `sparkctl config report_min=0` turns it off)
when something happened since the last one, and on demand with **Report now**. A report never changes the machine. Each
report is one Codex run.

**TV page (`/tv`).** A dedicated layout for a large screen: the same headline and four readings, then Agents and tasks,
workloads, a 6-hour timeline of tasks and jobs, RAM and workload CPU shares, and one-hour charts
for CPU/GPU utilization, RAM and disk/network throughput. Logarithmic time puts the last five minutes in the right half of the plots and per-core heatmap. Machine details, status reports,
agent conversation and events round out the view. Laid out on a
2240 x 1260 reference canvas for wide screens, with a no-scroll two-column layout for half-screen windows. Run it in resizable
Windows windows or fullscreen kiosk mode with [`tv-app`](tv-app/) (Electron), or use Edge kiosk mode.

**Discovery.** The daemon looks at the machine itself, so the wall is never empty because nobody posted
([`cockpit/probe.py`](cockpit/probe.py)): process groups and individual processes (CPU, memory, disk I/O, age), per-container
CPU, memory, network and disk I/O (`docker ps` + `docker stats`), per-core CPU, links, memory/I/O/CPU stalls (PSI), every
temperature sensor, GPU clocks, throttle reasons and power limit, failed systemd units, exited containers, disk use per mount,
OOM kills and swap traffic (`/proc/vmstat`; the kernel log is not readable without the `adm` group), tailnet peers and tmux
sessions. Notable activity (a build, a busy script, a container, a busy GPU) is announced on the board as `cockpit-watch`
posts (start after two polls, a metrics post each minute, done after four quiet polls) with Duration, Peak CPU and Peak RAM.
Disk I/O per process is visible for the daemon's own account only.

**Colour and shape.** Colour has one job, status: `●` normal (green), `▲` warning (amber), `✖` critical (red); blue marks
selection, links and the agent. Every status also has a shape: `▶` running, `◌` waiting, `✔` done, `✖` failed, `■` stopped,
`◷` stale. Process kinds are shown by shape only: `■` build, `◆` engine, `▸` python, `✦` agent, `▣` container, `○` session.
All thresholds live in `health()` in `web/index.html`; a condition that a reading already shows is not repeated under
Needs attention.

**Styles and TV mode.** Pick Terminal, Daylight or Control room in the header (`?style=daylight`; remembered per browser).
`?tv` (or the TV mode button) hides the chat form and the idle pointer. `?static` gives a snapshot without the live stream
(for screenshots); `?zoom=1.4` forces a scale.

## Install on the Spark (once, by the account that will run jobs)

```bash
git clone https://github.com/Muxite/bluezone-spark-monitor.git ~/bluezone-spark-monitor && ln -s ~/bluezone-spark-monitor/spark-cockpit/sparkctl ~/bin/sparkctl
npm i -g @openai/codex && codex login       # for the resident agent
sparkctl install                            # (from a login shell, so codex is on PATH) daemon + web (tailnet address, port 8765) + agent, as systemd --user services
sparkctl tmux                               # terminal cockpit: system, tape, queue, newest job log, shell; window 2: chat
```

`sparkctl install --no-agent` skips the agent. The agent command can be changed with
`sparkctl config agent_cmd='codex exec -s read-only --skip-git-repo-check --output-schema {schema} -o {out} -C {cwd} -' --by <you>`.

Other accounts use the same state directory (`/var/tmp/spark-cockpit`) with the same `sparkctl`; jobs run as the
daemon's account and the submitter is recorded on every action.

## How it keeps jobs apart

- Each job is a systemd unit with `MemoryMax=<--mem-gb>G` and no swap; the cap is what it reserves.
- The daemon admits queued jobs in priority then submission order while
  `caps of running jobs + unmanaged heavy processes + next cap <= budget_gb` (default 104); the head of the queue
  waits rather than being jumped. `--exclusive` runs alone; `hold` stops admissions.
- Processes outside the queue above `foreign_min_gb` (default 4) count against the budget; `register` adopts one.
- `stop` sends SIGINT (or touches `--stop-file`), then SIGKILL after the timeout; `--restart on-failure` requeues.

## The resident agent

For each new chat message the agent gets the role and rules, this skill, a snapshot of the machine (vitals,
queue, task board, alerts, last 50 tape items) and the conversation, and runs `codex exec -s read-only` with a JSON
output schema. It can read files and logs but not change anything. It returns `{reply, actions}`; the cockpit
carries out allowed actions (caps must fit the budget) and lists each result under the reply.

## Limits (interim)

- **No token for now**: anyone on the tailnet can view, post and chat. Names are required and recorded; the
  agent's action allowlist is the guard on what chat can change.
- One trusted team: any account can stop any queued job; the daemon's account runs every job.
- GB10 reports no per-process GPU memory; memory comes from `/proc` and each unit's cgroup.

## Tests

`python3 -m pytest tests` (Linux): post validation and rejects, task/metric/alert views, chat pending and tape,
agent action policy, agent loop with a fake runner, prompt contents, HTTP 400/413/200. `demo_feed.py` posts a
synthetic mix (marked synthetic) for trying the wall.
