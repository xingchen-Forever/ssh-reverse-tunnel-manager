"""Reconnect backoff policy (pure, deterministic with an injected RNG)."""

from __future__ import annotations

import random
from dataclasses import dataclass, field


@dataclass
class Backoff:
    """Exponential backoff with symmetric jitter.

    delay(n) = clamp(base * factor**n, maximum) * uniform(1 - jitter, 1 + jitter)
    where n is the number of consecutive failures so far (0-based).
    """

    base: float
    maximum: float
    factor: float = 2.0
    jitter: float = 0.2
    failures: int = 0
    rng: random.Random = field(default_factory=random.Random, repr=False, compare=False)

    def next_delay(self) -> float:
        raw = min(self.maximum, self.base * (self.factor ** self.failures))
        self.failures += 1
        if self.jitter:
            raw *= self.rng.uniform(1.0 - self.jitter, 1.0 + self.jitter)
        return max(0.0, raw)

    def reset(self) -> None:
        self.failures = 0

    def peek(self) -> float:
        """Delay that would be returned by the next next_delay() call (no state change)."""
        raw = min(self.maximum, self.base * (self.factor ** self.failures))
        return max(0.0, raw)
