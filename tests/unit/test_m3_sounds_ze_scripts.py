"""Unit tests for M3.1 custom audio soundevents, M3.2 ZE bridge, and M3.3 VScript/Surf."""

from __future__ import annotations

from pathlib import Path

from cs2port.emitters.s1_vpk_extract import Source1VpkBank
from cs2port.emitters.sounds import (
    SoundEventSpec,
    export_sounds_and_soundevents,
    make_soundevent_name,
    render_soundevents_vsndevts,
    sanitize_sound_relpath,
)
from cs2port.emitters.vmap_patch import (
    patch_audio_entities_kv2,
    rewrite_soundevent_connections_kv2,
)
from cs2port.ir.models import EntityGraphIR, EntityNode, MapMeta, MapProjectIR


def test_sound_sanitization_and_vsndevts_rendering(tmp_path: Path) -> None:
    safe = sanitize_sound_relpath("#bgm/Blood Machines Theme - Carpenter Brut (Remix).mp3")
    assert safe == "sounds/bgm/blood_machines_theme_carpenter_brut_remix.mp3"
    ev_name = make_soundevent_name(safe)
    assert ev_name == "cs2port.bgm_blood_machines_theme_carpenter_brut_remix"

    kv3 = render_soundevents_vsndevts(
        [
            SoundEventSpec(
                event_name=ev_name,
                vsnd_rel="sounds/bgm/blood_machines_theme_carpenter_brut_remix.vsnd",
                source_rel=safe,
                play_everywhere=True,
                volume=0.85,
                pitch=1.0,
                mixgroup="Music",
            ),
            SoundEventSpec(
                event_name="cs2port.buttons_lever1",
                vsnd_rel="sounds/buttons/lever1.vsnd",
                source_rel="sounds/buttons/lever1.wav",
                play_everywhere=False,
                volume=1.0,
                pitch=1.0,
                radius=900.0,
                mixgroup="Amb_Common",
            ),
        ]
    )
    assert 'type = "csgo_mega"' in kv3
    assert 'mixgroup = "Music"' in kv3
    assert "use_distance_unfiltered_stereo_mapping_curve = true" in kv3
    assert "[ 900.0, 0.0," in kv3

    # Verify Tier 3 VPK stock audio export + soundevents_addon.vsndevts generation
    s1_dir = tmp_path / "csgo_legacy"
    (s1_dir / "sound" / "buttons").mkdir(parents=True)
    (s1_dir / "sound" / "buttons" / "lever1.wav").write_bytes(b"RIFF....WAVE")

    ir = MapProjectIR(
        meta=MapMeta(source_path="fake.vmf", source_format="vmf", map_name="test"),
        entities=EntityGraphIR(
            nodes=[
                EntityNode(
                    index=1,
                    classname="ambient_generic",
                    targetname="bgm1",
                    kv={
                        "message": "buttons/lever1.wav",
                        "spawnflags": "49",
                        "health": "8",
                        "pitch": "100",
                    },
                )
            ]
        ),
    )
    out_dir = tmp_path / "addon"
    summary = export_sounds_and_soundevents(
        tmp_path / "fake.vmf", ir, out_dir, s1_vpk_bank=Source1VpkBank([s1_dir])
    )
    assert summary.s1_vpk_sounds == 1
    assert summary.soundevents_rel == "soundevents/soundevents_addon.vsndevts"
    assert (out_dir / "sounds/buttons/lever1.wav").exists()
    assert (out_dir / "soundevents/soundevents_addon.vsndevts").exists()
    assert summary.message_to_event["sounds/buttons/lever1.vsnd"] == "cs2port.buttons_lever1"


def test_patch_audio_entities_and_soundevent_io_connections() -> None:
    audio_kv2 = (
        '"entity_properties" "EditGameClassProps"\n{\n'
        '\t"classname" "string" "ambient_generic"\n'
        '\t"targetname" "string" "bgm5"\n'
        '\t"message" "string" "sounds/bgm/blood machines theme - carpenter brut.vsnd"\n'
        '\t"spawnflags" "string" "49"\n'
        '\t"SourceEntityName" "string" ""\n'
        "}\n"
    )
    msg_map = {
        "sounds/bgm/blood machines theme - carpenter brut.vsnd": "cs2port.bgm_blood_machines_theme",
    }
    patched_audio, n_snd, targets = patch_audio_entities_kv2(audio_kv2, msg_map)
    assert n_snd == 1
    assert targets == {"bgm5"}
    assert '"classname" "string" "point_soundevent"' in patched_audio
    assert '"soundName" "string" "cs2port.bgm_blood_machines_theme"' in patched_audio
    assert '"startOnSpawn" "string" "0"' in patched_audio
    assert '"message"' not in patched_audio

    gp_kv2 = (
        '"DmeConnectionData"\n{\n'
        '\t"outputName" "string" "OnTrigger"\n'
        '\t"targetName" "string" "bgm5"\n'
        '\t"inputName" "string" "PlaySound"\n'
        '\t"overrideParam" "string" ""\n'
        "}\n"
        '"DmeConnectionData"\n{\n'
        '\t"outputName" "string" "OnTrigger"\n'
        '\t"targetName" "string" "bgm*"\n'
        '\t"inputName" "string" "Volume"\n'
        '\t"overrideParam" "string" "0"\n'
        "}\n"
    )
    patched_gp, n_io = rewrite_soundevent_connections_kv2(gp_kv2, targets)
    assert n_io == 2
    assert '"inputName" "string" "StartSound"' in patched_gp
    assert '"inputName" "string" "StopSound"' in patched_gp
    assert '"overrideParam" "string" "0"' not in patched_gp


