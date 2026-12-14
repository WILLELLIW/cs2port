"""Source 1 .vmf -> CS2 .vmap importer and .vmap map compilation helpers."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from cs2port.emitters.compiler import CompileResult, compile_resources
from cs2port.emitters.models import write_virtual_gameinfo

MapCompilePreset = Literal["preview", "fast", "full"]

# VIS3 8-unit voxelization explodes memory (60M+ clusters -> OOM) on huge open skyboxes
# such as multi-stage Surf tubes (e.g. surf_utopia_v3 spans ~25.5e12 u^3).
_AUTO_VIS_MAX_WORLD_VOLUME = 4.0e12


def decide_compile_vis(
    *,
    preset: MapCompilePreset,
    vis_override: bool | None,
    map_archetype: str = "standard",
    world_volume: float | None = None,
) -> tuple[bool, str | None]:
    """Decide whether to enable `-vis` (VIS3) for `compile_vmap`, guarding against OOM.

    GPU `toolsskybox_occluder` curtains still occlude stacked stages/background rooms even
    when VIS3 is skipped, while avoiding 1h+ VIS3 OOM crashes on giant open-air Surf arenas.
    """
    if vis_override is not None:
        return vis_override, None
    if preset not in {"fast", "full"}:
        return False, None
    if map_archetype == "surf_kz":
        return (
            False,
            "Surf/KZ 开放滑翔图默认跳过 VIS3（防巨型空腔爆内存），保留 GPU "
            "toolsskybox_occluder 遮挡；如需强制开启请传 --vis",
        )
    if world_volume is not None and world_volume > _AUTO_VIS_MAX_WORLD_VOLUME:
        return (
            False,
            f"地图包围盒体积（{world_volume / 1e12:.1f}e12 u³）超过 VIS3 安全阈值，"
            "自动跳过 VIS3 防 OOM；如需强制开启请传 --vis",
        )
    return True, None


class MapImportResult(BaseModel):
    """Structured result from Valve's source1import.exe VMF -> VMAP conversion."""

    command: list[str]
    returncode: int
    vmap_path: str | None = None
    refs_path: str | None = None
    log_path: str | None = None
    stdout_tail: str = ""


def write_addon_info(cs2_root: Path, addon_name: str, map_name: str) -> Path:
    """Write game/csgo_addons/<addon>/addoninfo.txt so CS2 registers the map for `map_workshop`."""
    game_addon_root = Path(cs2_root).resolve() / "game" / "csgo_addons" / addon_name
    game_addon_root.mkdir(parents=True, exist_ok=True)
    info_path = game_addon_root / "addoninfo.txt"
    info_path.write_text(
        f'"AddonInfo"\n{{\n\t"maps"\t"{map_name}"\n}}\n',
        encoding="utf-8",
    )
    return info_path


