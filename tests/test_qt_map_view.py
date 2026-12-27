import io
from math import hypot
from pathlib import Path
from threading import get_ident
from unittest.mock import Mock

import pytest
from PIL import Image
from dataclasses import replace
from PySide6.QtGui import QResizeEvent
from PySide6.QtWidgets import QStyle, QWidget

from retroarch_overlay.core.map import MAX_ICON_SCALE, map_source_point, waypoint_source_point

from retroarch_overlay.core.models import (
    MapDocument,
    MapLayer,
    MapOverlay,
    MapPosition,
    MapRegion,
    MapWaypoint,
)
from retroarch_overlay.presentation.qt import QtMapImageCache, QtMapView


def _image(path: Path, color: tuple[int, int, int] = (20, 40, 60)) -> Path:
    Image.new("RGB", (64, 64), color).save(path)
    return path


def test_document_construction_is_lazy_and_loader_runs_once(qtbot, tmp_path: Path) -> None:
    path = _image(tmp_path / "world.png")
    loader = Mock(return_value=path)
    layer = MapLayer("world", "World", "Outside", path, image_loader=loader)
    view = QtMapView(MapDocument("Map", (layer,)))
    qtbot.addWidget(view)

    assert loader.call_count == 0
    view.update_map(MapPosition("Outside", 0, 1, 2, True))
    view.update_map(MapPosition("Outside", 0, 2, 2, True))

    loader.assert_called_once_with()
    assert view.static_build_count == 1
    assert view.dynamic_update_count == 1


def test_background_image_loading_runs_outside_the_ui_thread(qtbot, tmp_path: Path) -> None:
    path = _image(tmp_path / "world.png")
    caller = get_ident()
    threads: list[int] = []

    def load() -> Path:
        threads.append(get_ident())
        return path

    layer = MapLayer("world", "World", "Outside", path, image_loader=load, background_image=True)
    view = QtMapView(MapDocument("Map", (layer,)))
    qtbot.addWidget(view)
    view.update_map(MapPosition("Outside", 0, 0, 0, True))
    assert view.image_item_count == 0
    qtbot.waitUntil(lambda: view.image_item_count == 1)
    assert len(threads) == 1 and threads[0] != caller


def test_wrapping_layer_uses_shared_pixmap_tiles_and_calibrated_player_copies(
    qtbot,
    tmp_path: Path,
) -> None:
    path = _image(tmp_path / "world.png")
    layer = MapLayer(
        "world",
        "World",
        "Outside",
        path,
        tile_width=16,
        tile_height=16,
        offset_x=-3,
        offset_y=-4,
        anchor_x=8,
        anchor_y=8,
        wrap_width=4,
        wrap_height=4,
        wraps=True,
    )
    view = QtMapView(MapDocument("Map", (layer,)))
    qtbot.addWidget(view)

    view.update_map(MapPosition("Outside", 0, 3, 1, True))

    assert view.image_item_count == 9
    assert len(view.player_scene_positions) == 9
    assert (8.0 + 64, 24.0 + 64) in view.player_scene_positions
    assert view.scene().sceneRect().getRect() == (0.0, 0.0, 192.0, 192.0)


def test_nonwrapping_layer_uses_one_image_and_one_player(qtbot, tmp_path: Path) -> None:
    path = _image(tmp_path / "area.png")
    layer = MapLayer("area", "Area", "Inside", path, map_id=0x34)
    view = QtMapView(MapDocument("Map", (layer,)))
    qtbot.addWidget(view)

    view.update_map(MapPosition("Inside", 0x34, 2, 3, False))

    assert view.image_item_count == 1
    assert view.player_scene_positions == ((32.0, 48.0),)


def test_location_change_resumes_following_after_manual_browsing(qtbot, tmp_path: Path) -> None:
    path = _image(tmp_path / "atlas.png")
    layers = (
        MapLayer("world", "World", "Outside", path),
        MapLayer("town-0", "Town floor 0", "Town", path, map_id=0x100),
        MapLayer("town-1", "Town floor 1", "Town", path, map_id=0x101),
    )
    view = QtMapView(MapDocument("Atlas", layers))
    qtbot.addWidget(view)
    view.update_map(MapPosition("Outside", 0, 1, 1, True))
    view.browse_layer("town-1")
    view.update_map(MapPosition("Outside", 0x99, 2, 1, True))
    assert view.layer_key == "town-1"
    assert view.position is None

    view.update_map(MapPosition("Town", 0x100, 1, 2))
    assert view.layer_key == "town-0"
    assert view.player_scene_positions == ((16.0, 32.0),)
    view.browse_layer("world")
    view.update_map(MapPosition("Town", 0x101, 2, 3))
    assert view.layer_key == "town-1"
    assert view.player_scene_positions == ((32.0, 48.0),)
    view.update_map(MapPosition("Outside", 0, 3, 1, True))
    assert view.layer_key == "world"


