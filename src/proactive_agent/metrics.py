"""Thread-safe gateway metrics, token-savings telemetry, and audit ring buffer."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
import threading
from typing import Any

from .models import utc_now


@dataclass(slots=True)
class AuditEntry:
    """Single observed gateway event for the live dashboard."""

    timestamp: str
    session_id: str
    action: str
    detail: str
    latency_ms: float = 0.0


class GatewayMetrics:
    """Tracks requests, blocks, cache hits, PII redactions, and proactive actions."""

    def __init__(
        self,
        max_audit_entries: int = 100,
        estimated_tokens_per_saved_call: int = 450,
    ) -> None:
        self._lock = threading.Lock()
        self.estimated_tokens_per_saved_call = estimated_tokens_per_saved_call
        self.requests_total = 0
        self.requests_passed = 0
        self.requests_blocked = 0
        self.cache_hits = 0
        self.pii_redactions = 0
        self.failovers = 0
        self.proactive_nudges = 0
        self.blocked_by_category: dict[str, int] = {}
        self.audit_log: deque[AuditEntry] = deque(maxlen=max_audit_entries)

    def record_passed(
        self, session_id: str, latency_ms: float, streamed: bool = False
    ) -> None:
        with self._lock:
            self.requests_total += 1
            self.requests_passed += 1
            self.audit_log.append(
                AuditEntry(
                    timestamp=utc_now().isoformat(),
                    session_id=session_id,
                    action="stream_passed" if streamed else "passed",
                    detail="Forwarded to upstream LLM",
                    latency_ms=latency_ms,
                )
            )

    def record_blocked(self, session_id: str, category: str, reason: str) -> None:
        with self._lock:
            self.requests_total += 1
            self.requests_blocked += 1
            self.blocked_by_category[category] = (
                self.blocked_by_category.get(category, 0) + 1
            )
            self.audit_log.append(
                AuditEntry(
                    timestamp=utc_now().isoformat(),
                    session_id=session_id,
                    action=f"blocked:{category}",
                    detail=reason,
                )
            )

    def record_cache_hit(self, session_id: str) -> None:
        with self._lock:
            self.requests_total += 1
            self.cache_hits += 1
            self.audit_log.append(
                AuditEntry(
                    timestamp=utc_now().isoformat(),
                    session_id=session_id,
                    action="cache_hit",
                    detail="Served from gateway TTL cache ($0 Main LLM)",
                )
            )

    def record_pii_redaction(self, session_id: str, kinds: list[str]) -> None:
        with self._lock:
            self.pii_redactions += len(kinds)
            self.audit_log.append(
                AuditEntry(
                    timestamp=utc_now().isoformat(),
                    session_id=session_id,
                    action="pii_redacted",
                    detail=f"Masked: {', '.join(kinds)}",
                )
            )

    def record_failover(self, session_id: str, reason: str) -> None:
        with self._lock:
            self.failovers += 1
            self.audit_log.append(
                AuditEntry(
                    timestamp=utc_now().isoformat(),
                    session_id=session_id,
                    action="failover",
                    detail=reason,
                )
            )

    def record_proactive(self, session_id: str, message: str) -> None:
        with self._lock:
            self.proactive_nudges += 1
            self.audit_log.append(
                AuditEntry(
                    timestamp=utc_now().isoformat(),
                    session_id=session_id,
                    action="proactive_nudge",
                    detail=message[:120],
                )
            )

    def snapshot(self, active_sessions: int = 0) -> dict[str, Any]:
        with self._lock:
            saved_calls = self.requests_blocked + self.cache_hits
            return {
                "active_sessions": active_sessions,
                "requests_total": self.requests_total,
                "requests_passed": self.requests_passed,
                "requests_blocked": self.requests_blocked,
                "cache_hits": self.cache_hits,
                "pii_redactions": self.pii_redactions,
                "failovers": self.failovers,
                "proactive_nudges": self.proactive_nudges,
                "estimated_tokens_saved": saved_calls
                * self.estimated_tokens_per_saved_call,
                "blocked_by_category": dict(self.blocked_by_category),
                "recent_audit": [
                    {
                        "timestamp": e.timestamp,
                        "session_id": e.session_id,
                        "action": e.action,
                        "detail": e.detail,
                        "latency_ms": e.latency_ms,
                    }
                    for e in reversed(self.audit_log)
                ],
            }
