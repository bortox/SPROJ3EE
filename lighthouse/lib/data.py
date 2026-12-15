import time
import ujson


class TrackedValue:
    def __init__(self, initial=None, maxlen=30, store_path=None, flush_every=10, visible=True, settable=False, on_set=None):
        self.maxlen = maxlen
        self.history = []  # Recent samples in RAM as (tick, value)
        self.current = initial
        self.min_val = None
        self.max_val = None
        self.last_update = None
        self.store_path = store_path
        self.flush_every = flush_every
        self.visible = visible # View on LCD and WebUI (on API all are returned)
        self.settable = settable
        self.on_set = on_set
        self._pending = []

    def setter(self, fn):
        self.on_set = fn
        self.settable = True
        return fn

    def __get__(self, instance, owner):
        return self if instance is None else self.current

    def __set__(self, instance, value):
        if not self.settable:
            raise AttributeError("Value is read-only")
        if self.on_set:
            value = self.on_set(instance, value)
        self.update(value)

    def update(self, v, now_ms=None):
        now = time.ticks_ms() if now_ms is None else now_ms
        self.current = v
        if self.min_val is None or v < self.min_val:
            self.min_val = v
        if self.max_val is None or v > self.max_val:
            self.max_val = v
        self.last_update = now
        sample = (now, v)
        self.history.append(sample)
        if len(self.history) > self.maxlen:
            self.history.pop(0)

        if self.store_path is not None:
            self._pending.append(sample)
            if len(self._pending) >= self.flush_every:
                self.flush()

    def flush(self):
        if not self._pending or self.store_path is None:
            return
        with open(self.store_path, "a") as f:
            for tick, value in self._pending:
                f.write(ujson.dumps({"tick": tick, "value": value}) + "\n")
        self._pending = []

    def mean(self):
        return sum(v for _, v in self.history) / len(self.history) if self.history else 0.0


class Node:
    def __init__(self, name):
        self.name = name
        self.children = {}
        self.values = {}

    def add_node(self, node):
        self.children[node.name] = node
        return node

    def add_value(self, name, value):
        self.values[name] = value
        return value

    def __iter__(self):
        return iter(self.children.values())

    def walk(self):
        yield self
        for child in self.children.values():
            yield from child.walk()

    def latest_values(self):
        result = {}
        for node in self.walk():
            result[node.name] = {
                name: value.current
                for name, value in node.values.items()
            }
        return result