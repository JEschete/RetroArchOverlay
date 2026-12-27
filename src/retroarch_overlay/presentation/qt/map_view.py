from __future__ import annotations

from collections import Counter, OrderedDict
from concurrent.futures import Future, ThreadPoolExecutor
from math import hypot
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, QTimer, Qt
from PySide6.QtGui import (
    QColor,
    QHideEvent,
    QImage,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPolygonF,
    QPixmap,
    QResizeEvent,
    QShowEvent,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QGraphicsEllipseItem,
    QGraphicsItem,
    QGraphicsPathItem,
    QGraphicsPixmapItem,
    QGraphicsPolygonItem,
    QGraphicsRectItem,
    QGraphicsScene,
    QGraphicsSimpleTextItem,
    QGraphicsView,
    QStyle,
    QStyleOptionGraphicsItem,
    QWidget,
)

from ...core.map import (
    clamp_icon_scale,
    map_layer_for_position,
    map_source_point,
    tracked_map_position,
    uses_marker_glyph,
    waypoint_source_point,
)
from ...core.models import (
    MapDocument,
    MapLayer,
    MapOverlay,
    MapPosition,
    MapRegion,
    MapWaypoint,
)

_IMAGE_WORKERS = ThreadPoolExecutor(max_workers=2, thread_name_prefix="atlas-image")
MINIMAP_ZOOM = 4
# Item data slot that marks a scene item as a marker whose size follows the icon scale.
_ICON_ROLE = 3


def _read_map_image(layer: MapLayer) -> QImage:
    source = layer.image_loader() if layer.image_loader is not None else layer.image_path
    image = QImage.fromData(source) if isinstance(source, bytes) else QImage(str(source))
    if image.isNull():
        raise ValueError(f"Map image could not be loaded: {layer.title if isinstance(source, bytes) else source}")
    return image


MARKER_STYLES = {
    "shop": ("#16817a", "$", "diamond"),
    "service": ("#3d6da8", "+", "square"),
    "quest": ("#d38a17", "!", "triangle"),
    "item": ("#f0b429", "*", "triangle"),
    "boss": ("#b83232", "X", "circle"),
    "building": ("#7c5cbf", "B", "square"),
    "person": ("#6b7280", "", "circle"),
    "chest": ("#a65f1f", "C", "chest"),
    "chest-unknown": ("#758181", "?", "chest"),
    "pot": ("#8a6f47", "O", "circle"),
    "drawer": ("#9c6b30", "D", "square"),
    "search": ("#d38a17", "?", "diamond"),
    "search-conditional": ("#758181", "?", "diamond"),
    "exit": ("#3d6da8", "E", "diamond"),
    "stairs-up": ("#16817a", "^", "triangle"),
    "stairs-down": ("#276749", "v", "triangle-down"),
    "travel-door": ("#7c5cbf", "T", "diamond"),
    "boat": ("#16817a", "", "boat"),
    "balloon": ("#b04454", "", "balloon"),
    "healing": ("#2f855a", "H", "circle"),
    "thief-door": ("#8b5e34", "L", "square"),
    "magic-door": ("#4968a6", "M", "square"),
    "final-door": ("#8b3d61", "F", "square"),
    "door-ready": ("#198754", "L", "square"),
    "door-unknown": ("#758181", "?", "square"),
    "hazard": ("#b33939", "!", "triangle"),
    "hazard-protected": ("#198754", "+", "diamond"),
    "forced-up": ("#99691f", "^", "triangle"),
    "forced-right": ("#99691f", ">", "diamond"),
    "forced-down": ("#99691f", "v", "triangle-down"),
    "forced-left": ("#99691f", "<", "diamond"),
    "transition": ("#5b6f8f", "R", "diamond"),
    "npc": ("#6b7280", "N", "circle"),
    "encounter": ("#b83232", "!", "triangle"),
    "location": ("#286f6c", "@", "diamond"),
    "map-entity": ("#6b7280", "P", "circle"),
    "town": ("#16817a", "Y", "diamond"),
    "gather": ("#2f855a", "G", "circle"),
    "mine": ("#d38a17", "M", "diamond"),
    "bug": ("#c9a227", "B", "triangle"),
    "castle": ("#7c5cbf", "K", "square"),
    "cave": ("#4b5563", "V", "triangle-down"),
    "tower": ("#3d6da8", "W", "triangle"),
    "shrine": ("#d38a17", "S", "diamond"),
    "tunnel": ("#59524a", "U", "circle"),
    "settlement": ("#2f855a", "A", "square"),
    "special-location": ("#a65f1f", "*", "diamond"),
    "water-location": ("#2b6cb0", "~", "circle"),
    "palace": ("#8f3f71", "Q", "square"),
    "lair": ("#8b1e2d", "Z", "triangle-down"),
}
ENTITY_MARKER_COLORS = (
    "#3d6da8",
    "#16817a",
    "#7c5cbf",
    "#d38a17",
    "#b83232",
)
ENTITY_MARKER_SHAPES = ("circle", "diamond", "square", "triangle")
PORTRAIT_SIZE = 38
PLAYER_ARROW = QPolygonF((QPointF(0, -12), QPointF(9, 9), QPointF(0, 4), QPointF(-9, 9)))


def _marker_style(marker: str) -> tuple[str, str, str]:
    if marker.startswith("map-entity:"):
        try:
            index = max(1, int(marker.partition(":")[2]))
        except ValueError:
            index = 1
        return (
            ENTITY_MARKER_COLORS[(index - 1) % len(ENTITY_MARKER_COLORS)],
            str(index),
            ENTITY_MARKER_SHAPES[(index - 1) % len(ENTITY_MARKER_SHAPES)],
        )
    return MARKER_STYLES.get(marker, ("#6b7280", "", "circle"))


