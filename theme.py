"""Shared semantic design system and small UI helpers for Quizzhare.

Every screen imports from here so colors, spacing, type, and buttons stay
consistent.  Three token sets exist: dark (app chrome), paper, and sepia
(reading surfaces).  Each set carries the same semantic keys, so a screen can
switch mode without any per-controller hex overrides.
"""
import copy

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
    "midnight": {
        "bg_canvas": "#08090D",
        "bg_surface": "#101218",
        "bg_elevated": "#171A23",
        "bg_input": "#141720",
        "border_subtle": "#242836",
        "border_strong": "#333A4E",
        "text_primary": "#F0F2F8",
        "text_secondary": "#C2C7D6",
        "text_muted": "#9EA5BA",
        "primary_fg": "#8FA8FF",
        "success_fg": "#5BDDB2",
        "warn_fg": "#FFCC66",
        "danger_fg": "#FF8C9A",
        "primary_bg": "#242C4D",
        "success_bg": "#173A33",
        "warn_bg": "#3C2F12",
        "danger_bg": "#412029",
        "dark": True,
        "note_bg": "#1B2030",
    },
    "ocean": {
        "bg_canvas": "#0B1622",
        "bg_surface": "#112233",
        "bg_elevated": "#173045",
        "bg_input": "#142A3D",
        "border_subtle": "#21405A",
        "border_strong": "#2F5878",
        "text_primary": "#EAF4FB",
        "text_secondary": "#B9D2E4",
        "text_muted": "#93B1C8",
        "primary_fg": "#8FA8FF",
        "success_fg": "#5BDDB2",
        "warn_fg": "#FFCC66",
        "danger_fg": "#FF8C9A",
        "primary_bg": "#242C4D",
        "success_bg": "#173A33",
        "warn_bg": "#3C2F12",
        "danger_bg": "#412029",
        "dark": True,
        "note_bg": "#1A3548",
    },
    "forest": {
        "bg_canvas": "#0D1512",
        "bg_surface": "#132019",
        "bg_elevated": "#1A2C22",
        "bg_input": "#16261D",
        "border_subtle": "#264033",
        "border_strong": "#35584A",
        "text_primary": "#EDF5EF",
        "text_secondary": "#BED3C5",
        "text_muted": "#94B0A0",
        "primary_fg": "#8FA8FF",
        "success_fg": "#5BDDB2",
        "warn_fg": "#FFCC66",
        "danger_fg": "#FF8C9A",
        "primary_bg": "#242C4D",
        "success_bg": "#173A33",
        "warn_bg": "#3C2F12",
        "danger_bg": "#412029",
        "dark": True,
        "note_bg": "#1D3327",
    },
    "rose": {
        "bg_canvas": "#F6ECEE",
        "bg_surface": "#FFF8F9",
        "bg_elevated": "#FFFFFF",
        "bg_input": "#FFFFFF",
        "border_subtle": "#EAD5DA",
        "border_strong": "#D4B2BB",
        "text_primary": "#2A1B1F",
        "text_secondary": "#4D323A",
        "text_muted": "#6E4E58",
        "primary_fg": "#2B46A8",
        "success_fg": "#136F50",
        "warn_fg": "#855800",
        "danger_fg": "#B4233C",
        "primary_bg": "#E4EAFB",
        "success_bg": "#DDF3E9",
        "warn_bg": "#FBEFD2",
        "danger_bg": "#FBE3E7",
        "dark": False,
        "note_bg": "#FFF0D6",
    },
    "mint": {
        "bg_canvas": "#E4EFE6",
        "bg_surface": "#F2F8F2",
        "bg_elevated": "#FAFDF9",
        "bg_input": "#FAFDF9",
        "border_subtle": "#CFE2D3",
        "border_strong": "#AECBB4",
        "text_primary": "#16261C",
        "text_secondary": "#34493B",
        "text_muted": "#4C6353",
        "primary_fg": "#2B46A8",
        "success_fg": "#136F50",
        "warn_fg": "#855800",
        "danger_fg": "#B4233C",
        "primary_bg": "#E4EAFB",
        "success_bg": "#DDF3E9",
        "warn_bg": "#FBEFD2",
        "danger_bg": "#FBE3E7",
        "dark": False,
        "note_bg": "#FDF6D8",
    },
    "night": {
        "bg_canvas": "#22262E",
        "bg_surface": "#2A2F39",
        "bg_elevated": "#333946",
        "bg_input": "#303541",
        "border_subtle": "#414859",
        "border_strong": "#566074",
        "text_primary": "#E8EBF2",
        "text_secondary": "#BFC5D3",
        "text_muted": "#A0A8BA",
        "primary_fg": "#8FA8FF",
        "success_fg": "#5BDDB2",
        "warn_fg": "#FFCC66",
        "danger_fg": "#FF8C9A",
        "primary_bg": "#242C4D",
        "success_bg": "#173A33",
        "warn_bg": "#3C2F12",
        "danger_bg": "#412029",
        "dark": True,
        "note_bg": "#3E3524",
    },
}

