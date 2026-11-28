from dataclasses import dataclass, replace

from .models import PanelRow, PanelSection


@dataclass(frozen=True, slots=True)
class PanelModule:
    """A section the player can hide, identified by its stable section key."""

    key: str
    title: str
    role: str = "context"


def section_module(section: PanelSection) -> PanelModule:
    key = section.key.strip() or section.title
    title = section.title.split(" · ", 1)[0].strip() or key
    return PanelModule(key, title, section.role)


def without_hidden_modules(
    sections: tuple[PanelSection, ...], hidden: frozenset[str]
) -> tuple[PanelSection, ...]:
    if not hidden:
        return sections
    return tuple(
        section for section in sections if section_module(section).key not in hidden
    )


def filter_detail_rows(
    rows: tuple[PanelRow, ...], needle: str
) -> tuple[PanelRow, ...]:
    needle = needle.strip().casefold()
    if not needle:
        return rows
    return tuple(
        row for row in rows
        if needle in row.text.casefold() or needle in row.detail.casefold()
    )


def filter_caught_sections(
    sections: tuple[PanelSection, ...], hide_caught: bool
) -> tuple[PanelSection, ...]:
    if not hide_caught:
        return sections
    return tuple(
        replace(
            section,
            rows=tuple(row for row in section.rows if row.caught is not True),
            compact_rows=tuple(
                row for row in section.compact_rows if row.caught is not True
            ),
        )
        for section in sections
        if any(row.caught is not True for row in section.rows)
    )


def preview_section_rows(
    section: PanelSection, expanded: bool
) -> tuple[tuple[PanelRow, ...], int]:
    if expanded or section.preview_limit is None:
        return section.rows, 0
    visible = section.rows[: section.preview_limit]
    return visible, len(section.rows) - len(visible)


def compact_secondary_sections(
    sections: tuple[PanelSection, ...],
) -> tuple[PanelSection, ...]:
    projected = (
        replace(
            section,
            rows=section.compact_rows or section.rows[:1],
            preview_limit=None,
            actions=(),
        )
        for section in sections
        if section.role in {"urgent", "party", "goals"}
    )
    return tuple(
        sorted(projected, key=lambda section: (not section.alert, section.priority))
    )