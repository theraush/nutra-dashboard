"""NUTRA dashboard on Vercel: one Python (WSGI) function serves every route (see vercel.json)."""
import os, sys, json, re, html, hmac, hashlib, urllib.parse, secrets, datetime, time
from http.cookies import SimpleCookie

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from lib import activity
from lib import db, auth, postback, sync, pages, images, advertorial, agent, infoad, history, abtest, heroes, notify, domainideas, clickbank, accounts, scout, vercel, plan, heat, domwatch, netapps, upload  # noqa: E402

STATIC = os.path.join(ROOT, 'static')
PATH_RE = re.compile(r'^[A-Za-z0-9_\-.~:@+]{1,200}/[A-Za-z0-9_\-.~:@+]{1,200}$')
SECURE = os.environ.get('VERCEL') == '1'


def read_static(name):
    with open(os.path.join(STATIC, name), encoding='utf-8') as f:
        return f.read()


# ── tiny response helpers ──
class Resp:
    def __init__(self, status=200, body=b'', ctype='text/html; charset=utf-8', headers=None):
        self.status, self.body, self.headers = status, body if isinstance(body, bytes) else body.encode(), [('Content-Type', ctype)] + (headers or [])


def _dom_alerts():
    try:
        return domwatch.warnings()
    except Exception:
        return []


def jresp(obj, status=200, headers=None):
    return Resp(status, json.dumps(obj, default=str), 'application/json', [('Cache-Control', 'no-store')] + (headers or []))


def redirect(to, headers=None):
    return Resp(302, b'', 'text/plain', [('Location', to)] + (headers or []))


def cookie_header(value, max_age):
    c = f'{auth.COOKIE}={value}; Path=/; HttpOnly; SameSite=Lax; Max-Age={max_age}'
    return ('Set-Cookie', c + ('; Secure' if SECURE else ''))


STATUS = {200: '200 OK', 302: '302 Found', 400: '400 Bad Request', 401: '401 Unauthorized', 403: '403 Forbidden',
          404: '404 Not Found', 405: '405 Method Not Allowed', 409: '409 Conflict', 410: '410 Gone', 413: '413 Payload Too Large', 500: '500 Internal Server Error', 503: '503 Service Unavailable'}


# ── request parsing ──
def params_of(env, body):
    out = {}
    if body:
        ct = env.get('CONTENT_TYPE', '')
        if 'json' in ct:
            try:
                j = json.loads(body)
                if isinstance(j, dict):
                    out.update({k: v for k, v in j.items()})
            except ValueError:
                pass
        elif not ct.startswith(('image/', 'application/zip', 'application/x-zip', 'application/octet-stream')):
            out.update({k: v for k, v in urllib.parse.parse_qsl(body.decode(errors='replace'), keep_blank_values=True)})
    out.update({k: v for k, v in urllib.parse.parse_qsl(env.get('QUERY_STRING', ''), keep_blank_values=True)})
    return out


def current_user(env):
    if (env.get('HTTP_AUTHORIZATION') or '').startswith('Bearer nk_'):
        return auth.agent_from_bearer(env['HTTP_AUTHORIZATION'])
    c = SimpleCookie(env.get('HTTP_COOKIE', ''))
    m = c.get(auth.COOKIE)
    return auth.read_cookie(m.value) if m else None


def same_origin(env):
    """Block cross-site form posts to state-changing endpoints."""
    o = env.get('HTTP_ORIGIN')
    if not o:
        return True
    return urllib.parse.urlparse(o).netloc == env.get('HTTP_HOST')


# ── pages ──
def auth_page(title, sub, fields, button, error='', action='', foot=''):
    inputs = ''.join(f'<label>{html.escape(l)}<input name="{n}" type="{t}" autocomplete="{ac}" required{" autofocus" if i == 0 else ""}></label>'
                     for i, (l, n, t, ac) in enumerate(fields))
    return read_static('auth.html').replace('{{TITLE}}', html.escape(title)).replace('{{SUB}}', sub).replace('{{FIELDS}}', inputs) \
        .replace('{{BUTTON}}', html.escape(button)).replace('{{ERROR}}', f'<p class="err" role="alert">{html.escape(error)}</p>' if error else '') \
        .replace('{{ACTION}}', action).replace('{{FOOT}}', f'<p class="foot">{foot}</p>' if foot else '')


def dashboard_page(user):
    page = read_static('dashboard.html')
    snap = db.q1('select data from snapshot where id = 1')
    if snap:
        data = json.dumps(snap['data'], separators=(',', ':'), ensure_ascii=False).replace('</', '<\\/')
        page = re.sub(r'const DATA = \{.*?\};\n', lambda m: 'const DATA = ' + data + ';\n', page, count=1, flags=re.S)
    me = json.dumps({'id': user['id'], 'email': user['email'], 'name': user['name'], 'role': user['role'], 'roleLabel': auth.ROLE_LABEL.get(user['role'], user['role'])}).replace('</', '<\\/')
    head = read_static('head.html')
    return head + f'<script>window.NUTRA_HOSTED=true;window.NUTRA_ME={me};</script><script>{read_static("shim.js")}</script>\n' + page + '\n</body></html>'


FORGOT = '<a href="/forgot">Forgot your password?</a>'
FORGOT_TEXT = ('<b>Team members:</b> ask the dashboard owner to press <b>Reset login</b> next to your name in Settings → Users. '
               'They send you a new link and you choose a new password.<br><br>'
               '<b>Owner:</b> in Vercel → nutra-dashboard → Settings → Environment Variables, add <b>OWNER_RESET_CODE</b> '
               '(any code you make up, 8+ characters) and redeploy. Then open <b>/reset</b>, type that code and a new password. '
               'Delete the variable afterwards.')


# ── page builder ──
def base_url(env):
    return ('https://' if SECURE else 'http://') + env.get('HTTP_HOST', '')


LOGGED_PAGE_ACTS = {
    'publish': lambda p: 'Published page' if p.get('published') else 'Unpublished page',
    'delete': lambda p: 'Deleted page', 'changes': lambda p: 'Asked Claude for changes on', 'redo_images': lambda p: 'Redid images on',
    'abtest': lambda p: f"A/B test: {str(p.get('op') or 'change')[:20]} on", 'buy_link': lambda p: 'Changed the buy link on',
    'hidden': lambda p: f"Showed/hid parts ({len(p['hidden']) if isinstance(p.get('hidden'), list) else 0} hidden) on", 'domain': lambda p: 'Changed the domain on', 'domain_connect': lambda p: 'Connected the domain in Vercel for', 'offer': lambda p: 'Linked an ad account to', 'audience': lambda p: 'Changed the audience on',
    'stop': lambda p: 'Stopped the build of', 'pixel': lambda p: (f"Set Facebook Pixel {re.sub(r'[^0-9]', '', str(p.get('pixel_id') or ''))} on" if re.sub(r'[^0-9]', '', str(p.get('pixel_id') or '')) else 'Removed the Facebook Pixel from'), 'network': lambda p: f"Set the network to {str(p.get('network') or '')[:20]} on", 'retry': lambda p: 'Retried the build of',
}