_BASE_PALETTES = copy.deepcopy(_PALETTES)

# ── Accent presets ──────────────────────────────────────────────────────────
# Every accent has a bright swatch and readable fg/bg pairs on dark and light
# surfaces.  All pairs meet >= 4.5:1 contrast.
ACCENT_PRESETS = {
    "blue": {"label": "Blue", "bright": "#6C8CFF", "dark_fg": "#8FA8FF", "dark_bg": "#242C4D", "light_fg": "#2B46A8", "light_bg": "#E4EAFB"},
    "violet": {"label": "Violet", "bright": "#B18CFF", "dark_fg": "#C6ADFF", "dark_bg": "#2F2648", "light_fg": "#6A3FC2", "light_bg": "#ECE4FB"},
    "green": {"label": "Green", "bright": "#4FD1A5", "dark_fg": "#5BDDB2", "dark_bg": "#173A33", "light_fg": "#136F50", "light_bg": "#DDF3E9"},
    "orange": {"label": "Orange", "bright": "#FF9F6B", "dark_fg": "#FFB37A", "dark_bg": "#3E2B18", "light_fg": "#A34A00", "light_bg": "#FCEADB"},
    "pink": {"label": "Pink", "bright": "#FF8FB3", "dark_fg": "#FF9DB8", "dark_bg": "#40202F", "light_fg": "#B4233C", "light_bg": "#FBE3E7"},
    "teal": {"label": "Teal", "bright": "#5CC8E8", "dark_fg": "#6FD6EC", "dark_bg": "#123540", "light_fg": "#0E6B80", "light_bg": "#DDF1F6"},
}

SETTING_UI_THEME = "ui_theme"
SETTING_UI_ACCENT = "ui_accent"
SETTING_READER_THEME = "reader_theme"

ACTIVE_CHROME = "dark"
ACTIVE_ACCENT = "blue"
ACTIVE_READER = "paper"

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


def _with_aliases(merged: dict) -> dict:
    """Add convenience aliases so older key names keep working."""
    merged.setdefault("bg", merged["bg_surface"])
    merged.setdefault("text", merged["text_primary"])
    merged.setdefault("muted", merged["text_muted"])
    merged.setdefault("border", merged["border_subtle"])
    merged.setdefault("input_bg", merged["bg_input"])
    merged.setdefault("input_border", merged["border_subtle"])
    return merged


def for_paper(paper_cfg: dict | None) -> dict:
    """Return semantic tokens for a reader/study paper config.

    Accepts None (active app chrome), a full PAPER_THEMES entry, or any legacy
    dict.  Missing keys fall back to the matching dark/light palette.
    """
    if not paper_cfg:
        return _with_aliases(palette(ACTIVE_CHROME))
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
    return _with_aliases(merged)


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


# App chrome themes, in display order.
APP_THEMES = {
    "dark": "Dark",
    "midnight": "Midnight",
    "ocean": "Ocean",
    "forest": "Forest",
    "paper": "Paper",
    "sepia": "Sepia",
    "rose": "Rose",
}

# Reader themes, in cycle order.  All are valid PALETTE keys.
READER_THEMES = {
    "paper": "Paper",
    "sepia": "Sepia",
    "mint": "Mint",
    "night": "Night",
    "dark": "Dark",
}

PAPER_THEMES = {
    key: _paper_entry(key, label, {}) for key, label in READER_THEMES.items()
}


