"""A service pass can prove one local addition to a previously certified Store."""

from bisect import insort
from contextlib import contextmanager, suppress
import locale
import os
import stat
import time

from . import fleet_post, forward_post, post, post_dir, post_index, post_timer


def _insert(messages, message):
    result = list(messages)
    insort(result, message, key=lambda m: (m.at, m.id))
    return result


def _stamp(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


class DeliveryAppend:
    """One private watch from before filing through inbox and then queue selection."""

    def __init__(self, runtime):
        self.runtime = runtime
        self.watch = None

    def close(self):
        if self.watch is not None:
            watch, self.watch = self.watch, None
            store = self.store
            self.baseline = self.current = self.message = self.data = self.store = self.validated = None
            with suppress(OSError):
                watch.close()
            post_index.observe_delivery_watch(store, 'append', watch)

    def _generation(self):
        """Only the store directory has a watch. Every other stamp must already be old."""
        info = post_dir.metadata(self.store.dir)
        if (info is None or not stat.S_ISDIR(info.st_mode)
                or (info.st_dev, info.st_ino) != self.watch.identity):
            return None
        routes = forward_post.stamp(self.runtime, canonical=True)
        if forward_post.declared(self.runtime) or routes != self.baseline[0][4]:
            return None
        addressed = post_dir.metadata(self.runtime / 'post' / 'addressed')
        markers = _stamp(addressed) if addressed is not None else None
        if any(max(s[3:5]) + post.POST_TIMESTAMP_TICK_NS >= self.started
               for s in (*routes, markers) if s is not None):
            return None
        for folder in ('imports', 'forwarded', 'addressed'):
            if post_dir.metadata(self.runtime / 'post' / folder / self.path.name) is not None:
                return None
        checked = time.time_ns()
        if checked < self.started or max(info.st_mtime_ns, info.st_ctime_ns) > checked:
            return None
        self.started = checked
        return (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns, routes), markers

    def _arm(self, store, message, text):
        inventory = getattr(store, '_inventory', None)
        if (type(store) is not post.Store or store.dir != self.runtime / 'post' / 'store'
                or inventory is not None and inventory.watched  # the kept inventory owns the cache meanwhile
                or not post_dir.under_post(store.dir) or store._cache_at is None
                or message.kind == 'ack' or not post_dir._plain_name(message.id)
                or not fleet_post.component(message.sender) or not fleet_post.component(message.to)):
            return False
        self.started = time.time_ns()
        fd = post_dir.open_directory(store.dir, create=False)
        try:
            info = os.fstat(fd)
            self.watch = post_index.DirectoryChanges(fd, (info.st_dev, info.st_ino))
            self.store = store
        finally:
            os.close(fd)
        self.message, self.baseline = message, store._cache
        self.path = store.dir / (message.id + '.json')
        self.data = text.encode(locale.getpreferredencoding(False))
        self.current = None
        self.validated = store._validated
        if (self.watch.fd is None or self.baseline is None
                or not store.delivery_inventory_watchable(self.baseline[1])
                or store._cache_at > self.started or self.path.name in store._validated):
            return False
        self.before = self._generation()
        return (self.before is not None and self.before[0] == self.baseline[0]
                and self.watch.names() == set())

    def _file(self):
        info = post_dir.metadata(self.path)
        if (info is not None and stat.S_ISREG(info.st_mode) and post._single_link(info)
                and max(info.st_mtime_ns, info.st_ctime_ns) <= time.time_ns()):
            return _stamp(info), info.st_mode
        return None

    def _published(self):
        # Multiple events for the same name coalesce. The set alone proves
        # neither file identity nor content. Both are checked again at each use.
        if self.watch.names() != {self.path.name}:
            return False
        self.message = post_timer.view(self.runtime, self.message)
        self.after = self._generation()
        self.identity = self._file()
        return (self.after is not None and self.after[1] == self.before[1]
                and self.identity is not None and self.watch.names() == set())

    @contextmanager
    def filing(self, store, message, text):
        self.close()
        keep = False
        try:
            try:
                armed = self._arm(store, message, text)
            except Exception:
                armed = False  # optional observation cannot change admission or filing
            if not armed:
                self.close()
            yield
            if armed and self.watch is not None:
                try:
                    keep = self._published()
                except Exception:
                    pass
        finally:
            if not keep:
                self.close()

    def _unchanged(self):
        if self._generation() != self.after or self._file() != self.identity:
            return False
        data = post_dir.read_bytes(self.path, limit=len(self.data))
        if data != self.data or self._file() != self.identity:
            return False
        raw = post.Message.from_json(data.decode(locale.getpreferredencoding(False)))
        viewed = fleet_post.local_view(self.runtime, raw)
        return (raw == self.message == viewed and self.message.timer == viewed.timer
                and post.reading_names_complete() and self._generation() == self.after
                and self.watch.names() == set())

    def read(self, store, recipient, *, selection):
        """Supply only these two independent reads. Never certify a recent listing."""
        keep = False
        try:
            if (self.watch is None or store is not self.store or self.message.to != recipient
                    or selection != (self.current is not None) or store._cache is not self.current
                    or store._validated is not self.validated or not store._validated_complete
                    or not store._single_links or store._cache_at is not None or not self._unchanged()):
                return None
            if not selection:
                _, messages, replies = self.baseline
                message = self.message
                if message.re:
                    replies = replies.copy()
                    replies[message.re] = _insert(replies.get(message.re, ()), message)
                self.current = (self.after[0], _insert(messages, message), replies)
                key, mode = self.identity
                store._validated[self.path.name] = ((*key, mode), None, message, None)
                store._imports[message.id] = None
                store._cache = self.current
                keep = True
            return self.current[1], self.current[2]
        except Exception:
            return None  # the ordinary inventory owns errors and incomplete readings
        finally:
            if not keep:
                self.close()