def api_pages(env, path, method, p, user):
    if not user or user['role'] == 'agent':
        return jresp({'ok': False, 'error': 'signed out'}, 401)
    if path == '/api/pages' and method == 'GET':
        team = [{'email': m['email'].lower(), 'name': m.get('name') or m['email'], 'role': auth.role_of(m)} for m in auth.members() if m.get('email')]
        return jresp({'ok': True, 'pages': [pages.public(r) for r in pages.list_pages()],
                      'team': [t for t in team if t['role'] in ('owner', 'admin', 'buyer')],
                      'networks': {r['path'].split('/', 1)[1]: (r['data'] or {}).get('name') or r['path'].split('/', 1)[1] for r in db.kv_list('networks') if isinstance(r.get('data'), dict)},
                      'postback_networks': [r['network'] for r in db.q("select distinct network from events where network is not null and received_at > now() - interval '120 days'")],
                      'ready': {'claude': agent.configured(), 'vercel': vercel.configured(), 'images': images.configured(), 'higgsfield': images.hf_configured(),
                                'image_models': (db.kv_data('_system/image_models') or {}).get('ids', [])[:3]},
                      'domain_alerts': _dom_alerts()})
    if method != 'POST' or not same_origin(env):
        return jresp({'ok': False}, 405)
    editor = auth.can_work(user)
    if path == '/api/pages/upload':  # own design (.zip, e.g. made with Claude Code): no Claude build
        if not editor:
            return jresp({'ok': False, 'error': 'View only: ask an admin for Media buyer access'}, 403)
        try:
            files, skipped = upload.read_zip(env.get('nutra.body') or b'')
        except ValueError as e:
            return jresp({'ok': False, 'error': str(e)}, 400)
        url = str(p.get('url') or '').strip()
        buy = [str(x).strip()[:600] for x in str(p.get('buy') or '').split('\n') if upload.BUY_OK.match(str(x).strip()[:600])][:12]
        inp = {'url': url[:1000] if re.match(r'^https?://\S+$', url) else '', 'name': str(p.get('name') or '').strip()[:80],
               'network': str(p.get('network') or '').strip()[:30], 'buy_links': buy}
        try:
            aud = json.loads(str(p.get('audience') or '{}'))
        except ValueError:
            aud = {}
        a = pages.clean_audience(aud) if isinstance(aud, dict) else None
        if a:
            inp['audience'] = a
        made = pages.create_upload(inp, user, files, upload.meta(files, skipped, user['email']))
        activity.log(user, f"Uploaded a page design: {inp.get('name') or made.get('slug')}", 'page')
        return jresp({'ok': True, 'page': pages.public(made)})
    if path == '/api/pages':
        if not editor:
            return jresp({'ok': False, 'error': 'View only: ask an admin for Media buyer access'}, 403)
        if not agent.configured():
            return jresp({'ok': False, 'error': 'ANTHROPIC_API_KEY is not set in Vercel yet.'}, 400)
        url = str(p.get('url') or '').strip()
        if not re.match(r'^https?://[^\s]+$', url):
            return jresp({'ok': False, 'error': 'Paste the product link (starting with https://).'}, 400)
        lst = lambda k: [str(x).strip()[:1000] for x in (p.get(k) or []) if re.match(r'^https?://', str(x).strip())][:12]
        inp = {'url': url[:1000], 'kind': 'info' if p.get('kind') == 'info' else 'advertorial', 'name': str(p.get('name') or '').strip()[:80],
               'network': str(p.get('network') or '').strip()[:30], 'buy_links': lst('buy_links'), 'images': lst('images'),
               'notes': str(p.get('notes') or '').strip()[:3000], 'audience': pages.clean_audience(p.get('audience'))}
        sc_id = str(p.get('scout_id') or '')
        if re.fullmatch(r'sc_[A-Za-z0-9]{8,20}', sc_id):
            inp['scout_id'] = sc_id
        made = pages.create(inp, user, base_url(env))
        activity.log(user, f"Started building a page: {inp.get('name') or inp['url'][:80]}", 'page')
        pl = str(p.get('plan_id') or '')
        prow = plan.get(pl) if re.fullmatch(r'pl_[a-f0-9]{12}', pl) else None
        if prow and (auth.is_admin(user) or plan.owns(user, prow)):
            plan.link_page(pl, made['id'])
        if inp.get('scout_id'):
            scout.setup()
            db.q('update scouts set page_id = %s, updated_at = now() where id = %s', (made['id'], inp['scout_id']))
        return jresp({'ok': True, 'page': pages.public(made)})
    m = re.fullmatch(r'/api/pages/(pg_[A-Za-z0-9]{8,20})(?:/(status|changes|publish|delete|retry|stop|reopen|redo_images|dismiss|abtest|heroes|domain|domain_check|domain_connect|domain_ideas|buy_link|audience|offer|assign|network|pixel|hidden|heat|files))?', path)
    if not m:
        return jresp({'ok': False}, 404)
    row = pages.get(m.group(1))
    if not row:
        return jresp({'ok': False, 'error': 'Page not found'}, 404)
    act = m.group(2) or 'status'
    if act == 'status':
        return jresp({'ok': True, 'page': pages.public(heroes.check(abtest.check_building(pages.check(row))))})
    if act == 'heat':  # read-only: everyone on the team may look
        try:
            days = int(p.get('days') or 30)
        except (TypeError, ValueError):
            days = 30
        return jresp({'ok': True, 'heat': heat.data(row['id'], str(p.get('device') or 'm'), str(p.get('v') or 'all'), days)})
    if not editor:
        return jresp({'ok': False, 'error': 'View only'}, 403)
    pname = row.get('name') or row.get('slug') or row['id']
    if act in ('delete', 'assign') and not auth.is_admin(user):
        return jresp({'ok': False, 'error': 'Only an admin can ' + ('delete pages.' if act == 'delete' else 'assign pages.')}, 403)
    if not pages.owns(user, row):
        return jresp({'ok': False, 'error': f"This page belongs to {row.get('assigned_to') or 'an admin'}. Ask an admin to assign it to you."}, 403)
    if act == 'assign':
        to = str(p.get('email') or '').strip().lower()
        mem = auth.find(to)
        if not mem or auth.role_of(mem) not in ('owner', 'admin', 'buyer'):
            return jresp({'ok': False, 'error': 'Pick a team member with Admin or Media buyer access.'}, 400)
        db.q('update pages set assigned_to = %s, updated_at = now() where id = %s', (to, row['id']))
        activity.log(user, f"Assigned page {pname} to {mem.get('name') or to}", 'page')
        return jresp({'ok': True, 'page': pages.public(pages.get(row['id']))})
    if act in LOGGED_PAGE_ACTS and act != 'publish':
        activity.log(user, f"{LOGGED_PAGE_ACTS[act](p)} · {pname}", 'page')
    if row.get('kind') == 'upload' and act in ('changes', 'retry', 'redo_images', 'abtest', 'heroes', 'hidden', 'reopen', 'stop'):
        return jresp({'ok': False, 'error': 'This page is your own uploaded design: change it and upload a new version in the "Your design" step.'}, 400)
    if act == 'files':  # replace the uploaded design
        if row.get('kind') != 'upload':
            return jresp({'ok': False, 'error': 'Only pages made from an uploaded design take a new file.'}, 400)
        try:
            files, skipped = upload.read_zip(env.get('nutra.body') or b'')
        except ValueError as e:
            return jresp({'ok': False, 'error': str(e)}, 400)
        activity.log(user, f"Uploaded a new design · {pname}", 'page')
        return jresp({'ok': True, 'page': pages.public(pages.replace_upload(row, files, upload.meta(files, skipped, user['email'])))})
    if act == 'reopen':
        pages.reopen(row)
        return jresp({'ok': True, 'page': pages.public(pages.get(row['id']))})
    if act == 'dismiss':
        i = p.get('index')
        notes = list(row.get('notes') or [])
        if isinstance(i, int) and 0 <= i < len(notes):
            notes.pop(i)
            db.q('update pages set notes = %s where id = %s', (db.J(notes), row['id']))
        return jresp({'ok': True, 'page': pages.public(pages.get(row['id']))})
    if act in ('redo_images', 'changes') and heroes.busy(row) and row['status'] != 'building':
        return jresp({'ok': False, 'error': 'Claude is busy on this page (hero photos or version B). Wait until it is done.'}, 409)
    if act == 'redo_images':
        if row['status'] == 'building':
            return jresp({'ok': False, 'error': 'Claude is still working on this page.'}, 409)
        if not images.configured():
            return jresp({'ok': False, 'error': 'Add OPENAI_API_KEY in Vercel first.'}, 400)
        msg = ('Make the hero photo now (hero.image), following the INFO rules for it: one landscape photo of a person of the audience '
               'using the product, refs = [product.pack_image], plus hero.alt and hero.caption. Keep every other field exactly as it is.'
               if row.get('kind') == 'info' else
               'Make new AI images for every illustrative image (hero, section figures, expectations, closing and the three More from cards), using the product photo as a reference where the product appears. Keep all the text and prices exactly as they are.')
        aud = pages.audience_text(row.get('input') or {})
        if aud:
            msg += ' ' + aud
        return jresp({'ok': True, 'page': pages.public(pages.request_changes(row, msg, user, base_url(env), keep_notes=True))})
    if act == 'changes':
        text = str(p.get('text') or '').strip()
        if len(text) < 3:
            return jresp({'ok': False, 'error': 'Write what should change.'}, 400)
        if row['status'] == 'building':
            return jresp({'ok': False, 'error': 'Claude is still working on this page. Wait until it is ready.'}, 409)
        if not row.get('content'):
            return jresp({'ok': False, 'error': 'This page has no content yet. Use Try again instead.'}, 409)
        return jresp({'ok': True, 'page': pages.public(pages.request_changes(row, text, user, base_url(env)))})
    if act == 'domain':
        r = pages.set_domain(row, p.get('domain'))
        if not r.get('ok'):
            return jresp(r, 400)
        return jresp({'ok': True, 'page': pages.public(pages.get(row['id']))})
    if act == 'hidden':
        ok_ids = {s_['id'] for s_ in infoad.sections(row.get('content') or {})} if row.get('kind') == 'info' else set()
        hid = [x for x in (p.get('hidden') or []) if isinstance(x, str) and x in ok_ids] if isinstance(p.get('hidden'), list) else []
        db.q('update pages set hidden = %s, updated_at = now() where id = %s', (db.J(hid), row['id']))
        return jresp({'ok': True, 'page': pages.public(pages.get(row['id']))})
    if act == 'domain_check':
        r = pages.check_domain(row)
        if row.get('domain') and not r.get('connected'):
            r['vercel'] = vs = vercel.status(row['domain'])
            if vs.get('added'):  # fix it ourselves: DNS zone + SSL certificate, step by step (see vercel.cert_step)
                root = vs.get('root') or vercel.root_of(row['domain'])
                k = f"_system/vercel_fix/{root}"
                try:
                    old_st = db.kv_data(k) or {}
                    new_st = vercel.cert_step(root, old_st, time.time())
                    if new_st != old_st:
                        db.kv_set(k, new_st)
                    vs['cert'] = new_st.get('phase') or ''
                except Exception:
                    vs['cert'] = ''
        return jresp(r)
    if act == 'domain_connect':
        if not row.get('domain'):
            return jresp({'ok': False, 'error': 'Save the domain first.'}, 400)
        r = vercel.connect(row['domain'])
        if r.get('ok'):  # start the SSL certificate right away; Check connection finishes it
            root = vercel.root_of(row['domain'])
            k = f"_system/vercel_fix/{root}"
            old_st = db.kv_data(k) or {}
            try:
                new_st = vercel.cert_step(root, old_st, time.time())
                if new_st != old_st:
                    db.kv_set(k, new_st)
            except Exception:
                pass
        return jresp(r, 200 if r.get('ok') else 400)
    if act == 'offer':
        accounts.setup()
        r = accounts.create_offer(row, p.get('acct'), user, p.get('ids'))
        if not r.get('ok'):
            return jresp(r, 400)
        return jresp({'ok': True, 'key': r['key'], 'page': pages.public(pages.get(row['id']))})
    if act == 'pixel':
        px = re.sub(r'\D', '', str(p.get('pixel_id') or ''))
        if px and not 6 <= len(px) <= 20:
            return jresp({'ok': False, 'error': 'A Pixel ID is a number of about 15-16 digits (Events Manager → your pixel → Settings).'}, 400)
        db.q('update pages set pixel_id = %s, updated_at = now() where id = %s', (px or None, row['id']))
        return jresp({'ok': True, 'page': pages.public(pages.get(row['id']))})
    if act == 'network':
        net = str(p.get('network') or '').strip().lower()
        if not re.fullmatch(r'[a-z0-9]{2,20}', net):
            return jresp({'ok': False, 'error': 'Pick a network'}, 400)
        db.q("update pages set input = jsonb_set(coalesce(input,'{}'::jsonb), '{network}', to_jsonb(%s::text)), updated_at = now() where id = %s", (net, row['id']))
        if row.get('offer_key'):
            db.q('update offers set network = %s where key = %s', (net, row['offer_key']))
        return jresp({'ok': True, 'page': pages.public(pages.get(row['id']))})
    if act == 'audience':
        r = pages.set_audience(row, p.get('audience'))
        if not r.get('ok'):
            return jresp(r, 400)
        return jresp({'ok': True, 'page': pages.public(pages.get(row['id']))})
    if act == 'buy_link':
        r = pages.set_buy_link(row, p.get('url'))
        if not r.get('ok'):
            return jresp(r, 400)
        return jresp({'ok': True, 'changed': r['changed'], 'page': pages.public(pages.get(row['id']))})
    if act == 'domain_ideas':
        if str(p.get('op') or '') != 'make':
            return jresp({'ok': True, **(domainideas.cached(row) or {'ideas': None})})
        try:
            return jresp(domainideas.make(row, user['email']))
        except Exception as e:
            return jresp({'ok': False, 'error': 'Could not get ideas: ' + str(e)[:200]}, 502)
    if act == 'heroes':
        op = str(p.get('op') or '')
        if op == 'make':
            if not row.get('content') or row['status'] == 'building':
                return jresp({'ok': False, 'error': 'The page must be ready first.'}, 409)
            if heroes.busy(row):
                return jresp({'ok': False, 'error': 'Claude is already working on this page. Wait until it is done.'}, 409)
            if not images.configured():
                return jresp({'ok': False, 'error': 'Add OPENAI_API_KEY in Vercel first.'}, 400)
            tok = secrets.token_urlsafe(24)
            eng = str(p.get('engine') or 'openai')
            if eng in ('higgsfield', 'mix') and not images.hf_configured():
                return jresp({'ok': False, 'error': 'Add HF_API_KEY_ID and HF_API_KEY_SECRET in Vercel to use Higgsfield.'}, 400)
            r = heroes.request(row, p.get('count'), user, base_url(env), tok, pages.token_hash(tok),
                               pages.audience_text(row.get('input') or {}), pages.system_prompt, eng,
                               str(p.get('brief') or ''), str(p.get('like') or ''))
        elif op == 'use':
            r = heroes.use(row, str(p.get('id') or ''))
        elif op == 'test':
            r = heroes.test(row, [str(x) for x in (p.get('ids') or [])])
        elif op == 'remove':
            r = heroes.remove(row, str(p.get('id') or ''))
        else:
            return jresp({'ok': False, 'error': 'Unknown action'}, 400)
        if not r.get('ok'):
            return jresp(r, 400)
        return jresp({'ok': True, 'page': pages.public(pages.get(row['id']))})
    if act == 'abtest':
        op = str(p.get('op') or '')
        if op == 'make':
            if row['status'] != 'ready' or not row.get('content'):
                return jresp({'ok': False, 'error': 'The page must be ready before you can test a version B.'}, 409)
            if (row.get('test') or {}).get('state') in ('building', 'running'):
                return jresp({'ok': False, 'error': 'A test is already in progress on this page.'}, 409)
            if (row.get('hero_job') or {}).get('state') == 'building':
                return jresp({'ok': False, 'error': 'Claude is making hero photos for this page. Wait until they are done.'}, 409)
            if not agent.configured():
                return jresp({'ok': False, 'error': 'ANTHROPIC_API_KEY is not set in Vercel yet.'}, 400)
            tok = secrets.token_urlsafe(24)
            r = abtest.request_variant(row, str(p.get('focus') or ''), p.get('note'), user, base_url(env), tok, pages.token_hash(tok), bool(p.get('photo')), p.get('photo_note'))
        elif op == 'start':
            r = abtest.start(row, p.get('auto', True))
        elif op == 'auto':
            r = abtest.set_auto(row, p.get('auto'))
        elif op == 'pick':
            r = abtest.pick(row, str(p.get('winner') or ''))
        elif op == 'discard':
            r = abtest.discard(row)
        else:
            return jresp({'ok': False, 'error': 'Unknown action'}, 400)
        if not r.get('ok'):
            return jresp(r, 400)
        return jresp({'ok': True, 'page': pages.public(pages.get(row['id']))})
    if act == 'retry':
        if row['status'] == 'building':
            return jresp({'ok': False, 'error': 'Already building.'}, 409)
        db.q('delete from pages where id = %s', (row['id'],))
        return jresp({'ok': True, 'page': pages.public(pages.create(row['input'] or {}, user, base_url(env)))})
    if act == 'stop':
        if row.get('session_id'):
            agent.stop(row['session_id'])
        pages.fail(row, 'Stopped by ' + user['email'])
        return jresp({'ok': True, 'page': pages.public(pages.get(row['id']))})
    if act == 'publish' and p.get('published'):
        # Go-live checklist (Vlad, Dec 2026): nothing goes live without full tracking.
        pub, net = pages.public(row), (row.get('input') or {}).get('network')
        seen = bool(net) and bool(db.q1("select 1 as x from events where network = %s and received_at > now() - interval '120 days' limit 1", (net,)))
        miss = [t for ok, t in ((row.get('offer_key'), 'the Facebook ad account (Ad account step)'), (row.get('pixel_id'), 'the Facebook Pixel (Ad account step)'), (net and net != 'other', 'the affiliate network (Buy link step)'),
                                (pub.get('buy_url'), 'your affiliate link (Buy link step)'), (seen or p.get('postback_ok'), 'the network postback (Settings → Affiliate networks)'),
                                (row.get('kind') != 'info' or pub.get('hero_image') or 'hero' in (row.get('hidden') or []), 'a top photo (Hero photo step)'),
                                (row.get('kind') != 'upload' or row.get('domain'), 'your own domain (Domain step): uploaded designs only run on their own domain')) if not ok]
        if miss:
            return jresp({'ok': False, 'error': 'Before going live, add ' + ', '.join(miss) + '.'}, 400)
    if act == 'publish':
        activity.log(user, f"{LOGGED_PAGE_ACTS['publish'](p)} · {pname}", 'page')
        db.q('update pages set published = %s, updated_at = now() where id = %s', (bool(p.get('published')), row['id']))
        return jresp({'ok': True, 'page': pages.public(pages.get(row['id']))})
    if act == 'delete':
        if row['status'] == 'building' and row.get('session_id'):
            agent.stop(row['session_id'])
        db.q('delete from pages where id = %s', (row['id'],))
        if row.get('kind') == 'upload':
            upload.delete(row['id'])
        return jresp({'ok': True})
    return jresp({'ok': False}, 404)


