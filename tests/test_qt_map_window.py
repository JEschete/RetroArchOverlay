from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtGui import QAccessible
from PySide6.QtWidgets import QWidget

from retroarch_overlay.core.models import (
    MapDocument,
    MapLayer,
    MapOverlay,
    MapPosition,
    MapRegion,
    MapWaypoint,
    ScreenRect,
)
from retroarch_overlay.local_settings import LocalPluginSettings
from retroarch_overlay.presentation.qt import QtMapWindow


def _image(path: Path, color: tuple[int, int, int] = (20, 40, 60)) -> Path:
    Image.new("RGB", (64, 64), color).save(path)
    return path


def _document(tmp_path: Path, loader: Mock | None = None) -> MapDocument:
    world = _image(tmp_path / "world.png")
    underworld = _image(tmp_path / "underworld.png", (60, 40, 20))
    return MapDocument(
        "Atlas",
        (
            MapLayer(
                "world",
                "World",
                "Outside",
                world,
                source_url="https://example.invalid/map",
                credit="Map source",
                image_loader=loader,
                waypoints=(
                    MapWaypoint(1, 1, "Shop", "Items", kind="entrance"),
                    MapWaypoint(
                        2,
                        2,
                        "Chest",
                        kind="collectibles",
                        completed=True,
                    ),
                ),
                regions=(MapRegion(1, 1, 2, 2, "Enemies", kind="encounters"),),
            ),
            MapLayer("underworld", "Underworld", "Below", underworld),
        ),
        overlay_kinds=("entrance", "collectibles", "encounters"),
    )


def test_hidden_updates_remain_lazy_until_window_is_shown(qtbot, tmp_path: Path) -> None:
    path = _image(tmp_path / "loaded.png")
    loader = Mock(return_value=path)
    document = _document(tmp_path, loader)
    owner = QWidget()
    qtbot.addWidget(owner)
    window = QtMapWindow(owner, document)

    window.update_map(MapPosition("Outside", 0, 1, 1, True))

    loader.assert_not_called()
    window.show_map()
    loader.assert_called_once_with()
    assert window.isVisible()
    window.shutdown()


@pytest.mark.parametrize("compact", (False, True))
def test_map_location_change_resumes_following_after_layer_selection(qtbot, tmp_path: Path, compact: bool) -> None:
    owner = QWidget()
    qtbot.addWidget(owner)
    window = QtMapWindow(owner, _document(tmp_path), compact=compact)
    qtbot.addWidget(window)
    window.update_map(MapPosition("Outside", 0, 1, 1, True))
    window.show_map()
    window.layer_combo.setCurrentIndex(window.layer_combo.findData("underworld"))
    window.update_map(MapPosition("Outside", 0, 2, 1, True))
    assert window.map_view.layer_key == "underworld"

    window.update_map(MapPosition("Below", 0, 3, 2, True))
    window.update_map(MapPosition("Outside", 0, 1, 2, True))
    assert window.map_view.layer_key == "world"
    assert window.layer_combo.currentData() == "world"
    assert "(1,2)" in window.heading.text()
    assert window.map_view.player_scene_positions == ((16.0, 32.0),)
    window.shutdown()


def test_zoomed_minimap_follows_player_except_while_dragging(qtbot, tmp_path: Path) -> None:
    path = tmp_path / "route.png"
    Image.new("RGB", (640, 2240), (20, 40, 60)).save(path)
    owner = QWidget()
    qtbot.addWidget(owner)
    window = QtMapWindow(
        owner,
        MapDocument("Atlas", (MapLayer("route", "Route", "Outside", path),)),
        compact=True,
    )
    qtbot.addWidget(window)
    window.resize(184, 208)
    window.update_map(MapPosition("Outside", 0, 20, 40, True))
    window.show_map()
    view = window.map_view
    view.set_zoom(8)

    def view_center() -> tuple[float, float]:
        center = view.mapToScene(view.viewport().rect().center())
        return center.x(), center.y()

    tolerance = 3 / view.transform().m11()
    window.update_map(MapPosition("Outside", 0, 20, 70, True))
    assert view_center() == pytest.approx(view.player_scene_positions[0], abs=tolerance)

    qtbot.mousePress(view.viewport(), Qt.MouseButton.LeftButton)
    window.update_map(MapPosition("Outside", 0, 20, 90, True))
    assert view_center()[1] < view.player_scene_positions[0][1] - 100

    qtbot.mouseRelease(view.viewport(), Qt.MouseButton.LeftButton)
    window.update_map(MapPosition("Outside", 0, 20, 91, True))
    assert view_center() == pytest.approx(view.player_scene_positions[0], abs=tolerance)
    window.shutdown()


