"""Shared semantic design system and small UI helpers for Quizzhare.

Every screen imports from here so colors, spacing, type, and buttons stay
consistent.  Three token sets exist: dark (app chrome), paper, and sepia
(reading surfaces).  Each set carries the same semantic keys, so a screen can
switch mode without any per-controller hex overrides.
"""
import flet as ft

# ── Semantic palettes ───────────────────────────────────────────────────────
# Every palette carries the same keys:
#   surfaces: bg_canvas, bg_surface, bg_elevated, bg_input,
#             border_subtle, border_strong
#   ink:      text_primary, text_secondary, text_muted
#   status:   primary_fg, success_fg, warn_fg, danger_fg
#             primary_bg, success_bg, warn_bg, danger_bg
# Text pairs target >= 4.5:1 contrast on each surface and soft fill.
_PALETTES = {
    "dark": {
        "bg_canvas": "#12141C",
        "bg_surface": "#1A1D28",
        "bg_elevated": "#222636",
        "bg_input": "#1E2230",
        "border_subtle": "#2E3347",
        "border_strong": "#3D4560",
        "text_primary": "#ECEEF5",
        "text_secondary": "#B4BACB",
        "text_muted": "#9AA1B8",
        "primary_fg": "#8FA8FF",
        "success_fg": "#5BDDB2",
        "warn_fg": "#FFCC66",
        "danger_fg": "#FF8C9A",
        "primary_bg": "#242C4D",
        "success_bg": "#173A33",
        "warn_bg": "#3C2F12",
        "danger_bg": "#412029",
        "dark": True,
        "note_bg": "#252A3A",
    },
    "paper": {
        "bg_canvas": "#F1EFE8",
        "bg_surface": "#FBFAF7",
        "bg_elevated": "#FFFFFF",
        "bg_input": "#FFFFFF",
        "border_subtle": "#E4E1D8",
        "border_strong": "#C9C4B4",
        "text_primary": "#1B1D26",
        "text_secondary": "#3F4557",
        "text_muted": "#5E6477",
        "primary_fg": "#2B46A8",
        "success_fg": "#136F50",
        "warn_fg": "#855800",
        "danger_fg": "#B4233C",
        "primary_bg": "#E4EAFB",
        "success_bg": "#DDF3E9",
        "warn_bg": "#FBEFD2",
        "danger_bg": "#FBE3E7",
        "dark": False,
        "note_bg": "#FFF4CC",
    },
    "sepia": {
        "bg_canvas": "#E9DDC2",
        "bg_surface": "#F4EAD5",
        "bg_elevated": "#FBF3E2",
        "bg_input": "#FBF3E2",
        "border_subtle": "#DECFA9",
        "border_strong": "#C2B084",
        "text_primary": "#3B2F1E",
        "text_secondary": "#54462F",
        "text_muted": "#6B5A3F",
        "primary_fg": "#2B46A8",
        "success_fg": "#136F50",
        "warn_fg": "#7A4E00",
        "danger_fg": "#A32638",
        "primary_bg": "#E3E1E8",
        "success_bg": "#DDE8D4",
        "warn_bg": "#F1DEB6",
        "danger_bg": "#F1D8CF",
        "dark": False,
        "note_bg": "#EFE1BE",
    },
}

TOKEN_KEYS = (
    "bg_canvas", "bg_surface", "bg_elevated", "bg_input",
    "border_subtle", "border_strong",
    "text_primary", "text_secondary", "text_muted",
    "primary_fg", "success_fg", "warn_fg", "danger_fg",
    "primary_bg", "success_bg", "warn_bg", "danger_bg",
)

# ── Legacy aliases (dark chrome) ────────────────────────────────────────────
# Kept for older call sites.  New code should use semantic keys or helpers.
BG = _PALETTES["dark"]["bg_canvas"]
PANEL = _PALETTES["dark"]["bg_surface"]
RAISED = _PALETTES["dark"]["bg_elevated"]
LINE = _PALETTES["dark"]["border_subtle"]
TEXT = _PALETTES["dark"]["text_primary"]
MUTED = _PALETTES["dark"]["text_muted"]
PRIMARY = "#6C8CFF"
PRIMARY_SOFT = _PALETTES["dark"]["primary_bg"]
SUCCESS = _PALETTES["dark"]["success_fg"]
SUCCESS_SOFT = _PALETTES["dark"]["success_bg"]
DANGER = _PALETTES["dark"]["danger_fg"]
DANGER_SOFT = _PALETTES["dark"]["danger_bg"]
WARN = _PALETTES["dark"]["warn_fg"]
WARN_SOFT = _PALETTES["dark"]["warn_bg"]

