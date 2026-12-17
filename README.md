# Paper bot (paper money only)

A daily crypto paper-trading bot. It places **no real orders** and holds no keys: it reads public Binance daily
candles, applies three backtested rules to a Rs 10,000 paper account, and publishes the result as a web page.

- `bot/trend_daily.py` — the bot (rules are in its docstring).
- `docs/data/` — the paper account: equity log, open and closed trades, today's report.
- `docs/index.html` — the dashboard (GitHub Pages, from the `docs` folder).
- `.github/workflows/daily.yml` — runs the bot every day at 09:00 IST, commits the new state, and opens an issue
  when a paper trade opens or closes (the GitHub mobile app then sends a notification).

Information only, not investment advice. सिर्फ़ जानकारी, गारंटी नहीं।
