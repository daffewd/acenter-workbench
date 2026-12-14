# -*- coding: utf-8 -*-
"""DataHub 的内存 TTL 缓存。

只缓存「适配器返回的响应包」，不复制源应用数据：条目过期即失效并被覆盖，
进程退出即消失。这样数据目录仍然只有各应用自己那一份。
"""
import threading
import time


class TTLCache:
    def __init__(self):
        self._lock = threading.Lock()
        self._store = {}          # key -> (expire_ts, value)
        self._hits = 0
        self._misses = 0

    def get(self, key):
        now = time.time()
        with self._lock:
            item = self._store.get(key)
            if not item:
                self._misses += 1
                return None
            expire, value = item
            if expire <= now:
                self._store.pop(key, None)
                self._misses += 1
                return None
            self._hits += 1
            return value

    def set(self, key, value, ttl):
        expire = time.time() + max(1, int(ttl or 1))
        with self._lock:
            self._store[key] = (expire, value)

    def drop(self, prefix=""):
        with self._lock:
            if not prefix:
                self._store.clear()
            else:
                for k in [k for k in self._store if k.startswith(prefix)]:
                    self._store.pop(k, None)

    def stats(self):
        with self._lock:
            now = time.time()
            alive = sum(1 for exp, _ in self._store.values() if exp > now)
            return {"entries": alive, "hits": self._hits, "misses": self._misses}