PAPER = _PALETTES["paper"]["bg_surface"]
PAPER_TEXT = _PALETTES["paper"]["text_primary"]
PAPER_MUTED = _PALETTES["paper"]["text_muted"]
SEPIA = _PALETTES["sepia"]["bg_surface"]
SEPIA_TEXT = _PALETTES["sepia"]["text_primary"]
SEPIA_MUTED = _PALETTES["sepia"]["text_muted"]
SEPIA_BORDER = _PALETTES["sepia"]["border_subtle"]
DARK_PAPER = _PALETTES["dark"]["bg_surface"]
DARK_PAPER_TEXT = _PALETTES["dark"]["text_primary"]
DARK_PAPER_MUTED = _PALETTES["dark"]["text_muted"]
DARK_PAPER_BORDER = _PALETTES["dark"]["border_subtle"]
HIGHLIGHT = "#FFE9A8"

# (light_bg, dark_bg, accent/swatch)
HIGHLIGHT_PALETTE = {
    "yellow": ("#FFE9A8", "#5C4710", "#F0B429"),
    "green": ("#C6F0D8", "#184735", "#38B886"),
    "pink": ("#FFD1DC", "#5A2134", "#E86A8C"),
    "blue": ("#CFE2FF", "#1F3B66", "#5E9CFF"),
}


def palette(theme_key: str = "dark") -> dict:
    """Return the semantic palette for 'dark', 'paper', or 'sepia'."""
    return dict(_PALETTES.get(theme_key, _PALETTES["dark"]))


def for_paper(paper_cfg: dict | None) -> dict:
    """Return semantic tokens for a reader/study paper config.

    Accepts None (dark chrome), a full PAPER_THEMES entry, or any legacy dict.
    Missing keys fall back to the matching dark/light palette.
    """
    if not paper_cfg:
        return palette("dark")
    merged = palette("dark")
    name = paper_cfg.get("key")
    if name in _PALETTES:
        merged = dict(_PALETTES[name])
    elif paper_cfg.get("dark"):
        merged = palette("dark")
    else:
        # Unknown light theme: start from paper, then overlay provided values.
        merged = palette("paper")
    for key in ("bg_canvas", "bg_surface", "bg_elevated", "bg_input",
                "border_subtle", "border_strong", "text_primary",
                "text_secondary", "text_muted", "primary_fg", "success_fg",
                "warn_fg", "danger_fg", "primary_bg", "success_bg",
                "warn_bg", "danger_bg", "note_bg", "dark"):
        if key in paper_cfg:
            merged[key] = paper_cfg[key]
    # Legacy keys map onto semantic ones.
    legacy = {
        "bg": "bg_surface", "text": "text_primary", "muted": "text_muted",
        "border": "border_subtle", "note_bg": "note_bg",
    }
    for old, new in legacy.items():
        if old in paper_cfg and new not in paper_cfg:
            merged[new] = paper_cfg[old]
    # Convenience aliases so older key names keep working for every mode.
    merged.setdefault("bg", merged["bg_surface"])
    merged.setdefault("text", merged["text_primary"])
    merged.setdefault("muted", merged["text_muted"])
    merged.setdefault("border", merged["border_subtle"])
    merged.setdefault("input_bg", merged["bg_input"])
    merged.setdefault("input_border", merged["border_subtle"])
    return merged


def _paper_entry(key: str, label: str, legacy: dict) -> dict:
    entry = palette(key)
    entry.update(legacy)
    entry["key"] = key
    entry["label"] = label
    entry["bg"] = entry["bg_surface"]
    entry["text"] = entry["text_primary"]
    entry["muted"] = entry["text_muted"]
    entry["border"] = entry["border_subtle"]
    entry["input_bg"] = entry["bg_input"]
    entry["input_border"] = entry["border_subtle"]
    entry["note_bg"] = entry.get("note_bg") or entry["bg_elevated"]
    return entry


PAPER_THEMES = {
    "paper": _paper_entry("paper", "Paper", {}),
    "sepia": _paper_entry("sepia", "Sepia", {}),
    "dark": _paper_entry("dark", "Dark", {}),
}

# ── Layout & type constants ─────────────────────────────────────────────────
CONTENT_MAX_WIDTH = 860

SPACE = {"xxs": 4, "xs": 8, "sm": 12, "md": 16, "lg": 24, "xl": 32}
SPACE_4 = 4
SPACE_8 = 8
SPACE_12 = 12
SPACE_16 = 16
SPACE_24 = 24
SPACE_32 = 32

