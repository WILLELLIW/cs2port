"""Generate the 100% original MIT/CC0 `ze_cs2port_showcase` Source 1 VMF, audio, and VScript.

Exercises every major cs2port subsystem without using any copyrighted third-party map assets:
- Sealed world geometry, indoor bunker + dim Source 1 lighting boost, outdoor skybox + light_env
- Animated water basin (`dev/dev_water4` -> `csgo_water.vfx`)
- 58-degree unwalkable double-sided surf wedge + raised launch deck & teleport (audited by `SurfAuditPass`)
- Custom CC0 procedural `.wav` BGM + `ambient_generic` (`PlaySound` & `Volume 0` -> `point_soundevent`)
- ZE `game_text` HUD + `game_player_equip` -> native Panorama `custom_hud_layout` + TypeScript `cs_script`
- `filter_activator_team` legacy string `Negated` normalization
- Unparented `env_beam` (`spawnflags=1`) guarded against CS2 `server.dll` `CBeam::SetStartPos` crash
- Squirrel `.nut` VScript -> strictly typed TypeScript `cs_script` verified by `tsc`
"""

from __future__ import annotations

import math
import struct
import wave
from pathlib import Path

from srctools.math import Vec
from srctools.vmf import VMF, Output, Side, Solid

OUT_DIR = Path(__file__).resolve().parent


def _add_box(
    vmf: VMF,
    p_min: tuple[float, float, float],
    p_max: tuple[float, float, float],
    mat: str,
    *,
    top_mat: str | None = None,
) -> Solid:
    prism = vmf.make_prism(Vec(*p_min), Vec(*p_max), mat=mat)
    if top_mat:
        prism.top.mat = top_mat
    return prism.solid


def _add_surf_wedge(
    vmf: VMF,
    x_mid: float,
    half_w: float,
    y0: float,
    y1: float,
    z0: float,
    z1: float,
    mat: str,
) -> Solid:
    """Create a 5-face convex triangular surf wedge with two ~58-degree unwalkable faces.

    In Source/CS2, players can walk on slopes with nz >= 0.70 (<= 45.6 deg). Using half_w=140
    and dz=224 yields atan(224/140) = 58.0 deg (nz = 0.530), forcing genuine surf sliding.
    """
    dz = z1 - z0
    # In srctools.vmf.Side.from_plane, the plane normal points INWARD (matching make_prism).
    left_inward = Vec(dz, 0.0, -half_w).norm()
    right_inward = Vec(-dz, 0.0, -half_w).norm()
    planes = [
        (Vec(x_mid, y0, z0), Vec(0.0, 0.0, 1.0)),            # bottom (Z = z0, inward +Z)
        (Vec(x_mid, y0, z0), Vec(0.0, 1.0, 0.0)),            # south triangle (Y = y0, inward +Y)
        (Vec(x_mid, y1, z0), Vec(0.0, -1.0, 0.0)),           # north triangle (Y = y1, inward -Y)
        (Vec(x_mid - half_w, y0, z0), left_inward),          # west 58-deg surf face
        (Vec(x_mid + half_w, y0, z0), right_inward),         # east 58-deg surf face
    ]
    sides = [Side.from_plane(vmf, pos, norm, material=mat) for pos, norm in planes]
    return Solid(vmf, id=vmf.solid_id.get_id(), sides=sides)


