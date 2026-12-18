"""Smoke test against a REAL Postgres: every main screen/API for every role must answer without a server error.

Run:  DATABASE_URL=postgresql://... python3 tests/smoke.py      (CI runs it on every push: .github/workflows/smoke.yml)
It creates its own tables/rows in that database, so point it at a throwaway database, never production.
Outside calls (Meta, Claude, OpenAI, Gethookd, RDAP) are replaced with stubs."""
import urllib.parse, time, io, json, os, sys

os.environ.setdefault('OWNER_EMAIL', 'owner@test.local')
assert 'neon' not in os.environ.get('DATABASE_URL', ''), 'Use a throwaway database, not production'
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'app'))

from lib import db, auth, meta  # noqa: E402

# stub everything that would leave the machine
for name in dir(meta):
    if name in ('accounts_for',):
        setattr(meta, name, lambda *a, **k: [])
meta.pause = lambda *a, **k: None
from lib import agent  # noqa: E402
agent.configured = lambda: False

from api import index  # noqa: E402
from lib import pages, accounts, scout  # noqa: E402

FAIL = []


HDRS = {}


def call(email, method, path, body=None, host='localhost', query='', raw=None, ctype='application/json'):
    raw = raw if raw is not None else json.dumps(body or {}).encode()
    env = {'REQUEST_METHOD': method, 'PATH_INFO': path, 'QUERY_STRING': query, 'HTTP_HOST': host, 'SERVER_NAME': host, 'SERVER_PORT': '80',
           'wsgi.input': io.BytesIO(raw), 'CONTENT_LENGTH': str(len(raw)), 'CONTENT_TYPE': ctype,
           'HTTP_ORIGIN': 'http://' + host, 'wsgi.url_scheme': 'http'}
    if email:
        env['HTTP_COOKIE'] = f"{auth.COOKIE}={auth.make_cookie(email)}"
    out = {}
    def sr(st, h, *a):
        out['st'] = int(st.split()[0])
        HDRS.clear()
        HDRS.update({k.lower(): v for k, v in h})
    try:
        b = b''.join(index.app(env, sr))
    except Exception as e:  # noqa: BLE001
        return 599, f'crash: {e!r}'
    return out.get('st', 0), b.decode('utf-8', 'replace')


def check(label, status, body, ok=(200,)):
    bad = status >= 500 or (body.startswith('{') and 'Server error' in body) or (ok and status not in ok)
    print(('FAIL ' if bad else 'ok   ') + f'{status} {label}' + (f'  -> {body[:200]}' if bad else ''))
    if bad:
        FAIL.append(label)


# ---------- seed ----------
db.conn()
people = [('owner@test.local', 'editor'), ('admin@test.local', 'admin'), ('buyer@test.local', 'buyer'), ('viewer@test.local', 'viewer')]
for i, (em, role) in enumerate(people):
    db.kv_set(f'team/smoke{i}', {'name': em.split('@')[0].title(), 'email': em, 'role': role, 'pwHash': auth.hash_pw('smoke-password-1')})
pages.setup()
accounts.setup()
try:
    scout.setup()
except Exception:  # noqa: BLE001
    pass
db.q("delete from pages where id like 'pg_smoke%'")
db.q("""insert into pages (id, slug, kind, name, status, input, content, published, created_by, assigned_to)
        values ('pg_smoketest01', 'smoke-page', 'info', 'Smoke page', 'done', %s, %s, true, 'buyer@test.local', 'buyer@test.local')""",
     (db.J({'network': 'hwaffiliate', 'url': 'https://example.com/p'}), db.J({'header': {'h1': 'Smoke headline'}})))
db.q("""insert into events (network, event, transaction_id, commission, utm_content) values ('hwaffiliate', 'purchase', 'smoke-1', 10, '123')
        on conflict do nothing""")

roles = [e for e, _ in people]
# ---------- every role: main GET screens ----------
for em in roles:
    who = em.split('@')[0]
    for path in ('/', '/api/health', '/api/pages', '/api/scouts', '/api/plan', '/api/networks', '/api/history', '/api/updates', '/api/guide'):
        st, b = call(em, 'GET', path)
        check(f'{who} GET {path}', st, b, ok=(200, 403))
    st, b = call(em, 'POST', '/api/db', {'op': 'all'})
    check(f'{who} POST /api/db all', st, b)
    st, b = call(em, 'GET', '/api/accounts')
    check(f'{who} GET /api/accounts', st, b, ok=(200, 403))
    st, b = call(em, 'GET', '/api/activity')
    check(f'{who} GET /api/activity', st, b, ok=(200, 403))

