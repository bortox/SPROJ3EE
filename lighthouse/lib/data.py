import array
import gc
import os
import time
import ujson

import asyncio


LEVELS = ("INFO", "WARN", "ERROR")
MIN_SYNCED_EPOCH = 1577836800
_EPOCH_OFFSET = 946684800 if time.gmtime(0)[0] == 2000 else 0


def now_epoch_s() -> int:
    """Return current Unix timestamp in seconds (hardware RTC backed)."""
    return int(time.time()) + _EPOCH_OFFSET


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


_HISTORY_CHUNK = 512
_FLUSH_YIELD_LINES = 200


def _split_store_path(store_path: str):
    if "/" in store_path:
        parent, fname = store_path.rsplit("/", 1)
        parent = parent or "/"
    else:
        parent, fname = ".", store_path
    stem = fname.rsplit(".", 1)[0]
    return parent, stem


def history_archive_files(store_path: str = "/history.jsonl") -> list:
    """Return rotated archive paths numerically by start timestamp, then active file."""
    parent, stem = _split_store_path(store_path)
    prefix = stem + "_"
    archives = []
    try:
        names = os.listdir(parent)
    except OSError:
        names = []
    for fname in names:
        if fname.startswith(prefix) and fname.endswith(".jsonl"):
            parts = fname[len(prefix):-6].split("_", 1)
            try:
                start_ts = int(parts[0])
            except Exception:
                start_ts = 0
            full = (("" if parent == "/" else parent) + "/" + fname
                    if parent != "." else fname)
            archives.append((start_ts, fname, full))
    archives.sort(key=lambda item: (item[0], item[1]))
    out = [item[2] for item in archives]
    out.append(store_path)
    return out


def _file_size(path: str) -> int:
    try:
        return os.stat(path)[6]
    except OSError:
        return 0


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

    def clear(self):
        self._items.clear()
        self._start = self._count = self._seq = 0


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

    def clear(self):
        self._timestamps = [None] * len(self._timestamps)
        self._values = [None] * len(self._values)
        self._start = self._count = self._seq = 0


async def _async_yield():
    sleep_ms = getattr(asyncio, "sleep_ms", None)
    if sleep_ms is not None:
        await sleep_ms(0)
    else:
        await asyncio.sleep(0)


