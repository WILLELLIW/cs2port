"""Thin desktop GUI shell for cs2port (Milestone 5)."""

from __future__ import annotations

from cs2port.gui.app import (
    GuiTaskConfig,
    build_cli_command,
    derive_default_addon_name,
    detect_report_html_path,
    launch_gui,
    resolve_cli_prefix,
)

__all__ = [
    "GuiTaskConfig",
    "build_cli_command",
    "derive_default_addon_name",
    "detect_report_html_path",
    "launch_gui",
    "resolve_cli_prefix",
]
