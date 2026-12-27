from retroarch_overlay.app.layout import CompanionLayoutManager
from retroarch_overlay.core.layout import (
    choose_companion_screen,
    companion_columns,
    sections_for_role,
)
from retroarch_overlay.core.models import (
    GameDisplaySpec,
    LayoutProfile,
    PanelRow,
    PanelSection,
    ScreenRect,
    WindowGeometry,
)

TOP = ScreenRect(0, -864, 1536, -24)  # game monitor, taskbar excluded
BOTTOM = ScreenRect(0, 0, 1536, 816)  # 7" panel at 125%
PSP = GameDisplaySpec("psp", 480, 272, "fit")
DS = GameDisplaySpec("nds", 256, 384, "integer", 2)


class TwoScreenTarget:
    def __init__(self, *screens: ScreenRect) -> None:
        self.screens = screens
        self.geometries: list[ScreenRect] = []

    def available_work_area(self) -> ScreenRect:
        return self.screens[0]

    def screen_work_areas(self) -> tuple[ScreenRect, ...]:
        return self.screens

    def set_geometry(self, rect: ScreenRect) -> None:
        self.geometries.append(rect)


class Provider:
    def __init__(self, work_area: ScreenRect) -> None:
        self.geometry = WindowGeometry(
            7,
            ScreenRect(work_area.left, work_area.top, work_area.right, work_area.bottom),
            ScreenRect(work_area.left, work_area.top, work_area.right, work_area.bottom),
            work_area,
            96,
            True,
        )
        self.placements: list[tuple[int, ScreenRect]] = []

    def retroarch_geometry(self) -> WindowGeometry:
        return self.geometry

    def place_window(self, handle: int, rect: ScreenRect) -> bool:
        self.placements.append((handle, rect))
        return True


def _section(title: str, role: str, rows: int = 3) -> PanelSection:
    return PanelSection(
        title,
        tuple(PanelRow(f"{title} {index}") for index in range(rows)),
        role=role,
    )


def test_free_screen_is_the_one_the_game_does_not_use() -> None:
    assert choose_companion_screen(TOP, (TOP, BOTTOM)) == BOTTOM
    assert choose_companion_screen(BOTTOM, (TOP, BOTTOM)) == TOP
    assert choose_companion_screen(TOP, (TOP,)) is None


def test_panel_fills_the_second_screen_and_leaves_retroarch_alone() -> None:
    provider = Provider(TOP)
    target = TwoScreenTarget(TOP, BOTTOM)
    manager = CompanionLayoutManager(LayoutProfile(), provider)

    layout, changed = manager.apply(target, PSP)

    assert changed
    assert layout.mode == "companion-screen"
    assert layout.primary_panel == BOTTOM
    assert layout.game_region == TOP
    assert target.geometries == [BOTTOM]
    assert provider.placements == []


def test_ds_games_keep_the_single_screen_layout() -> None:
    manager = CompanionLayoutManager(LayoutProfile(), Provider(TOP))

    layout, _ = manager.apply(TwoScreenTarget(TOP, BOTTOM), DS)

    assert layout.mode != "companion-screen"


def test_second_screen_can_be_switched_off() -> None:
    manager = CompanionLayoutManager(
        LayoutProfile(companion_screen="off"), Provider(TOP)
    )

    layout, _ = manager.apply(TwoScreenTarget(TOP, BOTTOM), PSP)

    assert layout.mode != "companion-screen"
    assert manager.companion_area(TwoScreenTarget(TOP, BOTTOM), PSP) is None


def test_a_managed_retroarch_window_is_restored_when_a_screen_appears() -> None:
    provider = Provider(TOP)
    manager = CompanionLayoutManager(LayoutProfile(), provider)
    manager.apply(TwoScreenTarget(TOP), PSP)  # rail: RetroArch is resized
    assert len(provider.placements) == 1

    manager.apply(TwoScreenTarget(TOP, BOTTOM), PSP)

    assert provider.placements[-1] == (7, provider.geometry.window_rect)


def test_roles_get_their_own_columns_in_reading_order() -> None:
    sections = (
        _section("Quest", "urgent"),
        _section("Goals", "goals"),
        _section("Party", "party"),
        _section("Map", "area"),
        _section("Notes", "context"),
    )

    columns = companion_columns(sections, 1536, 360)

    assert [
        [section.title for section in sections_for_role(sections, role)]
        for role in columns
    ] == [["Quest", "Notes"], ["Party"], ["Map"], ["Goals"]]


def test_spare_columns_split_the_longest_group_without_losing_sections() -> None:
    sections = (
        _section("Quest", "urgent", 2),
        *(_section(f"Goal {index}", "goals", 12) for index in range(6)),
    )

    columns = companion_columns(sections, 1536, 360)
    shown = [sections_for_role(sections, role) for role in columns]

    assert len(columns) == 4
    assert [section.title for column in shown for section in column] == [
        section.title for section in sections
    ]
    assert all(column for column in shown)


def test_too_many_groups_merge_into_the_columns_available() -> None:
    sections = (
        _section("Quest", "urgent"),
        _section("Party", "party"),
        _section("Map", "area"),
        _section("Goals", "goals"),
    )

    columns = companion_columns(sections, 760, 360)
    shown = [
        section.title
        for role in columns
        for section in sections_for_role(sections, role)
    ]

    assert len(columns) == 2
    assert sorted(shown) == sorted(section.title for section in sections)


def test_plain_panels_are_split_into_columns_too() -> None:
    sections = tuple(_section(f"Part {index}", "context", 6) for index in range(8))

    columns = companion_columns(sections, 1536, 360)
    shown = [
        section.title
        for role in columns
        for section in sections_for_role(sections, role)
    ]

    assert len(columns) == 4
    assert shown == [section.title for section in sections]


def test_one_column_width_keeps_the_rail() -> None:
    assert companion_columns((_section("Quest", "urgent"),), 360, 360) == ()


def test_page_sections_stay_off_the_game_page() -> None:
    from retroarch_overlay.core.layout import section_pages

    sections = (
        _section("Quest", "urgent"),
        _section("Hunter", "party"),
        _section("Cheats A", "cheats"),
        _section("Cheats B", "cheats"),
    )
    assert section_pages(sections) == ("game", "cheats")
    assert [s.title for s in sections_for_role(sections, "all")] == ["Quest", "Hunter"]
    assert [s.title for s in sections_for_role(sections, "page:cheats")] == ["Cheats A", "Cheats B"]
    assert all("cheats" not in role for role in companion_columns(sections, 1536))
    columns = companion_columns(sections, 1536, page="cheats")
    assert [[s.title for s in sections_for_role(sections, role)] for role in columns] == [["Cheats A"], ["Cheats B"]]


def test_pages_come_in_a_fixed_order() -> None:
    from retroarch_overlay.core.layout import section_pages

    sections = (_section("Cheats", "cheats"), _section("Swords", "weapons"), _section("Quest", "urgent"))
    assert section_pages(sections) == ("game", "weapons", "cheats")
    assert [s.title for s in sections_for_role(sections, "all")] == ["Quest"]


def test_many_meters_share_lines() -> None:
    from retroarch_overlay.presentation.qt.panel_delegate import meter_layout

    assert meter_layout(2, 300) == [[0], [1]]  # one or two: a line each, as before
    assert meter_layout(6, 330) == [[0], [1, 2], [3, 4], [5]]  # two across in a 330 px column
    assert meter_layout(15, 600)[0] == [0] and len(meter_layout(15, 600)) == 6  # health, then 3 across
    assert meter_layout(4, 100) == [[0], [1], [2], [3]]  # too narrow to share