def _write_sample(stream, path, ts, value):
    line = '{"path":"' + path + '","ts":' + str(ts) + ',"value":' + ujson.dumps(value) + '}\n'
    stream.write(line)
    try:
        return len(line.encode("utf-8"))
    except AttributeError:
        return len(line)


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

    def recover_sample(self, ts: int, value) -> None:
        if isinstance(self.history, NumericHistory) and not _is_num(value):
            return
        if _is_num(value) and not isinstance(self.history, NumericHistory):
            self.history = NumericHistory(self.maxlen)
        self.history.append(ts, value)
        self._unflushed = 0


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
    # TODO: check if here we are checking twice the ruleset
    def update(self, v, ts=None):
        if v is None and isinstance(self.history, NumericHistory):
            self.current = None
            self.last_update = now_epoch_s() if ts is None else ts
            for rule in self.rules:
                trip_fn, clear_fn, level, code, msg, archive, on_trip, on_clear, active = rule
                try:
                    should_trip = bool(trip_fn(v))
                except (TypeError, ValueError):
                    should_trip = False
                try:
                    should_clear = bool(clear_fn(v))
                except (TypeError, ValueError):
                    should_clear = False
                if not active and should_trip:
                    rule[8] = True
                    archive.update({"level": level, "code": code, "msg": msg, "val": v}, self.last_update)
                    self._run_watch_callback(on_trip, v, code, archive)
                elif active and should_clear:
                    rule[8] = False
                    self._run_watch_callback(on_clear, v, code, archive)
            return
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

    def recover_sample(self, ts: int, value) -> None:
        if value is None and isinstance(self.history, NumericHistory):
            self._unflushed = 0
            return
        if _is_num(value) and not isinstance(self.history, NumericHistory):
            self.history = NumericHistory(self.maxlen)
        elif not _is_num(value) and isinstance(self.history, NumericHistory):
            return
        self.history.append(ts, value)
        self._unflushed = 0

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

    __slots__ = ("name", "children", "values", "_history_lock", "_ram_total")

    def __init__(self, name):
        object.__setattr__(self, "name", name)
        object.__setattr__(self, "children", {})
        object.__setattr__(self, "values", {})
        object.__setattr__(self, "_history_lock", asyncio.Lock())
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
        if name in ("name", "children", "values", "_history_lock"):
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
        parent, stem = _split_store_path(store_path)
        for archive in history_archive_files(store_path)[:-1]:
            try:
                os.remove(archive)
            except OSError:
                pass
        target = f"{stem}_{min_ts}_{max_ts}.jsonl"
        if parent == "/":
            target = "/" + target
        elif parent != ".":
            target = parent + "/" + target
        os.rename(store_path, target)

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

    def flush_all(self, force=False, store_path="/history.jsonl", max_bytes=524288):
        """Archive unflushed samples only under RAM pressure, or when forced."""
        if self._history_lock.locked() or (not force and not self._ram_low()):
            return 0
        plans = self._flush_plans()
        if not plans:
            return 0
        written = 0
        finished = []
        f = None
        try:
            f = open(store_path, "a")
            cur_size = _file_size(store_path)
            lines = 0
            for full_path, item, start, end in plans:
                for ts, value in item.history._iter_seq(start, end):
                    if lines % _FLUSH_YIELD_LINES == 0 and cur_size >= max_bytes:
                        f.flush()
                        f.close()
                        f = None
                        self._rotate_if_needed(store_path, max_bytes)
                        f = open(store_path, "a")
                        cur_size = 0
                    cur_size += _write_sample(f, full_path, ts, value)
                    lines += 1
                    written += 1
                finished.append((item, end))
            f.flush()
            f.close()
            f = None
            for item, end in finished:
                self._finish_flush_plan(item, end)
            return written
        finally:
            if f is not None:
                try:
                    f.close()
                except Exception:
                    pass

    async def flush_all_async(self, force=False, store_path="/history.jsonl", max_bytes=524288):
        """Async variant that yields every 200 lines so HTTP requests stay responsive."""
        if not force and self._history_lock.locked():
            return 0
        async with self._history_lock:
            return await self._flush_all_locked(force, store_path, max_bytes)

    async def _flush_all_locked(self, force=False, store_path="/history.jsonl", max_bytes=524288):
        if not force and not self._ram_low():
            return 0
        plans = self._flush_plans()
        if not plans:
            return 0
        written = 0
        since_yield = 0
        finished = []
        f = None
        try:
            f = open(store_path, "a")
            cur_size = _file_size(store_path)
            lines = 0
            for full_path, item, start, end in plans:
                pos = start
                while pos < end:
                    stop = min(end, pos + _FLUSH_YIELD_LINES)
                    for ts, value in item.history._iter_seq(pos, stop):
                        if lines % _FLUSH_YIELD_LINES == 0 and cur_size >= max_bytes:
                            f.flush()
                            f.close()
                            f = None
                            self._rotate_if_needed(store_path, max_bytes)
                            f = open(store_path, "a")
                            cur_size = 0
                        cur_size += _write_sample(f, full_path, ts, value)
                        lines += 1
                        written += 1
                    since_yield += stop - pos
                    pos = stop
                    if since_yield >= _FLUSH_YIELD_LINES:
                        await _async_yield()
                        since_yield = 0
                finished.append((item, end))
            f.flush()
            f.close()
            f = None
            for item, end in finished:
                self._finish_flush_plan(item, end)
            return written
        finally:
            if f is not None:
                try:
                    f.close()
                except Exception:
                    pass

    def recover_from_flash(self, store_path="/history.jsonl") -> int:
        lookup = {}
        for path, node in self.walk():
            for name, item in node.values.items():
                if item.persist:
                    lookup[path + "/" + name] = item
        max_ts = 0
        lines_seen = 0
        for fpath in history_archive_files(store_path):
            try:
                with open(fpath, "r") as stream:
                    for line in stream:
                        lines_seen += 1
                        if lines_seen % 1000 == 0 and hasattr(gc, "collect"):
                            gc.collect()
                        try:
                            rec = ujson.loads(line)
                            ts = int(rec.get("ts"))
                            if ts > max_ts:
                                max_ts = ts
                            item = lookup.get(rec.get("path"))
                            if item is None or "value" not in rec:
                                continue
                            if len(item.history) and ts < item.history[-1][0]:
                                continue
                            item.recover_sample(ts, rec["value"])
                        except Exception:
                            continue
            except OSError:
                continue
        return max_ts

    def _clear_history_files_and_ram(self, clear_ram, store_path):
        for path in history_archive_files(store_path):
            try:
                os.remove(path)
            except OSError:
                pass
        for _, node in self.walk():
            for item in node.values.values():
                item._unflushed = 0
                if clear_ram:
                    item.history.clear()
                    if hasattr(item, "min_val"):
                        item.min_val = None
                        item.max_val = None

    def clear_history(self, clear_ram=True, store_path="/history.jsonl"):
        if self._history_lock.locked():
            raise RuntimeError("History busy")
        self._clear_history_files_and_ram(clear_ram, store_path)

    async def clear_history_async(self, clear_ram=True, store_path="/history.jsonl"):
        async with self._history_lock:
            self._clear_history_files_and_ram(clear_ram, store_path)
            await _async_yield()

    def rebase_unsynced_timestamps(self, new_epoch: int, old_epoch: int) -> int:
        if self._history_lock.locked():
            raise RuntimeError("History busy")
        return self._rebase_unsynced_timestamps(new_epoch, old_epoch)

    def _rebase_unsynced_timestamps(self, new_epoch: int, old_epoch: int) -> int:
        if not old_epoch < MIN_SYNCED_EPOCH <= new_epoch:
            return 0
        offset = new_epoch - old_epoch
        rebased = 0
        for _, node in self.walk():
            for item in node.values.values():
                history = item.history
                changed = False
                if isinstance(history, NumericHistory):
                    for idx in range(len(history)):
                        pos = history._start + idx
                        if pos >= history.maxlen: pos -= history.maxlen
                        chunk, offset_idx = divmod(pos, _HISTORY_CHUNK)
                        ts = history._timestamps[chunk][offset_idx]
                        if 0 < ts < MIN_SYNCED_EPOCH:
                            history._timestamps[chunk][offset_idx] = min(new_epoch, ts + offset)
                            changed = True
                elif isinstance(history, EventHistory):
                    for idx in range(len(history)):
                        ts, val = history[idx]
                        if ts < MIN_SYNCED_EPOCH:
                            pos = history._start + idx
                            if pos >= history.maxlen: pos -= history.maxlen
                            history._items[pos] = (min(new_epoch, ts + offset), val)
                            changed = True
                if item.last_update is not None and item.last_update < MIN_SYNCED_EPOCH:
                    item.last_update = min(new_epoch, item.last_update + offset)
                    changed = True
                if changed:
                    rebased += 1
        return rebased

    async def rebase_unsynced_timestamps_async(self, new_epoch: int, old_epoch: int) -> int:
        async with self._history_lock:
            return self._rebase_unsynced_timestamps(new_epoch, old_epoch)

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
