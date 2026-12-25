"""Shared design tokens and small UI helpers for Quizzhare.

Every screen imports from here so colors, radii, and buttons stay consistent.
"""
import flet as ft

# ── Color tokens ────────────────────────────────────────────────────────────
BG = "#12141C"          # app canvas
PANEL = "#1A1D28"       # sidebar / raised surfaces
RAISED = "#222636"      # inputs, hovered cards
LINE = "#2E3347"        # borders and dividers
TEXT = "#ECEEF5"
MUTED = "#9097AD"
PRIMARY = "#6C8CFF"
PRIMARY_SOFT = "#242C4D"
SUCCESS = "#4FD1A5"
SUCCESS_SOFT = "#173A33"
DANGER = "#FF7A8A"
DANGER_SOFT = "#412029"
WARN = "#FFC857"

PAPER = "#FBFAF7"       # reading surface in the reviewer
PAPER_TEXT = "#1B1D26"
PAPER_MUTED = "#6A6F80"
HIGHLIGHT = "#FFE9A8"
SEPIA = "#F4EAD5"
SEPIA_TEXT = "#3B2F1E"
SEPIA_MUTED = "#7A6A52"
SEPIA_BORDER = "#DECFA9"

DARK_PAPER = "#1B1E29"
DARK_PAPER_TEXT = "#ECEEF5"
DARK_PAPER_MUTED = "#9097AD"
DARK_PAPER_BORDER = "#2E3347"

# (light_bg, dark_bg, accent/swatch)
HIGHLIGHT_PALETTE = {
    "yellow": ("#FFE9A8", "#5C4710", "#F0B429"),
    "green": ("#C6F0D8", "#184735", "#38B886"),
    "pink": ("#FFD1DC", "#5A2134", "#E86A8C"),
    "blue": ("#CFE2FF", "#1F3B66", "#5E9CFF"),
}

