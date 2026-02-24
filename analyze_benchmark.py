"""Analyze and plot performance benchmark results.

Usage:
    python analyze_benchmark.py data/benchmarks/performance_20260209_143022.csv
"""
import argparse
import sys
from pathlib import Path

import matplotlib.pyplot as plt
import pandas as pd


def plot_benchmark_results(csv_path: Path, output_dir: Path = None):
    """Generate analysis plots from benchmark CSV."""

    if output_dir is None:
        output_dir = csv_path.parent / "plots"
    output_dir.mkdir(parents=True, exist_ok=True)

    # Load data
    df = pd.read_csv(csv_path)

    # Create figure with subplots
    fig, axes = plt.subplots(4, 2, figsize=(15, 12))
    fig.suptitle(f'Performance Analysis: {csv_path.name}', fontsize=16)

    # 1. Bus Throughput
    ax = axes[0, 0]
    ax.plot(df['elapsed_s'], df['bus_throughput_msg_s'], 'b-', label='Messages/s')
    ax.set_xlabel('Time (s)')
    ax.set_ylabel('Throughput (msg/s)')
    ax.set_title('Bus Message Throughput')
    ax.grid(True, alpha=0.3)
    ax.legend()

    # 2. Bus Metrics
    ax = axes[0, 1]
    ax.plot(df['elapsed_s'], df['bus_published'], 'g-', label='Published')
    ax.plot(df['elapsed_s'], df['bus_enqueued'], 'b-', label='Enqueued')
    ax.plot(df['elapsed_s'], df['bus_dropped'], 'r-', label='Dropped')
    ax.set_xlabel('Time (s)')
    ax.set_ylabel('Count')
    ax.set_title('Bus Cumulative Metrics')
    ax.grid(True, alpha=0.3)
    ax.legend()

    # 3. UI Queue Size
    ax = axes[1, 0]
    ax.plot(df['elapsed_s'], df['ui_queue_size'], 'orange', label='Queue Size')
    ax.axhline(y=df['ui_queue_max'].iloc[0] if 'ui_queue_max' in df else 2,
               color='r', linestyle='--', label='Queue Max')
    ax.set_xlabel('Time (s)')
    ax.set_ylabel('Queue Size')
    ax.set_title('UI Queue Size (Should stay low!)')
    ax.grid(True, alpha=0.3)
    ax.legend()

    # 4. UI Lag
    ax = axes[1, 1]
    ax.plot(df['elapsed_s'], df['ui_lag_s'], 'r-', label='Lag (s)')
    ax.axhline(y=1.0, color='orange', linestyle='--', label='1 second threshold')
    ax.set_xlabel('Time (s)')
    ax.set_ylabel('Lag (seconds)')
    ax.set_title('UI Lag (Should be < 1s)')
    ax.grid(True, alpha=0.3)
    ax.legend()

    # 5. UI Update Types
    ax = axes[2, 0]
    ax.plot(df['elapsed_s'], df['ui_incremental_updates'], 'g-', label='Incremental')
    ax.plot(df['elapsed_s'], df['ui_full_updates'], 'b-', label='Full')
    ax.plot(df['elapsed_s'], df['ui_updates_dropped'], 'r-', label='Dropped')
    ax.set_xlabel('Time (s)')
    ax.set_ylabel('Count')
    ax.set_title('UI Update Types')
    ax.grid(True, alpha=0.3)
    ax.legend()

    # 6. UI Bandwidth
    ax = axes[2, 1]
    ui_bandwidth_kb = df['ui_bytes_sent'].diff() / df['elapsed_s'].diff() / 1024
    ax.plot(df['elapsed_s'][1:], ui_bandwidth_kb[1:], 'm-', label='KB/s')
    ax.set_xlabel('Time (s)')
    ax.set_ylabel('Bandwidth (KB/s)')
    ax.set_title('UI IPC Bandwidth')
    ax.grid(True, alpha=0.3)
    ax.legend()

    # 7. System Resources
    ax = axes[3, 0]
    ax.plot(df['elapsed_s'], df['sys_cpu_percent'], 'b-', label='CPU %')
    ax2 = ax.twinx()
    ax2.plot(df['elapsed_s'], df['sys_memory_rss_mb'], 'r-', label='Memory (MB)')
    ax.set_xlabel('Time (s)')
    ax.set_ylabel('CPU %', color='b')
    ax2.set_ylabel('Memory (MB)', color='r')
    ax.set_title('System Resources')
    ax.grid(True, alpha=0.3)
    ax.legend(loc='upper left')
    ax2.legend(loc='upper right')

    # 8. Acquisition Performance
    ax = axes[3, 1]
    ax.plot(df['elapsed_s'], df['acq_batch_rate_hz'], 'g-', label='Batch Rate (Hz)')
    if 'acq_rtt_mean_ms' in df and df['acq_rtt_mean_ms'].notna().any():
        ax2 = ax.twinx()
        ax2.plot(df['elapsed_s'], df['acq_rtt_mean_ms'], 'orange', label='RTT (ms)')
        ax2.set_ylabel('RTT (ms)', color='orange')
        ax2.legend(loc='upper right')
    ax.set_xlabel('Time (s)')
    ax.set_ylabel('Batch Rate (Hz)', color='g')
    ax.set_title('Acquisition Performance')
    ax.grid(True, alpha=0.3)
    ax.legend(loc='upper left')

    plt.tight_layout()

    # Save plot
    plot_path = output_dir / f"{csv_path.stem}_analysis.png"
    plt.savefig(plot_path, dpi=300, bbox_inches='tight')
    print(f"Plot saved to: {plot_path}")

    # Show summary statistics
    print("\n=== PERFORMANCE SUMMARY ===\n")

    print("Bus Statistics:")
    print(f"  Total messages published: {df['bus_published'].iloc[-1]:,}")
    print(f"  Total messages dropped: {df['bus_dropped'].iloc[-1]:,}")
    print(f"  Average throughput: {df['bus_throughput_msg_s'].mean():.2f} msg/s")
    print(f"  Peak throughput: {df['bus_throughput_msg_s'].max():.2f} msg/s")

    print("\nUI Statistics:")
    print(f"  Total updates sent: {df['ui_updates_sent'].iloc[-1]:,}")
    print(f"  Total updates dropped: {df['ui_updates_dropped'].iloc[-1]:,}")
    print(f"  Incremental updates: {df['ui_incremental_updates'].iloc[-1]:,}")
    print(f"  Full updates: {df['ui_full_updates'].iloc[-1]:,}")
    ratio = df['ui_incremental_updates'].iloc[-1] / max(1, df['ui_full_updates'].iloc[-1])
    print(f"  Incremental/Full ratio: {ratio:.1f}:1")
    print(f"  Average lag: {df['ui_lag_s'].mean():.3f} s")
    print(f"  Max lag: {df['ui_lag_s'].max():.3f} s")
    print(f"  Average queue size: {df['ui_queue_size'].mean():.2f}")
    print(f"  Max queue size: {df['ui_queue_size'].max()}")

    avg_bandwidth = ui_bandwidth_kb[1:].mean()
    print(f"  Average IPC bandwidth: {avg_bandwidth:.2f} KB/s")

    print("\nAcquisition Statistics:")
    print(f"  Total batches: {df['acq_batches'].iloc[-1]:,}")
    print(f"  Total samples: {df['acq_samples'].iloc[-1]:,}")
    print(f"  Average batch rate: {df['acq_batch_rate_hz'].mean():.2f} Hz")
    if 'acq_rtt_mean_ms' in df and df['acq_rtt_mean_ms'].notna().any():
        print(f"  Average RTT: {df['acq_rtt_mean_ms'].mean():.2f} ms")
        print(f"  Max RTT: {df['acq_rtt_max_ms'].max():.2f} ms")

    print("\nSystem Resources:")
    print(f"  Average CPU: {df['sys_cpu_percent'].mean():.2f}%")
    print(f"  Peak CPU: {df['sys_cpu_percent'].max():.2f}%")
    print(f"  Average Memory: {df['sys_memory_rss_mb'].mean():.2f} MB")
    print(f"  Peak Memory: {df['sys_memory_rss_mb'].max():.2f} MB")
    print(f"  Average Threads: {df['sys_threads'].mean():.1f}")

    # Check for problems
    print("\n=== HEALTH CHECK ===\n")

    issues = []

    if df['ui_lag_s'].max() > 1.0:
        issues.append(f"⚠ UI lag exceeded 1 second (max: {df['ui_lag_s'].max():.2f}s)")

    if df['ui_queue_size'].max() >= df['ui_queue_max'].iloc[0]:
        issues.append(f"⚠ UI queue filled up (max: {df['ui_queue_size'].max()})")

    if df['bus_dropped'].iloc[-1] > 100:
        issues.append(f"⚠ High bus message drops ({df['bus_dropped'].iloc[-1]:,})")

    if df['ui_updates_dropped'].iloc[-1] > 10:
        issues.append(f"⚠ UI updates dropped ({df['ui_updates_dropped'].iloc[-1]:,})")

    if df['sys_cpu_percent'].mean() > 80:
        issues.append(f"⚠ High average CPU usage ({df['sys_cpu_percent'].mean():.1f}%)")

    if issues:
        for issue in issues:
            print(issue)
    else:
        print("✓ No issues detected - performance looks good!")

    print(f"\nFull report saved to: {plot_path}")

    return fig


def main():
    parser = argparse.ArgumentParser(description='Analyze LabDAQ benchmark results')
    parser.add_argument('csv_file', type=Path, help='Path to benchmark CSV file')
    parser.add_argument('-o', '--output', type=Path, help='Output directory for plots')
    parser.add_argument('--show', action='store_true', help='Show plots interactively')

    args = parser.parse_args()

    if not args.csv_file.exists():
        print(f"Error: File not found: {args.csv_file}")
        sys.exit(1)

    fig = plot_benchmark_results(args.csv_file, args.output)

    if args.show:
        plt.show()


if __name__ == '__main__':
    main()

