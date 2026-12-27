from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ...core.models import LayoutProfile
from ...core.presentation import PanelModule
from ..theme import THEME_CHOICES
from .theme import apply_qt_theme


MODULE_GROUPS = (
    ("urgent", "Pinned"),
    ("area", "Area"),
    ("party", "Party"),
    ("goals", "Goals"),
)
MODULE_KEY_ROLE = Qt.ItemDataRole.UserRole


class QtOverlaySettingsDialog(QDialog):
    def __init__(
        self,
        profile: LayoutProfile,
        theme: str,
        opacity: float,
        on_save: Callable[[LayoutProfile, str, float, frozenset[str]], None],
        parent: QWidget | None = None,
        *,
        modules: tuple[PanelModule, ...] = (),
        hidden_modules: frozenset[str] = frozenset(),
        game: str = "",
    ) -> None:
        super().__init__(parent)
        self._on_save = on_save
        self.setWindowTitle("Overlay Settings")
        self.setMinimumWidth(420)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)

        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.mode = _choice(
            (
                ("Auto", "auto"),
                ("Rail", "rail"),
                ("Dual strips", "dual-strips"),
                ("Overlay", "overlay"),
            ),
            profile.mode,
            "Overlay layout mode",
            self,
        )
        form.addRow("Mode", self.mode)
        self.side = _choice(
            (("Left", "left"), ("Right", "right")),
            profile.rail_side,
            "Rail side",
            self,
        )
        form.addRow("Side", self.side)
        self.density = _choice(
            (("Compact", "compact"), ("Normal", "normal")),
            profile.density,
            "Information density",
            self,
        )
        form.addRow("Density", self.density)
        self.scaling = _choice(
            (("Auto", "auto"), ("Integer", "integer"), ("Fit", "fit")),
            profile.game_scaling,
            "Game scaling",
            self,
        )
        form.addRow("Game scale", self.scaling)
        self.theme = _choice(
            tuple(
                (value.replace("-", " ").title(), value)
                for value in THEME_CHOICES
            ),
            theme,
            "Overlay theme",
            self,
        )
        form.addRow("Theme", self.theme)

        self.rail_width = QSpinBox(self)
        self.rail_width.setRange(280, 640)
        self.rail_width.setSingleStep(20)
        self.rail_width.setValue(profile.rail_width)
        self.rail_width.setSuffix(" px")
        self.rail_width.setAccessibleName("Rail width")
        form.addRow("Rail width", self.rail_width)

        self.opacity = QSpinBox(self)
        self.opacity.setRange(30, 100)
        self.opacity.setSingleStep(5)
        self.opacity.setValue(round(opacity * 100))
        self.opacity.setSuffix(" %")
        self.opacity.setAccessibleName("Overlay opacity")
        form.addRow("Opacity", self.opacity)

        self.manage_window = QCheckBox("Resize windowed RetroArch", self)
        self.manage_window.setChecked(profile.manage_retroarch_window)
        form.addRow("RetroArch", self.manage_window)

        self.companion_screen = QCheckBox(
            "Fill a free second screen (not for DS games)", self
        )
        self.companion_screen.setChecked(profile.companion_screen != "off")
        self.companion_screen.setAccessibleName("Use a second screen for the panel")
        form.addRow("Second screen", self.companion_screen)
        layout.addLayout(form)

        self.modules_label = QLabel(
            f"Modules shown for {game}" if game else "Modules",
            self,
        )
        layout.addWidget(self.modules_label)
        self.modules = QListWidget(self)
        self.modules.setAccessibleName("Visible modules")
        self.modules.setMinimumHeight(220)
        self._populate_modules(modules, hidden_modules)
        layout.addWidget(self.modules, 1)
        module_buttons = QHBoxLayout()
        self.show_all_modules = QPushButton("Show all", self)
        self.show_all_modules.clicked.connect(lambda: self._check_all_modules(True))
        module_buttons.addWidget(self.show_all_modules)
        self.hide_all_modules = QPushButton("Hide all", self)
        self.hide_all_modules.clicked.connect(lambda: self._check_all_modules(False))
        module_buttons.addWidget(self.hide_all_modules)
        module_buttons.addStretch(1)
        layout.addLayout(module_buttons)
        for widget in (
            self.modules_label,
            self.modules,
            self.show_all_modules,
            self.hide_all_modules,
        ):
            widget.setVisible(bool(modules))

        self.status_label = QLabel(self)
        self.status_label.setWordWrap(True)
        self.status_label.setAccessibleDescription("Overlay settings result")
        layout.addWidget(self.status_label)

        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save
            | QDialogButtonBox.StandardButton.Cancel,
            self,
        )
        self.buttons.accepted.connect(self.save)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        apply_qt_theme(self, theme)

    def values(self) -> tuple[LayoutProfile, str, float]:
        profile = LayoutProfile(
            mode=str(self.mode.currentData()),
            rail_side=str(self.side.currentData()),
            rail_width=self.rail_width.value(),
            density=str(self.density.currentData()),
            game_scaling=str(self.scaling.currentData()),
            manage_retroarch_window=self.manage_window.isChecked(),
            companion_screen="auto" if self.companion_screen.isChecked() else "off",
        )
        return profile, str(self.theme.currentData()), self.opacity.value() / 100

    def hidden_modules(self) -> frozenset[str]:
        return frozenset(
            str(item.data(MODULE_KEY_ROLE))
            for item in self._module_items()
            if item.checkState() != Qt.CheckState.Checked
        )

    def save(self) -> None:
        profile, theme, opacity = self.values()
        try:
            self._on_save(profile, theme, opacity, self.hidden_modules())
        except (OSError, ValueError) as error:
            self.status_label.setText(f"Unable to save overlay settings: {error}")
            return
        self.accept()

    def _populate_modules(
        self,
        modules: tuple[PanelModule, ...],
        hidden: frozenset[str],
    ) -> None:
        titles = dict(MODULE_GROUPS)
        order = {role: index for index, (role, _) in enumerate(MODULE_GROUPS)}
        current_group = None
        for module in sorted(
            modules,
            key=lambda module: (
                order.get(module.role, len(order)),
                module.title.casefold(),
                module.key,
            ),
        ):
            group = titles.get(module.role, "Other")
            if group != current_group:
                current_group = group
                heading = QListWidgetItem(group, self.modules)
                heading.setFlags(Qt.ItemFlag.NoItemFlags)
                font = QFont(heading.font())
                font.setBold(True)
                heading.setFont(font)
            item = QListWidgetItem(module.title, self.modules)
            item.setData(MODULE_KEY_ROLE, module.key)
            item.setToolTip(module.key)
            item.setFlags(
                Qt.ItemFlag.ItemIsEnabled
                | Qt.ItemFlag.ItemIsSelectable
                | Qt.ItemFlag.ItemIsUserCheckable
            )
            item.setCheckState(
                Qt.CheckState.Unchecked
                if module.key in hidden
                else Qt.CheckState.Checked
            )

    def _module_items(self) -> tuple[QListWidgetItem, ...]:
        return tuple(
            item
            for item in (self.modules.item(row) for row in range(self.modules.count()))
            if item is not None and item.data(MODULE_KEY_ROLE) is not None
        )

    def _check_all_modules(self, checked: bool) -> None:
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for item in self._module_items():
            item.setCheckState(state)


def _choice(
    values: tuple[tuple[str, str], ...],
    selected: str,
    accessible_name: str,
    parent: QWidget,
) -> QComboBox:
    combo = QComboBox(parent)
    combo.setAccessibleName(accessible_name)
    for label, value in values:
        combo.addItem(label, value)
    index = combo.findData(selected)
    combo.setCurrentIndex(max(0, index))
    return combo