def test_explicit_world_identity_tracks_town_world_and_town(qtbot, tmp_path: Path) -> None:
    path = _image(tmp_path / "atlas.png")
    layers = (
        MapLayer("floor-1A-00", "Alcapa", "floor-1A-00", path, map_id=0x1A00),
        MapLayer("world-0", "World Map", "world-0", path, map_id=0x10000, wraps=True),
    )
    view = QtMapView(MapDocument("Dragon Quest V", layers))
    qtbot.addWidget(view)
    view.update_map(MapPosition("floor-1A-00", 0x1A00, 2, 3))
    assert view.layer_key == "floor-1A-00"
    view.update_map(MapPosition("world-0", 0x10000, 4, 5, True))
    assert view.layer_key == "world-0"
    assert (64.0, 80.0) in view.player_scene_positions
    view.update_map(MapPosition("floor-1A-00", 0x1A00, 6, 7))
    assert view.layer_key == "floor-1A-00"


def test_nonwrapping_marker_coordinates_are_not_folded_into_another_tile() -> None:
    layer = MapLayer("area", "Area", "Inside", Path("area.png"),
                     wrap_width=4, wrap_height=4, anchor_x=8, anchor_y=8)
    waypoint = MapWaypoint(10, 1, "Actor")
    position = MapPosition("Inside", 0, 10, 1)
    assert waypoint_source_point(waypoint, layer) == (168, 24)
    assert map_source_point(position, layer) == (168, 24)
    assert waypoint_source_point(waypoint, replace(layer, wraps=True)) == (40, 24)


def test_fractional_marker_coordinates_fan_out_within_a_tile() -> None:
    layer = MapLayer("area", "Area", "Inside", Path("area.png"),
                     wrap_width=4, wrap_height=4, anchor_x=8, anchor_y=8)
    waypoint = MapWaypoint(10.5, 1.25, "Actor")
    assert waypoint_source_point(waypoint, layer) == (176.0, 28.0)
    assert waypoint_source_point(waypoint, replace(layer, wraps=True)) == (48.0, 28.0)


def test_live_palette_document_refresh_preserves_zoom_and_visibility(qtbot, tmp_path: Path) -> None:
    first = _image(tmp_path / "day.png", (20, 80, 40))
    second = _image(tmp_path / "night.png", (20, 30, 70))
    layer = MapLayer("area", "Area", "Inside", first, map_id=1)
    view = QtMapView(MapDocument("Atlas", (layer,), ("locks",)))
    qtbot.addWidget(view)
    view.resize(320, 300)
    view.show()
    view.update_map(MapPosition("Inside", 1, 1, 1))
    view.set_zoom(4)
    view.set_overlay_visible("locks", False)
    before = view.static_build_count
    view.update_document(MapDocument("Atlas", (replace(layer, image_path=second),), ("locks",)))
    assert view.zoom == 4
    assert not view.overlay_visibility["locks"]
    assert view.static_build_count == before + 1
    assert view.current_layer.image_path == second


def test_unknown_indoor_map_retains_last_world_layer(qtbot, tmp_path: Path) -> None:
    path = _image(tmp_path / "world.png")
    layer = MapLayer("world", "World", "Outside", path)
    view = QtMapView(MapDocument("Map", (layer,)))
    qtbot.addWidget(view)
    view.update_map(MapPosition("Outside", 0, 2, 3, True))

    view.update_map(MapPosition("Unknown", 0x99, 5, 6, False))

    assert view.layer_key == "world"
    assert view.player_scene_positions == ((32.0, 48.0),)


def test_dynamic_overlay_rebuild_does_not_rebuild_static_scene(qtbot, tmp_path: Path) -> None:
    path = _image(tmp_path / "world.png")
    layer = MapLayer("world", "World", "Outside", path)
    view = QtMapView(MapDocument("Map", (layer,)))
    qtbot.addWidget(view)
    position = MapPosition("Outside", 0, 2, 3, True)
    view.update_map(position)

    view.update_map(
        position,
        (MapOverlay("world", (MapWaypoint(4, 5, "Objective"),)),),
    )

    assert view.static_build_count == 1
    assert view.dynamic_update_count == 1
    assert any(item.toolTip() == "Objective" for item in view.scene().items())