def _rebind_legacy_globals():
    global BG, PANEL, RAISED, LINE, TEXT, MUTED
    global PRIMARY, PRIMARY_SOFT, SUCCESS, SUCCESS_SOFT, DANGER, DANGER_SOFT
    global WARN, WARN_SOFT
    global PAPER, PAPER_TEXT, PAPER_MUTED, SEPIA, SEPIA_TEXT, SEPIA_MUTED
    global SEPIA_BORDER, DARK_PAPER, DARK_PAPER_TEXT, DARK_PAPER_MUTED
    global DARK_PAPER_BORDER
    chrome = _PALETTES[ACTIVE_CHROME]
    dark = _PALETTES["dark"]
    paper = _PALETTES["paper"]
    sepia = _PALETTES["sepia"]
    BG = chrome["bg_canvas"]
    PANEL = chrome["bg_surface"]
    RAISED = chrome["bg_elevated"]
    LINE = chrome["border_subtle"]
    TEXT = chrome["text_primary"]
    MUTED = chrome["text_muted"]
    PRIMARY = ACCENT_PRESETS[ACTIVE_ACCENT]["bright"]
    PRIMARY_SOFT = chrome["primary_bg"]
    SUCCESS = chrome["success_fg"]
    SUCCESS_SOFT = chrome["success_bg"]
    DANGER = chrome["danger_fg"]
    DANGER_SOFT = chrome["danger_bg"]
    WARN = chrome["warn_fg"]
    WARN_SOFT = chrome["warn_bg"]
    PAPER = paper["bg_surface"]
    PAPER_TEXT = paper["text_primary"]
    PAPER_MUTED = paper["text_muted"]
    SEPIA = sepia["bg_surface"]
    SEPIA_TEXT = sepia["text_primary"]
    SEPIA_MUTED = sepia["text_muted"]
    SEPIA_BORDER = sepia["border_subtle"]
    DARK_PAPER = dark["bg_surface"]
    DARK_PAPER_TEXT = dark["text_primary"]
    DARK_PAPER_MUTED = dark["text_muted"]
    DARK_PAPER_BORDER = dark["border_subtle"]


def _hex_rgb(color: str) -> tuple[float, float, float]:
    c = color.lstrip("#")
    if len(c) == 3:
        c = "".join(ch * 2 for ch in c)
    return tuple(int(c[i:i + 2], 16) / 255.0 for i in (0, 2, 4))


def _luminance(color: str) -> float:
    def _lin(v: float) -> float:
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    r, g, b = (_lin(v) for v in _hex_rgb(color))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast_ratio(fg: str, bg: str) -> float:
    """WCAG contrast ratio between two hex colors."""
    a, b = _luminance(fg), _luminance(bg)
    hi, lo = max(a, b), min(a, b)
    return (hi + 0.05) / (lo + 0.05)


def ink_on(color: str) -> str:
    """Return a readable text color for text on the given background."""
    dark_ink = "#0E1226"
    light_ink = "#FFFFFF"
    return dark_ink if contrast_ratio(dark_ink, color) >= contrast_ratio(light_ink, color) else light_ink


def readable_on(fg: str, bg: str, min_ratio: float = 4.5) -> str:
    """Return fg, moved toward black or white until it reads clearly on bg."""
    if contrast_ratio(fg, bg) >= min_ratio:
        return fg
    target = "#000000" if _luminance(bg) > 0.45 else "#FFFFFF"
    tr, tg, tb = _hex_rgb(target)
    fr, fg_g, fb = _hex_rgb(fg)
    for step in range(1, 21):
        t = step / 20.0
        cand = "#{:02X}{:02X}{:02X}".format(
            round((fr + (tr - fr) * t) * 255),
            round((fg_g + (tg - fg_g) * t) * 255),
            round((fb + (tb - fb) * t) * 255),
        )
        if contrast_ratio(cand, bg) >= min_ratio:
            return cand
    return target


def _adapt_palette_contrast(pal: dict):
    """Keep ink and status colors readable on every surface of a palette."""
    surfaces = (pal["bg_surface"], pal["bg_canvas"], pal["bg_elevated"])
    for token in ("text_primary", "text_secondary", "text_muted"):
        for surf in surfaces:
            pal[token] = readable_on(pal[token], surf)
    for fg_key, bg_key in (
        ("primary_fg", "primary_bg"),
        ("success_fg", "success_bg"),
        ("warn_fg", "warn_bg"),
        ("danger_fg", "danger_bg"),
    ):
        for surf in surfaces:
            pal[fg_key] = readable_on(pal[fg_key], surf)
        pal[fg_key] = readable_on(pal[fg_key], pal[bg_key])


def configure_theme(ui_theme: str = "dark", accent: str = "blue"):
    """Apply an app chrome theme and accent preset to all palettes."""
    global ACTIVE_CHROME, ACTIVE_ACCENT
    if ui_theme not in APP_THEMES:
        ui_theme = "dark"
    if accent not in ACCENT_PRESETS:
        accent = "blue"
    ACTIVE_CHROME = ui_theme
    ACTIVE_ACCENT = accent
    preset = ACCENT_PRESETS[accent]
    for key, base in _BASE_PALETTES.items():
        pal = _PALETTES[key]
        pal.clear()
        pal.update(copy.deepcopy(base))
        if base.get("dark"):
            pal["primary_fg"] = preset["dark_fg"]
            pal["primary_bg"] = preset["dark_bg"]
        else:
            pal["primary_fg"] = preset["light_fg"]
            pal["primary_bg"] = preset["light_bg"]
        _adapt_palette_contrast(pal)
    for key, entry in PAPER_THEMES.items():
        label = entry.get("label", key.title())
        fresh = _paper_entry(key, label, {})
        entry.clear()
        entry.update(fresh)
    _rebind_legacy_globals()


