"""Rule-based noise reduction: flapping, silence and inhibition (design 08 §4.1, §7.3)."""

from __future__ import annotations

from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

from pydantic import BaseModel, Field

from opspilot.models import AlertEvent, Severity

SuppressionReason = Literal["flapping", "silence", "inhibition"]


@dataclass(frozen=True)
class Suppression:
    """Why an alert was suppressed; audit/log friendly."""

    reason: SuppressionReason
    rule: str = ""


class AlertMatcher(BaseModel):
    """Declarative match predicate for silence / inhibition rules."""

    name: str = ""
    services: list[str] | None = None
    metrics: list[str] | None = None
    severities: list[Severity] | None = None
    labels: dict[str, str] = Field(default_factory=dict)
    starts_at: datetime | None = None
    ends_at: datetime | None = None

    def matches(self, alert: AlertEvent, now: datetime) -> bool:
        if self.starts_at is not None and now < self.starts_at:
            return False
        if self.ends_at is not None and now > self.ends_at:
            return False
        if self.services is not None and alert.service not in self.services:
            return False
        if self.metrics is not None and alert.metric not in self.metrics:
            return False
        if self.severities is not None and alert.severity not in self.severities:
            return False
        return all(alert.labels.get(key) == value for key, value in self.labels.items())


class FlapDetector:
    """Sliding-window status-flip counter with cooldown suppression."""

    def __init__(
        self,
        *,
        window_s: float = 600.0,
        min_flips: int = 5,
        cooldown_s: float = 600.0,
    ) -> None:
        if window_s <= 0:
            raise ValueError("window_s must be positive")
        if cooldown_s < 0:
            raise ValueError("cooldown_s must be non-negative")
        if min_flips < 1:
            raise ValueError("min_flips must be at least 1")
        self._window = timedelta(seconds=window_s)
        self._cooldown = timedelta(seconds=cooldown_s)
        self._min_flips = min_flips
        self._history: dict[str, deque[tuple[datetime, str]]] = {}
        self._suppressed_until: dict[str, datetime] = {}

    def observe(self, fingerprint: str, status: str, at: datetime) -> bool:
        """Record an event status; return True when the fingerprint is flapping."""
        until = self._suppressed_until.get(fingerprint)
        if until is not None:
            if at <= until:
                return True
            self._suppressed_until.pop(fingerprint, None)
            self._history.pop(fingerprint, None)

        history = self._history.setdefault(fingerprint, deque())
        cutoff = at - self._window
        while history and history[0][0] < cutoff:
            history.popleft()
        history.append((at, status))

        flips = 0
        previous: str | None = None
        for _, current in history:
            if previous is not None and current != previous:
                flips += 1
            previous = current
        if flips >= self._min_flips:
            self._suppressed_until[fingerprint] = at + self._cooldown
            return True
        return False


class NoiseReducer:
    """Evaluates flapping, silence and inhibition rules against inbound alerts."""

    def __init__(
        self,
        silences: Sequence[AlertMatcher] = (),
        inhibitions: Sequence[AlertMatcher] = (),
        *,
        flap_detector: FlapDetector | None = None,
    ) -> None:
        self._silences = tuple(silences)
        self._inhibitions = tuple(inhibitions)
        self._flap_detector = flap_detector

    def evaluate(
        self,
        alert: AlertEvent,
        *,
        fingerprint: str,
        at: datetime,
    ) -> Suppression | None:
        if self._flap_detector is not None and self._flap_detector.observe(
            fingerprint, alert.status, at
        ):
            return Suppression(reason="flapping")
        silence = self._match(self._silences, alert, at, "silence")
        if silence is not None:
            return silence
        return self._match(self._inhibitions, alert, at, "inhibition")

    @staticmethod
    def _match(
        matchers: Sequence[AlertMatcher],
        alert: AlertEvent,
        at: datetime,
        reason: SuppressionReason,
    ) -> Suppression | None:
        for index, matcher in enumerate(matchers):
            if matcher.matches(alert, at):
                return Suppression(reason, matcher.name or f"{reason}-{index}")
        return None


__all__ = [
    "AlertMatcher",
    "FlapDetector",
    "NoiseReducer",
    "Suppression",
    "SuppressionReason",
]
