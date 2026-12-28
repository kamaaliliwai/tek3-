#!/usr/bin/env python3
"""Closed-app limit-order fill check (free, GitHub Actions). Holds no positions, numbers or topic names itself.

Both ntfy topic names come from repo secrets (EMPIRE_NTFY_TOPIC = push topic, EMPIRE_STATE_TOPIC = state topic).
The app posts its waiting limit sides to the state topic; this reads the newest state, checks each side's PUBLIC
live price (Polymarket US best bid/ask, ProphetX public odds) and, when the price has reached the limit, pushes
"Order filled (estimated, check book)" once. It never places, changes or confirms an order. Keys it pushed go back
into the state's "sent" list so the app does not push the same estimate again. It prints nothing about the
positions (public repo logs). EMPIRE_TEST=1 sends one TEST push and stops.
"""
import json, os, sys, time, urllib.request

NTFY = 'https://ntfy.sh/'
UA = {'User-Agent': 'Mozilla/5.0', 'Accept': 'application/json'}
PMUS = 'https://gateway.polymarket.us/v1/markets/'
PX = 'https://cash.api.prophetx.co/trade/public/api/v1/events/'


def get(url, accept=None):
    h = dict(UA)
    if accept:
        h['Accept'] = accept
    with urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=20) as r:
        return r.read().decode('utf-8')


def post(topic, body, title='', tags='', prio=''):
    h = {'Content-Type': 'text/plain; charset=utf-8'}
    if title:
        h['Title'] = title
    if tags:
        h['Tags'] = tags
    if prio:
        h['Priority'] = prio
    req = urllib.request.Request(NTFY + topic, data=body.encode('utf-8'), headers=h, method='POST')
    with urllib.request.urlopen(req, timeout=20) as r:
        return 200 <= r.status < 300


def read_state(topic):
    best, sent, latest = None, [], 0
    for line in get(NTFY + topic + '/json?poll=1&since=all', 'application/x-ndjson').splitlines():
        try:
            m = json.loads(line)
            s = json.loads(m.get('message') or '') if m.get('event') == 'message' else None
        except Exception:
            continue
        if not isinstance(s, dict) or s.get('kind') != 'empire-fill-state':
            continue
        for k in s.get('sent') or []:
            if k not in sent:
                sent.append(str(k))
        latest = max(latest, int(s.get('at') or 0))
        if best is None or int(s.get('v') or 0) >= int(best.get('v') or 0):
            best = s
    return best, sent, latest


def cents(p):
    try:
        p = float(p)
    except Exception:
        return None
    return round(p * 1000) / 10 if 0 < p < 1 else None


def pm_price(pm):
    j = json.loads(get(PMUS + urllib.request.quote(pm['s'], safe='') + '/bbo'))
    md = j.get('marketData') or {}
    if md.get('state') and 'OPEN' not in str(md.get('state')).upper():
        return None
    val = lambda o: (o or {}).get('value') if isinstance(o, dict) else o
    if pm.get('l', True):
        return cents(val(md.get('bestAsk')))
    b = cents(val(md.get('bestBid')))
    return None if b is None else round((100 - b) * 10) / 10


def px_price(px):
    j = json.loads(get(PX + str(px['e']) + '/markets'))
    for m in (j.get('data') or {}).get('markets') or []:
        if m.get('type') != 'moneyline' or str(m.get('name', '')).strip().lower() not in ('moneyline', 'match winner', 'winner'):
            continue
        outs, sels = m.get('outcomes') or [], m.get('selections') or []
        i = next((k for k, o in enumerate(outs) if o and o.get('competitorId') == px['c']), -1)
        if i < 0 or i >= len(sels):
            return None
        top = None
        for o in sels[i] or []:
            try:
                n = float(o.get('odds'))
            except Exception:
                continue
            if n != 0 and n > -20000 and (top is None or n > top):
                top = n
        if top is None:
            return None
        p = 100 / (top + 100) if top > 0 else -top / (-top + 100)
        return round(p * 1000) / 10
    return None


def usd(x):
    return '${:,.2f}'.format(float(x))


def main():
    topic, state = os.environ.get('EMPIRE_NTFY_TOPIC', ''), os.environ.get('EMPIRE_STATE_TOPIC', '')
    if not topic or not state:
        print('secrets missing'); sys.exit(1)
    if os.environ.get('EMPIRE_TEST') == '1':
        ok = post(topic, 'TEST\nClosed-app fill check is running on its free schedule. Real ones say "estimated, check book".',
                  'TEST Order filled (estimated, check book)', 'hourglass')
        print('test push', 'sent' if ok else 'failed'); sys.exit(0 if ok else 1)
    best, sent, latest = read_state(state)
    if not best:
        print('ok'); return
    now = int(time.time() * 1000)
    changed = False
    for s in best.get('sides') or []:
        st = int(s.get('st') or 0)
        if st and now > st + 5 * 3600 * 1000:
            continue
        key = 'fill:%s:2:est' % s.get('id')
        if key in sent:
            continue
        try:
            p = pm_price(s['pm']) if s.get('pm') else px_price(s['px']) if s.get('px') else None
        except Exception:
            p = None
        lim = s.get('lim')
        if p is None or lim is None or p > float(lim) + 1e-9:
            continue
        src = 'Polymarket US' if s.get('pm') else 'ProphetX'
        lines = ['TEK side 2: %s @ %s\u00a2 \u00b7 %s' % (s.get('t', ''), lim, s.get('bk', '')),
                 (usd(s['$']) + ' \u00b7 ' if s.get('$') else '') + s.get('m', ''),
                 'Live %s price %s\u00a2 reached your limit while the app was closed: estimated, check book.' % (src, p)]
        if post(topic, '\n'.join(lines), 'Order filled (estimated, check book)', 'hourglass'):
            sent.append(key); changed = True
    if changed or ((best.get('sides') or []) and now - latest > 6 * 3600 * 1000):
        out = dict(best, at=now, by='worker', sent=sent[-40:])
        post(state, json.dumps(out, separators=(',', ':')), 'state')
    print('ok')


if __name__ == '__main__':
    main()