RADIUS = {"sm": 8, "md": 12, "lg": 16, "xl": 18, "pill": 999}
RADIUS_SM = 8
RADIUS_MD = 12
RADIUS_LG = 16
RADIUS_PILL = 999

# Named type roles: (size, weight)
TYPE_ROLES = {
    "title": (24, ft.FontWeight.W_700),
    "section": (16, ft.FontWeight.W_700),
    "body": (15, ft.FontWeight.W_400),
    "meta": (12, ft.FontWeight.W_500),
    "badge": (11, ft.FontWeight.W_700),
}

# Each course gets its own accent so the grid is easy to scan.
COURSE_ACCENTS = [
    ("#6C8CFF", "#3A55C9"),
    ("#4FD1A5", "#1F8F6C"),
    ("#FF9F6B", "#C45A22"),
    ("#C88BFF", "#7F45C2"),
    ("#FF9F9C", "#C2335B"),
    ("#5CC8E8", "#2A86A8"),
]


def accent_for(course_id: int):
    return COURSE_ACCENTS[(course_id or 0) % len(COURSE_ACCENTS)]


def alpha(color: str, opacity: float) -> str:
    return ft.Colors.with_opacity(opacity, color)


def apply_theme(page: ft.Page):
    page.theme_mode = ft.ThemeMode.DARK
    page.bgcolor = BG
    page.theme = ft.Theme(color_scheme_seed=PRIMARY)
    page.dark_theme = ft.Theme(color_scheme_seed=PRIMARY)


# ── Type helpers ────────────────────────────────────────────────────────────
def type_style(role: str = "body") -> tuple[int, ft.FontWeight]:
    return TYPE_ROLES.get(role, TYPE_ROLES["body"])


def role_text(text: str, role: str = "body", color: str | None = None, **kwargs) -> ft.Text:
    size, weight = type_style(role)
    kwargs.setdefault("size", size)
    kwargs.setdefault("weight", weight)
    if color is not None:
        kwargs.setdefault("color", color)
    return ft.Text(text, **kwargs)


def title_text(text: str, **kwargs) -> ft.Text:
    return role_text(text, "title", color=TEXT, **kwargs)


def section_text(text: str, **kwargs) -> ft.Text:
    return role_text(text, "section", color=TEXT, **kwargs)


def body_text(text: str, **kwargs) -> ft.Text:
    return role_text(text, "body", color=TEXT, **kwargs)


def meta_text(text: str, **kwargs) -> ft.Text:
    return role_text(text, "meta", color=MUTED, **kwargs)


def badge_text(text: str, color: str | None = None, **kwargs) -> ft.Text:
    return role_text(text, "badge", color=color or MUTED, **kwargs)


# ── Buttons ─────────────────────────────────────────────────────────────────
def _shape(radius=RADIUS["md"]):
    return ft.RoundedRectangleBorder(radius=radius)


def primary_button(text, icon=None, on_click=None, **kwargs):
    paper_cfg = kwargs.pop("paper_cfg", None)
    pal = for_paper(paper_cfg)
    bg = pal["primary_fg"] if paper_cfg else PRIMARY
    fg = "#FFFFFF" if paper_cfg else "#0E1226"
    return ft.FilledButton(
        text,
        icon=icon,
        on_click=on_click,
        style=ft.ButtonStyle(
            bgcolor=bg,
            color=fg,
            shape=_shape(),
            padding=ft.Padding.symmetric(horizontal=18, vertical=14),
            text_style=ft.TextStyle(weight=ft.FontWeight.W_600),
        ),
        **kwargs,
    )


def secondary_button(text, icon=None, on_click=None, **kwargs):
    paper_cfg = kwargs.pop("paper_cfg", None)
    pal = for_paper(paper_cfg)
    return ft.OutlinedButton(
        text,
        icon=icon,
        on_click=on_click,
        style=ft.ButtonStyle(
            color=pal["text_primary"],
            side=ft.BorderSide(1, pal["border_strong"] if paper_cfg else LINE),
            shape=_shape(),
            padding=ft.Padding.symmetric(horizontal=16, vertical=14),
        ),
        **kwargs,
    )


def ghost_button(text, icon=None, on_click=None, **kwargs):
    paper_cfg = kwargs.pop("paper_cfg", None)
    pal = for_paper(paper_cfg)
    return ft.TextButton(
        text,
        icon=icon,
        on_click=on_click,
        style=ft.ButtonStyle(
            color=pal["text_muted"],
            shape=_shape(),
            padding=ft.Padding.symmetric(horizontal=14, vertical=12),
        ),
        **kwargs,
    )


