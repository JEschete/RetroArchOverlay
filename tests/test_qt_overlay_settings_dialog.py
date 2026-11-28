from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QDialogButtonBox

from retroarch_overlay.core.models import (
    LayoutProfile,
    OverlaySnapshot,
    PanelRow,
    PanelSection,
)
from retroarch_overlay.core.presentation import PanelModule
from retroarch_overlay.local_settings import LocalPluginSettings
from retroarch_overlay.presentation.qt import (
    QtOverlaySettingsDialog,
    QtOverlayWindow,
)


class StubController:
    content_key = None
    last_status = None

    def start(self) -> None:
        return None

    def stop(self) -> None:
        return None

    def drain_latest(self) -> None:
        return None


def _select(combo, value: str) -> None:
    index = combo.findData(value)
    assert index >= 0
    combo.setCurrentIndex(index)


def test_dialog_round_trips_all_preferences_and_bounds_values(qtbot) -> None:
    original = LayoutProfile(
        mode="rail",
        rail_side="left",
        rail_width=420,
        density="normal",
        game_scaling="integer",
        manage_retroarch_window=False,
    )
    saved = []
    dialog = QtOverlaySettingsDialog(
        original,
        "high-contrast",
        0.75,
        lambda *values: saved.append(values),
    )
    qtbot.addWidget(dialog)

    assert dialog.values() == (original, "high-contrast", 0.75)

    dialog.rail_width.setValue(1_000)
    dialog.opacity.setValue(1)
    dialog.save()

    profile, theme, opacity, hidden = saved[0]
    assert profile.rail_width == 640
    assert theme == "high-contrast"
    assert opacity == 0.3
    assert hidden == frozenset()
    assert dialog.result() == QDialog.DialogCode.Accepted


def test_dialog_lists_modules_by_tab_and_returns_unchecked_keys(qtbot) -> None:
    modules = (
        PanelModule("goals", "Goals", "goals"),
        PanelModule("battle", "Battle", "urgent"),
        PanelModule("journal", "Journal", "context"),
        PanelModule("encounters-land", "Land", "area"),
    )
    saved = []
    dialog = QtOverlaySettingsDialog(
        LayoutProfile(),
        "light",
        1.0,
        lambda *values: saved.append(values),
        modules=modules,
        hidden_modules=frozenset({"journal"}),
        game="Game",
    )
    qtbot.addWidget(dialog)

    rows = [
        (item.text(), item.data(Qt.ItemDataRole.UserRole), item.checkState())
        for item in (dialog.modules.item(row) for row in range(dialog.modules.count()))
    ]
    checked, unchecked = Qt.CheckState.Checked, Qt.CheckState.Unchecked
    assert [(text, key) for text, key, _ in rows] == [
        ("Pinned", None),
        ("Battle", "battle"),
        ("Area", None),
        ("Land", "encounters-land"),
        ("Goals", None),
        ("Goals", "goals"),
        ("Other", None),
        ("Journal", "journal"),
    ]
    assert [state for _, key, state in rows if key] == [checked, checked, checked, unchecked]
    assert dialog.modules_label.text() == "Modules shown for Game"

    dialog.modules.item(1).setCheckState(unchecked)
    assert dialog.hidden_modules() == {"battle", "journal"}
    dialog.show_all_modules.click()
    assert dialog.hidden_modules() == frozenset()
    dialog.hide_all_modules.click()
    dialog.save()

    assert saved[0][3] == {module.key for module in modules}


def test_dialog_without_modules_hides_the_module_list(qtbot) -> None:
    dialog = QtOverlaySettingsDialog(LayoutProfile(), "light", 1.0, lambda *_: None)
    qtbot.addWidget(dialog)
    dialog.show()

    assert not dialog.modules.isVisible()
    assert not dialog.show_all_modules.isVisible()
    assert dialog.hidden_modules() == frozenset()


def test_dialog_keeps_persistence_errors_visible(qtbot) -> None:
    def fail(*_values) -> None:
        raise OSError("disk unavailable")

    dialog = QtOverlaySettingsDialog(LayoutProfile(), "light", 1.0, fail)
    qtbot.addWidget(dialog)

    dialog.save()

    assert dialog.result() == 0
    assert dialog.status_label.text() == (
        "Unable to save overlay settings: disk unavailable"
    )