def api_scout_agent(env, path, method, body):
    m = re.fullmatch(r'/api/agent/(sc_[A-Za-z0-9]{8,20})/(progress|gethookd|result|fail)', path)
    if not m:
        return jresp({'ok': False}, 404)
    row = scout.agent_row(m.group(1), env.get('HTTP_AUTHORIZATION'))
    if not row:
        return jresp({'ok': False, 'error': 'bad scout or token'}, 401)
    if method != 'POST':
        return jresp({'ok': False}, 405)
    try:
        data = json.loads(body or b'{}')
    except ValueError:
        return jresp({'ok': False, 'error': 'body must be JSON'}, 400)
    act = m.group(2)
    if act == 'progress':
        ok = scout.set_phase(row, str(data.get('phase') or ''), str(data.get('note') or ''))
        return jresp({'ok': ok} if ok else {'ok': False, 'error': 'phase must be offer, market, demand or scoring'}, 200 if ok else 400)
    if act == 'gethookd':
        return jresp(scout.gethookd(row, data))
    if act == 'result':
        return jresp(scout.deliver(row, data))
    scout.fail(row, str(data.get('reason') or 'Claude could not finish.')[:500])
    return jresp({'ok': True})


def api_plan(env, path, method, p, user):
    if not user or user['role'] == 'agent':
        return jresp({'ok': False, 'error': 'signed out'}, 401)
    admin = auth.is_admin(user)
    if method == 'GET':
        team = [{'email': m['email'].lower(), 'name': m.get('name') or m['email'], 'role': auth.role_of(m)} for m in auth.members() if m.get('email')]
        sh = plan.share() if admin else {}
        return jresp({'ok': True, 'items': plan.list_items(), 'team': [t for t in team if t['role'] in ('owner', 'admin', 'buyer')],
                      'networks': {r['path'].split('/', 1)[1]: (r['data'] or {}).get('name') or r['path'].split('/', 1)[1] for r in db.kv_list('networks') if isinstance(r.get('data'), dict)},
                      'share': {k: sh.get(k) for k in ('token', 'on', 'money', 'who')} if admin else None})
    if method != 'POST' or not same_origin(env):
        return jresp({'ok': False}, 405)
    if not auth.can_work(user):
        return jresp({'ok': False, 'error': 'View only: ask an admin for Media buyer access'}, 403)
    op = p.get('op')
    if op == 'create':
        r = plan.create(p, user, admin)
        if r.get('ok') and not r.get('existed'):
            activity.log(user, f"Added {str(p.get('name') or '')[:60]} to the test plan", 'plan')
        return jresp(r, 200 if r.get('ok') else 400)
    if op == 'share':
        if not admin:
            return jresp({'ok': False, 'error': 'Only an admin can share the plan.'}, 403)
        s = plan.set_share(p)
        activity.log(user, 'Changed the partner link of the test plan', 'plan')
        return jresp({'ok': True, 'share': s})
    row = plan.get(str(p.get('id') or ''))
    if not row:
        return jresp({'ok': False, 'error': 'Not found'}, 404)
    if op == 'delete':
        if not admin:
            return jresp({'ok': False, 'error': 'Only an admin can delete from the plan.'}, 403)
        db.q('delete from plan_items where id = %s', (row['id'],))
        activity.log(user, f"Removed {row['name']} from the test plan", 'plan')
        return jresp({'ok': True})
    if op == 'update':
        if not admin and not plan.owns(user, row):
            who = row.get('assigned_to') or row.get('created_by') or 'someone else'
            return jresp({'ok': False, 'error': f'This offer belongs to {who}. Ask an admin to change it.'}, 403)
        fields = p.get('fields') or {}
        if not isinstance(fields, dict):
            return jresp({'ok': False, 'error': 'Bad request'}, 400)
        r = plan.update(row, fields, admin)
        if r.get('ok') and (p.get('fields') or {}).get('status') and p['fields']['status'] != row['status']:
            activity.log(user, f"Moved {row['name']} to {plan.LABEL.get(p['fields']['status'], '')} in the test plan", 'plan')
        return jresp(r, 200 if r.get('ok') else 400)
    return jresp({'ok': False}, 404)


def api_networks(env, path, method, p, user):
    """Networks tab: everyone signed in sees it; only owner/admin change it."""
    if not user or user['role'] == 'agent':
        return jresp({'ok': False, 'error': 'signed out'}, 401)
    admin = auth.is_admin(user)
    if method == 'GET':
        return jresp({'ok': True, 'items': netapps.list_all(), 'can_edit': admin,
                      'statuses': [{'key': k, 'label': v[0], 'group': v[1]} for k, v in netapps.STATUS.items()]})
    if method != 'POST' or not same_origin(env):
        return jresp({'ok': False}, 405)
    if not admin:
        return jresp({'ok': False, 'error': 'Only an admin can change the networks list.'}, 403)
    op = p.get('op')
    if op == 'create':
        r = netapps.create(p.get('fields') or {}, user) if isinstance(p.get('fields') or {}, dict) else {'ok': False, 'error': 'Bad request'}
        if r.get('ok'):
            activity.log(user, f"Added {str((p.get('fields') or {}).get('name') or '')[:60]} to Networks", 'networks')
        return jresp(r, 200 if r.get('ok') else 400)
    row = netapps.get(p.get('id'))
    if not row:
        return jresp({'ok': False, 'error': 'Not found'}, 404)
    if op == 'delete':
        db.q('delete from net_apps where id = %s', (row['id'],))
        activity.log(user, f"Removed {row['name']} from Networks", 'networks')
        return jresp({'ok': True})
    if op == 'update':
        fields = p.get('fields') or {}
        if not isinstance(fields, dict):
            return jresp({'ok': False, 'error': 'Bad request'}, 400)
        r = netapps.update(row, fields)
        if r.get('ok') and fields.get('status') and fields['status'] != row['status']:
            activity.log(user, f"{row['name']}: {netapps.STATUS.get(fields['status'], ('',))[0]} (Networks)", 'networks')
        return jresp(r, 200 if r.get('ok') else 400)
    return jresp({'ok': False}, 404)


