from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Protocol

from PySide6.QtCore import QSignalBlocker, Qt, QUrl, Signal
from PySide6.QtGui import QCloseEvent, QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from ...core.map import MAX_ICON_SCALE, MIN_ICON_SCALE, clamp_icon_scale, clamp_opacity
from ...core.models import (
    MapDocument,
    MapOverlay,
    MapPosition,
)
from .map_view import MINIMAP_ZOOM, QtMapView
from .theme import apply_qt_theme
from .window_state import (
    WindowStateSettings,
    ensure_frame_on_screen,
    restore_named_window_geometry,
    save_named_window_geometry,
)


LOGGER = logging.getLogger(__name__)

OVERLAY_LABELS = {
    "player": "Player",
    "path": "Hero's path",
    "objective": "Next objective",
    "entrance": "Entrances",
    "collectibles": "Collectibles",
    "story_chests": "Story chests",
    "optional_chests": "Optional chests",
    "npcs": "NPCs",
    "entities": "Entities",
    "encounters": "Enemies",
}


class MapWindowSettings(WindowStateSettings, Protocol):
    def map_view_state(self, key: str) -> dict[str, object]: ...

    def save_map_view_state(self, key: str, state: dict[str, object]) -> None: ...

    def map_icon_scale(self) -> float: ...

    def save_map_icon_scale(self, value: float) -> None: ...


