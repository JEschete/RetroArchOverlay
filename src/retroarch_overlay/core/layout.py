from dataclasses import dataclass

from .models import GameDisplaySpec, LayoutProfile, PanelSection, ScreenRect


@dataclass(frozen=True, slots=True)
class CompanionLayout:
    mode: str
    game_region: ScreenRect
    game_viewport: ScreenRect
    primary_panel: ScreenRect
    secondary_panel: ScreenRect | None = None


SPECIALIZED_ROLES = frozenset({"area", "party", "goals", "urgent"})
# Section roles that live on a page of their own: the panel shows them only when that page is
# picked (role "page:<name>"), and never mixes them into the game's views.
PAGE_ORDER = ("runs", "weapons", "cheats")  # the tabs after the game's own, in this order
PAGE_ROLES = frozenset(PAGE_ORDER)
GAME_PAGE = "game"


def section_pages(sections: tuple[PanelSection, ...]) -> tuple[str, ...]:
    """The pages a snapshot has: the game's first, then those its sections name, in PAGE_ORDER."""
    named = {section.role for section in sections}
    return (GAME_PAGE, *(page for page in PAGE_ORDER if page in named))
# Column groups of the companion screen, in reading order. "*" takes any role
# no other group names, so a section is never dropped.
COMPANION_GROUPS: tuple[tuple[str, ...], ...] = (
    ("urgent", "context", "*"),
    ("party",),
    ("area",),
    ("goals",),
)


def sections_for_role(
    sections: tuple[PanelSection, ...], role: str
) -> tuple[PanelSection, ...]:
    # "all" is the default rail view: every section in one scroll, which is
    # how the panel behaved before the tabs became a filter.
    if role.startswith("page:"):
        page = role.removeprefix("page:")
        return tuple(section for section in sections if section.role == page)
    if role.startswith("only:"):
        return _column_sections(sections, role)
    sections = tuple(section for section in sections if section.role not in PAGE_ROLES)
    if role == "all":
        return sections
    specialized = any(section.role in SPECIALIZED_ROLES for section in sections)
    if not specialized:
        return sections
    accepted = {
        "area": {"area", "context", "urgent"},
        "party": {"party", "urgent"},
        "goals": {"goals", "urgent"},
    }.get(role, {"area", "context", "urgent"})
    return tuple(section for section in sections if section.role in accepted)


