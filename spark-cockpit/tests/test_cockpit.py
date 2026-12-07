"""Board, views, chat, agent policy and HTTP, on a throwaway state directory (no systemd needed)."""
import importlib, json, os, sys, threading, time, urllib.error, urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


@pytest.fixture()
def ck(tmp_path, monkeypatch):
    monkeypatch.setenv('SPARK_COCKPIT_DIR', str(tmp_path / 'state'))
    import cockpit.queue, cockpit.board, cockpit.vitals, cockpit.agent, cockpit.web
    mods = [importlib.reload(m) for m in (cockpit.queue, cockpit.board, cockpit.vitals, cockpit.agent, cockpit.web)]
    return dict(zip(('queue', 'board', 'vitals', 'agent', 'web'), mods))


def post(b, **kw):
    p = dict(agent='a1', by='alex', task='t/one', kind='progress', title='step') | kw
    out, warn = b.validate(p)
    b.append(out)
    return out, warn


def test_validate_rejects_missing_and_bad_fields(ck):
    b = ck['board']
    with pytest.raises(b.Invalid) as e:
        b.validate(dict(agent='a', task='t', kind='progress', title='x'))
    assert 'by is required' in str(e.value)
    for bad in (dict(kind='nope'), dict(status='great'), dict(progress={'done': 'x'}), dict(metrics=[{'name': 'm', 'value': 'fast'}]),
                dict(links=[{'href': 'javascript:alert(1)'}]), dict(metrics=[{'name': 'm', 'value': 1, 'better': 'more'}])):
        with pytest.raises(b.Invalid):
            b.validate(dict(agent='a', by='b', task='t', kind='progress', title='x') | bad)
    with pytest.raises(b.Invalid) as e:
        b.validate(dict(agent='a', by='b', task='t', kind='note', title='x', text='y' * 70000))
    assert e.value.code == 413


def test_result_without_receipt_warns(ck):
    _, warn = post(ck['board'], kind='result', metrics=[{'name': 'ttft', 'value': 114, 'unit': 's', 'better': 'lower'}])
    assert any('job id' in w for w in warn)


def test_views_build_cards_series_alerts(ck):
    b = ck['board']
    post(b, kind='start', title='sweep started', progress={'done': 0, 'total': 20, 'unit': 'items'})
    post(b, title='p4096 done', progress={'done': 3, 'total': 20, 'unit': 'items'}, metrics=[{'name': 'ttft', 'value': 200, 'unit': 's', 'better': 'lower', 'ref': 600}])
    post(b, title='p8192 done', progress={'done': 4, 'total': 20, 'unit': 'items'}, metrics=[{'name': 'ttft', 'value': 180, 'unit': 's', 'better': 'lower'}])
    post(b, task='t/two', kind='failed', title='build broke', severity='error')
    post(b, task='t/three', kind='done', title='all good', status='pass')
    v = b.views(b.tail(b.POSTS, 100))
    cards = {t['task']: t for t in v['tasks']}
    assert v['tasks'][0]['task'] == 't/two'  # failures first
    one = cards['t/one']
    assert one['status'] == 'running' and one['progress']['done'] == 4 and one['posts'] == 3
    m = one['metrics'][0]
    assert m['value'] == 180 and m['prev'] == 200 and m['ref'] == 600
    s = [x for x in v['metrics'] if x['name'] == 'ttft'][0]
    assert [h[1] for h in s['history']] == [200, 180]
    assert [a['task'] for a in v['alerts']] == ['t/two'] and cards['t/three']['status'] == 'pass'


def test_chat_pending_and_tape(ck):
    b, q = ck['board'], ck['queue']
    m = b.say('human', 'alex', 'what is running?')
    assert [x['id'] for x in b.pending(b.chat())] == [m['id']]
    b.say('agent', 'cockpit-agent', 'nothing', reply_to=m['id'])
    assert b.pending(b.chat()) == []
    q.act('note', 'a1', 'alex', None, 'hello')
    post(b)
    assert {x['src'] for x in b.tape(50)} == {'chat', 'queue', 'post'}
    with pytest.raises(b.Invalid):
        b.say('human', '', 'anonymous')


