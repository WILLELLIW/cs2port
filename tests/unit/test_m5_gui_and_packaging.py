"""Headless unit tests for Milestone 5 thin desktop GUI shell & Windows packaging."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from cs2port.cli import app
from cs2port.gui import (
    GuiTaskConfig,
    build_cli_command,
    derive_default_addon_name,
    detect_report_html_path,
    resolve_cli_prefix,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_derive_default_addon_name_and_cli_prefix() -> None:
    assert derive_default_addon_name("C:/maps/ze_obj_Ambustion v2.bsp") == "cs2port_ze_obj_ambustion_v2"
    assert derive_default_addon_name("cs2port_custom.vmf") == "cs2port_custom"
    assert derive_default_addon_name("") == ""

    src_prefix = resolve_cli_prefix(frozen=False, executable="python.exe")
    assert src_prefix == ["python.exe", "-m", "cs2port"]

    frozen_prefix = resolve_cli_prefix(frozen=True, executable="C:/dist/cs2port.exe")
    assert frozen_prefix == ["C:/dist/cs2port.exe"]


def test_build_cli_command_covers_all_gui_actions() -> None:
    prefix = ["cs2port"]
    cfg = GuiTaskConfig(
        map_path="work/maps/ze_test.bsp",
        addon_name="cs2port_ze_test",
        output_dir="work/gui_out",
        compile_preset="fast",
        pbr_mode="onnx",
        compile_map=True,
        tour_mode=True,
        boost_indoor_lights=False,
        model_fallback=True,
        allow_restart_cs2=True,
    )

    assert build_cli_command("doctor", cfg, cli_prefix=prefix) == ["cs2port", "doctor"]

    inspect_cmd = build_cli_command("inspect", cfg, cli_prefix=prefix)
    assert inspect_cmd[:3] == ["cs2port", "inspect", "work/maps/ze_test.bsp"]
    assert "--out" in inspect_cmd

    port_cmd = build_cli_command("port", cfg, cli_prefix=prefix)
    assert port_cmd[:3] == ["cs2port", "port", "work/maps/ze_test.bsp"]
    assert "--addon" in port_cmd and "cs2port_ze_test" in port_cmd
    assert "--compile-preset" in port_cmd and "fast" in port_cmd
    assert "--pbr-mode" in port_cmd and "onnx" in port_cmd
    assert "--compile-map" in port_cmd
    assert "--tour-mode" in port_cmd
    assert "--no-boost-indoor-lights" in port_cmd
    assert "--model-fallback" in port_cmd

    bench_cmd = build_cli_command("benchmark", cfg, cli_prefix=prefix)
    assert bench_cmd[:3] == ["cs2port", "benchmark", "work/maps/ze_test.bsp"]
    assert "--out" in bench_cmd

    launch_cmd = build_cli_command("launch", cfg, cli_prefix=prefix)
    assert launch_cmd == ["cs2port", "launch", "cs2port_ze_test", "--restart"]

    # Missing required inputs raise actionable Chinese ValueError
    empty_cfg = GuiTaskConfig()
    with pytest.raises(ValueError, match="地图"):
        build_cli_command("inspect", empty_cfg, cli_prefix=prefix)
    with pytest.raises(ValueError, match="地图"):
        build_cli_command("port", empty_cfg, cli_prefix=prefix)
    with pytest.raises(ValueError, match="Addon"):
        build_cli_command("launch", empty_cfg, cli_prefix=prefix)


def test_detect_report_html_path_from_logs_and_directory(tmp_path: Path) -> None:
    report_file = tmp_path / "report.html"
    report_file.write_text("<html></html>", encoding="utf-8")

    found_from_log = detect_report_html_path(f"HTML 报告：{report_file}\n")
    assert found_from_log == report_file

    found_from_dir = detect_report_html_path("no path in log", output_dir=str(tmp_path))
    assert found_from_dir == report_file


def test_cli_module_entry_gui_help_and_packaging_files() -> None:
    runner = CliRunner()
    res = runner.invoke(app, ["gui", "--help"])
    assert res.exit_code == 0
    assert "--map" in res.stdout
    assert "--addon" in res.stdout

    # Verify `python -m cs2port --help` works cleanly (used by thin GUI shell)
    proc = subprocess.run(
        [sys.executable, "-m", "cs2port", "--help"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert proc.returncode == 0
    assert "benchmark" in proc.stdout
    assert "gui" in proc.stdout

    spec_text = (REPO_ROOT / "packaging" / "cs2port.spec").read_text(encoding="utf-8")
    assert "mappings" in spec_text
    assert "report" in spec_text and "templates" in spec_text
    assert "cs2port.gui.app" in spec_text

    ps1_text = (REPO_ROOT / "scripts" / "build_windows.ps1").read_text(encoding="utf-8")
    assert "PyInstaller" in ps1_text
    assert "packaging/cs2port.spec" in ps1_text
