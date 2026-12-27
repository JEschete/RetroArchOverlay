from __future__ import annotations

from collections import OrderedDict
from pathlib import Path
from typing import Mapping

from PySide6.QtCore import QModelIndex, QRect, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPixmap
from PySide6.QtWidgets import (
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QWidget,
)

from ...core.models import PanelChip
from ..theme import (
    THEME_PALETTES,
    accessible_text_color,
    progress_bar_color,
    resolve_theme,
)
from .panel_model import PanelRowRole


class QtIconCache:
    def __init__(self, maximum_entries: int = 128) -> None:
        if maximum_entries <= 0:
            raise ValueError("Qt icon cache size must be positive")
        self.maximum_entries = maximum_entries
        self._entries: OrderedDict[
            tuple[str, int, int, int, int], QPixmap
        ] = OrderedDict()

    @property
    def size(self) -> int:
        return len(self._entries)

    def pixmap(
        self,
        path: str,
        size: QSize,
        device_pixel_ratio: float,
    ) -> QPixmap | None:
        try:
            modified = Path(path).stat().st_mtime_ns
        except OSError:
            return None
        ratio_key = max(1, round(device_pixel_ratio * 1000))
        key = (path, modified, size.width(), size.height(), ratio_key)
        cached = self._entries.pop(key, None)
        if cached is not None:
            self._entries[key] = cached
            return cached
        source = QPixmap(path)
        if source.isNull():
            return None
        physical_size = QSize(
            max(1, round(size.width() * device_pixel_ratio)),
            max(1, round(size.height() * device_pixel_ratio)),
        )
        rendered = source.scaled(
            physical_size,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.FastTransformation,
        )
        rendered.setDevicePixelRatio(device_pixel_ratio)
        self._entries[key] = rendered
        while len(self._entries) > self.maximum_entries:
            self._entries.popitem(last=False)
        return rendered


