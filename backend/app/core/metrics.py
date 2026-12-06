"""Minimal, dependency-free metrics registry with Prometheus text exposition."""

from __future__ import annotations

import threading
from collections import defaultdict


class Metrics:
    def __init__(self) -> None:
        self._counters: dict[tuple[str, tuple[tuple[str, str], ...]], float] = defaultdict(float)
        self._observations: dict[tuple[str, tuple[tuple[str, str], ...]], list[float]] = defaultdict(
            list
        )
        self._lock = threading.Lock()

    @staticmethod
    def _key(name: str, labels: dict[str, str] | None) -> tuple[str, tuple[tuple[str, str], ...]]:
        return name, tuple(sorted((labels or {}).items()))

    def inc(self, name: str, value: float = 1.0, **labels: str) -> None:
        with self._lock:
            self._counters[self._key(name, labels)] += value

    def observe(self, name: str, value: float, **labels: str) -> None:
        with self._lock:
            self._observations[self._key(name, labels)].append(float(value))

    def get_counter(self, name: str, **labels: str) -> float:
        return self._counters.get(self._key(name, labels), 0.0)

    def summarize(self, name: str) -> dict[str, float]:
        vals = [v for (n, _), vs in self._observations.items() if n == name for v in vs]
        if not vals:
            return {"count": 0, "sum": 0.0, "avg": 0.0, "max": 0.0, "p95": 0.0}
        ordered = sorted(vals)
        idx = min(len(ordered) - 1, int(round(0.95 * (len(ordered) - 1))))
        return {
            "count": float(len(ordered)),
            "sum": round(sum(ordered), 3),
            "avg": round(sum(ordered) / len(ordered), 3),
            "max": round(ordered[-1], 3),
            "p95": round(ordered[idx], 3),
        }

    def render_prometheus(self) -> str:
        lines: list[str] = []
        with self._lock:
            for (name, labels), value in sorted(self._counters.items()):
                label_txt = ",".join(f'{k}="{v}"' for k, v in labels)
                suffix = f"{{{label_txt}}}" if label_txt else ""
                lines.append(f"{name}{suffix} {value:g}")
            for name in sorted({n for n, _ in self._observations}):
                stats = self.summarize(name)
                if stats["count"]:
                    lines.append(f"{name}_count {stats['count']:g}")
                    lines.append(f"{name}_sum {stats['sum']:g}")
        return "\n".join(lines) + "\n"

    def snapshot(self) -> dict[str, object]:
        with self._lock:
            counters = {
                name: {dict(labels).get("stage", dict(labels).get("agent", "*")): value
                       for (n, labels), value in self._counters.items() if n == name}
                for name in sorted({n for n, _ in self._counters})
            }
        return {"counters": counters, "latency": {
            n: self.summarize(n) for n in sorted({n for n, _ in self._observations})
        }}


__all__ = ["Metrics"]
