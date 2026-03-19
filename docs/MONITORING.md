# Performance Monitoring and Benchmarking Guide

## Overview

LabDAQ includes a comprehensive performance monitoring system that tracks:
- **Bus/IPC metrics**: Message throughput, queue depths, drops
- **UI performance**: Update rates, lag, bandwidth, queue status
- **Acquisition metrics**: Sample rates, round-trip time (RTT)
- **System resources**: CPU, memory, threads, file handles

Metrics are automatically collected and written to CSV files for analysis.

## Reliability Postmortem Data

For run-failure analysis, collect these run-scoped files from `<csv_sink.directory>/metrics/`:
- `*_supervisor_metrics.csv`
- `*_supervisor_events.jsonl`
- `ui_debug_metrics*.csv` (per UI group, when enabled)

### Supervisor Metrics (`*_supervisor_metrics.csv`)

Key reliability fields:
- `acq_state`, `acq_failure_reason`, `restart_attempt`
- `acq_watchdog_heartbeat_age_s`, `acq_watchdog_progress_age_s`
- `acq_restart_cooldown_remaining_s`
- `acq_heartbeat_drop_count`
- `acq_bus_published`, `acq_bus_enqueued`, `acq_bus_dropped`, `acq_bus_subscribers`
- `acq_bus_hot_subscriber`, `acq_bus_hot_queue_fill_pct`
- `acq_bus_best_effort_dropped_total`, `acq_bus_reliable_blocked_puts_total`
- `acq_csv_rows_written`, `acq_csv_buffered_batches`, `acq_csv_last_flush_age_s`, `acq_csv_write_errors`
- `acq_plugin_workers`, `acq_plugin_buffered_batches`, `acq_plugin_blocked_puts`, `acq_plugin_total_dropped`
- `acq_devices_total`, `acq_devices_healthy`, `acq_devices_degraded`, `acq_devices_restarting`, `acq_devices_unavailable`

### Supervisor Events (`*_supervisor_events.jsonl`)

Primary event types:
- `run_started`, `run_stop_requested`, `run_stopped`
- `acquisition_process_exit`
- `acquisition_restart_scheduled`, `acquisition_restart_failed`, `acquisition_restarted`, `acquisition_restart_budget_exhausted`
- `device_health_transition`
- `acquisition_heartbeat_drop_count_increased`

### UI Debug Metrics (`ui_debug_metrics*.csv`)

Includes transport + device summary counters:
- `source_age_s`, `input_idle_s`, `transport_idle_s`
- `queue_size`, `queue_max`, `queue_fill_pct`
- `pending_batches`, `pending_batch_limit`
- `updates_dropped`, `pending_dropped_updates`, `transport_dropped_updates`
- `devices_total`, `devices_healthy`, `devices_degraded`, `devices_restarting`, `devices_unavailable`

## Running a Benchmark

### Basic Usage

```bash
# Run 60-second benchmark
python -m src.cli bench configs/your-config.yaml

# Custom duration and output directory
python -m src.cli bench configs/your-config.yaml --duration 300 --out data/my-benchmark

# Enable memory profiling (adds overhead)
python -m src.cli bench configs/your-config.yaml --tracemalloc
```

### Output

Benchmarks create CSV files in `data/benchmarks/` with naming format:
```
performance_YYYYMMDD_HHMMSS.csv
```

## Analyzing Results

### Generate Plots and Summary

```bash
# Analyze benchmark results
python analyze_benchmark.py data/benchmarks/performance_20260209_143022.csv

# Save plots to custom directory
python analyze_benchmark.py data/benchmarks/performance_*.csv -o my_analysis/

# Show plots interactively
python analyze_benchmark.py data/benchmarks/performance_*.csv --show
```

### Output

The analysis script generates:
1. **Multi-panel plot** (`*_analysis.png`) showing:
   - Bus throughput over time
   - UI queue size and lag
   - Update type distribution (incremental vs full)
   - IPC bandwidth usage
   - System resources (CPU, memory)
   - Acquisition performance