class QtMapImageCache:
    def __init__(self, maximum_entries: int = 4, maximum_bytes: int = 160 << 20) -> None:
        if maximum_entries <= 0:
            raise ValueError("Qt map image cache size must be positive")
        self.maximum_entries = maximum_entries
        self.maximum_bytes = maximum_bytes  # the newest image stays, however large it is
        self._entries: OrderedDict[str, QPixmap] = OrderedDict()

    @property
    def size(self) -> int:
        return len(self._entries)

    @property
    def keys(self) -> tuple[str, ...]:
        return tuple(self._entries)

    def load(self, layer: MapLayer) -> QPixmap:
        cached = self.get(layer.key)
        if cached is not None:
            return cached
        return self.store(layer.key, QPixmap.fromImage(_read_map_image(layer)))

    def get(self, key: str) -> QPixmap | None:
        cached = self._entries.pop(key, None)
        if cached is not None:
            self._entries[key] = cached
        return cached

    def store(self, key: str, pixmap: QPixmap) -> QPixmap:
        self._entries[key] = pixmap
        self._entries.move_to_end(key)
        while len(self._entries) > self.maximum_entries or len(self._entries) > 1 and self._bytes() > self.maximum_bytes:
            self._entries.popitem(last=False)
        return pixmap

    def _bytes(self) -> int:
        return sum(pixmap.width() * pixmap.height() * 4 for pixmap in self._entries.values())

    def clear(self) -> None:
        self._entries.clear()

    def invalidate(self, key: str) -> None:
        self._entries.pop(key, None)


class _LargeImageItem(QGraphicsPixmapItem):
    """A picture much larger than the window. Shrunk, it is drawn from a smaller copy, so that no line of it is lost."""

    def __init__(self, pixmap: QPixmap) -> None:
        super().__init__(pixmap)
        self._copies = [pixmap]  # each half as wide as the one before

    def paint(self, painter: QPainter, option: QStyleOptionGraphicsItem, widget: QWidget | None = None) -> None:
        transform = painter.worldTransform()
        scale = hypot(transform.m11(), transform.m12())
        index = 0
        while scale <= 0.5 and self._copies[index].height() > 1:
            scale *= 2
            index += 1
            if index == len(self._copies):
                last = self._copies[-1]
                self._copies.append(last.scaled(
                    max(1, last.width() // 2), max(1, last.height() // 2), Qt.AspectRatioMode.IgnoreAspectRatio,
                    Qt.TransformationMode.SmoothTransformation))
        copy = self._copies[index]
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, scale < 1 or bool(transform.m12()))
        painter.drawPixmap(QRectF(self.pixmap().rect()), copy, QRectF(copy.rect()))


class _SizedMarkerItem(QGraphicsPixmapItem):
    """A picture with a width on the map, and a least one on the screen."""

    def __init__(self, pixmap: QPixmap, width: float, least: int) -> None:
        super().__init__(pixmap)
        self._width, self._least = width, least
        self.setOffset(-pixmap.width() / 2, -pixmap.height() / 2)
        self.setTransformationMode(Qt.TransformationMode.SmoothTransformation)

    def fit(self, scale: float, icon_scale: float) -> None:
        self.setScale(max(self._width, self._least / scale) / self.pixmap().width() * icon_scale)