def test_same_layer_movement_updates_player_items_in_place(qtbot, tmp_path: Path) -> None:
    path = _image(tmp_path / "world.png")
    layer = MapLayer("world", "World", "Outside", path)
    view = QtMapView(MapDocument("Map", (layer,)))
    qtbot.addWidget(view)
    view.update_map(MapPosition("Outside", 0, 2, 3, True))
    original_items = tuple(view._player_items)

    view.update_map(MapPosition("Outside", 0, 4, 5, True))

    assert tuple(view._player_items) == original_items
    assert view.player_scene_positions == ((64.0, 80.0),)
    assert view._player_items[0].toolTip() == "Player · 4,5"


def test_zoom_is_discrete_bounded_and_changes_drag_mode(qtbot, tmp_path: Path) -> None:
    path = _image(tmp_path / "world.png")
    view = QtMapView(MapDocument("Map", (MapLayer("world", "World", "Outside", path),)))
    qtbot.addWidget(view)
    view.resize(320, 240)
    view.show()
    view.update_map(MapPosition("Outside", 0, 2, 3, True))

    assert view.change_zoom(1) == 2
    assert view.dragMode() == view.DragMode.ScrollHandDrag
    assert view.change_zoom(99) == 16
    assert view.change_zoom(-99) == 1
    assert view.dragMode() == view.DragMode.NoDrag
    with pytest.raises(ValueError, match="Unsupported map zoom"):
        view.set_zoom(3)


def test_zoom_step_does_not_start_a_scrollbar_resize_loop(qtbot, tmp_path: Path) -> None:
    # Fitting to the live viewport let a 2x -> 4x step flip the scrollbars on
    # every resize, hanging the minimap. The height sits inside that band for
    # a wide map: too tall for a vertical bar at the barred fit, yet short
    # enough to need one at the unbarred fit.
    class CountingView(QtMapView):
        resizes = 0

        def resizeEvent(self, event: QResizeEvent) -> None:
            self.resizes += 1
            super().resizeEvent(event)

    path = tmp_path / "route.png"
    Image.new("RGB", (1000, 196), (20, 40, 60)).save(path)
    # Hosted in a parent so the window manager cannot resize it out of the band.
    host = QWidget()
    qtbot.addWidget(host)
    host.resize(640, 480)
    view = CountingView(
        MapDocument("Map", (MapLayer("route", "Route", "Outside", path),)), parent=host
    )
    extent = view.style().pixelMetric(QStyle.PixelMetric.PM_ScrollBarExtent, None, view)
    frame = 2 * view.frameWidth()
    width = 408
    height = round(196 * 4 * (width - 4 - extent / 2) / 1000) + extent
    view.setGeometry(0, 0, width + frame, height + frame)
    host.show()
    view.update_map(MapPosition("Outside", 0, 2, 3, True))
    view.set_zoom(2)
    qtbot.wait(20)
    view.resizes = 0

    view.set_zoom(4)
    qtbot.wait(100)
    resizes = view.resizes
    host.close()

    assert resizes <= 2


def test_image_cache_evicts_least_recent_layer(qapp, tmp_path: Path) -> None:
    cache = QtMapImageCache(maximum_entries=2)
    layers = tuple(
        MapLayer(
            f"layer-{index}",
            f"Layer {index}",
            "Area",
            _image(tmp_path / f"{index}.png", (index * 40, 20, 30)),
        )
        for index in range(3)
    )

    cache.load(layers[0])
    cache.load(layers[1])
    cache.load(layers[0])
    cache.load(layers[2])

    assert cache.keys == ("layer-0", "layer-2")


def test_missing_map_image_is_actionable(qtbot, tmp_path: Path) -> None:
    layer = MapLayer("missing", "Missing", "Area", tmp_path / "missing.png")
    view = QtMapView(MapDocument("Map", (layer,)))
    qtbot.addWidget(view)

    with pytest.raises(ValueError, match="Map image could not be loaded"):
        view.update_map(MapPosition("Area", 0, 0, 0, True))


def test_rendered_view_contains_map_pixels_and_player_marker(qtbot, tmp_path: Path) -> None:
    path = _image(tmp_path / "world.png")
    layer = MapLayer("world", "World", "Outside", path)
    view = QtMapView(MapDocument("Map", (layer,)))
    view.resize(256, 256)
    qtbot.addWidget(view)
    view.show()
    view.update_map(MapPosition("Outside", 0, 2, 2, True))
    qtbot.waitUntil(view.isVisible)

    image = view.viewport().grab().toImage()
    colors = {
        image.pixelColor(x, y).name()
        for y in range(image.height())
        for x in range(image.width())
    }

    assert "#14283c" in colors
    assert "#f8c24e" in colors