2. **Console summary** with statistics:
   - Total messages, drops, throughput
   - UI lag, queue utilization
   - Incremental/Full update ratio
   - Memory and CPU usage
   - Health check (warnings for issues)

## Metrics Reference

### Bus Metrics

| Metric | Description | Good Value |
|--------|-------------|------------|
| `bus_published` | Total messages published | Increases steadily |
| `bus_enqueued` | Total messages enqueued | Slightly > published |
| `bus_dropped` | Messages dropped | 0 or minimal |
| `bus_throughput_msg_s` | Messages per second | Matches sampling rate |

### UI Metrics

| Metric | Description | Good Value |
|--------|-------------|------------|
| `ui_queue_size` | Current queue depth | Low and not pinned at `queue_max` |
| `ui_lag_s` | Source age of latest plotted data | Stable and within expected signal cadence |
| `ui_updates_sent` | Total updates sent | Increases at refresh_hz |
| `ui_incremental_updates` | Incremental updates | >> Full updates |
| `ui_full_updates` | Full snapshots sent | ~1 per 30 incremental |
| `ui_updates_dropped` | Updates dropped | 0 or minimal |
| `ui_update_rate_hz` | Updates per second | ≈ refresh_hz config |

### Acquisition Metrics

| Metric | Description | Good Value |
|--------|-------------|------------|
| `acq_batches` | Total batches received | Increases steadily |
| `acq_samples` | Total samples received | batch_size × batches |
| `acq_batch_rate_hz` | Batches per second | Matches configuration |
| `acq_rtt_mean_ms` | Average round-trip time | <100ms typical |
| `acq_rtt_max_ms` | Maximum RTT | <500ms |

### System Metrics

| Metric | Description | Good Value |
|--------|-------------|------------|
| `sys_cpu_percent` | CPU usage | <80% average |
| `sys_memory_rss_mb` | Resident memory | Stable, not growing |
| `sys_threads` | Active threads | Stable count |
| `sys_open_files` | Open file handles | <100 typical |

## Interpreting Results

### Healthy 24-Hour Run @ 1Hz

```
Bus Statistics:
  Total messages published: 86,400
  Total messages dropped: 0
  Average throughput: 1.00 msg/s
  
UI Statistics:
  Total updates sent: 36,000 (10Hz × 3600s)
  Incremental updates: 34,800
  Full updates: 1,200
  Incremental/Full ratio: 29.0:1  ← Good!
  Average lag: 0.15 s  ← Excellent!
  Max lag: 0.8 s  ← Excellent!
  Average queue size: 0.2  ← Perfect!
  Average IPC bandwidth: 2.5 KB/s  ← 99% reduction vs old!
  
System Resources:
  Average CPU: 12.5%  ← Low overhead
  Peak Memory: 245 MB  ← Stable
```

### Warning Signs

**High UI Lag**
```
Average lag: 5.2 s  ← BAD
Max lag: 15.0 s  ← BAD
```
→ Check `display_points`, `decimation`, `refresh_hz` settings

**Queue Filling Up**
```
Average queue size: 1.8  ← Close to max
Max queue size: 2  ← Hitting limit
```
→ UI process falling behind, check CPU usage

**Excessive Drops**
```
Bus messages dropped: 1,234  ← Bad
UI updates dropped: 567  ← Bad
```
→ Backpressure issues, slow down acquisition or UI

**High Bandwidth**
```
Average IPC bandwidth: 150 KB/s  ← Still high!
```
→ Check if incremental updates are working (ratio should be ~30:1)

## Troubleshooting

### "UI lag keeps growing"

1. Check `ui_update_rate_hz` - should match `refresh_hz` config
2. Verify `ui_incremental_updates / ui_full_updates` ratio is ~30:1
3. Ensure `display_points ≤ 2000`
4. Try lowering `refresh_hz` (30 → 10 Hz)

### "High CPU usage"

1. Check `acq_batch_rate_hz` - might be sampling too fast
2. Lower `refresh_hz` for UI
3. Increase `ingest_nth` to subsample data
4. Check for plugin overhead

