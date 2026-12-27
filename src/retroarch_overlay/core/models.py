from dataclasses import dataclass
from pathlib import Path
from typing import Callable


@dataclass(frozen=True, slots=True)
class RetroArchStatus:
    state: str
    core: str = ""
    content: str = ""
    content_crc32: str = ""


@dataclass(frozen=True, slots=True)
class PanelChip:
    """A small colored badge rendered after a row's text (type, status, verdict)."""

    text: str
    background: str = "#687064"
    foreground: str = "#ffffff"


@dataclass(frozen=True, slots=True)
class PanelMeter:
    label: str
    value: int
    maximum: int
    color: str = ""
    infinite: bool = False


@dataclass(frozen=True, slots=True)
class PanelRow:
    text: str
    caught: bool | None = None
    tooltip: str = ""
    # Optional structure. Hosts that predate these fields ignore them.
    emphasis: str = ""  # "", "heading", "muted", "success", "warning", "danger"
    progress: float | None = None  # 0.0-1.0 renders a bar under the text
    progress_color: str = ""  # "" picks a color from the progress value
    icon: str = ""  # absolute path to a small image rendered before the text
    chips: tuple[PanelChip, ...] = ()
    meters: tuple[PanelMeter, ...] = ()
    detail: str = ""  # secondary lines rendered muted under the text
    icon_size: int = 0  # the icon's height and width; 0 is the usual small size


@dataclass(frozen=True, slots=True)
class PanelColumn:
    key: str
    title: str
    rows: tuple[PanelRow, ...] = ()


@dataclass(frozen=True, slots=True)
class PanelAction:
    label: str
    title: str
    rows: tuple[PanelRow, ...]
    compact: bool = False
    key: str = ""
    map_layer_key: str = ""
    command: Callable[[], None] | None = None
    # Scrolls the section's markdown document to this heading anchor.
    document_anchor: str = ""
    # A switch's state: True lights the button up, False leaves it plain, None is not a switch.
    active: bool | None = None
    # A taller button, for a page meant to be tapped on a small touch screen.
    large: bool = False


@dataclass(frozen=True, slots=True)
class PanelNumberInput:
    label: str
    value: int
    minimum: int = 0
    maximum: int = 2_147_483_647
    step: int = 1
    key: str = ""
    enabled: bool = True
    command: Callable[[int], None] | None = None


@dataclass(frozen=True, slots=True)
class PanelSection:
    title: str
    rows: tuple[PanelRow, ...]
    preview_limit: int | None = None
    alert: bool = False
    actions: tuple[PanelAction, ...] = ()
    priority: int = 50
    role: str = "context"
    compact_rows: tuple[PanelRow, ...] = ()
    key: str = ""
    columns: tuple[PanelColumn, ...] = ()
    markdown: str = ""
    collapsible: bool = True
    inputs: tuple[PanelNumberInput, ...] = ()
    # Starts unfolded; the player can still fold it.
    opened: bool = False


@dataclass(frozen=True, slots=True)
class GameDisplaySpec:
    layout_key: str
    native_width: int
    native_height: int
    scaling: str = "fit"
    preferred_integer_scale: int | None = None


@dataclass(frozen=True, slots=True)
class ScreenRect:
    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self) -> int:
        return max(0, self.right - self.left)

    @property
    def height(self) -> int:
        return max(0, self.bottom - self.top)


@dataclass(frozen=True, slots=True)
class LayoutProfile:
    mode: str = "auto"
    rail_side: str = "right"
    rail_width: int = 360
    density: str = "compact"
    game_scaling: str = "auto"
    manage_retroarch_window: bool = True
    # "auto" moves the panel onto a free second monitor (except for DS games,
    # whose touch screen already plays the companion role); "off" never does.
    companion_screen: str = "auto"


@dataclass(frozen=True, slots=True)
class WindowGeometry:
    handle: int
    window_rect: ScreenRect
    client_rect: ScreenRect
    work_area: ScreenRect
    dpi: int = 96
    resizable: bool = False


@dataclass(frozen=True, slots=True)
class MapPosition:
    area: str
    map_id: int
    x: int
    y: int
    is_world: bool = False
    # Where the player looks, in degrees clockwise from the top of the map: an
    # arrow takes the place of the dot.
    heading: float | None = None
    # A small picture of the player to show in place of the dot.
    image_path: Path | None = None


@dataclass(frozen=True, slots=True)
class MapWaypoint:
    # Fractional tiles are fine on a non-wrapping layer; plugins use them to
    # fan several markers out around one location.
    x: float
    y: float
    title: str
    detail: str = ""
    kind: str = "point"
    completed: bool | None = False
    marker: str = ""
    # A sprite to draw in place of the marker glyph, for plugins that can decode
    # the real actor graphics out of the cartridge.
    image_path: Path | None = None
    # Map pixels that image is wide. It is then centred on the point, grows and
    # shrinks with the map, and stays at least min_width screen pixels wide. At 0
    # it is drawn as it is, standing on the point.
    image_width: float = 0
    min_width: int = 0


@dataclass(frozen=True, slots=True)
class MapRegion:
    x: int
    y: int
    width: int
    height: int
    title: str
    detail: str = ""
    kind: str = "region"
    color: str = "#f8c24e"  # filled at 25% opacity, unless given as "#AARRGGBB"
    label: str = ""
    compact_label: str = ""


@dataclass(frozen=True, slots=True)
class MapLayer:
    key: str
    title: str
    area: str
    image_path: Path
    source_url: str = ""
    credit: str = ""
    tile_width: int = 16
    tile_height: int = 16
    offset_x: int = 0
    offset_y: int = 0
    anchor_x: int = 0
    anchor_y: int = 0
    wrap_width: int = 256
    wrap_height: int = 256
    map_id: int | None = None
    image_loader: Callable[[], Path | bytes] | None = None  # a file, or the contents of one
    waypoints: tuple[MapWaypoint, ...] = ()
    regions: tuple[MapRegion, ...] = ()
    # True only for genuinely toroidal maps, where walking off one edge brings
    # you out of the other. Everything else clamps at its borders.
    wraps: bool = False
    image_variants: tuple[MapLayer, ...] = ()
    # Name of this layer's own image in the view selector when variants exist.
    image_title: str = "Cutaway"
    # Generated per visit (a random dungeon floor): the hero trail restarts
    # whenever image_path changes and is never saved between sessions.
    procedural: bool = False
    background_image: bool = False
    # Image pixels across a minimap at its usual zoom, for a map too large to
    # start from the whole of it. 0 zooms from the whole map.
    span: int = 0
    # The map turns so that the player always looks up, and shows span at any zoom.
    turns: bool = False


@dataclass(frozen=True, slots=True)
class MapDocument:
    title: str
    layers: tuple[MapLayer, ...]
    overlay_kinds: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class MapOverlay:
    layer_key: str
    waypoints: tuple[MapWaypoint, ...]


@dataclass(frozen=True, slots=True)
class OverlaySnapshot:
    game: str
    location: str
    sections: tuple[PanelSection, ...]
    map_position: MapPosition | None = None
    supports_caught_filter: bool = False
    map_document: MapDocument | None = None
    map_overlays: tuple[MapOverlay, ...] = ()
    display_spec: GameDisplaySpec | None = None