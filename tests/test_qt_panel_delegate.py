from pathlib import Path

from PIL import Image
from PySide6.QtCore import QPoint, QSize, Qt
from PySide6.QtGui import QAccessible, QColor
from PySide6.QtWidgets import QStyleOptionViewItem

from reference_documents import reference_rows
from retroarch_overlay.core.models import PanelChip, PanelMeter, PanelRow
from retroarch_overlay.presentation.qt import PanelRowListView, QtIconCache
from retroarch_overlay.presentation.qt.panel_delegate import chip_layout
from retroarch_overlay.presentation.theme import THEME_PALETTES


def _image_colors(view: PanelRowListView) -> set[str]:
    image = view.viewport().grab().toImage()
    return {
        image.pixelColor(x, y).name()
        for y in range(image.height())
        for x in range(image.width())
    }


def test_delegate_paints_semantic_progress_and_chip_colors(qtbot) -> None:
    view = PanelRowListView(reference_rows())
    view.resize(460, 520)
    view.set_theme("light")
    qtbot.addWidget(view)
    view.show()
    qtbot.waitUntil(view.isVisible)

    colors = _image_colors(view)

    assert view.row_delegate.theme_name == "light"
    assert "#123456" in colors
    assert "#334455" in colors
    assert "#ddeeff" in colors
    assert "#855700" in colors
    assert "#d8d4c8" in colors


def test_delegate_size_hint_accounts_for_wrapping_and_progress(qtbot) -> None:
    plain = PanelRow("Short")
    detailed = PanelRow(
        "A deliberately long row that wraps into multiple visual lines at a narrow width",
        progress=0.5,
    )
    view = PanelRowListView((plain, detailed))
    view.resize(180, 240)
    qtbot.addWidget(view)
    view.show()
    option = QStyleOptionViewItem()
    option.widget = view
    option.rect.setWidth(160)

    plain_size = view.row_delegate.sizeHint(option, view.row_model.index(0))
    detailed_size = view.row_delegate.sizeHint(option, view.row_model.index(1))

    assert detailed_size.height() > plain_size.height()


def test_icon_cache_is_bounded_and_preserves_device_ratio(tmp_path: Path, qapp) -> None:
    paths = []
    for index, color in enumerate(((255, 0, 0), (0, 255, 0), (0, 0, 255))):
        path = tmp_path / f"icon-{index}.png"
        Image.new("RGB", (16, 16), color).save(path)
        paths.append(path)
    cache = QtIconCache(maximum_entries=2)

    pixmaps = [
        cache.pixmap(str(path), QSize(24, 24), 1.5)
        for path in paths
    ]

    assert all(pixmap is not None for pixmap in pixmaps)
    assert cache.size == 2
    assert pixmaps[-1] is not None
    assert pixmaps[-1].devicePixelRatio() == 1.5
    assert pixmaps[-1].size() == QSize(36, 36)


def test_an_icon_can_be_large(qtbot, tmp_path: Path) -> None:
    path = tmp_path / "light.png"
    Image.new("RGB", (120, 120), "#00ff00").save(path)
    view = PanelRowListView((PanelRow("Now", icon=str(path)), PanelRow("Now", icon=str(path), icon_size=120)))
    qtbot.addWidget(view)
    view.resize(400, 300)
    view.show()
    small, large = (view.visualRect(view.model().index(row)) for row in (0, 1))
    assert small.height() < 60 and 120 <= large.height() < 150
    image = view.viewport().grab().toImage()
    ratio = image.devicePixelRatio()
    place = QPoint(large.left() + 100, large.center().y())
    assert image.pixelColor(place * ratio) == QColor("#00ff00")


def test_missing_icon_does_not_prevent_row_rendering(qtbot, tmp_path: Path) -> None:
    view = PanelRowListView((PanelRow("Still visible", icon=str(tmp_path / "missing.png")),))
    view.resize(240, 80)
    qtbot.addWidget(view)
    view.show()
    qtbot.waitUntil(view.isVisible)

    assert view.row_model.index(0).data(Qt.ItemDataRole.DisplayRole) == "Still visible"
    assert QColor(view.palette().windowText().color()).isValid()


def test_accessibility_exposes_semantic_list_item_name_and_description(qtbot) -> None:
    row = PanelRow(
        "Target",
        caught=False,
        tooltip="Found on Route 1",
        progress=0.375,
        chips=(PanelChip("WATER"),),
    )
    view = PanelRowListView((row,))
    qtbot.addWidget(view)
    view.show()
    interface = QAccessible.queryAccessibleInterface(view)

    assert interface is not None
    assert interface.role() == QAccessible.Role.List
    assert interface.text(QAccessible.Text.Name) == "Information rows"
    assert interface.childCount() == 1
    item = interface.child(0)
    assert item is not None
    assert item.role() == QAccessible.Role.ListItem
    assert item.text(QAccessible.Text.Name) == (
        "Target; not complete; progress 38 percent; tags WATER"
    )
    assert item.text(QAccessible.Text.Description) == "Found on Route 1"


