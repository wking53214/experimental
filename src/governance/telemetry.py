"""
Telemetry intake: read metrics (Prometheus text, JSON, CSV) and turn threshold breaches into tightening requests.

A batch with one unreadable or non-finite reading is rejected whole, so a bad value can never hide a real one.
Each name + label set is its own series. Requests go through Governor.propose_tightening, which cannot raise a limit.
"""

import csv
import hashlib
import json
import math
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from io import StringIO
from typing import Any, Dict, List, Optional, Tuple

AGGREGATIONS = ("max", "min", "mean", "p95", "latest")

_SAMPLE = re.compile(r"([a-zA-Z_:][a-zA-Z0-9_:]*)\s*(?:\{(.*)\})?\s+(\S+)(?:\s+(-?\d+))?")
_LABEL = re.compile(r'\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*=\s*"((?:\\.|[^"\\])*)"\s*(?:,|$)')


def _require_finite(value: Any, what: str) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{what} must be a finite number, got {value!r}")


def _text(data: Any) -> str:
    if isinstance(data, bytes):
        return data.decode("utf-8")
    if isinstance(data, str):
        return data
    raise ValueError(f"expected str or bytes, got {type(data).__name__}")


@dataclass
class MetricPoint:
    """A single reading. Timestamps are in seconds."""
    timestamp: float
    value: float
    labels: Dict[str, str] = field(default_factory=dict)
    source: str = ""
    unit: Optional[str] = None

    def __post_init__(self) -> None:
        _require_finite(self.timestamp, "timestamp")
        _require_finite(self.value, "value")


@dataclass
class MetricStream:
    """One series: a metric name plus one label set, in time order."""
    name: str
    points: List[MetricPoint] = field(default_factory=list)
    metric_type: str = "gauge"
    unit: Optional[str] = None
    labels: Dict[str, str] = field(default_factory=dict)

    @property
    def series_id(self) -> str:
        if not self.labels:
            return self.name
        inner = ",".join(f"{k}={json.dumps(v)}" for k, v in sorted(self.labels.items()))
        return f"{self.name}{{{inner}}}"

    def add_point(self, point: MetricPoint) -> None:
        self.points.append(point)
        self.points.sort(key=lambda p: p.timestamp)

    def latest(self) -> Optional[MetricPoint]:
        return self.points[-1] if self.points else None

    def time_range(self) -> Tuple[Optional[float], Optional[float]]:
        if not self.points:
            return None, None
        return self.points[0].timestamp, self.points[-1].timestamp


def _group(streams: List[MetricStream], into: Dict[str, MetricStream]) -> Dict[str, MetricStream]:
    """Add every point to the series matching its name and labels."""
    for stream in streams:
        for point in stream.points:
            series = MetricStream(stream.name, [], stream.metric_type, stream.unit, dict(point.labels))
            into.setdefault(series.series_id, series).add_point(point)
    return into


class MetricAdapter(ABC):
    """Turns one input format into streams. parse() raises ValueError on anything it cannot read."""

    @abstractmethod
    def parse(self, data: Any) -> List[MetricStream]:
        pass

    def validate(self, data: Any) -> Tuple[bool, str]:
        try:
            self.parse(data)
        except ValueError as e:
            return False, str(e)
        return True, ""