def test_full_map_follow_toggle_pans_with_player_and_is_saved(qtbot, tmp_path: Path) -> None:
    path = tmp_path / "route.png"
    Image.new("RGB", (640, 2240), (20, 40, 60)).save(path)
    owner = QWidget()
    qtbot.addWidget(owner)
    window = QtMapWindow(owner, MapDocument("Atlas", (MapLayer("route", "Route", "Outside", path),)))
    qtbot.addWidget(window)
    window.update_map(MapPosition("Outside", 0, 20, 40, True))
    window.show_map()
    view = window.map_view
    window.zoom_in.click()
    window.zoom_in.click()
    assert view.zoom == 4 and not window.follow_check.isChecked()

    def view_center() -> tuple[float, float]:
        center = view.mapToScene(view.viewport().rect().center())
        return center.x(), center.y()

    before = view_center()
    window.update_map(MapPosition("Outside", 0, 20, 60, True))
    assert view_center() == before  # not following: the view stays put

    window.follow_check.setChecked(True)
    tolerance = 3 / view.transform().m11()
    assert view_center() == pytest.approx(view.player_scene_positions[0], abs=tolerance)
    window.update_map(MapPosition("Outside", 0, 20, 80, True))
    assert view_center() == pytest.approx(view.player_scene_positions[0], abs=tolerance)
    assert window.view_state()["follow"] is True and window.view_state()["zoom"] == 4
    window.shutdown()


def test_minimap_starts_zoomed_and_following(qtbot, tmp_path: Path) -> None:
    owner = QWidget()
    qtbot.addWidget(owner)
    window = QtMapWindow(owner, _document(tmp_path), compact=True)
    qtbot.addWidget(window)
    assert window.map_view.zoom == 4 and window.map_view.follows_player
    window.shutdown()


@pytest.mark.parametrize("compact", (False, True))
def test_atlas_growth_preserves_open_window_and_tracks_added_world(qtbot, tmp_path: Path, compact: bool) -> None:
    path = _image(tmp_path / "atlas.png")
    town = MapLayer("town", "Town", "town", path, map_id=1)
    world = MapLayer("world-0", "World Map", "world-0", path, map_id=0x10000, wraps=True)
    owner = QWidget()
    qtbot.addWidget(owner)
    window = QtMapWindow(owner, MapDocument("Atlas", (town,)), compact=compact)
    qtbot.addWidget(window)
    window.update_map(MapPosition("town", 1, 1, 1))
    window.show_map()
    window.map_view.set_zoom(2)
    assert window.update_document(MapDocument("Atlas", (town, world)))
    assert window.isVisible() and window.map_view.zoom == 2
    window.update_map(MapPosition("world-0", 0x10000, 2, 3, True))
    assert window.map_view.layer_key == "world-0"
    assert window.layer_combo.currentData() == "world-0"
    assert window.map_view.player_scene_positions
    window.shutdown()


def test_renamed_layer_updates_its_selector_entry(qtbot, tmp_path: Path) -> None:
    document = _document(tmp_path)
    owner = QWidget()
    qtbot.addWidget(owner)
    window = QtMapWindow(owner, document)
    qtbot.addWidget(window)
    renamed = replace(
        document,
        layers=(replace(document.layers[0], title="World 2"), *document.layers[1:]),
    )

    assert window.update_document(renamed)
    assert window.layer_combo.itemText(0) == "World 2"
    assert window.layer_combo.itemData(0) == "world"
    assert window.layer_combo.itemText(1) == "Underworld"
    window.shutdown()


def test_restores_existing_view_schema_and_legacy_geometry(qtbot, tmp_path: Path) -> None:
    settings = LocalPluginSettings(tmp_path / "local_settings.json")
    settings.save_map_view_state(
        "map",
        {
            "layer": "underworld",
            "overlays": {"collectibles": True, "encounters": False},
            "hide_completed": True,
            "opacity": 0.65,
        },
    )
    settings.save_window_geometry("map", ScreenRect(20, 30, 420, 630))
    owner = QWidget()
    qtbot.addWidget(owner)
    window = QtMapWindow(owner, _document(tmp_path), settings=settings)

    assert window.map_view.layer_key == "underworld"
    assert window.map_view.overlay_visibility["collectibles"]
    assert not window.map_view.overlay_visibility["encounters"]
    assert window.map_view.hide_completed
    assert window.windowOpacity() == pytest.approx(0.65, abs=1 / 255)
    assert window.geometry().getRect() == (20, 30, 400, 600)
    window.shutdown()

    reloaded = LocalPluginSettings(settings.path)
    assert reloaded.window_geometry("map-qt") == ScreenRect(20, 30, 420, 630)
    assert reloaded.window_geometry("map") == ScreenRect(20, 30, 420, 630)


