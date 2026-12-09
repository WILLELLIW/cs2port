"""Tests for local CS2 addon discovery and `cs2port launch` command."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from cs2port.cli import app
from cs2port.env.launcher import (
    build_cs2_launch_plan,
    list_local_addons,
    parse_addoninfo_maps,
    resolve_addon_map,
    resolve_local_addon,
)
from cs2port.env.probe import EnvironmentReport


def _make_fake_cs2_root(tmp_path: Path) -> Path:
    cs2_root = tmp_path / "cs2"
    exe = cs2_root / "game" / "bin" / "win64" / "cs2.exe"
    exe.parent.mkdir(parents=True, exist_ok=True)
    exe.write_bytes(b"MZ")

    # Addon 1: cs2port_ambustion
    amb = cs2_root / "game" / "csgo_addons" / "cs2port_ambustion"
    (amb / "maps").mkdir(parents=True, exist_ok=True)
    (amb / "cfg").mkdir(parents=True, exist_ok=True)
    (amb / "maps" / "ze_obj_ambustion.vpk").write_bytes(b"vpk")
    (amb / "addoninfo.txt").write_text('"AddonInfo"\n{\n\t"maps"\t"ze_obj_ambustion"\n}\n', encoding="utf-8")
    (amb / "cfg" / "cs2port_tour.cfg").write_text("sv_cheats 1\n", encoding="utf-8")

    # Addon 2: cs2port_blackout
    blk = cs2_root / "game" / "csgo_addons" / "cs2port_blackout"
    (blk / "maps").mkdir(parents=True, exist_ok=True)
    (blk / "maps" / "ze_obj_blackout_v1.vpk").write_bytes(b"vpk")
    (blk / "addoninfo.txt").write_text(
        '"AddonInfo"\n{\n\t"maps"\t"ze_obj_blackout_v1"\n}\n',
        encoding="utf-8",
    )

    # Template dir that should be hidden by default
    tpl = cs2_root / "game" / "csgo_addons" / "addon_template"
    tpl.mkdir(parents=True, exist_ok=True)
    return cs2_root


def test_list_and_resolve_local_addons(tmp_path: Path) -> None:
    cs2_root = _make_fake_cs2_root(tmp_path)
    addons = list_local_addons(cs2_root)
    assert [a.name for a in addons] == ["cs2port_ambustion", "cs2port_blackout"]
    assert addons[0].compiled_maps == ["ze_obj_ambustion"]
    assert addons[0].has_tour_cfg is True
    assert addons[1].has_tour_cfg is False

    # Exact, shorthand, map name, and unique substring resolution
    assert resolve_local_addon("cs2port_ambustion", addons).name == "cs2port_ambustion"
    assert resolve_local_addon("ambustion", addons).name == "cs2port_ambustion"
    assert resolve_local_addon("ze_obj_blackout_v1", addons).name == "cs2port_blackout"
    assert resolve_local_addon("black", addons).name == "cs2port_blackout"

    with pytest.raises(ValueError, match="多个 addon"):
        resolve_local_addon("cs2port_", addons)
    with pytest.raises(ValueError, match="未找到本地 addon"):
        resolve_local_addon("does_not_exist", addons)


def test_parse_addoninfo_and_build_launch_plan(tmp_path: Path) -> None:
    cs2_root = _make_fake_cs2_root(tmp_path)
    addons = list_local_addons(cs2_root)
    amb = resolve_local_addon("ambustion", addons)

    assert parse_addoninfo_maps(Path(amb.game_dir) / "addoninfo.txt") == ["ze_obj_ambustion"]
    assert resolve_addon_map(amb) == "ze_obj_ambustion"
    assert resolve_addon_map(amb, "ze_obj_ambustion.vpk") == "ze_obj_ambustion"
    with pytest.raises(ValueError, match="未找到已编译地图"):
        resolve_addon_map(amb, "missing_map")

    plan = build_cs2_launch_plan(
        cs2_root,
        amb,
        extra_args=["-windowed", "-w", "1600"],
    )
    assert plan.addon_name == "cs2port_ambustion"
    assert plan.map_name == "ze_obj_ambustion"
    assert plan.env_overrides == {"SteamAppId": "730"}
    assert "-tools" in plan.command
    assert "-addon" in plan.command
    assert plan.command[plan.command.index("-addon") + 1] == "cs2port_ambustion"
    assert "-insecure" in plan.command
    assert "-condebug" in plan.command
    assert "-windowed" in plan.command
    assert plan.command[-3:] == ["+map_workshop", "cs2port_ambustion", "ze_obj_ambustion"]

    plan_menu = build_cs2_launch_plan(cs2_root, amb, auto_map=False, worldwide=False)
    assert plan_menu.map_name is None
    assert "-worldwide" not in plan_menu.command
    assert "+map_workshop" not in plan_menu.command


def test_cli_launch_list_dry_run_and_running_guard(tmp_path: Path) -> None:
    cs2_root = _make_fake_cs2_root(tmp_path)
    fake_env = EnvironmentReport(
        platform="Windows 11",
        python_version="3.12.16",
        cs2_root=str(cs2_root),
    )
    runner = CliRunner()

    with patch("cs2port.cli.probe_environment", return_value=fake_env):
        res_list = runner.invoke(app, ["launch"])
        assert res_list.exit_code == 0
        assert "cs2port_ambustion" in res_list.stdout
        assert "ze_obj_blackout_v1" in res_list.stdout

        res_dry = runner.invoke(app, ["launch", "ambustion", "--dry-run"])
        assert res_dry.exit_code == 0
        flat_out = " ".join(res_dry.stdout.split())
        assert "cs2port_ambustion" in flat_out
        assert "+map_workshop cs2port_ambustion ze_obj_ambustion" in flat_out

        with patch("cs2port.cli.find_running_cs2_pids", return_value=[12345]):
            res_busy = runner.invoke(app, ["launch", "ambustion"])
            assert res_busy.exit_code == 2
            assert "--restart" in res_busy.stdout