def write_tour_config(
    cs2_root: Path,
    addon_name: str,
    map_name: str,
    *,
    auto_load: bool = True,
    is_surf: bool = False,
) -> list[Path]:
    """Write CS2 solo tour/exploration configs (`cfg/cs2port_tour.cfg` and optional auto-load map cfg).

    Keeps rounds open for 60 minutes, disables round-end auto-reset, kicks bots, enables
    noclip (`V` key), fast health regeneration, zero fall damage, and infinite ammo for smooth
    map inspection. Intentionally avoids `buddha 1` due to CS2 engine bug #4411 (taking fatal
    damage such as a ZE finale nuke while `buddha 1` is active locks a giant red X overlay onto
    the player's screen until map reload).
    When `is_surf=True`, also applies CS2 Surf physics convars (`sv_airaccelerate 150`, bhop,
    zero stamina/fall damage) so Surf/KZ maps are immediately surfable without manual server setup.
    """
    game_addon_root = Path(cs2_root).resolve() / "game" / "csgo_addons" / addon_name
    cfg_dir = game_addon_root / "cfg"
    cfg_dir.mkdir(parents=True, exist_ok=True)

    surf_lines = (
        [
            "// cs2port Surf / KZ movement physics",
            "sv_airaccelerate 150",
            "sv_accelerate 10",
            "sv_enablebunnyhopping 1",
            "sv_autobunnyhopping 1",
            "sv_staminamax 0",
            "sv_staminajumpcost 0",
            "sv_staminalandcost 0",
            "sv_staminarecoveryrate 0",
            "sv_accelerate_use_weapon_speed 0",
            "sv_maxvelocity 3500",
            "mp_falldamage 0",
            "mp_solid_teammates 0",
            "mp_drop_knife_enable 1",
            'echo "[cs2port] Surf physics active: sv_airaccelerate 150, bhop ON, falldamage OFF."',
        ]
        if is_surf
        else []
    )

    base_lines = [
        f"// cs2port tour / exploration mode for {map_name}",
        "sv_cheats 1",
        "mat_fullbright 0",
        "bot_quota 0",
        "bot_kick",
        "mp_limitteams 0",
        "mp_autoteambalance 0",
        "mp_warmup_end",
        "mp_freezetime 0",
        "mp_roundtime 60",
        "mp_roundtime_defuse 60",
        "mp_roundtime_hostage 60",
        "mp_ignore_round_win_conditions 1",
        "mp_respawn_on_death_ct 1",
        "mp_respawn_on_death_t 1",
        "mp_respawn_immunitytime 0",
        "mp_buy_anywhere 1",
        "mp_buytime 9999",
        "mp_maxmoney 65535",
        "mp_startmoney 65535",
        "sv_infinite_ammo 1",
        "sv_falldamage_scale 0",
        "sv_regeneration_force_on 1",
        "bind v noclip",
        *surf_lines,
        'echo "[cs2port] Tour mode active: 60m round, no bots, regen/no-fall-dmg ON, press V for noclip."',
    ]

    written: list[Path] = []

    # 1. On-demand tour config (`exec cs2port_tour`) with round restart so new roundtime applies immediately
    tour_cfg = cfg_dir / "cs2port_tour.cfg"
    tour_cfg.write_text("\n".join([*base_lines, "mp_restartgame 1", ""]), encoding="utf-8")
    written.append(tour_cfg)

    if is_surf:
        surf_cfg = cfg_dir / "cs2port_surf.cfg"
        surf_cfg.write_text("\n".join(["sv_cheats 1", *surf_lines, ""]), encoding="utf-8")
        written.append(surf_cfg)

    # 2. Official CS2 auto-exec map config (`cfg/maps/<map_name>.cfg`) when auto_load is enabled
    map_cfg = cfg_dir / "maps" / f"{map_name}.cfg"
    if auto_load:
        map_cfg.parent.mkdir(parents=True, exist_ok=True)
        map_cfg.write_text("\n".join([*base_lines, ""]), encoding="utf-8")
        written.append(map_cfg)
    elif map_cfg.exists():
        map_cfg.unlink()

    return written


def import_vmf_to_vmap(
    source1import_exe: Path,
    *,
    s1_game_root: Path,
    s1_content_root: Path,
    addon_name: str,
    addon_content_root: Path,
    map_name: str,
    use_bsp: bool = False,
    timeout_sec: int = 600,
) -> MapImportResult:
    """Invoke Valve's source1import.exe to convert maps/<map_name>.vmf into a CS2 .vmap."""
    exe = Path(source1import_exe).resolve()
    if not exe.exists():
        raise FileNotFoundError(f"source1import.exe not found: {exe}")

    write_virtual_gameinfo(s1_game_root)

    cmd = [
        str(exe),
        "-retail",
        "-nop4",
        "-nop4sync",
    ]
    if use_bsp:
        cmd.append("-usebsp")
    cmd.extend(
        [
            "-src1gameinfodir",
            str(s1_game_root.resolve()),
            "-src1contentdir",
            str(s1_content_root.resolve()),
            "-s2addon",
            addon_name,
            "-game",
            "csgo",
            f"maps\\{map_name}.vmf",
        ]
    )

    env = os.environ.copy()
    env["VALVE_NO_AUTO_P4"] = "1"

    proc = subprocess.run(
        cmd,
        cwd=str(exe.parent),
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="ignore",
        timeout=timeout_sec,
        check=False,
    )

    log_dir = addon_content_root / "_compile_logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / "source1import.log"
    full_out = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
    log_path.write_text(full_out, encoding="utf-8")

    expected_vmap = addon_content_root / "maps" / f"{map_name}.vmap"
    expected_refs = addon_content_root / "maps" / f"{map_name}_prefab_refs.txt"
    tail = "\n".join(full_out.splitlines()[-25:])

    return MapImportResult(
        command=cmd,
        returncode=proc.returncode,
        vmap_path=str(expected_vmap) if expected_vmap.exists() else None,
        refs_path=str(expected_refs) if expected_refs.exists() else None,
        log_path=str(log_path),
        stdout_tail=tail,
    )


