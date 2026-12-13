"""Modern Studio Dark theme and reusable UI helpers for PhotoOrganizerAI.

All UI primitives are imported exclusively from ``core.ui_backend`` so the
module stays 100% compatible with Headless Mode (Android / CI / non-GUI tests).
"""

from __future__ import annotations

from typing import Any, Optional

from core.ui_backend import ctk

# ---------------------------------------------------------------------------
# Modern Studio Dark Color Palette
# ---------------------------------------------------------------------------

COLORS: dict[str, str] = {
    # Surfaces & Borders
    "bg": "#0D0F14",
    "bg_elevated": "#12151C",
    "card": "#181C25",
    "card_alt": "#1E2330",
    "border": "#2A303D",
    "border_subtle": "#222733",
    "border_focus": "#6366F1",
    # Primary Accent (Indigo)
    "primary": "#6366F1",
    "primary_hover": "#4F46E5",
    "primary_text": "#FFFFFF",
    # Typography
    "text": "#F3F4F6",
    "text_secondary": "#CBD5E1",
    "text_muted": "#94A3B8",
    "text_dim": "#64748B",
    # Category Semantics
    "best_picks": "#10B981",
    "best_picks_hover": "#059669",
    "review_sets": "#3B82F6",
    "duplicates": "#F59E0B",
    "blurry": "#EF4444",
    "blurry_hover": "#DC2626",
    # Neutral Controls
    "control_bg": "#1E2330",
    "control_hover": "#262C3C",
}

PALETTE: dict[str, str] = COLORS

CATEGORY_COLORS: dict[str, str] = {
    "best": COLORS["best_picks"],
    "best_picks": COLORS["best_picks"],
    "1_Best_Picks": COLORS["best_picks"],
    "review": COLORS["review_sets"],
    "review_sets": COLORS["review_sets"],
    "2_Review_Sets": COLORS["review_sets"],
    "duplicate": COLORS["duplicates"],
    "duplicates": COLORS["duplicates"],
    "3_Duplicates": COLORS["duplicates"],
    "blurry": COLORS["blurry"],
    "4_Blurry_or_ClosedEyes": COLORS["blurry"],
}

# Mapping: tone -> (fg_color, text_color, border_color)
BADGE_TONES: dict[str, tuple[str, str, str]] = {
    "best": ("#0D2820", "#10B981", "#165B45"),
    "best_picks": ("#0D2820", "#10B981", "#165B45"),
    "success": ("#0D2820", "#10B981", "#165B45"),
    "green": ("#0D2820", "#10B981", "#165B45"),
    "1_best_picks": ("#0D2820", "#10B981", "#165B45"),
    "review": ("#111F38", "#3B82F6", "#1E407A"),
    "review_sets": ("#111F38", "#3B82F6", "#1E407A"),
    "info": ("#111F38", "#3B82F6", "#1E407A"),
    "blue": ("#111F38", "#3B82F6", "#1E407A"),
    "2_review_sets": ("#111F38", "#3B82F6", "#1E407A"),
    "duplicate": ("#291F0D", "#F59E0B", "#664714"),
    "duplicates": ("#291F0D", "#F59E0B", "#664714"),
    "warning": ("#291F0D", "#F59E0B", "#664714"),
    "amber": ("#291F0D", "#F59E0B", "#664714"),
    "orange": ("#291F0D", "#F59E0B", "#664714"),
    "3_duplicates": ("#291F0D", "#F59E0B", "#664714"),
    "blurry": ("#2B1418", "#EF4444", "#6B222A"),
    "danger": ("#2B1418", "#EF4444", "#6B222A"),
    "error": ("#2B1418", "#EF4444", "#6B222A"),
    "red": ("#2B1418", "#EF4444", "#6B222A"),
    "4_blurry_or_closedeyes": ("#2B1418", "#EF4444", "#6B222A"),
    "primary": ("#1B1E3B", "#818CF8", "#4338CA"),
    "indigo": ("#1B1E3B", "#818CF8", "#4338CA"),
    "accent": ("#1B1E3B", "#818CF8", "#4338CA"),
    "neutral": ("#1E2330", "#CBD5E1", "#2A303D"),
    "default": ("#1E2330", "#CBD5E1", "#2A303D"),
    "muted": ("#141821", "#94A3B8", "#222733"),
}


def resolve_badge_tone(tone: str = "neutral") -> tuple[str, str, str]:
    """Return ``(fg_color, text_color, border_color)`` for a semantic badge tone."""
    key = (tone or "neutral").strip().lower()
    return BADGE_TONES.get(key, BADGE_TONES["neutral"])


def apply_studio_theme(root: Any = None) -> None:
    """Apply the Modern Studio Dark appearance and optionally style a root window."""
    ctk.set_appearance_mode("Dark")
    ctk.set_default_color_theme("blue")
    if root is not None and hasattr(root, "configure"):
        try:
            root.configure(fg_color=COLORS["bg"])
        except Exception:
            pass