### "Memory growing"

1. Check `max_points` limit
2. Verify old data is being trimmed (check `window_seconds`)
3. Look for plugin memory leaks
4. Enable `--tracemalloc` to find allocations

### "Queue fills up intermittently"

This is normal during startup or after pause/resume. Check:
- Does it settle back to 0-2 after a few seconds?
- Is lag stable (<1s)?

If queue stays full:
- UI rendering is too slow
- Try `display_points = 1000` or lower
- Reduce `refresh_hz`

## Best Practices

### For Long-Run Experiments

```bash
# Run overnight benchmark
python -m src.cli bench configs/longrun-24h-example.yaml \
    --duration 28800 \  # 8 hours
    --interval 10 \     # Sample every 10s (less overhead)
    --out data/longrun-test
```

Then analyze:
```bash
python analyze_benchmark.py data/longrun-test/performance_*.csv
```

Look for:
- ✓ Lag stays <1s throughout
- ✓ Memory plateaus (not growing)
- ✓ Queue size stays low
- ✓ Incremental/Full ratio ~30:1

### For Stress Testing

```yaml
# config: stress-test.yaml
devices:
  - id: dmm1
    # ... 10+ devices

signals:
  - # ... 50+ signals @ 10Hz

ui:
  window_seconds: 86400
  max_points: 500000
  display_points: 2000  # Keep this low!
  refresh_hz: 10
  queue_size: 2
  decimation: lttb
```

```bash
python -m src.cli bench configs/stress-test.yaml --duration 600
```

Watch for warnings in analysis output.

## Automated Testing

### Regression Testing

Run benchmark before/after changes:

```bash
# Baseline
git checkout main
python -m src.cli bench configs/test.yaml --out data/baseline

# After changes
git checkout feature/my-changes
python -m src.cli bench configs/test.yaml --out data/after-changes

# Compare
python analyze_benchmark.py data/baseline/performance_*.csv
python analyze_benchmark.py data/after-changes/performance_*.csv
```

Compare:
- UI lag (should not increase)
- CPU usage (should not increase)
- IPC bandwidth (lower is better)
- Memory usage (stable is good)

### CI/CD Integration

```bash
# Run quick benchmark in CI
python -m src.cli bench configs/ci-test.yaml --duration 30

# Fail if lag > 1s
python -c "
import pandas as pd
df = pd.read_csv('data/benchmarks/performance_*.csv')
assert df['ui_lag_s'].max() < 1.0, 'UI lag exceeded threshold'
"
```

## Advanced: Custom Monitoring

### Embed Monitor in Your Code

```python
from src.core.services.acquisition.performance_monitor import PerformanceMonitor

monitor = PerformanceMonitor(
    output_dir=Path("data/my-experiment"),
    interval_s=1.0,
    enable_tracemalloc=False
)

monitor.start()

# Run your experiment
# ...

monitor.stop()
```

### Access Metrics Programmatically

```python
import pandas as pd

df = pd.read_csv("data/benchmarks/performance_*.csv")

# Check for issues
max_lag = df['ui_lag_s'].max()
if max_lag > 1.0:
    print(f"WARNING: High lag detected: {max_lag}s")

# Calculate incremental ratio
ratio = df['ui_incremental_updates'].iloc[-1] / df['ui_full_updates'].iloc[-1]
print(f"Incremental/Full ratio: {ratio:.1f}:1")
```

## Summary

The monitoring system provides comprehensive insights into LabDAQ performance:

1. **Run benchmarks** during development and testing
2. **Analyze results** to find bottlenecks
3. **Compare** before/after changes
4. **Verify** long-run stability

Key metrics to watch:
- **UI lag < 1s** (critical for real-time)
- **Queue size < 2** (shows good flow control)
- **Incremental ratio ~30:1** (confirms optimization working)
- **Stable memory** (no leaks)

Use benchmarking to validate that your experiment configuration will run reliably for the required duration!

