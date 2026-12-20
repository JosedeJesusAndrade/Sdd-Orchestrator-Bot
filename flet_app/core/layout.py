"""Flet-free viewport helpers for the mobile-safe Flet layout (D10/R-UI-01..03).

The helpers read ``page.width`` / ``page.height`` and the optional ``page.media``
insets without importing Flet, so they stay unit-testable and tolerant of the
fake pages used across the suite (missing ``media``, plain dicts, partial
attributes, ``None`` values).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

COMPACT_MAX_WIDTH = 600
DRAWER_MAX_WIDTH = 360
H_PADDING_COMPACT = 16
H_PADDING_REGULAR = 24
MIN_TOUCH_TARGET = 48

#: Safe defaults used only when the page has not reported its size yet.
DEFAULT_VIEWPORT_WIDTH = 390.0
DEFAULT_VIEWPORT_HEIGHT = 844.0


@dataclass(frozen=True, slots=True)
class Viewport:
    """Resolved viewport metrics for the layout layer."""

    width: float
    height: float
    top_inset: float = 0.0
    bottom_inset: float = 0.0
    keyboard_inset: float = 0.0


def _as_float(value: object, default: float) -> float:
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return default
    return default


def _edge(padding: object, side: str) -> float:
    if padding is None:
        return 0.0
    if isinstance(padding, Mapping):
        return max(0.0, _as_float(padding.get(side), 0.0))
    return max(0.0, _as_float(getattr(padding, side, None), 0.0))


def _dimension(page: object, name: str, fallback: float) -> float:
    value = _as_float(getattr(page, name, None), fallback)
    return value if value > 0 else fallback


def viewport_from_page(page: object) -> Viewport:
    """Read the viewport from a real or fake ``page`` (safe defaults)."""
    width = _dimension(page, "width", DEFAULT_VIEWPORT_WIDTH)
    height = _dimension(page, "height", DEFAULT_VIEWPORT_HEIGHT)

    media = getattr(page, "media", None)
    padding = getattr(media, "padding", None) if media is not None else None
    view_padding = getattr(media, "view_padding", None) if media is not None else None
    view_insets = getattr(media, "view_insets", None) if media is not None else None

    top = _edge(view_padding, "top") or _edge(padding, "top")
    bottom = _edge(view_padding, "bottom") or _edge(padding, "bottom")
    keyboard = _edge(view_insets, "bottom")

    return Viewport(
        width=width,
        height=height,
        top_inset=top,
        bottom_inset=bottom,
        keyboard_inset=keyboard,
    )


def is_compact(viewport: Viewport) -> bool:
    """Phone-width layouts (<= 600dp) use the compact spacing/targets."""
    return viewport.width <= COMPACT_MAX_WIDTH


def horizontal_padding(viewport: Viewport) -> int:
    """Responsive lateral padding: 16dp on phones, 24dp on larger screens."""
    return H_PADDING_COMPACT if is_compact(viewport) else H_PADDING_REGULAR


def drawer_width(viewport: Viewport) -> float:
    """Drawer width: full width on compact phones, capped at 360dp otherwise."""
    if is_compact(viewport):
        return viewport.width
    return min(float(DRAWER_MAX_WIDTH), viewport.width)
