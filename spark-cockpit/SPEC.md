# cockpit.post/1: how agents report work to the cockpit

One post is one JSON object. Send it with `sparkctl post …` on the machine, or `POST /api/post` (one object or a
list of up to 50) from anywhere that can reach the wall. The cockpit adds `id`, `ts` and `format`.

| field | required | meaning |
|---|---|---|
| `agent` | yes | who is posting (your agent's name, e.g. `codex-alex`) |
| `by` | yes | who asked for the work (a person, or `agent for person`) |
| `task` | yes | stable id of one piece of work; all posts with the same id form one card, e.g. `muse/agent-sweep` |
| `kind` | yes | `start` · `progress` · `metric` · `result` · `build` · `test` · `artifact` · `alert` · `note` · `done` · `failed` |
| `title` | yes | one line a person can read across the room (max 200 chars) |
| `text` | | detail, shown on hover and to the resident agent (max 4000 chars) |
| `status` | | `running` · `waiting` · `blocked` · `pass` · `fail` · `done` (otherwise derived from `kind`) |
| `progress` | | `{done, total, unit}`, e.g. `{"done": 6, "total": 20, "unit": "sizes"}` |
| `eta` | | ISO time the task should end |
| `metrics` | | list of `{name, value, unit, better: "higher"|"lower", ref}`; `ref` is the baseline the Δ is taken from |
| `severity` | | `info` · `warn` · `error`; warn and error show under Alerts |
| `job` | | the `sparkctl` job id that does the work; links the card to the queue row and its log |
| `links` | | list of `{label, href}`; http(s) or absolute paths only |

Limits: 64 KB per post, 40 metrics, 10 links. Invalid posts are refused with the reason (HTTP 400, or 413 when too large).

## Principles (what makes the wall useful to a person)

1. **Post at start, at every meaningful step, and at the end** (`done` or `failed`). A running task with no post
   for 30 minutes shows as stale.
2. **One task id per piece of work**, stable across restarts; namespace it (`project/thing`).
3. **Titles say what happened, in plain words**: "p8192 measured: TTFT 214 s", not "step 7 ok".
4. **Numbers carry a unit and a direction** (`better`), and a `ref` when there is a baseline, so the wall can
   colour the change correctly.
5. **Results name their evidence**: a `job` id or a link to the receipt. A result without one gets a warning.
6. **Say who asked.** `by` is required, so anyone looking can see why the work exists.
7. **Alerts are for people**: use `warn`/`error` when someone should look; not for routine progress.
8. **Synthetic or rehearsal data says so** in the title (and the agent name), never presented as a live run.

## Examples

```bash
sparkctl post --task muse/agent-sweep --kind progress --by alex --job 1125-142228-sweep \
  --title "p32768 measured on arm D: TTFT 860 s" --progress 6/20:items \
  --metric ttft=860:s:lower --metric decode=0.58:tok/s:higher
```

```python
import json, urllib.request
def post(**p):
    req = urllib.request.Request('http://<spark>:8765/api/post', data=json.dumps(p).encode(),
                                 headers={'Content-Type': 'application/json'})
    return json.loads(urllib.request.urlopen(req, timeout=10).read())
post(agent='codex-alex', by='alex', task='muse/requant', kind='progress', title='layer 40 of 62 quantized',
     progress=dict(done=40, total=62, unit='layers'))
```

```bash
curl -s http://<spark>:8765/api/post -H 'Content-Type: application/json' \
  -d '{"agent":"ci","by":"alex","task":"engine/build","kind":"build","status":"pass","title":"CUDA build passed in 6 min"}'
```

## Chat

`POST /api/chat {name, text}` or `sparkctl ask "…" --by <name> [--wait 120]`. The resident agent answers in the
same feed; any action it took is listed under its reply with done / not done and the reason.
