"""Small helpers that add screen-reader labels to Flet controls."""

import flet as ft


def sr(control: ft.Control, label: str, *, button: bool = False, heading_level: int | None = None,
       live_region: bool = False, textfield: bool = False, tooltip: str | None = None,
       **kwargs) -> ft.Semantics:
	"""Wrap a control with a spoken label for screen readers."""
	return ft.Semantics(
		content=control,
		label=label or None,
		button=True if button else None,
		heading_level=heading_level,
		live_region=True if live_region else None,
		textfield=True if textfield else None,
		tooltip=tooltip,
		**kwargs,
	)


def sr_heading(text_control: ft.Control, level: int = 2, **kwargs) -> ft.Semantics:
	"""Mark a text control as a heading for screen readers."""
	expand = kwargs.pop("expand", getattr(text_control, "expand", None))
	if expand and getattr(text_control, "expand", None):
		text_control.expand = None
	return ft.Semantics(content=text_control, heading_level=level, expand=expand, **kwargs)
