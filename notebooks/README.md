# Analysis Notebooks

These notebooks are built around the existing run folder layout:

- `data/<run>/big.yaml`
- `data/<run>/data/*.csv`
- `data/<run>/data/ui_debug_metrics*.csv`
- `data/<run>/data/metrics/*_supervisor_metrics.csv`
- `data/<run>/data/metrics/*_supervisor_events.jsonl`
- `data/<run>/logs/*.log`

They also tolerate the flatter layout used by some exported runs:

- `data/<run>/*.csv`
- `data/<run>/ui_debug_metrics*.csv`
- `data/<run>/metrics/*`
- `data/<run>/run_configs/*`

Use:

- [`01_run_diagnostics.ipynb`](/C:/Users/mkonopik/PycharmProjects/labdaq/notebooks/01_run_diagnostics.ipynb) for an end-to-end view of one run
- [`02_csv_integrity.ipynb`](/C:/Users/mkonopik/PycharmProjects/labdaq/notebooks/02_csv_integrity.ipynb) for CSV consistency and plugin-output coverage
- [`03_compare_runs.ipynb`](/C:/Users/mkonopik/PycharmProjects/labdaq/notebooks/03_compare_runs.ipynb) to compare multiple run folders under `data/`
- [`04_ui_long_run_forensics.ipynb`](/C:/Users/mkonopik/PycharmProjects/labdaq/notebooks/04_ui_long_run_forensics.ipynb) for UI queue/lag/drop analysis on long or partial runs, even when only CSV + UI debug files are available

The notebooks use [`analysis_utils.py`](/C:/Users/mkonopik/PycharmProjects/labdaq/notebooks/analysis_utils.py), which is tolerant of both the older metric schema in `buggy8.16` and the current hardened supervisor metrics.
