from __future__ import annotations

import csv
import shutil
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, TextIO
from uuid import uuid4


class CsvVerticalizationCancelled(Exception):
    """Raised when CSV verticalization is cancelled by the caller."""


@dataclass(frozen=True)
class CsvVerticalizationProgress:
    phase: str
    message: str
    overall_progress: float
    eta_s: float | None


@dataclass
class _SignalBufferState:
    signal_id: str
    kind: str
    temp_path: Path
    width: int
    row_count: int = 0
    file_handle: TextIO | None = None
    writer: csv.writer | None = None


ProgressCallback = Callable[[CsvVerticalizationProgress], None]
CancelCallback = Callable[[], bool]

_SPLIT_PROGRESS_WEIGHT = 0.7
_MERGE_PROGRESS_WEIGHT = 0.3
_PROGRESS_EMIT_INTERVAL_S = 0.1
_PROGRESS_EMIT_ROW_INTERVAL = 500


def build_verticalized_csv_path(input_path: str | Path) -> Path:
    source = Path(input_path).expanduser()
    suffix = source.suffix or ".csv"
    candidate = source.with_name(f"{source.stem}_vertical{suffix}")
    if not candidate.exists():
        return candidate

    index = 2
    while True:
        candidate = source.with_name(f"{source.stem}_vertical_{index}{suffix}")
        if not candidate.exists():
            return candidate
        index += 1


def verticalize_csv_output(
    input_path: str | Path,
    output_path: str | Path | None = None,
    *,
    progress_callback: ProgressCallback | None = None,
    cancel_requested: CancelCallback | None = None,
) -> Path:
    source = Path(input_path).expanduser().resolve()
    if not source.exists():
        raise FileNotFoundError(f"Input CSV not found: {source}")
    if not source.is_file():
        raise ValueError(f"Input path is not a file: {source}")

    target = (
        Path(output_path).expanduser()
        if output_path is not None
        else build_verticalized_csv_path(source)
    )
    target = target.resolve()
    if source == target:
        raise ValueError("Output CSV path must be different from the input CSV path.")
    target.parent.mkdir(parents=True, exist_ok=True)

    _emit_progress(progress_callback, "count", "Counting input rows...", 0.0, started_at=None)
    total_rows = _count_data_rows(source)
    if total_rows <= 0:
        raise ValueError("Input CSV contains no data rows.")

    started_at = time.time()
    work_dir = _create_work_dir(target.parent)

    try:
        signal_states = _split_input_by_signal(
            source,
            work_dir,
            total_rows=total_rows,
            progress_callback=progress_callback,
            cancel_requested=cancel_requested,
            started_at=started_at,
        )
        max_rows = max(state.row_count for state in signal_states)
        _merge_signal_buffers(
            signal_states,
            target,
            total_rows=max_rows,
            progress_callback=progress_callback,
            cancel_requested=cancel_requested,
            started_at=started_at,
        )
    except Exception:
        if target.exists():
            try:
                target.unlink()
            except OSError:
                pass
        raise
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)

    _emit_progress(progress_callback, "done", f"Created {target.name}", 1.0, started_at)
    return target


def _count_data_rows(input_path: Path) -> int:
    with input_path.open("r", newline="", encoding="utf-8") as handle:
        reader = csv.reader(handle)
        try:
            next(reader)
        except StopIteration:
            return 0
        return sum(1 for row in reader if row)


def _create_work_dir(base_dir: Path) -> Path:
    work_dir = base_dir / f".labdaq_verticalize_{uuid4().hex}"
    work_dir.mkdir(parents=False, exist_ok=False)
    return work_dir


def _split_input_by_signal(
    input_path: Path,
    temp_dir: Path,
    *,
    total_rows: int,
    progress_callback: ProgressCallback | None,
    cancel_requested: CancelCallback | None,
    started_at: float,
) -> list[_SignalBufferState]:
    signal_states: list[_SignalBufferState] = []
    state_by_signal: dict[str, _SignalBufferState] = {}
    last_emit_s = 0.0

    try:
        with input_path.open("r", newline="", encoding="utf-8") as handle:
            reader = csv.DictReader(handle)
            fieldnames = set(reader.fieldnames or [])
            required_columns = {"timestamp", "signal_id", "value", "value_x", "value_y"}
            missing = sorted(required_columns - fieldnames)
            if missing:
                raise ValueError(
                    "Input CSV is missing required columns: " + ", ".join(missing)
                )

            for row_number, row in enumerate(reader, start=1):
                _raise_if_cancelled(cancel_requested)

                if not row:
                    continue

                signal_id = _clean_cell(row.get("signal_id"))
                if not signal_id:
                    raise ValueError(f"Row {row_number + 1} is missing signal_id.")

                timestamp = _clean_cell(row.get("timestamp"))
                if not timestamp:
                    raise ValueError(f"Row {row_number + 1} is missing timestamp.")

                value_x = _clean_cell(row.get("value_x"))
                value_y = _clean_cell(row.get("value_y"))
                row_kind = "xy" if value_x or value_y else "scalar"

                state = state_by_signal.get(signal_id)
                if state is None:
                    state = _SignalBufferState(
                        signal_id=signal_id,
                        kind=row_kind,
                        temp_path=temp_dir / f"signal_{len(signal_states):05d}.csv",
                        width=3 if row_kind == "xy" else 2,
                    )
                    state.file_handle = state.temp_path.open("w", newline="", encoding="utf-8")
                    state.writer = csv.writer(state.file_handle)
                    state_by_signal[signal_id] = state
                    signal_states.append(state)
                elif state.kind != row_kind:
                    raise ValueError(
                        f"Signal '{signal_id}' mixes scalar rows with x/y rows; "
                        "conversion is ambiguous."
                    )

                assert state.writer is not None
                if state.kind == "xy":
                    state.writer.writerow([timestamp, value_x, value_y])
                else:
                    value = _clean_cell(row.get("value"))
                    state.writer.writerow([timestamp, value])
                state.row_count += 1

                if _should_emit_progress(row_number, total_rows, last_emit_s):
                    overall = (row_number / total_rows) * _SPLIT_PROGRESS_WEIGHT
                    _emit_progress(
                        progress_callback,
                        "split",
                        f"Grouping samples by signal ({row_number:,}/{total_rows:,})",
                        overall,
                        started_at,
                    )
                    last_emit_s = time.time()
    finally:
        for state in signal_states:
            if state.file_handle is not None:
                state.file_handle.close()
                state.file_handle = None
                state.writer = None

    if not signal_states:
        raise ValueError("Input CSV contains no usable signal rows.")

    _emit_progress(
        progress_callback,
        "split",
        f"Grouped {total_rows:,} samples across {len(signal_states)} signals",
        _SPLIT_PROGRESS_WEIGHT,
        started_at,
    )
    return signal_states


