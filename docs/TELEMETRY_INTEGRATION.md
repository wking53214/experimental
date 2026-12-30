# Telemetry intake

Reads metric files or text and asks the Governor to lower a limit when a reading crosses a threshold you set.

**Status:** built and tested on made-up data only. No real traffic has been run through it, so it does not close
issue 1 in [STATUS.md](STATUS.md).

## Try it

```python
import tempfile
from src.governance.governor import Governor
from src.governance.telemetry import TelemetryIngestor, MetricMapper

governor = Governor(store_path=tempfile.mkdtemp(), advisory=True)  # recommend only; a person decides
governor.boundaries.create_boundary("cpu_limit", "cpu", 100)

mapper = MetricMapper()
mapper.register_mapping("cpu_usage_percent", "cpu_limit", aggregation="max", threshold=50)

ingestor = TelemetryIngestor()
with open("testdata/sample_prometheus.txt") as f:
    batch = ingestor.ingest(f.read(), format="prometheus")

results = mapper.propose(governor, batch, source="telemetry")
print(results["cpu_limit"]["status"])   # recommended
print(governor.boundary_status("cpu_limit")["limit"])   # 100, nothing changed
```

Drop `advisory=True` to let the Governor apply the tighter limit itself. Start with it on: the project's measured
finding is that automatic tightening on real telemetry raises false alarms (see [STATUS.md](STATUS.md)).

`propose` goes through `Governor.propose_tightening`, the same path as any outside monitor
([INTEGRATION.md](INTEGRATION.md)). Floor, circuit breaker, cooldown and audit log apply. It cannot raise a limit.

## Formats

| Format | Needs |
|--------|-------|
| `prometheus` | Text format. Timestamps in milliseconds; a missing one means now. |
| `json` | `{"metrics": [{"name", "unit"?, "points": [{"timestamp", "value", "labels"?}]}]}`, seconds. |
| `csv` | Columns `timestamp` (seconds), `metric_name`, `value`; `unit` optional; other columns are labels. |

Sample files: `testdata/sample_prometheus.txt`, `sample_metrics.json`, `sample_metrics.csv` (all made up).

## Rules

- One unreadable, missing, NaN or infinite reading rejects the whole batch. Nothing from it is kept.
- Each name and label set is a separate series. A boundary is judged on its highest series.
- A boundary takes one metric. Thresholds mean "too high"; there is no "too low" trigger.
- Aggregations: `max`, `min`, `mean`, `p95`, `latest`.
- Pass `propose` one batch from `ingest`, not all history, or an old spike counts again.
- Resending a batch is reported as a duplicate. This relies on timestamps: Prometheus lines without one get a new
  time on every read, so they count as new.

## Not built

- No live connection to any monitoring system. You supply the text or file.
- No authentication of the data itself. Use the Governor's `signal_sources` credentials to identify the sender, and
  treat the readings as untrusted (see [THREAT_MODEL.md](THREAT_MODEL.md)).
- Everything ingested stays in memory. No size testing has been done.