def test_overlay_visibility_and_hide_completed_filter_waypoints(
    qtbot,
    tmp_path: Path,
) -> None:
    path = _image(tmp_path / "world.png")
    layer = MapLayer(
        "world",
        "World",
        "Outside",
        path,
        waypoints=(
            MapWaypoint(1, 1, "Opened chest", kind="collectibles", completed=True),
            MapWaypoint(2, 2, "Pending chest", kind="collectibles"),
        ),
    )
    view = QtMapView(MapDocument("Map", (layer,)))
    qtbot.addWidget(view)
    view.update_map(MapPosition("Outside", 0, 1, 1, True))

    assert view.visible_waypoints() == ()
    assert view.set_overlay_visible("collectibles", True)
    assert [item.title for item in view.visible_waypoints()] == [
        "Opened chest",
        "Pending chest",
    ]
    assert view.set_hide_completed(True)
    assert [item.title for item in view.visible_waypoints()] == ["Pending chest"]
    assert not view.set_overlay_visible("unknown", True)


def test_hidden_static_overlay_kinds_materialize_only_when_enabled(
    qtbot,
    tmp_path: Path,
) -> None:
    path = _image(tmp_path / "world.png")
    layer = MapLayer(
        "world",
        "World",
        "Outside",
        path,
        regions=tuple(
            MapRegion(index, 0, 1, 1, f"Cell {index}", kind="encounters")
            for index in range(4)
        ),
    )
    view = QtMapView(MapDocument("Map", (layer,)))
    qtbot.addWidget(view)
    view.update_map(MapPosition("Outside", 0, 1, 1, True))

    assert "encounters" not in view._materialized_static_kinds
    assert not any(kind == "encounters" for _, kind, _ in view._static_classified_items)
    builds = view.static_build_count

    view.set_overlay_visible("encounters", True)

    assert "encounters" in view._materialized_static_kinds
    assert sum(kind == "encounters" for _, kind, _ in view._static_classified_items) == 4
    assert view.static_build_count == builds


def test_player_visibility_updates_existing_items(qtbot, tmp_path: Path) -> None:
    path = _image(tmp_path / "world.png")
    layer = MapLayer("world", "World", "Outside", path)
    view = QtMapView(MapDocument("Map", (layer,)))
    qtbot.addWidget(view)
    view.update_map(MapPosition("Outside", 0, 1, 1, True))
    player = view._player_items[0]

    assert view.set_overlay_visible("player", False)
    assert not player.isVisible()
    assert view.set_overlay_visible("player", True)
    assert player.isVisible()


def test_player_blinks_by_default_on_full_map_and_stops_when_hidden(
    qtbot,
    tmp_path: Path,
) -> None:
    path = _image(tmp_path / "world.png")
    layer = MapLayer("world", "World", "Outside", path)
    view = QtMapView(MapDocument("Map", (layer,)))
    qtbot.addWidget(view)
    view.show()
    view.update_map(MapPosition("Outside", 0, 1, 1, True))
    player = view._player_items[0]

    assert view.player_blink_enabled
    assert view.player_timer_active
    assert player.isVisible()

    view._toggle_player_blink()

    assert not player.isVisible()
    view.hide()
    assert not view.player_timer_active
    assert player.isVisible()


def test_hiding_player_stops_blink_until_player_is_enabled(
    qtbot,
    tmp_path: Path,
) -> None:
    path = _image(tmp_path / "world.png")
    layer = MapLayer("world", "World", "Outside", path)
    view = QtMapView(MapDocument("Map", (layer,)))
    qtbot.addWidget(view)
    view.show()
    view.update_map(MapPosition("Outside", 0, 1, 1, True))

    view.set_overlay_visible("player", False)

    assert not view.player_timer_active
    assert not view._player_items[0].isVisible()

    view.set_overlay_visible("player", True)

    assert view.player_timer_active
    assert view._player_items[0].isVisible()


def test_hero_path_appends_without_rebuilding_existing_chunks(qtbot, tmp_path: Path) -> None:
    path = _image(tmp_path / "world.png")
    paths = {"world": [(8, 8), (16, 8)]}
    layer = MapLayer("world", "World", "Outside", path)
    view = QtMapView(MapDocument("Map", (layer,)), hero_paths=paths)
    qtbot.addWidget(view)
    view.set_overlay_visible("path", True)
    view.update_map(MapPosition("Outside", 0, 1, 1, True))
    original = tuple(view._path_items)

    paths["world"].append((24, 8))
    view.set_hero_paths(paths)

    assert tuple(view._path_items) == original
    assert len(view._path_increment_items) == 1
    assert view.path_item_count == 2


def test_hidden_hero_path_materializes_only_when_enabled(qtbot, tmp_path: Path) -> None:
    path = _image(tmp_path / "world.png")
    paths = {"world": [(8, 8), (16, 8), (24, 8)]}
    layer = MapLayer("world", "World", "Outside", path)
    view = QtMapView(MapDocument("Map", (layer,)), hero_paths=paths)
    qtbot.addWidget(view)

    view.update_map(MapPosition("Outside", 0, 1, 1, True))

    assert view.path_item_count == 0
    assert view.set_overlay_visible("path", True)
    assert view.path_item_count == 1


