#!/usr/bin/env python3
"""Vortex Week Basket — live bot for predicted-stocks-week-01.

Five NYSE sessions (23, 24 early-close, 28, 29, 30 Dec 2026) scored by
annualized MPPM(gamma=10) over daily splits. Gamma 10 punishes variance
and drawdown far harder than it rewards raw return, and a single bad
day poisons the whole week, so this bot is built around capital
preservation first:

- Cash ballast: gross long exposure hard-capped at 18% of equity,
  1.5% tranches, at most two tranches per symbol per session.
- Selective entries: only liquid large caps, only when the day move,
  the last half hour, and price-vs-session-mean all agree upward.
  The second tranche additionally requires the first to be green.
- Tight exits: -0.6% stop, trailing exit arming at +0.8% with a
  0.4% give-back, and a daily-loss circuit breaker that flattens
  everything and stands down for the rest of the session.
- Flat every night: positions are flattened 20 minutes before each
  close (13:00 New York early close on Dec 24 honoured) and the bot
  re-enters fresh the next session, so no overnight gap, holiday, or
  weekend move can hit a daily split.
- Fill floor: if a session produced no entries by 70 minutes before
  the close, the two strongest symbols get one small tranche each so
  the week clears the >=10 window-fills gate without forcing trades
  on normal days.

Execution venue: predicted.gg paper markets (POST /v1/orders). The
venue serves no quotes, so prices come from Yahoo Finance 5-minute
bars. Every race order carries client_order_id "mf1.<commit8>.<n>"
with a monotonic counter persisted across restarts (the venue dedupes
by id, so a retry never double-fills).

Env: CT_API_KEY (required), RACE_COMMIT8 (required),
     PREDICTED_API_URL (default https://api.predicted.gg),
     BOT_STATE (default ./bot-state.json), POLL_SEC (default 60).
The API key is read from the environment only and never committed.
Python 3.13 standard library only.
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

API = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
KEY = os.environ.get("CT_API_KEY", "")
COMMIT8 = os.environ.get("RACE_COMMIT8", "").lower()
STATE_PATH = Path(os.environ.get("BOT_STATE", "bot-state.json"))
POLL_SEC = max(20, int(os.environ.get("POLL_SEC", "60")))

UNIVERSE = ["SPY", "QQQ", "AAPL", "MSFT", "NVDA", "AMZN"]
TRANCHE_FRAC = 0.015          # 1.5% of equity per tranche, max 2/symbol/day
MAX_GROSS_FRAC = 0.18         # cash ballast: never more than 18% deployed
STOP_PCT = -0.006             # per-position stop vs average entry
TRAIL_ARM_PCT = 0.008         # arm trailing exit after +0.8%
TRAIL_GIVEBACK_PCT = 0.004    # exit on a 0.4% give-back from the peak
DAILY_LOSS_LIMIT = -0.0035    # flatten + stand down if the day is -0.35%
ENTRY_DELAY_MIN = 20          # no entries in the first 20 minutes
NO_ENTRY_LAST_MIN = 75        # no new entries in the last 75 minutes
TRANCHE2_AFTER_MIN = 90       # second tranche >=90 min after the first
TRANCHE2_MIN_GREEN = 0.003    # ...and only if tranche one is +0.3% green
FILL_FLOOR_LAST_MIN = 70      # fill-floor entries from 70 min before close
FLATTEN_LAST_MIN = 20         # flatten 20 minutes before every close
EXIT_COOLDOWN_SEC = 600       # never repeat an exit sell within 10 minutes

# NYSE regular sessions inside the race window, UTC (open, close).
# Dec 24 closes early at 13:00 New York time = 18:00Z. Dec 25 and the
# weekend are shut; anything not listed here is not traded.
SESSIONS = {
    "2026-12-23": ((14, 30), (21, 0)),
    "2026-12-24": ((14, 30), (18, 0)),
    "2026-12-28": ((14, 30), (21, 0)),
    "2026-12-29": ((14, 30), (21, 0)),
    "2026-12-30": ((14, 30), (21, 0)),
}


def log(event: str, **fields) -> None:
    print(json.dumps({"ts": datetime.now(timezone.utc).isoformat(),
                      "event": event, **fields}), flush=True)


def http_json(method: str, url: str, body=None, auth: bool = True,
              timeout: int = 20):
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Content-Type": "application/json",
               "Accept": "application/json",
               "User-Agent": "vortex-week-basket/1.0"}
    if auth:
        headers["Authorization"] = f"Bearer {KEY}"
    req = urllib.request.Request(url, data=data, method=method,
                                 headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode())


def api(method: str, path: str, body=None):
    return http_json(method, API + path, body)


def yahoo_bars(symbol: str):
    """Return (last_price, prev_close, closes_5m) or None on feed error."""
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
           "?interval=5m&range=1d&includePrePost=false")
    try:
        doc = http_json("GET", url, auth=False, timeout=15)
        result = doc["chart"]["result"][0]
        meta = result["meta"]
        closes = [float(c) for c in
                  result["indicators"]["quote"][0]["close"] if c]
        if not closes:
            return None
        last = float(meta.get("regularMarketPrice") or closes[-1])
        prev = float(meta.get("chartPreviousClose")
                     or meta.get("previousClose") or last)
        return last, prev, closes
    except Exception as exc:  # feed hiccup: skip this symbol this tick
        log("feed_error", symbol=symbol, error=str(exc)[:200])
        return None


class State:
    """Persisted bot state; per-session fields reset on a new date."""

    def __init__(self):
        self.seq = 0                 # monotonic order counter (tag <n>)
        self.day = ""                # session date the fields below belong to
        self.tranches = {}           # symbol -> tranches placed today
        self.first_entry_ts = {}     # symbol -> epoch of first tranche
        self.peaks = {}              # symbol -> peak mark since entry
        self.last_exit_ts = {}       # symbol -> epoch of last exit sell
        self.day_start_equity = 0.0  # equity at first tick of the session
        self.stood_down = False      # daily-loss circuit breaker tripped
        self.dead = set()            # symbols the venue rejected outright
        if STATE_PATH.exists():
            raw = json.loads(STATE_PATH.read_text())
            self.seq = raw.get("seq", 0)
            self.day = raw.get("day", "")
            self.tranches = raw.get("tranches", {})
            self.first_entry_ts = raw.get("first_entry_ts", {})
            self.peaks = raw.get("peaks", {})
            self.last_exit_ts = raw.get("last_exit_ts", {})
            self.day_start_equity = raw.get("day_start_equity", 0.0)
            self.stood_down = raw.get("stood_down", False)
            self.dead = set(raw.get("dead", []))

    def save(self):
        STATE_PATH.write_text(json.dumps({
            "seq": self.seq, "day": self.day, "tranches": self.tranches,
            "first_entry_ts": self.first_entry_ts, "peaks": self.peaks,
            "last_exit_ts": self.last_exit_ts,
            "day_start_equity": self.day_start_equity,
            "stood_down": self.stood_down,
            "dead": sorted(self.dead)}, indent=1))

    def roll_day(self, today: str, equity: float):
        if self.day != today:
            log("new_session", day=today, prev_day=self.day,
                day_start_equity=round(equity, 2))
            self.day = today
            self.tranches = {}
            self.first_entry_ts = {}
            self.peaks = {}
            self.last_exit_ts = {}
            self.day_start_equity = equity
            self.stood_down = False
            self.save()


def place_order(state: State, symbol: str, side: str,
                notional: float | None = None,
                qty: float | None = None) -> bool:
    state.seq += 1
    cid = f"mf1.{COMMIT8}.{state.seq}"
    body = {"client_order_id": cid, "symbol": symbol,
            "asset_class": "stock", "side": side, "type": "market",
            "time_in_force": "day"}
    if notional is not None:
        body["notional"] = f"{notional:.2f}"
    if qty is not None:
        body["qty"] = f"{qty:.6f}"
    state.save()  # persist seq before sending so a crash never reuses an id
    for attempt in (1, 2):  # same client_order_id: venue dedupes retries
        try:
            accepted = api("POST", "/v1/orders", body)
            order = accepted.get("order", {})
            log("order", cid=cid, symbol=symbol, side=side,
                notional=body.get("notional"), qty=body.get("qty"),
                status=order.get("status"), order_id=order.get("id"))
            return True
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode()[:300]
            log("order_http_error", cid=cid, symbol=symbol, code=exc.code,
                detail=detail, attempt=attempt)
            if exc.code in (400, 404, 422) and "session" not in detail.lower():
                state.dead.add(symbol)
                state.save()
                return False
            if exc.code == 429:
                time.sleep(30)
        except Exception as exc:
            log("order_error", cid=cid, symbol=symbol,
                error=str(exc)[:200], attempt=attempt)
            time.sleep(5)
    return False


def positions() -> dict:
    doc = api("GET", "/v1/positions")
    items = doc.get("items", doc if isinstance(doc, list) else [])
    out = {}
    for p in items:
        qty = float(p.get("qty", 0) or 0)
        if qty:
            out[str(p["symbol"])] = {
                "qty": qty,
                "avg": float(p.get("avg_entry_price")
                             or p.get("average_price") or 0),
                "mark": float(p.get("mark_price") or 0),
            }
    return out


def trend_strength(last: float, prev_close: float, closes: list) -> float:
    """Day move if every trend leg agrees upward, else a negative score.

    Entry needs all three: day move above +0.15%, last half hour
    positive, and price above the session mean of 5-minute closes.
    Returning the day move lets the fill floor rank symbols by it.
    """
    if not prev_close:
        return -1.0
    day_move = last / prev_close - 1
    if day_move < 0.0015:
        return day_move - 1.0
    if len(closes) >= 7 and closes[-7] and last / closes[-7] - 1 <= 0:
        return day_move - 1.0
    if closes and last < sum(closes) / len(closes):
        return day_move - 1.0
    return day_move


def tick(state: State, now: datetime, open_dt: datetime,
         close_dt: datetime) -> None:
    account = api("GET", "/v1/account")
    equity = float(account.get("equity") or 0)
    if equity <= 0:
        log("no_equity", account={k: account.get(k) for k in
                                  ("cash", "equity", "buying_power")})
        return
    state.roll_day(now.date().isoformat(), equity)
    if now < open_dt:
        log("pre_open", equity=round(equity, 2),
            opens=open_dt.isoformat())
        return
    pos = positions()
    gross = sum(p["qty"] * (p["mark"] or p["avg"]) for p in pos.values())

    mins_to_close = (close_dt - now).total_seconds() / 60
    mins_since_open = (now - open_dt).total_seconds() / 60
    flatten = mins_to_close <= FLATTEN_LAST_MIN
    day_pnl = (equity / state.day_start_equity - 1
               if state.day_start_equity else 0.0)
    if not state.stood_down and day_pnl <= DAILY_LOSS_LIMIT:
        state.stood_down = True
        state.save()
        log("circuit_breaker", day_pnl=round(day_pnl, 5))
    log("tick", equity=round(equity, 2), gross=round(gross, 2),
        day_pnl=round(day_pnl, 5), stood_down=state.stood_down,
        positions={s: round(p["qty"], 4) for s, p in pos.items()},
        mins_to_close=round(mins_to_close), flatten=flatten)

    # Price every symbol once; exits and entries share the snapshot.
    quotes = {}
    for symbol in UNIVERSE:
        if symbol not in state.dead:
            bars = yahoo_bars(symbol)
            if bars:
                quotes[symbol] = bars

    # --- exits first: flatten, circuit breaker, stop, trailing ---
    for symbol, held in list(pos.items()):
        if held["qty"] <= 0 or symbol not in quotes:
            continue
        last = quotes[symbol][0]
        entry = held["avg"] or last
        pnl_pct = last / entry - 1 if entry else 0.0
        peak = max(state.peaks.get(symbol, last), last)
        state.peaks[symbol] = peak
        reason = None
        if flatten:
            reason = "flatten_close"
        elif state.stood_down:
            reason = "circuit_breaker"
        elif pnl_pct <= STOP_PCT:
            reason = "stop_loss"
        elif (peak / entry - 1 >= TRAIL_ARM_PCT
              and last / peak - 1 <= -TRAIL_GIVEBACK_PCT):
            reason = "trailing_exit"
        if not reason:
            continue
        # A filled sell can take a tick or two to clear from
        # /v1/positions; without this cooldown the exit would re-sell
        # the same quantity every minute and could flip us short.
        if time.time() - state.last_exit_ts.get(symbol, 0) < EXIT_COOLDOWN_SEC:
            continue
        log("exit_signal", symbol=symbol, reason=reason,
            pnl_pct=round(pnl_pct, 5))
        if place_order(state, symbol, "sell", qty=held["qty"]):
            state.peaks.pop(symbol, None)
            state.last_exit_ts[symbol] = time.time()
            state.save()

    # --- entries ---
    if flatten or state.stood_down:
        return
    if mins_since_open < ENTRY_DELAY_MIN:
        return
    entries_today = sum(state.tranches.values())
    fill_floor = (mins_to_close <= FILL_FLOOR_LAST_MIN
                  and entries_today == 0)
    if mins_to_close <= NO_ENTRY_LAST_MIN and not fill_floor:
        return

    ranked = sorted(
        ((trend_strength(*quotes[s]), s) for s in quotes),
        reverse=True)
    floor_picks = (set([s for _, s in ranked if s not in pos][:2])
                   if fill_floor else set())

    for strength, symbol in ranked:
        placed = state.tranches.get(symbol, 0)
        if placed >= 2:
            continue
        if symbol in pos and placed == 0:
            continue  # leftover position we did not open today: no adding
        notional = equity * TRANCHE_FRAC
        if gross + notional > equity * MAX_GROSS_FRAC:
            continue
        if placed == 1:
            first = state.first_entry_ts.get(symbol, 0)
            if time.time() - first < TRANCHE2_AFTER_MIN * 60:
                continue
            held = pos.get(symbol)
            last = quotes[symbol][0]
            if not held or not held["avg"] \
                    or last / held["avg"] - 1 < TRANCHE2_MIN_GREEN:
                continue
        if strength < 0:
            # Below the trend bar. Only the fill floor may override,
            # only for the two strongest symbols, and only if the day
            # move itself is not deeply negative (strength encodes
            # day_move - 1 when a leg fails, so > -1.01 means the
            # day move is better than -1%).
            if symbol not in floor_picks or strength <= -1.01:
                continue
            log("entry_fill_floor", symbol=symbol,
                strength=round(strength, 5))
        if place_order(state, symbol, "buy", notional=notional):
            state.tranches[symbol] = placed + 1
            state.first_entry_ts.setdefault(symbol, time.time())
            state.peaks[symbol] = quotes[symbol][0]
            gross += notional
            state.save()


def session_window(now: datetime):
    """(open_dt, close_dt) if now is inside a race session, else None.

    The bot also wakes 5 minutes before the open so the first tick
    lands ready, and stays 5 minutes past the close to finish a
    flatten that straddled the bell.
    """
    spec = SESSIONS.get(now.date().isoformat())
    if not spec:
        return None
    (oh, om), (ch, cm) = spec
    open_dt = now.replace(hour=oh, minute=om, second=0, microsecond=0)
    close_dt = now.replace(hour=ch, minute=cm, second=0, microsecond=0)
    if open_dt - timedelta(minutes=5) <= now <= close_dt + timedelta(minutes=5):
        return open_dt, close_dt
    return None


def main() -> int:
    if not KEY or len(COMMIT8) != 8:
        print("CT_API_KEY and RACE_COMMIT8 (8 hex) are required",
              file=sys.stderr)
        return 2
    state = State()
    log("start", universe=UNIVERSE, commit8=COMMIT8, seq=state.seq,
        sessions=sorted(SESSIONS))
    while True:
        now = datetime.now(timezone.utc)
        try:
            window = session_window(now)
            if window:
                tick(state, now, *window)
            else:
                log("waiting_session", utc=now.isoformat())
        except Exception as exc:
            log("tick_error", error=str(exc)[:300])
        time.sleep(POLL_SEC)


if __name__ == "__main__":
    raise SystemExit(main())