def test_ze_bridge_exports_strict_ts_and_rewires_gameplay_vmap(tmp_path: Path) -> None:
    from cs2port.emitters.vmap_patch import patch_ze_bridge_kv2
    from cs2port.emitters.ze_bridge import export_ze_bridge
    from cs2port.ir.models import EntityConnection

    ir = MapProjectIR(
        meta=MapMeta(source_path="fake.vmf", source_format="vmf", map_name="ze_test"),
        entities=EntityGraphIR(
            nodes=[
                EntityNode(
                    index=1,
                    classname="game_text",
                    targetname="introtext1",
                    kv={"message": "6:10 PM", "holdtime": "7", "spawnflags": "1"},
                ),
                EntityNode(
                    index=2,
                    classname="game_player_equip",
                    targetname="give_rifles",
                    kv={"weapon_ak47": "1", "item_kevlar": "1"},
                ),
            ],
            connections=[
                EntityConnection(
                    src_index=0,
                    src_classname="logic_relay",
                    output="OnTrigger",
                    target="introtext1",
                    input="SetText",
                    param="Mission Accomplished",
                ),
                EntityConnection(
                    src_index=0,
                    src_classname="logic_relay",
                    output="OnTrigger",
                    target="introtext1",
                    input="Display",
                    param="",
                ),
            ],
        ),
    )

    addon_dir = tmp_path / "addon"
    bridge = export_ze_bridge(ir, addon_dir)
    assert bridge.enabled is True
    assert bridge.hud_xml_rel == "panorama/layout/custom_game/cs2port_hud.xml"
    assert bridge.hud_css_rel == "panorama/styles/custom_game/cs2port_hud.css"
    assert bridge.bridge_ts_rel == "maps/scripts/cs2port_ze_bridge.ts"
    assert bridge.bridge_js_rel == "maps/scripts/cs2port_ze_bridge.js"
    assert (addon_dir / bridge.hud_xml_rel).exists()
    assert (addon_dir / bridge.bridge_js_rel).exists()
    assert bridge.tsc_status in {"passed", "skipped"}
    assert bridge.display_key_by_target["introtext1"] == "display_introtext1"
    assert bridge.settext_key_by_pair["introtext1::Mission Accomplished"] == "settext_0"
    assert bridge.equip_key_by_target["give_rifles"] == "equip_0"

    sample_gp = (
        '"world" "CMapWorld"\n{\n\t"children" "element_array"\n\t[\n'
        '\t\t"CMapEntity"\n\t\t{\n\t\t\t"nodeID" "int" "10"\n'
        '\t\t\t"connectionsData" "element_array"\n\t\t\t[\n'
        '\t\t\t\t"DmeConnectionData"\n\t\t\t\t{\n'
        '\t\t\t\t\t"targetName" "string" "introtext1"\n'
        '\t\t\t\t\t"inputName" "string" "SetText"\n'
        '\t\t\t\t\t"overrideParam" "string" "Mission Accomplished"\n'
        "\t\t\t\t},\n"
        '\t\t\t\t"DmeConnectionData"\n\t\t\t\t{\n'
        '\t\t\t\t\t"targetName" "string" "introtext1"\n'
        '\t\t\t\t\t"inputName" "string" "Display"\n'
        '\t\t\t\t\t"overrideParam" "string" ""\n'
        "\t\t\t\t},\n"
        '\t\t\t\t"DmeConnectionData"\n\t\t\t\t{\n'
        '\t\t\t\t\t"targetName" "string" "give_rifles"\n'
        '\t\t\t\t\t"inputName" "string" "Use"\n'
        '\t\t\t\t\t"overrideParam" "string" ""\n'
        "\t\t\t\t}\n"
        "\t\t\t]\n\t\t}\n\t]\n}\n"
    )
    patched, n_ent, n_io = patch_ze_bridge_kv2(sample_gp, bridge, inject_entities=True)
    assert n_ent == 2
    assert n_io == 3
    assert '"classname" "string" "point_script"' in patched
    assert '"cs_script" "string" "maps/scripts/cs2port_ze_bridge.vjs"' in patched
    assert '"classname" "string" "custom_hud_layout"' in patched
    assert '"layout" "string" "panorama/layout/custom_game/cs2port_hud.vxml"' in patched
    assert '"overrideParam" "string" "settext_0"' in patched
    assert '"overrideParam" "string" "display_introtext1"' in patched
    assert '"overrideParam" "string" "equip_0"' in patched


