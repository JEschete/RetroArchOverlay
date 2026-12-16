"""Finger scrolling for every scrollable area in the app.

One application-wide event filter catches each scroll area as Qt polishes it and lets QScroller
drive it from touch gestures: drag to scroll, flick to keep it moving. Only touch input is
grabbed, so the mouse still selects text, clicks rows and drags windows as before. Item views
switch to per-pixel scrolling so a flick moves smoothly instead of jumping a row at a time.

The map (a QGraphicsView) is left alone: it has its own drag-to-pan and pinch handling.
"""

from __future__ import annotations

from PySide6.QtCore import QEvent, QObject
from PySide6.QtWidgets import QAbstractItemView, QAbstractScrollArea, QApplication, QGraphicsView, QScroller, QScrollerProperties

_ENABLED = "_rao_touch_scroll"


def enable_touch_scrolling(area: QAbstractScrollArea) -> None:
    if isinstance(area, QGraphicsView) or area.property(_ENABLED):
        return
    area.setProperty(_ENABLED, True)
    if isinstance(area, QAbstractItemView):
        area.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        area.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
    viewport = area.viewport()
    QScroller.grabGesture(viewport, QScroller.ScrollerGestureType.TouchGesture)
    scroller = QScroller.scroller(viewport)
    properties = scroller.scrollerProperties()
    off = QScrollerProperties.OvershootPolicy.OvershootAlwaysOff
    properties.setScrollMetric(QScrollerProperties.ScrollMetric.VerticalOvershootPolicy, off)
    properties.setScrollMetric(QScrollerProperties.ScrollMetric.HorizontalOvershootPolicy, off)
    # A short drag before scrolling starts, so a tap on a button or row is still a tap.
    properties.setScrollMetric(QScrollerProperties.ScrollMetric.DragStartDistance, 0.004)
    scroller.setScrollerProperties(properties)


class _TouchScrollFilter(QObject):
    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802 - Qt API
        if event.type() == QEvent.Type.Polish and isinstance(watched, QAbstractScrollArea):
            enable_touch_scrolling(watched)
        return False


def install_touch_scrolling(application: QApplication) -> None:
    """Idempotent: the filter is parented to the application and installed once."""
    if application.findChild(_TouchScrollFilter) is not None:
        return
    application.installEventFilter(_TouchScrollFilter(application))
