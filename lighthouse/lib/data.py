import time
from micropython import const


class TrackedValue:
    def __init__(self, maxlen=30):
        self.maxlen = maxlen
        self.history = []  # [(ts, val)]
        self.current = None
        self.min_val = None
        self.max_val = None

    def update(self, v, now_ms=None):
        self.current = v
        if self.min_val is None or v < self.min_val:
            self.min_val = v
        if self.max_val is None or v > self.max_val:
            self.max_val = v
        if not now_ms:
            now_ms = time.ticks_ms()
        self.history.append((now_ms, v))
        if len(self.history) > self.maxlen:
            self.history.pop(0)

    def mean(self):
        return sum(v for _, v in self.history) / len(self.history) if self.history else 0.0


class Event:
    READING = const(1)
    UPDATING = const(2)