def font(
    size: int = 13,
    bold: bool = False,
    family: Optional[str] = None,
) -> ctk.CTkFont:
    """Create a ``CTkFont`` configured for the Studio theme."""
    weight = "bold" if bold else "normal"
    if family:
        return ctk.CTkFont(family=family, size=size, weight=weight)
    return ctk.CTkFont(size=size, weight=weight)


def create_card(
    master: Any,
    corner_radius: int = 12,
    alt: bool = False,
    border: bool = True,
    **kwargs: Any,
) -> ctk.CTkFrame:
    """Create a Studio-styled card frame with optional alt surface and thin border."""
    fg_color = kwargs.pop("fg_color", COLORS["card_alt"] if alt else COLORS["card"])
    border_width = kwargs.pop("border_width", 1 if border else 0)
    border_color = kwargs.pop("border_color", COLORS["border"] if border else fg_color)
    return ctk.CTkFrame(
        master,
        corner_radius=corner_radius,
        fg_color=fg_color,
        border_width=border_width,
        border_color=border_color,
        **kwargs,
    )


class StudioBadge(ctk.CTkFrame):
    """Pill badge widget with subtle semantic fill, thin border, and crisp text."""

    def __init__(
        self,
        master: Any,
        text: str,
        tone: str = "neutral",
        **kwargs: Any,
    ) -> None:
        fg_default, text_default, border_default = resolve_badge_tone(tone)
        corner_radius = kwargs.pop("corner_radius", 999)
        fg_color = kwargs.pop("fg_color", fg_default)
        border_width = kwargs.pop("border_width", 1)
        border_color = kwargs.pop("border_color", border_default)
        text_color = kwargs.pop("text_color", text_default)
        badge_font = kwargs.pop("font", font(11, bold=True))
        padx = kwargs.pop("padx", 10)
        pady = kwargs.pop("pady", 2)
        width = kwargs.pop("width", 0)
        height = kwargs.pop("height", 0)

        super().__init__(
            master,
            width=width,
            height=height,
            corner_radius=corner_radius,
            fg_color=fg_color,
            border_width=border_width,
            border_color=border_color,
            **kwargs,
        )
        self._tone = tone
        self._label = ctk.CTkLabel(
            self,
            text=text,
            text_color=text_color,
            fg_color="transparent",
            font=badge_font,
            height=20,
        )
        self._label.pack(padx=padx, pady=pady)

    def configure(self, **kwargs: Any) -> None:
        """Update badge tone, text, or underlying frame properties."""
        if "tone" in kwargs:
            new_tone = kwargs.pop("tone")
            self._tone = new_tone
            fg_color, text_color, border_color = resolve_badge_tone(new_tone)
            kwargs.setdefault("fg_color", fg_color)
            kwargs.setdefault("border_color", border_color)
            kwargs.setdefault("text_color", text_color)

        label_kwargs: dict[str, Any] = {}
        for key in ("text", "text_color", "font", "textvariable"):
            if key in kwargs:
                label_kwargs[key] = kwargs.pop(key)

        if kwargs:
            super().configure(**kwargs)
        if label_kwargs:
            self._label.configure(**label_kwargs)

    config = configure

    def cget(self, attribute_name: str) -> Any:
        """Read badge text/label attributes or underlying frame attributes."""
        if attribute_name in ("text", "text_color", "font", "textvariable"):
            return self._label.cget(attribute_name)
        return super().cget(attribute_name)


def create_badge(
    master: Any,
    text: str,
    tone: str = "neutral",
    **kwargs: Any,
) -> StudioBadge:
    """Create a Modern Studio Dark pill badge for a category or status tone."""
    return StudioBadge(master, text=text, tone=tone, **kwargs)


def primary_button_style(**overrides: Any) -> dict[str, Any]:
    """Return keyword arguments for primary Indigo (#6366F1) CTkButton widgets."""
    style: dict[str, Any] = {
        "fg_color": COLORS["primary"],
        "hover_color": COLORS["primary_hover"],
        "text_color": COLORS["primary_text"],
        "corner_radius": 8,
        "font": font(13, bold=True),
    }
    style.update(overrides)
    return style


def secondary_button_style(**overrides: Any) -> dict[str, Any]:
    """Return keyword arguments for subtle Studio Dark secondary CTkButton widgets."""
    style: dict[str, Any] = {
        "fg_color": COLORS["control_bg"],
        "hover_color": COLORS["control_hover"],
        "text_color": COLORS["text"],
        "border_width": 1,
        "border_color": COLORS["border"],
        "corner_radius": 8,
        "font": font(13, bold=False),
    }
    style.update(overrides)
    return style


__all__ = [
    "BADGE_TONES",
    "CATEGORY_COLORS",
    "COLORS",
    "PALETTE",
    "StudioBadge",
    "apply_studio_theme",
    "create_badge",
    "create_card",
    "font",
    "primary_button_style",
    "resolve_badge_tone",
    "secondary_button_style",
]
