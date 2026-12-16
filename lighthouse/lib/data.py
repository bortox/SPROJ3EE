import array
import gc
import os
import time
import ujson

import asyncio


LEVELS = ("INFO", "WARN", "ERROR")
_EPOCH_OFFSET = 946684800 if time.gmtime(0)[0] == 2000 else 0


def now_epoch_s() -> int:
    """Return current Unix timestamp in seconds (hardware RTC backed)."""
    return int(time.time()) + _EPOCH_OFFSET


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


_HISTORY_CHUNK = 512
_FLUSH_YIELD_LINES = 64


def _new_array(typecode, length):
    """Allocate a zero-filled typed array without a large Python list.

    MicroPython accepts a bytes buffer as the initial contents of array.array;
    CPython needs the list fallback (useful for desktop unit tests).
    """
    try:
        return array.array(typecode, bytes(length * 4))
    except TypeError:
        return array.array(typecode, [0]) * length


def _slice_indices(key, length):
    """Resolve a slice into a range without relying on CPython's slice.indices."""
    step = key.step if key.step is not None else 1
    if step == 0:
        raise ValueError("slice step cannot be zero")
    if step > 0:
        if key.start is None:
            start = 0
        else:
            start = key.start
            if start < 0:
                start += length
            if start < 0:
                start = 0
            elif start > length:
                start = length
        if key.stop is None:
            stop = length
        else:
            stop = key.stop
            if stop < 0:
                stop += length
            if stop < 0:
                stop = 0
            elif stop > length:
                stop = length
    else:
        if key.start is None:
            start = length - 1
        else:
            start = key.start
            if start < 0:
                start += length
            if start < 0:
                start = -1
            elif start >= length:
                start = length - 1
        if key.stop is None:
            stop = -1
        else:
            stop = key.stop
            if stop < 0:
                stop += length
            if stop < 0:
                stop = -1
            elif stop >= length:
                stop = length - 1
    return range(start, stop, step)


class EventHistory:
    """Fixed-size FIFO for sparse/non-numeric samples with O(1) append."""

    __slots__ = ("maxlen", "_items", "_start", "_count", "_seq")

    def __init__(self, maxlen):
        if maxlen <= 0:
            raise ValueError("maxlen must be positive")
        self.maxlen = maxlen
        self._items = []
        self._start = 0
        self._count = 0
        self._seq = 0

    def __len__(self):
        return self._count

    def __iter__(self):
        for idx in range(self._count):
            yield self._at(idx)

    def __eq__(self, other):
        try:
            if len(other) != self._count:
                return False
        except TypeError:
            return False
        for idx in range(self._count):
            if self._at(idx) != other[idx]:
                return False
        return True

    def __getitem__(self, key):
        if isinstance(key, slice):
            return [self._at(idx) for idx in _slice_indices(key, self._count)]
        return self._at(key)

    def _at(self, idx):
        if idx < 0:
            idx += self._count
        if idx < 0 or idx >= self._count:
            raise IndexError("history index out of range")
        pos = self._start + idx
        if pos >= self.maxlen:
            pos -= self.maxlen
        return self._items[pos]

    def append(self, ts, value):
        if self._count < self.maxlen:
            self._items.append((ts, value))
            self._count += 1
            self._seq += 1
            return
        pos = self._start
        self._start += 1
        if self._start == self.maxlen:
            self._start = 0
        self._items[pos] = (ts, value)
        self._seq += 1

    def _iter_seq(self, start_seq, end_seq):
        """Yield retained samples in [start_seq, end_seq), skipping overwritten ones."""
        oldest = self._seq - self._count
        if start_seq < oldest:
            start_seq = oldest
        if end_seq > self._seq:
            end_seq = self._seq
        for seq in range(start_seq, end_seq):
            yield self._at(seq - oldest)

    def iter_tail(self, count):
        if count > self._count:
            count = self._count
        start = self._seq - count
        return self._iter_seq(start, self._seq)