# ---------- page actions (owner + the buyer who owns it) ----------
for em in ('owner@test.local', 'buyer@test.local'):
    who = em.split('@')[0]
    for act, body, ok in (('network', {'network': 'hwaffiliate'}, (200,)), ('pixel', {'pixel_id': '1234567890123456'}, (200,)),
                          ('publish', {'published': True, 'postback_ok': True}, (200, 400)), ('publish', {'published': False}, (200,))):
        st, b = call(em, 'POST', f'/api/pages/pg_smoketest01/{act}', body)
        check(f'{who} POST page {act}', st, b, ok=ok)
st, b = call('owner@test.local', 'POST', '/api/pages/pg_smoketest01/assign', {'email': 'buyer@test.local'})
check('owner assign page', st, b)
st, b = call('owner@test.local', 'POST', '/api/pages/pg_smoketest01/publish', {'published': True, 'postback_ok': True})
check('owner publish (checklist)', st, b, ok=(200, 400))

# ---------- own domain -> Vercel (stubbed) ----------
from lib import vercel  # noqa: E402
VC = []
DNS_OK = [False]
NS_VERCEL = [True]
def fake_vercel(method, path, body=None):
    VC.append((method, path, (body or {}).get('name') or (body or {}).get('op')))
    if method == 'POST' and body.get('name') == '*.smoke-domain.com' and len(VC) > 3:
        raise vercel.VercelError(409, 'domain_already_in_use', 'exists')
    if method == 'GET' and '/config' in path:
        return {'misconfigured': not DNS_OK[0]}
    if method == 'GET' and path.startswith('/v5/domains/'):
        return {'domain': {'nameservers': ['ns1.vercel-dns.com', 'ns2.vercel-dns.com'] if NS_VERCEL[0] else ['dns1.registrar-servers.com']}}
    if path == '/v5/certs' and body.get('op') == 'startOrder':
        return {'challengesToResolve': [{'value': 'v1'}, {'value': 'v2'}, {'value': 'v1'}]}
    if path == '/v5/certs' and body.get('op') == 'finalizeOrder':
        return {'uid': 'cert_smoke'}
    return {'name': (body or {}).get('name') or path.rsplit('/', 1)[-1], 'verified': True}
vercel.call = fake_vercel
os.environ['VERCEL_TOKEN'] = 'test'
st, b = call('buyer@test.local', 'POST', '/api/pages/pg_smoketest01/domain_connect', {})
check('domain_connect without a domain -> 400', st, b, ok=(400,))
st, b = call('buyer@test.local', 'POST', '/api/pages/pg_smoketest01/domain', {'domain': 'brain.smoke-domain.com'})
check('buyer set domain', st, b)
st, b = call('buyer@test.local', 'POST', '/api/pages/pg_smoketest01/domain_connect', {})
check('buyer domain_connect', st, b)
st, b = call(None, 'GET', '/', host='brain.smoke-domain.com')
check('custom domain, page not published -> friendly 404', st, b, ok=(404,))
if 'not live yet' not in b:
    FAIL.append('unpublished custom domain message missing'); print('FAIL unpublished msg', b[:200])
if [x[2] for x in VC if x[0] == 'POST' and '/projects/' in x[1]] != ['smoke-domain.com', '*.smoke-domain.com'] or ('PATCH', '/v3/domains/smoke-domain.com', 'update') not in VC or ('PATCH', '/v5/certs', 'startOrder') not in VC:
    FAIL.append(f'vercel calls wrong: {VC}'); print('FAIL vercel calls wrong', VC)
st, b = call('buyer@test.local', 'POST', '/api/pages/pg_smoketest01/domain_connect', {})
check('domain_connect again (409 already on project) -> ok', st, b)
st, b = call('buyer@test.local', 'POST', '/api/pages/pg_smoketest01/domain_check', {})
check('buyer domain_check (with vercel status)', st, b)
if '"dns_ok": false' not in b and '"dns_ok":false' not in b:
    FAIL.append('domain_check missing vercel status'); print('FAIL domain_check missing vercel status', b[:300])
DNS_OK[0] = True
db.q("delete from kv where path like '_system/vercel_fix/%%'")
_real_check = pages.check_domain
pages.check_domain = lambda row: {'ok': True, 'connected': False, 'why': 'No secure connection yet.', 'ssl': True}
VC.clear()
st, b = call('buyer@test.local', 'POST', '/api/pages/pg_smoketest01/domain_check', {})
check('domain_check -> starts the SSL certificate (order + TXT records)', st, b)
if ('PATCH', '/v5/certs', 'startOrder') not in VC or [x for x in VC if x[1] == '/v2/domains/smoke-domain.com/records'].__len__() != 2:
    FAIL.append(f'cert not started right: {VC}'); print('FAIL cert not started right', VC)
VC.clear()
call('buyer@test.local', 'POST', '/api/pages/pg_smoketest01/domain_check', {})
if any(x[1] == '/v5/certs' for x in VC):
    FAIL.append('cert finished too soon'); print('FAIL cert finished too soon', VC)