def test_overlay_settings_apply_live_and_persist_together(
    qtbot,
    tmp_path: Path,
) -> None:
    settings = LocalPluginSettings(tmp_path / "local_settings.json")
    settings.save_overlay_preferences(LayoutProfile(), "light", 1.0)
    window = QtOverlayWindow(StubController(), settings=settings)
    qtbot.addWidget(window)
    window.show()

    window.settings_button.click()
    dialog = window._settings_dialog
    assert dialog is not None and dialog.isVisible()
    _select(dialog.mode, "overlay")
    _select(dialog.side, "left")
    _select(dialog.density, "normal")
    _select(dialog.scaling, "fit")
    _select(dialog.theme, "dark")
    dialog.rail_width.setValue(440)
    dialog.opacity.setValue(70)
    dialog.manage_window.setChecked(False)

    save = dialog.buttons.button(QDialogButtonBox.StandardButton.Save)
    assert save is not None
    save.click()

    expected = LayoutProfile(
        mode="overlay",
        rail_side="left",
        rail_width=440,
        density="normal",
        game_scaling="fit",
        manage_retroarch_window=False,
    )
    reloaded = LocalPluginSettings(settings.path)
    assert reloaded.layout_profile() == expected
    assert reloaded.theme() == "dark"
    assert reloaded.overlay_opacity() == 0.7
    assert window._layout_manager.profile == expected
    assert window.theme_name == "dark"
    assert window.windowOpacity() == pytest.approx(0.7, abs=1 / 255)
    assert not dialog.isVisible()


def _module_items(dialog) -> dict[str, object]:
    items = (dialog.modules.item(row) for row in range(dialog.modules.count()))
    return {
        item.data(Qt.ItemDataRole.UserRole): item
        for item in items
        if item.data(Qt.ItemDataRole.UserRole) is not None
    }


def test_unchecked_modules_leave_the_rail_and_stay_hidden_per_game(
    qtbot,
    tmp_path: Path,
) -> None:
    settings = LocalPluginSettings(tmp_path / "local_settings.json")
    battle = PanelSection("Battle", (PanelRow("Wild"),), role="urgent", key="battle")
    rate = PanelSection("EXP · 2×", (PanelRow("Rate 2×"),), role="urgent", key="exp")
    party = PanelSection("Party", (PanelRow("Treecko"),), role="party", key="party")
    journal = PanelSection("Journal · 3 new", (PanelRow("Caught"),), key="journal")
    overworld = OverlaySnapshot("Game", "Route", (rate, party, journal))
    window = QtOverlayWindow(StubController(), settings=settings)
    qtbot.addWidget(window)
    window.show()
    window.render_event(OverlaySnapshot("Game", "Route", (battle, party)))
    window.render_event(overworld)
    assert window.urgent_label.text() == "EXP · 2× · Rate 2×"

    window.settings_button.click()
    dialog = window._settings_dialog
    assert dialog is not None
    items = _module_items(dialog)
    assert set(items) == {"battle", "exp", "party", "journal"}
    assert items["journal"].text() == "Journal"
    items["exp"].setCheckState(Qt.CheckState.Unchecked)
    items["journal"].setCheckState(Qt.CheckState.Unchecked)
    dialog.buttons.button(QDialogButtonBox.StandardButton.Save).click()

    assert [view.section.key for view in window.document_view.state.section_views] == [
        "party"
    ]
    assert not window.urgent_strip.isVisible()
    reloaded = LocalPluginSettings(settings.path)
    assert reloaded.hidden_modules("Game") == {"exp", "journal"}
    assert reloaded.hidden_modules("Other") == frozenset()

    restarted = QtOverlayWindow(StubController(), settings=reloaded)
    qtbot.addWidget(restarted)
    restarted.show()
    restarted.render_event(overworld)
    assert [
        view.section.key for view in restarted.document_view.state.section_views
    ] == ["party"]
    restarted.settings_button.click()
    reopened = restarted._settings_dialog
    assert reopened is not None
    items = _module_items(reopened)
    assert set(items) == {"battle", "exp", "party", "journal"}
    assert items["battle"].checkState() == Qt.CheckState.Checked
    assert items["exp"].checkState() == Qt.CheckState.Unchecked

    reopened.show_all_modules.click()
    reopened.buttons.button(QDialogButtonBox.StandardButton.Save).click()
    assert [
        view.section.key for view in restarted.document_view.state.section_views
    ] == ["exp", "party", "journal"]
    assert LocalPluginSettings(settings.path).hidden_modules("Game") == frozenset()


def test_owner_close_retires_open_settings_dialog(qtbot) -> None:
    window = QtOverlayWindow(StubController())
    qtbot.addWidget(window)
    window.show()
    window.settings_button.click()
    dialog = window._settings_dialog
    assert dialog is not None and dialog.isVisible()

    window.close()

    assert not dialog.isVisible()
    assert window._settings_dialog is None