def _merge_signal_buffers(
    signal_states: list[_SignalBufferState],
    output_path: Path,
    *,
    total_rows: int,
    progress_callback: ProgressCallback | None,
    cancel_requested: CancelCallback | None,
    started_at: float,
) -> None:
    readers: list[tuple[_SignalBufferState, csv.reader]] = []
    handles: list[TextIO] = []
    last_emit_s = 0.0

    try:
        for state in signal_states:
            handle = state.temp_path.open("r", newline="", encoding="utf-8")
            handles.append(handle)
            readers.append((state, csv.reader(handle)))

        with output_path.open("w", newline="", encoding="utf-8") as output_handle:
            writer = csv.writer(output_handle)
            writer.writerow(_build_output_header(signal_states))

            for row_index in range(total_rows):
                _raise_if_cancelled(cancel_requested)

                output_row: list[str] = []
                display_timestamp = ""
                for state, reader in readers:
                    try:
                        signal_row = next(reader)
                        if not display_timestamp:
                            display_timestamp = signal_row[0]
                        output_row.extend(signal_row)
                    except StopIteration:
                        output_row.extend([""] * state.width)
                writer.writerow([_format_human_time(display_timestamp)] + output_row)

                processed_rows = row_index + 1
                if _should_emit_progress(processed_rows, total_rows, last_emit_s):
                    overall = _SPLIT_PROGRESS_WEIGHT + (
                        processed_rows / total_rows
                    ) * _MERGE_PROGRESS_WEIGHT
                    _emit_progress(
                        progress_callback,
                        "merge",
                        f"Writing verticalized CSV ({processed_rows:,}/{total_rows:,})",
                        overall,
                        started_at,
                    )
                    last_emit_s = time.time()
    finally:
        for handle in handles:
            handle.close()

    _emit_progress(
        progress_callback,
        "merge",
        f"Wrote {total_rows:,} rows to {output_path.name}",
        1.0,
        started_at,
    )


def _build_output_header(signal_states: list[_SignalBufferState]) -> list[str]:
    header: list[str] = ["human_time"]
    for state in signal_states:
        header.append(f"timestamp_{state.signal_id}")
        if state.kind == "xy":
            header.extend([f"{state.signal_id}_x", f"{state.signal_id}_y"])
        else:
            header.append(f"{state.signal_id}_value")
    return header


def _clean_cell(value: object) -> str:
    return str(value or "").strip()


def _format_human_time(timestamp_text: str) -> str:
    if not timestamp_text:
        return ""
    try:
        timestamp_value = float(timestamp_text)
    except (TypeError, ValueError):
        return ""
    return datetime.fromtimestamp(timestamp_value).strftime("%Y-%m-%d %H:%M:%S")


def _should_emit_progress(current: int, total: int, last_emit_s: float) -> bool:
    if current <= 0 or total <= 0:
        return False
    if current >= total:
        return True
    if current % _PROGRESS_EMIT_ROW_INTERVAL == 0:
        return True
    return (time.time() - last_emit_s) >= _PROGRESS_EMIT_INTERVAL_S


def _raise_if_cancelled(cancel_requested: CancelCallback | None) -> None:
    if cancel_requested is not None and cancel_requested():
        raise CsvVerticalizationCancelled("CSV verticalization cancelled by user.")


def _emit_progress(
    callback: ProgressCallback | None,
    phase: str,
    message: str,
    overall_progress: float,
    started_at: float | None,
) -> None:
    if callback is None:
        return

    normalized_progress = min(1.0, max(0.0, float(overall_progress)))
    eta_s = None
    if started_at is not None and normalized_progress > 0.0:
        elapsed_s = max(0.0, time.time() - started_at)
        eta_s = max(0.0, elapsed_s * (1.0 - normalized_progress) / normalized_progress)

    callback(
        CsvVerticalizationProgress(
            phase=phase,
            message=message,
            overall_progress=normalized_progress,
            eta_s=eta_s,
        )
    )