_k = '_system/vercel_fix/smoke-domain.com'
_st = db.kv_data(_k) or {}
db.kv_set(_k, {**_st, 'at': _st.get('at', 0) - 30})
VC.clear()
st, b = call('buyer@test.local', 'POST', '/api/pages/pg_smoketest01/domain_check', {})
check('domain_check 30s later -> finishes the certificate', st, b)
if ('PATCH', '/v5/certs', 'finalizeOrder') not in VC or (db.kv_data(_k) or {}).get('phase') != 'done':
    FAIL.append(f'cert not finished: {VC} {db.kv_data(_k)}'); print('FAIL cert not finished', VC, db.kv_data(_k))
VC.clear()
call('buyer@test.local', 'POST', '/api/pages/pg_smoketest01/domain_check', {})
if any(x[1] == '/v5/certs' for x in VC):
    FAIL.append('cert retried too soon'); print('FAIL cert retried too soon', VC)
db.q("delete from kv where path like '_system/vercel_fix/%%'")
NS_VERCEL[0] = False
VC.clear()
call('buyer@test.local', 'POST', '/api/pages/pg_smoketest01/domain_check', {})
if any(x[1] == '/v5/certs' for x in VC):
    FAIL.append('cert started before nameservers moved'); print('FAIL cert started before nameservers moved', VC)
NS_VERCEL[0] = True
db.q("delete from kv where path like '_system/vercel_fix/%%'")
# domain watch (hourly): daily Vercel key check + alert after 1 hour stuck
from lib import domwatch  # noqa: E402
db.q("delete from kv where path = '_system/domain_watch'")
_t0 = time.time()
m1, w1 = domwatch.run(_t0)
if m1 or w1:
    FAIL.append(f'domwatch alerted too early: {m1} {w1}'); print('FAIL domwatch alerted too early', m1, w1)
m2, w2 = domwatch.run(_t0 + 3700)
if not any('brain.smoke-domain.com' in x for x in m2) or not any(x.get('page') == 'pg_smoketest01' for x in w2):
    FAIL.append(f'domwatch no stuck alert: {m2} {w2}'); print('FAIL domwatch no stuck alert', m2, w2)
m3, _ = domwatch.run(_t0 + 7400)
if any('brain.smoke-domain.com' in x for x in m3):
    FAIL.append('domwatch alerted twice'); print('FAIL domwatch alerted twice', m3)
st, b = call('owner@test.local', 'GET', '/api/pages')
check('pages list with domain alerts', st, b)
if 'domain_alerts' not in b or 'brain.smoke-domain.com does not open' not in b:
    FAIL.append('domain_alerts missing in /api/pages'); print('FAIL domain_alerts missing', b[-400:])
_fv = vercel.call
def _bad_key(method, path, body=None):
    if path.startswith('/v9/projects/'):
        raise vercel.VercelError(401, 'forbidden', 'Not authorized')
    return _fv(method, path, body)
vercel.call = _bad_key
st_ = db.kv_data('_system/domain_watch'); st_['key'] = {}; db.kv_set('_system/domain_watch', st_)
m4, w4 = domwatch.run(_t0 + 7500)
if not any('Vercel key' in x for x in m4) or not any(x.get('kind') == 'key' for x in w4):
    FAIL.append(f'domwatch key check: {m4} {w4}'); print('FAIL domwatch key check', m4, w4)
vercel.call = _fv
pages.check_domain = lambda row: {'ok': True, 'connected': True, 'why': ''}
m5, w5 = domwatch.run(_t0 + 7600)
if not any('opens now' in x for x in m5) or any(x.get('kind') == 'domain' for x in w5):
    FAIL.append(f'domwatch fixed msg: {m5} {w5}'); print('FAIL domwatch fixed msg', m5, w5)
db.q("delete from kv where path = '_system/domain_watch' or path like '_system/vercel_fix/%%'")
from lib import sync  # noqa: E402
_real_run = sync._run
def _boom(*a, **k):
    raise RuntimeError('meta down (smoke)')
sync._run = _boom
_r = sync.run(force=True)
sync._run = _real_run
if not isinstance(_r, dict) or 'meta down' not in str(_r.get('error')) or not db.kv_data('_system/domain_watch'):
    FAIL.append(f'sync.run + domain watch: {_r}'); print('FAIL sync.run + domain watch', _r)
db.q("delete from kv where path = '_system/domain_watch' or path like '_system/vercel_fix/%%'")
pages.check_domain = _real_check
st, b = call('viewer@test.local', 'POST', '/api/pages/pg_smoketest01/domain_connect', {})
check('viewer domain_connect -> 403', st, b, ok=(403,))
call('owner@test.local', 'POST', '/api/pages/pg_smoketest01/domain', {'domain': ''})
del os.environ['VERCEL_TOKEN']

# ---------- public page + postback ----------
db.q("update pages set published = true, pixel_id = '1234567890123456' where id = 'pg_smoketest01'")
st, b = call(None, 'GET', '/p/smoke-page')
check('public GET /p/smoke-page', st, b)
if 'fbq(' not in b:
    FAIL.append('pixel not injected on live page'); print('FAIL pixel not injected on live page')