def compile_vmap(
    resourcecompiler_exe: Path,
    vmap_path: Path,
    *,
    work_dir: Path,
    preset: MapCompilePreset = "preview",
    vis: bool | None = None,
    log_name: str | None = None,
    timeout_sec: int = 1200,
) -> CompileResult:
    """Compile a CS2 .vmap into a playable .vpk / .vmap_c using resourcecompiler.exe.

    Presets:
      - preview: -world -phys (skips Vis & lightmap bake by default; fast testable VPK)
      - fast:    -world -phys -vis -bakelighting (2048px quick GPU bake + Vis occlusion)
      - full:    -world -phys -vis -bakelighting (4096px release compile + Vis occlusion)

    Pass `vis=True/False` to explicitly override `-vis` for any preset.
    """
    rc_path = Path(resourcecompiler_exe).resolve()
    if not rc_path.exists():
        raise FileNotFoundError(f"resourcecompiler.exe not found: {rc_path}")

    run_vis = (preset in {"fast", "full"}) if vis is None else vis

    work_dir.mkdir(parents=True, exist_ok=True)
    cmd = [
        str(rc_path),
        "-i",
        str(vmap_path.resolve()),
        "-retail",
        "-nop4",
        "-game",
        "csgo",
        "-fshallow",
        "-world",
        "-phys",
    ]
    if run_vis:
        cmd.append("-vis")
    if preset == "fast":
        cmd.extend(
            [
                "-bakelighting",
                "-lightmapMaxResolution",
                "2048",
                "-lightmapVRadQuality",
                "1",
            ]
        )
    elif preset == "full":
        cmd.extend(
            [
                "-bakelighting",
                "-lightmapMaxResolution",
                "4096",
            ]
        )

    _ = compile_resources
    log_path = work_dir / (log_name or f"resourcecompiler_map_{preset}.log")
    lines: list[str] = []
    with log_path.open("w", encoding="utf-8", errors="ignore") as log_f:
        proc = subprocess.Popen(
            cmd,
            cwd=str(rc_path.parent),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="ignore",
        )
        assert proc.stdout is not None
        try:
            for line in proc.stdout:
                log_f.write(line)
                log_f.flush()
                lines.append(line.rstrip("\r\n"))
            returncode = proc.wait(timeout=timeout_sec)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            returncode = -1
            lines.append(f"ERROR: map compile timed out after {timeout_sec}s")
            log_f.write(f"\nERROR: map compile timed out after {timeout_sec}s\n")

    error_lines = [
        ln.strip()
        for ln in lines
        if ("error" in ln.lower() or "failed" in ln.lower())
        and "0 failed" not in ln.lower()
        and "0 errors" not in ln.lower()
    ][:50]

    return CompileResult(
        command=cmd,
        returncode=returncode,
        total_requested=1,
        compiled_count=1 if returncode == 0 else 0,
        failed_count=0 if returncode == 0 else 1,
        error_lines=error_lines,
        stdout_tail="\n".join(lines[-30:]),
        log_path=str(log_path),
    )