def test_controls_update_state(qtbot, tmp_path: Path) -> None:
    changes = Mock()
    owner = QWidget()
    qtbot.addWidget(owner)
    window = QtMapWindow(owner, _document(tmp_path), on_view_change=changes)
    window.update_map(
        MapPosition("Outside", 0, 1, 1, True),
        (MapOverlay("world", (MapWaypoint(3, 3, "Objective", kind="objective"),)),),
    )
    window.show_map()
    window.overlay_checks["collectibles"].setChecked(True)
    window.hide_completed.setChecked(True)
    window.opacity_slider.setValue(75)

    state = window.view_state()
    assert state["overlays"]["collectibles"] is True  # type: ignore[index]
    assert state["hide_completed"] is True
    assert state["opacity"] == 0.75
    assert "Chest" not in [item.title for item in window.map_view.visible_waypoints()]
    assert changes.call_count >= 3
    window.shutdown()


def test_source_credit_opens_current_layer_url(qtbot, tmp_path: Path) -> None:
    owner = QWidget()
    qtbot.addWidget(owner)
    window = QtMapWindow(owner, _document(tmp_path))
    window.update_map(MapPosition("Outside", 0, 1, 1, True))
    window.show_map()

    with patch(
        "retroarch_overlay.presentation.qt.map_window.QDesktopServices.openUrl",
        return_value=True,
    ) as open_url:
        window.credit_button.click()

    assert open_url.call_args.args[0].toString() == "https://example.invalid/map"
    window.shutdown()


def test_compact_window_hides_controls_and_close_only_hides(qtbot, tmp_path: Path) -> None:
    owner = QWidget()
    qtbot.addWidget(owner)
    document = _document(tmp_path)
    document = replace(
        document,
        overlay_kinds=(*document.overlay_kinds, "npcs"),
    )
    window = QtMapWindow(owner, document, compact=True)
    window.update_map(MapPosition("Outside", 0, 1, 1, True))
    window.show_map()

    assert window.toolbar.isHidden()
    assert window.overlay_bar.isHidden()
    assert window.map_view.overlay_visibility["collectibles"]
    assert window.map_view.overlay_visibility["npcs"]
    assert not window.map_view.overlay_visibility["encounters"]
    window.close()
    assert window.isHidden()
    window.show_map()
    assert window.isVisible()
    window.shutdown()


def test_control_changes_persist_immediately_with_existing_schema(
    qtbot,
    tmp_path: Path,
) -> None:
    settings = LocalPluginSettings(tmp_path / "local_settings.json")
    owner = QWidget()
    qtbot.addWidget(owner)
    window = QtMapWindow(owner, _document(tmp_path), settings=settings)
    window.update_map(MapPosition("Outside", 0, 1, 1, True))
    window.show_map()

    window.overlay_checks["collectibles"].setChecked(True)
    window.hide_completed.setChecked(True)
    window.opacity_slider.setValue(70)

    persisted = LocalPluginSettings(settings.path).map_view_state("map")
    assert persisted["layer"] == "world"
    assert persisted["overlays"]["collectibles"] is True  # type: ignore[index]
    assert persisted["hide_completed"] is True
    assert persisted["opacity"] == 0.7
    window.shutdown()


def test_icon_size_slider_saves_globally_and_a_new_window_starts_at_it(
    qtbot,
    tmp_path: Path,
) -> None:
    settings = LocalPluginSettings(tmp_path / "local_settings.json")
    owner = QWidget()
    qtbot.addWidget(owner)
    window = QtMapWindow(owner, _document(tmp_path), settings=settings)
    window.show_map()

    with qtbot.waitSignal(window.icon_scale_changed) as emitted:
        window.icon_slider.setValue(180)

    assert emitted.args == [1.8]
    assert window.map_view.icon_scale == 1.8
    assert window.icon_value.text() == "180%"
    assert LocalPluginSettings(settings.path).map_icon_scale() == 1.8

    other = QtMapWindow(owner, _document(tmp_path), settings=settings, compact=True)
    assert other.map_view.icon_scale == 1.8

    other.set_icon_scale(0.5)
    assert other.icon_slider.value() == 50
    assert LocalPluginSettings(settings.path).map_icon_scale() == 1.8
    window.shutdown()
    other.shutdown()