class PanelRowDelegate(QStyledItemDelegate):
    ICON_SIZE = 24
    HORIZONTAL_MARGIN = 6
    VERTICAL_MARGIN = 4
    INDICATOR_WIDTH = 16
    PROGRESS_HEIGHT = 4
    DETAIL_GAP = 2

    def __init__(
        self,
        theme: str = "light",
        *,
        icon_cache: QtIconCache | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._theme_name = ""
        self._colors: Mapping[str, str] = THEME_PALETTES["light"]
        self._icon_cache = icon_cache or QtIconCache()
        self.set_theme(theme)

    @property
    def theme_name(self) -> str:
        return self._theme_name

    @property
    def icon_cache(self) -> QtIconCache:
        return self._icon_cache

    def set_theme(self, preference: str) -> None:
        self._theme_name = resolve_theme(preference)
        self._colors = THEME_PALETTES[self._theme_name]

    def paint(
        self,
        painter: QPainter,
        option: QStyleOptionViewItem,
        index: QModelIndex,
    ) -> None:
        prepared = QStyleOptionViewItem(option)
        self.initStyleOption(prepared, index)
        prepared.text = ""
        style = prepared.widget.style() if prepared.widget is not None else None
        if style is not None:
            style.drawControl(
                QStyle.ControlElement.CE_ItemViewItem,
                prepared,
                painter,
                prepared.widget,
            )

        painter.save()
        selected = bool(prepared.state & QStyle.StateFlag.State_Selected)
        text_color = (
            prepared.palette.color(prepared.palette.ColorRole.HighlightedText).name()
            if selected
            else _emphasis_color(index, self._colors)
        )
        content = option.rect.adjusted(
            self.HORIZONTAL_MARGIN,
            self.VERTICAL_MARGIN,
            -self.HORIZONTAL_MARGIN,
            -self.VERTICAL_MARGIN,
        )
        progress = index.data(PanelRowRole.PROGRESS)
        if progress is not None:
            content.setBottom(content.bottom() - self.PROGRESS_HEIGHT - 3)
        meters = tuple(index.data(PanelRowRole.METERS) or ())
        meter_height = max(20, QFontMetrics(option.font).height() + 4)
        meter_lines = meter_layout(len(meters), option.rect.width() - self.HORIZONTAL_MARGIN * 2)
        content.setBottom(content.bottom() - len(meter_lines) * (meter_height + 3))
        chips = tuple(chip for chip in index.data(PanelRowRole.CHIPS) or () if isinstance(chip, PanelChip))
        chip_font = _chip_font(option.font)
        chip_metrics = QFontMetrics(chip_font)
        chip_height = chip_metrics.height() + 6
        chip_widths = [chip_metrics.horizontalAdvance(chip.text) + 12 for chip in chips]
        chip_lines = chip_layout(chip_widths, content.width())
        chip_block = len(chip_lines) * (chip_height + CHIP_GAP)
        detail = str(index.data(PanelRowRole.DETAIL) or "")
        block = QRect(content)
        if detail:
            content.setBottom(content.bottom() - self._detail_height(option, index, detail))
        content.setBottom(content.bottom() - chip_block)

        caught = index.data(PanelRowRole.CAUGHT)
        if caught is not None:
            indicator = QRect(
                content.left(),
                content.top(),
                self.INDICATOR_WIDTH,
                content.height(),
            )
            painter.setPen(
                QColor(
                    text_color
                    if selected
                    else self._colors["success"]
                    if caught
                    else self._colors["muted"]
                )
            )
            painter.drawText(
                indicator,
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                "✓" if caught else "○",
            )
            content.setLeft(indicator.right() + 2)

        icon_path = str(index.data(PanelRowRole.ICON_PATH) or "")
        if icon_path and option.widget is not None:
            icon_size = self._icon_size(index)
            icon = self._icon_cache.pixmap(
                icon_path,
                QSize(icon_size, icon_size),
                option.widget.devicePixelRatioF(),
            )
            if icon is not None:
                icon_rect = QRect(
                    content.left(),
                    content.top() + max(0, (content.height() - icon_size) // 2),
                    icon_size,
                    icon_size,
                )
                painter.drawPixmap(icon_rect, icon)
                content.setLeft(icon_rect.right() + 5)

        chip_rects = []
        if chip_lines:  # too many for the end of the text's line: lines of their own under it
            for line, members in enumerate(chip_lines):
                left = block.left()
                for chip_index in members:
                    chip_rects.append((chips[chip_index], QRect(
                        left, content.bottom() + 1 + CHIP_GAP + line * (chip_height + CHIP_GAP),
                        chip_widths[chip_index], chip_height)))
                    left += chip_widths[chip_index] + CHIP_GAP
        else:
            chip_right = content.right()
            for chip, width in zip(reversed(chips), reversed(chip_widths)):
                chip_rects.append((chip, QRect(chip_right - width + 1,
                                               content.top() + max(0, (content.height() - chip_height) // 2),
                                               width, chip_height)))
                chip_right -= width + CHIP_GAP - 1
            content.setRight(max(content.left(), chip_right))
        for chip, chip_rect in chip_rects:
            background = _normalized_color(chip.background, self._colors["muted"])
            requested_foreground = _normalized_color(
                chip.foreground,
                self._colors["header_foreground"],
            )
            foreground = accessible_text_color(background, requested_foreground)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(background))
            painter.drawRoundedRect(chip_rect, 3, 3)
            painter.setFont(chip_font)
            painter.setPen(QColor(foreground))
            painter.drawText(chip_rect, Qt.AlignmentFlag.AlignCenter, chip.text)

        text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        text_font = QFont(option.font)
        if _is_heading(text, str(index.data(PanelRowRole.EMPHASIS) or "")):
            text_font.setBold(True)
        painter.setFont(text_font)
        painter.setPen(QColor(text_color))
        painter.drawText(
            content,
            Qt.AlignmentFlag.AlignLeft
            | Qt.AlignmentFlag.AlignVCenter
            | Qt.TextFlag.TextWordWrap,
            text,
        )
        if detail:
            painter.setFont(QFont(option.font))
            painter.setPen(QColor(text_color if selected else self._colors["muted"]))
            painter.drawText(
                QRect(content.left(), content.bottom() + 1 + chip_block + self.DETAIL_GAP,
                      max(0, block.right() - content.left() + 1),
                      max(0, block.bottom() - content.bottom() - chip_block - self.DETAIL_GAP)),
                Qt.AlignmentFlag.AlignLeft
                | Qt.AlignmentFlag.AlignTop
                | Qt.TextFlag.TextWordWrap,
                detail,
            )
        content = block

        meter_top = content.bottom() + 4
        meter_width = max(0, option.rect.width() - self.HORIZONTAL_MARGIN * 2)
        placed = []
        for line, line_meters in enumerate(meter_lines):
            share = (meter_width - METER_GAP * (len(line_meters) - 1)) / len(line_meters)
            for column, meter_index in enumerate(line_meters):
                left = option.rect.left() + self.HORIZONTAL_MARGIN + round(column * (share + METER_GAP))
                placed.append((meters[meter_index], QRect(left, meter_top + line * (meter_height + 3),
                                                          max(0, round(share)), meter_height)))
        for meter, track in placed:
            fraction = 1.0 if meter.infinite else max(0.0, min(1.0, meter.value / meter.maximum)) if meter.maximum > 0 else 0.0
            painter.fillRect(track, QColor(self._colors["track"]))
            fill = QRect(track)
            fill.setWidth(round(track.width() * fraction))
            color = progress_bar_color(fraction, self._colors, meter.color)
            painter.fillRect(fill, QColor(_normalized_color(color, self._colors["accent"])))
            meter_font = QFont(option.font)
            painter.setFont(meter_font)
            label = f"{meter.label} Unlimited" if meter.infinite else f"{meter.label} {meter.value}/{meter.maximum}"
            painter.setPen(QColor(self._colors["foreground"]))
            painter.drawText(track.adjusted(3, 0, -3, 0), Qt.AlignmentFlag.AlignCenter, label)
            painter.setClipRect(fill)
            painter.setPen(QColor(accessible_text_color(color, self._colors["foreground"])))
            painter.drawText(track.adjusted(3, 0, -3, 0), Qt.AlignmentFlag.AlignCenter, label)
            painter.setClipping(False)

        if progress is not None:
            fraction = max(0.0, min(1.0, float(progress)))
            track = QRect(
                option.rect.left() + self.HORIZONTAL_MARGIN,
                option.rect.bottom() - self.VERTICAL_MARGIN - self.PROGRESS_HEIGHT + 1,
                max(0, option.rect.width() - self.HORIZONTAL_MARGIN * 2),
                self.PROGRESS_HEIGHT,
            )
            painter.fillRect(track, QColor(self._colors["track"]))
            fill = QRect(track)
            fill.setWidth(round(track.width() * fraction))
            requested_progress = progress_bar_color(
                fraction,
                self._colors,
                str(index.data(PanelRowRole.PROGRESS_COLOR) or ""),
            )
            painter.fillRect(
                fill,
                QColor(_normalized_color(requested_progress, self._colors["accent"])),
            )
        painter.restore()

    def _icon_size(self, index: QModelIndex) -> int:
        """Of the row's icon; 0 without one."""
        if not index.data(PanelRowRole.ICON_PATH):
            return 0
        return int(index.data(PanelRowRole.ICON_SIZE) or 0) or self.ICON_SIZE

    def _detail_height(
        self,
        option: QStyleOptionViewItem,
        index: QModelIndex,
        detail: str,
    ) -> int:
        # The detail block spans the full row under the title line, so chips
        # never narrow it.
        width = _detail_width(option, index, self.HORIZONTAL_MARGIN, self.INDICATOR_WIDTH, self._icon_size(index))
        bounds = QFontMetrics(option.font).boundingRect(
            QRect(0, 0, width, 10_000),
            Qt.TextFlag.TextWordWrap,
            detail,
        )
        return bounds.height() + self.DETAIL_GAP

    def sizeHint(
        self,
        option: QStyleOptionViewItem,
        index: QModelIndex,
    ) -> QSize:
        text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        font = QFont(option.font)
        if _is_heading(text, str(index.data(PanelRowRole.EMPHASIS) or "")):
            font.setBold(True)
        metrics = QFontMetrics(font)
        full_width = _row_width(option)
        width = max(120, full_width) - self.HORIZONTAL_MARGIN * 2
        if index.data(PanelRowRole.CAUGHT) is not None:
            width -= self.INDICATOR_WIDTH + 2
        if index.data(PanelRowRole.ICON_PATH):
            width -= self._icon_size(index) + 5
        detail = str(index.data(PanelRowRole.DETAIL) or "")
        detail_height = self._detail_height(option, index, detail) if detail else 0
        chips = tuple(chip for chip in index.data(PanelRowRole.CHIPS) or () if isinstance(chip, PanelChip))
        chip_metrics = QFontMetrics(_chip_font(option.font))
        chip_widths = [chip_metrics.horizontalAdvance(chip.text) + 12 for chip in chips]
        chip_lines = chip_layout(chip_widths, full_width - self.HORIZONTAL_MARGIN * 2)
        if not chip_lines:
            width -= sum(chip_width + CHIP_GAP for chip_width in chip_widths)
        text_rect = metrics.boundingRect(
            QRect(0, 0, max(40, width), 10_000),
            Qt.TextFlag.TextWordWrap,
            text,
        )
        height = max(metrics.height(), text_rect.height(), self._icon_size(index))
        meters = tuple(index.data(PanelRowRole.METERS) or ())
        bare = not text and not index.data(PanelRowRole.ICON_PATH) and index.data(PanelRowRole.CAUGHT) is None
        if bare and (chip_lines or meters and not chips):
            height = 0  # only bars or chips: no blank line above them
        height += len(chip_lines) * (chip_metrics.height() + 6 + CHIP_GAP) + detail_height
        if index.data(PanelRowRole.PROGRESS) is not None:
            height += self.PROGRESS_HEIGHT + 3
        lines = meter_layout(len(meters), full_width - self.HORIZONTAL_MARGIN * 2)
        height += len(lines) * (max(20, metrics.height() + 4) + 3)
        return QSize(max(120, option.rect.width()), height + self.VERTICAL_MARGIN * 2)


METER_MIN_WIDTH, METER_GAP, METER_MAX_COLUMNS = 140, 6, 3
CHIP_GAP = 4
CHIP_LINE_SHARE = 0.6  # chips wider than this part of the row leave no room for the text beside them


def _row_width(option: QStyleOptionViewItem) -> int:
    """The width a row is drawn at. Qt asks for a row's height without saying how wide it is."""
    width = option.rect.width()
    if width <= 0 and option.widget is not None:
        viewport = getattr(option.widget, "viewport", None)
        width = (viewport() if callable(viewport) else option.widget).width()
    return width


def _chip_font(font: QFont) -> QFont:
    chip_font = QFont(font)
    chip_font.setPointSizeF(max(7.0, chip_font.pointSizeF() - 2.0))
    chip_font.setBold(True)
    return chip_font


def chip_layout(widths: list[int], width: int) -> list[list[int]]:
    """Which chips share each line under the text, or [] when they fit at the end of the text's own line."""
    if sum(widths) + CHIP_GAP * (len(widths) - 1) <= width * CHIP_LINE_SHARE:
        return []
    lines: list[list[int]] = [[]]
    used = 0
    for index, chip in enumerate(widths):
        if lines[-1] and used + chip > width:
            lines.append([])
            used = 0
        lines[-1].append(index)
        used += chip + CHIP_GAP
    return lines


def meter_layout(count: int, width: int) -> list[list[int]]:
    """Which meters share each line. Up to two keep a line each, as they always have; with more,
    the first (a health bar, usually) keeps its own line and the rest sit side by side, as many
    across as fit METER_MIN_WIDTH wide (at most METER_MAX_COLUMNS)."""
    if count <= 2:
        return [[index] for index in range(count)]
    across = max(1, min(METER_MAX_COLUMNS, (width + METER_GAP) // (METER_MIN_WIDTH + METER_GAP)))
    rest = list(range(1, count))
    return [[0], *(rest[start:start + across] for start in range(0, len(rest), across))]


def _detail_width(option: QStyleOptionViewItem, index: QModelIndex, margin: int, indicator: int, icon: int) -> int:
    width = max(120, _row_width(option)) - margin * 2
    if index.data(PanelRowRole.CAUGHT) is not None:
        width -= indicator + 2
    if index.data(PanelRowRole.ICON_PATH):
        width -= icon + 5
    return max(40, width)


def _is_heading(text: str, emphasis: str) -> bool:
    return emphasis == "heading" or (
        not emphasis and text.isupper() and len(text) > 3
    )


def _emphasis_color(index: QModelIndex, colors: Mapping[str, str]) -> str:
    emphasis = str(index.data(PanelRowRole.EMPHASIS) or "")
    if _is_heading(str(index.data(Qt.ItemDataRole.DisplayRole) or ""), emphasis):
        return colors["accent"]
    return {
        "muted": colors["muted"],
        "success": colors["success"],
        "warning": colors["warning"],
        "danger": colors["danger"],
    }.get(emphasis, colors["foreground"])


def _normalized_color(value: str, fallback: str) -> str:
    color = QColor(value)
    return color.name() if color.isValid() else fallback