def api_scouts(env, path, method, p, user):
    if not user or user['role'] == 'agent':
        return jresp({'ok': False, 'error': 'signed out'}, 401)
    if path == '/api/scouts' and method == 'GET':
        rows = [scout.check(r) if r['status'] == 'scoring' else r for r in scout.list_all()]
        return jresp({'ok': True, 'scouts': [scout.public(r) for r in rows],
                      'ready': {'claude': agent.configured(), 'gethookd': scout.gethookd_configured()}})
    m = re.fullmatch(r'/api/scouts/(sc_[A-Za-z0-9]{8,20})', path)
    if m and method == 'GET':
        row = scout.get(m.group(1))
        if not row:
            return jresp({'ok': False, 'error': 'Not found'}, 404)
        return jresp({'ok': True, 'scout': scout.public(scout.check(row), full=True)})
    if method != 'POST' or not same_origin(env):
        return jresp({'ok': False}, 405)
    if not auth.can_work(user):
        return jresp({'ok': False, 'error': 'View only: ask an admin for Media buyer access'}, 403)
    if path == '/api/scouts':
        if not agent.configured():
            return jresp({'ok': False, 'error': 'ANTHROPIC_API_KEY is not set in Vercel yet.'}, 400)
        url = str(p.get('url') or '').strip()
        if not re.match(r'^https?://[^\s]+$', url):
            return jresp({'ok': False, 'error': 'Paste the offer link (starting with https://).'}, 400)
        inp = {'url': url[:1500], 'network': str(p.get('network') or '').strip()[:30], 'payout': str(p.get('payout') or '').strip()[:60],
               'notes': str(p.get('notes') or '').strip()[:1500]}
        return jresp({'ok': True, 'scout': scout.public(scout.create(inp, user, base_url(env)))})
    m = re.fullmatch(r'/api/scouts/(sc_[A-Za-z0-9]{8,20})/(recheck|archive|restore|stop|retry|delete)', path)
    if not m:
        return jresp({'ok': False}, 404)
    row = scout.get(m.group(1))
    if not row:
        return jresp({'ok': False, 'error': 'Not found'}, 404)
    act = m.group(2)
    if act in ('archive', 'restore', 'delete') and not auth.is_admin(user):
        return jresp({'ok': False, 'error': 'Only an admin can archive or delete offer checks.'}, 403)
    if act in ('archive', 'restore', 'delete'):
        verb = {'archive': 'Archived', 'restore': 'Restored', 'delete': 'Deleted'}[act]
        activity.log(user, f"{verb} offer check {row.get('name') or (row.get('input') or {}).get('url', '')[:60]}", 'scout')
    if act == 'recheck':
        if row['status'] == 'scoring':
            return jresp({'ok': False, 'error': 'Claude is still scoring this offer.'}, 409)
        ans = {k: str(p.get(k) or '').strip()[:400] for k in ('payout', 'refund', 'notes')}
        if not any(ans.values()):
            return jresp({'ok': False, 'error': 'Type at least one answer from your affiliate manager.'}, 400)
        return jresp({'ok': True, 'scout': scout.public(scout.recheck(row, ans, user, base_url(env)), full=True)})
    if act in ('archive', 'restore'):
        db.q('update scouts set archived = %s, updated_at = now() where id = %s', (act == 'archive', row['id']))
    elif act == 'stop':
        scout.stop(row)
    elif act == 'retry':
        made = scout.create(row.get('input') or {}, user, base_url(env))
        if row['status'] == 'failed':
            db.q('delete from scouts where id = %s', (row['id'],))
        return jresp({'ok': True, 'scout': scout.public(made)})
    elif act == 'delete':
        db.q('delete from scouts where id = %s', (row['id'],))
        return jresp({'ok': True})
    return jresp({'ok': True, 'scout': scout.public(scout.get(row['id']), full=True)})


def api_agent(env, path, method, body):
    if path.startswith('/api/agent/sc_'):
        return api_scout_agent(env, path, method, body)
    m = re.fullmatch(r'/api/agent/(pg_[A-Za-z0-9]{8,20})/(progress|image|content|fail|note|variant|hero_option)', path)
    if not m:
        return jresp({'ok': False}, 404)
    row = pages.agent_row(m.group(1), env.get('HTTP_AUTHORIZATION'))
    if not row:
        return jresp({'ok': False, 'error': 'bad page or token'}, 401)
    act = m.group(2)
    if act == 'content' and method == 'GET':
        return jresp({'ok': True, 'content': row.get('content'), 'slug': row['slug']})
    if method != 'POST':
        return jresp({'ok': False}, 405)
    try:
        data = json.loads(body or b'{}')
    except ValueError:
        return jresp({'ok': False, 'error': 'body must be JSON'}, 400)
    if act == 'progress':
        ok = pages.set_phase(row, str(data.get('phase') or ''), str(data.get('note') or ''))
        return jresp({'ok': ok} if ok else {'ok': False, 'error': 'phase must be research, writing, images, building or checking'}, 200 if ok else 400)
    if act == 'image':
        try:
            eng = 'higgsfield' if str(data.get('engine') or '') == 'higgsfield' else 'openai'
            uid = images.generate(str(data.get('prompt') or '')[:6000], str(data.get('shape') or 'landscape'),
                                  [str(x) for x in (data.get('refs') or [])][:4], 'claude:' + row['id'], eng,
                                  str(data.get('product_where') or 'on the table, within reach'))
        except Exception as e:
            pages.log(row['id'], 'Image failed: ' + str(e)[:150])
            pages.image_problem(row['id'], e)
            heroes.tally(row, 'misses')
            return jresp({'ok': False, 'error': str(e)[:300] + ' (the team has been told; use uploaded or vendor photos and carry on)'}, 200)
        pages.log(row['id'], f'Image made with {images.LAST_MODEL}')
        heroes.tally(row, 'shot')
        ext = {'image/jpeg': 'jpg', 'image/webp': 'webp'}.get((db.q1('select mime from uploads where id = %s', (uid,)) or {}).get('mime'), 'png')
        return jresp({'ok': True, 'url': f"{base_url(env)}/u/{uid}.{ext}", 'model': images.LAST_MODEL})
    if act == 'hero_option':
        return jresp(heroes.add_option(row, data, base_url(env)))
    if act == 'content':
        if (row.get('hero_job') or {}).get('state') == 'building' and row['status'] != 'building':
            return jresp({'ok': False, 'problems': ['this is a HEROES request: POST each photo to /api/agent/<page>/hero_option, not /content']})
        if (row.get('test') or {}).get('state') == 'building' and row['status'] != 'building':
            return jresp({'ok': False, 'problems': ['this is a VARIANT request: POST version B to /api/agent/<page>/variant, not /content']})
        return jresp(pages.deliver(row, data, base_url(env)))
    if act == 'variant':
        return jresp(abtest.deliver_variant(row, data, infoad.validate if row.get('kind') == 'info' else pages.validate))
    if act == 'note':
        pages.note(row['id'], str(data.get('text') or ''), str(data.get('kind') or 'warning'), str(data.get('fix') or ''),
                   cat=str(data.get('cat') or ''), question=str(data.get('question') or ''))
        return jresp({'ok': True})
    if act == 'fail':
        pages.fail(row, pages.plain(str(data.get('reason') or 'Claude could not finish.')))
        return jresp({'ok': True})


def serve_page(slug, user, env=None, p=None, custom=False):
    pages.setup()
    row = db.q1('select id, slug, kind, content, published, delivered_at, test, pixel_id, hidden from pages where slug = %s', (slug,))
    if not row or not row.get('content'):
        return Resp(404, 'Not found', 'text/plain')
    if not row['published'] and (not user or custom):
        if custom:  # the domain works; the page just isn't live yet (team kept reading "Not found" as a broken domain)
            return Resp(404, '<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1"><title>Not live yet</title>'
                        '<body style="font-family:system-ui,sans-serif;max-width:520px;margin:15vh auto;padding:0 20px;color:#333">'
                        '<h1 style="font-size:22px">This page is not live yet</h1><p>The domain is connected and working. '
                        'The page shows here once it is published (NUTRA dashboard → the page → Go live → Publish).</p></body>', 'text/html; charset=utf-8')
        return Resp(404, 'Not found', 'text/plain')
    if row.get('kind') == 'upload':
        return serve_upload(pages.get(row['id']), '', user, custom)
    t = row.get('test') or {}
    cname = f"ab_{t.get('id')}" if t.get('id') else ''
    cookie = SimpleCookie((env or {}).get('HTTP_COOKIE', '')).get(cname) if cname else None
    forced = str((p or {}).get('v') or '') if user else ''
    content, code, set_v = abtest.choose(row, cookie.value if cookie else None, forced)
    testing = t.get('state') == 'running'
    hdrs = [('Cache-Control', 'no-store' if (not row['published'] or testing or forced) else 'public, max-age=60')]
    if set_v:
        hdrs.append(('Set-Cookie', f'{cname}={set_v}; Path={"/" if custom else "/p/" + row["slug"]}; Max-Age=7776000; SameSite=Lax' + ('; Secure' if SECURE else '')))
    if row.get('kind') == 'info':
        d = (row.get('delivered_at') or pages.now()).date()
        html_ = infoad.render(content, row['id'], preview=not row['published'], date=d, hidden=row.get('hidden'))
    else:
        html_ = advertorial.render(content, row['id'], preview=not row['published'])
    if row['published'] and not user:  # the team's own visits don't go to Facebook or the heatmap
        html_ = pages.with_pixel(html_, row.get('pixel_id'))
        html_ = heat.with_heat(html_, row['id'])
    if code and not user:
        html_ = html_.replace('</body>', abtest.AB_JS.replace('__CODE__', json.dumps(code)).replace('__PAGE__', json.dumps(row['id'])) + '</body>', 1)
    return Resp(200, html_, headers=hdrs)


SANDBOX = "sandbox allow-scripts allow-forms allow-popups allow-popups-to-escape-sandbox allow-modals"


def serve_upload(row, sub, user, custom, slash=True):
    """An uploaded design (lib/upload.py). Live only on its own domain; on the dashboard a sandboxed preview, so its
    JavaScript can never act as the signed-in team member."""
    if not row:
        return Resp(404, 'Not found', 'text/plain')
    if not custom and not slash:  # /p/<slug> -> /p/<slug>/ so the design's relative links (css/app.css) work
        return Resp(302, b'', 'text/plain', [('Location', f"/p/{row['slug']}/")])
    f = upload.get_file(row['id'], sub)
    if not f:
        return Resp(404, 'Not found', 'text/plain')
    mime, data = f['mime'], bytes(f['data'])
    html_file = mime.startswith(('text/html', 'image/svg', 'application/xml'))
    # Unpublished: the page itself only for the team. Its CSS/images/JS load without the sign-in cookie (a sandboxed
    # preview has no origin, so the browser sends no cookie), so those are served to anyone who knows the exact path.
    if not row['published'] and (custom or (not user and html_file)):
        return Resp(404, 'Not found', 'text/plain')
    live = custom and row['published'] and not user
    if mime.startswith('text/html'):
        pub = pages.public(row)
        data = upload.render(row, data, live, pub.get('buy_url') or '',
                             pixel=(lambda h: pages.with_pixel(h, row.get('pixel_id'))) if live else None,
                             heat_fn=(lambda h: heat.with_heat(h, row['id'])) if live else None,
                             preview_base='' if custom else f"/p/{row['slug']}/")
        cache = 'public, max-age=60, s-maxage=60' if live else 'no-store'
    else:
        if mime.startswith('text/javascript'):
            data = upload.render_js(data, pages.public(row).get('buy_url') or '')
        cache = 'public, max-age=300, s-maxage=600' if custom and row['published'] else 'no-store'
    hdrs = [('Cache-Control', cache)]
    if not custom:
        hdrs += [('Content-Security-Policy', SANDBOX), ('X-Robots-Tag', 'noindex')]
        if not mime.startswith('text/html'):
            hdrs.append(('Access-Control-Allow-Origin', '*'))  # module scripts/fonts loaded by the sandboxed preview
    return Resp(200, data, mime, hdrs)


def page_view(env, body):
    src = env.get('HTTP_ORIGIN') or env.get('HTTP_REFERER') or ''
    if urllib.parse.urlparse(src).netloc != env.get('HTTP_HOST'):
        return Resp(204, b'', 'text/plain')
    try:
        d = json.loads(body[:2000] or b'{}')
        row = pages.get(str(d.get('page') or ''))
        t = (row or {}).get('test') or {}
        code = str(d.get('v') or '')
        if row and row['published'] and t.get('state') == 'running' and code[:4] == t.get('id'):
            abtest.count_view(row['id'], code)
    except Exception:
        pass
    return Resp(204, b'', 'text/plain')