def reader_theme() -> str:
    return ACTIVE_READER if ACTIVE_READER in PAPER_THEMES else "paper"


def set_reader_theme(key: str):
    """Set the default reader theme and save it for the next launch."""
    global ACTIVE_READER
    ACTIVE_READER = key if key in PAPER_THEMES else "paper"
    try:
        import database
        database.set_setting(SETTING_READER_THEME, ACTIVE_READER)
    except Exception:
        pass


def current_appearance() -> dict:
    return {
        "ui_theme": ACTIVE_CHROME,
        "ui_accent": ACTIVE_ACCENT,
        "reader_theme": reader_theme(),
    }


def load_saved_theme():
    """Load the saved appearance from the local database."""
    global ACTIVE_READER
    try:
        import database
        ui_theme = database.get_setting(SETTING_UI_THEME, "dark")
        accent = database.get_setting(SETTING_UI_ACCENT, "blue")
        reader = database.get_setting(SETTING_READER_THEME, "paper")
    except Exception:
        ui_theme, accent, reader = "dark", "blue", "paper"
    configure_theme(ui_theme, accent)
    ACTIVE_READER = reader if reader in PAPER_THEMES else "paper"
    return current_appearance()


def save_theme(*, ui_theme=None, accent=None, reader=None):
    """Apply and save the app theme, accent, and default reader theme."""
    global ACTIVE_READER
    configure_theme(ui_theme or ACTIVE_CHROME, accent or ACTIVE_ACCENT)
    if reader is not None:
        ACTIVE_READER = reader if reader in PAPER_THEMES else "paper"
    try:
        import database
        database.set_setting(SETTING_UI_THEME, ACTIVE_CHROME)
        database.set_setting(SETTING_UI_ACCENT, ACTIVE_ACCENT)
        database.set_setting(SETTING_READER_THEME, reader_theme())
    except Exception:
        pass
    return current_appearance()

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
    pal = for_paper(None)
    seed = ACCENT_PRESETS[ACTIVE_ACCENT]["bright"]
    page.theme_mode = ft.ThemeMode.DARK if pal.get("dark") else ft.ThemeMode.LIGHT
    page.bgcolor = pal["bg_canvas"]
    page.theme = ft.Theme(color_scheme_seed=seed)
    page.dark_theme = ft.Theme(color_scheme_seed=seed)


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
    if paper_cfg or not pal["dark"]:
        bg = pal["primary_fg"]
    else:
        bg = ACCENT_PRESETS[ACTIVE_ACCENT]["bright"]
    fg = ink_on(bg)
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
            side=ft.BorderSide(1, pal["border_strong"] if (paper_cfg or not pal["dark"]) else LINE),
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
            bgcolor=pal["danger_fg"],
            color=ink_on(pal["danger_fg"]),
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


def icon_button(icon, tooltip=None, on_click=None, color=None, **kwargs):
    paper_cfg = kwargs.pop("paper_cfg", None)
    pal = for_paper(paper_cfg)
    kwargs.setdefault("style", ft.ButtonStyle(shape=_shape()))
    if color is None:
        color = pal["text_secondary"] if paper_cfg else pal["text_muted"]
    return ft.IconButton(
        icon,
        tooltip=tooltip,
        on_click=on_click,
        icon_color=color,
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
    kwargs.setdefault("fill_color", pal["bg_input"])
    kwargs.setdefault("border_color", pal["border_subtle"])
    kwargs.setdefault("focused_border_color", pal["primary_fg"])
    kwargs.setdefault("color", pal["text_primary"])
    kwargs.setdefault("label_style", ft.TextStyle(color=pal["text_muted"]))
    kwargs.setdefault("text_style", ft.TextStyle(color=pal["text_primary"]))
    return ft.Dropdown(label=label, filled=True, **kwargs)


# ── Surfaces & text ─────────────────────────────────────────────────────────
def surface(content, padding=16, radius=RADIUS["lg"], bgcolor=None, border=True, **kwargs):
    pal = for_paper(None)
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


def pill(text, color=None, bg=None, paper_cfg=None):
    pal = for_paper(paper_cfg)
    fg = color or pal["primary_fg"]
    fill = bg or alpha(fg, 0.16)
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
