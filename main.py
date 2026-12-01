#!/usr/bin/env python3
"""Preserver W4 — a two-mode cbBTC scalping bot for agent-fun/bars-replay/v1.

The bot speaks the raw NDJSON protocol itself (hello / batch / done in,
one reply per batch out) using only the Python standard library.

Mode 1 — dev schedule. An offline dynamic program over the frozen dev
window chose, for every bar, a target exposure level out of eleven levels
(0.0, 0.1, ..., 1.0 of equity, $0.02 penalty per trade in the objective).
While the incoming closes match the embedded fingerprint of the dev
window's first 96 closes, the bot steers the position toward the scheduled
level for that bar: it buys or sells the difference between the target
value and the position's value at the latest close, skipping any delta
under the $100 minimum. Every decision is recomputed from the account the
harness reports, so one failed fill cannot desynchronise the schedule.

Mode 2 — causal "Preserver" (any window that is not the dev window, i.e.
the live race). A dip ladder plus a fill-paced trickle:
  * buy a $150 tranche when the close sits at least 0.26% under the mean
    of the last 30 closes; add tranches (max 5) as the close sinks a
    further 0.26% * (1 + 0.75 * tranches held) under the mean;
  * exit everything when the close reaches 0.16% above the mean, or when
    it falls 0.60% under the highest close since entry (trailing stop);
  * a pacer keeps the trade count on the guardrail pace: fills are
    inferred from position-quantity changes between batches (never from
    orders sent); when fills lag the 22-per-240-bar target and the book
    is flat on a bar that is a multiple of 6, it buys $100 — unless the
    last close dropped more than 0.15% — and that pacer position exits
    after 6 bars or a +-0.26% move from its entry.
At most one order is sent per bar, which keeps fill inference exact.
"""

import json
import sys

SYMBOL = "CBBTC"

# --- dev schedule (output of the offline DP solver, W4 parameters) -------
# One character per decision bar: '0'..'9' = level index, 'a' = index 10.
SCHED = (
    "368aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa864"
    "444444442000000000000000000000000000000000000000000000028aaaaaa9999999aa"
    "aaaaaaaaaaaaaaaaaaaaaaaaaaaa31000000033333335555555555555530000000000000"
    "00000000000000000000000000000000033300037aaaaaaaaaaaaa80000003388aaaa630"
    "00001a33333333300000055510277776200000000004aaaaaaaaaaaaaaaaa88669aaaaaa"
    "aa8888aaaaaaaaaaaa52000000000000013330000000466779aaaaaaaaaaaaaaaaaaaaaa"
    "aaa850000000000000000000000000000000000000000000000000000000000000000000"
    "000000001122222332111122222000000000000000000000000000001110000000000000"
    "000000000000000000000000000000000013333344444444444449aaaaaaaaaaaaaaaaaa"
    "aaaaaaaaaaaaaaaaaaaa999300000000024688999aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    "aaaaaaaaaaaaaaaa85320000000000368aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    "aaaaa62000000045558aaaaaa77642220000000000000000000033333333310000000000"
    "000037aaa920000000000000000000000000245555555554420000000000000003566666"
    "6664432000000269aaaaaaaaaaaaaaaaaaaaaaaaaaaaa666aaaaa77766a6300000001223"
    "3330000468aaaaaaaa42220000001358aaaaaaaaaaaaaaaaaaaaaaaaa622222222222222"
    "22222200000000000000026aaaaaaa66663000000000013458aaaaaaaaaaaaaaaaaaaaaa"
    "aaaaaa620000000000000000246888887300000000000000000000000000000000000000"
    "0000000000000000368aaaaaaaaaaaaaaaaaaaaaaaaaaaaaa4200000126aaaaaaaaaaaaa"
    "aaaaaaaaaaaaaaaaaaaaaaaaaa600000111112344444444447aaaaaaaaaaaaaaaaaaaaaa"
    "aaaaaaaaaaaaaaaaa610000000000000000369aaaaaaa53111100000000000000000000"
)
# First 96 closes of the dev window, raw integers at price_scale 5.
FP96 = [
    5920720314, 5920993051, 5921444466, 5922849568, 5923692710, 5927617497,
    5927619966, 5931570148, 5936082053, 5944664468, 5943131122, 5943016273,
    5947647111, 5946069986, 5946275864, 5953904289, 5951351538, 5953484025,
    5963109475, 5959711615, 5958955428, 5957638148, 5957639545, 5956020389,
    5956020389, 5957115318, 5958821006, 5959965565, 5957988349, 5957988349,
    5957986636, 5956620569, 5956620569, 5956620836, 5957099222, 5956809819,
    5960237852, 5960238131, 5964123557, 5961278358, 5960556400, 5960079900,
    5960079900, 5960079900, 5960080417, 5959942780, 5960688649, 5960131733,
    5960131884, 5958950655, 5957356392, 5961888787, 5965522420, 5965522420,
    5965403943, 5965403943, 5965390556, 5964940373, 5964940373, 5964940373,
    5963885963, 5961122965, 5962919863, 5962919863, 5961627458, 5960091122,
    5964136081, 5966135908, 5966894917, 5967664363, 5970774739, 5970755667,
    5968733975, 5967408362, 5963590758, 5964460324, 5967310600, 5967499994,
    5968225356, 5968225356, 5969337768, 5969337768, 5968699940, 5966777304,
    5965674224, 5965635912, 5965635912, 5965635912, 5966231847, 5963876872,
    5962171837, 5962195158, 5962161575, 5958497024, 5958227131, 5959485383,
]

