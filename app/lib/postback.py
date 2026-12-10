"""Network postbacks (JVZoo sales, checkout starts) and lander buy-button clicks -> events table."""
import os, re, hmac
from . import db, abtest

PACKS = {'446243': '2 Bottles', '446537': '2 Pack', '447307': '3 Pack', '447309': '6 Pack', '451967': '2 Bottles',
         '451969': '3 Bottles', '451971': '6 Bottles', '457697': '3 Bottles Upsell', '457713': '6 Bottles Upsell',
         '453339': '2 Bottles', '453343': '3 Bottles', '453345': '6 Bottles'}


def clean(v):
    """Empty strings and unfilled macros like {fbclid} become None."""
    if v is None:
        return None
    s = str(v).strip()
    if not s or (s.startswith('{') and s.endswith('}')):
        return None
    return s[:500]


def money(v):
    s = clean(v)
    if s is None:
        return None
    s = re.sub(r'[^0-9.\-]', '', s)
    try:
        return float(s) if s else None
    except ValueError:
        return None


def key_ok(given):
    """The key from Settings, or any key listed in the POSTBACK_KEYS env var (comma-separated; e.g. the key
    the landing pages and JVZoo already use from the old tracker)."""
    if not given:
        return False
    pb = db.kv_data('private/postback') or {}
    keys = [pb.get('key')] + [k.strip() for k in os.environ.get('POSTBACK_KEYS', '').split(',')]
    return any(k and hmac.compare_digest(str(given), k) for k in keys)


def handle(params, forced_network=None):
    """Returns (status, body)."""
    if not key_ok(params.get('key')):
        return 401, {'ok': False}
    if params.get('ping') == '1':
        return 200, {'ok': True, 'ping': True}
    p = lambda k: clean(params.get(k))
    network = (forced_network or p('network') or 'jvzoo').lower()[:50]
    product_id = p('product_id')
    offers = db.q('select key, offer, network, product_ids from offers')
    hit = None
    if product_id:
        hit = next((o for o in offers if (o['network'] or 'jvzoo') == network and product_id in [str(x) for x in (o['product_ids'] or [])]), None)
    if not hit and p('offer'):
        hit = next((o for o in offers if o['key'] == p('offer')), None)
    typ = p('type')
    event = (p('event') or 'purchase').lower()[:30]
    if network == 'clickbank':
        # ClickBank S2S postback: {event_type} = order_impression | purchase | upsell | add_payment_info
        cb = {'order_impression': 'initiated', 'purchase': 'purchase', 'upsell': 'purchase', 'sale': 'purchase', 'add_payment_info': None}
        if event in cb:
            if cb[event] is None:
                return 200, {'ok': True, 'ignored': event}
            typ = typ or ('UPSELL' if event == 'upsell' else 'SALE' if cb[event] == 'purchase' else None)
            event = cb[event]
    if network == 'hwaffiliate':
        # H&W Hub JSON postback (fields we ask for in its Field mapping): status = Sale status, type = Sale type, ab = UTM term
        st = (p('status') or '').lower().strip()
        words = set(re.findall(r'[a-z]+', st))
        if words & {'refund', 'refunded', 'chargeback', 'chargedback', 'reembolso', 'reembolsado', 'estornado', 'estorno'}:
            event, typ = 'purchase', 'RFND'  # same shape as JVZoo/ClickBank refunds, so totals subtract it
        elif st and (words & {'unpaid', 'not', 'pending', 'canceled', 'cancelled', 'failed', 'refused', 'incomplete'} or not words & {'paid', 'approved', 'completed', 'complete', 'aprovado', 'pago', 'success'}):
            return 200, {'ok': True, 'ignored': st[:40]}
        else:
            event, typ = 'purchase', ('UPSELL' if 'upsell' in (p('type') or '').lower() else 'SALE')
    raw = {k: str(v)[:500] for k, v in params.items() if k != 'key'}
    abtest.setup()
    tid, variant = abtest.parse_tid(p('tid'))
    utm_content, v2 = abtest.parse_tid(p('utm_content'))
    variant = variant or v2
    ab = p('ab')
    if ab and abtest.CODE_RE.match(ab):
        variant = ab
    try:
        db.q("""insert into events (network, event, transaction_type, transaction_id, product_id, product_name, product_key, offer, pack,
                                    amount, commission, currency, tid, fbclid, utm_source, utm_campaign, utm_content, country, is_test, raw, variant)
                values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
             (network, event, typ.upper() if typ else None, p('txn'), product_id, p('product_name'),
              hit['key'] if hit else None, (hit['offer'] if hit else None) or 'Unknown', PACKS.get(product_id or ''),
              money(params.get('amount')), money(params.get('commission')), p('currency'), tid, p('fbclid'),
              p('utm_source'), p('utm_campaign'), utm_content, p('country'), p('test') == '1', db.J(raw), variant))
    except Exception as e:
        if 'events_txn_uq' in str(e) or 'duplicate key' in str(e):
            return 200, {'ok': True, 'duplicate': True}
        return 200, {'ok': True, 'stored': False}
    return 200, {'ok': True}
