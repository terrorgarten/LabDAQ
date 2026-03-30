from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class PsuConnectionPresentation:
    badge: str
    tone: str
    detail: str
    status_line: str


def derive_connection_presentation(
    *,
    is_connected: bool,
    last_error: str | None,
    connect_in_progress: bool,
) -> PsuConnectionPresentation:
    if is_connected:
        return PsuConnectionPresentation(
            badge="CONNECTED",
            tone="active",
            detail="Device connected. Ready to start.",
            status_line="Connected. You can start ramping.",
        )

    if connect_in_progress:
        return PsuConnectionPresentation(
            badge="NOT CONNECTED",
            tone="idle",
            detail="Trying to connect with current device settings...",
            status_line="Connecting to PSU...",
        )

    if last_error:
        return PsuConnectionPresentation(
            badge="NOT CONNECTED",
            tone="error",
            detail=f"Connection failed: {last_error}",
            status_line="Not connected. Fix settings and click Connect.",
        )

    return PsuConnectionPresentation(
        badge="NOT CONNECTED",
        tone="idle",
        detail="Disconnected. Enter device settings and click Connect.",
        status_line="Not connected. Click Connect to verify device connection.",
    )
