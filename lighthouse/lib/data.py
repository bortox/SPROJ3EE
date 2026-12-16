import os
import time
import ujson


LEVELS = ("INFO", "WARN", "ERROR")
_EPOCH_OFFSET = 946684800 if time.gmtime(0)[0] == 2000 else 0


def now_epoch_s() -> int:
    """Return current Unix timestamp in seconds (hardware RTC backed)."""
    return int(time.time()) + _EPOCH_OFFSET


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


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
        self.history = []  # [(ts, value), ...]
        self.current = None
        self.last_update = None
        self.visible = visible
        self.settable = False
        self.label = label
        self.unit = None
        self.persist = persist
        self._unflushed = 0

    def update(self, event, ts=None):
        now = now_epoch_s() if ts is None else ts
        self.current = event
        self.last_update = now
        self.history.append((now, event))
        if len(self.history) > self.maxlen:
            self.history.pop(0)
        if self._unflushed < self.maxlen:
            self._unflushed += 1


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

    __slots__ = ("name", "children", "values", "_history_busy")

    def __init__(self, name):
        object.__setattr__(self, "name", name)
        object.__setattr__(self, "children", {})
        object.__setattr__(self, "values", {})
        object.__setattr__(self, "_history_busy", 0)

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

    def flush_all(self, store_path="/history.jsonl", max_bytes=524288):
        """Write all unflushed samples across the tree in one file open, with rotation."""
        if not self._history_busy:
            self._rotate_if_needed(store_path, max_bytes)
        flushed = []
        with open(store_path, "a") as f:
            for path, node in self.walk():
                for name, item in node.values.items():
                    if item.persist and item._unflushed:
                        full_path = f"{path}/{name}"
                        for ts, value in item.history[-item._unflushed:]:
                            f.write(f'{{"path":"{full_path}","ts":{ts},"value":')
                            ujson.dump(value, f)
                            f.write("}\n")
                        flushed.append(item)
            f.flush()
        for item in flushed:
            item._unflushed = 0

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
