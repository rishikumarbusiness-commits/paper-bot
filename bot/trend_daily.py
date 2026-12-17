"""Paper bot: daily checker for every concept that was profitable in our backtests (paper money only, no real orders).

Daily Binance candles (close 05:30 IST), 100 coins listed in coins.txt. Backtests: concepts_bt.py, weekly_bt.py, STRATEGY-RESEARCH.md.
Paper account starts at Rs 10,000 (paper_account.json). Sizes follow the current equity:

  TREND  (main)   EMA20 crosses above EMA50 -> BUY. Stop entry - 2 x ATR14 (set once). Exit when EMA20 < EMA50 or stop.
                  Risk 1% of equity -> position value = risk / stop distance.
  SHORT  (weaker) EMA20 crosses below EMA50 -> SHORT. Stop entry + 2 x ATR14. Exit when EMA20 > EMA50 or stop.
                  Half risk: 0.5% of equity.
  RSI2   (weekly) Coin in uptrend (EMA20 > EMA50) AND BTC above its 200-day average, RSI(2) < 10 -> BUY at close.
                  Exit when the close is above the 5-day average. No stop (stops made dip-buying worse in tests),
                  so a small fixed position: 4% of equity.
Rules: at most 2 new trades per day (TREND first, then SHORT, then RSI2); total open position value <= equity (no leverage).
Fees 0.07% per side. A day is processed once (state remembers the last candle), so re-running the same day only reports.

Files: trend_positions.json (open), trend_trades.csv (closed), paper_account.json (cash), paper_equity.csv (daily equity).
Usage: python3 -I trend_daily.py      (testing: DROP_LAST=n pretends today is n days ago; STATE_DIR overrides the folder)
"""
import csv, json, os, urllib.request, datetime as dt

HERE = os.path.dirname(os.path.abspath(__file__))
D = os.environ.get('STATE_DIR', os.path.join(HERE, '..', 'docs', 'data'))
POS_FILE, LOG_FILE = os.path.join(D, 'trend_positions.json'), os.path.join(D, 'trend_trades.csv')
ACC_FILE, EQ_FILE = os.path.join(D, 'paper_account.json'), os.path.join(D, 'paper_equity.csv')
DROP = int(os.environ.get('DROP_LAST', '0'))
# coins.txt: the 100 most traded Binance USDT coins with 1+ year of daily data (no stablecoins / stock tokens), most traded first
COINS = [c.strip() for c in open(os.path.join(HERE, 'coins.txt')) if c.strip()]
MIN_DAYS = 60  # skip a coin with fewer candles than this (EMA 50 needs history)
START_RS = 10000
FEE = 0.0007
MAX_NEW_PER_DAY = 2
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


def ema(x, n):
    a, e, out = 2 / (n + 1), None, []
    for v in x:
        e = v if e is None else a * v + (1 - a) * e; out.append(e)
    return out


def atr(H, L, C, n=14):
    out, a = [], None
    for i in range(len(C)):
        t = H[i] - L[i] if i == 0 else max(H[i] - L[i], abs(H[i] - C[i - 1]), abs(L[i] - C[i - 1]))
        a = t if a is None else (a * (n - 1) + t) / n; out.append(a)
    return out


def rsi(C, n):
    out = [None] * len(C); g = l = 0.0
    for i in range(1, len(C)):
        d = C[i] - C[i - 1]; up, dn = max(d, 0), max(-d, 0)
        if i <= n: g += up / n; l += dn / n
        else: g = (g * (n - 1) + up) / n; l = (l * (n - 1) + dn) / n
        if i >= n: out[i] = 100 if l == 0 else 100 - 100 / (1 + g / l)
    return out


def daily(coin):
    cache = os.environ.get('CACHE_DIR')  # testing only: read saved candles instead of downloading
    if cache:
        k = json.load(open(os.path.join(cache, coin + '.json')))[:-1 - DROP]
    else:
        k, err = None, None
        for host in ('https://api.binance.com', 'https://data-api.binance.vision'):  # 2nd = Binance public market-data mirror
            try:
                url = f'{host}/api/v3/klines?symbol={coin}USDT&interval=1d&limit=400'
                k = json.load(urllib.request.urlopen(url, timeout=30)); break
            except Exception as e:
                err = e
        if k is None: raise err
        k = k[:-1 - DROP]  # drop the candle still forming
    k = k[-399:]  # same window length whether testing or live
    return ([int(x[0]) for x in k], [float(x[2]) for x in k], [float(x[3]) for x in k], [float(x[4]) for x in k])


