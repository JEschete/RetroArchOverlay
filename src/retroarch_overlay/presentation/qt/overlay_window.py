from __future__ import annotations

import json
import logging
from dataclasses import replace
from pathlib import Path
from typing import Protocol

from PySide6.QtCore import QTimer, Qt, Slot
from PySide6.QtGui import (
    QColor,
    QCloseEvent,
    QKeyEvent,
    QKeySequence,
    QMoveEvent,
    QResizeEvent,
    QShortcut,
)
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ...app.controller import ControllerEvent, DiagnosticCode, OverlayDiagnostic
from ...app.notifications import AlertNotification, AlertTracker, urgent_summary
from ...core.layout import GAME_PAGE, SPECIALIZED_ROLES, companion_columns, section_pages
from ...core.map import record_map_path
from ...core.presentation import PanelModule, section_module, without_hidden_modules
from ...core.models import (
    LayoutProfile,
    MapDocument,
    MapOverlay,
    MapPosition,
    OverlaySnapshot,
    RetroArchStatus,
    ScreenRect,
)
from .controller_bridge import ControllerEventBridge, ControllerEventSource
from .layout import QtResponsiveLayoutManager
from .map_window import QtMapWindow
from .notifications import QtToastQueue
from .overlay_settings_dialog import QtOverlaySettingsDialog
from .panel_document_view import PanelDocumentView
from .secondary_window import QtSecondaryPanelWindow
from .theme import apply_qt_theme
from .window_drag import QtWindowDragHandle
from ..theme import THEME_PALETTES
from .window_state import (
    WindowPresentation,
    WindowStateSettings,
    apply_window_presentation,
    restore_window_geometry,
    save_window_rect,
    save_window_geometry,
)


ROLE_NAMES = ("all", "area", "party", "goals")
MANAGED_PRIMARY_MODES = frozenset(
    {"rail", "dual-strips", "pause-drawer", "companion-screen"}
)
COMPANION_MODE = "companion-screen"
MAP_RETIRE_GRACE_MS = 15_000
LOGGER = logging.getLogger(__name__)


class OverlaySettings(WindowStateSettings, Protocol):
    def theme(self) -> str: ...

    def overlay_opacity(self) -> float | None: ...

    def active_role(self, game: str) -> str | None: ...

    def save_active_role(self, game: str, role: str) -> None: ...

    def save_overlay_preferences(
        self,
        profile: LayoutProfile,
        theme: str,
        opacity: float,
        game: str = "",
        hidden_modules: frozenset[str] | None = None,
    ) -> None: ...

    def hidden_modules(self, game: str) -> frozenset[str]: ...

    def known_modules(self, game: str) -> tuple[PanelModule, ...]: ...

    def save_known_modules(self, game: str, modules: tuple[PanelModule, ...]) -> None: ...

    def layout_profile(self) -> LayoutProfile: ...

    def manual_layout(self) -> bool: ...

    def save_manual_layout(self, manual: bool) -> None: ...

    def map_view_state(self, key: str) -> dict[str, object]: ...

    def save_map_view_state(self, key: str, state: dict[str, object]) -> None: ...

    def map_icon_scale(self) -> float: ...

    def save_map_icon_scale(self, value: float) -> None: ...

    def hero_paths(self, title: str) -> dict[str, list[tuple[int, int]]]: ...

    def save_hero_paths(
        self,
        title: str,
        paths: dict[str, list[tuple[int, int]]],
        limit: int = 20_000,
    ) -> None: ...


class OverlayEventSource(ControllerEventSource, Protocol):
    @property
    def content_key(self) -> tuple[str, str, str] | None: ...

    @property
    def last_status(self) -> RetroArchStatus | None: ...