class QtMapWindow(QWidget):
    # Emitted when the user resizes the markers, so sibling windows can follow.
    icon_scale_changed = Signal(float)

    def __init__(
        self,
        owner: QWidget,
        document: MapDocument,
        *,
        compact: bool = False,
        settings: MapWindowSettings | None = None,
        hero_paths: dict[str, list[tuple[int, int]]] | None = None,
        theme: str = "light",
        animate_objectives: bool = True,
        on_view_change: Callable[[], None] | None = None,
    ) -> None:
        flags = Qt.WindowType.Tool if compact else Qt.WindowType.Window
        if owner.windowFlags() & Qt.WindowType.WindowStaysOnTopHint:
            flags |= Qt.WindowType.WindowStaysOnTopHint
        super().__init__(owner, flags)
        if not document.layers:
            raise ValueError("Map document must contain at least one layer")
        self.document = document
        self.compact = compact
        self._settings = settings
        self._state_key = "minimap" if compact else "map"
        self._geometry_key = f"{self._state_key}-qt"
        self._on_view_change = on_view_change
        self._pending_position: MapPosition | None = None
        self._pending_overlays: tuple[MapOverlay, ...] = ()
        self._shutting_down = False
        self.setWindowTitle(f"{document.title} {'Minimap' if compact else 'Map'}")
        self.setAccessibleName(self.windowTitle())
        self.resize(184, 208) if compact else self.resize(760, 800)
        self.setMinimumSize(160, 184) if compact else self.setMinimumSize(320, 300)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.toolbar = QFrame(self)
        toolbar_layout = QHBoxLayout(self.toolbar)
        toolbar_layout.setContentsMargins(8, 6, 8, 6)
        self.layer_combo = QComboBox(self.toolbar)
        self.layer_combo.setAccessibleName("Map layer")
        for layer in document.layers:
            self.layer_combo.addItem(layer.title, layer.key)
        self.layer_combo.setVisible(self.layer_combo.count() > 0)
        self.layer_combo.currentIndexChanged.connect(self._layer_changed)
        toolbar_layout.addWidget(self.layer_combo, 1)
        self.view_combo = QComboBox(self.toolbar)
        self.view_combo.setAccessibleName("Map image view")
        self.view_combo.currentTextChanged.connect(self._image_view_changed)
        self.view_combo.setVisible(False)
        toolbar_layout.addWidget(self.view_combo)
        self.zoom_out = QPushButton("−", self.toolbar)
        self.zoom_out.setAccessibleName("Zoom out")
        self.zoom_out.clicked.connect(lambda: self._change_zoom(-1))
        toolbar_layout.addWidget(self.zoom_out)
        self.zoom_label = QLabel("1×", self.toolbar)
        self.zoom_label.setAccessibleDescription("Current map zoom")
        toolbar_layout.addWidget(self.zoom_label)
        self.zoom_in = QPushButton("+", self.toolbar)
        self.zoom_in.setAccessibleName("Zoom in")
        self.zoom_in.clicked.connect(lambda: self._change_zoom(1))
        toolbar_layout.addWidget(self.zoom_in)
        self.center_button = QPushButton("Center", self.toolbar)
        self.center_button.setAccessibleName("Center map on player")
        self.center_button.clicked.connect(self.map_view_recenter)
        toolbar_layout.addWidget(self.center_button)
        self.follow_check = QCheckBox("Follow", self.toolbar)
        self.follow_check.setAccessibleName("Keep the player centred while zoomed in")
        self.follow_check.setToolTip("Pan with the player when zoomed in")
        self.follow_check.setChecked(compact)
        self.follow_check.toggled.connect(self._follow_changed)
        toolbar_layout.addWidget(self.follow_check)
        layout.addWidget(self.toolbar)

        self.overlay_bar = QFrame(self)
        self.overlay_layout = QGridLayout(self.overlay_bar)
        overlay_layout = self.overlay_layout
        overlay_layout.setContentsMargins(8, 4, 8, 4)
        overlay_layout.setHorizontalSpacing(10)
        overlay_layout.setVerticalSpacing(2)
        self.overlay_checks: dict[str, QCheckBox] = {}
        self.map_view = QtMapView(
            document,
            hero_paths=hero_paths,
            animate_objectives=animate_objectives,
            blink_player=True,
            follow_zoomed=compact,
            nearby=compact,
            icon_scale=settings.map_icon_scale() if settings is not None else 1.0,
            parent=self,
        )
        overlay_columns = 4
        for index, kind in enumerate(self.map_view.available_overlay_kinds):
            checkbox = QCheckBox(
                OVERLAY_LABELS.get(kind, kind.replace("_", " ").title()),
                self.overlay_bar,
            )
            checkbox.setAccessibleName(f"Show {checkbox.text()} on map")
            checkbox.setChecked(self.map_view.overlay_visibility[kind])
            checkbox.toggled.connect(
                lambda visible, selected=kind: self._overlay_changed(selected, visible)
            )
            overlay_layout.addWidget(
                checkbox,
                index // overlay_columns,
                index % overlay_columns,
            )
            self.overlay_checks[kind] = checkbox
        settings_row = (
            len(self.map_view.available_overlay_kinds) + overlay_columns - 1
        ) // overlay_columns
        self.hide_completed = QCheckBox("Hide collected", self.overlay_bar)
        self.hide_completed.setAccessibleName("Hide collected map markers")
        self.hide_completed.toggled.connect(self._hide_completed_changed)
        overlay_layout.addWidget(self.hide_completed, settings_row, 0, 1, 2)
        self.opacity_label = QLabel("Opacity", self.overlay_bar)
        overlay_layout.addWidget(self.opacity_label, settings_row, 2)
        self.opacity_slider = QSlider(Qt.Orientation.Horizontal, self.overlay_bar)
        self.opacity_slider.setRange(30, 100)
        self.opacity_slider.setValue(100)
        self.opacity_slider.setAccessibleName("Map opacity")
        self.opacity_label.setBuddy(self.opacity_slider)
        self.opacity_slider.valueChanged.connect(self._opacity_changed)
        overlay_layout.addWidget(self.opacity_slider, settings_row, 3)
        self.icon_label = QLabel("Icon size", self.overlay_bar)
        overlay_layout.addWidget(self.icon_label, settings_row + 1, 0)
        self.icon_slider = QSlider(Qt.Orientation.Horizontal, self.overlay_bar)
        self.icon_slider.setRange(round(MIN_ICON_SCALE * 100), round(MAX_ICON_SCALE * 100))
        self.icon_slider.setSingleStep(10)
        self.icon_slider.setPageStep(25)
        self.icon_slider.setValue(round(self.map_view.icon_scale * 100))
        self.icon_slider.setAccessibleName("Map icon size")
        self.icon_label.setBuddy(self.icon_slider)
        self.icon_slider.valueChanged.connect(self._icon_scale_changed)
        overlay_layout.addWidget(self.icon_slider, settings_row + 1, 1, 1, 2)
        self.icon_value = QLabel(self.overlay_bar)
        self.icon_value.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.icon_value.setAccessibleDescription("Current map icon size")
        self._show_icon_value()
        overlay_layout.addWidget(self.icon_value, settings_row + 1, 3)
        for column in range(overlay_columns):
            overlay_layout.setColumnStretch(column, 1)
        layout.addWidget(self.overlay_bar)

        self.heading = QLabel(document.title, self)
        self.heading.setContentsMargins(10, 6, 10, 6)
        self.heading.setAccessibleDescription("Map location")
        layout.addWidget(self.heading)
        # Marker details are available as map tooltips; the map gets the width.
        layout.addWidget(self.map_view, 1)
        self.credit_button = QPushButton(self)
        self.credit_button.setFlat(True)
        self.credit_button.setAccessibleName("Open map source")
        self.credit_button.clicked.connect(self._open_source)
        layout.addWidget(self.credit_button)

        if compact:
            self.toolbar.hide()
            self.overlay_bar.hide()
            self.credit_button.hide()
            self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.set_theme(theme)
        initial_view = (
            settings.map_view_state(self._state_key) if settings is not None else {}
        )
        self._restore_view_state(initial_view)
        if compact and "zoom" not in initial_view:
            self.map_view.set_zoom(MINIMAP_ZOOM)  # a minimap is for the area around the player
            self.zoom_label.setText(f"{MINIMAP_ZOOM}×")
        if compact and not initial_view:
            for kind in ("collectibles", "npcs"):
                self.map_view.set_overlay_visible(kind, True)
        if settings is not None:
            restore_named_window_geometry(
                self,
                settings,
                self._geometry_key,
                fallback_keys=(self._state_key,),
            )

    def set_theme(self, preference: str) -> str:
        return apply_qt_theme(self, preference)

    def update_map(
        self,
        position: MapPosition,
        overlays: tuple[MapOverlay, ...] = (),
    ) -> None:
        self._pending_position = position
        self._pending_overlays = overlays
        if self.isVisible():
            self._apply_pending_map()

    def update_document(self, document: MapDocument) -> bool:
        previous_keys = tuple(layer.key for layer in self.document.layers)
        incoming_keys = tuple(layer.key for layer in document.layers)
        if (
            document.title != self.document.title
            or not set(previous_keys).issubset(incoming_keys)
            or document.overlay_kinds != self.document.overlay_kinds
        ):
            return False
        self.document = document
        self.map_view.update_document(document, render=self.isVisible())
        if incoming_keys != previous_keys:
            with QSignalBlocker(self.layer_combo):
                self.layer_combo.clear()
                for layer in document.layers:
                    self.layer_combo.addItem(layer.title, layer.key)
                self.layer_combo.setCurrentIndex(self.layer_combo.findData(self.map_view.layer_key))
        else:
            for index, layer in enumerate(document.layers):
                if self.layer_combo.itemText(index) != layer.title:
                    self.layer_combo.setItemText(index, layer.title)
        return True

    def show_map(self) -> None:
        self.show()
        self.raise_()
        ensure_frame_on_screen(self)
        self._apply_pending_map()

    def toggle(self) -> None:
        if self.isVisible():
            self.hide_map()
        else:
            self.show_map()

    def hide_map(self) -> None:
        self._save_state()
        self.hide()

    def shutdown(self) -> None:
        self._shutting_down = True
        self._save_state()
        self.close()

    def view_state(self) -> dict[str, object]:
        return {
            "layer": self.map_view.layer_key,
            "overlays": self.map_view.overlay_visibility,
            "hide_completed": self.map_view.hide_completed,
            "opacity": round(clamp_opacity(self.windowOpacity()), 2),
            "zoom": self.map_view.zoom,
            "follow": self.map_view.follows_player,
        }

    def closeEvent(self, event: QCloseEvent) -> None:
        self._save_state()
        if self._shutting_down:
            event.accept()
            super().closeEvent(event)
            return
        self.hide()
        event.ignore()

    def _restore_view_state(self, state: dict[str, object]) -> None:
        layer = state.get("layer")
        if isinstance(layer, str) and layer in self.map_view.layers:
            self.map_view.set_layer(layer, render=False)
            self._sync_layer_combo(layer)
        overlays = state.get("overlays")
        if isinstance(overlays, dict):
            for kind, visible in overlays.items():
                checkbox = self.overlay_checks.get(kind)
                if checkbox is None or not isinstance(visible, bool):
                    continue
                with QSignalBlocker(checkbox):
                    checkbox.setChecked(visible)
                self.map_view.set_overlay_visible(kind, visible)
        hide_completed = state.get("hide_completed")
        if isinstance(hide_completed, bool):
            with QSignalBlocker(self.hide_completed):
                self.hide_completed.setChecked(hide_completed)
            self.map_view.set_hide_completed(hide_completed)
        follow = state.get("follow")
        if isinstance(follow, bool):
            with QSignalBlocker(self.follow_check):
                self.follow_check.setChecked(follow)
            self.map_view.set_follow_player(follow)
        zoom = state.get("zoom")
        if isinstance(zoom, int) and not isinstance(zoom, bool) and zoom in self.map_view.ZOOM_LEVELS:
            self.map_view.set_zoom(zoom)
            self.zoom_label.setText(f"{zoom}×")
        opacity = state.get("opacity")
        if isinstance(opacity, (int, float)) and not isinstance(opacity, bool):
            value = clamp_opacity(float(opacity))
            with QSignalBlocker(self.opacity_slider):
                self.opacity_slider.setValue(round(value * 100))
            self.setWindowOpacity(value)

    def _apply_pending_map(self) -> None:
        if self._pending_position is None:
            return
        try:
            self.map_view.update_map(self._pending_position, self._pending_overlays)
        except (OSError, ValueError) as error:
            self.heading.setText(f"Map unavailable · {error}")
            LOGGER.warning("Qt map unavailable: %s", error)
            return
        layer = self.map_view.current_layer
        note = " · indoors · last outside" if self.map_view.indoor_map_id is not None else ""
        self.heading.setText(
            f"{layer.title} · ({self._pending_position.x},{self._pending_position.y}){note}"
            if self.map_view.position is not None else layer.title
        )
        self.credit_button.setText(layer.credit)
        self.credit_button.setVisible(bool(layer.credit) and not self.compact)
        self._sync_layer_combo(layer.key)
        self._sync_image_views()

    def _sync_image_views(self) -> None:
        primary = self.map_view.current_layer.image_title
        titles = (primary, *(variant.title for variant in self.map_view.current_layer.image_variants))
        with QSignalBlocker(self.view_combo):
            self.view_combo.clear()
            self.view_combo.addItems(titles)
            self.view_combo.setCurrentText(self.map_view.image_view if self.map_view.image_view in titles else primary)
        self.view_combo.setVisible(len(titles) > 1 and not self.compact)

    def _image_view_changed(self, title: str) -> None:
        try:
            self.map_view.set_image_view(title)
        except (OSError, ValueError) as error:
            self.heading.setText(f"Map unavailable · {error}")
        self._view_changed()

    def _sync_layer_combo(self, key: str) -> None:
        index = self.layer_combo.findData(key)
        with QSignalBlocker(self.layer_combo):
            self.layer_combo.setCurrentIndex(index)

    def _layer_changed(self, index: int) -> None:
        key = self.layer_combo.itemData(index)
        if not isinstance(key, str):
            return
        self.map_view.browse_layer(key)
        if self.isVisible() and self._pending_position is not None:
            self.map_view.update_map(self._pending_position, self._pending_overlays)
        self._view_changed()

    def _overlay_changed(self, kind: str, visible: bool) -> None:
        self.map_view.set_overlay_visible(kind, visible)
        self._view_changed()

    def _hide_completed_changed(self, hidden: bool) -> None:
        self.map_view.set_hide_completed(hidden)
        self._view_changed()

    def _opacity_changed(self, value: int) -> None:
        self.setWindowOpacity(clamp_opacity(value / 100))
        self._view_changed()

    @property
    def icon_scale(self) -> float:
        return self.map_view.icon_scale

    def set_icon_scale(self, scale: float) -> None:
        """Follow a size chosen in another window; it is neither saved nor announced again."""
        scale = clamp_icon_scale(scale)
        self.map_view.set_icon_scale(scale)
        with QSignalBlocker(self.icon_slider):
            self.icon_slider.setValue(round(scale * 100))
        self._show_icon_value()

    def _show_icon_value(self) -> None:
        self.icon_value.setText(f"{round(self.map_view.icon_scale * 100)}%")

    def _icon_scale_changed(self, value: int) -> None:
        scale = clamp_icon_scale(value / 100)
        self.map_view.set_icon_scale(scale)
        self._show_icon_value()
        if self._settings is not None:
            try:
                self._settings.save_map_icon_scale(scale)
            except (OSError, ValueError) as error:
                LOGGER.warning("Unable to save the map icon size: %s", error)
        self.icon_scale_changed.emit(scale)
        self._view_changed()

    def _change_zoom(self, steps: int) -> None:
        zoom = self.map_view.change_zoom(steps)
        self.zoom_label.setText(f"{zoom}×")
        self._view_changed()

    def _follow_changed(self, enabled: bool) -> None:
        self.map_view.set_follow_player(enabled)
        self._view_changed()

    def map_view_recenter(self) -> None:
        self.map_view.follow_player()
        self._apply_pending_map()
        self.map_view.recenter()

    def _open_source(self) -> None:
        source = self.map_view.current_layer.source_url
        if source:
            QDesktopServices.openUrl(QUrl(source))

    def _view_changed(self) -> None:
        self._save_state()
        if self._on_view_change is not None:
            self._on_view_change()

    def _save_state(self) -> None:
        if self._settings is None:
            return
        try:
            self._settings.save_map_view_state(self._state_key, self.view_state())
            save_named_window_geometry(self, self._settings, self._geometry_key)
        except (OSError, ValueError) as error:
            LOGGER.warning("Unable to save Qt %s state: %s", self._state_key, error)