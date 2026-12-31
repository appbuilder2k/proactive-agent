"""Lightweight TTL response cache to eliminate duplicate Main LLM token burn."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
import hashlib
import threading
import time


@dataclass(slots=True)
class _CacheItem:
    body: bytes
    expires_at: float


class ResponseCache:
    """Thread-safe LRU + TTL cache for repeated in-scope LLM queries."""

    def __init__(self, ttl_seconds: float = 0.0, max_entries: int = 512) -> None:
        self.ttl_seconds = ttl_seconds
        self.max_entries = max_entries
        self._lock = threading.Lock()
        self._store: OrderedDict[str, _CacheItem] = OrderedDict()

    @property
    def enabled(self) -> bool:
        return self.ttl_seconds > 0

    @staticmethod
    def make_key(model: str, prompt: str) -> str:
        raw = f"{model}::{prompt.strip().lower()}".encode("utf-8")
        return hashlib.sha256(raw).hexdigest()

    def get(self, key: str) -> bytes | None:
        if not self.enabled:
            return None
        now = time.monotonic()
        with self._lock:
            item = self._store.get(key)
            if item is None:
                return None
            if now >= item.expires_at:
                del self._store[key]
                return None
            self._store.move_to_end(key)
            return item.body

    def set(self, key: str, body: bytes) -> None:
        if not self.enabled:
            return
        expires_at = time.monotonic() + self.ttl_seconds
        with self._lock:
            self._store[key] = _CacheItem(body=body, expires_at=expires_at)
            self._store.move_to_end(key)
            while len(self._store) > self.max_entries:
                self._store.popitem(last=False)