class QtMapView(QGraphicsView):
    ZOOM_LEVELS = (1, 2, 4, 8, 16)
    PATH_CHUNK_POINTS = 1024
    PATH_INCREMENT_LIMIT = 128
    OBJECTIVE_FLASH_INTERVAL_MS = 450
    PLAYER_BLINK_INTERVAL_MS = 450
    WAYPOINT_SPRITE_CACHE_ENTRIES = 64
    HIDDEN_OVERLAYS = frozenset(("path", "collectibles", "npcs", "encounters"))

    def __init__(
        self,
        document: MapDocument,
        *,
        image_cache: QtMapImageCache | None = None,
        hero_paths: dict[str, list[tuple[int, int]]] | None = None,
        animate_objectives: bool = True,
        blink_player: bool = True,
        follow_zoomed: bool = False,
        nearby: bool = False,
        icon_scale: float = 1.0,
        parent: QWidget | None = None,
    ) -> None:
        if not document.layers:
            raise ValueError("Map document must contain at least one layer")
        super().__init__(parent)
        self.document = document
        self.layers = {layer.key: layer for layer in document.layers}
        self._image_cache = image_cache or QtMapImageCache()
        self._marker_image_cache = QtMapImageCache(maximum_entries=128)
        self._map_scene = QGraphicsScene(self)
        self.setScene(self._map_scene)
        self.setAccessibleName(document.title)
        self.setBackgroundBrush(QColor("#050a12"))
        self.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        self.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
        self.setDragMode(QGraphicsView.DragMode.NoDrag)
        self._layer_key = document.layers[0].key
        self._image_view = "Cutaway"
        self._navigation_key: str | None = None
        self._position: MapPosition | None = None
        self._player_location: tuple[str, int, bool] | None = None
        self._indoor_map_id: int | None = None
        self._overlays: dict[str, tuple[MapWaypoint, ...]] = {}
        self._overlay_signature: tuple[MapOverlay, ...] = ()
        self._pixmap: QPixmap | None = None
        self._image_jobs: dict[str, tuple[MapLayer, Future[QImage]]] = {}
        self._image_errors: dict[str, tuple[MapLayer, str]] = {}
        self._image_timer = QTimer(self)
        self._image_timer.setInterval(30)
        self._image_timer.timeout.connect(self._collect_map_images)
        self._waypoint_sprites: OrderedDict[str, QPixmap] = OrderedDict()
        self._image_items: list[QGraphicsPixmapItem] = []
        self._static_items: list[QGraphicsItem] = []
        self._overlay_items: list[QGraphicsItem] = []
        self._overlay_groups: dict[tuple[MapWaypoint, int], list[QGraphicsItem]] = {}
        self._overlay_layer: MapLayer | None = None
        self._static_classified_items: list[tuple[QGraphicsItem, str, bool]] = []
        self._overlay_classified_items: list[tuple[QGraphicsItem, str, bool]] = []
        self._materialized_static_kinds: set[str] = set()
        self._player_items: list[QGraphicsEllipseItem | QGraphicsPolygonItem | QGraphicsPixmapItem] = []
        self._player_look: tuple[bool, Path | None] = False, None
        self._path_items: list[QGraphicsPathItem] = []
        self._path_increment_items: list[QGraphicsItem] = []
        self._path_snapshot: tuple[tuple[int, int], ...] = ()
        self._hero_paths = hero_paths if hero_paths is not None else {}
        available_kinds = (
            set(document.overlay_kinds)
            | {waypoint.kind for layer in document.layers for waypoint in layer.waypoints}
            | {region.kind for layer in document.layers for region in layer.regions}
            | {"player", "path"}
        )
        self._overlay_visibility = {
            kind: kind not in self.HIDDEN_OVERLAYS for kind in available_kinds
        }
        self._hide_completed = False
        self._animate_objectives = animate_objectives
        self._objective_flash_visible = True
        self._objective_timer = QTimer(self)
        self._objective_timer.setInterval(self.OBJECTIVE_FLASH_INTERVAL_MS)
        self._objective_timer.timeout.connect(self._toggle_objective_flash)
        self._blink_player = bool(blink_player)
        self._player_blink_visible = True
        self._player_timer = QTimer(self)
        self._player_timer.setInterval(self.PLAYER_BLINK_INTERVAL_MS)
        self._player_timer.timeout.connect(self._toggle_player_blink)
        self._zoom = 1
        self._scale = 1.0  # screen pixels to a pixel of the map
        self._icon_scale = clamp_icon_scale(icon_scale)
        self._follow_zoomed = bool(follow_zoomed)
        self._nearby = bool(nearby)  # a minimap: zoom means how much of the player's surroundings
        self._panning = False
        self._static_build_count = 0
        self._dynamic_update_count = 0

    @property
    def layer_key(self) -> str:
        return self._layer_key

    @property
    def current_layer(self) -> MapLayer:
        return self.layers[self._layer_key]

    @property
    def image_view(self) -> str:
        layer = self.current_layer
        return self._image_view if any(variant.title == self._image_view for variant in layer.image_variants) else layer.image_title

    def set_image_view(self, title: str) -> None:
        allowed = {self.current_layer.image_title, *(variant.title for variant in self.current_layer.image_variants)}
        if title not in allowed or title == self._image_view:
            return
        self._image_view = title
        center = self.mapToScene(self.viewport().rect().center())
        self._rebuild_scene()
        self.centerOn(center)

    @property
    def position(self) -> MapPosition | None:
        return self._position

    @property
    def indoor_map_id(self) -> int | None:
        return self._indoor_map_id

    @property
    def zoom(self) -> int:
        return self._zoom

    @property
    def follows_player(self) -> bool:
        return self._follow_zoomed

    @property
    def icon_scale(self) -> float:
        return self._icon_scale

    def set_icon_scale(self, scale: float) -> bool:
        """Resize every marker, the objective ring and the player marker; 1.0 is the original size."""
        scale = clamp_icon_scale(scale)
        if scale == self._icon_scale:
            return False
        self._icon_scale = scale
        for item in (*self._static_items, *self._overlay_items, *self._player_items):
            if item.data(_ICON_ROLE):
                self._size_icon(item)
        return True

    def set_follow_player(self, enabled: bool) -> None:
        """Keep the player centred while zoomed in; re-centres at once when turned on."""
        self._follow_zoomed = bool(enabled)
        if self._follow_zoomed and self._zoom > 1 and self._navigation_key is None:
            self._center_on_player()

    @property
    def image_cache(self) -> QtMapImageCache:
        return self._image_cache

    @property
    def static_build_count(self) -> int:
        return self._static_build_count

    @property
    def dynamic_update_count(self) -> int:
        return self._dynamic_update_count

    @property
    def image_item_count(self) -> int:
        return len(self._image_items)

    @property
    def player_scene_positions(self) -> tuple[tuple[float, float], ...]:
        return tuple((item.pos().x(), item.pos().y()) for item in self._player_items)

    @property
    def available_overlay_kinds(self) -> tuple[str, ...]:
        preferred = (
            "player",
            "path",
            "objective",
            "entrance",
            "collectibles",
            "npcs",
            "encounters",
        )
        kinds = set(self._overlay_visibility)
        return tuple(kind for kind in preferred if kind in kinds) + tuple(
            sorted(kinds - set(preferred))
        )

    @property
    def overlay_visibility(self) -> dict[str, bool]:
        return dict(self._overlay_visibility)

    @property
    def hide_completed(self) -> bool:
        return self._hide_completed

    @property
    def path_item_count(self) -> int:
        return len(self._path_items) + len(self._path_increment_items)

    @property
    def objective_animation_enabled(self) -> bool:
        return self._animate_objectives

    @property
    def objective_timer_active(self) -> bool:
        return self._objective_timer.isActive()

    @property
    def player_blink_enabled(self) -> bool:
        return self._blink_player

    @property
    def player_timer_active(self) -> bool:
        return self._player_timer.isActive()

    def visible_waypoints(self) -> tuple[MapWaypoint, ...]:
        layer = self.layers[self._layer_key]
        waypoints = layer.waypoints + self._overlays.get(layer.key, ())
        return tuple(
            waypoint
            for waypoint in waypoints
            if self._overlay_visibility.get(waypoint.kind, True)
            and not (self._hide_completed and waypoint.completed)
        )

    def visible_regions(self) -> tuple[MapRegion, ...]:
        layer = self.layers[self._layer_key]
        return tuple(
            region
            for region in layer.regions
            if self._overlay_visibility.get(region.kind, True)
        )

    def set_overlay_visible(self, kind: str, visible: bool) -> bool:
        if kind not in self._overlay_visibility:
            return False
        visible = bool(visible)
        if self._overlay_visibility[kind] == visible:
            return False
        self._overlay_visibility[kind] = visible
        if visible and self._pixmap is not None:
            if kind == "path" and not self._path_items:
                self._rebuild_path_items()
            if kind not in self._materialized_static_kinds:
                self._build_static_items(self.current_layer, {kind})
        if self._pixmap is not None:
            self._rebuild_overlay_items()
        self._apply_item_visibility()
        if kind == "player":
            self._sync_player_timer()
        return True

    def set_hide_completed(self, hidden: bool) -> bool:
        hidden = bool(hidden)
        if hidden == self._hide_completed:
            return False
        self._hide_completed = hidden
        self._apply_item_visibility()
        return True

    def set_hero_paths(self, paths: dict[str, list[tuple[int, int]]]) -> None:
        self._hero_paths = paths
        self._sync_path_items()

    def set_objective_animation(self, enabled: bool) -> None:
        self._animate_objectives = bool(enabled)
        self._objective_flash_visible = True
        self._sync_objective_timer()
        self._apply_item_visibility()

    def set_layer(self, key: str, *, render: bool = True) -> bool:
        if key not in self.layers:
            raise KeyError(key)
        if key == self._layer_key and (self._pixmap is not None or not render):
            return False
        self._layer_key = key
        if render:
            self._rebuild_scene()
        else:
            self._pixmap = None
            self._map_scene.clear()
            self._image_items = []
            self._static_items = []
            self._overlay_items = []
            self._overlay_groups = {}
            self._static_classified_items = []
            self._overlay_classified_items = []
            self._player_items = []
            self._path_items = []
            self._path_increment_items = []
            self._path_snapshot = ()
        return True

    def browse_layer(self, key: str) -> None:
        if key not in self.layers:
            raise KeyError(key)
        self._navigation_key = key
        self._position = None
        self._indoor_map_id = None
        self.set_layer(key, render=False)
        self._rebuild_scene()

    def follow_player(self) -> None:
        self._navigation_key = None
        self._position = None

    def update_document(self, document: MapDocument, *, render: bool = True) -> None:
        center = self.mapToScene(self.viewport().rect().center())
        previous = self.layers[self._layer_key]
        previous_image = next((variant for variant in previous.image_variants if variant.title == self._image_view), previous)
        for layer in document.layers:
            if self.layers.get(layer.key) != layer:
                self._image_cache.invalidate(layer.key)
                for variant in layer.image_variants:
                    self._image_cache.invalidate(variant.key)
        self.document = document
        self.layers = {layer.key: layer for layer in document.layers}
        current = self.layers[self._layer_key]
        current_image = next((variant for variant in current.image_variants if variant.title == self._image_view), current)
        if (current_image.image_path != previous_image.image_path
            or current_image.image_loader != previous_image.image_loader
                or current.waypoints != previous.waypoints or current.regions != previous.regions
                or current.wraps != previous.wraps):
            self._image_cache.invalidate(current_image.key)
            self._pixmap = None
            if render:
                self._rebuild_scene()
                self.centerOn(center)

    def update_map(
        self,
        position: MapPosition,
        overlays: tuple[MapOverlay, ...] = (),
    ) -> None:
        previous = self._position
        previous_layer_key = self._layer_key
        matching = map_layer_for_position(self.document, position)
        location = (position.area, -1 if position.is_world else position.map_id, position.is_world)
        if self._player_location is not None and location != self._player_location:
            self._navigation_key = None
        self._player_location = location
        self._position = position if matching is not None else tracked_map_position(previous, position)
        self._indoor_map_id = None if position.is_world or matching is not None else position.map_id
        if matching is not None and (
            previous is None
            or previous.area != position.area
            or previous.map_id != position.map_id
        ):
            self._layer_key = matching.key
        if self._navigation_key is not None:
            self._layer_key = self._navigation_key
            self._position = position if matching is not None and matching.key == self._navigation_key else None
            self._indoor_map_id = None
        overlay_map: dict[str, tuple[MapWaypoint, ...]] = {}
        for overlay in overlays:
            overlay_map[overlay.layer_key] = (
                overlay_map.get(overlay.layer_key, ()) + overlay.waypoints
            )
        overlay_changed = overlays != self._overlay_signature
        self._overlays = overlay_map
        self._overlay_signature = overlays
        if self._pixmap is None or self._layer_key != previous_layer_key:
            self._rebuild_scene()
            return
        if overlay_changed:
            self._rebuild_overlay_items()
        self._update_player_items()
        if self.current_layer.turns:
            if self._position != previous:
                self._apply_transform(recenter=True)
        elif (
            self._follow_zoomed
            and self._zoom > 1
            and not self._panning
            and self._navigation_key is None
            and self._position is not None
            and self._position != previous
        ):
            self._center_on_player()
        self._sync_path_items()
        self._apply_item_visibility()
        self._dynamic_update_count += 1

    def set_zoom(self, zoom: int) -> bool:
        if zoom not in self.ZOOM_LEVELS:
            raise ValueError(f"Unsupported map zoom: {zoom}")
        if zoom == self._zoom:
            return False
        self._zoom = zoom
        self.setDragMode(
            QGraphicsView.DragMode.ScrollHandDrag
            if zoom > 1
            else QGraphicsView.DragMode.NoDrag
        )
        self._apply_transform(recenter=True)
        return True

    def change_zoom(self, steps: int) -> int:
        index = self.ZOOM_LEVELS.index(self._zoom)
        index = max(0, min(len(self.ZOOM_LEVELS) - 1, index + steps))
        self.set_zoom(self.ZOOM_LEVELS[index])
        return self._zoom

    def recenter(self) -> None:
        self._apply_transform(recenter=True)

    def center_on_waypoint(self, waypoint: MapWaypoint) -> None:
        layer = self.layers[self._layer_key]
        source_x, source_y = waypoint_source_point(waypoint, layer)
        self.centerOn(*self._central_source_point(layer, source_x, source_y))

    def center_on_region(self, region: MapRegion) -> None:
        layer = self.layers[self._layer_key]
        source_x = (
            region.x + layer.offset_x + region.width / 2
        ) * layer.tile_width
        source_y = (
            region.y + layer.offset_y + region.height / 2
        ) * layer.tile_height
        self.centerOn(*self._central_source_point(layer, source_x, source_y))

    def wheelEvent(self, event: QWheelEvent) -> None:
        delta = event.angleDelta().y()
        if delta:
            self.change_zoom(1 if delta > 0 else -1)
            event.accept()
            return
        super().wheelEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._panning = True
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._panning = False
        super().mouseReleaseEvent(event)

    def resizeEvent(self, event: QResizeEvent) -> None:
        center = self.mapToScene(self.viewport().rect().center())
        super().resizeEvent(event)
        self._apply_transform(center=center)

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self._sync_objective_timer()
        self._sync_player_timer()

    def hideEvent(self, event: QHideEvent) -> None:
        self._panning = False
        self._objective_timer.stop()
        self._player_timer.stop()
        self._player_blink_visible = True
        self._apply_item_visibility()
        super().hideEvent(event)

    def _image_layer(self) -> MapLayer:
        layer = self.current_layer
        return next((variant for variant in layer.image_variants if variant.title == self._image_view), layer)

    def _map_pixmap(self, layer: MapLayer) -> QPixmap | None:
        if not layer.background_image:
            return self._image_cache.load(layer)
        cached = self._image_cache.get(layer.key)
        if cached is not None:
            return cached
        failed = self._image_errors.get(layer.key)
        if failed is not None and failed[0] == layer:
            return None
        pending = self._image_jobs.get(layer.key)
        if pending is None or pending[0] != layer:
            self._image_jobs[layer.key] = (layer, _IMAGE_WORKERS.submit(_read_map_image, layer))
            self._image_timer.start()
        return None

    def _collect_map_images(self) -> None:
        refresh = False
        for key, (layer, future) in tuple(self._image_jobs.items()):
            if not future.done():
                continue
            del self._image_jobs[key]
            if layer != self._image_layer():
                continue
            try:
                self._image_cache.store(key, QPixmap.fromImage(future.result()))
            except (OSError, ValueError, IndexError, RuntimeError) as error:
                self._image_errors[key] = (layer, str(error))
            refresh = True
        if not self._image_jobs:
            self._image_timer.stop()
        if refresh:
            self._rebuild_scene()

    def _rebuild_scene(self) -> None:
        layer = self.current_layer
        image_layer = self._image_layer()
        self._pixmap = self._map_pixmap(image_layer)
        self._map_scene.clear()
        self._image_items = []
        self._static_items = []
        self._overlay_items = []
        self._overlay_groups = {}
        self._static_classified_items = []
        self._overlay_classified_items = []
        self._materialized_static_kinds = set()
        self._player_items = []
        self._path_items = []
        self._path_increment_items = []
        self._path_snapshot = ()
        if self._pixmap is None:
            error = self._image_errors.get(image_layer.key)
            message = f"Map unavailable: {error[1]}" if error is not None and error[0] == image_layer else "Rendering map..."
            item = self._map_scene.addSimpleText(message)
            item.setBrush(QColor("#ffffff"))
            self._map_scene.setSceneRect(item.boundingRect().adjusted(-10, -10, 10, 10))
            return
        width = self._pixmap.width()
        height = self._pixmap.height()
        for offset_x, offset_y in _tile_offsets(layer, width, height):
            if layer.span:
                item = _LargeImageItem(self._pixmap)
                self._map_scene.addItem(item)
            else:
                item = self._map_scene.addPixmap(self._pixmap)
                item.setTransformationMode(Qt.TransformationMode.FastTransformation)
            item.setPos(offset_x, offset_y)
            item.setZValue(0)
            self._image_items.append(item)
        self._map_scene.setSceneRect(_scene_rect(layer, width, height))
        self._build_static_items(layer)
        self._rebuild_overlay_items()
        self._update_player_items()
        self._rebuild_path_items()
        self._apply_item_visibility()
        self._static_build_count += 1
        self._apply_transform(recenter=True)

    def _build_static_items(
        self,
        layer: MapLayer,
        kinds: set[str] | None = None,
    ) -> None:
        assert self._pixmap is not None
        requested = kinds or {
            kind for kind, visible in self._overlay_visibility.items() if visible
        }
        width = self._pixmap.width()
        height = self._pixmap.height()
        for region in layer.regions:
            if region.kind not in requested:
                continue
            source_x = (region.x + layer.offset_x) * layer.tile_width
            source_y = (region.y + layer.offset_y) * layer.tile_height
            region_width = region.width * layer.tile_width
            region_height = region.height * layer.tile_height
            region_fill = QColor(region.color)
            if len(region.color) != 9:  # "#AARRGGBB" keeps its own opacity
                region_fill.setAlpha(64)
            for offset_x, offset_y in _tile_offsets(layer, width, height):
                item = self._map_scene.addRect(
                    source_x + offset_x,
                    source_y + offset_y,
                    region_width,
                    region_height,
                    QPen(QColor(region.color), 1),
                    region_fill,
                )
                item.setToolTip(_tooltip(region.title, region.detail))
                item.setZValue(5)
                self._static_items.append(item)
                self._static_classified_items.append((item, region.kind, False))
                label = region.label or region.compact_label
                if region.kind == "encounters" and label:
                    text = self._map_scene.addSimpleText(label)
                    text.setBrush(QColor("#ffffff"))
                    text.setFlag(
                        QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations
                    )
                    bounds = text.boundingRect()
                    text.setPos(
                        source_x + offset_x + region_width / 2 - bounds.width() / 2,
                        source_y + offset_y + region_height / 2 - bounds.height() / 2,
                    )
                    text.setToolTip(_tooltip(region.title, region.detail))
                    text.setZValue(6)
                    self._static_items.append(text)
                    self._static_classified_items.append((text, region.kind, False))
        for waypoint in layer.waypoints:
            if waypoint.kind not in requested:
                continue
            items = self._create_waypoint_items(layer, waypoint)
            self._static_items.extend(items)
            self._static_classified_items.extend(
                (item, waypoint.kind, waypoint.completed) for item in items
            )
        self._materialized_static_kinds.update(requested)

    def _rebuild_overlay_items(self) -> None:
        """Only what is new or gone: a level can hold hundreds of rings, and each one taken changes the overlay."""
        layer = self.layers[self._layer_key]
        previous = self._overlay_groups if self._overlay_layer == layer else {}
        if not previous:
            for item in self._overlay_items:
                self._map_scene.removeItem(item)
        self._overlay_layer = layer
        self._overlay_groups = {}
        self._overlay_items = []
        self._overlay_classified_items = []
        counts: Counter[MapWaypoint] = Counter()
        for waypoint in self._overlays.get(layer.key, ()):
            if not self._overlay_visibility.get(waypoint.kind, True):
                continue
            key = waypoint, counts[waypoint]
            counts[waypoint] += 1
            items = previous.pop(key, None)
            if items is None:
                items = self._create_waypoint_items(layer, waypoint)
            self._overlay_groups[key] = items
            self._overlay_items.extend(items)
            self._overlay_classified_items.extend(
                (item, waypoint.kind, waypoint.completed) for item in items
            )
        for items in previous.values():
            for item in items:
                self._map_scene.removeItem(item)
        self._sync_objective_timer()
        self._apply_item_visibility()

    def _waypoint_sprite(self, path: Path) -> QPixmap | None:
        """The waypoint's own artwork, or None when it cannot be read.

        Plugins name these files after the art they hold, so a cached pixmap
        never goes stale and overlay rebuilds stay off the disk.
        """
        key = str(path)
        pixmap = self._waypoint_sprites.pop(key, None)
        if pixmap is None:
            pixmap = QPixmap(key)
            if pixmap.isNull():
                return None
        self._waypoint_sprites[key] = pixmap
        while len(self._waypoint_sprites) > self.WAYPOINT_SPRITE_CACHE_ENTRIES:
            self._waypoint_sprites.popitem(last=False)
        return pixmap

    def _size_icon(self, item: QGraphicsItem) -> None:
        item.setData(_ICON_ROLE, True)
        if isinstance(item, _SizedMarkerItem):
            item.fit(self._scale, self._icon_scale)
        else:
            item.setScale(self._icon_scale)

    def _create_waypoint_items(
        self,
        layer: MapLayer,
        waypoint: MapWaypoint,
    ) -> list[QGraphicsItem]:
        assert self._pixmap is not None
        source_x, source_y = waypoint_source_point(waypoint, layer)
        color = QColor("#767b77" if waypoint.completed else "#bb3e2f")
        items: list[QGraphicsItem] = []
        marker_image = (self._marker_image_cache.load(MapLayer(
            str(waypoint.image_path), waypoint.title, layer.area, waypoint.image_path))
            if waypoint.image_path is not None else None)
        for offset_x, offset_y in _tile_offsets(
            layer,
            self._pixmap.width(),
            self._pixmap.height(),
        ):
            if marker_image is not None:
                if waypoint.image_width:
                    item = _SizedMarkerItem(marker_image, waypoint.image_width, waypoint.min_width)
                    self._map_scene.addItem(item)
                else:
                    item = self._map_scene.addPixmap(marker_image)
                    item.setOffset(-marker_image.width() / 2, -marker_image.height() + layer.tile_height / 2)
                    item.setTransformationMode(Qt.TransformationMode.FastTransformation)
                item.setData(1, "bitmap")
            elif waypoint.kind == "objective":
                ring = self._map_scene.addEllipse(
                    -11,
                    -11,
                    22,
                    22,
                    QPen(QColor("#f8c24e"), 3),
                )
                ring.setData(0, "objective-ring")
                ring.setFlag(
                    QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations
                )
                ring.setPos(source_x + offset_x, source_y + offset_y)
                self._size_icon(ring)
                ring.setToolTip(_tooltip(waypoint.title, waypoint.detail))
                ring.setZValue(11)
                items.append(ring)
                item = self._map_scene.addPolygon(
                    QPolygonF(
                        (
                            QPointF(0, -7),
                            QPointF(7, 0),
                            QPointF(0, 7),
                            QPointF(-7, 0),
                        )
                    ),
                    QPen(QColor("#ffffff"), 2),
                    QColor("#bb3e2f"),
                )
                item.setData(1, "objective")
            elif waypoint.image_path is not None and (
                sprite := self._waypoint_sprite(waypoint.image_path)
            ) is not None:
                item = self._map_scene.addPixmap(sprite)
                item.setOffset(-sprite.width() / 2, -sprite.height() / 2)
                item.setData(1, "bitmap")
            elif not uses_marker_glyph(waypoint):
                item = self._map_scene.addEllipse(
                    -4,
                    -4,
                    8,
                    8,
                    QPen(QColor("#ffffff"), 1),
                    QColor(
                        "#16817a"
                        if waypoint.kind == "collectibles"
                        else "#bb3e2f"
                    ),
                )
                item.setData(1, "dot")
            else:
                marker = waypoint.marker or "person"
                marker_color, symbol, shape = _marker_style(marker)
                fill = QColor("#767b77" if waypoint.completed else marker_color)
                if shape in {"boat", "balloon"}:
                    path = QPainterPath()
                    if shape == "boat":
                        path.moveTo(-6, 0)
                        path.lineTo(6, 0)
                        path.lineTo(3, 4)
                        path.lineTo(-3, 4)
                        path.closeSubpath()
                        path.moveTo(-1, -6)
                        path.lineTo(4, -1)
                        path.lineTo(-1, -1)
                        path.closeSubpath()
                    else:
                        path.addEllipse(-4, -6, 8, 8)
                        path.moveTo(-2, 2)
                        path.lineTo(-1, 4)
                        path.moveTo(2, 2)
                        path.lineTo(1, 4)
                        path.addRect(-1.5, 4, 3, 2)
                    item = self._map_scene.addPath(path, QPen(QColor("#ffffff"), 1), fill)
                elif shape == "diamond":
                    item = self._map_scene.addPolygon(
                        QPolygonF(
                            (
                                QPointF(0, -6),
                                QPointF(6, 0),
                                QPointF(0, 6),
                                QPointF(-6, 0),
                            )
                        ),
                        QPen(QColor("#ffffff"), 1),
                        fill,
                    )
                elif shape in {"triangle", "triangle-down"}:
                    vertical = -6 if shape == "triangle" else 6
                    base = 5 if shape == "triangle" else -5
                    item = self._map_scene.addPolygon(
                        QPolygonF(
                            (
                                QPointF(0, vertical),
                                QPointF(6, base),
                                QPointF(-6, base),
                            )
                        ),
                        QPen(QColor("#ffffff"), 1),
                        fill,
                    )
                elif shape in {"square", "chest"}:
                    half_height = 4 if shape == "chest" else 5
                    item = self._map_scene.addRect(
                        -5,
                        -half_height,
                        10,
                        half_height * 2,
                        QPen(QColor("#ffffff"), 1),
                        fill,
                    )
                else:
                    item = self._map_scene.addEllipse(
                        -5,
                        -5,
                        10,
                        10,
                        QPen(QColor("#ffffff"), 1),
                        fill,
                    )
                item.setData(1, shape)
                item.setData(2, symbol)
            item.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations, marker_image is None)
            item.setPos(source_x + offset_x, source_y + offset_y)
            self._size_icon(item)
            item.setToolTip(_tooltip(waypoint.title, waypoint.detail))
            item.setZValue(10)
            items.append(item)
            symbol = str(item.data(2) or "")
            if symbol:
                text = QGraphicsSimpleTextItem(symbol, item)
                if marker.startswith("map-entity:"):
                    font = text.font()
                    font.setPixelSize(7)
                    text.setFont(font)
                text.setBrush(QColor("#ffffff"))
                bounds = text.boundingRect()
                text.setPos(
                    -bounds.x() - bounds.width() / 2,
                    -bounds.y() - bounds.height() / 2,
                )
                text.setToolTip(_tooltip(waypoint.title, waypoint.detail))
                text.setZValue(2)
                text.setData(1, "symbol")
                text.setData(2, symbol)
        return items

    def _update_player_items(self) -> None:
        if self._position is None or self._pixmap is None:
            self._remove_player_items()
            return
        layer = self.layers[self._layer_key]
        if self._position.area != layer.area:
            self._remove_player_items()
            return
        source_x, source_y = map_source_point(self._position, layer)
        offsets = _tile_offsets(
            layer,
            self._pixmap.width(),
            self._pixmap.height(),
        )
        heading, picture = self._position.heading, self._position.image_path
        look = heading is not None, picture
        if len(self._player_items) != len(offsets) or look != self._player_look:
            self._remove_player_items()
            self._player_look = look
            pen, brush = QPen(QColor("#20251f"), 2), QColor("#f8c24e")
            portrait = self._waypoint_sprite(picture) if heading is None and picture is not None else None
            for _ in offsets:
                if heading is not None:
                    item = self._map_scene.addPolygon(PLAYER_ARROW, pen, brush)
                elif portrait is not None:
                    item = self._map_scene.addPixmap(_player_portrait(portrait))
                    item.setOffset(-PORTRAIT_SIZE / 2, -PORTRAIT_SIZE / 2)
                else:
                    item = self._map_scene.addEllipse(-7, -7, 14, 14, pen, brush)
                item.setFlag(
                    QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations
                )
                item.setZValue(20)
                self._size_icon(item)
                self._player_items.append(item)
        tooltip = f"Player · {self._position.x},{self._position.y}"
        for item, (offset_x, offset_y) in zip(self._player_items, offsets):
            item.setPos(source_x + offset_x, source_y + offset_y)
            item.setRotation(0 if heading is None or layer.turns else heading)
            item.setToolTip(tooltip)
        self._apply_item_visibility()
        self._sync_player_timer()

    def _remove_player_items(self) -> None:
        for item in self._player_items:
            self._map_scene.removeItem(item)
        self._player_items = []
        self._sync_player_timer()

    def _apply_item_visibility(self) -> None:
        for item, kind, completed in (
            *self._static_classified_items,
            *self._overlay_classified_items,
        ):
            visible = self._overlay_visibility.get(kind, True)
            if completed and self._hide_completed:
                visible = False
            if item.data(0) == "objective-ring" and self._animate_objectives:
                visible = visible and self._objective_flash_visible
            item.setVisible(visible)
        player_visible = self._overlay_visibility.get("player", True)
        if self._blink_player:
            player_visible = player_visible and self._player_blink_visible
        for item in self._player_items:
            item.setVisible(player_visible)
        path_visible = self._overlay_visibility.get("path", True)
        for item in (*self._path_items, *self._path_increment_items):
            item.setVisible(path_visible)

    def _sync_objective_timer(self) -> None:
        has_objective = any(
            item.data(0) == "objective-ring"
            for item, _, _ in (
                *self._static_classified_items,
                *self._overlay_classified_items,
            )
        )
        objective_visible = self._overlay_visibility.get("objective", True)
        if (
            self._animate_objectives
            and objective_visible
            and has_objective
            and self.isVisible()
        ):
            if not self._objective_timer.isActive():
                self._objective_timer.start()
        else:
            self._objective_timer.stop()
            self._objective_flash_visible = True

    def _toggle_objective_flash(self) -> None:
        self._objective_flash_visible = not self._objective_flash_visible
        self._apply_item_visibility()

    def _sync_player_timer(self) -> None:
        should_blink = (
            self._blink_player
            and self._player_look == (False, None)  # a dot is easily missed; a picture or an arrow is not
            and bool(self._player_items)
            and self._overlay_visibility.get("player", True)
            and self.isVisible()
        )
        if should_blink:
            if not self._player_timer.isActive():
                self._player_timer.start()
            return
        self._player_timer.stop()
        self._player_blink_visible = True

    def _toggle_player_blink(self) -> None:
        self._player_blink_visible = not self._player_blink_visible
        self._apply_item_visibility()

    def _sync_path_items(self) -> None:
        points = tuple(self._hero_paths.get(self._layer_key, ()))
        if points == self._path_snapshot:
            return
        if not self._overlay_visibility.get("path", True):
            self._path_snapshot = points
            return
        previous = self._path_snapshot
        extends = (
            bool(previous)
            and len(points) >= len(previous)
            and points[: len(previous)] == previous
        )
        added = len(points) - len(previous) if extends else len(points)
        if (
            extends
            and added <= self.PATH_INCREMENT_LIMIT
            and self._path_items
            and self._overlay_visibility.get("path", True)
        ):
            self._append_path_segments(previous, points)
            self._path_snapshot = points
            if len(self._path_increment_items) >= self.PATH_INCREMENT_LIMIT:
                self._rebuild_path_items()
            return
        self._path_snapshot = points
        self._rebuild_path_items()

    def _rebuild_path_items(self) -> None:
        for item in (*self._path_items, *self._path_increment_items):
            self._map_scene.removeItem(item)
        self._path_items = []
        self._path_increment_items = []
        points = tuple(self._hero_paths.get(self._layer_key, ()))
        self._path_snapshot = points
        if (
            self._pixmap is None
            or len(points) < 2
            or not self._overlay_visibility.get("path", True)
        ):
            return
        layer = self.layers[self._layer_key]
        width = self._pixmap.width()
        height = self._pixmap.height()
        for run in _path_runs(points, width, height, layer.wraps):
            for start in range(0, len(run) - 1, self.PATH_CHUNK_POINTS - 1):
                chunk = run[start : start + self.PATH_CHUNK_POINTS]
                if len(chunk) < 2:
                    continue
                for offset_x, offset_y in _tile_offsets(layer, width, height):
                    path = QPainterPath(
                        QPointF(chunk[0][0] + offset_x, chunk[0][1] + offset_y)
                    )
                    for point_x, point_y in chunk[1:]:
                        path.lineTo(point_x + offset_x, point_y + offset_y)
                    item = self._map_scene.addPath(path, _path_pen())
                    item.setZValue(7)
                    self._path_items.append(item)
        self._apply_item_visibility()

    def _append_path_segments(
        self,
        previous: tuple[tuple[int, int], ...],
        points: tuple[tuple[int, int], ...],
    ) -> None:
        if self._pixmap is None:
            return
        layer = self.layers[self._layer_key]
        width = self._pixmap.width()
        height = self._pixmap.height()
        start_index = max(1, len(previous))
        for index in range(start_index, len(points)):
            start = points[index - 1]
            end = points[index]
            if layer.wraps and (
                abs(start[0] - end[0]) > width / 2
                or abs(start[1] - end[1]) > height / 2
            ):
                continue
            for offset_x, offset_y in _tile_offsets(layer, width, height):
                item = self._map_scene.addLine(
                    start[0] + offset_x,
                    start[1] + offset_y,
                    end[0] + offset_x,
                    end[1] + offset_y,
                    _path_pen(),
                )
                item.setZValue(7)
                self._path_increment_items.append(item)
        self._apply_item_visibility()

    def _apply_transform(
        self,
        *,
        recenter: bool = False,
        center: QPointF | None = None,
    ) -> None:
        if self._pixmap is None:
            return
        layer = self.layers[self._layer_key]
        base_rect = _base_image_rect(layer, self._pixmap.width(), self._pixmap.height())
        around = layer.turns or bool(layer.span) and self._nearby and self._zoom > 1
        bars = Qt.ScrollBarPolicy.ScrollBarAlwaysOff if around else Qt.ScrollBarPolicy.ScrollBarAsNeeded
        if self.horizontalScrollBarPolicy() != bars:  # setting the same one lays the view out again as well
            self.setHorizontalScrollBarPolicy(bars)
            self.setVerticalScrollBarPolicy(bars)
        scale = self._around_scale(layer, base_rect) if around else self._fit_scale(base_rect) * self._zoom
        self.resetTransform()
        self.centerOn(base_rect.center())
        self.scale(scale, scale)
        if layer.turns and self._position is not None and self._position.heading is not None:
            self.rotate(-self._position.heading)
        if scale != self._scale:
            self._scale = scale
            for item in (*self._static_items, *self._overlay_items):
                if isinstance(item, _SizedMarkerItem):
                    self._size_icon(item)
        if (recenter or layer.turns) and self._center_on_player():
            return
        if center is not None:
            self.centerOn(center)

    def _around_scale(self, layer: MapLayer, base_rect: QRectF) -> float:
        size = self.maximumViewportSize()
        scale = max(1, min(size.width(), size.height())) / max(1, layer.span)
        if layer.turns:
            return scale
        return max(scale * self._zoom / MINIMAP_ZOOM, _fit_ratio(base_rect, size.width(), size.height()))

    def _fit_scale(self, base_rect: QRectF) -> float:
        # fitInView measures the current viewport, which shrinks and grows as
        # scrollbars toggle; at some sizes the zoomed fit flipped them on every
        # resize and froze the UI. Size the fit from the viewport Qt will settle
        # on for this zoom, so the scale is the same whether bars show or not.
        if base_rect.isEmpty():
            return 1.0
        available = self.maximumViewportSize()
        width, height = available.width(), available.height()
        fit = _fit_ratio(base_rect, width, height)
        scene = self.sceneRect()
        content_width = scene.width() * fit * self._zoom
        content_height = scene.height() * fit * self._zoom
        extent = self.style().pixelMetric(QStyle.PixelMetric.PM_ScrollBarExtent, None, self)
        as_needed = Qt.ScrollBarPolicy.ScrollBarAsNeeded
        horizontal = self.horizontalScrollBarPolicy() == as_needed and content_width > width
        vertical = self.verticalScrollBarPolicy() == as_needed and content_height > height
        if horizontal and not vertical:
            vertical = self.verticalScrollBarPolicy() == as_needed and content_height > height - extent
        if vertical and not horizontal:
            horizontal = self.horizontalScrollBarPolicy() == as_needed and content_width > width - extent
        if horizontal:
            height -= extent
        if vertical:
            width -= extent
        return _fit_ratio(base_rect, width, height)

    def _center_on_player(self) -> bool:
        layer = self.layers[self._layer_key]
        if self._position is None or self._position.area != layer.area:
            return False
        source_x, source_y = map_source_point(self._position, layer)
        self.centerOn(*self._central_source_point(layer, source_x, source_y))
        return True

    def _central_source_point(
        self,
        layer: MapLayer,
        source_x: float,
        source_y: float,
    ) -> tuple[float, float]:
        if layer.wraps and self._pixmap is not None:
            source_x += self._pixmap.width()
            source_y += self._pixmap.height()
        return source_x, source_y