class NumericHistory:
    """Compact numeric history: array('I') timestamps + array('f') values.

    Storage is allocated in lazy 512-sample chunks. A circular logical index
    makes appends and reads O(1); appending never shifts existing samples.
    """

    __slots__ = (
        "maxlen", "_timestamps", "_values", "_start", "_count", "_seq",
    )

    def __init__(self, maxlen):
        if maxlen <= 0:
            raise ValueError("maxlen must be positive")
        self.maxlen = maxlen
        chunks = (maxlen + _HISTORY_CHUNK - 1) // _HISTORY_CHUNK
        self._timestamps = [None] * chunks
        self._values = [None] * chunks
        self._start = 0
        self._count = 0
        self._seq = 0

    def __len__(self):
        return self._count

    def __iter__(self):
        for idx in range(self._count):
            yield self._at(idx)

    def __eq__(self, other):
        try:
            if len(other) != self._count:
                return False
        except TypeError:
            return False
        for idx in range(self._count):
            if self._at(idx) != other[idx]:
                return False
        return True

    def __getitem__(self, key):
        if isinstance(key, slice):
            return [self._at(idx) for idx in _slice_indices(key, self._count)]
        return self._at(key)

    def _at(self, idx):
        if idx < 0:
            idx += self._count
        if idx < 0 or idx >= self._count:
            raise IndexError("history index out of range")
        pos = self._start + idx
        if pos >= self.maxlen:
            pos -= self.maxlen
        chunk = pos // _HISTORY_CHUNK
        offset = pos % _HISTORY_CHUNK
        return (self._timestamps[chunk][offset], self._values[chunk][offset])

    def append(self, ts, value):
        if self._count < self.maxlen:
            pos = self._start + self._count
            if pos >= self.maxlen:
                pos -= self.maxlen
            self._count += 1
        else:
            pos = self._start
            self._start += 1
            if self._start == self.maxlen:
                self._start = 0
        chunk = pos // _HISTORY_CHUNK
        offset = pos % _HISTORY_CHUNK
        timestamps = self._timestamps[chunk]
        if timestamps is None:
            timestamps = _new_array("I", _HISTORY_CHUNK)
            values = _new_array("f", _HISTORY_CHUNK)
            self._timestamps[chunk] = timestamps
            self._values[chunk] = values
        else:
            values = self._values[chunk]
        timestamps[offset] = int(ts)
        values[offset] = float(value)
        self._seq += 1

    def _iter_seq(self, start_seq, end_seq):
        oldest = self._seq - self._count
        if start_seq < oldest:
            start_seq = oldest
        if end_seq > self._seq:
            end_seq = self._seq
        for seq in range(start_seq, end_seq):
            yield self._at(seq - oldest)

    def iter_tail(self, count):
        if count > self._count:
            count = self._count
        start = self._seq - count
        return self._iter_seq(start, self._seq)


async def _async_yield():
    sleep_ms = getattr(asyncio, "sleep_ms", None)
    if sleep_ms is not None:
        await sleep_ms(0)
    else:
        await asyncio.sleep(0)


def _write_sample(stream, path, ts, value):
    stream.write('{"path":"')
    stream.write(path)
    stream.write('","ts":')
    stream.write(str(ts))
    stream.write(',"value":')
    ujson.dump(value, stream)
    stream.write("}\n")


class EventLog:
    """Ring buffer + disk persistence tracker for events."""

    __slots__ = (
        "maxlen",
        "history",
        "current",
        "last_update",
        "visible",
        "settable",
        "label",
        "unit",
        "persist",
        "_unflushed",
    )

    def __init__(self, maxlen=30, visible=True, label=None, persist=True):
        self.maxlen = maxlen
        self.history = EventHistory(maxlen)
        self.current = None
        self.last_update = None
        self.visible = visible
        self.settable = False
        self.label = label
        self.unit = None
        self.persist = persist
        self._unflushed = 0

    def _append(self, now, event):
        self.current = event
        self.last_update = now
        self.history.append(now, event)
        if self._unflushed < self.maxlen:
            self._unflushed += 1

    def update(self, event, ts=None):
        now = now_epoch_s() if ts is None else ts
        self._append(now, event)