def heat_beacon(env, body):
    src = env.get('HTTP_ORIGIN') or env.get('HTTP_REFERER') or ''
    if urllib.parse.urlparse(src).netloc != env.get('HTTP_HOST'):
        return Resp(204, b'', 'text/plain')
    try:
        d = json.loads(body[:20000] or b'{}')
        row = pages.get(str(d.get('page') or ''))
        if row and row['published'] and isinstance(d, dict):
            heat.record(d, row)
    except Exception:
        pass
    return Resp(204, b'', 'text/plain')


def page_click(env, body):
    src = env.get('HTTP_ORIGIN') or env.get('HTTP_REFERER') or ''
    if urllib.parse.urlparse(src).netloc != env.get('HTTP_HOST'):
        return Resp(204, b'', 'text/plain')
    try:
        d = json.loads(body[:4000] or b'{}')
        row = pages.get(str(d.get('page') or ''))
        if row and row['published']:
            i = row['input'] or {}
            prod = re.search(r'/b/\d+/(\d{1,12})/', str(d.get('href') or ''))
            c = lambda k: (str(d.get(k) or '').strip()[:200] or None)
            var = c('variant') if abtest.CODE_RE.match(c('variant') or '') else None
            db.q("""insert into events (network, event, product_id, product_key, offer, pack, utm_source, utm_campaign, utm_content, fbclid, raw, variant)
                    values (%s,'click',%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                 (i.get('network') or 'jvzoo', prod.group(1) if prod else None, i.get('offer_key') or None, row.get('name') or row['slug'],
                  f"Bundle {c('bundle')}" if c('bundle') else None, c('utm_source'), c('utm_campaign'), c('utm_content'), c('fbclid'),
                  db.J({'page': row['slug']}), var))
    except Exception:
        pass
    return Resp(204, b'', 'text/plain')


# ── /api/db: the Settings tab's documents ──
AGENT_READ = ('tests/', 'offers/', 'notes/', 'rules/', 'networks/', 'config/')
AGENT_WRITE = ('tests/', 'offers/')


def visible(path, role):
    if path.startswith('_system/'):
        return False
    if role == 'agent':
        return path.startswith(AGENT_READ)
    if path.startswith('private/') and role not in ('owner', 'admin'):
        return False
    return True


def public_doc(path, data):
    if path.startswith('team/'):
        data = {k: v for k, v in data.items() if k != 'pwHash'}
        data['hasPassword'] = bool((db.kv_data(path) or {}).get('pwHash')) if 'hasPassword' not in data else data['hasPassword']
    return data


def api_db(user, p):
    op, path = p.get('op'), p.get('path')
    if op == 'all':
        docs = []
        for r in db.kv_all():
            if not visible(r['path'], user['role']) or not isinstance(r['data'], dict):
                continue  # list-shaped docs (e.g. updates/custom) are served by their own endpoints
            d = dict(r['data'])
            if r['path'].startswith('team/'):
                d['hasPassword'] = bool(d.pop('pwHash', None))
                d['isOwner'] = str(d.get('email') or '').lower() == auth.owner_email()
                if not auth.is_admin(user) or d['hasPassword']:
                    d.pop('inviteToken', None)
            docs.append({'path': r['path'], 'data': d, 'version': r['version']})
        return jresp({'ok': True, 'docs': docs})
    if user['role'] == 'agent':
        if not (isinstance(path, str) and path.startswith(AGENT_WRITE)):
            return jresp({'ok': False, 'error': 'The Claude key can only change tests and offers'}, 403)
    elif not auth.can_work(user):
        return jresp({'ok': False, 'error': 'View only: ask an admin for Media buyer access', 'code': 'forbidden'}, 403)
    if not isinstance(path, str) or not PATH_RE.match(path) or not visible(path, user['role']) or path.startswith('snapshot'):
        return jresp({'ok': False, 'error': 'Not allowed'}, 403)
    cur = db.kv_data(path)
    mine = str((cur or {}).get('createdBy') or '').lower() == user['email'].lower() if cur else True
    if user['role'] == 'buyer':
        # Media buyers: add pause rules / New Tests, change or switch off only their own rules, never delete.
        if not path.startswith(BUYER_WRITE):
            return jresp({'ok': False, 'error': 'Only an admin can change this.', 'code': 'forbidden'}, 403)
        if op == 'delete':
            return jresp({'ok': False, 'error': 'Only an admin can delete. Switch the rule off instead.', 'code': 'forbidden'}, 403)
        if path.startswith('rules/') and not mine:
            return jresp({'ok': False, 'error': 'This rule was made by someone else. Only they or an admin can change it.', 'code': 'forbidden'}, 403)
    if path.startswith('team/'):
        target = (cur or {}).get('email', '') if op == 'delete' else str((p.get('data') or {}).get('email') or (cur or {}).get('email') or '')
        if target.lower() == auth.owner_email() and user['role'] != 'owner':
            return jresp({'ok': False, 'error': 'Only the owner can change the owner'}, 403)
        if op == 'delete' and target.lower() == auth.owner_email():
            return jresp({'ok': False, 'error': "The owner can't be removed"}, 403)
    if op == 'delete':
        db.kv_delete(path)
        if path.startswith(LOGGED_KV):
            activity.log(user, f"Deleted {describe_doc(path, cur)}", path.split('/')[0])
        return jresp({'ok': True})
    data = p.get('data')
    if not isinstance(data, dict):
        return jresp({'ok': False, 'error': 'data must be an object'}, 400)
    if len(json.dumps(data)) > 200_000:
        return jresp({'ok': False, 'error': 'too large'}, 400)
    if op == 'update':
        data = {**(cur or {}), **data}
        data = {k: v for k, v in data.items() if not (isinstance(v, dict) and v.get('__delete__'))}
    elif op != 'set':
        return jresp({'ok': False, 'error': 'unknown op'}, 400)
    if path.startswith('rules/'):  # who made a rule decides who may change it
        data['createdBy'] = (cur or {}).get('createdBy') or user['email']
    if path.startswith('team/'):
        data['role'] = auth.stored_role(data.get('role'))
        data.pop('hasPassword', None)
        pw = data.pop('password', None)
        new_link, reset = bool(data.pop('newInvite', False)), bool(data.pop('resetLogin', False))
        for k in ('inviteToken', 'inviteAt', 'pwHash'):  # only the server sets these
            data.pop(k, None)
            if cur and k in cur:
                data[k] = cur[k]
        data['email'] = str(data.get('email') or '').strip().lower()
        if not re.match(r'^[^@\s]+@[^@\s]+\.[^@\s]+$', data['email']):
            return jresp({'ok': False, 'error': 'That email address looks wrong'}, 400)
        if any(m['email'] == data['email'] and f"team/{m['id']}" != path for m in auth.members() if m.get('email')):
            return jresp({'ok': False, 'error': 'That email is already on the team'}, 400)
        if pw:
            if len(str(pw)) < 8:
                return jresp({'ok': False, 'error': 'Password needs at least 8 characters'}, 400)
            data['pwHash'] = auth.hash_pw(str(pw))
        elif reset and data['email'] != auth.owner_email():
            data.pop('pwHash', None)
            new_link = True
        if data.get('pwHash'):
            data.pop('inviteToken', None); data.pop('inviteAt', None)
        elif new_link or not data.get('inviteToken'):
            data['inviteToken'] = secrets.token_urlsafe(24)
            data['inviteAt'] = datetime.datetime.now(datetime.timezone.utc).isoformat()
    db.kv_set(path, data)
    if path.startswith(LOGGED_KV):
        activity.log(user, f"{'Added' if cur is None else 'Changed'} {describe_doc(path, data)}", path.split('/')[0])
    return jresp({'ok': True})


BUYER_WRITE = ('rules/', 'tests/', 'notes/')
LOGGED_KV = ('rules/', 'team/', 'offers/', 'networks/', 'config/')


def describe_doc(path, d):
    d = d or {}
    kind = {'rules': 'pause rule', 'team': 'team member', 'offers': 'offer settings', 'networks': 'network', 'config': 'setting'}.get(path.split('/')[0], 'item')
    name = d.get('name') or d.get('email') or (f"{d.get('metric', '')} {d.get('threshold', '')}".strip() if kind == 'pause rule' else '') or path.split('/')[1]
    extra = f" ({auth.ROLE_LABEL.get(auth.stored_role(d.get('role')), '')})" if kind == 'team member' and d.get('role') else ''
    return f"{kind} {name}{extra}"


# ── one-time import from the old setup (owner only) ──
def api_import(p):
    n = {}
    for o in p.get('offers') or []:
        db.q("""insert into offers (key,name,offer,network,ad_account_id,pixel_id,lander_url,buy_links,product_ids,color,status,sort,budget,
                                    start_date,warn_at,auto_pause,commission_per_sale,autopaused_at,warn_alerted_at,depleted_alerted_at)
                values (%(key)s,%(name)s,%(offer)s,%(network)s,%(ad_account_id)s,%(pixel_id)s,%(lander_url)s,%(buy_links)s,%(product_ids)s,%(color)s,
                        %(status)s,%(sort)s,%(budget)s,%(start_date)s,%(warn_at)s,%(auto_pause)s,%(commission_per_sale)s,%(autopaused_at)s,
                        %(warn_alerted_at)s,%(depleted_alerted_at)s)
                on conflict (key) do update set name=excluded.name, offer=excluded.offer, network=excluded.network, ad_account_id=excluded.ad_account_id,
                  pixel_id=excluded.pixel_id, lander_url=excluded.lander_url, buy_links=excluded.buy_links, product_ids=excluded.product_ids,
                  color=excluded.color, status=excluded.status, sort=excluded.sort, budget=excluded.budget, start_date=excluded.start_date,
                  warn_at=excluded.warn_at, auto_pause=excluded.auto_pause, commission_per_sale=excluded.commission_per_sale,
                  autopaused_at=excluded.autopaused_at, warn_alerted_at=excluded.warn_alerted_at, depleted_alerted_at=excluded.depleted_alerted_at""",
             {**{f: None for f in ('offer', 'network', 'ad_account_id', 'pixel_id', 'lander_url', 'color', 'start_date', 'commission_per_sale',
                                    'autopaused_at', 'warn_alerted_at', 'depleted_alerted_at')},
              'status': 'active', 'sort': 0, 'budget': 0, 'warn_at': 70, 'auto_pause': True, **o,
              'buy_links': db.J(o.get('buy_links') or []), 'product_ids': db.J(o.get('product_ids') or [])})
        n['offers'] = n.get('offers', 0) + 1
    for e in p.get('events') or []:
        try:
            db.q("""insert into events (received_at, network, event, transaction_type, transaction_id, product_id, product_name, product_key, offer,
                                        pack, amount, commission, currency, tid, fbclid, utm_source, utm_campaign, utm_content, country, is_test, raw)
                    values (%(received_at)s, coalesce(%(network)s,'jvzoo'), %(event)s, %(transaction_type)s, %(transaction_id)s, %(product_id)s,
                            %(product_name)s, %(product_key)s, %(offer)s, %(pack)s, %(amount)s, %(commission)s, %(currency)s, %(tid)s, %(fbclid)s,
                            %(utm_source)s, %(utm_campaign)s, %(utm_content)s, %(country)s, coalesce(%(is_test)s,false), %(raw)s)
                    on conflict do nothing""",
                 {**{f: None for f in ('network', 'transaction_type', 'transaction_id', 'product_id', 'product_name', 'product_key', 'offer', 'pack',
                                        'amount', 'commission', 'currency', 'tid', 'fbclid', 'utm_source', 'utm_campaign', 'utm_content', 'country', 'is_test')},
                  **e, 'raw': db.J(e.get('raw') or {})})
            n['events'] = n.get('events', 0) + 1
        except Exception:
            pass
    for x in p.get('notes') or []:
        db.q('insert into notes (day, product, text) values (%s,%s,%s)', (x['day'], x.get('product'), x['text']))
        n['notes'] = n.get('notes', 0) + 1
    for path, data in (p.get('kv') or {}).items():
        if PATH_RE.match(path) and not path.startswith('_system/') and isinstance(data, dict):
            if path.startswith('team/'):
                same = auth.find(data.get('email'))
                if same and f"team/{same['id']}" != path:  # already on the team (e.g. the owner from setup): merge, keep that doc
                    path = f"team/{same['id']}"
                    data = {**{k: v for k, v in same.items() if k != 'id'}, **{k: v for k, v in data.items() if k not in ('role',)}}
                old = db.kv_data(path) or {}
                data = {**data, 'email': str(data.get('email') or '').lower(), **({'pwHash': old['pwHash']} if old.get('pwHash') else {})}
            db.kv_set(path, data)
            n['kv'] = n.get('kv', 0) + 1
    if isinstance(p.get('snapshot'), dict):
        db.q("insert into snapshot (id, data) values (1, %s) on conflict (id) do update set data = excluded.data, at = now()", (db.J(p['snapshot']),))
        n['snapshot'] = 1
    return jresp({'ok': True, 'imported': n})


def ensure_postback_key():
    pb = db.kv_data('private/postback') or {}
    if not pb.get('key'):
        db.kv_set('private/postback', {**pb, 'key': 'nt_' + secrets.token_urlsafe(24)})


def cron_ok(env, p):
    want = os.environ.get('CRON_SECRET')
    if not want:
        return False
    got = (env.get('HTTP_AUTHORIZATION') or '').removeprefix('Bearer ').strip() or str(p.get('key') or '')
    return hmac.compare_digest(got, want)


UPLOAD_MAX = 4_000_000  # Vercel allows ~4.5 MB request bodies; the page shrinks images first
UPLOAD_TYPES = {'image/jpeg': 'jpg', 'image/png': 'png', 'image/webp': 'webp'}


# ── router ──
def route(env):
    method, path = env['REQUEST_METHOD'], env.get('PATH_INFO') or '/'
    # vercel.json rewrites every URL to /api/index?__p=/<original path>
    qs = urllib.parse.parse_qs(env.get('QUERY_STRING', ''), keep_blank_values=True)
    if path.startswith('/api/index') and qs.get('__p'):
        path = qs['__p'][0] or '/'
        env['QUERY_STRING'] = urllib.parse.urlencode([(k, v) for k, vs in qs.items() if k != '__p' for v in vs])
    try:
        n = int(env.get('CONTENT_LENGTH') or 0)
    except ValueError:
        n = 0
    limit = UPLOAD_MAX if path == '/api/upload' or path == '/api/pages/upload' or re.fullmatch(r'/api/pages/pg_[A-Za-z0-9]{8,20}/files', path) else 1_000_000
    if n > limit:
        return jresp({'ok': False, 'error': 'File too big'}, 413)
    body = env['wsgi.input'].read(n) if n else b''
    env['nutra.body'] = body
    p = params_of(env, body)
    host = env.get('HTTP_HOST', '')

    # a page on the team's own domain (brain.example.com): only the page, its images and its tracking live there
    if host and not pages.is_dash_host(host):
        crow = pages.by_domain(host)
        if path == '/api/public/domain-check':
            return jresp({'ok': bool(crow), 'page': crow['id'] if crow else None})
        if crow and path in ('/', '') and method in ('GET', 'HEAD'):
            return serve_page(crow['slug'], None, env, p, custom=True)
        if path == '/api/public/page-click':
            return page_click(env, body)
        if path == '/api/public/page-view':
            return page_view(env, body)
        if path == '/api/public/heat':
            return heat_beacon(env, body)
        m_up2 = re.fullmatch(r'/u/([A-Za-z0-9_-]{20,40})(?:\.(?:jpg|png|webp))?', path)
        if m_up2 and method in ('GET', 'HEAD'):
            r = db.q1('select mime, data from uploads where id = %s', (m_up2.group(1),))
            if r:
                return Resp(200, bytes(r['data']), r['mime'], [('Cache-Control', 'public, max-age=31536000, s-maxage=31536000, immutable')])
        if crow and crow.get('kind') == 'upload' and method in ('GET', 'HEAD') and not path.startswith('/api/'):
            r = serve_upload(crow, path.lstrip('/'), None, True)
            if r.status != 404 or path not in ('/favicon.ico', '/robots.txt'):
                return r
        if path in ('/favicon.ico', '/robots.txt'):
            return Resp(200 if path == '/robots.txt' else 404, 'User-agent: *\nAllow: /\n' if path == '/robots.txt' else '', 'text/plain')
        if path not in ('/api/public/postback', '/api/public/jvzoo-postback', '/api/public/clickbank', '/api/health'):
            return Resp(404, 'Not found', 'text/plain')

    if path == '/api/health':
        try:
            db.q1('select 1')
            return jresp({'ok': True, 'db': True, 'meta': bool(os.environ.get('META_TOKEN')), 'cron': bool(os.environ.get('CRON_SECRET'))})
        except Exception as e:
            try:
                dg = db.diag()
            except Exception:
                dg = None
            msg = str(e)
            for k_ in ('DATABASE_URL_UNPOOLED', 'DATABASE_URL', 'POSTGRES_URL', 'POSTGRES_URL_NON_POOLING'):
                h_ = urllib.parse.urlsplit(os.environ.get(k_) or '').hostname
                if h_:
                    msg = msg.replace(h_, '<host>')
            msg = re.sub(r'(?i)(password|user)\S*', r'\1 …', msg)[-300:]
            return jresp({'ok': False, 'db': False, 'error': msg, 'diag': dg}, 503)

    if path in ('/api/public/postback', '/api/public/jvzoo-postback'):
        status, out = postback.handle(p, 'jvzoo' if path.endswith('jvzoo-postback') else None)
        return jresp(out, status)
    if path == '/api/public/clickbank':
        if method != 'POST':
            return jresp({'ok': True, 'clickbank_ins': clickbank.configured(), 'how': 'ClickBank posts sales here (Instant Notification URL)'})
        status, out = clickbank.handle(body)
        return jresp(out, status)

    if path == '/api/cron':
        user = current_user(env)
        if cron_ok(env, p) or (auth.can_work(user) and method == 'POST' and same_origin(env)):
            return jresp(sync.run())
        # Anyone (e.g. an hourly pinger) may start a sync, but at most once every 25 minutes; nothing is returned but status.
        last = db.kv_data('config/sync') or {}
        try:
            age = (datetime.datetime.now(datetime.timezone.utc) - datetime.datetime.fromisoformat(str(last.get('at')).replace('Z', '+00:00'))).total_seconds()
        except (TypeError, ValueError):
            age = 1e9
        if age < 25 * 60:
            return jresp({'ok': True, 'skipped': 'synced recently', 'at': last.get('at')})
        r = sync.run()
        return jresp({'ok': r.get('ok'), 'summary': r.get('summary'), 'errors': len(r.get('errors') or [])})

    # first run: the owner (OWNER_EMAIL) sets a password
    if path == '/setup':
        if not auth.needs_setup():
            return redirect('/login')
        if not auth.owner_email():
            return Resp(503, auth_page('Almost there', 'Set <b>OWNER_EMAIL</b> in Vercel → Settings → Environment Variables, then redeploy.', [], 'Reload', action='/setup'))
        sub = 'Create the owner password for <b>' + html.escape(auth.owner_email()) + '</b>.'
        if method == 'POST' and same_origin(env):
            pw = str(p.get('password') or '')
            if len(pw) < 10:
                return Resp(400, auth_page('Set up NUTRA', sub, [('Password (10+ characters)', 'password', 'password', 'new-password')], 'Create owner login', 'Use at least 10 characters.', '/setup'))
            m = auth.find(auth.owner_email())
            path_ = f"team/{m['id']}" if m else 'team/owner'
            base = {k: v for k, v in (m or {}).items() if k != 'id'}
            db.kv_set(path_, {'name': base.get('name') or 'Owner', 'note': base.get('note') or 'Owner', **base,
                              'email': auth.owner_email(), 'role': 'editor', 'pwHash': auth.hash_pw(pw)})
            ensure_postback_key()
            return redirect('/', [cookie_header(auth.make_cookie(auth.owner_email()), auth.DAYS * 86400)])
        return Resp(200, auth_page('Set up NUTRA', sub, [('Password (10+ characters)', 'password', 'password', 'new-password')], 'Create owner login', action='/setup'))

    if path == '/invite':
        tok = str(p.get('t') or '')
        m = next((m for m in auth.members() if tok and m.get('inviteToken') and hmac.compare_digest(m['inviteToken'], tok) and not m.get('pwHash')), None)
        if m:
            try:
                age = datetime.datetime.now(datetime.timezone.utc) - datetime.datetime.fromisoformat(m.get('inviteAt'))
                if age.days >= 7:
                    m = None
            except (TypeError, ValueError):
                m = None
        if not m:
            return Resp(410, auth_page('Invite link expired', 'This invite link is used up or older than 7 days. Ask the dashboard owner for a new one in Settings → Users.', [], 'Go to sign in', action='/login'))
        sub = 'Hi ' + html.escape(m.get('name') or '') + ', choose a password for <b>' + html.escape(m['email']) + '</b>. You\'ll sign in with your email and this password.'
        fields = [('Password (8+ characters)', 'password', 'password', 'new-password')]
        act = '/invite?t=' + urllib.parse.quote(tok)
        if method == 'POST' and same_origin(env):
            pw = str(p.get('password') or '')
            if len(pw) < 8:
                return Resp(400, auth_page('Join the NUTRA dashboard', sub, fields, 'Set password and sign in', 'Use at least 8 characters.', act))
            d = {k: v for k, v in m.items() if k not in ('id', 'inviteToken', 'inviteAt')}
            db.kv_set(f"team/{m['id']}", {**d, 'pwHash': auth.hash_pw(pw), 'joinedAt': datetime.datetime.now(datetime.timezone.utc).isoformat()})
            return redirect('/', [cookie_header(auth.make_cookie(m['email']), auth.DAYS * 86400)])
        return Resp(200, auth_page('Join the NUTRA dashboard', sub, fields, 'Set password and sign in', action=act))

    if path == '/login':
        if auth.needs_setup():
            return redirect('/setup')
        fields = [('Email', 'email', 'email', 'username'), ('Password', 'password', 'password', 'current-password')]
        if method == 'POST' and same_origin(env) and p.get('email'):
            m = auth.login(p.get('email'), p.get('password'))
            if m:
                return redirect('/', [cookie_header(auth.make_cookie(m['email']), auth.DAYS * 86400)])
            return Resp(401, auth_page('NUTRA', 'Sign in to the dashboard.', fields, 'Sign in', 'Wrong email or password.', '/login', FORGOT))
        return Resp(200, auth_page('NUTRA', 'Sign in to the dashboard.', fields, 'Sign in', action='/login', foot=FORGOT))

    if path == '/forgot':
        if not notify.email_configured():
            return Resp(200, auth_page('Forgot your password?', FORGOT_TEXT, [], 'Back to sign in', action='/login', foot=''))
        sub = "Type your email. If it's on the team, we'll send you a link to choose a new password."
        fields = [('Email', 'email', 'email', 'username')]
        if method == 'POST' and same_origin(env) and p.get('email'):
            email = str(p.get('email') or '').strip().lower()
            tok = auth.new_reset_token(email)
            if tok:
                link = f"{base_url(env)}/reset-password?t={urllib.parse.quote(tok)}"
                try:
                    notify.send_email(email, 'Reset your NUTRA password',
                                      f"Someone asked to reset the password for {email} on the NUTRA dashboard.\n\n"
                                      f"Choose a new password here (the link works once, for 1 hour):\n{link}\n\n"
                                      "If it wasn't you, ignore this email; your password stays the same.",
                                      f'<p>Someone asked to reset the password for <b>{html.escape(email)}</b> on the NUTRA dashboard.</p>'
                                      f'<p><a href="{html.escape(link)}" style="display:inline-block;background:#111;color:#fff;padding:12px 18px;'
                                      f'border-radius:8px;text-decoration:none;font-weight:600">Choose a new password</a></p>'
                                      '<p style="color:#666">The link works once, for 1 hour. If it wasn\'t you, ignore this email.</p>')
                except Exception as e:
                    return Resp(500, auth_page('Forgot your password?', sub, fields, 'Email me a reset link',
                                               'The email could not be sent (' + html.escape(str(e)[:120]) + '). Try again in a minute.', '/forgot', '<a href="/login">Back to sign in</a>'))
            return Resp(200, auth_page('Check your email', f'If <b>{html.escape(email)}</b> is on the team, a reset link is on its way. '
                                       'It works once, for 1 hour. Check spam too.', [], 'Back to sign in', action='/login', foot=''))
        return Resp(200, auth_page('Forgot your password?', sub, fields, 'Email me a reset link', action='/forgot', foot='<a href="/login">Back to sign in</a>'))

    if path == '/reset-password':
        tok = str(p.get('t') or '')
        fields = [('New password (10+ characters)', 'password', 'password', 'new-password'), ('Type it again', 'password2', 'password', 'new-password')]
        act = '/reset-password?t=' + urllib.parse.quote(tok)
        sub = 'Choose a new password for the NUTRA dashboard.'
        if method == 'POST' and same_origin(env):
            pw = str(p.get('password') or '')
            if len(pw) < 10:
                return Resp(400, auth_page('New password', sub, fields, 'Save and sign in', 'Use at least 10 characters.', act))
            if pw != str(p.get('password2') or ''):
                return Resp(400, auth_page('New password', sub, fields, 'Save and sign in', "The two passwords don't match.", act))
            email = auth.use_reset_token(tok, pw)
            if not email:
                return Resp(400, auth_page('Link expired', 'This reset link was already used or is older than 1 hour. Ask for a new one.',
                                           [], 'Get a new link', action='/forgot', foot=''))
            return redirect('/', [cookie_header(auth.make_cookie(email), auth.DAYS * 86400)])
        return Resp(200, auth_page('New password', sub, fields, 'Save and sign in', action=act))

    # owner password reset: only while OWNER_RESET_CODE is set in Vercel, and the code must be typed in
    if path == '/reset':
        code = auth.reset_code()
        if not code or not auth.owner_email():
            return Resp(403, auth_page('Reset is switched off', FORGOT_TEXT, [], 'Back to sign in', action='/login'))
        sub = 'Choose a new owner password for <b>' + html.escape(auth.owner_email()) + '</b>. Type the reset code you put in Vercel.'
        fields = [('Reset code', 'code', 'password', 'off'), ('New password (10+ characters)', 'password', 'password', 'new-password')]
        if method == 'POST' and same_origin(env):
            pw = str(p.get('password') or '')
            if not hmac.compare_digest(str(p.get('code') or '').strip(), code):
                return Resp(401, auth_page('Reset the owner password', sub, fields, 'Save new password', 'That reset code is wrong.', '/reset'))
            if len(pw) < 10:
                return Resp(400, auth_page('Reset the owner password', sub, fields, 'Save new password', 'Use at least 10 characters.', '/reset'))
            ms = auth.find_all(auth.owner_email())
            for m in ms[1:]:  # merge duplicate owner docs into one
                db.kv_delete(f"team/{m['id']}")
            m = ms[0] if ms else None
            base = {k: v for k, v in (m or {}).items() if k not in ('id', 'inviteToken', 'inviteAt')}
            db.kv_set(f"team/{m['id']}" if m else 'team/owner', {'name': base.get('name') or 'Owner', 'note': base.get('note') or 'Owner', **base,
                      'email': auth.owner_email(), 'role': 'editor', 'pwHash': auth.hash_pw(pw)})
            return redirect('/', [cookie_header(auth.make_cookie(auth.owner_email()), auth.DAYS * 86400)])
        return Resp(200, auth_page('Reset the owner password', sub, fields, 'Save new password', action='/reset'))

    if path == '/logout':
        return redirect('/login', [cookie_header('', 0)])

    user = current_user(env)
    if path == '/api/db':
        if not user:
            return jresp({'ok': False, 'error': 'signed out'}, 401)
        if method != 'POST' or not same_origin(env):
            return jresp({'ok': False}, 405)
        return api_db(user, p)

    # product images for New Tests: editors upload, anyone with the (unguessable) link can view,
    # because Higgsfield and Lovable need to download them
    if path == '/api/upload':
        if not user or not (auth.can_work(user) or user['role'] == 'agent'):
            return jresp({'ok': False, 'error': 'Media buyers and admins only'}, 403)
        if method != 'POST' or not same_origin(env):
            return jresp({'ok': False}, 405)
        mime = (env.get('CONTENT_TYPE') or '').split(';')[0].strip().lower()
        if mime not in UPLOAD_TYPES or not body:
            return jresp({'ok': False, 'error': 'Only JPG, PNG or WebP images'}, 400)
        uid = secrets.token_urlsafe(18)
        db.q('insert into uploads (id, mime, data, bytes, by_email) values (%s, %s, %s, %s, %s)', (uid, mime, body, len(body), user['email']))
        base = ('https://' if SECURE else 'http://') + env.get('HTTP_HOST', '')
        return jresp({'ok': True, 'url': f"{base}/u/{uid}.{UPLOAD_TYPES[mime]}"})

    m_up = re.fullmatch(r'/u/([A-Za-z0-9_-]{20,40})(?:\.(?:jpg|png|webp))?', path)
    if m_up and method in ('GET', 'HEAD'):
        r = db.q1('select mime, data from uploads where id = %s', (m_up.group(1),))
        if not r:
            return Resp(404, 'Not found', 'text/plain')
        return Resp(200, bytes(r['data']), r['mime'], [('Cache-Control', 'public, max-age=31536000, s-maxage=31536000, immutable')])

    # History: archive a tested product (pauses its live campaigns, hides it) / restore it / list
    if path == '/api/history':
        if not user or user['role'] == 'agent':
            return jresp({'ok': False, 'error': 'signed out'}, 401)
        if method == 'GET':
            return jresp({'ok': True, 'items': history.items(), 'requests': ((db.kv_data('config/archive_requests') or {}).get('items') or []) if auth.is_admin(user) else []})
        if method != 'POST' or not same_origin(env):
            return jresp({'ok': False}, 405)
        if not auth.can_work(user):
            return jresp({'ok': False, 'error': 'View only: ask an admin for access'}, 403)
        if p.get('op') == 'dismiss_request' and auth.is_admin(user):
            reqs = [r for r in ((db.kv_data('config/archive_requests') or {}).get('items') or []) if r.get('key') != p.get('key')]
            db.kv_set('config/archive_requests', {'items': reqs})
            return jresp({'ok': True})
        key = str(p.get('key') or '')
        if p.get('op') == 'request' or (p.get('op') == 'archive' and not auth.is_admin(user)):
            # Media buyers can't archive (it pauses live campaigns): it becomes a request for an admin.
            reqs = [r for r in ((db.kv_data('config/archive_requests') or {}).get('items') or []) if r.get('key') != key]
            reqs.insert(0, {'key': key, 'reason': str(p.get('reason') or '')[:300], 'by': user.get('name') or user['email'], 'at': datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds')})
            db.kv_set('config/archive_requests', {'items': reqs[:50]})
            activity.log(user, f"Asked to archive {key}" + (f": {str(p.get('reason'))[:120]}" if p.get('reason') else ''), 'history')
            return jresp({'ok': True, 'requested': True})
        if not auth.is_admin(user):
            return jresp({'ok': False, 'error': 'Only an admin can restore products.'}, 403)
        if not re.fullmatch(r'[a-z0-9_-]{1,40}', key):
            return jresp({'ok': False, 'error': 'Unknown product'}, 400)
        if p.get('op') == 'archive':
            r = history.archive(key, p.get('reason'), user)
        elif p.get('op') == 'restore':
            r = history.restore(key, user)
        else:
            return jresp({'ok': False, 'error': 'Unknown action'}, 400)
        if r.get('ok'):
            activity.log(user, f"{'Archived' if p.get('op') == 'archive' else 'Restored'} product {key}", 'history')
            if p.get('op') == 'archive':
                db.kv_set('config/archive_requests', {'items': [x for x in ((db.kv_data('config/archive_requests') or {}).get('items') or []) if x.get('key') != key]})
        return jresp(r, 200 if r.get('ok') else 400)

    # owner: create / replace / remove the access key the Claude scheduled task uses
    if path == '/api/agent-key':
        if not user or user['role'] != 'owner' or method != 'POST' or not same_origin(env):
            return jresp({'ok': False}, 403)
        op = p.get('op')
        if op == 'create':
            return jresp({'ok': True, 'key': auth.new_agent_key(), **auth.agent_key_status()})
        if op == 'revoke':
            db.kv_delete('_system/agent_key')
        return jresp({'ok': True, **auth.agent_key_status()})

    # ── page builder ──
    if path.startswith('/api/agent/'):
        return api_agent(env, path, method, body)
    if path == '/api/public/page-click':
        return page_click(env, body)
    if path == '/api/public/page-view':
        return page_view(env, body)
    if path == '/api/public/heat':
        return heat_beacon(env, body)
    m_demo = re.fullmatch(r'/demo/([a-z0-9-]{1,60})', path)
    if m_demo and method in ('GET', 'HEAD') and os.path.isfile(os.path.join(STATIC, 'demo', m_demo.group(1) + '.html')):
        return Resp(200, read_static('demo/' + m_demo.group(1) + '.html'), headers=[('X-Robots-Tag', 'noindex'), ('Cache-Control', 'public, max-age=60')])
    m_plan = re.fullmatch(r'/plan/([A-Za-z0-9_-]{8,40})', path)
    if m_plan and method in ('GET', 'HEAD'):
        names = {m['email'].lower(): m.get('name') or m['email'].split('@')[0] for m in auth.members() if m.get('email')}
        h = plan.partner_html(m_plan.group(1), names)
        if not h:
            return Resp(404, 'This link is turned off.', 'text/plain')
        return Resp(200, h, headers=[('X-Robots-Tag', 'noindex'), ('Cache-Control', 'no-store'), ('Referrer-Policy', 'no-referrer')])
    m_p = re.fullmatch(r'/p/([a-z0-9-]{1,60})(/.*)?', path)
    if m_p and method in ('GET', 'HEAD'):
        if m_p.group(2) is not None or (db.q1('select kind from pages where slug = %s', (m_p.group(1),)) or {}).get('kind') == 'upload':
            urow = db.q1('select * from pages where slug = %s', (m_p.group(1),))
            if not urow or urow.get('kind') != 'upload':
                return Resp(404, 'Not found', 'text/plain')
            return serve_upload(urow, (m_p.group(2) or '/').lstrip('/'), user, False, slash=m_p.group(2) is not None)
        return serve_page(m_p.group(1), user, env, p)
    if path == '/api/images-check':
        if not auth.is_admin(user):
            return jresp({'ok': False}, 403)
        return jresp({'higgsfield': images.hf_check(), 'openai': bool(os.environ.get('OPENAI_API_KEY'))})
    if path == '/api/accounts':
        if not auth.can_work(user):
            return jresp({'ok': False, 'error': 'Media buyers and admins only'}, 403)
        accounts.setup()
        admin = auth.is_admin(user)
        email = str(user.get('email') or '').lower()
        # media buyers: connect their own Business Managers, link ad accounts to offers of their own pages, remove only what they added
        my_keys = set() if admin else {r['offer_key'] for r in db.q("select offer_key from pages where offer_key is not null and lower(coalesce(assigned_to,'')) = %s", (email,))}
        def mark(v):
            for c in v.get('connections') or []:
                c['mine'] = (not c.get('builtin')) and (admin or str(c.get('added_by') or '').lower() == email)
            for o in v.get('offers') or []:
                o['mine'] = admin or o['key'] in my_keys
            return {**v, 'can_manage': True, 'is_admin': admin}
        if method == 'GET':
            fresh = p.get('fresh') == '1'
            if fresh and not admin:  # buyers: re-ask Facebook at most every 2 minutes
                at = (db.kv_data('private/meta/cache') or {}).get('at') or ''
                try:
                    fresh = (datetime.datetime.now(datetime.timezone.utc) - datetime.datetime.fromisoformat(at.replace('Z', '+00:00'))).total_seconds() > 120
                except ValueError:
                    fresh = True
            return jresp(mark(accounts.view(fresh=fresh)))
        if not same_origin(env):
            return jresp({'ok': False}, 403)
        op = str(p.get('op') or '')
        if op == 'connect':
            r = accounts.connect(p.get('name'), p.get('token'), user)
        elif op == 'remove':
            c = accounts.conns().get(str(p.get('id') or '')) or {}
            if not admin and str(c.get('added_by') or '').lower() != email:
                return jresp({'ok': False, 'error': 'You can only remove connections you added. Ask an admin.'}, 403)
            r = accounts.remove(str(p.get('id') or ''))
        elif op == 'map':
            if not admin and str(p.get('key') or '') not in my_keys:
                return jresp({'ok': False, 'error': 'This offer belongs to someone else\'s page. Ask an admin to change it.'}, 403)
            r = accounts.map_offer(str(p.get('key') or ''), p.get('acct'))
        elif op == 'refresh':
            accounts.refresh(); r = {'ok': True}
        else:
            r = {'ok': False, 'error': 'unknown op'}
        if not r.get('ok'):
            return jresp(r, 400)
        if op in ('connect', 'remove', 'map'):
            activity.log(user, {'connect': f"Connected Facebook: {str(p.get('name') or '')[:60]}", 'remove': 'Removed a Facebook connection',
                                'map': f"Linked offer {p.get('key')} to ad account {p.get('acct') or '(none)'}"}[op], 'accounts')
        return jresp({**mark(accounts.view()), 'result': r})
    if path == '/api/activity':
        if not auth.is_admin(user):
            return jresp({'ok': False}, 403)
        return jresp({'ok': True, 'items': activity.recent(300)})
    if path in ('/api/updates', '/api/updates/seen', '/api/updates/post'):
        # "What's new": entries from guide/updates.json (pushed with the code) + ones the team posts (kv updates/custom).
        if not user:
            return jresp({'ok': False}, 403)
        email = str(user.get('email') or '').lower()
        seen_key = 'private/updates_seen/' + hashlib.sha256(email.encode()).hexdigest()[:24]
        if method == 'POST' and not same_origin(env):
            return jresp({'ok': False}, 405)
        custom = db.kv_data('updates/custom') or []
        if path == '/api/updates/seen':
            ids = [str(x)[:60] for x in (p.get('ids') or [])][:400]
            db.kv_set(seen_key, {'ids': ids, 'at': datetime.datetime.now(datetime.timezone.utc).isoformat()})
            return jresp({'ok': True})
        if path == '/api/updates/post':
            if not auth.can_work(user) or method != 'POST':
                return jresp({'ok': False}, 403)
            if p.get('op') == 'delete' and not auth.is_admin(user):
                return jresp({'ok': False, 'error': 'Only an admin can delete updates.'}, 403)
            if p.get('op') == 'delete':
                custom = [u for u in custom if u.get('id') != p.get('id')]
            else:
                t = str(p.get('t') or '').strip()[:120]
                if not t:
                    return jresp({'ok': False, 'error': 'Write a title first.'}, 400)
                custom.insert(0, {'id': 'c-' + secrets.token_hex(4), 'date': datetime.date.today().isoformat(), 'tag': p.get('tag') if p.get('tag') in ('new', 'better', 'fix', 'note') else 'note',
                                  't': t, 'd': str(p.get('d') or '').strip()[:1200], 'ru_t': str(p.get('ru_t') or '').strip()[:120], 'ru_d': str(p.get('ru_d') or '').strip()[:1200],
                                  'by': user.get('name') or email, 'custom': True})
            db.kv_set('updates/custom', custom[:200])
        try:
            base = json.loads(open(os.path.join(os.path.dirname(__file__), '..', 'guide', 'updates.json'), encoding='utf-8').read()).get('updates') or []
        except Exception:
            base = []
        allu = sorted(custom + base, key=lambda u: str(u.get('date') or ''), reverse=True)
        rec = db.kv_data(seen_key)
        if rec is None:  # first visit: only the last 3 days count as new
            cut = (datetime.date.today() - datetime.timedelta(days=3)).isoformat()
            seen = [u['id'] for u in allu if str(u.get('date') or '') < cut]
        else:
            seen = rec.get('ids') or []
        guide = [str(x).lower() for x in ((db.kv_data('config/guide') or {}).get('emails') or ['propaganda.tae@gmail.com'])]
        return jresp({'ok': True, 'updates': allu, 'seen': seen, 'lang': 'ru' if email in guide else 'en', 'can_post': auth.can_work(user), 'can_delete': auth.is_admin(user)})
    if path in ('/api/guide', '/api/guide/progress'):
        # The how-to guide (Гайд / Guide).
        if not user:
            return jresp({'ok': False}, 403)
        # Russian for the people in kv config/guide (default: Alex), English for everyone else.
        who = [str(x).lower() for x in ((db.kv_data('config/guide') or {}).get('emails') or ['propaganda.tae@gmail.com'])]
        email = str(user.get('email') or '').lower()
        if user['role'] == 'agent':
            return jresp({'ok': True, 'show': False})
        lang = 'ru' if email in who else 'en'
        key = 'private/guide/' + hashlib.sha256(email.encode()).hexdigest()[:24]
        if path == '/api/guide/progress':
            if method != 'POST' or not same_origin(env):
                return jresp({'ok': False}, 405)
            done = [str(x)[:40] for x in (p.get('done') or [])][:200]
            db.kv_set(key, {'done': done, 'at': datetime.datetime.now(datetime.timezone.utc).isoformat()})
            return jresp({'ok': True})
        try:
            content = json.loads(open(os.path.join(os.path.dirname(__file__), '..', 'guide', lang + '.json'), encoding='utf-8').read())
        except Exception as e:
            return jresp({'ok': False, 'error': 'guide missing: ' + str(e)[:80]}, 500)
        return jresp({'ok': True, 'show': True, 'lang': lang, 'preview': False, 'guide': content, 'done': (db.kv_data(key) or {}).get('done') or []})
    if path == '/api/network-check':
        if not auth.is_admin(user):
            return jresp({'ok': False}, 403)
        net = str(p.get('network') or 'clickbank')[:30]
        rows = db.q("""select to_char(received_at at time zone 'UTC','YYYY-MM-DD HH24:MI:SS') as at, event, transaction_type as type,
                         transaction_id as receipt, commission::float as commission, tid, variant, is_test, product_key
                         from events where network = %s order by received_at desc limit 10""", (net,))
        return jresp({'ok': True, 'network': net, 'events': rows})
    if path == '/api/pages-selftest':
        if not user or user['role'] != 'owner' or method != 'POST' or not same_origin(env):
            return jresp({'ok': False}, 403)
        try:
            st = agent.ensure(pages.system_prompt())
            return jresp({'ok': True, 'agent': st.get('agent_id'), 'environment': st.get('environment_id'), 'model': st.get('model'),
                          'images': images.configured(), 'skills': pages.skill_text()[1]})
        except Exception as e:
            return jresp({'ok': False, 'error': str(e)[:500]})
    if path == '/api/pages' or path.startswith('/api/pages/'):
        return api_pages(env, path, method, p, user)
    if path == '/api/scouts' or path.startswith('/api/scouts/'):
        return api_scouts(env, path, method, p, user)
    if path == '/api/plan':
        return api_plan(env, path, method, p, user)
    if path == '/api/networks':
        return api_networks(env, path, method, p, user)

    if path == '/api/admin/import':
        if not user or user['role'] != 'owner' or method != 'POST' or not same_origin(env):
            return jresp({'ok': False}, 403)
        return api_import(p)

    if path in ('/', '/index.html'):
        if not user:
            return redirect('/setup' if auth.needs_setup() else '/login')
        return Resp(200, dashboard_page(user), headers=[('Cache-Control', 'no-store'), ('X-Frame-Options', 'DENY'), ('Referrer-Policy', 'same-origin')])

    if path == '/favicon.ico':
        return Resp(204 if False else 404, b'', 'text/plain')
    return Resp(404, 'Not found', 'text/plain')


def app(env, start_response):
    try:
        r = route(env)
    except Exception as e:  # never leak a stack trace to the browser
        import traceback
        traceback.print_exc()
        r = jresp({'ok': False, 'error': 'Server error: ' + type(e).__name__ + (': ' + str(e)[:160] if 'DATABASE_URL' in str(e) else '')}, 500)
    start_response(STATUS.get(r.status, f'{r.status} Status'), r.headers + [('X-Content-Type-Options', 'nosniff')])
    return [r.body]
