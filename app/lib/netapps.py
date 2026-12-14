"""Networks tab: every affiliate network we applied to, its status and what we still owe them.

Table net_apps. Anyone signed in can see it; only owner/admin change it (buyers never manage networks).
First load fills it once with the list from Dec 14, 2026 (kv _system/netapps_seeded), so deleting rows later sticks.
The repo is public: the seed holds no personal emails or Telegram handles. Add those in the tab (they live in the database)."""
import datetime, secrets, re
from . import db

SCHEMA = """
create table if not exists net_apps (
  id text primary key, name text not null, kind text, login_url text, login text, status text not null default 'waiting',
  next_step text, contact text, notes text, top boolean not null default false, status_at date,
  created_by text, created_at timestamptz not null default now(), updated_at timestamptz not null default now());
"""
# key: (label, group). Groups: ok = approved, us = we owe them something, them = waiting on the network, no = denied, off = skipped
STATUS = {
    'approved': ('Approved', 'ok'), 'active': ('Active', 'ok'),
    'reply': ('Reply needed', 'us'), 'confirm': ('Confirm email', 'us'), 'unfinished': ('Not finished', 'us'),
    'noemail': ('No email yet', 'us'),
    'waiting': ('Waiting on them', 'them'),
    'denied': ('Denied', 'no'), 'skipped': ('Skipped', 'off'),
}
TEXT = {'name': 80, 'kind': 40, 'login_url': 500, 'login': 120, 'next_step': 400, 'contact': 300, 'notes': 3000}

D = '2026-12-14'
SEED = [
    # top, name, kind, login_url, login, status, status_at, next_step, contact
    (True, 'Ray Advertising', 'US CPA / pay-per-call', 'https://rayadvertising.everflowclient.io', 'Main email', 'approved', '2026-12-01', 'Log in and pick offers', ''),
    (True, 'MaxBounty', 'US CPA', 'https://affiliates.maxbounty.com/', 'Check which email Chrome saved', 'unfinished', D, "Upload driver's license, front and back", ''),
    (True, 'Digistore24', 'DR marketplace', 'https://www.digistore24.com/en/login', 'Main email', 'noemail', D, 'Nothing in inbox or spam. Re-apply', ''),
    (True, 'BuyGoods', 'DR marketplace', 'https://backoffice.buygoods.com/v2/afflogin', 'Main email', 'denied', '2026-12-11', 'Denied Dec 11. Can appeal by email', 'affiliates@buygoods.com'),
    (True, 'MaxWeb', 'DR marketplace', 'https://affiliates-backoffice.maxweb.com/auth', 'Main email', 'denied', '2026-12-12', 'Denied Dec 12 (approval chat not answered). Can appeal', 'affiliates@maxweb.com'),
    (False, 'Perform[cb]', 'US CPA', 'https://login.performcb.com/auth/login', 'Main email', 'approved', D, 'Log in, request nutra / GLP-1 offers', ''),
    (False, 'AdCombo', 'COD / intl', 'https://www.adcombo.com', 'Main email', 'active', D, 'Log in, message the manager', ''),
    (False, 'NutriProfits', 'COD / intl', 'https://nutriprofits.com', 'Main email', 'approved', D, 'Reply to the manager: how we promote (Dec 4 draft never sent)', 'Account manager (add contact)'),
    (False, 'Webvork', 'COD / intl', 'https://lk.webvork.com/en/auth/login', 'Main email', 'active', '2026-12-07', 'Account is live. Log in, pick offers', ''),
    (False, 'Rubicon Performance', 'Ecom / nutra', '', 'Link comes once the account is live', 'reply', '2026-12-04',
     'Their manager offered GlowLift #1093 (revshare, US, 7.5% CR, $77.61 AOV). Reply yes/no; they open a Telegram group to finish signup', 'Partner success manager (add contact)'),
    (False, 'Slim Crystal Teas (LymphFlow)', 'ClickBank vendor', 'https://getlymphflow.com/aff-th', 'ClickBank ID', 'reply', '2026-12-03',
     'Reply in the same thread: pick 1 offer, CB ID, best traffic method, confirm compliance. 65% front end', 'Affiliate manager (add contact)'),
    (False, 'LeadBit', 'COD / intl', 'https://leadbit.com', 'Main email', 'reply', D, 'Log in, chat with the manager (last signup step)', ''),
    (False, 'Dr.Cash', 'COD / intl', 'https://dr.cash/sign-in/', 'Main email', 'confirm', D, "Click 'Confirm registration' (Nov 27 email)", ''),
    (False, 'Katalys', 'GLP-1 telehealth', 'https://auth.katalys.com/login', 'Main email', 'noemail', D, 'Nothing in inbox or spam. Re-apply', ''),
    (False, 'ShakesPro', 'COD / intl', 'https://shakes.pro', 'Main email', 'noemail', D, 'Nothing in inbox or spam. Re-apply', ''),
    (False, 'Advidi', 'US CPA', 'https://ctrack.advidi.com/', 'Main email', 'noemail', D, 'Nothing in inbox or spam. Re-apply', ''),
    (False, 'MetaCPA', 'COD / intl', 'https://account.metacpa.com/auth/sign-in', 'Main email', 'waiting', D, 'Wait for the manager to reach out', ''),
    (False, 'Awin', 'GLP-1 telehealth', 'https://ui.awin.com', 'Existing account', 'active', D, 'Apply to Coivas, WeightCare, HealSend, HealthRx', ''),
    (False, 'FlexOffers', 'GLP-1 telehealth', 'https://publisherprobeta.flexoffers.com/login', 'Existing account', 'active', D, 'Apply to Willow GLP-1, Bodybuilding Health+', ''),
    (False, 'ClickBank', 'DR marketplace', 'https://accounts.clickbank.com', 'Existing account', 'active', D, '', ''),
    (False, 'JVZoo', 'DR marketplace', 'https://www.jvzoo.com/login', 'Existing account', 'active', D, '', 'JVZoo manager'),
    (False, 'A4D', 'US CPA', 'https://www.a4d.com', '', 'skipped', D, 'Signup link was broken on Nov 27', ''),
]
_ready = False