def danger_button(text, icon=None, on_click=None, **kwargs):
    paper_cfg = kwargs.pop("paper_cfg", None)
    pal = for_paper(paper_cfg)
    return ft.FilledButton(
        text,
        icon=icon,
        on_click=on_click,
        style=ft.ButtonStyle(
            bgcolor=pal["danger_fg"] if paper_cfg else DANGER,
            color="#FFFFFF" if paper_cfg else "#2A0E14",
            shape=_shape(),
            padding=ft.Padding.symmetric(horizontal=18, vertical=14),
            text_style=ft.TextStyle(weight=ft.FontWeight.W_600),
        ),
        **kwargs,
    )


def tonal_button(text, icon=None, on_click=None, **kwargs):
    """Tonal action: distinct from primary and utility buttons."""
    paper_cfg = kwargs.pop("paper_cfg", None)
    pal = for_paper(paper_cfg)
    return ft.FilledButton(
        text,
        icon=icon,
        on_click=on_click,
        style=ft.ButtonStyle(
            bgcolor=pal["primary_bg"],
            color=pal["primary_fg"],
            shape=_shape(),
            padding=ft.Padding.symmetric(horizontal=16, vertical=14),
            text_style=ft.TextStyle(weight=ft.FontWeight.W_600),
        ),
        **kwargs,
    )


def icon_button(icon, tooltip=None, on_click=None, color=MUTED, **kwargs):
    paper_cfg = kwargs.pop("paper_cfg", None)
    pal = for_paper(paper_cfg)
    kwargs.setdefault("style", ft.ButtonStyle(shape=_shape()))
    return ft.IconButton(
        icon,
        tooltip=tooltip,
        on_click=on_click,
        icon_color=pal["text_secondary"] if paper_cfg and color == MUTED else color,
        **kwargs,
    )


# ── Inputs ──────────────────────────────────────────────────────────────────
def text_field(label, **kwargs):
    paper_cfg = kwargs.pop("paper_cfg", None)
    pal = for_paper(paper_cfg)
    kwargs.setdefault("border_radius", RADIUS["md"])
    kwargs.setdefault("bgcolor", pal["bg_input"])
    kwargs.setdefault("border_color", pal["border_subtle"])
    kwargs.setdefault("focused_border_color", pal["primary_fg"])
    kwargs.setdefault("color", pal["text_primary"])
    kwargs.setdefault("label_style", ft.TextStyle(color=pal["text_muted"]))
    kwargs.setdefault("hint_style", ft.TextStyle(color=pal["text_muted"]))
    kwargs.setdefault("text_style", ft.TextStyle(color=pal["text_primary"]))
    return ft.TextField(label=label, filled=True, **kwargs)


def dropdown(label, **kwargs):
    paper_cfg = kwargs.pop("paper_cfg", None)
    pal = for_paper(paper_cfg)
    kwargs.setdefault("border_radius", RADIUS["md"])
    kwargs.setdefault("bgcolor", pal["bg_input"])
    kwargs.setdefault("border_color", pal["border_subtle"])
    kwargs.setdefault("focused_border_color", pal["primary_fg"])
    kwargs.setdefault("color", pal["text_primary"])
    kwargs.setdefault("label_style", ft.TextStyle(color=pal["text_muted"]))
    kwargs.setdefault("text_style", ft.TextStyle(color=pal["text_primary"]))
    return ft.Dropdown(label=label, filled=True, **kwargs)


# ── Surfaces & text ─────────────────────────────────────────────────────────
def surface(content, padding=16, radius=RADIUS["lg"], bgcolor=None, border=True, **kwargs):
    pal = palette("dark")
    return ft.Container(
        content=content,
        padding=padding,
        bgcolor=bgcolor or pal["bg_surface"],
        border_radius=radius,
        border=ft.Border.all(1, pal["border_subtle"]) if border else None,
        **kwargs,
    )


def card_surface(content, paper_cfg=None, padding=16, radius=RADIUS["lg"],
                 border=True, **kwargs):
    """A reading/study card using semantic tokens for the active paper mode."""
    pal = for_paper(paper_cfg)
    kwargs.setdefault("bgcolor", pal["bg_surface"])
    kwargs.setdefault("border_radius", radius)
    if border:
        kwargs.setdefault("border", ft.Border.all(1, pal["border_subtle"]))
    return ft.Container(content=content, padding=padding, **kwargs)


