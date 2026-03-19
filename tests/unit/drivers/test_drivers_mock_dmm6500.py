from __future__ import annotations

import time

import pytest
from src.core.models import ReadMode, ReadSettings
from src.drivers.mock_dmm6500 import MockDmm6500
from src.drivers.registry import (
    create_driver_for_session,
    discover_driver_cls,
    iter_registered_drivers,
)
from src.drivers.session.base import InstrumentSession
from src.drivers.session.exceptions import SessionCommunicationError


class MockSession(InstrumentSession):
    """In-memory fake instrument session for testing drivers."""

    def __init__(self, resource_name: str, idn: str = "MOCK,DMM6500"):
        super().__init__()
        self._resource_name = resource_name
        self._idn = idn
        self.writes: list[str] = []
        self.queries: list[str] = []

    @property
    def resource_name(self) -> str:
        return self._resource_name

    def write(self, cmd: str) -> None:
        self.writes.append(cmd)

    def read(self) -> str:
        return ""

    def query(self, cmd: str) -> str:
        self.queries.append(cmd)
        if cmd.strip().upper() == "*IDN?":
            return self._idn
        return "0"

    def query_binary_values(self, cmd: str, **kwargs):
        self.queries.append(cmd)
        return []

    def close(self) -> None:
        pass


def test_mock_driver_is_registered() -> None:
    drivers = iter_registered_drivers()
    assert any(d is MockDmm6500 for d in drivers)


def test_detect_with_idn() -> None:
    sess = MockSession("GPIB0::1::INSTR", idn="MOCK,DMM6500,123")
    assert MockDmm6500.detect(sess)


def test_discover_driver_cls_prefers_hint() -> None:
    sess = MockSession("MOCK_DMM6500::SIM")
    cls = discover_driver_cls(sess, driver_hint="mockdmm6500")
    assert cls is MockDmm6500
    drv = create_driver_for_session("dev1", sess, driver_hint="mockdmm6500")
    assert isinstance(drv, MockDmm6500)


def test_signal_schema_contains_waveform_and_dmm_fields() -> None:
    schema = MockDmm6500.get_signal_config_definition()
    names = {param.name for param in schema.parameters}
    assert {"mode", "range", "nplc", "waveform", "frequency_hz", "amplitude"}.issubset(names)


def test_configure_channels_single_and_buffered_normalization() -> None:
    sess = MockSession("MOCK_DMM6500::SIM")
    dev = MockDmm6500("dev1", sess)

    single_settings = ReadSettings(
        mode=ReadMode.SINGLE,
        rate_hz=10.0,
        batch_size=10,
        options={"waveform": "sine", "nplc": 0.01},
    )
    buffered_settings = ReadSettings(
        mode=ReadMode.BUFFERED,
        rate_hz=50.0,
        batch_size=32,
        options={"waveform": "steps", "nplc": 0.01, "step_count": 4},
    )

    dev.configure_channels({"ch1": single_settings})
    assert dev._channel_settings["ch1"].batch_size == 1

    dev.configure_channels({"ch1": buffered_settings})
    assert dev._channel_settings["ch1"].batch_size == 32


def test_configure_channels_accepts_signal_key_when_channel_option_present() -> None:
    sess = MockSession("MOCK_DMM6500::SIM")
    dev = MockDmm6500("dev1", sess)

    settings = ReadSettings(
        mode=ReadMode.SINGLE,
        rate_hz=5.0,
        batch_size=1,
        options={"waveform": "sine", "nplc": 0.01, "channel": "ch1"},
    )

    dev.configure_channels({"sig_voltage": settings})
    assert "ch1" in dev._channel_settings


def test_read_single_and_buffered_shapes_and_meta() -> None:
    sess = MockSession("MOCK_DMM6500::SIM")
    dev = MockDmm6500("dev1", sess)
    dev.configure_device(
        {"transport_latency_ms": 0.0, "transport_jitter_ms": 0.0, "random_seed": 1}
    )

    single_settings = ReadSettings(
        mode=ReadMode.SINGLE,
        rate_hz=20.0,
        batch_size=8,
        options={"waveform": "cosine", "nplc": 0.01},
    )
    buffered_settings = ReadSettings(
        mode=ReadMode.BUFFERED,
        rate_hz=50.0,
        batch_size=16,
        options={"waveform": "triangle", "nplc": 0.01},
    )

    dev.configure_channels({"ch1": single_settings})
    dev.start_acquisition()
    single_chunk = dev.read()["ch1"]
    assert single_chunk.values.shape == (1,)
    assert single_chunk.dt is None
    assert single_chunk.meta.get("mode") == "single"
    assert single_chunk.meta.get("waveform") == "cosine"

    dev.configure_channels({"ch1": buffered_settings})
    dev.start_acquisition()
    buffered_chunk = dev.read()["ch1"]
    assert buffered_chunk.values.shape == (16,)
    assert buffered_chunk.dt == pytest.approx(0.02, rel=1e-2)
    assert buffered_chunk.meta.get("mode") == "buffered"


def test_nplc_timing_slows_single_reads() -> None:
    sess = MockSession("MOCK_DMM6500::SIM")
    dev = MockDmm6500("dev1", sess)
    dev.configure_device({"transport_latency_ms": 0.0, "transport_jitter_ms": 0.0})

    settings = ReadSettings(
        mode=ReadMode.SINGLE,
        rate_hz=1000.0,
        batch_size=1,
        options={"nplc": 5.0, "waveform": "sine"},
    )
    dev.configure_channels({"ch1": settings})
    dev.start_acquisition()

    t0 = time.perf_counter()
    _ = dev.read()
    elapsed = time.perf_counter() - t0

    assert elapsed >= 0.07


def test_periodic_offline_raises_and_recovers() -> None:
    sess = MockSession("MOCK_DMM6500::SIM")
    dev = MockDmm6500("dev1", sess)
    dev.configure_device(
        {
            "transport_latency_ms": 0.0,
            "transport_jitter_ms": 0.0,
            "offline_enabled": True,
            "offline_period_h": 0.001,
            "offline_duration_s": 0.05,
            "offline_initial_delay_s": 0.02,
            "offline_jitter_s": 0.0,
        }
    )

    settings = ReadSettings(
        mode=ReadMode.SINGLE,
        rate_hz=50.0,
        batch_size=1,
        options={"nplc": 0.01, "waveform": "sine"},
    )
    dev.configure_channels({"ch1": settings})
    dev.start_acquisition()

    _ = dev.read()

    time.sleep(0.03)
    with pytest.raises(SessionCommunicationError):
        dev.read()

    time.sleep(0.08)
    recovered = dev.read()["ch1"]
    assert recovered.values.shape == (1,)


def test_force_offline_blocks_all_reads() -> None:
    sess = MockSession("MOCK_DMM6500::SIM")
    dev = MockDmm6500("dev1", sess)
    dev.configure_device({"force_offline": True})

    settings = ReadSettings(
        mode=ReadMode.SINGLE,
        rate_hz=2.0,
        batch_size=1,
        options={"nplc": 0.01},
    )
    dev.configure_channels({"ch1": settings})
    dev.start_acquisition()

    with pytest.raises(SessionCommunicationError):
        dev.read()
