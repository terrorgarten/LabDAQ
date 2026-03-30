from src.ui.psu_status_model import derive_connection_presentation


def test_disconnected_default_state() -> None:
    presentation = derive_connection_presentation(
        is_connected=False,
        last_error=None,
        connect_in_progress=False,
    )
    assert presentation.badge == "NOT CONNECTED"
    assert presentation.tone == "idle"


def test_connected_state() -> None:
    presentation = derive_connection_presentation(
        is_connected=True,
        last_error=None,
        connect_in_progress=False,
    )
    assert presentation.badge == "CONNECTED"
    assert presentation.tone == "active"
    assert "Ready to start" in presentation.detail


def test_connection_in_progress_keeps_disconnected_badge() -> None:
    presentation = derive_connection_presentation(
        is_connected=False,
        last_error=None,
        connect_in_progress=True,
    )
    assert presentation.badge == "NOT CONNECTED"
    assert "Connecting" in presentation.status_line


def test_connection_error_message() -> None:
    presentation = derive_connection_presentation(
        is_connected=False,
        last_error="host unreachable",
        connect_in_progress=False,
    )
    assert presentation.badge == "NOT CONNECTED"
    assert presentation.tone == "error"
    assert "host unreachable" in presentation.detail