def test_wrapped_hero_path_does_not_draw_across_map_seam(qtbot, tmp_path: Path) -> None:
    path = _image(tmp_path / "world.png")
    layer = MapLayer(
        "world",
        "World",
        "Outside",
        path,
        wrap_width=4,
        wrap_height=4,
        wraps=True,
    )
    paths = {"world": [(60, 32), (2, 32)]}
    view = QtMapView(MapDocument("Map", (layer,)), hero_paths=paths)
    qtbot.addWidget(view)
    view.set_overlay_visible("path", True)

    view.update_map(MapPosition("Outside", 0, 1, 1, True))

    assert view.path_item_count == 0


def test_reduced_motion_keeps_objective_ring_visible_and_stops_timer(
    qtbot,
    tmp_path: Path,
) -> None:
    path = _image(tmp_path / "world.png")
    layer = MapLayer(
        "world",
        "World",
        "Outside",
        path,
        waypoints=(MapWaypoint(2, 2, "Next", kind="objective"),),
    )
    view = QtMapView(MapDocument("Map", (layer,)))
    qtbot.addWidget(view)
    view.show()
    view.update_map(MapPosition("Outside", 0, 1, 1, True))
    rings = [item for item in view.scene().items() if item.data(0) == "objective-ring"]

    assert rings
    assert view.objective_timer_active
    view.set_objective_animation(False)

    assert not view.objective_timer_active
    assert all(item.isVisible() for item in rings)


def test_hiding_objectives_stops_animation_timer(qtbot, tmp_path: Path) -> None:
    path = _image(tmp_path / "world.png")
    layer = MapLayer(
        "world",
        "World",
        "Outside",
        path,
        waypoints=(MapWaypoint(2, 2, "Next", kind="objective"),),
    )
    view = QtMapView(MapDocument("Map", (layer,)))
    qtbot.addWidget(view)
    view.show()
    view.update_map(MapPosition("Outside", 0, 1, 1, True))
    assert view.objective_timer_active

    view.set_overlay_visible("objective", False)

    assert not view.objective_timer_active


def test_accessible_navigation_centers_calibrated_waypoint_and_region(
    qtbot,
    tmp_path: Path,
) -> None:
    path = _image(tmp_path / "world.png")
    waypoint = MapWaypoint(2, 3, "Shop")
    region = MapRegion(1, 1, 2, 2, "Enemies")
    layer = MapLayer(
        "world",
        "World",
        "Outside",
        path,
        offset_x=1,
        offset_y=2,
        anchor_x=4,
        anchor_y=6,
        waypoints=(waypoint,),
        regions=(region,),
    )
    view = QtMapView(MapDocument("Map", (layer,)))
    qtbot.addWidget(view)
    view.update_map(MapPosition("Outside", 0, 1, 1, True))
    centers = []
    view.centerOn = lambda x, y: centers.append((x, y))  # type: ignore[method-assign]

    view.center_on_waypoint(waypoint)
    view.center_on_region(region)

    assert centers == [(52, 86), (48.0, 64.0)]


def test_generic_marker_shapes_symbols_and_encounter_labels_are_preserved(
    qtbot,
    tmp_path: Path,
) -> None:
    path = _image(tmp_path / "world.png")
    layer = MapLayer(
        "world",
        "World",
        "Outside",
        path,
        waypoints=(
            MapWaypoint(1, 1, "Shop", marker="shop"),
            MapWaypoint(2, 1, "Heal", marker="service"),
            MapWaypoint(3, 1, "Quest", marker="quest"),
            MapWaypoint(1, 2, "Boss", marker="boss"),
            MapWaypoint(2, 2, "Objective", kind="objective"),
            MapWaypoint(3, 2, "Chest", kind="collectibles"),
        ),
        regions=(
            MapRegion(
                0,
                0,
                2,
                2,
                "Enemies",
                kind="encounters",
                label="Slime Lv 1",
            ),
        ),
    )
    view = QtMapView(MapDocument("Map", (layer,)))
    qtbot.addWidget(view)
    view.set_overlay_visible("collectibles", True)
    view.set_overlay_visible("encounters", True)

    view.update_map(MapPosition("Outside", 0, 1, 1, True))

    shapes = {str(item.data(1)) for item in view.scene().items() if item.data(1)}
    symbols = {str(item.data(2)) for item in view.scene().items() if item.data(2)}
    tooltips = {item.toolTip() for item in view.scene().items() if item.toolTip()}
    assert {"diamond", "square", "triangle", "circle", "objective", "dot", "symbol"} <= shapes
    assert {"$", "+", "!", "X"} <= symbols
    assert "Enemies" in tooltips
    assert any(
        getattr(item, "text", lambda: "")() == "Slime Lv 1"
        for item in view.scene().items()
    )