class PrometheusAdapter(MetricAdapter):
    """Prometheus text exposition format. Timestamps are milliseconds; a missing one means now."""

    def parse(self, data: Any) -> List[MetricStream]:
        samples = []
        for number, line in enumerate(_text(data).split("\n"), 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            match = _SAMPLE.fullmatch(line)
            if not match:
                raise ValueError(f"line {number}: not a Prometheus sample")
            name, label_text, value, millis = match.groups()
            try:
                timestamp = int(millis) / 1000.0 if millis else datetime.now().timestamp()
                point = MetricPoint(timestamp, float(value), self._labels(label_text), "prometheus")
            except ValueError as e:
                raise ValueError(f"line {number}: {e}")
            samples.append(MetricStream(name, [point]))
        if not samples:
            raise ValueError("no samples found")
        return list(_group(samples, {}).values())

    @staticmethod
    def _labels(text: Optional[str]) -> Dict[str, str]:
        labels: Dict[str, str] = {}
        text = (text or "").strip()
        position = 0
        while position < len(text):
            match = _LABEL.match(text, position)
            if not match:
                raise ValueError("malformed labels")
            labels[match.group(1)] = re.sub(
                r'\\([\\"n])', lambda m: "\n" if m.group(1) == "n" else m.group(1), match.group(2))
            position = match.end()
        return labels


class JSONAdapter(MetricAdapter):
    """{"metrics": [{"name", "type"?, "unit"?, "points": [{"timestamp", "value", "labels"?}]}]}"""

    def parse(self, data: Any) -> List[MetricStream]:
        if isinstance(data, (str, bytes)):
            data = json.loads(_text(data))
        if not isinstance(data, dict) or not isinstance(data.get("metrics"), list):
            raise ValueError("expected a 'metrics' list")
        samples = []
        try:
            for metric in data["metrics"]:
                name, unit = metric["name"], metric.get("unit")
                if not isinstance(name, str) or not name:
                    raise ValueError("metric name must be a non-empty string")
                points = [MetricPoint(p["timestamp"], p["value"], dict(p.get("labels", {})), "json", unit)
                          for p in metric["points"]]
                samples.append(MetricStream(name, points, metric.get("type", "gauge"), unit))
        except (KeyError, TypeError, AttributeError) as e:
            raise ValueError(f"malformed metric: {e!r}")
        return list(_group(samples, {}).values())


class CSVAdapter(MetricAdapter):
    """Header must include timestamp, metric_name, value. 'unit' is optional; other columns are labels."""

    REQUIRED = ("timestamp", "metric_name", "value")

    def parse(self, data: Any) -> List[MetricStream]:
        reader = csv.DictReader(StringIO(_text(data).strip()))
        missing = [c for c in self.REQUIRED if c not in (reader.fieldnames or [])]
        if missing:
            raise ValueError(f"missing column(s): {', '.join(missing)}")
        samples = []
        for row in reader:
            number = reader.line_num
            if None in row or None in row.values():
                raise ValueError(f"line {number}: wrong number of fields")
            if not all(row[c].strip() for c in self.REQUIRED):
                raise ValueError(f"line {number}: empty required field")
            unit = row.get("unit") or None
            labels = {k: v for k, v in row.items() if k not in self.REQUIRED + ("unit",) and v}
            try:
                point = MetricPoint(float(row["timestamp"]), float(row["value"]), labels, "csv", unit)
            except ValueError as e:
                raise ValueError(f"line {number}: {e}")
            samples.append(MetricStream(row["metric_name"], [point], unit=unit))
        if not samples:
            raise ValueError("no data rows")
        return list(_group(samples, {}).values())


class TelemetryIngestor:
    """Parses batches and keeps every series seen so far."""

    def __init__(self):
        self.adapters: Dict[str, MetricAdapter] = {
            "prometheus": PrometheusAdapter(),
            "json": JSONAdapter(),
            "csv": CSVAdapter(),
        }
        self.streams: Dict[str, MetricStream] = {}

    def register_adapter(self, name: str, adapter: MetricAdapter) -> None:
        self.adapters[name] = adapter

    def ingest(self, data: Any, format: str) -> List[MetricStream]:
        """Returns this batch only, separate from the accumulated series. Raises ValueError and keeps nothing."""
        if format not in self.adapters:
            raise ValueError(f"Unknown format: {format}. Available: {list(self.adapters)}")
        try:
            parsed = self.adapters[format].parse(data)
        except ValueError as e:
            raise ValueError(f"Invalid {format} data: {e}")
        batch = list(_group(parsed, {}).values())
        _group(batch, self.streams)
        return batch

    def get_series(self, metric_name: str) -> List[MetricStream]:
        return [s for s in self.streams.values() if s.name == metric_name]

    def get_stream(self, metric_name: str, labels: Optional[Dict[str, str]] = None) -> Optional[MetricStream]:
        """The one series matching. Raises if several do, so sources are never silently mixed."""
        found = [s for s in self.get_series(metric_name) if (labels or {}).items() <= s.labels.items()]
        if len(found) > 1:
            raise ValueError(f"{len(found)} series match {metric_name}; pass labels to pick one")
        return found[0] if found else None

    def get_all_streams(self) -> List[MetricStream]:
        return list(self.streams.values())

    def get_latest_values(self) -> Dict[str, float]:
        return {key: s.latest().value for key, s in self.streams.items()}

    def filter_by_time_range(self, start_ts: float, end_ts: float) -> List[MetricStream]:
        filtered = []
        for s in self.streams.values():
            points = [p for p in s.points if start_ts <= p.timestamp <= end_ts]
            if points:
                filtered.append(MetricStream(s.name, points, s.metric_type, s.unit, s.labels))
        return filtered


class MetricMapper:
    """Maps metrics to boundaries. A boundary takes exactly one metric."""

    def __init__(self):
        self.mappings: Dict[str, Dict[str, Any]] = {}

    def register_mapping(self, metric_name: str, boundary_id: str, aggregation: str = "max",
                         threshold: Optional[float] = None) -> None:
        if aggregation not in AGGREGATIONS:
            raise ValueError(f"aggregation must be one of {AGGREGATIONS}")
        if threshold is not None:
            _require_finite(threshold, "threshold")
        if any(m["boundary_id"] == boundary_id and name != metric_name for name, m in self.mappings.items()):
            raise ValueError(f"boundary {boundary_id} is already fed by another metric")
        self.mappings[metric_name] = {"boundary_id": boundary_id, "aggregation": aggregation, "threshold": threshold}

    @staticmethod
    def _aggregate(points: List[MetricPoint], how: str) -> float:
        values = [p.value for p in points]
        if how == "max":
            return max(values)
        if how == "min":
            return min(values)
        if how == "mean":
            return sum(values) / len(values)
        if how == "p95":
            return sorted(values)[math.ceil(len(values) * 0.95) - 1]
        return values[-1]

    def _worst_series(self, streams: List[MetricStream]) -> Dict[str, Tuple[float, MetricStream]]:
        worst: Dict[str, Tuple[float, MetricStream]] = {}
        for stream in streams:
            mapping = self.mappings.get(stream.name)
            if not mapping or not stream.points:
                continue
            value = self._aggregate(stream.points, mapping["aggregation"])
            boundary_id = mapping["boundary_id"]
            if boundary_id not in worst or value > worst[boundary_id][0]:
                worst[boundary_id] = (value, stream)
        return worst

    def map_streams_to_signals(self, streams: List[MetricStream]) -> Dict[str, Tuple[float, bool]]:
        """{boundary_id: (highest aggregated value of any series, over threshold)}"""
        signals = {}
        for boundary_id, (value, stream) in self._worst_series(streams).items():
            threshold = self.mappings[stream.name]["threshold"]
            signals[boundary_id] = (value, threshold is not None and value > threshold)
        return signals

    def propose(self, governor, streams: List[MetricStream], *, source: str, factor: float = 0.9,
                credential: Optional[str] = None) -> Dict[str, dict]:
        """Ask the governor to tighten each breached boundary. Pass one batch from ingest(), not all history.

        Sending the same batch again is reported as a duplicate and changes nothing.
        """
        breaches = []
        for boundary_id, (value, stream) in self._worst_series(streams).items():
            threshold = self.mappings[stream.name]["threshold"]
            if threshold is None or value <= threshold:
                continue
            governor.boundary_status(boundary_id)  # an unknown boundary raises before anything changes
            breaches.append((boundary_id, value, threshold, stream))

        results = {}
        for boundary_id, value, threshold, stream in breaches:
            newest = stream.latest().timestamp
            identity = json.dumps([source, boundary_id, stream.name, newest])
            results[boundary_id] = governor.propose_tightening(
                boundary_id, source=source, factor=factor, credential=credential,
                reason=f"{stream.name} at {value:g} is over {threshold:g}"[:500],
                evidence={"series": stream.series_id[:1000], "value": value,
                          "threshold": threshold, "timestamp": newest},
                idempotency_key="telemetry:" + hashlib.sha256(identity.encode()).hexdigest()[:32])
        return results