def test_policy(ck, monkeypatch):
    a, q = ck['agent'], ck['queue']
    ok, text = a.execute(dict(verb='shell', why='x'), 'alex')
    assert not ok and 'not an allowed action' in text
    ok, text = a.execute(dict(verb='submit', name='big', cmd='sleep 1', mem_gb=500, why='x'), 'alex')
    assert not ok and 'above' in text
    ok, _ = a.execute(dict(verb='submit', name='small', cmd='sleep 1', mem_gb=4, why='quick test', cwd=str(ROOT)), 'alex')
    j = q.jobs()[0]
    assert ok and j['state'] == 'queued' and j['agent'] == 'cockpit-agent' and j['by'] == 'alex via chat'
    ok, _ = a.execute(dict(verb='hold', why='lab'), 'alex')
    assert ok and q.cfg()['hold'] and q.cfg()['hold_by'] == 'alex via chat'
    ok, _ = a.execute(dict(verb='cancel', job='small', why='not needed'), 'alex')
    assert ok and q.jobs()[0]['state'] == 'cancelled'


def test_agent_loop_with_fake_runner(ck, tmp_path):
    a, b, q = ck['agent'], ck['board'], ck['queue']
    fake = tmp_path / 'fake.py'
    fake.write_text('import json,sys\nsys.stdin.read()\nopen(sys.argv[1],"w").write(json.dumps({"reply":"Holding the queue.","actions":[{"verb":"hold","why":"lab","job":None,"name":None,"mem_gb":None,"cmd":None,"cwd":None,"exclusive":None,"pid":None,"stop_file":None,"text":None,"task":None,"kind":None},{"verb":"stop","why":"x","job":"nosuchjob","name":None,"mem_gb":None,"cmd":None,"cwd":None,"exclusive":None,"pid":None,"stop_file":None,"text":None,"task":None,"kind":None}]}))\n')
    m = b.say('human', 'alex', 'hold the queue please')
    a.loop(once=True, cmd_template=f'{sys.executable} {fake} {{out}}')
    reply = [x for x in b.chat() if x.get('reply_to') == m['id']][0]
    assert reply['text'] == 'Holding the queue.' and q.cfg()['hold']
    assert [x['ok'] for x in reply['actions']] == [True, False]


def test_prompt_contains_state(ck):
    a, b = ck['agent'], ck['board']
    post(b, title='sweep at 6 of 20')
    m = b.say('human', 'alex', 'how is the sweep?')
    p = a.prompt_for(m, b.chat())
    assert 'sweep at 6 of 20' in p and 'how is the sweep?' in p and 'Allowed actions' in p


def test_http(ck):
    w, b = ck['web'], ck['board']
    srv = w.ThreadingHTTPServer(('127.0.0.1', 0), w.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f'http://127.0.0.1:{srv.server_address[1]}'

    def call(path, body=None):
        req = urllib.request.Request(base + path, data=None if body is None else json.dumps(body).encode(), headers={'Content-Type': 'application/json'})
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read()) if 'json' in r.headers['Content-Type'] else r.read()
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())
    try:
        ck['queue'].setup()
        now = round(time.time())
        samples = [dict(t=now - age) for age in range(3004, 3, -5)]
        ck['vitals'].VITALS.write_text(''.join(json.dumps(sample) + '\n' for sample in samples))
        assert call('/api/post', dict(agent='a', task='t', kind='note', title='x'))[0] == 400  # no "by"
        assert call('/api/post', dict(agent='a', by='b', task='t', kind='note', title='x', text='y' * 70000))[0] == 413
        code, out = call('/api/post', [dict(agent='a', by='b', task='t', kind='progress', title='x', progress={'done': 1, 'total': 2})])
        assert code == 200 and out['ok']
        assert call('/api/chat', dict(name='', text='hi'))[0] == 400
        assert call('/api/chat', dict(name='alex', text='hi'))[0] == 200
        code, st = call('/api/state')
        assert code == 200 and st['board']['tasks'][0]['task'] == 't' and st['pending'] == 1
        code, profiled = call('/api/state?recent=1')
        assert code == 200
        recent = samples[-5:]
        assert profiled['vitals'][-5:] == recent
        assert len(st['vitals']) < len(profiled['vitals']) < len(samples)
        with urllib.request.urlopen(base + '/api/stream?recent=1', timeout=3) as stream:
            event = json.loads(stream.readline().removeprefix(b'data: '))
            assert event['vitals'][-5:] == recent
        code, page = call('/')
        assert code == 200 and b'Spark cockpit' in page
    finally:
        srv.shutdown()