def test_entity_marker_symbols_are_distinct_and_centered_on_their_icons(
    qtbot,
    tmp_path: Path,
) -> None:
    path = _image(tmp_path / "world.png")
    markers = (
        "chest",
        "pot",
        "drawer",
        "search",
        "exit",
        "stairs-up",
        "stairs-down",
        "travel-door",
        "healing",
        "thief-door",
        "magic-door",
        "transition",
        "npc",
        "encounter",
        "location",
        "map-entity:1",
        "map-entity:2",
        "town",
        "castle",
        "cave",
        "tower",
        "shrine",
        "tunnel",
        "settlement",
        "special-location",
        "water-location",
        "palace",
        "lair",
    )
    layer = MapLayer(
        "world",
        "World",
        "Outside",
        path,
        anchor_x=8,
        anchor_y=8,
        waypoints=tuple(
            MapWaypoint(index % 4, index // 4, marker, marker=marker)
            for index, marker in enumerate(markers)
        ),
    )
    view = QtMapView(MapDocument("Map", (layer,)))
    qtbot.addWidget(view)

    view.update_map(MapPosition("Outside", 0, 1, 1, True))
    view.set_zoom(4)

    symbol_items = {
        item.toolTip(): item
        for item in view.scene().items()
        if item.data(1) == "symbol"
    }
    assert set(symbol_items) == set(markers)
    assert len({str(item.data(2)) for item in symbol_items.values()}) == len(markers)
    chest = next(
        item
        for item in view.scene().items()
        if item.toolTip() == "chest" and item.data(1) == "chest"
    )
    assert (chest.pos().x(), chest.pos().y()) == (8, 8)
    for item in symbol_items.values():
        assert item.parentItem() is not None
        centered = item.pos() + item.boundingRect().center()
        assert abs(centered.x()) < 0.01
        assert abs(centered.y()) < 0.01


def _large(path: Path, size: tuple[int, int] = (4000, 800)) -> Path:
    Image.new("RGB", size, (20, 40, 60)).save(path)
    return path


def _scale(view: QtMapView) -> float:
    return hypot(view.transform().m11(), view.transform().m12())


def _center(view: QtMapView) -> tuple[float, float]:
    center = view.mapToScene(view.viewport().rect().center())
    return center.x(), center.y()


def test_a_minimap_of_a_large_level_shows_the_players_surroundings(qtbot, tmp_path: Path) -> None:
    layer = MapLayer("act", "Act", "Act", _large(tmp_path / "act.png"), tile_width=1, tile_height=1, map_id=1, span=400)
    document = MapDocument("Game", (layer,))
    whole, near = QtMapView(document), QtMapView(document, follow_zoomed=True, nearby=True)
    for view in (whole, near):
        qtbot.addWidget(view)
        view.resize(200, 200)
        view.show()  # laid out only then
        view.set_zoom(4)
        view.update_map(MapPosition("Act", 1, 2000, 400))
    assert _scale(whole) == pytest.approx(4 * 196 / 4000, rel=0.1)  # four times the whole of it
    assert _scale(near) == pytest.approx(200 / 400, rel=0.02)
    assert _center(near) == pytest.approx((2000, 400), abs=3)
    near.set_zoom(8)
    assert _scale(near) == pytest.approx(200 / 200, rel=0.02)
    near.set_zoom(1)
    assert _scale(near) == pytest.approx(196 / 4000, rel=0.1)


def test_a_turning_map_keeps_the_players_heading_up(qtbot, tmp_path: Path) -> None:
    layer = MapLayer("stage", "Stage", "Stage", _image(tmp_path / "stage.png"), tile_width=1, tile_height=1, map_id=1,
                     wraps=True, wrap_width=64, wrap_height=64, span=32, turns=True)
    view = QtMapView(MapDocument("Game", (layer,)))
    qtbot.addWidget(view)
    view.resize(322, 322)
    view.show()
    for heading, right in ((0, (1, 0)), (90, (0, 1)), (270, (0, -1))):
        view.update_map(MapPosition("Stage", 1, 60, 10, heading=heading))
        assert _center(view) == pytest.approx((64 + 60, 64 + 10), abs=0.3)
        start, end = view.mapToScene(160, 160), view.mapToScene(170, 160)
        assert (end.x() - start.x(), end.y() - start.y()) == pytest.approx(right, abs=0.01)
        assert _scale(view) == pytest.approx(10)
    view.set_zoom(16)
    assert _scale(view) == pytest.approx(10)
    assert not view.player_timer_active  # an arrow is seen without blinking


def test_a_map_that_does_not_turn_shows_the_heading_with_the_arrow(qtbot, tmp_path: Path) -> None:
    view = QtMapView(MapDocument("Game", (MapLayer("world", "World", "Outside", _image(tmp_path / "world.png")),)))
    qtbot.addWidget(view)
    view.update_map(MapPosition("Outside", 0, 1, 1, True, heading=90))
    (arrow,) = view._player_items
    assert arrow.rotation() == 90 and view.transform().m12() == 0
    view.update_map(MapPosition("Outside", 0, 1, 1, True))
    (dot,) = view._player_items
    assert dot is not arrow and dot.rotation() == 0


def test_the_players_picture_takes_the_place_of_the_dot(qtbot, tmp_path: Path) -> None:
    view = QtMapView(MapDocument("Game", (MapLayer("world", "World", "Outside", _image(tmp_path / "world.png")),)))
    qtbot.addWidget(view)
    face = _image(tmp_path / "face.png", (255, 0, 0))
    view.update_map(MapPosition("Outside", 0, 1, 1, True, image_path=face))
    view.show()
    (item,) = view._player_items
    assert item.pixmap().toImage().pixelColor(19, 19).name() == "#ff0000"
    assert not view.player_timer_active
    view.update_map(MapPosition("Outside", 0, 2, 1, True, image_path=face))
    assert view._player_items == [item]
    view.update_map(MapPosition("Outside", 0, 2, 1, True, image_path=tmp_path / "missing.png"))
    assert view._player_items != [item] and len(view._player_items) == 1  # the dot is back


def test_a_loader_may_hand_over_the_image_itself(qtbot, tmp_path: Path) -> None:
    data = io.BytesIO()
    Image.new("RGB", (32, 48)).save(data, "PNG")
    first = MapLayer("stage", "Stage", "Stage", Path("stage"), map_id=1, image_loader=lambda: data.getvalue())
    view = QtMapView(MapDocument("Game", (first,)))
    qtbot.addWidget(view)
    view.update_map(MapPosition("Stage", 1, 0, 0))
    assert view.sceneRect().height() == 48
    with pytest.raises(ValueError, match="Stage"):
        view.update_document(MapDocument("Game", (replace(first, image_loader=lambda: b"nothing"),)))


def test_a_sized_marker_grows_with_the_map_but_never_gets_too_small(qtbot, tmp_path: Path) -> None:
    layer = MapLayer("act", "Act", "Act", _large(tmp_path / "act.png"), tile_width=1, tile_height=1, map_id=1, span=400)
    ring = MapWaypoint(100, 50, "Ring", kind="rings", image_path=_image(tmp_path / "ring.png"), image_width=32,
                       min_width=8)
    view = QtMapView(MapDocument("Game", (layer,), ("rings",)))
    qtbot.addWidget(view)
    view.resize(404, 404)
    view.update_map(MapPosition("Act", 1, 0, 0), (MapOverlay("act", (ring,)),))
    (item,) = view._overlay_items

    def width() -> float:
        return item.sceneBoundingRect().width() * _scale(view)

    assert width() == pytest.approx(8, rel=0.1)  # 32 of 4000 pixels on 400 would be 3
    assert item.sceneBoundingRect().center().toTuple() == pytest.approx((100, 50))
    view.set_zoom(16)
    assert width() == pytest.approx(32 * _scale(view), rel=0.1) and width() > 8


def test_only_the_markers_that_change_are_made_anew(qtbot, tmp_path: Path) -> None:
    layer = MapLayer("act", "Act", "Act", _image(tmp_path / "act.png"), map_id=1)
    twice, once = MapWaypoint(1, 1, "Ring", kind="rings"), MapWaypoint(2, 1, "Ring", kind="rings")
    view = QtMapView(MapDocument("Game", (layer,), ("rings",)))
    qtbot.addWidget(view)
    view.update_map(MapPosition("Act", 1, 0, 0), (MapOverlay("act", (twice, twice, once)),))
    before = list(view._overlay_items)
    assert len(before) == 3
    view.update_map(MapPosition("Act", 1, 0, 0), (MapOverlay("act", (twice, once)),))
    assert view._overlay_items == [before[0], before[2]] and before[1].scene() is None
    new = MapWaypoint(3, 1, "Ring", kind="rings")
    view.update_map(MapPosition("Act", 1, 0, 0), (MapOverlay("act", (twice, once, new)),))
    assert view._overlay_items[:2] == [before[0], before[2]] and len(view._overlay_items) == 3
    view.set_overlay_visible("rings", False)
    assert view._overlay_items == []
    view.set_overlay_visible("rings", True)
    assert len(view._overlay_items) == 3 and all(item.isVisible() for item in view._overlay_items)


def test_large_images_leave_the_cache_before_it_takes_too_much_memory(qtbot, tmp_path: Path) -> None:
    cache = QtMapImageCache(maximum_entries=4, maximum_bytes=2 * 64 * 64 * 4)
    path = _image(tmp_path / "act.png")
    for key in "abc":
        cache.load(MapLayer(key, key, "Act", path))
    assert cache.keys == ("b", "c")
    cache.load(MapLayer("large", "Large", "Act", _large(tmp_path / "large.png")))
    assert cache.keys == ("large",)


def test_a_large_level_shown_whole_keeps_its_thin_lines(qtbot, tmp_path: Path) -> None:
    path = tmp_path / "lines.png"
    picture = Image.new("RGB", (4000, 800))
    for y in range(0, 800, 40):
        picture.paste((255, 255, 255), (0, y + 20, 4000, y + 22))
    picture.save(path)
    layer = MapLayer("act", "Act", "Act", path, tile_width=1, tile_height=1, map_id=1, span=400)
    view = QtMapView(MapDocument("Game", (layer,)))
    qtbot.addWidget(view)
    view.resize(404, 104)
    view.show()
    view.update_map(MapPosition("Act", 1, 0, 0))
    image = view.grab().toImage()
    lit = [image.pixelColor(200, y).red() > 12 for y in range(3, 101)]
    # Every one of them, a fifth of a pixel thick on the screen.
    assert sum(now and not before for before, now in zip([False, *lit], lit)) == 20


def test_icon_scale_resizes_markers_objective_and_player_but_not_regions(
    qtbot,
    tmp_path: Path,
) -> None:
    layer = MapLayer(
        "world",
        "World",
        "Outside",
        _image(tmp_path / "world.png"),
        waypoints=(MapWaypoint(1, 1, "Shop", marker="shop"),),
        regions=(MapRegion(0, 0, 2, 2, "Enemies", kind="encounters"),),
    )
    view = QtMapView(MapDocument("Map", (layer,)), icon_scale=2.0)
    qtbot.addWidget(view)
    view.set_overlay_visible("encounters", True)
    view.update_map(
        MapPosition("Outside", 0, 1, 1, True),
        (MapOverlay("world", (MapWaypoint(2, 2, "Goal", kind="objective"),)),),
    )

    def scales(title: str) -> set[float]:
        return {
            item.scale()
            for item in view.scene().items()
            if item.toolTip() == title and item.parentItem() is None
        }

    assert (scales("Shop"), scales("Goal"), scales("Enemies")) == ({2.0}, {2.0}, {1.0})
    assert {item.scale() for item in view._player_items} == {2.0}

    assert view.set_icon_scale(0.5)
    assert not view.set_icon_scale(0.5)
    assert (scales("Shop"), scales("Goal"), scales("Enemies")) == ({0.5}, {0.5}, {1.0})
    assert {item.scale() for item in view._player_items} == {0.5}

    view.set_icon_scale(99)
    assert view.icon_scale == MAX_ICON_SCALE
    view.update_map(
        MapPosition("Outside", 0, 1, 1, True),
        (MapOverlay("world", (MapWaypoint(3, 3, "Later", kind="objective"),)),),
    )
    assert scales("Later") == {MAX_ICON_SCALE}


def test_icon_scale_and_zoom_both_size_a_marker_that_has_a_width_on_the_map(qtbot, tmp_path: Path) -> None:
    layer = MapLayer("act", "Act", "Act", _large(tmp_path / "act.png"), tile_width=1, tile_height=1, map_id=1, span=400)
    ring = MapWaypoint(100, 50, "Ring", kind="rings", image_path=_image(tmp_path / "ring.png"), image_width=32,
                       min_width=8)
    view = QtMapView(MapDocument("Game", (layer,), ("rings",)), icon_scale=2.0)
    qtbot.addWidget(view)
    view.resize(404, 404)
    view.update_map(MapPosition("Act", 1, 0, 0), (MapOverlay("act", (ring,)),))
    (item,) = view._overlay_items

    def width() -> float:
        return item.sceneBoundingRect().width() * _scale(view)

    assert width() == pytest.approx(2 * 8, rel=0.1)
    view.set_zoom(16)
    assert width() == pytest.approx(2 * 32 * _scale(view), rel=0.1)
    view.set_icon_scale(0.5)
    assert width() == pytest.approx(0.5 * 32 * _scale(view), rel=0.1)
    view.set_zoom(1)
    assert width() == pytest.approx(0.5 * 8, rel=0.1)
