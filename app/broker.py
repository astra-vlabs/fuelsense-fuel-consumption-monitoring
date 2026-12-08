"""In-process publish/subscribe for the live stream (F25). One server, one laptop, so a
set of per-client queues is all that is needed."""

from __future__ import annotations

import json
import queue
import threading


class Broker:
    def __init__(self, max_backlog: int = 500):
        self._subscribers: set[queue.Queue] = set()
        self._lock = threading.Lock()
        self.max_backlog = max_backlog

    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=self.max_backlog)
        with self._lock:
            self._subscribers.add(q)
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._lock:
            self._subscribers.discard(q)

    def publish(self, event: str, data: dict) -> None:
        message = f"event: {event}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n"
        with self._lock:
            subscribers = list(self._subscribers)
        for q in subscribers:
            try:
                q.put_nowait(message)
            except queue.Full:
                # a stalled browser tab; drop it; it reconnects and refetches status
                self.unsubscribe(q)

    @property
    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subscribers)