st, b = call(None, 'POST', '/api/public/postback', {'txn': 'smoke-2', 'commission': 5}, query='network=hwaffiliate&key=wrong')
check('public postback (bad key → rejected, not crash)', st, b, ok=(200, 401, 403))

# ---------- H&W postbacks: sale, refund (subtracts), unpaid (ignored) ----------
db.kv_set('private/postback', {'key': 'smoke-key'})
db.q("delete from events where network = 'hwaffiliate' and transaction_id like 'hw-smoke-%'")
for body in ({'txn': 'hw-smoke-1', 'commission': 50, 'status': 'Paid', 'type': 'main'},
             {'txn': 'hw-smoke-1', 'commission': 50, 'status': 'Refunded', 'type': 'main'},
             {'txn': 'hw-smoke-2', 'commission': 40, 'status': 'Unpaid'}):
    st, b = call(None, 'POST', '/api/public/postback', body, query='network=hwaffiliate&key=smoke-key')
    check(f"H&W postback status={body['status']}", st, b)
rows = db.q("select transaction_id, event, transaction_type from events where network = 'hwaffiliate' and transaction_id like 'hw-smoke-%' order by id")
got = [(r['transaction_id'], r['event'], r['transaction_type']) for r in rows]
want = [('hw-smoke-1', 'purchase', 'SALE'), ('hw-smoke-1', 'purchase', 'RFND')]
print(('ok   ' if got == want else 'FAIL ') + f'H&W events stored as {got}')
if got != want:
    FAIL.append('H&W postback rows')

# ---------- Claude agent: new API key / missing agent rebuilds itself ----------
import importlib
ag = importlib.import_module('lib.agent')
made = []
def fake_call(method, path, body=None, timeout=60):
    if path == '/environments':
        made.append('env'); return {'id': f'env_new{len(made)}'}
    if path == '/agents':
        made.append('agent'); return {'id': f'agent_new{len(made)}'}
    if path == '/sessions':
        if body['agent'] == 'agent_gone':
            raise ag.AgentError('Anthropic API 404: Agent not found: agent_gone')
        return {'id': 'sesn_ok', 'agent': body['agent']}
    return {}
real_call, ag.call = ag.call, fake_call
os.environ['ANTHROPIC_API_KEY'] = 'smoke-key-A'
db.kv_set('_system/smoke_agent', {'agent_id': 'agent_old', 'environment_id': 'env_old', 'key_fp': 'other-workspace'})
st = ag.ensure('prompt', key='_system/smoke_agent', name='x', env_name='y')
ok1 = st['agent_id'] != 'agent_old' and st['environment_id'] != 'env_old'
print(('ok   ' if ok1 else 'FAIL ') + 'new API key -> agent and environment rebuilt')
if not ok1: FAIL.append('agent rebuild on new key')
st = db.kv_data('_system/smoke_agent'); st['agent_id'] = 'agent_gone'; db.kv_set('_system/smoke_agent', st)
try:
    s2 = ag.start_session('prompt', 't', 'hi', 'pg_x', agent={'key': '_system/smoke_agent', 'name': 'x', 'env_name': 'y'})
    ok2 = s2['id'] == 'sesn_ok' and s2['agent'] != 'agent_gone'
except Exception as e:  # noqa: BLE001
    ok2 = False; print('   ', e)
print(('ok   ' if ok2 else 'FAIL ') + 'agent not found (404) -> rebuilt once and session started')
if not ok2: FAIL.append('agent 404 rebuild')
ag.call = real_call

# ---------- page notes with category ----------
pages.note('pg_smoketest01', 'Smoke note: checkout renews every 28 days', 'warning', 'Ask the vendor', cat='ask', question='Is it a subscription?')
st, b = call('buyer@test.local', 'POST', '/api/pages/pg_smoketest01/status', {})
check('page status with categorized note', st, b)
if '"cat": "ask"' not in b and '"cat":"ask"' not in b:
    FAIL.append('note cat missing'); print('FAIL note cat missing')

# ---------- go live needs an ad account ----------
db.q("update pages set published = false, offer_key = null where id = 'pg_smoketest01'")
st, b = call('owner@test.local', 'POST', '/api/pages/pg_smoketest01/publish', {'published': True, 'postback_ok': True})
check('publish without ad account -> 400', st, b, ok=(400,))
if 'ad account' not in b:
    FAIL.append('ad account gate message'); print('FAIL ad account gate message', b[:200])

# ---------- go live needs a top photo ----------
db.q("update pages set published = false, pixel_id = '1234567890123456' where id = 'pg_smoketest01'")
st, b = call('owner@test.local', 'POST', '/api/pages/pg_smoketest01/publish', {'published': True, 'postback_ok': True})
check('publish without top photo -> 400', st, b, ok=(400,))
if 'top photo' not in b:
    FAIL.append('photo gate message'); print('FAIL photo gate message', b[:200])
