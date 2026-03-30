from __future__ import annotations

from typing import Any

DEFAULT_SM15_PORT = 8462


def coerce_sm15_port(port_value: Any, *, context: str) -> int:
    try:
        port = int(port_value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{context}.device_options.port must be an integer in [1, 65535]") from exc
    if not (1 <= port <= 65535):
        raise ValueError(f"{context}.device_options.port must be in [1, 65535]")
    return port


def parse_sm15_endpoint(address_value: Any, *, port_value: Any | None = None, context: str = "device") -> tuple[str, int]:
    address = str(address_value or "").strip()
    if address.lower().startswith("tcp://"):
        address = address[6:].strip()
    if not address:
        raise ValueError(f"{context}.device_options.host is required for sm15")

    parsed_host = address
    parsed_port: int | None = None

    if address.startswith("["):
        closing_index = address.find("]")
        if closing_index > 0:
            parsed_host = address[1:closing_index].strip()
            suffix = address[closing_index + 1 :].strip()
            if suffix.startswith(":") and suffix[1:].isdigit():
                parsed_port = int(suffix[1:])
    elif address.count(":") == 1:
        host_candidate, port_candidate = address.rsplit(":", 1)
        if port_candidate.isdigit():
            parsed_host = host_candidate.strip()
            parsed_port = int(port_candidate)

    if not parsed_host:
        raise ValueError(f"{context}.device_options.host is required for sm15")

    effective_port = port_value if port_value is not None else parsed_port
    if effective_port is None:
        effective_port = DEFAULT_SM15_PORT
    return parsed_host, coerce_sm15_port(effective_port, context=context)