def _player_portrait(picture: QPixmap) -> QPixmap:
    """The picture in a frame that stands out from any map."""
    framed = QPixmap(PORTRAIT_SIZE, PORTRAIT_SIZE)
    framed.fill(QColor("#20251f"))
    painter = QPainter(framed)
    painter.fillRect(1, 1, PORTRAIT_SIZE - 2, PORTRAIT_SIZE - 2, QColor("#ffffff"))
    inside = PORTRAIT_SIZE - 6
    painter.drawPixmap(3, 3, picture.scaled(inside, inside, Qt.AspectRatioMode.KeepAspectRatio,
                                            Qt.TransformationMode.FastTransformation))
    painter.end()
    return framed


def _tile_offsets(
    layer: MapLayer,
    width: int,
    height: int,
) -> tuple[tuple[int, int], ...]:
    if not layer.wraps:
        return ((0, 0),)
    return tuple(
        (horizontal * width, vertical * height)
        for vertical in range(3)
        for horizontal in range(3)
    )


def _scene_rect(layer: MapLayer, width: int, height: int) -> QRectF:
    multiplier = 3 if layer.wraps else 1
    return QRectF(0, 0, width * multiplier, height * multiplier)


def _base_image_rect(layer: MapLayer, width: int, height: int) -> QRectF:
    if layer.wraps:
        return QRectF(width, height, width, height)
    return QRectF(0, 0, width, height)


def _fit_ratio(rect: QRectF, width: int, height: int) -> float:
    # Same 2px inset fitInView leaves around the fitted rect.
    margin = 2
    return min(
        max(1, width - 2 * margin) / rect.width(),
        max(1, height - 2 * margin) / rect.height(),
    )


def _tooltip(title: str, detail: str) -> str:
    return title + (f"\n{detail}" if detail else "")


def _path_runs(
    points: tuple[tuple[int, int], ...],
    width: int,
    height: int,
    wraps: bool,
) -> tuple[tuple[tuple[int, int], ...], ...]:
    if len(points) < 2:
        return ()
    runs = []
    current = [points[0]]
    for point in points[1:]:
        previous = current[-1]
        if wraps and (
            abs(previous[0] - point[0]) > width / 2
            or abs(previous[1] - point[1]) > height / 2
        ):
            if len(current) >= 2:
                runs.append(tuple(current))
            current = [point]
        else:
            current.append(point)
    if len(current) >= 2:
        runs.append(tuple(current))
    return tuple(runs)


def _path_pen() -> QPen:
    pen = QPen(QColor("#2f8f83"), 2)
    pen.setCosmetic(True)
    return pen