db.q("update pages set published = true where id = 'pg_smoketest01'")

# ---------- show/hide page parts ----------
st, b = call('buyer@test.local', 'POST', '/api/pages/pg_smoketest01/hidden', {'hidden': ['buybox', 'bio', 'nonsense']})
check('buyer hide page parts', st, b)
if json.loads(b).get('page', {}).get('hidden') != ['buybox', 'bio']:
    FAIL.append('hidden ids not filtered'); print('FAIL hidden ids', b[:300])
db.q("update pages set published = true where id = 'pg_smoketest01'")
st, b = call(None, 'GET', '/p/smoke-page')
check('public page with hidden parts', st, b)
if '<div class="buybox">' in b or '<div class="bio">' in b:
    FAIL.append('hidden parts still shown'); print('FAIL hidden parts still shown')
st, b = call('viewer@test.local', 'POST', '/api/pages/pg_smoketest01/hidden', {'hidden': []})
check('viewer hide -> 403', st, b, ok=(403,))
st, b = call('buyer@test.local', 'POST', '/api/pages/pg_smoketest01/hidden', {'hidden': 'x'})
check('bad hidden value -> shows all', st, b)

# ---------- ad accounts: media buyers connect their own ----------
meta.accounts_for = lambda tok, *a, **k: [{'id': '111222333', 'name': 'Smoke acct', 'status': 1, 'currency': 'USD', 'business': 'Smoke BM'}]
st, b = call('viewer@test.local', 'POST', '/api/accounts', {'op': 'connect', 'name': 'x', 'token': 'EAA' + 'b' * 120})
check('viewer connect -> 403', st, b, ok=(403,))
st, b = call('buyer@test.local', 'POST', '/api/accounts', {'op': 'connect', 'name': 'Buyer BM', 'token': 'EAA' + 'b' * 120})
check('buyer connects Facebook', st, b)
cid = json.loads(b).get('result', {}).get('id')
mine = [c for c in json.loads(b).get('connections', []) if c.get('id') == cid]
if not mine or not mine[0].get('mine'):
    FAIL.append('buyer connection not marked mine'); print('FAIL buyer connection not marked mine')
db.q("insert into offers (key, name, offer, network) values ('smoke-own', 'Smoke own', 'Smoke own', 'hwaffiliate') on conflict (key) do nothing")
db.q("insert into offers (key, name, offer, network) values ('smoke-other', 'Smoke other', 'Smoke other', 'hwaffiliate') on conflict (key) do nothing")
db.q("update pages set offer_key = 'smoke-own', assigned_to = 'buyer@test.local' where id = 'pg_smoketest01'")
st, b = call('buyer@test.local', 'POST', '/api/accounts', {'op': 'map', 'key': 'smoke-own', 'acct': '111222333'})
check('buyer links own offer to account', st, b)
st, b = call('buyer@test.local', 'POST', '/api/accounts', {'op': 'map', 'key': 'smoke-other', 'acct': '111222333'})
check("buyer links someone else's offer -> 403", st, b, ok=(403,))
st, b = call('admin@test.local', 'POST', '/api/accounts', {'op': 'connect', 'name': 'Admin BM', 'token': 'EAA' + 'c' * 120})
check('admin connects Facebook', st, b)
aid = json.loads(b).get('result', {}).get('id')
st, b = call('buyer@test.local', 'POST', '/api/accounts', {'op': 'remove', 'id': aid})
check("buyer removes admin's connection -> 403", st, b, ok=(403,))
st, b = call('buyer@test.local', 'POST', '/api/accounts', {'op': 'remove', 'id': cid})
check('buyer removes own connection', st, b)
st, b = call('buyer@test.local', 'GET', '/api/accounts')
check('buyer GET accounts', st, b)
call('owner@test.local', 'POST', '/api/accounts', {'op': 'remove', 'id': aid})
call('owner@test.local', 'POST', '/api/accounts', {'op': 'map', 'key': 'smoke-own', 'acct': ''})
db.q("delete from offers where key in ('smoke-own', 'smoke-other')")
db.q("update pages set offer_key = null where id = 'pg_smoketest01'")
meta.accounts_for = lambda *a, **k: []

# ---------- heatmap ----------
heat_mod = __import__('lib.heat', fromlist=['setup']); heat_mod.setup()
db.q("delete from heat_clicks where page_id = 'pg_smoketest01'")
db.q("delete from heat_visits where page_id = 'pg_smoketest01'")
db.q("update pages set published = true where id = 'pg_smoketest01'")
st, b = call(None, 'GET', '/p/smoke-page')
if '/api/public/heat' not in b:
    FAIL.append('heat script missing on public page'); print('FAIL heat script missing on public page')