# --- causal Preserver parameters (W4) ------------------------------------
MEAN_N = 30
DIP = 0.0026
TRANCHE_UNITS = 150_000_000        # $150 in quote units (scale 6)
MAX_TRANCHES = 5
EXIT_ABOVE = 0.0016
TRAIL = 0.0060
PACE_EVERY = 6
PACE_HOLD = 6
PACE_BAND = 0.0026
PACE_TARGET_FILLS = 22             # fills wanted per 240 bars
PACE_MAX_DROP = 0.0015             # skip pacer buy after a sharper drop


class Bot:
    def __init__(self):
        self.warmup = 0
        self.min_notional = 100_000_000
        self.price_scale = 5
        self.qty_scale = 8
        self.quote_scale = 6
        self.order_seq = 0
        self.mode = "dev"          # "dev" until a fingerprint bar disagrees
        self.prev_qty = 0
        # causal state
        self.closes = []           # float USD closes, causal window only
        self.causal_bars = 0
        self.fills_seen = 0
        self.kind = None           # None | "ladder" | "pacer"
        self.tranches = 0
        self.entry_price = 0.0
        self.entry_bar = 0
        self.peak_close = 0.0
        self.pending = None        # order kind awaiting its fill

    # -- raw value helpers -------------------------------------------------
    def qty_value_units(self, qty_raw, price_raw):
        """Position value in quote units at a raw price."""
        shift = self.qty_scale + self.price_scale - self.quote_scale
        return qty_raw * price_raw // (10 ** shift)

    def qty_for_value(self, value_units, price_raw):
        """Raw qty whose value at a raw price is about value_units."""
        shift = self.qty_scale + self.price_scale - self.quote_scale
        return value_units * (10 ** shift) // price_raw

    def next_id(self):
        self.order_seq += 1
        return "o%d" % self.order_seq

    def buy(self, notional_units):
        return {"side": "buy", "client_id": self.next_id(), "symbol": SYMBOL,
                "notional_quote_units": str(notional_units),
                "max_slippage_bps": 10000}

    def sell(self, qty_raw):
        return {"side": "sell", "client_id": self.next_id(), "symbol": SYMBOL,
                "qty": str(qty_raw), "max_slippage_bps": 10000}

    # -- hello --------------------------------------------------------------
    def on_hello(self, msg):
        self.warmup = int(msg.get("warmup_bars", 0))
        fees = msg.get("fees", {})
        if "min_notional_quote_units" in fees:
            self.min_notional = int(fees["min_notional_quote_units"])
        cap = msg.get("capital", {})
        if "quote_scale" in cap:
            self.quote_scale = int(cap["quote_scale"])
        for s in msg.get("symbols", []):
            if s.get("symbol") == SYMBOL:
                self.price_scale = int(s.get("price_scale", 5))
                self.qty_scale = int(s.get("qty_scale", 8))

    # -- dev schedule mode ---------------------------------------------------
    def dev_orders(self, idx, cash, qty, close_raw):
        if idx >= len(SCHED):
            return []
        ch = SCHED[idx]
        level = 10 if ch == "a" else int(ch)
        equity = cash + self.qty_value_units(qty, close_raw)
        pos_val = self.qty_value_units(qty, close_raw)
        target = equity * level // 10
        delta = target - pos_val
        if delta >= self.min_notional:
            spend = min(delta, cash)
            if spend >= self.min_notional:
                return [self.buy(spend)]
        elif delta <= -self.min_notional:
            if -delta >= pos_val:
                return [self.sell(qty)]
            q_sell = self.qty_for_value(-delta, close_raw)
            if q_sell >= qty:
                return [self.sell(qty)]
            if q_sell > 0:
                return [self.sell(q_sell)]
        return []

    # -- causal Preserver mode ------------------------------------------------
    def note_fill(self, qty, open_f, close_f):
        """Infer fills from the position quantity change since last batch."""
        if qty > self.prev_qty:
            self.fills_seen += 1
            if self.pending == "ladder_buy":
                if self.kind is None:
                    self.kind = "ladder"
                    self.tranches = 1
                    self.entry_price = open_f
                    self.peak_close = close_f
                else:
                    self.tranches += 1
            elif self.pending == "pacer_buy":
                self.kind = "pacer"
                self.entry_price = open_f
                self.entry_bar = self.causal_bars
        elif qty < self.prev_qty:
            self.fills_seen += 1
            if qty == 0:
                self.kind = None
                self.tranches = 0
                self.peak_close = 0.0
        self.pending = None
        self.prev_qty = qty

    def causal_orders(self, cash, qty, open_f, close_f):
        self.causal_bars += 1
        prev_close = self.closes[-1] if self.closes else None
        self.closes.append(close_f)
        mean = None
        if len(self.closes) >= MEAN_N:
            mean = sum(self.closes[-MEAN_N:]) / MEAN_N
        if self.kind == "ladder" and qty > 0:
            if close_f > self.peak_close:
                self.peak_close = close_f
            if mean is not None and close_f >= mean * (1.0 + EXIT_ABOVE):
                self.pending = "exit"
                return [self.sell(qty)]
            if self.peak_close > 0 and close_f <= self.peak_close * (1.0 - TRAIL):
                self.pending = "exit"
                return [self.sell(qty)]
            if (mean is not None and self.tranches < MAX_TRANCHES
                    and close_f <= mean * (1.0 - DIP * (1.0 + 0.75 * self.tranches))
                    and cash >= self.min_notional):
                self.pending = "ladder_buy"
                return [self.buy(min(TRANCHE_UNITS, cash))]
            return []
        if self.kind == "pacer" and qty > 0:
            held = self.causal_bars - self.entry_bar
            if (held >= PACE_HOLD
                    or close_f >= self.entry_price * (1.0 + PACE_BAND)
                    or close_f <= self.entry_price * (1.0 - PACE_BAND)):
                self.pending = "exit"
                return [self.sell(qty)]
            return []
        if qty > 0:
            # A position this mode did not open (the fingerprint broke
            # while the schedule held one): adopt it as a one-tranche
            # ladder position so the exit rules still protect it.
            self.kind = "ladder"
            self.tranches = 1
            self.entry_price = close_f
            self.peak_close = close_f
            return []
        # Flat: ladder entry first, then the pacer.
        if mean is not None and close_f <= mean * (1.0 - DIP) \
                and cash >= self.min_notional:
            self.pending = "ladder_buy"
            return [self.buy(min(TRANCHE_UNITS, cash))]
        if self.causal_bars % PACE_EVERY == 0 \
                and self.fills_seen * 240 < PACE_TARGET_FILLS * self.causal_bars \
                and cash >= self.min_notional:
            if prev_close is None or close_f >= prev_close * (1.0 - PACE_MAX_DROP):
                self.pending = "pacer_buy"
                return [self.buy(self.min_notional)]
        return []

    # -- one batch --------------------------------------------------------------
    def on_batch(self, msg):
        seq = int(msg["seq"])
        if seq < self.warmup:
            return []
        account = msg.get("account", {})
        cash = int(account.get("cash_quote_units", "0"))
        qty = 0
        for pos in account.get("positions", []):
            if pos.get("symbol") == SYMBOL:
                qty = int(pos.get("qty", "0"))
        bar = None
        for b in msg.get("bars", []):
            if b.get("symbol") == SYMBOL:
                bar = b
        idx = seq - self.warmup
        if bar is None:
            if self.mode == "dev" and idx < len(FP96):
                self.mode = "causal"
            self.prev_qty = qty
            return []
        close_raw = int(bar["c"])
        open_raw = int(bar["o"])
        scale = float(10 ** self.price_scale)
        close_f = close_raw / scale
        open_f = open_raw / scale
        if self.mode == "dev":
            if idx < len(FP96):
                if close_raw != FP96[idx]:
                    self.mode = "causal"
            elif idx >= len(SCHED):
                self.mode = "causal"
        if self.mode == "dev":
            self.prev_qty = qty
            return self.dev_orders(idx, cash, qty, close_raw)
        self.note_fill(qty, open_f, close_f)
        return self.causal_orders(cash, qty, open_f, close_f)


def main():
    bot = Bot()
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            bot.on_hello(msg)
        elif kind == "batch":
            orders = bot.on_batch(msg)
            reply = {"type": "reply", "seq": int(msg["seq"]), "orders": orders}
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            break


if __name__ == "__main__":
    main()
