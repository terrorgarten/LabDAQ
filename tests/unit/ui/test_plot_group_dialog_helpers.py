from __future__ import annotations

from src.ui.configuration.plot_group_dialog import infer_plot_group_id, infer_unnamed_group_name


def test_infer_plot_group_id_uses_window_name() -> None:
    assert infer_plot_group_id("DMM Measurements") == "dmm_measurements"


def test_infer_plot_group_id_falls_back_when_name_is_empty() -> None:
    assert infer_plot_group_id("   ", fallback="legacy_group") == "legacy_group"


def test_infer_unnamed_group_name_uses_first_available_index() -> None:
    groups = [
        {"id": "group_1", "name": "Unnamed Group 1"},
        {"id": "group_3", "name": "Unnamed Group 3"},
    ]
    assert infer_unnamed_group_name(groups) == "Unnamed Group 2"


def test_infer_unnamed_group_name_ignores_current_group_when_editing() -> None:
    groups = [
        {"id": "unnamed_group_1", "name": "Unnamed Group 1"},
        {"id": "unnamed_group_2", "name": "Unnamed Group 2"},
    ]
    assert (
        infer_unnamed_group_name(groups, current_group_id="unnamed_group_2")
        == "Unnamed Group 2"
    )