def page_title(text, size=28):
    return ft.Text(text, size=size, weight=ft.FontWeight.W_700, color=TEXT)


def subtitle(text):
    return ft.Text(text, size=13, color=MUTED)


def pill(text, color=PRIMARY, bg=None, paper_cfg=None):
    pal = for_paper(paper_cfg)
    fg = color
    fill = bg or alpha(color, 0.16)
    return ft.Container(
        content=ft.Text(text, size=TYPE_ROLES["badge"][0], weight=ft.FontWeight.W_600, color=fg),
        padding=ft.Padding.symmetric(horizontal=10, vertical=3),
        border_radius=RADIUS["pill"],
        bgcolor=fill,
    )


_STATUS_TONES = ("primary", "success", "warn", "danger")


def status_pill(text: str, tone: str = "primary", paper_cfg=None,
                icon=None) -> ft.Container:
    """Soft-tinted status pill with a readable foreground for any theme."""
    pal = for_paper(paper_cfg)
    if tone == "muted":
        fg, bg = pal["text_muted"], pal["bg_elevated"]
    elif tone in _STATUS_TONES:
        fg, bg = pal[f"{tone}_fg"], pal[f"{tone}_bg"]
    else:
        fg = pal["primary_fg"]
        bg = pal["primary_bg"]
    controls: list[ft.Control] = []
    if icon is not None:
        controls.append(ft.Icon(icon, size=13, color=fg))
    controls.append(ft.Text(
        text,
        size=TYPE_ROLES["badge"][0],
        weight=ft.FontWeight.W_600,
        color=fg,
    ))
    return ft.Container(
        content=ft.Row(controls, spacing=4, tight=True,
                       vertical_alignment=ft.CrossAxisAlignment.CENTER),
        padding=ft.Padding.symmetric(horizontal=10, vertical=3),
        border_radius=RADIUS["pill"],
        bgcolor=bg,
    )


def empty_state(icon, title, hint, action=None, helper=None):
    controls = [
        ft.Container(
            content=ft.Icon(icon, size=34, color=PRIMARY),
            width=72,
            height=72,
            border_radius=36,
            bgcolor=PRIMARY_SOFT,
            alignment=ft.Alignment(0, 0),
        ),
        ft.Text(title, size=18, weight=ft.FontWeight.W_600, color=TEXT),
        ft.Text(hint, size=13, color=MUTED, text_align=ft.TextAlign.CENTER),
    ]
    if helper:
        controls.append(ft.Text(
            helper, size=12, color=MUTED, text_align=ft.TextAlign.CENTER, italic=True,
        ))
    if action is not None:
        controls.append(action)
    return ft.Container(
        content=ft.Column(
            controls,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            spacing=10,
        ),
        padding=ft.Padding.symmetric(vertical=48, horizontal=24),
        alignment=ft.Alignment(0, 0),
    )


def dialog_shell(title, content, actions, *, warning=False):
    title_control: ft.Control
    if warning:
        title_control = ft.Row([
            ft.Icon(ft.Icons.WARNING_AMBER_ROUNDED, size=20, color=WARN),
            ft.Text(title, weight=ft.FontWeight.W_700, color=TEXT, expand=True),
        ], spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER)
    else:
        title_control = ft.Text(title, weight=ft.FontWeight.W_700, color=TEXT)
    return ft.AlertDialog(
        modal=True,
        scrollable=True,
        bgcolor=PANEL,
        shape=ft.RoundedRectangleBorder(radius=RADIUS["xl"]),
        title=title_control,
        content=content,
        actions=actions,
        inset_padding=ft.Padding.symmetric(horizontal=24, vertical=16),
        actions_padding=ft.Padding.all(16),
    )


def modal_body(page, controls, *, width: int = 420, max_height: int = 480,
               spacing: int = 10, scroll: bool = True) -> ft.Container:
    """Standard scrollable modal body with a clamped, responsive height."""
    viewport_h = int((page.height or 720) * 0.72)
    height = max(200, min(max_height, viewport_h))
    return ft.Container(
        content=ft.Column(
            controls,
            spacing=spacing,
            scroll=ft.ScrollMode.AUTO if scroll else None,
            tight=True,
        ),
        width=dialog_content_width(page, width),
        height=height,
    )


def dialog_content_width(page, max_width: int = 420, min_width: int = 200) -> int:
    """Keep dialog content inside narrow (mobile) screens."""
    viewport = page.width or 1000
    return min(max_width, max(min_width, int(viewport - 96)))
