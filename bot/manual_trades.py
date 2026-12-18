"""Paper tracker for hand-picked orders (Indian shares etc.) that TradingView paper trading cannot take.

Reads docs/data/manual_orders.json (BUY STOP orders with stop and target), replays every completed daily
candle since the order was placed, and writes docs/data/manual_trades.csv with each order's state:
PENDING -> OPEN (high reached the trigger) -> CLOSED (stop or target hit), or EXPIRED (not triggered in time).
Stateless: the whole history is recomputed each run from Yahoo Finance daily candles. Paper only, no orders.
Fills: gap opens fill at the open; if stop and target fall in the same candle the stop is assumed first.
"""
import csv, datetime as dt, json, os, urllib.parse, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
D = os.environ.get('STATE_DIR', os.path.join(HERE, '..', 'docs', 'data'))
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
FEE = 0.001  # ~0.1% a side for delivery trades (brokerage, STT, charges), rough


def candles(sym, since):
    url = f'https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(sym)}?range=6mo&interval=1d'
    d = json.load(urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'}), timeout=30))['chart']['result'][0]
    q = d['indicators']['quote'][0]
    now = dt.datetime.now(IST)
    out = []
    for t, o, h, l, c in zip(d['timestamp'], q['open'], q['high'], q['low'], q['close']):
        if None in (o, h, l, c): continue
        day = dt.datetime.fromtimestamp(t, IST).date()
        if day == now.date() and now.time() < dt.time(15, 45): continue  # today's candle is still forming
        if day >= since: out.append((day, o, h, l, c))
    return out


def replay(o, bars):
    st = dict(status='PENDING', fill_day='', fill=None, exit_day='', exit=None, reason='', last=bars[-1][4] if bars else None)
    for n, (day, op, hi, lo, cl) in enumerate(bars):
        if st['status'] == 'PENDING':
            if n >= o.get('expires_days', 10):
                st['status'] = 'EXPIRED'; break
            if hi >= o['trigger']:
                st.update(status='OPEN', fill_day=str(day), fill=max(op, o['trigger']))
            else:
                continue
        if st['status'] == 'OPEN':
            if lo <= o['stop']:
                st.update(status='CLOSED', exit_day=str(day), exit=min(op, o['stop']) if st['fill_day'] != str(day) else o['stop'], reason='STOP'); break
            if hi >= o['target']:
                st.update(status='CLOSED', exit_day=str(day), exit=max(op, o['target']) if st['fill_day'] != str(day) else o['target'], reason='TARGET'); break
    return st


if __name__ == '__main__':
    orders = json.load(open(os.path.join(D, 'manual_orders.json')))
    rows, report = [], []
    for o in orders:
        try:
            bars = candles(o['yahoo'], dt.date.fromisoformat(o['placed']))
        except Exception as e:
            report.append(f"{o['symbol']}: data error {e}"); continue
        st = replay(o, bars)
        qty = o['qty']; pnl = ''
        if st['status'] == 'OPEN' and st['last']:
            pnl = round((st['last'] - st['fill']) * qty - FEE * st['fill'] * qty)
        if st['status'] == 'CLOSED':
            pnl = round((st['exit'] - st['fill']) * qty - FEE * qty * (st['fill'] + st['exit']))
        rows.append([o['symbol'], o['type'], o['trigger'], o['stop'], o['target'], qty, o['placed'], st['status'], st['fill_day'],
                     st['fill'] and round(st['fill'], 2), st['exit_day'], st['exit'] and round(st['exit'], 2), st['reason'],
                     st['last'] and round(st['last'], 2), pnl])
        report.append(f"{o['symbol']}: {st['status']}" + (f" · bought {st['fill']:.2f} on {st['fill_day']}" if st['fill'] else f" · waiting for {o['trigger']}") +
                      (f" · sold {st['exit']:.2f} ({st['reason']}) on {st['exit_day']}" if st['exit'] else '') + (f" · P&L Rs {pnl:+,}" if pnl != '' else '') +
                      (f" · last close {st['last']:.2f}" if st['last'] else ''))
    with open(os.path.join(D, 'manual_trades.csv'), 'w', newline='') as fh:
        w = csv.writer(fh)
        w.writerow(['symbol', 'type', 'trigger', 'stop', 'target', 'qty', 'placed', 'status', 'fill_day', 'fill', 'exit_day', 'exit', 'reason', 'last', 'pnl_rs'])
        w.writerows(rows)
    print(f'== SHARES PAPER ORDERS ({len(rows)})')
    for r in report: print('  ' + r)