st, b = call('owner@test.local', 'GET', '/p/smoke-page')
if '/api/public/heat' in b:
    FAIL.append('heat script on team visit'); print('FAIL heat script shown to signed-in user')
beacon = {'page': 'pg_smoketest01', 'v': None, 'vid': 'smokevisit123', 'd': 'm', 'w': 390, 'h': 4000, 'depth': 62,
          'clicks': [[10, 1200, 'Bundle 3'], [-40, 300, 'Link: See the offer'], ['bad', 1], [99999, 5]]}
st, b = call(None, 'POST', '/api/public/heat', beacon)
check('heat beacon', st, b, ok=(204,))
st, b = call(None, 'POST', '/api/public/heat', dict(beacon, depth=80, clicks=[[0, 3900, 'Bundle 1']]))
check('heat beacon again (same visit)', st, b, ok=(204,))
st, b = call(None, 'POST', '/api/public/heat', {'page': 'pg_nope', 'vid': 'x'})
check('heat beacon unknown page', st, b, ok=(204,))
st, b = call(None, 'POST', '/api/public/heat', b'garbage' if False else {'page': 'pg_smoketest01', 'vid': '!!', 'depth': 'x'})
check('heat beacon bad data', st, b, ok=(204,))
for who in ('viewer@test.local', 'buyer@test.local', 'owner@test.local'):
    st, b = call(who, 'POST', '/api/pages/pg_smoketest01/heat', {'device': 'm', 'v': 'all', 'days': 30})
    check(f'heat data as {who.split("@")[0]}', st, b)
hd = json.loads(b).get('heat', {})
if hd.get('visits') != 1 or hd.get('clicks_total') != 3 or (hd.get('reach') or [0])[16] != 100.0:
    FAIL.append(f'heat data wrong: {hd.get("visits")}, {hd.get("clicks_total")}, {hd.get("reach")}'); print('FAIL heat data wrong', hd)
for q in ({'device': 'd', 'v': 'B', 'days': 7}, {'device': 'm', 'v': 'A', 'days': 'abc'}, {}):
    st, b = call('viewer@test.local', 'POST', '/api/pages/pg_smoketest01/heat', q)
    check(f'heat data {q or "defaults"}', st, b)
st, b = call(None, 'POST', '/api/pages/pg_smoketest01/heat')
check('heat data signed out -> 401', st, b, ok=(401,))
db.q("delete from heat_clicks where page_id = 'pg_smoketest01'")
db.q("delete from heat_visits where page_id = 'pg_smoketest01'")

# networks tab: seeded once, admin-only changes
from lib import netapps  # noqa: E402
st, b = call('viewer@test.local', 'GET', '/api/networks')
check('viewer GET /api/networks', st, b)
if len(json.loads(b).get('items') or []) < 20:
    FAIL.append('networks seed'); print('FAIL networks seed missing')
st, b = call('buyer@test.local', 'POST', '/api/networks', {'op': 'create', 'fields': {'name': 'Smoke net'}})
check('buyer networks create -> 403', st, b, ok=(403,))
st, b = call('admin@test.local', 'POST', '/api/networks', {'op': 'create', 'fields': {'name': 'Smoke net', 'status': 'reply', 'top': True}})
check('admin networks create', st, b)
nid = json.loads(b).get('id')
st, b = call('admin@test.local', 'POST', '/api/networks', {'op': 'update', 'id': nid, 'fields': {'status': 'approved', 'login_url': 'nope'}})
check('networks bad login url -> 400', st, b, ok=(400,))
st, b = call('owner@test.local', 'POST', '/api/networks', {'op': 'update', 'id': nid, 'fields': {'status': 'approved', 'next_step': 'Log in', 'top': False}})
check('owner networks update', st, b)
st, b = call('admin@test.local', 'POST', '/api/networks', {'op': 'update', 'id': nid, 'fields': {'status': ['x']}})
check('networks bad status type -> 400', st, b, ok=(400,))
st, b = call('owner@test.local', 'POST', '/api/networks', {'op': 'delete', 'id': nid})
check('owner networks delete', st, b)
st, b = call('owner@test.local', 'POST', '/api/networks', {'op': 'delete', 'id': 'na_000000000000'})
check('networks delete missing -> 404', st, b, ok=(404,))

