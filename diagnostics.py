"""JBD read-only extensions and statistics. No BLE dependencies."""
from datetime import date
import statistics
import struct

from charge import MAX_STEP_S

# Historical counts in register 0xAA are NOT in the order of the active mask.
COUNTER_BITS = (10, 8, 9, 0, 1, 4, 5, 6, 7, 2, 3)
EXTRA = {0x05: "hardware", 0xAA: "counters", 0xA0: "manufacturer"}


def production_date(word):
    try:
        return date(2000 + (word >> 9), (word >> 5) & 15, word & 31).isoformat()
    except ValueError:
        return None


def decode_extra(register, payload):
    if register not in EXTRA:
        raise ValueError("Неизвестный регистр")
    if register == 0xAA:
        if len(payload) < 22 or len(payload) % 2:
            raise ValueError("Неизвестный формат счётчиков")
        values = struct.unpack_from(">11H", payload)
        if all(v == 65535 for v in values):
            raise ValueError("Счётчики недоступны")
        return {str(k): (v if v != 65535 else None) for k, v in zip(COUNTER_BITS, values)}
    if payload and payload[0] == len(payload) - 1 and (register == 0xA0 or payload[0] < 32):
        payload = payload[1:]
    payload = payload.rstrip(b"\x00\xff ")
    if not 1 <= len(payload) <= 64:
        raise ValueError("Нет строки")
    value = payload.decode("gb18030").strip()
    if not value or not value.isprintable():
        raise ValueError("Нет строки")
    return value


def new_channel(value):
    return {"start": value, "low": value, "high": value, "seen": 0}


def observe(channel, value):
    if value is None:
        return
    if not channel["seen"]:
        channel.update(start=value, low=value, high=value)
    channel["low"] = min(channel["low"], value)
    channel["high"] = max(channel["high"], value)
    channel["seen"] += 1


class Session:
    """Full-rate statistics. Samples on opposite sides of a gap are never integrated."""
    def __init__(self):
        self.previous = None
        self.groups = []
        self.sensors = []
        self.samples = 0
        self.seconds = self.ah_in = self.ah_out = self.wh_in = self.wh_out = 0.
        self.interruptions = 0
        self.protections = [0] * 16
        self.extrema = {key: new_channel(None) for key in ("v", "a", "w", "spread", "soc")}
        self.balance_time = 0.

    def gap(self):
        if self.previous is not None:
            self.interruptions += 1
        self.previous = None

    def update(self, sample, details):
        t, (v, a, soc, _, mask, _, temps), cells, spread, _, drops, *_ = sample
        balance = details.get("balance", 0)
        if len(cells) != len(self.groups):
            if self.groups:
                self.__init__()
            self.groups = [dict(new_channel(mv), balanced=0., switches=0, lowest=0, highest=0,
                                max_drop=None, worst_delta=0) for mv in cells]
        if len(self.sensors) != len(temps):
            self.sensors = [new_channel(x) for x in temps]
        for ntc, value in zip(self.sensors, temps):
            observe(ntc, value)
        for key, value in zip(("v", "a", "w", "spread", "soc"), (v, a, v*a, spread, soc)):
            observe(self.extrema[key], value)
        if self.previous and not 0 < t - self.previous[0] <= MAX_STEP_S:
            self.gap()
        last_balance = 0
        dt = 0
        if self.previous:
            ts, last_v, last_a, last_balance, last_mask = self.previous
            dt = t - ts
            self.seconds += dt
            if last_balance:
                self.balance_time += dt
            if last_a * a >= 0:
                delta = (last_a + a) * dt / 7200
                energy = (last_a * last_v + a * v) * dt / 7200
                self.ah_in += max(delta, 0.)
                self.ah_out += max(-delta, 0.)
                self.wh_in += max(energy, 0.)
                self.wh_out += max(-energy, 0.)
            for bit in range(16):
                if mask & ~last_mask & (1 << bit):
                    self.protections[bit] += 1
        self.previous = (t, v, a, balance, mask)
        self.samples += 1
        median = statistics.median(cells)
        low, high = min(cells), max(cells)
        for i, (group, mv) in enumerate(zip(self.groups, cells)):
            observe(group, mv)
            group["lowest"] += int(mv == low and low != high)
            group["highest"] += int(mv == high and low != high)
            if last_balance & (1 << i):
                group["balanced"] += dt
            if dt and balance & ~last_balance & (1 << i):
                group["switches"] += 1
            if drops:
                group["max_drop"] = max(group["max_drop"] or 0, drops[i])
            if abs(mv - median) > abs(group["worst_delta"]):
                group["worst_delta"] = mv - median
        return self.snapshot()

    def snapshot(self):
        # Never pass live mutable lists to the HTTP thread.
        return {
            "samples": self.samples, "seconds": round(self.seconds, 1),
            "gaps": self.interruptions, "balance_time": round(self.balance_time, 2),
            "wh_in": round(self.wh_in, 4), "wh_out": round(self.wh_out, 4),
            "ah_in": round(self.ah_in, 5), "ah_out": round(self.ah_out, 5),
            "trips": self.protections.copy(),
            "channels": {key: d.copy() for key, d in self.extrema.items()},
            "groups": [dict(g, balanced=round(g["balanced"], 2)) for g in self.groups],
            "sensors": [s.copy() for s in self.sensors],
        }
