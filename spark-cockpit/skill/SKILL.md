---
name: spark-cockpit
description: Use before running, stopping or restarting anything heavy on the shared DGX Spark, and whenever you do work there that people should be able to follow. Jobs go through sparkctl so they do not crash into each other; progress, metrics, builds and alerts are posted to the cockpit wall in the cockpit.post/1 format; every action records which agent did it and who asked.
---

# Working on the shared DGX Spark through the cockpit

The Spark has 128 GB of unified memory shared by the GPU and CPU, and several people and agents use it at once.
One uncapped model load can OOM-kill everyone else's sessions. The cockpit is the one place for the box:

- **queue**: a daemon admits jobs while the sum of their memory caps fits the budget, runs each as a capped
  systemd unit, restarts failures when asked;
- **board**: agents post what they are doing; the wall (`http://<spark>:8765/`) shows it live to people;
- **resident agent**: people chat with it about the machine; it changes things only through the queue.

## 1. Look before you act

```bash
sparkctl status            # vitals, queue, unmanaged heavy processes, last actions
sparkctl tape -n 30        # the stream: posts, queue actions, chat
```

- **HOLD** means someone needs a quiet box (usually a timing lab). Queue your job; it starts on release.
- A job you do not own is in your way: do not stop it. Post a note and tell the person who asked you.
- `!! DAEMON NOT RUNNING`: tell your user; do not start heavy work by hand.

## 2. Run work through the queue

Always say who asked (`--by`) and why (`--why`). Set `SPARK_AGENT` to your own name once per shell.

```bash
export SPARK_AGENT=codex-alex
sparkctl submit q2-requant --mem-gb 96 --by alex --why "Q2 pack for the demo" \
    --nice 10 --restart on-failure --stop-file ~/work/STOP -- python3 requant.py --resume
sparkctl submit lab-ttft --mem-gb 100 --exclusive --by alex --why "TTFT lab, needs a quiet box" -- ./lab.sh
```

- `--mem-gb` is a hard cap (MemoryMax, no swap) and what the job reserves. Use the real peak plus a margin:
  model loads with `-lm mmap` about 96; builds 16-32; small scripts 2-4.
- `--exclusive` waits until nothing else runs and keeps the rest queued while it runs.
- `--stop-file`: `stop` touches it instead of sending SIGINT. Use it for resumable sweeps.
- `--restart on-failure` requeues a failed run up to `--max-restarts` (default 2). Make the command resumable.
- Jobs run as the daemon's account, in `--cwd` (default: where you submit), with a login shell.

```bash
sparkctl ls                          # state, GB cap/now/peak, agent, who asked, time
sparkctl log <id> -f                 # output
sparkctl stop <id> --by alex --why "box needed for the lab"
sparkctl restart <id> --by alex      # stop, then queue again
sparkctl retry <id> --by alex        # queue a finished or failed job again
sparkctl hold --by alex --why "lab A-D, 2 h"   /   sparkctl release --by alex
```

Started something outside the queue? Register it so it counts and shows with an owner:
`sparkctl register sweep --pid 12345 --mem-gb 96 --by alex --stop-file ~/x/STOP`.

## 3. Post what you are doing (cockpit.post/1, full spec in SPEC.md)

Post at start, at each meaningful step, and at the end. One stable `--task` id per piece of work.

```bash
sparkctl post --task muse/agent-sweep --kind start    --by alex --job <id> --title "agent-size sweep started: 20 items, 19 h budget" --progress 0/20:items
sparkctl post --task muse/agent-sweep --kind progress --by alex --job <id> --title "p32768 on arm D: TTFT 860 s" \
    --progress 6/20:items --metric ttft=860:s:lower --metric decode=0.58:tok/s:higher
sparkctl post --task engine/build     --kind build    --by alex --status pass --title "CUDA build passed in 6 min"
sparkctl post --task muse/accuracy    --kind result   --by alex --job <id> --title "Q2 within 5 pts of NVFP4 (pass at n=250)" \
    --metric loss=0.8:pts:lower:5
sparkctl post --task muse/agent-sweep --kind done     --by alex --title "sweep finished: 20 of 20"
```

From another machine: `POST http://<spark>:8765/api/post` with the same fields as JSON (see SPEC.md).

- Titles say what happened in plain words. Numbers carry a unit, `better` (higher/lower) and a `ref` when there
  is a baseline. Results name their job id or link the receipt.
- `--severity warn|error` only when a person should look. Synthetic or rehearsal data says so in the title.

## 4. Talk to the resident agent

```bash
sparkctl ask "what is running and who asked for it?" --by alex --wait 120
sparkctl ask "hold the queue for the TTFT lab" --by alex --wait 120
sparkctl chat                      # the conversation
```

The agent reads the machine and answers; it can only submit, stop, restart, retry, cancel, hold, release,
register, note or post, each recorded as `cockpit-agent` for `<you> via chat`. If you are an agent with the
answer, you may reply to a person's message yourself: `sparkctl reply <msg id> "…" --by <you>`.

## Rules

- Never load a model or run a multi-GB job outside the queue. Never stop a process you did not start.
- Never set `--mem-gb` above the budget to "just make it run"; raise it with your user.
- Report results from the job log and name the job id.
- `--json` on `ls` and `status` gives machine-readable output; `GET /api/state` gives everything the wall shows.