# ---------- Test Plan ----------
from lib import plan  # noqa: E402
plan.setup()
db.q("delete from plan_items where name like 'Smoke%'")
db.q("update pages set published = false where id = 'pg_smoketest01'")
st, b = call('viewer@test.local', 'POST', '/api/plan', {'op': 'create', 'name': 'Smoke viewer'})
check('viewer plan create -> 403', st, b, ok=(403,))
st, b = call('buyer@test.local', 'POST', '/api/plan', {'op': 'create', 'name': 'Smoke offer', 'network': 'hwaffiliate', 'payout': '$40', 'budget': '$300', 'days': '5'})
check('buyer plan create', st, b)
pid = json.loads(b).get('id', '')
st, b = call('admin@test.local', 'POST', '/api/plan', {'op': 'create', 'name': 'Smoke admin offer', 'assigned_to': 'admin@test.local'})
check('admin plan create', st, b)
aid = json.loads(b).get('id', '')
st, b = call('buyer@test.local', 'POST', '/api/plan', {'op': 'update', 'id': aid, 'fields': {'status': 'scheduled'}})
check("buyer edit someone else's plan item -> 403", st, b, ok=(403,))
st, b = call('buyer@test.local', 'POST', '/api/plan', {'op': 'update', 'id': pid, 'fields': {'status': 'scheduled', 'start_date': '2026-12-14', 'angles': '1. x'}})
check('buyer schedule own plan item', st, b)
st, b = call('buyer@test.local', 'POST', '/api/plan', {'op': 'update', 'id': pid, 'fields': {'start_date': 'soon'}})
check('bad date -> 400', st, b, ok=(400,))
st, b = call('buyer@test.local', 'POST', '/api/plan', {'op': 'delete', 'id': pid})
check('buyer delete plan item -> 403', st, b, ok=(403,))
plan.link_page(pid, 'pg_smoketest01')
db.q("update pages set published = true where id = 'pg_smoketest01'")
st, b = call('buyer@test.local', 'GET', '/api/plan')
check('GET /api/plan with linked page', st, b)
it = next((x for x in json.loads(b).get('items', []) if x['id'] == pid), {})
if it.get('status') != 'testing':
    FAIL.append('plan auto-move to testing'); print('FAIL plan item did not move to testing', it.get('status'))
if json.loads(b).get('share') is not None:
    FAIL.append('buyer sees share token'); print('FAIL buyer sees share token')
st, b = call('buyer@test.local', 'POST', '/api/plan', {'op': 'share', 'on': True})
check('buyer share -> 403', st, b, ok=(403,))
st, b = call('owner@test.local', 'POST', '/api/plan', {'op': 'share', 'on': True, 'money': True, 'who': True})
check('owner make partner link', st, b)
tok = json.loads(b)['share']['token']
st, b = call(None, 'GET', f'/plan/{tok}')
check('public partner page', st, b)
if 'Smoke offer' not in b:
    FAIL.append('partner page missing item'); print('FAIL partner page missing item')
st, b = call(None, 'GET', '/plan/wrong-token-123')
check('partner page wrong token -> 404', st, b, ok=(404,))
call('owner@test.local', 'POST', '/api/plan', {'op': 'share', 'on': False})
st, b = call(None, 'GET', f'/plan/{tok}')
check('partner page turned off -> 404', st, b, ok=(404,))
st, b = call('owner@test.local', 'POST', '/api/plan', {'op': 'update', 'id': pid, 'fields': {'status': 'killed', 'why': 'No sales', 'assigned_to': 'admin@test.local'}})
check('owner kill + reassign', st, b)
st, b = call('owner@test.local', 'POST', '/api/plan', {'op': 'delete', 'id': aid})
check('owner delete plan item', st, b)
db.q("delete from plan_items where name like 'Smoke%'")

# ── own design (.zip) pages ──
import zipfile as _zf  # noqa: E402
def _zip(files):
    bio = io.BytesIO()
    with _zf.ZipFile(bio, 'w') as z:
        for k, v in files.items():
            z.writestr(k, v)
    return bio.getvalue()
ZIP = _zip({'site/index.html': '<html><head><title>Smoke Up</title><link rel="stylesheet" href="/css/a.css"></head><body><a href="{{BUY_URL}}">Buy</a><a href="https://www.jvzoo.com/b/1/2/3">J</a></body></html>',
            'site/css/a.css': 'body{color:red}', 'site/about.html': '<html><head></head><body>About</body></html>', 'site/evil.exe': 'x', '__MACOSX/site/._index.html': 'x'})
st, b = call('viewer@test.local', 'POST', '/api/pages/upload', raw=ZIP, ctype='application/zip', query='name=Smoke+Up')
check('viewer upload design -> 403', st, b, ok=(403,))
st, b = call('buyer@test.local', 'POST', '/api/pages/upload', raw=b'not a zip', ctype='application/zip')
check('upload not a zip -> 400', st, b, ok=(400,))
st, b = call('buyer@test.local', 'POST', '/api/pages/upload', raw=b'<!DOCTYPE html><html><head><title>One file</title></head><body><a href="{{BUY_URL}}">Buy</a></body></html>', ctype='application/octet-stream', query='name=Smoke+One')
check('buyer uploads a single .html file', st, b)
if st == 200 and (json.loads(b)['page'].get('upload') or {}).get('buy_tags') != 1:
    FAIL.append('single html meta'); print('FAIL single html', b[:300])
if st == 200:
    _sid = json.loads(b)['page']['id']; db.q('delete from page_files where page_id = %s', (_sid,)); db.q('delete from pages where id = %s', (_sid,))