class TrackedValue(EventLog):
    """Telemetry/setting with history, min/max/mean, setter callback, and hysteresis rules."""

    __slots__ = ("min_val", "max_val", "on_set", "rules", "role")

    def __init__(
        self,
        initial=None,
        maxlen=30,
        visible=True,
        settable=False,
        on_set=None,
        label=None,
        unit=None,
        role=None,
        persist=True,
    ):
        super().__init__(maxlen=maxlen, visible=visible, label=label, persist=persist)
        if _is_num(initial):
            self.history = NumericHistory(maxlen)
        self.current = initial
        self.min_val = None
        self.max_val = None
        self.settable = settable
        self.on_set = on_set
        self.unit = unit
        self.role = ("operator" if role is None else role) if settable else role
        self.rules = []  # [[trip_fn, clear_fn, code, message, archive, in_error], ...]

    def watch(self, trip_fn, clear_fn, level, code, message, archive,
              on_trip=None, on_clear=None):
        if level not in LEVELS:
            raise ValueError("level must be INFO, WARN, or ERROR")
        self.rules.append([
            trip_fn, clear_fn, level, code, message, archive,
            on_trip, on_clear, False,
        ])
        return self

    def update(self, v, ts=None):
        if _is_num(v) and not isinstance(self.history, NumericHistory):
            history = NumericHistory(self.maxlen)
            for old_ts, old_value in self.history:
                if _is_num(old_value):
                    history.append(old_ts, old_value)
            self.history = history
            if self._unflushed > len(history):
                self._unflushed = len(history)
        elif not _is_num(v) and isinstance(self.history, NumericHistory):
            history = EventHistory(self.maxlen)
            for old_ts, old_value in self.history:
                history.append(old_ts, old_value)
            self.history = history
            if self._unflushed > len(history):
                self._unflushed = len(history)
        super().update(v, ts)
        if _is_num(v):
            if self.min_val is None or v < self.min_val:
                self.min_val = v
            if self.max_val is None or v > self.max_val:
                self.max_val = v

        for rule in self.rules:
            trip_fn, clear_fn, level, code, msg, archive, on_trip, on_clear, active = rule
            if not active and trip_fn(v):
                rule[8] = True
                archive.update({"level": level, "code": code, "msg": msg, "val": v}, self.last_update)
                self._run_watch_callback(on_trip, v, code, archive)
            elif active and clear_fn(v):
                rule[8] = False
                self._run_watch_callback(on_clear, v, code, archive)

    def _run_watch_callback(self, callback, value, code, archive):
        if callback is None:
            return
        try:
            callback(value)
        except Exception as exc:
            archive.update({
                "level": "ERROR", "code": "WATCH_CALLBACK_FAILED",
                "msg": str(code) + ": " + str(exc), "val": value,
            }, self.last_update)

    def mean(self):
        total = 0
        count = 0
        for _, v in self.history:
            if _is_num(v):
                total += v
                count += 1
        return total / count if count else None


