#!/usr/bin/env python3
"""Post a synthetic mix of work to a cockpit (for trying the wall). Usage: demo_feed.py [--rounds N] [--every S]

Every post says it is synthetic (agent names start with demo-), so it is never mistaken for a real run.
"""
import argparse, random, sys, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cockpit import board  # noqa: E402


def put(**p):
    post, _ = board.validate(p)
    board.append(post)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--rounds', type=int, default=12)
    ap.add_argument('--every', type=float, default=1.0)
    a = ap.parse_args()
    rnd = random.Random(7)
    put(agent='demo-sweeper', by='demo user', task='demo/prompt-sweep', kind='start', title='prompt-size sweep started (synthetic)',
        progress=dict(done=0, total=a.rounds, unit='sizes'))
    put(agent='demo-builder', by='demo user', task='demo/engine-build', kind='build', title='CUDA build of the engine (synthetic)', status='running')
    ttft = 600.0
    for i in range(1, a.rounds + 1):
        ttft *= rnd.uniform(0.85, 1.02)
        put(agent='demo-sweeper', by='demo user', task='demo/prompt-sweep', kind='progress', title=f'size {2 ** (i + 8)} tokens measured (synthetic)',
            progress=dict(done=i, total=a.rounds, unit='sizes'),
            metrics=[dict(name='ttft', value=round(ttft, 1), unit='s', better='lower', ref=600), dict(name='decode', value=round(rnd.uniform(0.7, 0.9), 2), unit='tok/s', better='higher')])
        put(agent='demo-evaluator', by='demo user', task='demo/accuracy', kind='metric', title=f'checkpoint n={50 * i} (synthetic)',
            metrics=[dict(name='loss upper bound', value=round(12 / i ** 0.5, 2), unit='pts', better='lower', ref=5)])
        if i == 3:
            put(agent='demo-builder', by='demo user', task='demo/engine-build', kind='build', title='CUDA build passed in 6 min (synthetic)', status='pass')
        if i == 5:
            put(agent='demo-tester', by='demo user', task='demo/unit-tests', kind='test', title='59 tests, 1 failed (synthetic)', status='fail', severity='warn')
        time.sleep(a.every)
    put(agent='demo-sweeper', by='demo user', task='demo/prompt-sweep', kind='done', title='sweep finished (synthetic)', status='done')


if __name__ == '__main__':
    main()