def generate_cc0_wav(wav_path: Path, duration_sec: float = 2.0, sample_rate: int = 22050) -> None:
    """Synthesize a clean, royalty-free CC0 ambient chord pad `.wav`."""
    wav_path.parent.mkdir(parents=True, exist_ok=True)
    n_samples = int(duration_sec * sample_rate)
    freqs = (220.0, 277.18, 329.63, 440.0)  # A major ambient triad + octave
    frames = bytearray()
    for i in range(n_samples):
        t = i / sample_rate
        # Smooth Hann fade-in/out so it loops cleanly with zero click
        env = 0.5 * (1.0 - math.cos(2.0 * math.pi * i / max(1, n_samples - 1)))
        val = sum(math.sin(2.0 * math.pi * f * t) for f in freqs) / len(freqs)
        sample = int(max(-1.0, min(1.0, val * env * 0.45)) * 32767)
        frames.extend(struct.pack("<h", sample))
    with wave.open(str(wav_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(bytes(frames))


def generate_showcase_vscript(nut_path: Path) -> None:
    """Write a clean, original CC0 Squirrel boss/stage demo script."""
    nut_path.parent.mkdir(parents=True, exist_ok=True)
    nut_path.write_text(
        """// Original CC0 cs2port showcase Squirrel VScript
BossHP <- 250;
StageActive <- true;

function StartShowcaseBoss()
{
    ScriptPrintMessageChatAll("Showcase Boss Activated! Shoot the glowing core!");
    EntFire("gate_bunker", "Open", "", 2.0);
    AddThinkToEnt(self, "BossThink");
}

function OnCoreDamaged()
{
    BossHP <- 100;
    ScriptPrintMessageChatAll("Showcase Boss weakened!");
}

function BossThink()
{
    EntFire("hud_hold", "Display", "", 0.0);
    return 5.0;
}
""",
        encoding="utf-8",
    )


def generate_showcase_vmf(vmf_path: Path) -> None:
    """Build a sealed, playable CS:GO VMF showcasing all cs2port M0-M4 features."""
    vmf = VMF()
    vmf.spawn["classname"] = "worldspawn"
    vmf.spawn["skyname"] = "sky_cs15_daylight01_hdr"
    vmf.spawn["detailmaterial"] = "detail/detailsprites"

    # 1. Sealed skybox shell (-1024..1024 X/Y, -128..640 Z, 32u thick)
    sky = "tools/toolsskybox"
    shell_boxes = [
        ((-1056, -1056, -160), (1056, 1056, -128)),  # floor cap
        ((-1056, -1056, 640), (1056, 1056, 672)),    # sky ceiling
        ((-1056, -1056, -128), (-1024, 1056, 640)),  # west sky
        ((1024, -1056, -128), (1056, 1056, 640)),    # east sky
        ((-1024, -1056, -128), (1024, -1024, 640)),  # south sky
        ((-1024, 1024, -128), (1024, 1056, 640)),    # north sky
    ]
    for bmin, bmax in shell_boxes:
        vmf.brushes.append(_add_box(vmf, bmin, bmax, sky))

    # 2. Main courtyard floor (split around a recessed water basin at X: 128..512, Y: -320..320)
    floor_mat = "concrete/concretefloor001a"
    wall_mat = "concrete/concretewall001a"
    metal_mat = "metal/metalwall031a"

    vmf.brushes.extend(
        [
            _add_box(vmf, (-768, -768, -64), (128, 768, 0), floor_mat),       # west courtyard
            _add_box(vmf, (512, -768, -64), (768, 768, 0), floor_mat),        # east walkway
            _add_box(vmf, (128, -768, -64), (512, -320, 0), floor_mat),       # south of pool
            _add_box(vmf, (128, 320, -64), (512, 768, 0), floor_mat),         # north of pool
            _add_box(vmf, (128, -320, -96), (512, 320, -64), floor_mat),      # pool bottom
            # Perimeter parapet walls
            _add_box(vmf, (-768, -768, 0), (-736, 768, 128), wall_mat),
            _add_box(vmf, (736, -768, 0), (768, 768, 128), wall_mat),
            _add_box(vmf, (-736, -768, 0), (736, -736, 128), wall_mat),
            _add_box(vmf, (-736, 736, 0), (736, 768, 128), wall_mat),
        ]
    )

    # 3. Animated water basin (top surface dev/dev_water4, hidden faces nodraw)
    vmf.brushes.append(
        _add_box(vmf, (128, -320, -64), (512, 320, -8), "tools/toolsnodraw", top_mat="dev/dev_water4")
    )

    # 4. Indoor control bunker (X: -736..-256, Y: 256..736, Z: 0..224) with front doorway
    vmf.brushes.extend(
        [
            _add_box(vmf, (-736, 256, 208), (-256, 736, 240), wall_mat),      # bunker roof
            _add_box(vmf, (-288, 256, 0), (-256, 432, 208), metal_mat),       # east wall south jamb
            _add_box(vmf, (-288, 560, 0), (-256, 736, 208), metal_mat),       # east wall north jamb
            _add_box(vmf, (-288, 432, 128), (-256, 560, 208), metal_mat),     # doorway lintel
            _add_box(vmf, (-736, 256, 0), (-288, 288, 208), wall_mat),        # south wall
        ]
    )

    # 5. True 58-degree unwalkable double-sided Surf wedge (nz=0.53 < 0.70) + raised launch deck
    vmf.brushes.extend(
        [
            _add_surf_wedge(vmf, -416, 140, -592, -128, 0, 224, metal_mat),
            _add_box(vmf, (-544, -720, 192), (-288, -608, 224), floor_mat),  # raised launch deck
            _add_box(vmf, (-320, -112, 0), (-240, -32, 8), metal_mat),       # teleport pad plinth
        ]
    )
    vmf.create_ent(
        classname="info_teleport_destination",
        targetname="surf_start",
        origin="-416 -664 240",
        angles="0 90 0",
    )
    tp_ent = vmf.create_ent(
        classname="trigger_teleport",
        targetname="trig_surf_tp",
        target="surf_start",
        spawnflags="1",
    )
    tp_ent.solids.append(_add_box(vmf, (-320, -112, 8), (-240, -32, 72), "tools/toolstrigger"))

    # 6. Lighting + env_cubemap
    vmf.create_ent(
        classname="light_environment",
        origin="0 0 480",
        angles="0 45 0",
        pitch="-55",
        _light="255 245 225 600",
        _ambient="150 175 210 150",
    )
    vmf.create_ent(
        classname="light",
        origin="-512 496 176",
        _light="255 220 170 90",  # dim indoor S1 light -> boosted by cs2port!
    )
    vmf.create_ent(classname="env_cubemap", origin="0 0 96", cubemapsize="0")
    vmf.create_ent(classname="env_cubemap", origin="-512 496 96", cubemapsize="0")

    # 7. Player spawns (4 CT + 4 T)
    for i in range(4):
        vmf.create_ent(
            classname="info_player_counterterrorist",
            origin=f"{-128 + i * 64} -64 16",
            angles="0 0 0",
        )
        vmf.create_ent(
            classname="info_player_terrorist",
            origin=f"{-128 + i * 64} 128 16",
            angles="0 180 0",
        )

    # 8. ZE Audio (`ambient_generic`), HUD (`game_text`), Equip (`game_player_equip`), Filter
    vmf.create_ent(
        classname="ambient_generic",
        targetname="bgm_theme",
        origin="0 0 128",
        message="*cs2port_showcase/theme.wav",
        health="8",
        radius="1250",
        spawnflags="49",  # Play Everywhere + Start Silent
    )
    vmf.create_ent(
        classname="game_text",
        targetname="hud_welcome",
        origin="0 64 128",
        message="Welcome to cs2port Showcase (MIT/CC0)!",
        x="-1",
        y="0.22",
        color="120 220 255",
        holdtime="6",
        spawnflags="1",
    )
    vmf.create_ent(
        classname="game_text",
        targetname="hud_hold",
        origin="0 96 128",
        message="HOLD BUNKER GATE — 10 SECONDS!",
        x="-1",
        y="0.30",
        color="255 200 80",
        holdtime="5",
        spawnflags="1",
    )
    vmf.create_ent(
        classname="game_player_equip",
        targetname="equip_starter",
        origin="0 128 128",
        spawnflags="2",
        weapon_usp_silencer="1",
        item_kevlar="1",
    )
    vmf.create_ent(
        classname="filter_activator_team",
        targetname="filter_ct",
        origin="-64 128 128",
        filterteam="3",
        Negated="Allow entities that match criteria",
    )

    # 9. Sliding bunker gate (`func_door`) + interactive trigger (`trigger_once`)
    door_ent = vmf.create_ent(
        classname="func_door",
        targetname="gate_bunker",
        movedir="-90 0 0",
        speed="40",
        wait="-1",
    )
    door_ent.solids.append(_add_box(vmf, (-280, 432, 0), (-264, 560, 128), metal_mat))

    trig_ent = vmf.create_ent(
        classname="trigger_once",
        targetname="trig_hold",
        filtername="filter_ct",
        spawnflags="1",
    )
    trig_ent.solids.append(_add_box(vmf, (-240, 416, 0), (-144, 576, 128), "tools/toolstrigger"))
    trig_ent.outputs.extend(
        [
            Output("OnStartTouch", "hud_hold", "Display", "", delay=0.0),
            Output("OnStartTouch", "gate_bunker", "Open", "", delay=10.0),
            Output("OnStartTouch", "bgm_theme", "Volume", "0", delay=10.0),
            Output("OnStartTouch", "boss_core", "RunScriptCode", "StartShowcaseBoss()", delay=1.0),
        ]
    )

    # 10. Breakable VScript boss core (`func_breakable` with `vscripts`)
    boss_ent = vmf.create_ent(
        classname="func_breakable",
        targetname="boss_core",
        health="250",
        material="2",
        vscripts="cs2port_showcase/boss_demo.nut",
    )
    boss_ent.solids.append(_add_box(vmf, (-544, 464, 32), (-480, 528, 96), metal_mat))
    boss_ent.outputs.append(
        Output("OnHealthChanged", "boss_core", "RunScriptCode", "OnCoreDamaged()", delay=0.0)
    )

    # 11. Unparented `env_beam` (Start On) to verify CS2 server.dll NULL-parent crash guard!
    vmf.create_ent(classname="info_target", targetname="beam_start", origin="-240 432 96")
    vmf.create_ent(classname="info_target", targetname="beam_end", origin="-240 560 96")
    vmf.create_ent(
        classname="env_beam",
        targetname="showcase_beam",
        origin="-240 496 96",
        LightningStart="beam_start",
        LightningEnd="beam_end",
        rendercolor="255 64 64",
        renderamt="200",
        BoltWidth="2.0",
        texture="sprites/laserbeam.spr",
        spawnflags="1",
    )

    # 12. `logic_auto` startup sequence
    auto_ent = vmf.create_ent(classname="logic_auto", origin="0 0 160", spawnflags="1")
    auto_ent.outputs.extend(
        [
            Output("OnMapSpawn", "hud_welcome", "Display", "", delay=2.0),
            Output("OnMapSpawn", "bgm_theme", "PlaySound", "", delay=2.5),
            Output("OnMapSpawn", "equip_starter", "TriggerForAllPlayers", "", delay=1.0),
        ]
    )

    vmf_path.parent.mkdir(parents=True, exist_ok=True)
    with vmf_path.open("w", encoding="utf-8") as f:
        vmf.export(f)


def main() -> None:
    generate_showcase_vmf(OUT_DIR / "ze_cs2port_showcase.vmf")
    generate_cc0_wav(OUT_DIR / "sounds" / "cs2port_showcase" / "theme.wav")
    generate_showcase_vscript(
        OUT_DIR / "scripts" / "vscripts" / "cs2port_showcase" / "boss_demo.nut"
    )
    print(f"Generated original MIT/CC0 showcase map in {OUT_DIR}")


if __name__ == "__main__":
    main()