class Node:
    """Tree container for telemetry values and child subsystems."""

    __slots__ = ("name", "children", "values", "_history_busy", "_ram_total")

    def __init__(self, name):
        object.__setattr__(self, "name", name)
        object.__setattr__(self, "children", {})
        object.__setattr__(self, "values", {})
        object.__setattr__(self, "_history_busy", 0)
        try:
            total = gc.mem_alloc() + gc.mem_free()
        except AttributeError:
            total = 0
        object.__setattr__(self, "_ram_total", total)

    def __getattr__(self, name):
        if name == "values":
            raise AttributeError(name)
        values = self.values
        if name in values:
            return values[name].current
        raise AttributeError(name)

    def __setattr__(self, name, value):
        if name in ("name", "children", "values", "_history_busy"):
            object.__setattr__(self, name, value)
            return
        values = self.values
        if isinstance(value, EventLog):
            values[name] = value
        elif name in values:
            tv = values[name]
            if not tv.settable:
                raise AttributeError("Value is read-only")
            if tv.on_set:
                value = tv.on_set(value)
            tv.update(value)
        else:
            object.__setattr__(self, name, value)

    def add_node(self, node):
        self.children[node.name] = node
        return node

    def add_value(self, name, value):
        self.values[name] = value
        return value

    def __iter__(self):
        return iter(self.children.values())

    def walk(self, prefix=""):
        path = f"{prefix}/{self.name}" if prefix else self.name
        yield path, self
        for child in self.children.values():
            yield from child.walk(path)

    def _rotate_if_needed(self, store_path: str, max_bytes: int) -> None:
        try:
            size = os.stat(store_path)[6]
        except OSError:
            return
        if size < max_bytes:
            return
        min_ts = now_epoch_s()
        max_ts = min_ts
        try:
            with open(store_path, "r") as f:
                first = f.readline()
                if first:
                    min_ts = ujson.loads(first).get("ts", min_ts)
        except Exception:
            pass
        # Keep at most 1 rotated archive so total flash usage stays bounded
        base = store_path.rsplit(".", 1)[0]
        for fname in os.listdir("/"):
            if fname.startswith("history_") and fname.endswith(".jsonl"):
                try:
                    os.remove("/" + fname)
                except OSError:
                    pass
        os.rename(store_path, f"{base}_{min_ts}_{max_ts}.jsonl")

    def _ram_low(self):
        """True once used heap reaches roughly half of the startup heap budget."""
        try:
            free = gc.mem_free()
        except AttributeError:
            return True
        return not self._ram_total or free * 2 <= self._ram_total

    def _pending_plans(self):
        for path, node in self.walk():
            for name, item in node.values.items():
                if not item.persist or not item._unflushed:
                    continue
                pending = item._unflushed
                if pending > len(item.history):
                    pending = len(item.history)
                if pending:
                    end = item.history._seq
                    yield f"{path}/{name}", item, end - pending, end

    @staticmethod
    def _finish_flush_plan(item, end):
        pending = item.history._seq - end
        if pending < 0:
            pending = 0
        elif pending > item.maxlen:
            pending = item.maxlen
        item._unflushed = pending

    def _flush_plans(self):
        return list(self._pending_plans())

    def flush_all(self, force=False, store_path="/history.jsonl", max_bytes=131072):
        """Archive unflushed samples only under RAM pressure, or when forced."""
        if self._history_busy or (not force and not self._ram_low()):
            return 0
        plans = self._flush_plans()
        if not plans:
            return 0
        written = 0
        finished = []
        self._history_busy += 1
        try:
            self._rotate_if_needed(store_path, max_bytes)
            with open(store_path, "a") as f:
                for full_path, item, start, end in plans:
                    for ts, value in item.history._iter_seq(start, end):
                        _write_sample(f, full_path, ts, value)
                        written += 1
                    finished.append((item, end))
                f.flush()
            for item, end in finished:
                self._finish_flush_plan(item, end)
            return written
        finally:
            self._history_busy -= 1

    async def flush_all_async(self, force=False, store_path="/history.jsonl", max_bytes=131072):
        """Async variant that yields every 64 lines so HTTP requests stay responsive."""
        if self._history_busy or (not force and not self._ram_low()):
            return 0
        plans = self._flush_plans()
        if not plans:
            return 0
        written = 0
        since_yield = 0
        self._history_busy += 1
        try:
            self._rotate_if_needed(store_path, max_bytes)
            with open(store_path, "a") as f:
                for full_path, item, start, end in plans:
                    pos = start
                    while pos < end:
                        stop = pos + _FLUSH_YIELD_LINES
                        if stop > end:
                            stop = end
                        for ts, value in item.history._iter_seq(pos, stop):
                            _write_sample(f, full_path, ts, value)
                            written += 1
                        count = stop - pos
                        since_yield += count
                        pos = stop
                        # Commit counts before yielding so samples arriving
                        # during the yield remain pending for the next flush.
                        if pos == end:
                            self._finish_flush_plan(item, end)
                        if since_yield >= _FLUSH_YIELD_LINES:
                            await _async_yield()
                            since_yield = 0
                f.flush()
            return written
        finally:
            self._history_busy -= 1

    def latest_values(self):
        return {
            path: {
                name: {
                    "value": item.current,
                    "label": item.label,
                    "unit": item.unit,
                    "settable": item.settable,
                    "role": getattr(item, "role", None),
                }
                for name, item in node.values.items()
                if item.visible
            }
            for path, node in self.walk()
        }