def setup():
    global _ready
    if _ready:
        return
    db.conn().execute(SCHEMA)
    # claim the flag first, so two fresh servers starting together can't both fill the list
    claim = db.q1("insert into kv (path, data) values ('_system/netapps_seeded', %s) on conflict (path) do nothing returning path",
                  (db.J({'at': datetime.datetime.now(datetime.timezone.utc).isoformat()}),))
    if claim:
        have = db.q1('select count(*) as n from net_apps')
        if not have or not have['n']:
            for top, name, kind, url, login, st, at, nxt, contact in SEED:
                db.q("""insert into net_apps (id, name, kind, login_url, login, status, status_at, next_step, contact, top, created_by)
                        values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'seed')""",
                     ('na_' + secrets.token_hex(6), name, kind, url or None, login or None, st, at, nxt or None, contact or None, top))
    _ready = True


def today():
    return datetime.datetime.now(datetime.timezone.utc).date()


def get(nid):
    setup()
    return db.q1('select * from net_apps where id = %s', (str(nid or ''),)) if re.fullmatch(r'na_[a-f0-9]{12}', str(nid or '')) else None


def clean(p):
    out = {}
    for k, n in TEXT.items():
        if k in p:
            out[k] = str(p.get(k) or '').strip()[:n] or None
    if out.get('login_url') and not re.match(r'^https?://\S+$', out['login_url'], re.I):
        return None, 'The login page must start with https://'
    if 'status' in p:
        if not isinstance(p['status'], str) or p['status'] not in STATUS:
            return None, 'Unknown status'
        out['status'] = p['status']
    if 'top' in p:
        out['top'] = p.get('top') in (True, 'on', 'true', '1', 1)
    if 'name' in out and not out['name']:
        return None, 'Give the network a name'
    return out, None


def create(p, user):
    setup()
    f, err = clean(p)
    if err:
        return {'ok': False, 'error': err}
    if not f.get('name'):
        return {'ok': False, 'error': 'Give the network a name'}
    f.setdefault('status', 'waiting')
    f['status_at'] = today()
    f['id'] = 'na_' + secrets.token_hex(6)
    f['created_by'] = user['email'].lower()
    cols = list(f)
    db.q(f"insert into net_apps ({', '.join(cols)}) values ({', '.join(['%s'] * len(cols))})", tuple(f[c] for c in cols))
    return {'ok': True, 'id': f['id']}


def update(row, p):
    f, err = clean(p)
    if err:
        return {'ok': False, 'error': err}
    if f.get('status') and f['status'] != row['status']:
        f['status_at'] = today()
    if not f:
        return {'ok': True}
    db.q(f"update net_apps set {', '.join(k + ' = %s' for k in f)}, updated_at = now() where id = %s", (*f.values(), row['id']))
    return {'ok': True}


def public(r):
    d = lambda v: v.isoformat() if hasattr(v, 'isoformat') else v
    out = {k: r.get(k) for k in ('id', 'name', 'kind', 'login_url', 'login', 'status', 'next_step', 'contact', 'notes', 'top')}
    out.update({'status_at': d(r.get('status_at')), 'updated_at': d(r.get('updated_at')),
                'label': STATUS.get(r['status'], (r['status'], 'them'))[0], 'group': STATUS.get(r['status'], ('', 'them'))[1]})
    return out


def list_all():
    setup()
    return [public(r) for r in db.q('select * from net_apps order by top desc, name limit 500')]