def test_map_fills_the_window_without_a_marker_text_column(qtbot, tmp_path: Path) -> None:
    owner = QWidget()
    qtbot.addWidget(owner)
    window = QtMapWindow(owner, _document(tmp_path))
    window.resize(600, 500)
    window.update_map(MapPosition("Outside", 0, 1, 1, True))
    window.show_map()

    assert not hasattr(window, "marker_list")
    assert window.layout().indexOf(window.map_view) >= 0
    assert window.map_view.width() >= window.width() - 4
    window.shutdown()


def test_restored_window_keeps_its_frame_inside_the_work_area(
    qtbot,
    tmp_path: Path,
) -> None:
    owner = QWidget()
    qtbot.addWidget(owner)
    window = QtMapWindow(owner, _document(tmp_path))
    area = window.screen().availableGeometry()
    window.setGeometry(area.left(), area.top() - 40, 400, area.height() + 200)
    window.show_map()

    frame = window.frameGeometry()
    assert frame.top() >= area.top()
    assert frame.bottom() <= area.bottom()
    window.shutdown()


def test_overlay_controls_use_multiple_rows_at_default_width(qtbot, tmp_path: Path) -> None:
    owner = QWidget()
    qtbot.addWidget(owner)
    window = QtMapWindow(owner, _document(tmp_path))
    window.resize(760, 800)
    window.show()

    positions = {
        window.overlay_layout.getItemPosition(index)[0]
        for index in range(window.overlay_layout.count())
    }

    assert len(positions) >= 2
    assert window.overlay_bar.sizeHint().width() <= window.width()
    window.shutdown()


def test_map_controls_have_contextual_accessible_names_and_tab_order(
    qtbot,
    tmp_path: Path,
) -> None:
    owner = QWidget()
    qtbot.addWidget(owner)
    window = QtMapWindow(owner, _document(tmp_path))
    window.show_map()
    window.activateWindow()

    assert window.center_button.accessibleName() == "Center map on player"
    assert window.hide_completed.accessibleName() == "Hide collected map markers"
    assert {
        checkbox.accessibleName() for checkbox in window.overlay_checks.values()
    } == {
        "Show Player on map",
        "Show Hero's path on map",
        "Show Entrances on map",
        "Show Collectibles on map",
        "Show Enemies on map",
    }
    assert window.opacity_label.buddy() is window.opacity_slider
    assert window.opacity_slider.accessibleName() == "Map opacity"
    heading = QAccessible.queryAccessibleInterface(window.heading)
    zoom = QAccessible.queryAccessibleInterface(window.zoom_label)
    assert heading is not None
    assert zoom is not None
    assert heading.text(QAccessible.Text.Name) == "Atlas"
    assert heading.text(QAccessible.Text.Description) == "Map location"
    assert zoom.text(QAccessible.Text.Name) == "1×"
    assert zoom.text(QAccessible.Text.Description) == "Current map zoom"

    window.layer_combo.setFocus()
    qtbot.keyClick(window.layer_combo, Qt.Key.Key_Tab)
    assert window.focusWidget() is window.zoom_out
    window.shutdown()


def test_local_only_document_exposes_browsable_floor_selector(qtbot, tmp_path: Path) -> None:
    document = _document(tmp_path)
    local_layers = tuple(
        replace(layer, map_id=index)
        for index, layer in enumerate(document.layers)
    )
    owner = QWidget()
    qtbot.addWidget(owner)
    window = QtMapWindow(owner, replace(document, layers=local_layers))

    assert not window.layer_combo.isHidden()
    assert window.layer_combo.count() == len(local_layers)
    assert tuple(window.layer_combo.itemData(index) for index in range(window.layer_combo.count())) == tuple(layer.key for layer in local_layers)
    window.shutdown()


def test_full_map_and_minimap_both_enable_player_blinking(
    qtbot,
    tmp_path: Path,
) -> None:
    owner = QWidget()
    qtbot.addWidget(owner)
    document = _document(tmp_path)
    full_map = QtMapWindow(owner, document)
    minimap = QtMapWindow(owner, document, compact=True)

    assert full_map.map_view.player_blink_enabled
    assert minimap.map_view.player_blink_enabled

    full_map.shutdown()
    minimap.shutdown()