st, b = call('buyer@test.local', 'POST', '/api/pages/upload', raw=_zip({'a.html': 'x'}), ctype='application/zip')
check('upload without index.html -> 400', st, b, ok=(400,))
st, b = call('buyer@test.local', 'POST', '/api/pages/upload', raw=ZIP, ctype='application/zip',
             query=urllib.parse.urlencode({'name': 'Smoke Up', 'url': 'https://seller.example.com', 'network': 'jvzoo', 'buy': 'https://www.jvzoo.com/b/9/8/7'}))
check('buyer upload design', st, b)
up = json.loads(b)['page'] if st == 200 else {}
upid, upslug = up.get('id', ''), up.get('slug', '')
if (up.get('upload') or {}).get('files') != 3 or up.get('buy_url') != 'https://www.jvzoo.com/b/9/8/7' or up.get('kind') != 'upload':
    FAIL.append(f'upload meta wrong: {up}'); print('FAIL upload meta', up)
st, b = call('buyer@test.local', 'GET', f'/p/{upslug}')
check('upload preview redirects to /p/slug/', st, b, ok=(302,))
st, b = call('buyer@test.local', 'GET', f'/p/{upslug}/')
check('upload preview (sandboxed)', st, b)
if 'sandbox' not in HDRS.get('content-security-policy', '') or f'/p/{upslug}/css/a.css' not in b or 'https://www.jvzoo.com/b/9/8/7' not in b or 'sendBeacon' in b:
    FAIL.append('upload preview wrong'); print('FAIL upload preview', HDRS, b[:300])
st, b = call('buyer@test.local', 'GET', f'/p/{upslug}/css/a.css')
check('upload preview asset', st, b)
st, b = call(None, 'GET', f'/p/{upslug}/')
check('upload preview signed out (unpublished) -> 404', st, b, ok=(404,))
st, b = call(None, 'GET', f'/p/{upslug}/css/a.css')
check('upload preview asset loads without cookie (sandboxed iframe)', st, b)
if HDRS.get('access-control-allow-origin') != '*' or 'sandbox' not in HDRS.get('content-security-policy', ''):
    FAIL.append('preview asset headers'); print('FAIL preview asset headers', HDRS)
_bad = bytearray(ZIP); _i = _bad.find(b'body{color'); _bad[_i:_i + 4] = b'XXXX'
st, b = call('buyer@test.local', 'POST', '/api/pages/upload', raw=bytes(_bad), ctype='application/zip')
check('upload corrupt zip -> 400 (not 500)', st, b, ok=(400,))
st, b = call('buyer@test.local', 'POST', f'/api/pages/{upid}/changes', {'text': 'x'})
check('upload page: Claude changes blocked', st, b, ok=(400,))
st, b = call('buyer@test.local', 'POST', f'/api/pages/{upid}/buy_link', {'url': 'https://www.jvzoo.com/b/5/5/5'})
check('upload page: set buy link', st, b)
st, b = call('buyer@test.local', 'POST', f'/api/pages/{upid}/files', raw=ZIP, ctype='application/zip')
check('upload page: new version', st, b)
st, b = call('buyer@test.local', 'POST', f'/api/pages/{upid}/publish', {'published': True})
check('upload page: publish without domain -> 400', st, b, ok=(400,))
db.q("update pages set domain = 'up.smoke-domain.com', published = true where id = %s", (upid,))
st, b = call(None, 'GET', '/', host='up.smoke-domain.com')
check('upload page live on own domain', st, b)
if 'https://www.jvzoo.com/b/5/5/5' not in b or 'sendBeacon' not in b or 'data-bundle' not in b or 'content-security-policy' in HDRS:
    FAIL.append('upload live page wrong'); print('FAIL upload live', b[-600:])
st, b = call(None, 'GET', '/css/a.css', host='up.smoke-domain.com')
check('upload asset on own domain', st, b)
st, b = call(None, 'GET', '/about', host='up.smoke-domain.com')
check('upload pretty URL /about', st, b)
st, b = call(None, 'GET', '/evil.exe', host='up.smoke-domain.com')
check('upload: disallowed file not stored -> 404', st, b, ok=(404,))
st, b = call(None, 'GET', '/api/pages', host='up.smoke-domain.com')
check('own domain: dashboard API not reachable -> 404', st, b, ok=(404,))
st, b = call('buyer@test.local', 'GET', '/api/pages')
check('pages list with an upload page', st, b)
st, b = call('owner@test.local', 'POST', f'/api/pages/{upid}/delete', {})
check('owner deletes upload page', st, b)
if db.q1('select 1 as x from page_files where page_id = %s', (upid,)):
    FAIL.append('upload files left after delete'); print('FAIL upload files left')

print(f"\n{'FAILED: ' + ', '.join(FAIL) if FAIL else 'All smoke checks passed'}")
sys.exit(1 if FAIL else 0)