def fmt(p):
    return f'{p:,.2f}' if p >= 10 else (f'{p:.4f}' if p >= 0.1 else f'{p:.5f}')


def rs(x):
    return f'Rs {x:,.0f}'


def day(t):
    return dt.datetime.fromtimestamp(t / 1000, IST).strftime('%d %b %Y')


def load_json(p, default):
    return json.load(open(p)) if os.path.exists(p) else default


if __name__ == '__main__':
    pos = {k: v for k, v in load_json(POS_FILE, {}).items() if '|' in k and 'rs' in v}
    acc = load_json(ACC_FILE, dict(start=START_RS, realized=0.0, fees=0.0, last_candle=0, trades=0, wins=0))
    data = {}
    errors = []
    for coin in COINS + sorted({k.split('|')[0] for k in pos} - set(COINS)):  # keep tracking open trades even if a coin leaves the list
        try:
            d_ = daily(coin)
            if len(d_[3]) >= MIN_DAYS or any(k.startswith(coin + '|') for k in pos): data[coin] = d_
        except Exception as e: errors.append(f'{coin}: data error {e}')
    if 'BTC' not in data:
        raise SystemExit('BTC data missing: ' + '; '.join(errors))
    candle_t = data['BTC'][0][-1]
    fresh = candle_t > acc['last_candle']  # process each daily candle only once
    bC = data['BTC'][3]
    btc_ok = bC[-1] > sum(bC[-200:]) / 200

    sig, exits, holds, trend_map, cands = [], [], [], [], []
    new_log = not os.path.exists(LOG_FILE) or os.path.getsize(LOG_FILE) == 0
    log = open(LOG_FILE, 'a', newline='') if fresh else None
    if fresh and new_log:
        csv.writer(log).writerow(['coin', 'concept', 'side', 'entry_day', 'entry', 'stop', 'position_rs', 'exit_day', 'exit',
                                  'reason', 'result_pct', 'pnl_rs'])
    last = {}
    rank = {c: i for i, c in enumerate(COINS)}
    for coin, (T, H, L, C) in data.items():
        f, s, A, R2 = ema(C, 20), ema(C, 50), atr(H, L, C), rsi(C, 2)
        s5 = sum(C[-5:]) / 5
        up, up_prev = f[-1] > s[-1], f[-2] > s[-2]
        last[coin] = C[-1]
        trend_map.append(f'{coin}: {"UP" if up else "DOWN"}')
        for key in [k for k in pos if k.startswith(coin + '|')]:
            p = pos[key]; concept = key.split('|')[1]; side = p['side']; reason = None
            if fresh:
                if p.get('stop') and ((side == 1 and L[-1] <= p['stop']) or (side == -1 and H[-1] >= p['stop'])):
                    reason, px = 'STOP', p['stop']
                elif concept == 'TREND' and not up: reason, px = 'TREND EXIT', C[-1]
                elif concept == 'SHORT' and up: reason, px = 'TREND EXIT', C[-1]
                elif concept == 'RSI2' and C[-1] > s5: reason, px = 'ABOVE 5-DAY AVG', C[-1]
            if reason:
                gross = (px / p['entry'] - 1) * side * p['rs']
                fee = FEE * p['rs'] * (1 + px / p['entry'])
                pnl = gross - fee
                acc['realized'] += gross; acc['fees'] += fee; acc['trades'] += 1; acc['wins'] += pnl > 0
                csv.writer(log).writerow([coin, concept, 'LONG' if side == 1 else 'SHORT', p['day'], p['entry'], p.get('stop', ''),
                                          round(p['rs']), day(T[-1]), px, reason, f'{pnl / p["rs"] * 100:+.2f}', f'{pnl:+.0f}'])
                exits.append(f'{concept} {coin}: closed {"long" if side == 1 else "short"} ~{fmt(px)} ({reason}) · bought {fmt(p["entry"])} on {p["day"]} · {pnl:+,.0f} Rs')
                del pos[key]
            else:
                upnl = (C[-1] / p['entry'] - 1) * side * p['rs']
                holds.append(f'{concept} {coin}: {"long" if side == 1 else "short"} {rs(p["rs"])} since {p["day"]} · entry {fmt(p["entry"])}' +
                             (f' · stop {fmt(p["stop"])}' if p.get('stop') else ' · no stop') + f' · now {fmt(C[-1])} ({upnl:+,.0f} Rs)')
        if fresh:
            if up and not up_prev and coin + '|TREND' not in pos:
                stop = C[-1] - 2 * A[-1]; cands.append((0, rank.get(coin, 999), coin, 'TREND', 1, C[-1], stop, (C[-1] - stop) / C[-1], None))
            if not up and up_prev and coin + '|SHORT' not in pos:
                stop = C[-1] + 2 * A[-1]; cands.append((1, rank.get(coin, 999), coin, 'SHORT', -1, C[-1], stop, (stop - C[-1]) / C[-1], None))
            if up and btc_ok and R2[-1] < 10 and coin + '|RSI2' not in pos:
                cands.append((2, rank.get(coin, 999), coin, 'RSI2', 1, C[-1], None, None, s5))

    def equity():
        unreal = sum((last[k.split('|')[0]] / p['entry'] - 1) * p['side'] * p['rs'] for k, p in pos.items() if k.split('|')[0] in last)
        return acc['start'] + acc['realized'] - acc['fees'] + unreal

    skipped = []
    if fresh:
        eq = equity()
        for n, (_, _r, coin, concept, side, px, stop, dist, s5) in enumerate(sorted(cands)):  # ties: most traded coin first
            if n >= MAX_NEW_PER_DAY:
                skipped.append(f'{concept} {coin}'); continue
            if concept == 'TREND': size = 0.01 * eq / dist
            elif concept == 'SHORT': size = 0.005 * eq / dist
            else: size = 0.04 * eq
            room = eq - sum(p['rs'] for p in pos.values())
            size = min(size, room)
            if size < 50:
                skipped.append(f'{concept} {coin} (no free capital)'); continue
            pos[f'{coin}|{concept}'] = dict(side=side, day=day(data[coin][0][-1]), entry=px, stop=stop, rs=size)
            acc['fees'] += 0  # entry fee is counted at exit (both sides)
            if concept == 'RSI2':
                sig.append(f'RSI2 {coin}: BUY ~{fmt(px)} · paper position {rs(size)} · no stop · sell when close > 5-day avg ({fmt(s5)})')
            else:
                sig.append(f'{concept} {coin}: {"BUY" if side == 1 else "SHORT"} ~{fmt(px)} · stop {fmt(stop)} ({dist*100:.1f}% away) · paper position {rs(size)} (risk {rs(size*dist)})')
        acc['last_candle'] = candle_t
        log.close()
        new_eq = not os.path.exists(EQ_FILE)
        with open(EQ_FILE, 'a', newline='') as fh:
            wr = csv.writer(fh)
            if new_eq: wr.writerow(['day', 'equity_rs', 'open_positions', 'closed_trades', 'wins'])
            wr.writerow([day(candle_t), round(equity()), len(pos), acc['trades'], acc['wins']])
        json.dump(pos, open(POS_FILE, 'w'), indent=1)
        json.dump(acc, open(ACC_FILE, 'w'), indent=1)

    eq = equity()
    with open(os.path.join(D, 'paper_positions.csv'), 'w', newline='') as fh:  # open positions marked to today's close
        wr = csv.writer(fh)
        wr.writerow(['coin', 'concept', 'side', 'entry_day', 'entry', 'stop', 'position_rs', 'last_price', 'open_pnl_rs'])
        for k, p in sorted(pos.items()):
            c = k.split('|')[0]; now = last.get(c, p['entry'])
            wr.writerow([c, k.split('|')[1], 'LONG' if p['side'] == 1 else 'SHORT', p['day'], p['entry'], p.get('stop') or '',
                         round(p['rs']), now, round((now / p['entry'] - 1) * p['side'] * p['rs'])])
    print(f'daily candle:{day(candle_t)} (closed 05:30 IST next day)' + ('' if fresh else ' · already processed, report only'))
    for title, rows in (('NEW PAPER TRADE', sig), ('CLOSED', exits), ('HOLDING', holds)):
        print(f'== {title} ({len(rows)})')
        for r in rows: print('  ' + r)
    if skipped: print('== SKIPPED (max 2 a day / capital): ' + ', '.join(skipped))
    ups = sum(1 for x in trend_map if x.endswith('UP'))
    print(f'== TREND MAP: {ups} up / {len(trend_map) - ups} down · ' + ', '.join(trend_map))
    print(f'== BTC above 200-day average (dip buys allowed): {"YES" if btc_ok else "NO"}')
    wr_ = f'{100 * acc["wins"] / acc["trades"]:.0f}%' if acc['trades'] else '-'
    print(f'== PAPER ACCOUNT: equity {rs(eq)} (start {rs(acc["start"])}, {100 * (eq / acc["start"] - 1):+.1f}%) · '
          f'closed trades {acc["trades"]}, win rate {wr_} · fees paid {rs(acc["fees"])}')
    for e in errors: print('  ' + e)