PAPER_THEMES = {
    "paper": {
        "label": "Paper",
        "bg": PAPER,
        "text": PAPER_TEXT,
        "muted": PAPER_MUTED,
        "border": "#E4E1D8",
        "dark": False,
        "note_bg": "#FFF4CC",
        "primary_fg": "#2B46A8",
        "success_fg": "#136F50",
        "danger_fg": "#B4233C",
        "warn_fg": "#8A5A00",
        "input_bg": "#FFFFFF",
        "input_border": "#D9D5C8",
    },
    "sepia": {
        "label": "Sepia",
        "bg": SEPIA,
        "text": SEPIA_TEXT,
        "muted": SEPIA_MUTED,
        "border": SEPIA_BORDER,
        "dark": False,
        "note_bg": "#EFE1BE",
        "primary_fg": "#2B46A8",
        "success_fg": "#136F50",
        "danger_fg": "#A32638",
        "warn_fg": "#7A4E00",
        "input_bg": "#FBF3E2",
        "input_border": "#DECFA9",
    },
    "dark": {
        "label": "Dark",
        "bg": DARK_PAPER,
        "text": DARK_PAPER_TEXT,
        "muted": DARK_PAPER_MUTED,
        "border": DARK_PAPER_BORDER,
        "dark": True,
        "note_bg": "#252A3A",
        "primary_fg": PRIMARY,
        "success_fg": SUCCESS,
        "danger_fg": DANGER,
        "warn_fg": WARN,
        "input_bg": RAISED,
        "input_border": LINE,
    },
}
# Each course gets its own accent so the grid is easy to scan.
COURSE_ACCENTS = [
    ("#6C8CFF", "#3A55C9"),
    ("#4FD1A5", "#1F8F6C"),
    ("#FF9F6B", "#C45A22"),
    ("#C88BFF", "#7F45C2"),
    ("#FF7A9C", "#C2335B"),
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


# ── Buttons ─────────────────────────────────────────────────────────────────
def _shape(radius=10):
    return ft.RoundedRectangleBorder(radius=radius)


def primary_button(text, icon=None, on_click=None, **kwargs):
    return ft.FilledButton(
        text,
        icon=icon,
        on_click=on_click,
        style=ft.ButtonStyle(
            bgcolor=PRIMARY,
            color="#0E1226",
            shape=_shape(),
            padding=ft.Padding.symmetric(horizontal=18, vertical=14),
            text_style=ft.TextStyle(weight=ft.FontWeight.W_600),
        ),
        **kwargs,
    )


def secondary_button(text, icon=None, on_click=None, **kwargs):
    return ft.OutlinedButton(
        text,
        icon=icon,
        on_click=on_click,
        style=ft.ButtonStyle(
            color=TEXT,
            side=ft.BorderSide(1, LINE),
            shape=_shape(),
            padding=ft.Padding.symmetric(horizontal=16, vertical=14),
        ),
        **kwargs,
    )


def ghost_button(text, icon=None, on_click=None, **kwargs):
    return ft.TextButton(
        text,
        icon=icon,
        on_click=on_click,
        style=ft.ButtonStyle(
            color=MUTED,
            shape=_shape(),
            padding=ft.Padding.symmetric(horizontal=14, vertical=12),
        ),
        **kwargs,
    )


def danger_button(text, icon=None, on_click=None, **kwargs):
    return ft.FilledButton(
        text,
        icon=icon,
        on_click=on_click,
        style=ft.ButtonStyle(
            bgcolor=DANGER,
            color="#2A0E14",
            shape=_shape(),
            padding=ft.Padding.symmetric(horizontal=18, vertical=14),
            text_style=ft.TextStyle(weight=ft.FontWeight.W_600),
        ),
        **kwargs,
    )


def icon_button(icon, tooltip=None, on_click=None, color=MUTED, **kwargs):
    return ft.IconButton(
        icon,
        tooltip=tooltip,
        on_click=on_click,
        icon_color=color,
        style=ft.ButtonStyle(shape=_shape(10)),
        **kwargs,
    )


# ── Inputs ──────────────────────────────────────────────────────────────────
def text_field(label, **kwargs):
    kwargs.setdefault("border_radius", 10)
    return ft.TextField(
        label=label,
        filled=True,
        bgcolor=RAISED,
        border_color=LINE,
        focused_border_color=PRIMARY,
        label_style=ft.TextStyle(color=MUTED),
        **kwargs,
    )


def dropdown(label, **kwargs):
    kwargs.setdefault("border_radius", 10)
    return ft.Dropdown(
        label=label,
        filled=True,
        bgcolor=RAISED,
        border_color=LINE,
        focused_border_color=PRIMARY,
        **kwargs,
    )


# ── Surfaces & text ─────────────────────────────────────────────────────────
def surface(content, padding=16, radius=14, bgcolor=PANEL, border=True, **kwargs):
    return ft.Container(
        content=content,
        padding=padding,
        bgcolor=bgcolor,
        border_radius=radius,
        border=ft.Border.all(1, LINE) if border else None,
        **kwargs,
    )


def page_title(text, size=28):
    return ft.Text(text, size=size, weight=ft.FontWeight.W_700, color=TEXT)


def subtitle(text):
    return ft.Text(text, size=13, color=MUTED)


def pill(text, color=PRIMARY, bg=None):
    return ft.Container(
        content=ft.Text(text, size=11, weight=ft.FontWeight.W_600, color=color),
        padding=ft.Padding.symmetric(horizontal=10, vertical=3),
        border_radius=20,
        bgcolor=bg or alpha(color, 0.16),
    )


def empty_state(icon, title, hint, action=None):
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


def dialog_shell(title, content, actions):
    return ft.AlertDialog(
        modal=True,
        scrollable=True,
        bgcolor=PANEL,
        shape=ft.RoundedRectangleBorder(radius=18),
        title=ft.Text(title, weight=ft.FontWeight.W_700, color=TEXT),
        content=content,
        actions=actions,
        inset_padding=ft.Padding.symmetric(horizontal=24, vertical=16),
        actions_padding=ft.Padding.all(16),
    )


def dialog_content_width(page, max_width: int = 420, min_width: int = 200) -> int:
    """Keep dialog content inside narrow (mobile) screens."""
    viewport = page.width or 1000
    return min(max_width, max(min_width, int(viewport - 96)))