def test_invalid_plugin_colors_fall_back_without_breaking_paint(qtbot) -> None:
    view = PanelRowListView(
        (
            PanelRow(
                "Invalid colors",
                progress=0.5,
                progress_color="not-a-color",
                chips=(PanelChip("BAD", "not-a-color", "also-not-a-color"),),
            ),
        )
    )
    view.resize(260, 80)
    qtbot.addWidget(view)
    view.show()

    assert not view.viewport().grab().isNull()


def test_detail_block_adds_height_and_paints_muted_under_the_title(qtbot) -> None:
    plain = PanelRow("Slime", emphasis="heading", chips=(PanelChip("1 XP"),))
    carded = PanelRow(
        "Slime",
        emphasis="heading",
        chips=(PanelChip("1 XP"),),
        detail="HP 8 · ATK 9 · DEF 4\nWeak: Blaze, Icebolt",
    )
    view = PanelRowListView((plain, carded))
    view.set_theme("light")
    view.resize(260, 240)
    qtbot.addWidget(view)
    view.show()
    option = QStyleOptionViewItem()
    option.widget = view
    option.font = view.font()
    option.rect.setWidth(240)

    plain_size = view.row_delegate.sizeHint(option, view.row_model.index(0))
    carded_size = view.row_delegate.sizeHint(option, view.row_model.index(1))
    line = view.fontMetrics().height()

    assert carded_size.height() >= plain_size.height() + 2 * line
    assert view.row_model.index(1).data(Qt.ItemDataRole.AccessibleTextRole).startswith(
        "Slime; HP 8 · ATK 9 · DEF 4, Weak: Blaze, Icebolt"
    )
    colors = _image_colors(view)
    assert QColor(THEME_PALETTES["light"]["muted"]).name() in colors


def _hint_without_width(qtbot, row: PanelRow, width: int = 340) -> int:
    """A row's height as Qt asks for it: with no width in the option."""
    view = PanelRowListView((row,))
    view.resize(width, 400)
    qtbot.addWidget(view)
    view.show()
    option = QStyleOptionViewItem()
    option.widget, option.font = view, view.font()
    return view.row_delegate.sizeHint(option, view.row_model.index(0)).height()


def test_height_counts_the_meter_lines_that_are_drawn(qtbot) -> None:
    def meters(count):
        return tuple(PanelMeter(str(n), 1, 2) for n in range(count))

    # Two and three meters take the same two lines, five take three; none of them a line each.
    text = PanelRow("Found")
    line = _hint_without_width(qtbot, PanelRow("Found", meters=meters(1))) - _hint_without_width(qtbot, text)
    base = _hint_without_width(qtbot, text)
    assert _hint_without_width(qtbot, PanelRow("Found", meters=meters(3))) == base + 2 * line
    assert _hint_without_width(qtbot, PanelRow("Found", meters=meters(5))) == base + 3 * line


def test_a_row_of_only_bars_has_no_blank_line(qtbot) -> None:
    meter = (PanelMeter("Life", 1, 2),)
    assert _hint_without_width(qtbot, PanelRow("", meters=meter)) < _hint_without_width(
        qtbot, PanelRow("Life", meters=meter))


def test_chips_that_do_not_fit_wrap_under_the_text(qtbot) -> None:
    assert chip_layout([50, 50], 300) == []  # beside the text, as before
    assert chip_layout([90, 90, 90, 90], 300) == [[0, 1, 2], [3]]
    assert chip_layout([400], 300) == [[0]]
    few = PanelRow("Items", chips=(PanelChip("Raft"),))
    many = PanelRow("Items", chips=tuple(PanelChip(f"Item number {n}") for n in range(8)))
    assert _hint_without_width(qtbot, many) > _hint_without_width(qtbot, few) * 2


def test_wrapped_chips_stay_inside_the_row(qtbot) -> None:
    colors = ("#aa0011", "#00aa11", "#1100aa", "#aa00aa", "#00aaaa")
    view = PanelRowListView((PanelRow("", chips=tuple(PanelChip(f"A longer name {n}", color)
                                                      for n, color in enumerate(colors))),))
    view.resize(260, 300)
    qtbot.addWidget(view)
    view.show()
    qtbot.waitUntil(lambda: view.height() > view.sizeHintForRow(0))
    assert set(colors) <= _image_colors(view)
