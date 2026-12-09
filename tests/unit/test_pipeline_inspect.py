"""End-to-end M0 tests: Source 1 ingest -> audit passes -> IR JSON -> HTML report -> CLI."""

from pathlib import Path

from typer.testing import CliRunner

from cs2port.cli import app
from cs2port.frontends import ingest_source1_map
from cs2port.ir import MapProjectIR
from cs2port.passes import EntityAuditPass, LightingAssetAuditPass, PipelineRunner
from cs2port.report import render_html_report

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


def test_ze_map_full_audit_and_report(tmp_path: Path) -> None:
    vmf_path = FIXTURES / "ze_sample_boss.vmf"
    ir = ingest_source1_map(vmf_path)

    runner = PipelineRunner([EntityAuditPass(), LightingAssetAuditPass()])
    snap_dir = tmp_path / "stages"
    ir = runner.run(ir, snapshot_dir=snap_dir)

    # Per-stage JSON snapshots exist
    assert (snap_dir / "00_ingested_ir.json").exists()
    assert (snap_dir / "01_entity_audit.json").exists()
    assert (snap_dir / "02_lighting_asset_audit.json").exists()

    # Archetype & entity graph checks
    assert ir.meta.map_archetype == "ze"
    assert ir.entities.dangling_connection_count == 1
    assert ir.entities.ze_indicator_score > 0

    codes = {d.code for d in ir.diagnostics}
    assert "ENTITY_IO_DANGLING" in codes
    assert "ENTITY_ZE_GAME_UI" in codes
    assert "ENTITY_ZE_POINT_SERVERCOMMAND" in codes
    assert "ZE_SERVER_COMMAND_SAY" in codes
    assert "ENTITY_EXCLUDED_FUNC_ILLUSIONARY" in codes
    assert "MAT_TOOL_TEXTURES_EXCLUDED" in codes
    assert "VSCRIPT_HIGH_RISK" in codes
    assert "LIGHT_NO_SUN" in codes
    assert "LIGHT_NO_CUBEMAP" in codes

    # VScript static analysis checks
    assert len(ir.scripts) == 1
    script = ir.scripts[0]
    assert script.risk_level == "high"
    assert "NetProps" in script.detected_apis
    assert "SendToConsole" in script.detected_apis
    assert "StartBossFight" in script.detected_functions

    # Lighting probe auto-planned
    assert len(ir.lighting.generated_probes) == 1

    # IR JSON round-trip validation
    ir_file = tmp_path / "map_ir.json"
    ir.save_json(ir_file)
    reloaded = MapProjectIR.load_json(ir_file)
    assert reloaded.meta.map_name == "ze_sample_boss"
    assert len(reloaded.diagnostics) == len(ir.diagnostics)

    # HTML report output
    html_file = render_html_report(ir, tmp_path / "report.html")
    html_text = html_file.read_text(encoding="utf-8")
    assert "ze_sample_boss" in html_text
    assert "ENTITY_ZE_GAME_UI" in html_text
    assert "boss_ai.nut" in html_text


def test_competitive_map_baseline(tmp_path: Path) -> None:
    ir = ingest_source1_map(FIXTURES / "de_mini_comp.vmf")
    ir = PipelineRunner([EntityAuditPass(), LightingAssetAuditPass()]).run(ir)

    assert ir.meta.map_archetype == "competitive"
    assert ir.lighting.has_light_environment is True
    assert ir.lighting.sun_pitch == -55.0
    assert ir.lighting.cubemap_count == 1
    assert ir.entities.dangling_connection_count == 0
    assert ir.diagnostic_summary()["error"] == 0


def test_cli_doctor_and_inspect(tmp_path: Path) -> None:
    cli_runner = CliRunner()
    res_doc = cli_runner.invoke(app, ["doctor", "--json"])
    assert res_doc.exit_code == 0
    assert '"tier"' in res_doc.stdout

    out_dir = tmp_path / "cli_out"
    res_ins = cli_runner.invoke(
        app,
        [
            "inspect",
            str(FIXTURES / "ze_sample_boss.vmf"),
            "--out",
            str(out_dir),
            "--dump-stage-ir",
            "--no-cs2-index",
        ],
    )
    assert res_ins.exit_code == 0, res_ins.stdout
    assert (out_dir / "map_ir.json").exists()
    assert (out_dir / "report.html").exists()
    assert (out_dir / "stages" / "01_asset_resolve.json").exists()
    assert (out_dir / "stages" / "02_entity_audit.json").exists()


def test_real_bsp_regressions_sprite_junk_and_gmod_leftover(tmp_path: Path) -> None:
    """Guard against edge cases exposed by real ze_obj BSP maps."""
    from cs2port.frontends.source1 import classify_asset_kind

    assert classify_asset_kind("sp_hdr_0.vhv") == "compiled_junk"
    assert classify_asset_kind("maps/graphs/foo.ain") == "compiled_junk"
    assert classify_asset_kind("materials/maps/ze_test/c-1072_-4590_29.vtf") == "compiled_junk"
    assert classify_asset_kind("materials/maps/ze_test/cubemapdefault.hdr.vtf") == "compiled_junk"

    vmf_file = tmp_path / "ze_obj_regression.vmf"
    vmf_file.write_text(
        'versioninfo\n{\n  "editorversion" "400"\n}\n'
        'world\n{\n  "id" "1"\n  "classname" "worldspawn"\n}\n'
        'entity\n{\n  "id" "2"\n  "classname" "env_sprite"\n  "model" "sprites/light_glow03.vmt"\n}\n'
        'entity\n{\n  "id" "3"\n  "classname" "trigger_once"\n  "targetname" "t1"\n'
        '  connections\n  {\n'
        '    "OnTrigger" "zsmessage_human,message,Hold 20s,0,-1"\n'
        '    "OnTrigger" "zsmessage_human,message,Go!,20,-1"\n'
        '  }\n}\n',
        encoding="utf-8",
    )
    ir = ingest_source1_map(vmf_file)
    # env_sprite .vmt must be classified as material, never model
    assert ir.assets["materials/sprites/light_glow03.vmt"].kind == "material"
    assert all(a.kind != "model" for a in ir.assets.values())

    ir = PipelineRunner([EntityAuditPass(), LightingAssetAuditPass()]).run(ir)
    codes = [d.code for d in ir.diagnostics]
    assert "ZE_GMOD_ZS_LEFTOVER_IO" in codes
    # 2 dangling edges to same target collapse to 1 diagnostic card
    assert codes.count("ENTITY_IO_DANGLING") == 1
    assert ir.entities.dangling_connection_count == 2

