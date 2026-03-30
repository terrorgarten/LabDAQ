from __future__ import annotations

import pytest

from src.core.services.psu.devices.sm15.endpoint import DEFAULT_SM15_PORT, parse_sm15_endpoint


def test_parse_sm15_endpoint_defaults_to_standard_port() -> None:
    host, port = parse_sm15_endpoint("192.168.0.50")

    assert host == "192.168.0.50"
    assert port == DEFAULT_SM15_PORT


def test_parse_sm15_endpoint_accepts_legacy_host_port_text() -> None:
    host, port = parse_sm15_endpoint("192.168.0.50:8463")

    assert host == "192.168.0.50"
    assert port == 8463


def test_parse_sm15_endpoint_prefers_explicit_port_value() -> None:
    host, port = parse_sm15_endpoint("192.168.0.50:8463", port_value=8462)

    assert host == "192.168.0.50"
    assert port == 8462


@pytest.mark.parametrize("invalid_port", [0, 65536, "abc"])
def test_parse_sm15_endpoint_rejects_invalid_port_values(invalid_port: object) -> None:
    with pytest.raises(ValueError, match="port"):
        parse_sm15_endpoint("192.168.0.50", port_value=invalid_port)


def test_parse_sm15_endpoint_requires_host() -> None:
    with pytest.raises(ValueError, match="host"):
        parse_sm15_endpoint("")