def companion_columns(
    sections: tuple[PanelSection, ...],
    width: int,
    column_width: int = 360,
    page: str = GAME_PAGE,
) -> tuple[str, ...]:
    """Column filters for a panel `width` wide, or () when one column fits.

    Each filter is a role for `sections_for_role`: "only:<roles>" keeps those
    roles, and a "@k/n" suffix keeps the k-th of n parts of them, split by
    length so a long goals list can spread over the columns left free.
    """
    count = max(1, width // max(280, column_width))
    if page != GAME_PAGE:
        on_page = tuple(section for section in sections if section.role == page)
        if count < 2 or not on_page:
            return ()
        parts = min(count, len(on_page))
        name = f"only:{page}"
        return (name,) if parts == 1 else tuple(f"{name}@{k}/{parts}" for k in range(parts))
    sections = tuple(section for section in sections if section.role not in PAGE_ROLES)
    if count < 2 or not sections:
        return ()
    if any(section.role in SPECIALIZED_ROLES for section in sections):
        groups = [
            group
            for group in COMPANION_GROUPS
            if _group_sections(sections, group)
        ]
    else:
        groups = [("*",)]
    # More groups than columns: merge the lightest neighbours.
    while len(groups) > count:
        index = min(
            range(len(groups) - 1),
            key=lambda i: _weight(_group_sections(sections, groups[i]))
            + _weight(_group_sections(sections, groups[i + 1])),
        )
        groups[index : index + 2] = [groups[index] + groups[index + 1]]
    # Spare columns go to the groups with the most to read.
    parts = [1] * len(groups)
    for _ in range(count - len(groups)):
        index = max(
            range(len(groups)),
            key=lambda i: (
                _weight(_group_sections(sections, groups[i])) / parts[i]
                if len(_group_sections(sections, groups[i])) > parts[i]
                else 0
            ),
        )
        if len(_group_sections(sections, groups[index])) <= parts[index]:
            break
        parts[index] += 1
    columns = []
    for group, total in zip(groups, parts):
        name = "only:" + ",".join(group)
        if total == 1:
            columns.append(name)
        else:
            columns.extend(f"{name}@{part}/{total}" for part in range(total))
    return tuple(columns)


def _column_sections(
    sections: tuple[PanelSection, ...], role: str
) -> tuple[PanelSection, ...]:
    spec, _, part = role.removeprefix("only:").partition("@")
    chosen = _group_sections(sections, tuple(spec.split(",")))
    if not part:
        return chosen
    try:
        index, total = (int(value) for value in part.split("/"))
    except ValueError:
        return chosen
    return _balanced_part(chosen, index, total)


def _group_sections(
    sections: tuple[PanelSection, ...], group: tuple[str, ...]
) -> tuple[PanelSection, ...]:
    named = {"area", "party", "goals", *PAGE_ROLES}
    wanted = set(group)
    return tuple(
        section
        for section in sections
        if section.role in wanted or ("*" in wanted and section.role not in named)
    )


def _weight(sections: tuple[PanelSection, ...]) -> int:
    total = 0
    for section in sections:
        rows = len(section.rows)
        if section.preview_limit is not None:
            rows = min(rows, section.preview_limit + 1)
        total += 2 + rows
    return total


def _balanced_part(
    sections: tuple[PanelSection, ...], index: int, total: int
) -> tuple[PanelSection, ...]:
    """The index-th of `total` contiguous runs of roughly equal weight."""
    if total <= 1:
        return sections
    if not 0 <= index < total:
        return ()
    weights = [_weight((section,)) for section in sections]
    budget = sum(weights) / total
    runs: list[list[PanelSection]] = [[]]
    filled = 0.0
    for position, (section, weight) in enumerate(zip(sections, weights)):
        remaining_sections = len(sections) - position
        remaining_runs = total - len(runs)
        must_break = remaining_sections <= remaining_runs and runs[-1]
        wants_break = (
            runs[-1]
            and remaining_runs > 0
            and filled + weight / 2 > budget * len(runs)
        )
        if must_break or wants_break:
            runs.append([])
        runs[-1].append(section)
        filled += weight
    return tuple(runs[index]) if index < len(runs) else ()


def choose_companion_screen(
    game_area: ScreenRect, screens: tuple[ScreenRect, ...]
) -> ScreenRect | None:
    """The largest screen the game does not use, if there is one."""
    free = [
        screen
        for screen in screens
        if screen.width > 0
        and screen.height > 0
        and _intersection_area(screen, game_area) == 0
    ]
    if not free:
        return None
    return max(free, key=lambda screen: (screen.width * screen.height, -screen.top))


def compute_companion_screen_layout(
    game_area: ScreenRect,
    companion_area: ScreenRect,
    display: GameDisplaySpec,
    profile: LayoutProfile,
) -> CompanionLayout:
    return CompanionLayout(
        "companion-screen",
        game_area,
        _fit_viewport(game_area, display, profile.game_scaling),
        companion_area,
    )


def constrain_window_rect(
    rect: ScreenRect,
    work_areas: tuple[ScreenRect, ...],
    *,
    minimum_width: int = 280,
    minimum_height: int = 180,
) -> ScreenRect:
    if not work_areas:
        return rect
    area = max(
        work_areas,
        key=lambda candidate: (
            _intersection_area(rect, candidate),
            -_center_distance_squared(rect, candidate),
        ),
    )
    width = min(max(rect.width, minimum_width), area.width)
    height = min(max(rect.height, minimum_height), area.height)
    left = min(max(rect.left, area.left), area.right - width)
    top = min(max(rect.top, area.top), area.bottom - height)
    return ScreenRect(left, top, left + width, top + height)


def compute_companion_layout(
    work_area: ScreenRect,
    display: GameDisplaySpec,
    profile: LayoutProfile,
    *,
    paused: bool = False,
) -> CompanionLayout:
    mode = _resolved_mode(profile.mode, paused)
    if mode == "pause-drawer":
        drawer_width = max(320, round(work_area.width * 0.6))
        panel = ScreenRect(
            work_area.right - drawer_width,
            work_area.top,
            work_area.right,
            work_area.bottom,
        )
        return CompanionLayout(
            mode,
            work_area,
            _fit_viewport(work_area, display, profile.game_scaling),
            panel,
        )
    if mode == "dual-strips":
        viewport = _fit_viewport(work_area, display, profile.game_scaling)
        left = ScreenRect(work_area.left, work_area.top, viewport.left, work_area.bottom)
        right = ScreenRect(viewport.right, work_area.top, work_area.right, work_area.bottom)
        primary, secondary = (right, left) if profile.rail_side == "right" else (left, right)
        return CompanionLayout(mode, work_area, viewport, primary, secondary)
    if mode == "overlay":
        width = min(max(profile.rail_width, 280), work_area.width)
        panel = _side_rect(work_area, width, profile.rail_side)
        return CompanionLayout(
            mode,
            work_area,
            _fit_viewport(work_area, display, profile.game_scaling),
            panel,
        )

    rail_width = min(max(profile.rail_width, 280), max(work_area.width - 320, 280))
    panel = _side_rect(work_area, rail_width, profile.rail_side)
    if profile.rail_side == "left":
        game_region = ScreenRect(panel.right, work_area.top, work_area.right, work_area.bottom)
    else:
        game_region = ScreenRect(work_area.left, work_area.top, panel.left, work_area.bottom)
    viewport = _fit_viewport(game_region, display, profile.game_scaling)
    return CompanionLayout("rail", game_region, viewport, panel)


def _resolved_mode(mode: str, paused: bool) -> str:
    if paused and mode in {"auto", "pause-drawer"}:
        return "pause-drawer"
    if mode == "auto":
        return "rail"
    if mode not in {"rail", "dual-strips", "pause-drawer", "overlay"}:
        return "overlay"
    return mode


def _side_rect(area: ScreenRect, width: int, side: str) -> ScreenRect:
    if side == "left":
        return ScreenRect(area.left, area.top, area.left + width, area.bottom)
    return ScreenRect(area.right - width, area.top, area.right, area.bottom)

def _intersection_area(first: ScreenRect, second: ScreenRect) -> int:
    width = max(0, min(first.right, second.right) - max(first.left, second.left))
    height = max(0, min(first.bottom, second.bottom) - max(first.top, second.top))
    return width * height

def _center_distance_squared(first: ScreenRect, second: ScreenRect) -> int:
    horizontal = (first.left + first.right) - (second.left + second.right)
    vertical = (first.top + first.bottom) - (second.top + second.bottom)
    return horizontal * horizontal + vertical * vertical


def _fit_viewport(
    area: ScreenRect,
    display: GameDisplaySpec,
    profile_scaling: str,
) -> ScreenRect:
    if display.native_width <= 0 or display.native_height <= 0:
        return area
    scaling = display.scaling if profile_scaling == "auto" else profile_scaling
    if scaling == "integer":
        maximum = min(
            area.width // display.native_width,
            area.height // display.native_height,
        )
        scale = max(1, maximum)
        if display.preferred_integer_scale is not None:
            scale = min(scale, max(1, display.preferred_integer_scale))
        width = min(area.width, display.native_width * scale)
        height = min(area.height, display.native_height * scale)
    else:
        scale = min(
            area.width / display.native_width,
            area.height / display.native_height,
        )
        width = max(1, round(display.native_width * scale))
        height = max(1, round(display.native_height * scale))
    left = area.left + (area.width - width) // 2
    top = area.top + (area.height - height) // 2
    return ScreenRect(left, top, left + width, top + height)