class QtOverlayWindow(QMainWindow):
    def __init__(
        self,
        controller: OverlayEventSource,
        *,
        bridge_interval_ms: int = 100,
        theme: str | None = None,
        opacity: float = 1.0,
        settings: OverlaySettings | None = None,
        presentation: WindowPresentation | None = None,
        layout_manager: QtResponsiveLayoutManager | None = None,
        animate_map_objectives: bool = True,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._controller = controller
        self._settings = settings
        self._current_game = ""
        self._active_roles: dict[str, str] = {}
        self._active_pages: dict[str, str] = {}
        self._closed = False
        self._collapsed = False
        self._applying_layout_geometry = True
        self._manual_layout_override = False
        self._last_snapshot: OverlaySnapshot | None = None
        self._source_snapshot: OverlaySnapshot | None = None
        self._last_content_scope = ""
        self._hidden_modules: dict[str, frozenset[str]] = {}
        self._known_modules: dict[str, dict[str, PanelModule]] = {}
        self._secondary_window: QtSecondaryPanelWindow | None = None
        # Extra columns beside document_view while the panel fills a second screen.
        self._extra_columns: list[PanelDocumentView] = []
        self._column_roles: tuple[str, ...] = ()
        self._map_document: MapDocument | None = None
        self._map_position: MapPosition | None = None
        self._map_overlays: tuple[MapOverlay, ...] = ()
        self._map_window: QtMapWindow | None = None
        self._minimap_window: QtMapWindow | None = None
        self._map_retire_timer = QTimer(self)
        self._map_retire_timer.setSingleShot(True)
        self._map_retire_timer.timeout.connect(self._destroy_map_windows)
        self._hero_paths: dict[str, list[tuple[int, int]]] = {}
        self._hero_paths_title = ""
        # Last image of each procedural layer: a new one restarts its trail.
        self._procedural_images: dict[str, Path] = {}
        self._animate_map_objectives = animate_map_objectives
        self._alert_tracker = AlertTracker()
        self._settings_dialog: QtOverlaySettingsDialog | None = None
        self.setWindowTitle("RetroArch Overlay")
        self.setMinimumSize(280, 180)
        self.resize(360, 640)
        stored_opacity = settings.overlay_opacity() if settings is not None else None
        resolved_opacity = stored_opacity if stored_opacity is not None else opacity
        presentation = replace(
            presentation or WindowPresentation(always_on_top=True),
            opacity=resolved_opacity,
        )
        apply_window_presentation(self, presentation)

        central = QWidget(self)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.setCentralWidget(central)

        self.header = QtWindowDragHandle(central)
        self.header.drag_started.connect(self._begin_manual_move)
        header_layout = QVBoxLayout(self.header)
        header_layout.setContentsMargins(12, 10, 12, 8)
        header_layout.setSpacing(2)
        self._header_layout = header_layout
        self._one_line_header = False
        title_layout = self._title_layout = QHBoxLayout()
        title_layout.setContentsMargins(0, 0, 0, 0)
        self.game_label = QLabel("RETROARCH OVERLAY", self.header)
        self.game_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.game_label.setAccessibleDescription("Active game")
        title_layout.addWidget(self.game_label, 1)
        self.settings_button = QPushButton("Settings", self.header)
        self.settings_button.setAccessibleName("Open overlay settings")
        self.settings_button.clicked.connect(self._show_overlay_settings)
        title_layout.addWidget(self.settings_button)
        self.location_label = QLabel("Waiting for RetroArch", self.header)
        self.location_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.location_label.setWordWrap(True)
        self.location_label.setAccessibleDescription("Current location or status")
        header_layout.addLayout(title_layout)
        header_layout.addWidget(self.location_label)
        self._central_layout = layout
        layout.addWidget(self.header)

        # Pages: the game's panels, and any page of its own a plugin offers (cheats).
        self.page_bar = QFrame(central)
        self.page_bar.setObjectName("pageBar")
        self._page_layout = QHBoxLayout(self.page_bar)
        self._page_layout.setContentsMargins(8, 4, 8, 0)
        self._page_layout.setSpacing(4)
        self.page_buttons: dict[str, QPushButton] = {}
        self.page_bar.hide()
        layout.addWidget(self.page_bar)

        self.controls = QFrame(central)
        controls_layout = self._controls_layout = QHBoxLayout(self.controls)
        controls_layout.setContentsMargins(8, 4, 8, 4)
        controls_layout.setSpacing(4)
        self.role_buttons: dict[str, QPushButton] = {}
        for role in ROLE_NAMES:
            button = QPushButton(role.upper(), self.controls)
            button.setCheckable(True)
            button.setAccessibleName(f"Show {role} sections")
            button.clicked.connect(
                lambda _checked=False, selected=role: self._select_role(selected)
            )
            controls_layout.addWidget(button)
            self.role_buttons[role] = button
        self.role_buttons["all"].setChecked(True)
        self.hide_caught = QCheckBox("Hide completed", self.controls)
        self.hide_caught.toggled.connect(self._set_hide_caught)
        controls_layout.addWidget(self.hide_caught)
        self.map_button = QPushButton("Map", self.controls)
        self.map_button.setAccessibleName("Open map")
        self.map_button.clicked.connect(self._show_map)
        self.map_button.hide()
        controls_layout.addWidget(self.map_button)
        self.minimap_button = QPushButton("Minimap", self.controls)
        self.minimap_button.setAccessibleName("Open minimap")
        self.minimap_button.clicked.connect(self._show_minimap)
        self.minimap_button.hide()
        controls_layout.addWidget(self.minimap_button)
        self.controls.hide()
        layout.addWidget(self.controls)

        self.status_label = QLabel("Not connected", central)
        self.status_label.setWordWrap(True)
        self.status_label.setAccessibleDescription("Connection status")
        self.status_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByKeyboard
            | Qt.TextInteractionFlag.TextSelectableByMouse
        )
        layout.addWidget(self.status_label)

        self.urgent_strip = QFrame(central)
        self.urgent_strip.setObjectName("urgentSummary")
        self.urgent_strip.setAutoFillBackground(True)
        urgent_layout = QVBoxLayout(self.urgent_strip)
        urgent_layout.setContentsMargins(12, 6, 12, 6)
        self.urgent_label = QLabel(self.urgent_strip)
        self.urgent_label.setObjectName("urgentSummaryLabel")
        self.urgent_label.setWordWrap(True)
        self.urgent_label.setAccessibleDescription("Urgent summary")
        urgent_layout.addWidget(self.urgent_label)
        self.urgent_strip.hide()
        layout.addWidget(self.urgent_strip)

        self.columns_host = QWidget(central)
        self._columns_layout = QHBoxLayout(self.columns_host)
        self._columns_layout.setContentsMargins(0, 0, 0, 0)
        self._columns_layout.setSpacing(4)
        self.document_view = self._new_document_view(self.columns_host)
        self.document_view.hide()
        self._columns_layout.addWidget(self.document_view, 1)
        layout.addWidget(self.columns_host, 1)

        self.toast_queue = QtToastQueue(self)

        self.bridge = ControllerEventBridge(
            controller,
            poll_interval_ms=bridge_interval_ms,
            parent=self,
        )
        self.bridge.event_ready.connect(self.render_event)
        resolved_theme = theme or (settings.theme() if settings is not None else "light")
        self._theme_preference = resolved_theme
        self._overlay_opacity = resolved_opacity
        self._theme_name = self.set_theme(resolved_theme)
        profile = (
            settings.layout_profile()
            if settings is not None
            else LayoutProfile(mode="overlay", manage_retroarch_window=False)
        )
        self._layout_manager = layout_manager or QtResponsiveLayoutManager(profile)
        self._layout_timer = QTimer(self)
        self._layout_timer.setInterval(500)
        self._layout_timer.timeout.connect(self._refresh_layout)
        self._map_shortcut = QShortcut(QKeySequence("Alt+M"), self)
        self._map_shortcut.activated.connect(self._show_map)
        self._minimap_shortcut = QShortcut(QKeySequence("Alt+N"), self)
        self._minimap_shortcut.activated.connect(self._show_minimap)
        if settings is not None:
            restore_window_geometry(self, settings)
            # A window the user placed by hand stays where they put it on the next launch.
            self._manual_layout_override = settings.manual_layout()
        self._unmanaged_geometry = _widget_rect(self)
        self._applying_layout_geometry = False

    def start(self) -> None:
        self.show()
        self.bridge.start()
        self._layout_timer.start()

    @property
    def theme_name(self) -> str:
        return self._theme_name

    def set_theme(self, preference: str) -> str:
        self._theme_preference = preference
        name = apply_qt_theme(self, preference)
        colors = THEME_PALETTES[name]
        alert_palette = self.urgent_strip.palette()
        alert_palette.setColor(
            alert_palette.ColorRole.Window,
            QColor(colors["alert_background"]),
        )
        alert_palette.setColor(
            alert_palette.ColorRole.WindowText,
            QColor(colors["alert_foreground"]),
        )
        self.urgent_strip.setPalette(alert_palette)
        self.urgent_label.setPalette(alert_palette)
        self.toast_queue.set_theme(name)
        self.document_view.set_theme(name)
        for view in getattr(self, "_extra_columns", ()):
            view.set_theme(name)
        if self._secondary_window is not None:
            self._secondary_window.set_theme(name)
        for window in (self._map_window, self._minimap_window):
            if window is not None:
                window.set_theme(name)
        self._theme_name = name
        return name

    @Slot(object)
    def render_event(self, event: ControllerEvent) -> None:
        if isinstance(event, OverlaySnapshot):
            self._render_snapshot(event)
            return
        if isinstance(event, OverlayDiagnostic):
            self._render_diagnostic(event)
            return
        self._render_diagnostic(
            OverlayDiagnostic(
                code=DiagnosticCode.INTERNAL_ERROR,
                title="Overlay error",
                message=f"Unsupported controller event: {type(event).__name__}",
            )
        )

    def closeEvent(self, event: QCloseEvent) -> None:
        if not self._closed:
            self._closed = True
            self._layout_timer.stop()
            self.bridge.stop()
            self.toast_queue.close()
            if self._settings_dialog is not None:
                self._settings_dialog.close()
                self._settings_dialog = None
            managed = (
                self._layout_manager.current is not None
                and self._layout_manager.current.mode in MANAGED_PRIMARY_MODES
            )
            self._layout_manager.close()
            self._save_hero_paths()
            self._destroy_map_windows()
            if self._secondary_window is not None:
                self._secondary_window.close()
                self._secondary_window = None
            if self._settings is not None:
                try:
                    if managed or self._collapsed:
                        save_window_rect(self._settings, self._unmanaged_geometry)
                    else:
                        save_window_geometry(self, self._settings)
                except (OSError, ValueError) as error:
                    LOGGER.warning("Unable to save Qt window geometry: %s", error)
        event.accept()
        super().closeEvent(event)

    def _render_snapshot(self, snapshot: OverlaySnapshot) -> None:
        content_scope = _content_scope(self._controller.content_key, snapshot.game)
        if snapshot == self._source_snapshot and content_scope == self._last_content_scope:
            return
        self._source_snapshot = snapshot
        self._learn_modules(snapshot)
        self._present_snapshot(snapshot, content_scope)

    def _present_snapshot(
        self,
        source: OverlaySnapshot,
        content_scope: str,
        *,
        notify: bool = True,
    ) -> None:
        hidden = self._hidden_modules_for(source.game)
        snapshot = (
            replace(source, sections=without_hidden_modules(source.sections, hidden))
            if hidden
            else source
        )
        if (
            self._current_game
            and self._current_game != snapshot.game
            and self.document_view.state.active_role in ROLE_NAMES
        ):
            self._active_roles[self._current_game] = self.document_view.state.active_role
        self._current_game = snapshot.game
        self._last_snapshot = snapshot
        self._last_content_scope = content_scope
        self._sync_map_tools(snapshot)
        self._set_urgent_summary(urgent_summary(snapshot))
        alerts = self._alert_tracker.observe(snapshot, content_scope)
        if notify:
            self.toast_queue.enqueue(alerts)
        self.document_view.set_snapshot(
            snapshot,
            content_scope=content_scope,
        )
        role = self._active_roles.get(snapshot.game)
        if role is None and self._settings is not None:
            role = self._settings.active_role(snapshot.game)
        if role not in ROLE_NAMES:
            role = "all"
        self._sync_page_buttons(snapshot)
        if not self._column_roles:
            self.document_view.set_active_role(self._rail_role(role))
        self._sync_role_buttons(role)
        specialized = any(
            section.role in {"area", "party", "goals", "urgent"}
            for section in snapshot.sections
        )
        map_available = self._map_document is not None and self._map_position is not None
        self.controls.setVisible(
            not self._collapsed
            and (specialized or snapshot.supports_caught_filter or map_available)
        )
        self.hide_caught.setVisible(snapshot.supports_caught_filter)
        self.map_button.setVisible(map_available)
        self.minimap_button.setVisible(map_available)
        self.game_label.setText(snapshot.game.upper())
        self.location_label.setText(snapshot.location)
        self.status_label.setText("Live · read-only")
        self.document_view.setVisible(not self._collapsed)
        self._refresh_layout()
        self._sync_columns()
        self._sync_role_button_visibility(snapshot, specialized)

    def _render_diagnostic(self, diagnostic: OverlayDiagnostic) -> None:
        self._last_snapshot = None
        self._source_snapshot = None
        self._last_content_scope = ""
        self._clear_map_tools()
        self._layout_manager.deactivate()
        self._hide_secondary_window()
        self._set_urgent_summary(None)
        self.toast_queue.clear()
        self.location_label.setText(diagnostic.title)
        self.status_label.setText(diagnostic.message)
        self.controls.hide()
        self.page_bar.hide()
        self.document_view.hide()
        self._sync_columns()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.modifiers() == Qt.KeyboardModifier.NoModifier:
            if event.key() == Qt.Key.Key_Escape:
                self._toggle_collapsed()
                event.accept()
                return
            if event.key() == Qt.Key.Key_PageUp:
                self._scroll_page(-1)
                event.accept()
                return
            if event.key() == Qt.Key.Key_PageDown:
                self._scroll_page(1)
                event.accept()
                return
        role_keys = {
            Qt.Key.Key_1: "all",
            Qt.Key.Key_2: "area",
            Qt.Key.Key_3: "party",
            Qt.Key.Key_4: "goals",
        }
        role = role_keys.get(event.key())
        if (
            role is not None
            and event.modifiers()
            in (Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.KeypadModifier)
            and not self._collapsed
            and self.role_buttons[role].isVisible()
        ):
            self._select_role(role)
            event.accept()
            return
        super().keyPressEvent(event)

    def _sync_header(self) -> None:
        """One line for the title, place, pages and map buttons while the panel fills a second screen."""
        current = self._layout_manager.current
        one_line = (self._last_snapshot is not None and not self._collapsed
                    and current is not None and current.mode == COMPANION_MODE)
        if one_line != self._one_line_header:
            self._one_line_header = one_line
            title, header, central = self._title_layout, self._header_layout, self._central_layout
            moved = (self.location_label, self.page_bar, self.controls)
            hidden = [widget.isHidden() for widget in moved]
            if one_line:
                title.setSpacing(12)
                title.setStretch(0, 0)
                for position, widget in enumerate(moved, start=1):
                    (header if widget is self.location_label else central).removeWidget(widget)
                    title.insertWidget(position, widget, 1 if widget is self.location_label else 0)
                header.setContentsMargins(12, 4, 12, 4)
                self._page_layout.setContentsMargins(0, 0, 0, 0)
                self._controls_layout.setContentsMargins(0, 0, 0, 0)
            else:
                title.setSpacing(-1)
                title.setStretch(0, 1)
                for widget in moved:
                    title.removeWidget(widget)
                header.addWidget(self.location_label)
                central.insertWidget(1, self.page_bar)
                central.insertWidget(2, self.controls)
                header.setContentsMargins(12, 10, 12, 8)
                self._page_layout.setContentsMargins(8, 4, 8, 0)
                self._controls_layout.setContentsMargins(8, 4, 8, 4)
            for widget, was_hidden in zip(moved, hidden):
                widget.setHidden(was_hidden)  # moving a widget hides it until Qt's next pass
        self.status_label.setVisible(not self._collapsed and not one_line)

    def _current_page(self) -> str:
        snapshot = self._last_snapshot
        page = self._active_pages.get(self._current_game, GAME_PAGE)
        if snapshot is None or page not in section_pages(snapshot.sections):
            return GAME_PAGE
        return page

    def _rail_role(self, role: str) -> str:
        """The single view's filter: the picked page's sections, or the game's role tab."""
        page = self._current_page()
        return role if page == GAME_PAGE else f"page:{page}"

    def _user_role(self) -> str:
        role = self._active_roles.get(self._current_game)
        if role is None and self._settings is not None and self._current_game:
            role = self._settings.active_role(self._current_game)
        return role if role in ROLE_NAMES else "all"

    def _sync_page_buttons(self, snapshot: OverlaySnapshot | None) -> None:
        pages = section_pages(snapshot.sections) if snapshot is not None else (GAME_PAGE,)
        if tuple(self.page_buttons) != pages:
            for button in self.page_buttons.values():
                self._page_layout.removeWidget(button)
                button.deleteLater()
            self.page_buttons = {}
            for page in pages:
                button = QPushButton(page.upper(), self.page_bar)
                button.setCheckable(True)
                button.setAccessibleName(f"Show the {page} page")
                button.clicked.connect(lambda _checked=False, chosen=page: self._select_page(chosen))
                self._page_layout.addWidget(button)
                self.page_buttons[page] = button
            self._page_layout.addStretch(1)
        current = self._current_page()
        for page, button in self.page_buttons.items():
            button.setChecked(page == current)
        self.page_bar.setVisible(len(pages) > 1 and not self._collapsed)

    def _select_page(self, page: str) -> None:
        if not self._current_game:
            return
        self._active_pages[self._current_game] = page
        snapshot = self._last_snapshot
        self._sync_page_buttons(snapshot)
        if self._column_roles:
            self._sync_columns()
        else:
            self.document_view.set_active_role(self._rail_role(self._user_role()))
        if snapshot is not None:
            self._sync_role_button_visibility(
                snapshot, any(section.role in SPECIALIZED_ROLES for section in snapshot.sections)
            )

    def _select_role(self, role: str) -> None:
        if role not in ROLE_NAMES:
            return
        self.document_view.set_active_role(self._rail_role(role))
        if self._current_game:
            self._active_roles[self._current_game] = role
            if self._settings is not None:
                try:
                    self._settings.save_active_role(self._current_game, role)
                except (OSError, ValueError) as error:
                    LOGGER.warning("Unable to save Qt active role: %s", error)
        self._sync_role_buttons(role)

    def _sync_role_buttons(self, role: str) -> None:
        for name, button in self.role_buttons.items():
            button.setChecked(name == role)

    def _set_hide_caught(self, hidden: bool) -> None:
        self.document_view.set_hide_caught(hidden)
        for view in self._extra_columns:
            view.set_hide_caught(hidden)

    def _new_document_view(self, parent: QWidget) -> PanelDocumentView:
        view = PanelDocumentView(parent)
        view.map_navigation_requested.connect(self._browse_map_layer)
        view.action_failed.connect(
            lambda message: self.statusBar().showMessage(message, 5000)
        )
        return view

    def _sync_columns(self) -> None:
        """Spread the sections over columns while the panel fills a second screen."""
        self._sync_header()
        snapshot = self._last_snapshot
        current = self._layout_manager.current
        roles: tuple[str, ...] = ()
        if (
            snapshot is not None
            and current is not None
            and current.mode == COMPANION_MODE
            and not self._collapsed
        ):
            roles = companion_columns(
                snapshot.sections,
                current.primary_panel.width,
                self._layout_manager.profile.rail_width,
                self._current_page(),
            )
        if not roles:
            self._remove_extra_columns(len(self._extra_columns))
            if self._column_roles:
                self._column_roles = ()
                self.document_view.set_active_role(self._rail_role(self._user_role()))
            return
        self._column_roles = roles
        self.document_view.set_active_role(roles[0])
        while len(self._extra_columns) < len(roles) - 1:
            view = self._new_document_view(self.columns_host)
            view.set_theme(self._theme_name)
            view.set_hide_caught(self.hide_caught.isChecked())
            self._columns_layout.addWidget(view, 1)
            self._extra_columns.append(view)
        self._remove_extra_columns(len(self._extra_columns) - (len(roles) - 1))
        for view, role in zip(self._extra_columns, roles[1:]):
            view.set_snapshot(snapshot, content_scope=self._last_content_scope)
            view.set_active_role(role)
            view.setVisible(self.document_view.isVisible())

    def _remove_extra_columns(self, count: int) -> None:
        for _ in range(max(0, count)):
            view = self._extra_columns.pop()
            self._columns_layout.removeWidget(view)
            view.hide()
            view.deleteLater()

    def _show_overlay_settings(self) -> None:
        if self._settings_dialog is not None and self._settings_dialog.isVisible():
            self._settings_dialog.raise_()
            self._settings_dialog.activateWindow()
            return
        game = self._current_game
        hidden = self._hidden_modules_for(game)
        modules = dict(self._known_modules.get(game, {}))
        for key in hidden - modules.keys():
            modules[key] = PanelModule(key, key)
        dialog = QtOverlaySettingsDialog(
            self._layout_manager.profile,
            self._theme_preference,
            self._overlay_opacity,
            lambda profile, theme, opacity, hidden_modules: self._save_overlay_settings(
                profile, theme, opacity, hidden_modules, game
            ),
            self,
            modules=tuple(modules.values()),
            hidden_modules=hidden,
            game=game,
        )
        self._settings_dialog = dialog
        dialog.destroyed.connect(
            lambda _object=None, candidate=dialog: self._forget_settings_dialog(
                candidate
            )
        )
        dialog.show()

    def _forget_settings_dialog(self, dialog: QtOverlaySettingsDialog) -> None:
        if self._settings_dialog is dialog:
            self._settings_dialog = None

    def _save_overlay_settings(
        self,
        profile: LayoutProfile,
        theme: str,
        opacity: float,
        hidden_modules: frozenset[str] = frozenset(),
        game: str = "",
    ) -> None:
        previous_hidden = self._hidden_modules_for(game)
        if self._settings is not None:
            self._settings.save_overlay_preferences(
                profile,
                theme,
                opacity,
                game,
                hidden_modules if game else None,
            )
        self._manual_layout_override = False  # saving settings hands the layout back to the chosen mode
        self._store_manual_layout(False)
        self._layout_manager.deactivate()
        self._layout_manager.profile = profile
        self._overlay_opacity = opacity
        self.setWindowOpacity(opacity)
        self.set_theme(theme)
        if game and hidden_modules != previous_hidden:
            self._hidden_modules[game] = hidden_modules
            source = self._source_snapshot
            if source is not None and source.game == game:
                self._present_snapshot(source, self._last_content_scope, notify=False)
        self._refresh_layout()

    def _hidden_modules_for(self, game: str) -> frozenset[str]:
        if not game:
            return frozenset()
        hidden = self._hidden_modules.get(game)
        if hidden is None:
            hidden = (
                self._settings.hidden_modules(game)
                if self._settings is not None
                else frozenset()
            )
            self._hidden_modules[game] = hidden
        return hidden

    def _learn_modules(self, snapshot: OverlaySnapshot) -> None:
        """Remember every section a game has shown so it can be hidden later."""
        game = snapshot.game
        if not game:
            return
        known = self._known_modules.get(game)
        if known is None:
            stored = (
                self._settings.known_modules(game)
                if self._settings is not None
                else ()
            )
            known = {module.key: module for module in stored}
            self._known_modules[game] = known
        added = False
        for section in snapshot.sections:
            module = section_module(section)
            if module.key not in known:
                known[module.key] = module
                added = True
        if added and self._settings is not None:
            try:
                self._settings.save_known_modules(game, tuple(known.values()))
            except (OSError, ValueError) as error:
                LOGGER.warning("Unable to save overlay modules: %s", error)

    def moveEvent(self, event: QMoveEvent) -> None:
        super().moveEvent(event)
        self._begin_manual_move()
        self._remember_unmanaged_geometry()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._begin_manual_move()
        self._remember_unmanaged_geometry()
        self.toast_queue.reposition()

    def _begin_manual_move(self) -> None:
        if self._applying_layout_geometry or not hasattr(self, "_layout_manager"):
            return
        current = self._layout_manager.current
        if current is None or current.mode not in MANAGED_PRIMARY_MODES:
            return
        if current.mode == COMPANION_MODE:
            # The panel owns its second screen; moving it is not a choice to keep.
            return
        self._layout_manager.deactivate()
        self._manual_layout_override = True
        self._store_manual_layout(True)
        self._hide_secondary_window()

    def _store_manual_layout(self, manual: bool) -> None:
        if self._settings is None:
            return
        try:
            self._settings.save_manual_layout(manual)
        except (OSError, ValueError) as error:
            LOGGER.warning("Unable to save the overlay layout choice: %s", error)

    def _toggle_collapsed(self) -> None:
        self._collapsed = not self._collapsed
        self._applying_layout_geometry = True
        try:
            if self._collapsed:
                self.controls.hide()
                self.page_bar.hide()
                self.status_label.hide()
                self.urgent_strip.hide()
                self.document_view.hide()
                self._hide_secondary_window()
                self._sync_columns()
                collapsed_height = self.header.sizeHint().height()
                self.setMinimumHeight(collapsed_height)
                self.setMaximumHeight(collapsed_height)
                self.resize(self.width(), collapsed_height)
                return
            self.setMaximumHeight(16_777_215)
            self.setMinimumHeight(180)
            self.setGeometry(
                self._unmanaged_geometry.left,
                self._unmanaged_geometry.top,
                self._unmanaged_geometry.width,
                self._unmanaged_geometry.height,
            )
            self.status_label.show()
            snapshot = self._last_snapshot
            if snapshot is not None:
                specialized = any(
                    section.role in {"area", "party", "goals", "urgent"}
                    for section in snapshot.sections
                )
                map_available = (
                    self._map_document is not None and self._map_position is not None
                )
                self.controls.setVisible(
                    specialized or snapshot.supports_caught_filter or map_available
                )
                self.document_view.show()
                self._sync_page_buttons(snapshot)
                self._set_urgent_summary(urgent_summary(snapshot))
        finally:
            self._applying_layout_geometry = False
        self._refresh_layout()

    def _scroll_page(self, direction: int) -> None:
        if self._collapsed:
            return
        scroll_bar = self.document_view.verticalScrollBar()
        scroll_bar.setValue(scroll_bar.value() + direction * scroll_bar.pageStep())

    def _set_urgent_summary(self, summary: AlertNotification | None) -> None:
        if summary is None:
            self.urgent_label.clear()
            self.urgent_strip.hide()
            return
        text = summary.title.upper()
        if summary.detail:
            text = f"{text} · {summary.detail}"
        self.urgent_label.setText(text)
        self.urgent_label.setAccessibleName(
            summary.title + (f": {summary.detail}" if summary.detail else "")
        )
        self.urgent_strip.setVisible(not self._collapsed)

    def _remember_unmanaged_geometry(self) -> None:
        if self._applying_layout_geometry:
            return
        current = self._layout_manager.current
        if current is None or current.mode not in MANAGED_PRIMARY_MODES:
            rect = _widget_rect(self)
            if self._collapsed:
                self._unmanaged_geometry = ScreenRect(
                    rect.left,
                    rect.top,
                    rect.left + self._unmanaged_geometry.width,
                    rect.top + self._unmanaged_geometry.height,
                )
                return
            if rect.width > 1 and rect.height > 1:
                self._unmanaged_geometry = rect

    def _refresh_layout(self) -> None:
        snapshot = self._last_snapshot
        if self._collapsed:
            self._hide_secondary_window()
            return
        if self._manual_layout_override and not self._companion_screen_free(snapshot):
            self._hide_secondary_window()
            current = self._layout_manager.current
            if current is not None and current.mode == COMPANION_MODE:
                # The second screen went away: hand back the hand-placed window.
                self._layout_manager.deactivate()
                self._sync_columns()
                self._restore_unmanaged_geometry()
            return
        if snapshot is None or snapshot.display_spec is None:
            if self._layout_manager.current is not None:
                self._layout_manager.deactivate()
            self._hide_secondary_window()
            if snapshot is not None:
                self._sync_role_button_visibility(
                    snapshot,
                    any(
                        section.role in {"area", "party", "goals", "urgent"}
                        for section in snapshot.sections
                    ),
                )
            return
        previous = self._layout_manager.current
        if previous is None or previous.mode not in MANAGED_PRIMARY_MODES:
            self._unmanaged_geometry = _widget_rect(self)
        status = self._controller.last_status
        self._applying_layout_geometry = True
        try:
            layout, changed = self._layout_manager.apply(
                self,
                snapshot.display_spec,
                paused=status is not None and status.state == "PAUSED",
            )
        finally:
            self._applying_layout_geometry = False
        if layout.mode not in MANAGED_PRIMARY_MODES:
            self._unmanaged_geometry = _widget_rect(self)
        if layout.secondary_panel is None:
            self._hide_secondary_window()
        else:
            if self._secondary_window is None:
                self._secondary_window = QtSecondaryPanelWindow(
                    self,
                    theme=self._theme_name,
                )
            self._secondary_window.update_snapshot(
                snapshot,
                _content_scope(self._controller.content_key, snapshot.game),
                layout.secondary_panel,
            )
        if changed or (layout.mode == COMPANION_MODE) != bool(self._column_roles):
            self._sync_columns()
        self._sync_role_button_visibility(
            snapshot,
            any(
                section.role in {"area", "party", "goals", "urgent"}
                for section in snapshot.sections
            ),
        )

    def _sync_role_button_visibility(
        self,
        snapshot: OverlaySnapshot,
        specialized: bool,
    ) -> None:
        dual_strips = (
            snapshot.display_spec is not None
            and self._layout_manager.current is not None
            and self._layout_manager.current.mode in {"dual-strips", COMPANION_MODE}
        )
        game_page = self._current_page() == GAME_PAGE
        for button in self.role_buttons.values():
            button.setVisible(specialized and not dual_strips and game_page)

    def _restore_unmanaged_geometry(self) -> None:
        rect = self._unmanaged_geometry
        self._applying_layout_geometry = True
        try:
            self.setGeometry(rect.left, rect.top, rect.width, rect.height)
        finally:
            self._applying_layout_geometry = False

    def _companion_screen_free(self, snapshot: OverlaySnapshot | None) -> bool:
        """True when a free second screen overrides a hand-placed window."""
        if snapshot is None or snapshot.display_spec is None:
            return False
        if self._layout_manager.profile.companion_screen == "off":
            return False
        try:
            return self._layout_manager.companion_area(self, snapshot.display_spec) is not None
        except (OSError, AttributeError):
            return False

    def _hide_secondary_window(self) -> None:
        if self._secondary_window is not None:
            self._secondary_window.hide()

    def _sync_map_tools(self, snapshot: OverlaySnapshot) -> None:
        position = snapshot.map_position
        document = snapshot.map_document
        if document is None:
            self._clear_map_tools()
            return
        self._map_retire_timer.stop()
        if document != self._map_document:
            if self._map_document is not None and document.title != self._map_document.title:
                self._save_hero_paths()
                self._hero_paths = {}
            windows = tuple(window for window in (self._map_window, self._minimap_window) if window is not None)
            if any(not window.update_document(document) for window in windows):
                self._destroy_map_windows()
        if document.title != self._hero_paths_title:
            self._save_hero_paths()
            self._hero_paths = (
                self._settings.hero_paths(document.title)
                if self._settings is not None
                else {}
            )
            self._hero_paths_title = document.title
            self._procedural_images = {}
        for layer in document.layers:
            if layer.procedural and self._procedural_images.get(layer.key) != layer.image_path:
                self._hero_paths.pop(layer.key, None)
                self._procedural_images[layer.key] = layer.image_path
        self._map_document = document
        self._map_position = position
        self._map_overlays = snapshot.map_overlays
        if position is not None:
            record_map_path(document, position, self._hero_paths)
        for window in (self._map_window, self._minimap_window):
            if window is not None:
                window.map_view.set_hero_paths(self._hero_paths)
                if position is not None:
                    window.update_map(position, self._map_overlays)

    def _clear_map_tools(self) -> None:
        self._map_document = None
        self._map_position = None
        self._map_overlays = ()
        self.map_button.hide()
        self.minimap_button.hide()
        # Area transitions and brief read failures arrive without map data.
        # Open map windows survive the gap and are retired only if it lasts.
        if (
            self._map_window is not None or self._minimap_window is not None
        ) and not self._map_retire_timer.isActive():
            self._map_retire_timer.start(MAP_RETIRE_GRACE_MS)

    def _show_map(self) -> None:
        if self._map_document is None or self._map_position is None:
            return
        if self._map_window is None:
            self._map_window = QtMapWindow(
                self,
                self._map_document,
                settings=self._settings,
                hero_paths=self._hero_paths,
                theme=self._theme_name,
                animate_objectives=self._animate_map_objectives,
            )
            self._map_window.icon_scale_changed.connect(self._share_icon_scale)
        self._map_window.update_map(self._map_position, self._map_overlays)
        self._map_window.toggle()

    def _browse_map_layer(self, key: str) -> None:
        if self._map_document is None or key not in {layer.key for layer in self._map_document.layers}:
            return
        if self._map_window is None:
            self._show_map()
        if self._map_window is None:
            return
        try:
            self._map_window.map_view.browse_layer(key)
            self._map_window.show_map()
        except (OSError, ValueError) as error:
            self._map_window.heading.setText(f"Map unavailable · {error}")

    def _show_minimap(self) -> None:
        if self._map_document is None or self._map_position is None:
            return
        if self._minimap_window is None:
            self._minimap_window = QtMapWindow(
                self,
                self._map_document,
                compact=True,
                settings=self._settings,
                hero_paths=self._hero_paths,
                theme=self._theme_name,
                animate_objectives=False,
            )
            self._minimap_window.icon_scale_changed.connect(self._share_icon_scale)
        self._minimap_window.update_map(self._map_position, self._map_overlays)
        self._minimap_window.toggle()

    def _share_icon_scale(self, scale: float) -> None:
        """One marker size for the map and the minimap, which has no controls of its own."""
        for window in (self._map_window, self._minimap_window):
            if window is not None and window.icon_scale != scale:
                window.set_icon_scale(scale)

    def _destroy_map_windows(self) -> None:
        self._map_retire_timer.stop()
        for window in (self._map_window, self._minimap_window):
            if window is not None:
                window.shutdown()
        self._map_window = None
        self._minimap_window = None

    def _save_hero_paths(self) -> None:
        if (
            self._settings is None
            or not self._hero_paths_title
            or not self._hero_paths
        ):
            return
        try:
            self._settings.save_hero_paths(
                self._hero_paths_title,
                {
                    key: points
                    for key, points in self._hero_paths.items()
                    if key not in self._procedural_images
                },
            )
        except (OSError, ValueError) as error:
            LOGGER.warning("Unable to save Qt hero paths: %s", error)


def _content_scope(
    content_key: tuple[str, str, str] | None,
    game: str,
) -> str:
    if content_key is None:
        return game
    return json.dumps(content_key, ensure_ascii=False, separators=(",", ":"))


def _widget_rect(window: QWidget) -> ScreenRect:
    rect = window.geometry()
    return ScreenRect(
        rect.left(),
        rect.top(),
        rect.left() + rect.width(),
        rect.top() + rect.height(),
    )