def test_vscript_squirrel_to_strict_cs_script_ts_and_plugin_hook(tmp_path: Path) -> None:
    from cs2port.emitters.vscript_ts import export_vscripts_to_cs_script
    from cs2port.frontends import ingest_source1_map
    from cs2port.passes import EntityAuditPass, PipelineRunner
    from cs2port.plugins.base import VScriptTranslationRequest

    fixture_vmf = Path(__file__).resolve().parents[1] / "fixtures" / "ze_sample_boss.vmf"
    ir = PipelineRunner([EntityAuditPass()]).run(ingest_source1_map(fixture_vmf))
    assert len(ir.scripts) == 1

    out_dir = tmp_path / "vscript_out"
    res = export_vscripts_to_cs_script(fixture_vmf, ir, out_dir)
    assert len(res.scripts) == 1
    item = res.scripts[0]
    ts_text = (out_dir / item.ts_rel).read_text(encoding="utf-8")
    assert 'import { Console, Entities, Instance } from "cs_script/point_script";' in ts_text
    assert "export function StartBossFight" in ts_text
    assert "export function BossThink" in ts_text
    assert 'Console.ServerCommand("say >>> BOSS FIGHT STARTED <<<");' in ts_text
    assert 'Entities.FireInput({ name: "boss_thruster", input: "Activate"' in ts_text
    assert "boss?.SetHealth(BOSS_HP);" in ts_text
    assert 'Instance.OnScriptInput("StartBossFight"' in ts_text
    assert item.tsc_status in {"passed", "skipped"}
    assert ir.scripts[0].generated_ts_path == item.ts_rel

    # Verify optional translator plugin protocol + bounded tsc repair hook
    class _DummyPlugin:
        name = "dummy_test"

        def __init__(self) -> None:
            self.calls = 0

        def translate(self, request: VScriptTranslationRequest) -> str:
            self.calls += 1
            return request.deterministic_ts_draft + "\n// plugin-enhanced\n"

    plugin = _DummyPlugin()
    out_dir2 = tmp_path / "vscript_plugin"
    res2 = export_vscripts_to_cs_script(fixture_vmf, ir, out_dir2, translator_plugin=plugin)
    assert plugin.calls == 1
    assert "// plugin-enhanced" in (out_dir2 / res2.scripts[0].ts_rel).read_text(encoding="utf-8")


def test_surf_audit_pass_detects_missing_tp_dest_and_ramps(tmp_path: Path) -> None:
    from cs2port.passes import SurfAuditPass

    # Synthetic Surf VMF containing a 45-degree sloped ramp brush
    surf_vmf = tmp_path / "surf_mini.vmf"
    surf_vmf.write_text(
        """world
{
\t"id" "1"
\t"classname" "worldspawn"
\tsolid
\t{
\t\t"id" "2"
\t\tside { "id" "1" "plane" "(0 0 0) (128 0 0) (128 128 128)" "material" "DEV/DEV_MEASUREGENERIC01" }
\t\tside { "id" "2" "plane" "(0 0 0) (128 128 128) (0 128 128)" "material" "DEV/DEV_MEASUREGENERIC01" }
\t\tside { "id" "3" "plane" "(0 0 0) (0 128 0) (128 128 0)" "material" "TOOLS/TOOLSNODRAW" }
\t\tside { "id" "4" "plane" "(0 128 0) (0 128 128) (128 128 128)" "material" "TOOLS/TOOLSNODRAW" }
\t}
}
""",
        encoding="utf-8",
    )
    ir = MapProjectIR(
        meta=MapMeta(
            source_path=str(surf_vmf),
            source_format="vmf",
            map_name="surf_mini",
            map_archetype="surf_kz",
        ),
        entities=EntityGraphIR(
            nodes=[
                EntityNode(
                    index=1,
                    classname="trigger_teleport",
                    targetname="tp_fail",
                    kv={"target": "stage1_missing_dest"},
                ),
                EntityNode(
                    index=2,
                    classname="trigger_push",
                    targetname="boost1",
                    kv={"speed": "1200"},
                ),
                EntityNode(
                    index=3,
                    classname="trigger_gravity",
                    targetname="low_grav",
                    kv={"gravity": "0.5"},
                ),
            ]
        ),
    )
    audited = SurfAuditPass().run(ir)
    codes = {d.code for d in audited.diagnostics}
    assert "SURF_TELEPORT_MISSING_DEST" in codes
    assert "SURF_HIGH_SPEED_PUSH" in codes
    assert "SURF_TRIGGER_GRAVITY_REVIEW" in codes
    assert "SURF_RAMP_SEAM_ADVISORY" in codes
