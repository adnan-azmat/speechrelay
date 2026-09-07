"""Small Prometheus text exporter with fixed-cardinality worker metrics."""

from __future__ import annotations

import math
import threading
from collections import defaultdict

_LATENCY_BUCKETS = (0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0)
_BATCH_BUCKETS = (1, 2, 4, 8, 16, 24, 32)


class Metrics:
    """Thread-safe fixed-name metrics; session/request IDs are never labels."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counters: defaultdict[str, float] = defaultdict(float)
        self._gauges: defaultdict[str, float] = defaultdict(float)
        self._histograms: dict[str, tuple[tuple[float, ...], list[int], float, int]] = {}

    def inc(self, name: str, value: float = 1.0) -> None:
        with self._lock:
            self._counters[name] += value

    def set(self, name: str, value: float) -> None:
        with self._lock:
            self._gauges[name] = value

    def observe_latency(self, name: str, value: float) -> None:
        self._observe(name, value, _LATENCY_BUCKETS)

    def observe_batch(self, name: str, value: int) -> None:
        self._observe(name, float(value), _BATCH_BUCKETS)

    def _observe(self, name: str, value: float, buckets: tuple[float, ...]) -> None:
        if not math.isfinite(value) or value < 0:
            return
        with self._lock:
            current = self._histograms.get(name)
            if current is None:
                counts, total, count = [0] * len(buckets), 0.0, 0
            else:
                old_buckets, counts, total, count = current
                if old_buckets != buckets:
                    raise ValueError(f"histogram {name} used with different buckets")
            for index, bound in enumerate(buckets):
                if value <= bound:
                    counts[index] += 1
            self._histograms[name] = (buckets, counts, total + value, count + 1)

    def render(self) -> str:
        with self._lock:
            counters = dict(self._counters)
            gauges = dict(self._gauges)
            histograms = {
                name: (b, list(c), total, count)
                for name, (b, c, total, count) in self._histograms.items()
            }
        lines: list[str] = []
        for name, value in sorted(counters.items()):
            metric = _metric_name(name) + "_total"
            lines.extend((f"# TYPE {metric} counter", f"{metric} {value}"))
        for name, value in sorted(gauges.items()):
            metric = _metric_name(name)
            lines.extend((f"# TYPE {metric} gauge", f"{metric} {value}"))
        for name, (buckets, counts, total, count) in sorted(histograms.items()):
            metric = _metric_name(name)
            lines.append(f"# TYPE {metric} histogram")
            for bound, bucket_count in zip(buckets, counts, strict=False):
                lines.append(f'{metric}_bucket{{le="{bound:g}"}} {bucket_count}')
            lines.append(f'{metric}_bucket{{le="+Inf"}} {count}')
            lines.extend((f"{metric}_sum {total}", f"{metric}_count {count}"))
        return "\n".join(lines) + "\n"


def _metric_name(name: str) -> str:
    if not name or any(not (c.islower() or c.isdigit() or c == "_") for c in name):
        raise ValueError(f"invalid metric name {name!r}")
    return "dicon_" + name
