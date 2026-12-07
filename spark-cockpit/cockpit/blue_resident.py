"""Resident Blue Zone worker. Only an on-host operator can enqueue edit requests."""
import argparse
import json
import os
from pathlib import Path
import shlex
import time
import logging
from . import agent, board, queue


def watch(workspace, telemetry):
    marker = queue.ROOT / 'editing-message'
    while True:
        try:
            history = board.chat(200)
            pending = board.pending(history)
            if not pending:
                reports = [m for m in history if m.get('kind') == 'report']
                if not reports or time.time() - board._ts(reports[-1]['ts']) >= 1800:
                    pending = [board.say('human', 'cockpit', 'Summarize current factory activity in two sentences.', kind='report')]
            if pending:
                msg = pending[0]
                editing = msg.get('kind') == 'workspace-edit'
                if editing and marker.exists() and marker.read_text() == msg['id']:
                    reply = 'The service restarted during this edit. Inspect the working tree before requesting further changes.'
                else:
                    if editing:
                        marker.write_text(msg['id'])
                    state = telemetry.state()['status'] or {}
                    machine = state.get('sys', {})
                    resources = {k: machine.get(k) for k in ('host', 'load', 'mem_total_gb', 'mem_available_gb', 'gpu')}
                    activity = machine.get('act', {})
                    resources['cpu_pct'] = activity.get('cpu_pct')
                    resources['workloads'] = [{k: group.get(k) for k in ('label', 'cpu', 'rss_gb')}
                                              for group in activity.get('groups', [])[:8]]
                    resources['agents'] = [{k: row.get(k) for k in ('kind', 'session', 'cwd', 'state')}
                                           for row in activity.get('agents', [])[:12]]
                    previous = [(m['role'], m['text'][:600]) for m in history[-7:] if m['id'] != msg['id']]
                    prompt = (f'You are the Blue Zone software factory resident. Workspace: {workspace}. '
                              'Answer briefly. Use live observations. Never include credentials. Preserve unrelated work. '
                              'Do not deploy, push, stop processes or launch GPU jobs. '
                              'Only an explicit on-host edit request authorizes workspace changes. '
                              f'Edit authorized for this message: {editing}. Return reply and empty actions. '
                              f'Current telemetry: {json.dumps(resources)}. Recent chat for context: {json.dumps(previous)}. '
                              f'Current request: {msg["text"]}')
                    mode = 'workspace-write' if editing else 'read-only'
                    cmd = f'codex exec -s {mode} --skip-git-repo-check --output-schema {{schema}} -o {{out}} -C {shlex.quote(str(workspace))} -'
                    try:
                        reply = agent.run_agent(prompt, cmd)['reply']
                    except Exception as exc:
                        logging.error('Resident invocation failed: %s', type(exc).__name__)
                        reply = 'Resident invocation failed. Check the cockpit service log and Codex login.'
                board.say('agent', 'Blue Zone resident', reply, reply_to=msg['id'], kind=msg.get('kind'))
                if editing:
                    marker.unlink(missing_ok=True)
        except Exception:
            logging.exception('Resident watch iteration failed')
        time.sleep(3)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Queue a workspace edit through the on-host operator account.')
    parser.add_argument('request')
    args = parser.parse_args()
    if 'SPARK_COCKPIT_DIR' not in os.environ:
        parser.error('Set SPARK_COCKPIT_DIR to the resident service state directory')
    print(board.say('human', 'SSH operator', args.request, kind='workspace-edit')['id'])
