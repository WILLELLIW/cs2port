"""Unit tests for M2: VMF rewriting, top-level block restoration, and virtual gameinfo."""

from __future__ import annotations

from pathlib import Path

from srctools import Keyvalues
from srctools.vmf import VMF

from cs2port.emitters.models import write_virtual_gameinfo
from cs2port.env.vpk_index import Cs2AssetIndex
from cs2port.frontends import ingest_source1_map
from cs2port.passes import AssetResolvePass, EntityAuditPass, LightingAssetAuditPass, PipelineRunner
from cs2port.passes.vmf_rewrite import rewrite_vmf_for_cs2


def test_vmf_rewrite_remaps_materials_models_cleans_entities_and_adds_headers(
    tmp_path: Path,
) -> None:
    # Mimic BSPSource output: no versioninfo/viewsettings top-level blocks
    raw_vmf = tmp_path / "raw.vmf"
    raw_vmf.write_text(
        'world\n{\n  "id" "1"\n  "classname" "worldspawn"\n'
        '  solid\n  {\n    "id" "2"\n'
        '    side\n    {\n      "id" "3"\n'
        '      "plane" "(0 0 0) (0 64 0) (64 64 0)"\n'
        '      "material" "CONCRETE/OLD_WALL_MISSING"\n'
        '      "uaxis" "[1 0 0 0] 0.25"\n'
        '      "vaxis" "[0 -1 0 0] 0.25"\n'
        '    }\n  }\n}\n'
        'entity\n{\n  "id" "10"\n  "classname" "shadow_control"\n  "origin" "0 0 64"\n}\n'
        'entity\n{\n  "id" "11"\n  "classname" "func_illusionary"\n  "targetname" "fake1"\n}\n'
        'entity\n{\n  "id" "12"\n  "classname" "prop_static"\n'
        '  "model" "models/props/de_prodigy/concretebags2.mdl"\n  "origin" "32 32 16"\n}\n',
        encoding="utf-8",
    )

    idx = Cs2AssetIndex(
        cs2_root="fake",
        materials=["materials/concrete/concreteceiling001a.vmat"],
        models=["models/props/de_vertigo/concretebags2.vmdl"],
    )
    ir = ingest_source1_map(raw_vmf)
    ir = PipelineRunner([AssetResolvePass(idx), EntityAuditPass(), LightingAssetAuditPass()]).run(ir)

    clean_vmf = tmp_path / "clean.vmf"
    summary = rewrite_vmf_for_cs2(raw_vmf, clean_vmf, ir)

    assert summary.brush_sides_remapped == 1
    assert summary.models_remapped == 1
    assert summary.entities_removed == 1  # shadow_control removed
    assert summary.entities_converted == 1  # func_illusionary -> func_brush
    assert summary.injected_light_env is True
    assert summary.injected_cubemaps >= 1

    # Verify rewritten VMF starts with Hammer versioninfo required by CVMFtoVMAP
    clean_text = clean_vmf.read_text(encoding="utf-8")
    assert "versioninfo" in clean_text
    assert "viewsettings" in clean_text

    # Re-parse with srctools to ensure structural validity
    with clean_vmf.open("r", encoding="utf-8") as f:
        parsed = VMF.parse(Keyvalues.parse(f))
    assert parsed.brushes[0].sides[0].mat == "concrete/concreteceiling001a"
    classnames = [e["classname"] for e in parsed.entities]
    assert "shadow_control" not in classnames
    assert "func_illusionary" not in classnames
    assert "func_brush" in classnames
    assert "light_environment" in classnames
    assert "env_cubemap" in classnames
    prop = next(e for e in parsed.entities if e["classname"] == "prop_static")
    assert prop["model"] == "models/props/de_vertigo/concretebags2.mdl"


def test_write_virtual_gameinfo(tmp_path: Path) -> None:
    s1_csgo = tmp_path / "game" / "csgo"
    gi = write_virtual_gameinfo(s1_csgo)
    assert gi.exists()
    content = gi.read_text(encoding="utf-8")
    assert '"GameInfo"' in content
    assert "SteamAppId" in content


def test_patch_vmdl_missing_materials(tmp_path: Path) -> None:
    from cs2port.emitters.models import patch_vmdl_missing_materials

    # Create a custom local .vmat and a bare-ref .vmdl
    mat_dir = tmp_path / "materials" / "models" / "fort"
    mat_dir.mkdir(parents=True)
    (mat_dir / "barricade001.vmat").write_text("Layer0{}", encoding="utf-8")
    mdl_dir = tmp_path / "models" / "fort"
    mdl_dir.mkdir(parents=True)
    vmdl = mdl_dir / "barricade.vmdl"
    vmdl.write_text(
        '<!-- kv3 -->\n{\n\trootNode = \n\t{\n\t\t_class = "RootNode"\n'
        '\t\tchildren = \n\t\t[\n\t\t]\n\t}\n}\n',
        encoding="utf-8",
    )
    (mdl_dir / "barricade_refs.txt").write_text(
        'importfilelist\n{\n\t"file"\t"models/fort/barricade001.vmt"\n\t"file"\t"fence_alpha.vmt"\n}\n',
        encoding="utf-8",
    )

    idx = Cs2AssetIndex(
        cs2_root="fake",
        materials=["materials/cs_havana/metalfence007a.vmat"],
    )
    patched, remaps = patch_vmdl_missing_materials(tmp_path, ["models/fort/barricade.vmdl"], cs2_index=idx)
    assert patched == 1
    assert remaps == 2
    out_text = vmdl.read_text(encoding="utf-8")
    assert 'to = "materials/models/fort/barricade001.vmat"' in out_text
    assert 'to = "materials/cs_havana/metalfence007a.vmat"' in out_text


def test_write_addon_info(tmp_path: Path) -> None:
    from cs2port.emitters.map_import import write_addon_info, write_tour_config

    info = write_addon_info(tmp_path, "my_addon", "ze_obj_blackout_v1")
    assert info == tmp_path / "game" / "csgo_addons" / "my_addon" / "addoninfo.txt"
    text = info.read_text(encoding="utf-8")
    assert '"AddonInfo"' in text
    assert '"maps"\t"ze_obj_blackout_v1"' in text

    cfgs = write_tour_config(tmp_path, "my_addon", "ze_obj_blackout_v1", auto_load=True)
    assert len(cfgs) == 2
    assert (tmp_path / "game" / "csgo_addons" / "my_addon" / "cfg" / "cs2port_tour.cfg").exists()
    map_cfg = tmp_path / "game" / "csgo_addons" / "my_addon" / "cfg" / "maps" / "ze_obj_blackout_v1.cfg"
    assert map_cfg.exists()
    map_cfg_txt = map_cfg.read_text(encoding="utf-8")
    assert "mp_ignore_round_win_conditions 1" in map_cfg_txt
    assert "bind v noclip" in map_cfg_txt
    assert "mp_restartgame" not in map_cfg_txt


def test_vmap_lighting_and_multi_cluster_probe_patch() -> None:
    from cs2port.emitters.vmap_patch import (
        inject_global_light_probe_kv2,
        patch_lighting_kv2_text,
        select_cs2_sky_material,
    )
    from cs2port.ir.models import EntityGraphIR, EntityNode, LightingIR, MapMeta, MapProjectIR

    idx = Cs2AssetIndex(
        cs2_root="fake",
        materials=["materials/skybox/sky_overcast_01.vmat"],
    )
    ir = MapProjectIR(
        meta=MapMeta(source_path="fake.bsp", source_format="bsp", map_name="ze_obj_blackout_v1"),
        lighting=LightingIR(skybox_name="sky_borealis01"),
        entities=EntityGraphIR(
            nodes=[
                EntityNode(
                    index=0,
                    classname="info_player_counterterrorist",
                    origin=(-1700.0, -4000.0, -11480.0),
                ),
                EntityNode(index=1, classname="light", origin=(100.0, 200.0, -200.0)),
                EntityNode(index=2, classname="light", origin=(1200.0, 1400.0, 100.0)),
            ]
        ),
    )
    sky = select_cs2_sky_material(ir, idx)
    assert sky == "materials/skybox/sky_overcast_01.vmat"

    sample_lighting = (
        '"$prefix_element$"\n{\n\t"map_asset_references" "string_array" \n\t[\n'
        '\t\t"materials/tools_postprocess_volume.vmat"\n\t]\n}\n'
        '"entity_properties" "EditGameClassProps"\n{\n'
        '\t"classname" "string" "light_environment"\n'
        '\t"color" "string" "33 33 32"\n'
        '\t"brightness" "string" "0.176471"\n'
        '\t"directlight" "string" "1"\n'
        '\t"indirectlight" "string" "1"\n'
        '\t"skycolor" "string" "121 122 123"\n'
        '\t"skyintensity" "string" "0.078431"\n'
        '\t"skytexture" "string" ""\n'
        '}\n"hitNormal" "vector3" "0 0 1"\n"angles" "qangle" "7 155 0"\n'
        '"entity_properties" "EditGameClassProps"\n{\n'
        '\t"classname" "string" "env_sky"\n'
        '\t"targetname" "string" "default_sky"\n'
        '\t"skyname" "string" ""\n'
        '\t"brightnessscale" "string" "1.0"\n'
        '}\n'
    )
    patched = patch_lighting_kv2_text(sample_lighting, sky_vmat=sky)
    assert f'"{sky}"' in patched
    assert f'"skyname" "string" "{sky}"' in patched
    assert '"skytexture" "string" "default_sky"' in patched
    assert '"directlight" "string" "1"' in patched
    assert '"baked_light_indexing" "string" "1"' in patched
    assert '"indirectlight" "string" "1"' in patched
    assert '"brightness" "string" "1.5"' in patched
    assert '"angles" "qangle" "38 155 0"' in patched

    sample_cubemaps = (
        '"world" "CMapWorld"\n{\n\t"children" "element_array" \n\t[\n'
        '\t\t"CMapEntity"\n\t\t{\n'
        '\t\t\t"nodeID" "int" "2"\n'
        '\t\t\t"entity_properties" "EditGameClassProps"\n\t\t\t{\n'
        '\t\t\t\t"classname" "string" "env_combined_light_probe_volume"\n'
        '\t\t\t\t"box_mins" "string" "-5000 -12000 -1500"\n'
        '\t\t\t\t"box_maxs" "string" "5000 12000 1500"\n'
        '\t\t\t\t"indoor_outdoor_level" "string" "-2"\n'
        '\t\t\t\t"flood_fill" "string" "0"\n'
        '\t\t\t}\n\t\t}\n'
        '\t]\n}\n'
    )
    patched_cm, injected_cnt = inject_global_light_probe_kv2(sample_cubemaps, ir)
    assert injected_cnt >= 3  # >=2 local io=1 cells + 1 outdoor safety-net fallback
    assert '"box_mins" "string" "-5000 -12000 -1500"' not in patched_cm  # giant source1import LPV stripped
    assert "cs2port_global_light_probe_0" in patched_cm
    assert "cs2port_global_light_probe_1" in patched_cm
    assert "cs2port_global_light_probe_fallback" in patched_cm
    assert '"voxel_size" "string" "48.0"' in patched_cm
    assert '"voxel_size" "string" "108.0"' in patched_cm
    assert '"flood_fill" "string" "0"' in patched_cm
    assert '"voxelize" "string" "1"' in patched_cm
    assert '"indoor_outdoor_level" "string" "1"' in patched_cm
    assert '"indoor_outdoor_level" "string" "-2"' in patched_cm


def test_indoor_light_boost_and_water_model_overrides(tmp_path: Path) -> None:
    raw_vmf = tmp_path / "corridor.vmf"
    raw_vmf.write_text(
        'world\n{\n  "id" "1"\n  "classname" "worldspawn"\n'
        '  solid\n  {\n    "id" "2"\n'
        '    side\n    {\n      "id" "3"\n'
        '      "plane" "(0 0 0) (0 64 0) (64 64 0)"\n'
        '      "material" "DEV/DEV_WATER2_CHEAP"\n'
        '      "uaxis" "[1 0 0 0] 0.25"\n'
        '      "vaxis" "[0 -1 0 0] 0.25"\n'
        '    }\n  }\n}\n'
        'entity\n{\n  "id" "10"\n  "classname" "light"\n  "origin" "0 0 64"\n'
        '  "_light" "250 200 133 40"\n  "_fifty_percent_distance" "200"\n}\n'
        'entity\n{\n  "id" "11"\n  "classname" "light"\n  "origin" "100 0 64"\n'
        '  "_light" "255 255 255 300"\n}\n'
        'entity\n{\n  "id" "12"\n  "classname" "prop_static"\n'
        '  "model" "models/props_vehicles/flatnose_truck.mdl"\n  "origin" "32 32 16"\n}\n'
        'entity\n{\n  "id" "13"\n  "classname" "prop_static"\n'
        '  "model" "models/props/cs_assault/rustyrailing02.mdl"\n  "solid" "2"\n  "origin" "64 32 16"\n}\n'
        'entity\n{\n  "id" "14"\n  "classname" "func_breakable"\n  "material" "4"\n'
        '  "origin" "10 10 10"\n}\n'
        'entity\n{\n  "id" "15"\n  "classname" "func_breakable"\n  "material" "0"\n'
        '  "origin" "20 20 20"\n}\n',
        encoding="utf-8",
    )
    idx = Cs2AssetIndex(
        cs2_root="fake",
        materials=[
            "materials/dev/dev_water2_cheap.vmat",
            "materials/liquids/overpasswater.vmat",
        ],
        models=[
            "models/props_vehicles/flatnose_truck_wrecked.vmdl",
            "models/props/de_vertigo/railingstraight_128.vmdl",
        ],
    )
    ir = ingest_source1_map(raw_vmf)
    ir = PipelineRunner([AssetResolvePass(idx), EntityAuditPass(), LightingAssetAuditPass()]).run(ir)

    # Broken dev_water2_cheap must be intercepted even though CS2 ships a broken namesake .vmat
    assert ir.assets["materials/dev/dev_water2_cheap.vmt"].target_path == (
        "materials/liquids/overpasswater.vmat"
    )
    assert ir.assets["models/props_vehicles/flatnose_truck.mdl"].target_path == (
        "models/props_vehicles/flatnose_truck_wrecked.vmdl"
    )
    assert ir.assets["models/props/cs_assault/rustyrailing02.mdl"].target_path == (
        "models/props/de_vertigo/railingstraight_128.vmdl"
    )

    clean_vmf = tmp_path / "corridor_clean.vmf"
    summary = rewrite_vmf_for_cs2(raw_vmf, clean_vmf, ir, boost_indoor_lights=True)
    assert summary.indoor_lights_boosted == 1
    assert summary.props_solid_fixed == 1
    assert summary.breakable_lightmaps_fixed == 1  # opaque breakable only, not glass (material=0)

    with clean_vmf.open("r", encoding="utf-8") as f:
        parsed = VMF.parse(Keyvalues.parse(f))
    lights = [e for e in parsed.entities if e["classname"] == "light"]
    dim_light = next(e for e in lights if e["_light"].startswith("250 200 133"))
    bright_light = next(e for e in lights if e["_light"].startswith("255 255 255"))
    assert dim_light["_light"] == "250 200 133 96"
    assert dim_light["_fifty_percent_distance"] == "270"
    assert bright_light["_light"] == "255 255 255 300"
    railing = next(e for e in parsed.entities if "railingstraight" in e.get("model", ""))
    assert railing["solid"] == "6"
    opaque_brk = next(
        e for e in parsed.entities if e["classname"] == "func_breakable" and e["material"] == "4"
    )
    glass_brk = next(
        e for e in parsed.entities if e["classname"] == "func_breakable" and e["material"] == "0"
    )
    assert opaque_brk["lightmapstatic"] == "1"
    assert "lightmapstatic" not in glass_brk


def test_tier3_s1_vpk_bank_extracts_missing_model_and_material(tmp_path: Path) -> None:
    from cs2port.emitters.s1_vpk_extract import Source1VpkBank, extract_s1_vpk_assets
    from cs2port.ir.models import AssetEntry, MapMeta, MapProjectIR, MaterialIR

    # Create a mock Source 1 directory simulating extracted csgo_legacy/hl2 assets
    s1_dir = tmp_path / "mock_csgo_legacy"
    (s1_dir / "models" / "props_vehicles").mkdir(parents=True)
    (s1_dir / "models" / "props_vehicles" / "flatnose_truck.mdl").write_bytes(b"MOCK_MDL")
    (s1_dir / "models" / "props_vehicles" / "flatnose_truck.vvd").write_bytes(b"MOCK_VVD")
    (s1_dir / "models" / "props_vehicles" / "flatnose_truck.dx90.vtx").write_bytes(b"MOCK_VTX")
    (s1_dir / "materials" / "custom_s1").mkdir(parents=True)
    (s1_dir / "materials" / "custom_s1" / "brick01.vmt").write_text(
        '"LightmappedGeneric"\n{\n\t"$basetexture" "custom_s1/brick01"\n}\n',
        encoding="utf-8",
    )

    bank = Source1VpkBank([s1_dir])
    assert not bank.is_empty
    assert bank.has_file("models/props_vehicles/flatnose_truck.mdl")

    cs2_idx = Cs2AssetIndex(
        cs2_root="fake",
        materials=["materials/ar_baggage/baggage_concrete_floor_01.vmat"],
        models=["models/props_vehicles/flatnose_truck_wrecked.vmdl"],
    )
    ir = MapProjectIR(
        meta=MapMeta(source_path="fake.bsp", source_format="bsp", map_name="ze_tier3"),
        assets={
            "models/props_vehicles/flatnose_truck.mdl": AssetEntry(
                path="models/props_vehicles/flatnose_truck.mdl", kind="model", origin="missing"
            ),
            "materials/custom_s1/brick01.vmt": AssetEntry(
                path="materials/custom_s1/brick01.vmt", kind="material", origin="missing"
            ),
        },
        materials={
            "materials/custom_s1/brick01.vmt": MaterialIR(
                path="materials/custom_s1/brick01.vmt", origin="missing"
            ),
        },
    )

    # Tier 3 original in s1_bank must take priority over Tier 2 substitute!
    resolved = AssetResolvePass(cs2_idx, s1_vpk_bank=bank).run(ir)
    assert resolved.assets["models/props_vehicles/flatnose_truck.mdl"].origin == "csgo_vpk"
    assert resolved.assets["models/props_vehicles/flatnose_truck.mdl"].strategy == "convert_custom"
    assert resolved.assets["materials/custom_s1/brick01.vmt"].origin == "csgo_vpk"

    s1_stage = tmp_path / "stage_s1"
    addon_out = tmp_path / "addon_out"
    ex = extract_s1_vpk_assets(bank, resolved, s1_game_root=s1_stage, output_root=addon_out)
    assert ex.extracted_models == 1
    assert ex.extracted_model_files == 3  # .mdl + .vvd + .dx90.vtx
    assert ex.extracted_vmts == 1
    assert (s1_stage / "models" / "props_vehicles" / "flatnose_truck.mdl").exists()
    assert (s1_stage / "models" / "props_vehicles" / "flatnose_truck.vvd").exists()
    assert (addon_out / "materials" / "custom_s1" / "brick01.vmat").exists()


def test_tier3_backfills_missing_vtf_for_pakfile_material(tmp_path: Path) -> None:
    from PIL import Image
    from srctools.vtf import VTF

    from cs2port.emitters.s1_vpk_extract import Source1VpkBank, extract_s1_vpk_assets
    from cs2port.ir.models import MapMeta, MapProjectIR, MaterialIR

    # Create a real tiny 4x4 VTF inside mock CS:GO Legacy dir
    s1_dir = tmp_path / "csgo_legacy"
    vtf_path = s1_dir / "materials" / "nature" / "ground_grass01.vtf"
    vtf_path.parent.mkdir(parents=True)
    vtf = VTF(4, 4)
    vtf.get().copy_from(Image.new("RGBA", (4, 4), (60, 120, 40, 255)).tobytes())
    with vtf_path.open("wb") as f:
        vtf.save(f)

    # Simulate a pakfile material whose .vmat originally fell back to default_color.tga
    addon_out = tmp_path / "addon_out"
    old_vmat = addon_out / "materials" / "maps" / "test" / "blend_wvt_patch.vmat"
    old_vmat.parent.mkdir(parents=True)
    old_vmat.write_text('Layer0 { TextureColor "materials/default/default_color.tga" }', encoding="utf-8")

    ir = MapProjectIR(
        meta=MapMeta(source_path="fake.bsp", source_format="bsp", map_name="test"),
        materials={
            "materials/maps/test/blend_wvt_patch.vmt": MaterialIR(
                path="materials/maps/test/blend_wvt_patch.vmt",
                origin="pakfile",
                shader="LightmappedGeneric",
                base_texture="nature/ground_grass01",
            )
        },
    )
    bank = Source1VpkBank([s1_dir])
    ex = extract_s1_vpk_assets(bank, ir, s1_game_root=tmp_path / "stage", output_root=addon_out)
    assert ex.backfilled_pak_vmats == 1
    assert ex.converted_vtfs == 1
    assert (addon_out / "materials" / "nature" / "ground_grass01.png").exists()
    new_vmat = old_vmat.read_text(encoding="utf-8")
    assert 'TextureColor "materials/nature/ground_grass01.png"' in new_vmat
    assert "default_color.tga" not in new_vmat


def test_tier3_stages_reference_vmt_for_cs2_native_brush_uvs(tmp_path: Path) -> None:
    from PIL import Image
    from srctools.vtf import VTF

    from cs2port.emitters.s1_vpk_extract import Source1VpkBank, extract_s1_vpk_assets
    from cs2port.ir.models import AssetEntry, MapMeta, MapProjectIR

    s1_dir = tmp_path / "csgo_legacy"
    vmt_path = s1_dir / "materials" / "metal" / "metaldoor034a.vmt"
    vmt_path.parent.mkdir(parents=True)
    vmt_path.write_text(
        '"LightmappedGeneric"\n{\n\t"$basetexture" "metal/metaldoor034a"\n}\n',
        encoding="utf-8",
    )
    vtf_path = s1_dir / "materials" / "metal" / "metaldoor034a.vtf"
    vtf = VTF(4, 8)
    vtf.get().copy_from(Image.new("RGBA", (4, 8), (128, 128, 128, 255)).tobytes())
    with vtf_path.open("wb") as f:
        vtf.save(f)

    ir = MapProjectIR(
        meta=MapMeta(source_path="fake.bsp", source_format="bsp", map_name="test"),
        assets={
            "materials/metal/metaldoor034a.vmt": AssetEntry(
                path="materials/metal/metaldoor034a.vmt",
                kind="material",
                origin="missing",
                strategy="map_to_cs2_native",
                target_path="materials/metal/metaldoor034a.vmat",
            )
        },
    )
    s1_stage = tmp_path / "stage"
    addon_out = tmp_path / "addon_out"
    ex = extract_s1_vpk_assets(
        Source1VpkBank([s1_dir]), ir, s1_game_root=s1_stage, output_root=addon_out
    )
    assert ex.staged_reference_vmts == 1
    assert (s1_stage / "materials" / "metal" / "metaldoor034a.vmt").exists()
    assert (s1_stage / "materials" / "metal" / "metaldoor034a.vtf").exists()
    # Must NOT emit custom .vmat into addon_out so CS2 keeps its native high-res .vmat
    assert not (addon_out / "materials" / "metal" / "metaldoor034a.vmat").exists()


def test_patch_vmdl_upgrades_stale_generic_fallback_to_real_material(tmp_path: Path) -> None:
    from cs2port.emitters.models import patch_vmdl_missing_materials

    mat_dir = tmp_path / "materials" / "models" / "props_equipment"
    mat_dir.mkdir(parents=True)
    (mat_dir / "cargo_container01.vmat").write_text("Layer0{}", encoding="utf-8")

    mdl_dir = tmp_path / "models" / "props_equipment"
    mdl_dir.mkdir(parents=True)
    vmdl = mdl_dir / "cargo_container02.vmdl"
    vmdl.write_text(
        '<!-- kv3 -->\n{\n\trootNode = \n\t{\n\t\t_class = "RootNode"\n'
        '\t\tchildren = \n\t\t[\n\t\t\t{\n\t\t\t\t_class = "MaterialGroupList"\n'
        '\t\t\t\tchildren = \n\t\t\t\t[\n\t\t\t\t\t{\n\t\t\t\t\t\t_class = "DefaultMaterialGroup"\n'
        '\t\t\t\t\t\tremaps = \n\t\t\t\t\t\t[\n\t\t\t\t\t\t\t{\n'
        '\t\t\t\t\t\t\t\tfrom = "Cargo_container01.vmat"\n'
        '\t\t\t\t\t\t\t\tto = "materials/ar_baggage/trim/metal_trim_clean_1.vmat"\n'
        '\t\t\t\t\t\t\t},\n\t\t\t\t\t\t]\n\t\t\t\t\t},\n\t\t\t\t]\n\t\t\t},\n\t\t]\n\t}\n}\n',
        encoding="utf-8",
    )
    (mdl_dir / "cargo_container02_refs.txt").write_text(
        'importfilelist\n{\n\t"file"\t"Cargo_container01.vmt"\n}\n', encoding="utf-8"
    )

    patched, remaps = patch_vmdl_missing_materials(
        tmp_path, ["models/props_equipment/cargo_container02.vmdl"]
    )
    assert patched == 1
    assert remaps == 1
    out = vmdl.read_text(encoding="utf-8")
    assert 'to = "materials/models/props_equipment/cargo_container01.vmat"' in out
    assert "metal_trim_clean_1.vmat" not in out


def test_patch_environment_lights_fixes_nan_and_crushed_spots() -> None:
    from cs2port.emitters.vmap_patch import patch_environment_lights_kv2

    sample_env = (
        '"entity_properties" "EditGameClassProps"\n{\n'
        '\t"classname" "string" "light_omni2"\n'
        '\t"brightness" "string" "nan"\n'
        '\t"brightness_lumens" "string" "1000"\n'
        '\t"brightness_legacy" "string" "1"\n'
        '\t"range" "string" "48.000000"\n'
        '}\n"hitNormal" "vector3" "0 0 1"\n"origin" "vector3" "-430 -5620 16"\n'
        '"entity_properties" "EditGameClassProps"\n{\n'
        '\t"classname" "string" "light_barn"\n'
        '\t"brightness" "string" "-0.910156"\n'
        '\t"brightness_lumens" "string" "108"\n'
        '\t"brightness_legacy" "string" "0.53125"\n'
        '\t"range" "string" "255"\n'
        '\t"bouncescale" "string" "1.0"\n'
        '}\n"hitNormal" "vector3" "0 0 1"\n"origin" "vector3" "-430 -5620 26"\n'
        '"entity_properties" "EditGameClassProps"\n{\n'
        '\t"classname" "string" "light_omni2"\n'
        '\t"enabled" "string" "1"\n'
        '\t"color" "string" "255 0 0"\n'
        '\t"brightness" "string" "1.84375"\n'
        '\t"brightness_lumens" "string" "3589"\n'
        '\t"brightness_legacy" "string" "3.589"\n'
        '\t"range" "string" "3438"\n'
        '}\n"hitNormal" "vector3" "0 0 1"\n"origin" "vector3" "-3715 -1315 -1128"\n'
        '"entity_properties" "EditGameClassProps"\n{\n'
        '\t"classname" "string" "light_omni2"\n'
        '\t"enabled" "string" "1"\n'
        '\t"color" "string" "255 0 0"\n'
        '\t"brightness" "string" "nan"\n'
        '\t"brightness_lumens" "string" "1000"\n'
        '\t"brightness_legacy" "string" "1"\n'
        '\t"range" "string" "1598"\n'
        '}\n"hitNormal" "vector3" "0 0 1"\n"origin" "vector3" "-657 -4466 -36"\n'
        '"entity_properties" "EditGameClassProps"\n{\n'
        '\t"classname" "string" "light_omni2"\n'
        '\t"brightness" "string" "2.70312"\n'
        '\t"brightness_lumens" "string" "6512"\n'
        '\t"brightness_legacy" "string" "6.51172"\n'
        '\t"range" "string" "10694.96"\n'
        '}\n"hitNormal" "vector3" "0 0 1"\n"origin" "vector3" "4166 424 316"\n'
    )
    s1_lights = [
        ((-430.0, -5620.0, 16.0), "light", 1.0, 48.0, 0),
        ((-430.0, -5620.0, 26.0), "light_spot", 550.0, 256.0, 0),
        ((-3715.0, -1315.0, -1128.0), "light", 50.0, 0.0, 1),  # Initially Dark!
        ((-657.0, -4466.0, -36.0), "light", 5.0, 0.0, 0),  # Tiny red LED accent!
    ]
    patched, fixed = patch_environment_lights_kv2(sample_env, s1_lights=s1_lights)
    assert fixed == 4  # Broken omni + spot + initially-dark alarm + tiny red LED; healthy 6512 untouched
    assert '"nan"' not in patched
    assert '"enabled" "string" "0"' in patched  # laserlight disabled!
    assert '"brightness_lumens" "string" "600"' in patched  # tiny red LED kept localized!
    assert '"range" "string" "240.00"' in patched
    assert '"color" "string" "255 82 82"' in patched  # pure 255 0 0 softened for linear GI
    assert '"brightness_lumens" "string" "1600"' in patched
    assert '"range" "string" "360.00"' in patched
    assert '"brightness_lumens" "string" "950"' in patched
    assert '"range" "string" "640"' in patched
    assert '"bouncescale" "string" "1.4"' in patched
    assert '"brightness_lumens" "string" "6512"' in patched


def test_special_decal_additive_and_modulate_vmats() -> None:
    from cs2port.emitters.materials import render_vmat_text
    from cs2port.ir.models import MaterialIR

    add_mat = MaterialIR(
        path="materials/decals/cagelight_whitelight.vmt",
        shader="UnlitGeneric",
        origin="pakfile",
        params={"$additive": "1", "$decal": "1"},
    )
    add_vmat = render_vmat_text(
        add_mat,
        color_tex="materials/decals/cagelight_whitelight.png",
        normal_tex=None,
        rough_tex=None,
    )
    assert 'shader "csgo_unlitgeneric.vfx"' in add_vmat
    assert "F_BLEND_MODE 4" in add_vmat
    assert "F_UNLIT 1" in add_vmat
    assert "F_VERTEX_COLOR 1" in add_vmat
    assert "F_ADDITIVE_BLEND" not in add_vmat

    mod_mat = MaterialIR(
        path="materials/decals/bloodstain_002.vmt",
        shader="DecalModulate",
        origin="pakfile",
        params={"$decal": "1"},
    )
    mod_vmat = render_vmat_text(
        mod_mat,
        color_tex="materials/decals/bloodstain_002.png",
        normal_tex=None,
        rough_tex=None,
    )
    assert 'shader "csgo_decalmodulate.vfx"' in mod_vmat
    assert "F_OVERLAY 1" in mod_vmat

    ov_mat = MaterialIR(
        path="materials/decals/arrowlf.vmt",
        shader="LightmappedGeneric",
        origin="pakfile",
        translucent=True,
        params={"$decal": "1", "$translucent": "1"},
    )
    ov_vmat = render_vmat_text(
        ov_mat,
        color_tex="materials/decals/arrowlf.png",
        normal_tex=None,
        rough_tex=None,
        trans_tex="materials/decals/arrowlf_cs2port_trans.png",
    )
    assert 'shader "csgo_static_overlay.vfx"' in ov_vmat
    assert "F_BLEND_MODE 1" in ov_vmat
    assert 'TextureTranslucency "materials/decals/arrowlf_cs2port_trans.png"' in ov_vmat


def test_water_material_emits_animated_csgo_water_vfx(tmp_path: Path) -> None:
    from cs2port.emitters.materials import ensure_water_textures, render_vmat_text
    from cs2port.ir.models import MaterialIR

    norm, flow, noise = ensure_water_textures(tmp_path, None)
    assert (tmp_path / norm).exists()
    assert (tmp_path / flow).exists()
    assert (tmp_path / noise).exists()
    w_mat = MaterialIR(
        path="materials/dev/dev_water2_cheap.vmt",
        shader="Water",
        origin="csgo_vpk",
        is_water=True,
    )
    w_vmat = render_vmat_text(
        w_mat,
        color_tex=None,
        normal_tex=norm,
        rough_tex=None,
        water_flow_tex=flow,
        water_noise_tex=noise,
    )
    assert 'shader "csgo_water.vfx"' in w_vmat
    assert "F_FLOW_NORMALS 1" in w_vmat
    assert "F_FRESNEL 1" in w_vmat
    assert f'TextureFlow "{flow}"' in w_vmat
    assert 'g_flNormalUvScale "420.000"' in w_vmat
    assert 'g_flNormalFlowTimeIntervalInSeconds "1.000"' in w_vmat
    assert 'g_flNormalFlowUvScrollDistance "0.500"' in w_vmat
    assert 'g_vWaterFogColor "' in w_vmat
    assert 'mapbuilder.nonsolid "1"' in w_vmat
    assert 'mapbuilder.water "1"' in w_vmat
    assert 'PhysicsSurfaceProperties "water"' in w_vmat

    # Flat legacy Source 1 water normal (std < 12) must automatically fall back to cs2port ripples
    flat_rel = "materials/dev/water_normal.png"
    flat_abs = tmp_path / flat_rel
    flat_abs.parent.mkdir(parents=True, exist_ok=True)
    from PIL import Image
    Image.new("RGB", (32, 32), (128, 128, 255)).save(flat_abs)
    norm2, _, _ = ensure_water_textures(tmp_path, flat_rel)
    assert norm2 == "materials/_cs2port_water/cs2port_water_normal.png"

    w4_mat = MaterialIR(
        path="materials/dev/dev_water4.vmt",
        shader="Water",
        origin="csgo_vpk",
        is_water=True,
    )
    w4_vmat = render_vmat_text(w4_mat, color_tex=None, normal_tex=norm2, rough_tex=None)
    assert 'g_flNormalUvScale "420.000"' in w4_vmat


def test_broken_cs2_native_asset_falls_through_to_tier3_s1_bank(tmp_path: Path) -> None:
    from cs2port.emitters.s1_vpk_extract import Source1VpkBank
    from cs2port.ir.models import AssetEntry, MapMeta, MapProjectIR, MaterialIR

    s1_dir = tmp_path / "csgo_legacy"
    (s1_dir / "materials" / "effects").mkdir(parents=True)
    (s1_dir / "materials" / "effects" / "metaldoor017a.vmt").write_text(
        '"LightmappedGeneric" { "$basetexture" "metal/metaldoor017a" }', encoding="utf-8"
    )
    (s1_dir / "models" / "props_junk").mkdir(parents=True)
    (s1_dir / "models" / "props_junk" / "cinderblock01a_static.mdl").write_bytes(b"MDL")

    idx = Cs2AssetIndex(
        cs2_root="fake",
        materials=["materials/effects/metaldoor017a.vmat"],
        models=["models/props_junk/cinderblock01a_static.vmdl"],
    )
    # Mark both CS2 native entries unhealthy in the health cache
    idx._vmat_health_cache = {"materials/effects/metaldoor017a.vmat": False}
    idx._vmdl_health_cache = {"models/props_junk/cinderblock01a_static.vmdl": False}

    ir = MapProjectIR(
        meta=MapMeta(source_path="fake.bsp", source_format="bsp", map_name="test"),
        assets={
            "materials/effects/metaldoor017a.vmt": AssetEntry(
                path="materials/effects/metaldoor017a.vmt", kind="material", origin="missing"
            ),
            "models/props_junk/cinderblock01a_static.mdl": AssetEntry(
                path="models/props_junk/cinderblock01a_static.mdl", kind="model", origin="missing"
            ),
        },
        materials={
            "materials/effects/metaldoor017a.vmt": MaterialIR(
                path="materials/effects/metaldoor017a.vmt", origin="missing"
            )
        },
    )
    resolved = AssetResolvePass(idx, s1_vpk_bank=Source1VpkBank([s1_dir])).run(ir)
    assert resolved.assets["materials/effects/metaldoor017a.vmt"].origin == "csgo_vpk"
    assert resolved.assets["materials/effects/metaldoor017a.vmt"].strategy == "convert_custom"
    assert resolved.assets["models/props_junk/cinderblock01a_static.mdl"].origin == "csgo_vpk"
    assert resolved.assets["models/props_junk/cinderblock01a_static.mdl"].strategy == "convert_custom"


def test_default_idle_anim_patch_for_vmdl_and_prop_dynamic(tmp_path: Path) -> None:
    from cs2port.emitters.models import (
        discover_vmdl_default_idle_anims,
        patch_vmdl_missing_materials,
    )
    from cs2port.emitters.vmap_patch import patch_prop_dynamic_anims_kv2

    vmdl_rel = "models/props_mill/elevator01_cagedoor02.vmdl"
    vmdl_path = tmp_path / vmdl_rel
    vmdl_path.parent.mkdir(parents=True, exist_ok=True)
    vmdl_path.write_text(
        """{
\trootNode = {
\t\tchildren = [
\t\t\t{
\t\t\t\t_class = "AnimationList"
\t\t\t\tchildren = [
\t\t\t\t\t{
\t\t\t\t\t\t_class = "AnimFile"
\t\t\t\t\t\tname = "idle"
\t\t\t\t\t\tis_default_idle_anim = false
\t\t\t\t\t\tactivity_name = ""
\t\t\t\t\t\tlooping = true
\t\t\t\t\t},
\t\t\t\t\t{
\t\t\t\t\t\t_class = "AnimFile"
\t\t\t\t\t\tname = "open"
\t\t\t\t\t\tis_default_idle_anim = false
\t\t\t\t\t\tactivity_name = ""
\t\t\t\t\t\tlooping = false
\t\t\t\t\t},
\t\t\t\t]
\t\t\t},
\t\t]
\t}
}
""",
        encoding="utf-8",
    )

    patch_vmdl_missing_materials(tmp_path, [vmdl_rel])
    updated = vmdl_path.read_text(encoding="utf-8")
    assert "is_default_idle_anim = true" in updated
    assert 'activity_name = "ACT_IDLE"' in updated
    assert updated.count("is_default_idle_anim = true") == 1

    anims = discover_vmdl_default_idle_anims(tmp_path)
    assert anims[vmdl_rel] == ("idle", True)

    sample_env = (
        '"entity_properties" "EditGameClassProps"\n{\n'
        '\t"classname" "string" "prop_dynamic"\n'
        '\t"targetname" "string" "door_trap1"\n'
        '\t"model" "string" "models/props_mill/elevator01_cagedoor02.vmdl"\n'
        '\t"use_animgraph" "string" "1"\n'
        '\t"StartingAnim" "string" ""\n'
        '\t"StartingAnimationLoopMode" "string" "ANIM_LOOP_MODE_NOT_LOOPING"\n'
        '\t"IdleAnim" "string" ""\n'
        "}\n"
    )
    patched, count = patch_prop_dynamic_anims_kv2(sample_env, anims)
    assert count == 1
    assert '"use_animgraph" "string" "0"' in patched
    assert '"StartingAnim" "string" "idle"' in patched
    assert '"StartingAnimationLoopMode" "string" "ANIM_LOOP_MODE_LOOPING"' in patched
    assert '"IdleAnim" "string" ""' in patched


def test_patch_beam_entities_guards_null_parent_stack_overflow() -> None:
    from cs2port.emitters.vmap_patch import patch_beam_entities_kv2

    sample_gp = (
        '"world" "CMapWorld"\n{\n'
        '\t"children" "element_array" \n\t[\n'
        '\t\t"CMapEntity"\n\t\t{\n'
        '\t\t\t"nodeID" "int" "10"\n'
        '\t\t\t"entity_properties" "EditGameClassProps"\n\t\t\t{\n'
        '\t\t\t\t"classname" "string" "env_beam"\n'
        '\t\t\t\t"targetname" "string" "laser_10_beam"\n'
        '\t\t\t\t"LightningStart" "string" "laser_10_start"\n'
        '\t\t\t\t"LightningEnd" "string" "laser_10_end"\n'
        '\t\t\t\t"texture" "string" "sprites/laserbeam.spr"\n'
        "\t\t\t}\n\t\t},\n"
        '\t\t"CMapEntity"\n\t\t{\n'
        '\t\t\t"nodeID" "int" "11"\n'
        '\t\t\t"entity_properties" "EditGameClassProps"\n\t\t\t{\n'
        '\t\t\t\t"classname" "string" "env_laser"\n'
        '\t\t\t\t"targetname" "string" "laserfx"\n'
        '\t\t\t\t"parentname" "string" "laser_move"\n'
        '\t\t\t\t"LaserTarget" "string" "laser_end"\n'
        '\t\t\t\t"texture" "string" "sprites/lgtning.vmt"\n'
        "\t\t\t}\n\t\t}\n"
        "\t]\n}\n"
    )
    patched, count = patch_beam_entities_kv2(sample_gp)
    assert count == 2
    assert '"classname" "string" "info_target"' in patched
    assert '"targetname" "string" "cs2port_beam_anchor"' in patched
    assert '"parentname" "string" "[PR#]cs2port_beam_anchor"' in patched
    assert '"LightningStart" "string" "[PR#]laser_10_start"' in patched
    assert '"LightningEnd" "string" "[PR#]laser_10_end"' in patched
    assert '"parentname" "string" "[PR#]laser_move"' in patched
    assert '"LaserTarget" "string" "[PR#]laser_end"' in patched
    assert "sprites/lgtning.vmt" not in patched
    assert '"texture" "string" "materials/cable/cable.vmat"' in patched


def test_worldvertextransition_emits_dual_layer_csgo_environment_blend() -> None:
    from cs2port.emitters.materials import render_vmat_text
    from cs2port.ir.models import MaterialIR

    mat = MaterialIR(
        path="materials/desert/blendsandrock.vmt",
        shader="WorldVertexTransition",
        origin="pakfile",
        base_texture="desert/sand",
        bump_map="desert/sand_normal",
        params={"$basetexture2": "desert/rock", "$bumpmap2": "desert/rock_normal"},
    )
    vmat = render_vmat_text(
        mat,
        color_tex="materials/desert/sand.png",
        normal_tex="materials/desert/sand_normal.png",
        rough_tex="materials/desert/sand_cs2port_rough.png",
        color_tex2="materials/desert/rock.png",
        normal_tex2="materials/desert/rock_normal.png",
        rough_tex2="materials/desert/rock_cs2port_rough.png",
    )
    assert 'shader "csgo_environment_blend.vfx"' in vmat
    assert 'TextureColor1 "materials/desert/sand.png"' in vmat
    assert 'TextureColor2 "materials/desert/rock.png"' in vmat
    assert 'TextureNormal1 "materials/desert/sand_normal.png"' in vmat
    assert 'TextureNormal2 "materials/desert/rock_normal.png"' in vmat
    assert 'g_flBlendSoftness2 "0.500"' in vmat


def test_discover_phy_gib_models_extracts_normalized_paths() -> None:
    from cs2port.emitters.s1_vpk_extract import discover_phy_gib_models

    sample_phy = (
        b"\x00\x01binaryheader"
        b'break {"model" "props_junk/wood_crate001a_Chunk01" "fadetime" "20" }\n'
        b'break {"model" "gibs\\props_office\\computer_monitor01_p1" "fadetime" "0" }\n'
        b'break {"model" "props\\de_prodigy\\Wood_Pallet_Debris_01.mdl" "fadetime" "60" }\n'
    )
    gibs = discover_phy_gib_models(sample_phy)
    assert gibs == [
        "models/props_junk/wood_crate001a_chunk01.mdl",
        "models/gibs/props_office/computer_monitor01_p1.mdl",
        "models/props/de_prodigy/wood_pallet_debris_01.mdl",
    ]


def test_half_missing_worldvertextransition_falls_back_to_available_layer2() -> None:
    from cs2port.emitters.materials import render_vmat_text
    from cs2port.ir.models import MaterialIR

    mat = MaterialIR(
        path="materials/concrete/blendconcretestain_sho.vmt",
        shader="WorldVertexTransition",
        origin="pakfile",
        base_texture="concrete/missing_css_layer1",
        params={"$basetexture2": "concrete/concretewall059sho3"},
    )
    txt = render_vmat_text(
        mat,
        color_tex=None,
        normal_tex=None,
        rough_tex=None,
        color_tex2="materials/concrete/concretewall059sho3.png",
        normal_tex2="materials/concrete/concretewall059sho3_cs2port_normal.png",
        rough_tex2="materials/concrete/concretewall059sho3_cs2port_rough.png",
    )
    assert 'shader "csgo_complex.vfx"' in txt
    assert 'TextureColor "materials/concrete/concretewall059sho3.png"' in txt
    assert "default_color.tga" not in txt


def test_lightmapres_volume_particle_remap_and_surf_patches(tmp_path: Path) -> None:
    from cs2port.emitters.map_import import write_tour_config
    from cs2port.emitters.vmap_patch import (
        inject_lightmap_res_volumes_kv2,
        patch_particle_entities_kv2,
        patch_surf_entities_kv2,
    )
    from cs2port.ir.models import EntityGraphIR, EntityNode, MapMeta, MapProjectIR

    ir = MapProjectIR(
        meta=MapMeta(
            source_path="surf_test.bsp",
            source_format="bsp",
            map_name="surf_test",
            map_archetype="surf_kz",
        ),
        entities=EntityGraphIR(
            nodes=[
                EntityNode(index=0, classname="info_player_counterterrorist", origin=(0.0, 0.0, 64.0)),
                EntityNode(index=1, classname="light", origin=(512.0, 256.0, 192.0)),
            ]
        ),
    )

    sample_lighting = (
        '"$prefix_element$"\n{\n\t"map_asset_references" "string_array" \n\t[\n\t]\n}\n'
        '"world" "CMapWorld"\n{\n\t"children" "element_array" \n\t[\n\t]\n}\n'
    )
    patched_lm, n_vols = inject_lightmap_res_volumes_kv2(sample_lighting, ir)
    assert n_vols == 1
    assert '"materials/tools/toolslightmapres.vmat"' in patched_lm
    assert '"CMapMesh"' in patched_lm

    idx = Cs2AssetIndex(
        cs2_root="fake",
        particles=[
            "particles/explosions_fx/explosion_basic.vpcf",
            "particles/environment/water_drip_splash_01.vpcf",
            "particles/ambient_fx/ambient_sparks_glow.vpcf",
        ],
    )
    sample_env = (
        '"$prefix_element$"\n{\n\t"map_asset_references" "string_array" \n\t[\n\t]\n}\n'
        '"entity_properties" "EditGameClassProps"\n{\n'
        '\t"classname" "string" "info_particle_system"\n'
        '\t"effect_name" "string" "explosion_huge_g"\n'
        '}\n'
        '"entity_properties" "EditGameClassProps"\n{\n'
        '\t"classname" "string" "info_particle_system"\n'
        '\t"effect_name" "string" "custom_ze_magic_aura.pcf"\n'
        '}\n'
        '"entity_properties" "EditGameClassProps"\n{\n'
        '\t"classname" "string" "trigger_teleport"\n'
        '\t"target" "string" "stage1"\n'
        '\t"uselandmarkangles" "string" "1"\n'
        '}\n'
        '"smoothingAngle" "float" "40"\n'
    )
    patched_p, n_part = patch_particle_entities_kv2(sample_env, cs2_index=idx)
    assert n_part == 2
    assert '"effect_name" "string" "particles/explosions_fx/explosion_basic.vpcf"' in patched_p
    assert '"effect_name" "string" "particles/ambient_fx/ambient_sparks_glow.vpcf"' in patched_p

    patched_s, n_surf = patch_surf_entities_kv2(patched_p, is_surf_map=True)
    assert n_surf >= 2
    assert '"uselandmarkangles" "string" "0"' in patched_s
    assert '"CheckDestIfClearForPlayer" "string" "0"' in patched_s
    assert '"smoothingAngle" "float" "60"' in patched_s

    written_cfgs = write_tour_config(tmp_path, "cs2port_surf_test", "surf_test", is_surf=True)
    names = {p.name for p in written_cfgs}
    assert {"cs2port_tour.cfg", "cs2port_surf.cfg", "surf_test.cfg"} == names
    surf_txt = (tmp_path / "game/csgo_addons/cs2port_surf_test/cfg/maps/surf_test.cfg").read_text(
        encoding="utf-8"
    )
    assert "sv_airaccelerate 150" in surf_txt
    assert "mp_falldamage 0" in surf_txt


def test_3d_skybox_extract_kv2_patch_and_vis_flags(tmp_path: Path, monkeypatch: object) -> None:
    import subprocess

    from srctools import Keyvalues
    from srctools.vmf import VMF

    from cs2port.emitters.map_import import compile_vmap
    from cs2port.emitters.skybox3d import extract_3d_skybox_from_vmf
    from cs2port.emitters.vmap_patch import (
        inject_skybox_reference_kv2,
        patch_sky_camera_kv2,
        set_map_usage_type_kv2,
    )

    def _box_vmf_text(
        *,
        include_spawn_in_sky: bool = False,
    ) -> str:
        def _side(
            side_id: int,
            plane: str,
            mat: str,
            uaxis: str,
            vaxis: str,
        ) -> str:
            return (
                f'    side\n    {{\n      "id" "{side_id}"\n'
                f'      "plane" "{plane}"\n'
                f'      "material" "{mat}"\n'
                f'      "uaxis" "{uaxis}"\n'
                f'      "vaxis" "{vaxis}"\n    }}\n'
            )

        def _solid(
            sid: int, x0: int, y0: int, z0: int, x1: int, y1: int, z1: int, mat: str
        ) -> str:
            return (
                f'  solid\n  {{\n    "id" "{sid}"\n'
                + _side(
                    sid * 10 + 1,
                    f"({x0} {y1} {z1}) ({x1} {y1} {z1}) ({x1} {y0} {z1})",
                    mat,
                    "[1 0 0 0] 0.25",
                    "[0 -1 0 0] 0.25",
                )
                + _side(
                    sid * 10 + 2,
                    f"({x0} {y0} {z0}) ({x1} {y0} {z0}) ({x1} {y1} {z0})",
                    mat,
                    "[1 0 0 0] 0.25",
                    "[0 -1 0 0] 0.25",
                )
                + _side(
                    sid * 10 + 3,
                    f"({x0} {y1} {z1}) ({x0} {y0} {z1}) ({x0} {y0} {z0})",
                    mat,
                    "[0 1 0 0] 0.25",
                    "[0 0 -1 0] 0.25",
                )
                + _side(
                    sid * 10 + 4,
                    f"({x1} {y1} {z0}) ({x1} {y0} {z0}) ({x1} {y0} {z1})",
                    mat,
                    "[0 1 0 0] 0.25",
                    "[0 0 -1 0] 0.25",
                )
                + _side(
                    sid * 10 + 5,
                    f"({x1} {y1} {z1}) ({x0} {y1} {z1}) ({x0} {y1} {z0})",
                    mat,
                    "[1 0 0 0] 0.25",
                    "[0 0 -1 0] 0.25",
                )
                + _side(
                    sid * 10 + 6,
                    f"({x1} {y0} {z0}) ({x0} {y0} {z0}) ({x0} {y0} {z1})",
                    mat,
                    "[1 0 0 0] 0.25",
                    "[0 0 -1 0] 0.25",
                )
                + "  }\n"
            )

        # 3 main-world room brushes + 2 isolated 3D skybox brushes around (5000, -8000, -1000)
        solids = (
            _solid(2, -512, -512, -32, 512, 512, 0, "CONCRETE/FLOOR")
            + _solid(3, -512, -512, 0, -496, 512, 256, "CONCRETE/WALL")
            + _solid(4, 496, -512, 0, 512, 512, 256, "CONCRETE/WALL")
            + _solid(5, 4500, -8500, -1100, 5500, -7500, -1080, "TOOLS/TOOLSSKYBOX")
            + _solid(6, 4500, -8500, -1080, 4520, -7500, -900, "TOOLS/TOOLSSKYBOX")
        )
        bad_spawn = (
            'entity\n{\n  "id" "99"\n  "classname" "info_player_terrorist"\n'
            '  "origin" "5050 -8000 -1040"\n}\n'
            if include_spawn_in_sky
            else ""
        )
        return (
            'world\n{\n  "id" "1"\n  "classname" "worldspawn"\n  "skyname" "sky_borealis01"\n'
            + solids
            + "}\n"
            + 'entity\n{\n  "id" "20"\n  "classname" "info_player_counterterrorist"\n'
            + '  "origin" "0 0 32"\n}\n'
            + 'entity\n{\n  "id" "21"\n  "classname" "light_environment"\n'
            + '  "origin" "0 0 200"\n  "angles" "0 135 0"\n  "pitch" "-45"\n}\n'
            + 'entity\n{\n  "id" "22"\n  "classname" "sky_camera"\n'
            + '  "origin" "5000 -8000 -1000"\n  "scale" "16"\n  "angles" "0 90 0"\n}\n'
            + 'entity\n{\n  "id" "23"\n  "classname" "prop_static"\n'
            + '  "model" "models/props_buildings/buildingskybox_002a.mdl"\n'
            + '  "origin" "5120 -7900 -1060"\n}\n'
            + bad_spawn
        )

    src_vmf = tmp_path / "map_in.vmf"
    main_out = tmp_path / "map_main.vmf"
    sky_out = tmp_path / "map_3dskybox.vmf"
    src_vmf.write_text(_box_vmf_text(include_spawn_in_sky=False), encoding="utf-8")

    summary = extract_3d_skybox_from_vmf(src_vmf, main_out, sky_out)
    assert summary.found is True
    assert summary.scale == 16
    assert summary.extracted_brushes == 2
    assert summary.extracted_entities == 2  # sky_camera + prop_static
    assert sky_out.exists()

    with main_out.open("r", encoding="utf-8") as f:
        parsed_main = VMF.parse(Keyvalues.parse(f))
    with sky_out.open("r", encoding="utf-8") as f:
        parsed_sky = VMF.parse(Keyvalues.parse(f))

    assert len(parsed_main.brushes) == 3
    assert len(parsed_sky.brushes) == 2
    assert not any(e["classname"] == "sky_camera" for e in parsed_main.entities)
    sky_cam = next(e for e in parsed_sky.entities if e["classname"] == "sky_camera")
    assert sky_cam["origin"] == "0 0 0"
    assert sky_cam["angles"] == "0 0 0"
    assert sky_cam["scale"] == "16"
    sky_prop = next(e for e in parsed_sky.entities if e["classname"] == "prop_static")
    assert sky_prop["origin"] == "120 100 -60"
    assert any(e["classname"] == "light_environment" for e in parsed_sky.entities)
    assert parsed_sky.spawn["skyname"] == "sky_borealis01"

    # Safety guard: abort when a playable spawn sits inside the 3D skybox bbox
    bad_src = tmp_path / "bad_in.vmf"
    bad_main = tmp_path / "bad_main.vmf"
    bad_sky = tmp_path / "bad_sky.vmf"
    bad_src.write_text(_box_vmf_text(include_spawn_in_sky=True), encoding="utf-8")
    bad_res = extract_3d_skybox_from_vmf(bad_src, bad_main, bad_sky)
    assert bad_res.found is False
    assert bad_res.skipped_reason is not None and "info_player_terrorist" in bad_res.skipped_reason
    assert not bad_sky.exists()

    # KV2 skybox_reference + mapUsageType + sky_camera editorOnly=0 patching
    sample_main_kv2 = (
        '"$prefix_element$"\n{\n\t"map_asset_references" "string_array" \n\t[\n'
        '\t\t"maps/prefabs/m/m_lighting_prefab.vmap"\n\t]\n}\n'
        '"world" "CMapWorld"\n{\n\t"mapUsageType" "string" "standard"\n'
        '\t"children" "element_array" \n\t[\n\t]\n}\n'
    )
    patched_main, injected = inject_skybox_reference_kv2(
        sample_main_kv2, target_vmap_rel="maps/m_3dskybox.vmap"
    )
    assert injected is True
    assert '"classname" "string" "skybox_reference"' in patched_main
    assert '"targetMapName" "string" "maps/m_3dskybox.vmap"' in patched_main
    assert '"worldGroupID" "string" "skyboxWorldGroup0"' in patched_main
    assert '"maps/m_3dskybox.vmap"' in patched_main
    # Idempotency check
    _, injected_again = inject_skybox_reference_kv2(
        patched_main, target_vmap_rel="maps/m_3dskybox.vmap"
    )
    assert injected_again is False

    sky_usage_kv2, changed_usage = set_map_usage_type_kv2(sample_main_kv2, "skybox")
    assert changed_usage is True
    assert '"mapUsageType" "string" "skybox"' in sky_usage_kv2

    sample_sky_cam_kv2 = (
        '"CMapEntity"\n{\n'
        '\t"entity_properties" "EditGameClassProps"\n\t{\n'
        '\t\t"classname" "string" "sky_camera"\n'
        '\t\t"scale" "string" "8"\n'
        '\t}\n'
        '\t"origin" "vector3" "12 34 56"\n'
        '\t"angles" "qangle" "10 20 0"\n'
        '\t"editorOnly" "bool" "1"\n'
        '}\n'
    )
    fixed_cam, n_cam = patch_sky_camera_kv2(sample_sky_cam_kv2, scale=16)
    assert n_cam == 1
    assert '"editorOnly" "bool" "0"' in fixed_cam
    assert '"origin" "vector3" "0 0 0"' in fixed_cam
    assert '"angles" "qangle" "0 0 0"' in fixed_cam
    assert '"scale" "string" "16"' in fixed_cam

    # Verify compile_vmap `-vis` defaults & overrides without invoking real CS2 compiler
    fake_rc = tmp_path / "resourcecompiler.exe"
    fake_rc.write_text("", encoding="utf-8")
    fake_vmap = tmp_path / "demo.vmap"
    fake_vmap.write_text("", encoding="utf-8")
    captured_cmds: list[list[str]] = []

    class _FakeProc:
        def __init__(self, cmd: list[str], **_kwargs: object) -> None:
            captured_cmds.append(list(cmd))
            self.stdout = iter(["ok\n"])

        def wait(self, timeout: int | None = None) -> int:
            _ = timeout
            return 0

    monkeypatch.setattr(subprocess, "Popen", _FakeProc)  # type: ignore[attr-defined]
    compile_vmap(fake_rc, fake_vmap, work_dir=tmp_path, preset="preview")
    compile_vmap(fake_rc, fake_vmap, work_dir=tmp_path, preset="fast")
    compile_vmap(fake_rc, fake_vmap, work_dir=tmp_path, preset="fast", vis=False)
    compile_vmap(fake_rc, fake_vmap, work_dir=tmp_path, preset="preview", vis=True)
    compile_vmap(fake_rc, fake_vmap, work_dir=tmp_path, preset="full")

    assert "-vis" not in captured_cmds[0]
    assert captured_cmds[1].count("-vis") == 1
    assert "-vis" not in captured_cmds[2]
    assert captured_cmds[3].count("-vis") == 1
    assert captured_cmds[4].count("-vis") == 1


def test_dark_rain_atmosphere_fog_precipitation_and_skybox_shell(tmp_path: Path) -> None:
    from cs2port.emitters.skybox3d import extract_3d_skybox_from_vmf
    from cs2port.emitters.vmap_patch import (
        FogSpec,
        extract_vmf_precipitations,
        inject_precipitation_particles_kv2,
        patch_lighting_kv2_text,
        resolve_atmosphere_profile,
        select_cs2_sky_material,
    )
    from cs2port.ir.models import EntityGraphIR, EntityNode, LightingIR, MapMeta, MapProjectIR

    def _box(sid: int, x0: int, y0: int, z0: int, x1: int, y1: int, z1: int, mat: str) -> str:
        def _s(i: int, p: str, u: str, v: str) -> str:
            return (
                f'    side\n    {{\n      "id" "{i}"\n'
                f'      "plane" "{p}"\n      "material" "{mat}"\n'
                f'      "uaxis" "{u}"\n      "vaxis" "{v}"\n    }}\n'
            )

        uv_xy = ("[1 0 0 0] 0.25", "[0 -1 0 0] 0.25")
        uv_yz = ("[0 1 0 0] 0.25", "[0 0 -1 0] 0.25")
        uv_xz = ("[1 0 0 0] 0.25", "[0 0 -1 0] 0.25")
        return (
            f'  solid\n  {{\n    "id" "{sid}"\n'
            + _s(sid * 10 + 1, f"({x0} {y1} {z1}) ({x1} {y1} {z1}) ({x1} {y0} {z1})", *uv_xy)
            + _s(sid * 10 + 2, f"({x0} {y0} {z0}) ({x1} {y0} {z0}) ({x1} {y1} {z0})", *uv_xy)
            + _s(sid * 10 + 3, f"({x0} {y1} {z1}) ({x0} {y0} {z1}) ({x0} {y0} {z0})", *uv_yz)
            + _s(sid * 10 + 4, f"({x1} {y1} {z0}) ({x1} {y0} {z0}) ({x1} {y0} {z1})", *uv_yz)
            + _s(sid * 10 + 5, f"({x1} {y1} {z1}) ({x0} {y1} {z1}) ({x0} {y1} {z0})", *uv_xz)
            + _s(sid * 10 + 6, f"({x1} {y0} {z0}) ({x0} {y0} {z0}) ({x0} {y0} {z1})", *uv_xz)
            + "  }\n"
        )

    # Simulate blackout: main room + distant large TOOLSSKYBOX chamber with tiny prop brush next to sky_camera
    raw_vmf = tmp_path / "ze_obj_blackout_test.vmf"
    raw_vmf.write_text(
        'world\n{\n  "id" "1"\n  "classname" "worldspawn"\n  "skyname" "italy"\n'
        + _box(2, -1000, -1000, -32, 1000, 1000, 0, "CONCRETE/FLOOR")
        + _box(3, -1000, -1000, 0, -984, 1000, 256, "CONCRETE/WALL")
        + _box(4, 984, -1000, 0, 1000, 1000, 256, "CONCRETE/WALL")
        + _box(5, -1000, 984, 0, 1000, 1000, 256, "CONCRETE/WALL")
        + _box(6, -1000, -1000, 0, 1000, -984, 256, "CONCRETE/WALL")
        # 3D skybox shell around (5000, 8000, -2100) + tiny floating brush right near sky_camera
        + _box(7, 4000, 7000, -1400, 6000, 9000, -1380, "TOOLS/TOOLSSKYBOX")
        + _box(8, 4000, 7000, -2600, 6000, 9000, -2580, "TOOLS/TOOLSSKYBOX")
        + _box(9, 4000, 7000, -2580, 4020, 9000, -1400, "TOOLS/TOOLSSKYBOX")
        + _box(10, 4950, 7950, -2140, 4960, 7990, -2130, "CONCRETE/ROCK")
        + "}\n"
        + 'entity\n{\n  "id" "20"\n  "classname" "light_environment"\n'
        + '  "origin" "0 0 200"\n  "_light" "33 33 32 45"\n  "_ambient" "121 122 123 20"\n}\n'
        + 'entity\n{\n  "id" "21"\n  "classname" "env_fog_controller"\n'
        + '  "origin" "0 0 128"\n  "fogenable" "1"\n  "fogcolor" "72 81 88"\n'
        + '  "fogstart" "1250"\n  "fogend" "4000"\n  "fogmaxdensity" "1"\n}\n'
        + 'entity\n{\n  "id" "22"\n  "classname" "sky_camera"\n'
        + '  "origin" "5000 8000 -2100"\n  "scale" "16"\n  "fogenable" "1"\n'
        + '  "fogcolor" "72 81 88"\n  "fogstart" "5000"\n  "fogend" "32500"\n}\n'
        + 'entity\n{\n  "id" "23"\n  "classname" "func_precipitation"\n'
        + '  "targetname" "rain"\n  "preciptype" "4"\n  "renderamt" "35"\n'
        + _box(24, -1000, -1000, 0, 1000, 1000, 640, "TOOLS/TOOLSTRIGGER")
        + "}\n",
        encoding="utf-8",
    )

    ir = MapProjectIR(
        meta=MapMeta(
            source_path=str(raw_vmf),
            source_format="vmf",
            map_name="ze_obj_blackout_test",
        ),
        lighting=LightingIR(skybox_name="italy"),
        entities=EntityGraphIR(
            nodes=[
                EntityNode(index=0, classname="info_player_counterterrorist", origin=(0.0, 0.0, 32.0)),
                EntityNode(index=1, classname="func_precipitation", origin=(0.0, 0.0, 320.0)),
            ]
        ),
    )

    # 1. Verify skybox3d shell seeding captures ALL 4 skybox brushes (not just tiny brush #10)
    sky3d = extract_3d_skybox_from_vmf(raw_vmf, tmp_path / "main.vmf", tmp_path / "sky.vmf")
    assert sky3d.found is True
    assert sky3d.extracted_brushes == 4

    # 2. Verify automatic dark_rain detection & sky_rain_night_01 selection despite skyname="italy"
    profile = resolve_atmosphere_profile(ir, raw_vmf=raw_vmf, atmosphere="auto")
    assert profile.mode == "dark_rain"
    assert profile.has_rain is True
    assert profile.fog is not None and profile.fog.enabled is True
    assert profile.fog.color == "72 81 88"

    idx = Cs2AssetIndex(
        cs2_root="fake",
        materials=[
            "materials/skybox/cs_italy_s2_skybox_2.vmat",
            "materials/skybox/sky_rain_night_01.vmat",
            "materials/skybox/sky_overcast_01.vmat",
        ],
        particles=[
            "particles/rain_fx/rain_sheet.vpcf",
            "particles/rain_fx/rain_volume.vpcf",
            "particles/rain_fx/snow_drift.vpcf",
        ],
    )
    assert (
        select_cs2_sky_material(ir, idx, atmosphere_mode=profile.mode)
        == "materials/skybox/sky_rain_night_01.vmat"
    )
    assert (
        resolve_atmosphere_profile(ir, raw_vmf=raw_vmf, atmosphere="daylight").mode
        == "daylight"
    )

    # 3. Verify dark_rain lighting + fog falloff fix (4.0 -> 1.15) + postprocess exposure lock
    sample_lighting = (
        '"$prefix_element$"\n{\n\t"map_asset_references" "string_array" \n\t[\n\t]\n}\n'
        '"world" "CMapWorld"\n{\n\t"children" "element_array" \n\t[\n'
        '\t\t"CMapEntity"\n\t\t{\n\t\t\t"nodeID" "int" "2"\n'
        '\t\t\t"entity_properties" "EditGameClassProps"\n\t\t\t{\n'
        '\t\t\t\t"classname" "string" "env_gradient_fog"\n'
        '\t\t\t\t"StartDisabled" "string" "1"\n'
        '\t\t\t\t"fogcolor" "string" "72 81 88"\n'
        '\t\t\t\t"fogfalloffexponent" "string" "4.000000"\n'
        "\t\t\t}\n\t\t},\n"
        '\t\t"CMapEntity"\n\t\t{\n\t\t\t"nodeID" "int" "3"\n'
        '\t\t\t"entity_properties" "EditGameClassProps"\n\t\t\t{\n'
        '\t\t\t\t"classname" "string" "light_environment"\n'
        '\t\t\t\t"color" "string" "33 33 32"\n'
        '\t\t\t\t"brightness" "string" "0.17"\n'
        '\t\t\t\t"directlight" "string" "1"\n'
        '\t\t\t\t"indirectlight" "string" "1"\n'
        '\t\t\t\t"skyintensity" "string" "0.08"\n'
        '\t\t\t\t"skytexture" "string" ""\n'
        '\t\t\t}\n\t\t\t"hitNormal" "vector3" "0 0 1"\n\t\t\t"angles" "qangle" "7 155 0"\n\t\t},\n'
        '\t\t"CMapEntity"\n\t\t{\n\t\t\t"nodeID" "int" "4"\n'
        '\t\t\t"entity_properties" "EditGameClassProps"\n\t\t\t{\n'
        '\t\t\t\t"classname" "string" "env_sky"\n'
        '\t\t\t\t"targetname" "string" "default_sky"\n'
        '\t\t\t\t"skyname" "string" ""\n'
        '\t\t\t\t"brightnessscale" "string" "1.0"\n'
        "\t\t\t}\n\t\t},\n"
        '\t\t"CMapEntity"\n\t\t{\n\t\t\t"nodeID" "int" "5"\n'
        '\t\t\t"entity_properties" "EditGameClassProps"\n\t\t\t{\n'
        '\t\t\t\t"classname" "string" "post_processing_volume"\n'
        '\t\t\t\t"minexposure" "string" "0.5"\n'
        '\t\t\t\t"maxexposure" "string" "1.25"\n'
        "\t\t\t}\n\t\t}\n\t]\n}\n"
    )
    patched = patch_lighting_kv2_text(
        sample_lighting,
        sky_vmat="materials/skybox/sky_rain_night_01.vmat",
        atmosphere_mode="dark_rain",
        fog_spec=FogSpec(enabled=True, color="72 81 88", start=1250.0, end=4000.0),
    )
    assert '"brightness" "string" "0.28"' in patched
    assert '"skyintensity" "string" "0.42"' in patched
    assert '"brightnessscale" "string" "0.55"' in patched
    assert '"fogfalloffexponent" "string" "1.15"' in patched
    assert '"StartDisabled" "string" "0"' in patched
    assert '"minexposure" "string" "0.75"' in patched
    assert '"maxexposure" "string" "0.95"' in patched
    assert '"angles" "qangle" "26 155 0"' in patched

    # 4. Verify func_precipitation -> addon-compiled cs2port_rain.vpcf + native info_map_parameters
    from cs2port.emitters.vmap_patch import inject_rain_map_parameters_kv2
    from cs2port.emitters.weather import RAIN_VPCF_REL, emit_weather_particles

    precips = extract_vmf_precipitations(raw_vmf)
    assert len(precips) == 1
    assert precips[0]["preciptype"] == 4

    addon_out = tmp_path / "addon_weather"
    written_vpcfs = emit_weather_particles(addon_out, precips)
    assert len(written_vpcfs) == 1
    assert written_vpcfs[0] == addon_out / RAIN_VPCF_REL
    rain_kv3 = written_vpcfs[0].read_text(encoding="utf-8")
    assert "format:vpcf66:version{326b1595-45e8-4004-aa5a-3e08655ff51f}" in rain_kv3
    assert '"C_OP_RenderTrails"' in rain_kv3
    assert '"C_INIT_CreateWithinBox"' in rain_kv3
    assert '"C_INIT_LifespanFromVelocity"' in rain_kv3
    assert 'resource:"materials/particle/rain_streak.vtex"' in rain_kv3
    assert "m_flSelfIllumAmount" in rain_kv3
    assert "VisibilityInputs" not in rain_kv3

    sample_env = (
        '"$prefix_element$"\n{\n\t"map_asset_references" "string_array" \n\t[\n\t]\n}\n'
        '"world" "CMapWorld"\n{\n\t"children" "element_array" \n\t[\n\t]\n}\n'
    )
    patched_env, n_weather = inject_precipitation_particles_kv2(
        sample_env,
        precips,
        ir=ir,
        cs2_index=idx,
        enhance_rain_volume=True,
    )
    assert n_weather >= 3
    assert f'"{RAIN_VPCF_REL}"' in patched_env
    assert '"particles/rain_fx/rain_sheet.vpcf"' not in patched_env
    assert '"start_active" "string" "1"' in patched_env
    assert '"snapshot_mesh" "string" "0"' in patched_env
    assert "cs2port_weather_0" in patched_env
    # Idempotency check
    _, n_again = inject_precipitation_particles_kv2(patched_env, precips, ir=ir, cs2_index=idx)
    assert n_again == 0

    patched_main, mp_ok = inject_rain_map_parameters_kv2(sample_env, rain_strength=1.0)
    assert mp_ok is True
    assert '"classname" "string" "info_map_parameters"' in patched_main
    assert '"raintracetoskyenabled" "string" "1"' in patched_main
    _, mp_again = inject_rain_map_parameters_kv2(patched_main, rain_strength=1.0)
    assert mp_again is False


def test_dangling_filtername_sanitizer_and_say_hud_bridge(tmp_path: Path) -> None:
    """Dangling Source 1 filternames are cleared and point_servercommand `say` bridges to HUD."""
    from cs2port.emitters.vmap_patch import patch_dangling_filters_kv2, patch_ze_bridge_kv2
    from cs2port.emitters.ze_bridge import export_ze_bridge

    raw_vmf = tmp_path / "filter_test.vmf"
    raw_vmf.write_text(
        """versioninfo { "editorversion" "400" }
world
{
    "id" "1"
    "classname" "worldspawn"
    "skyname" "italy"
}
entity
{
    "id" "2"
    "classname" "filter_activator_team"
    "targetname" "ct"
    "filterteam" "3"
    "Negated" "Allow entities that match criteria"
    "origin" "0 0 0"
}
entity
{
    "id" "3"
    "classname" "point_servercommand"
    "targetname" "text_command"
    "origin" "0 0 0"
}
entity
{
    "id" "4"
    "classname" "trigger_once"
    "filtername" "human_only"
    "spawnflags" "1"
    "origin" "-1041 -4474 -27"
    connections
    {
        "OnStartTouch" "text_command,Command,say The door will open in 40 seconds,0,1"
    }
}
entity
{
    "id" "5"
    "classname" "trigger_once"
    "filtername" "ct"
    "spawnflags" "1"
    "origin" "0 0 0"
}
""",
        encoding="utf-8",
    )

    ir = ingest_source1_map(raw_vmf)

    clean_vmf = tmp_path / "filter_test_clean.vmf"
    rw = rewrite_vmf_for_cs2(raw_vmf, clean_vmf, ir)
    assert rw.dangling_filters_cleared == 1
    clean_text = clean_vmf.read_text(encoding="utf-8")
    assert '"filtername" "human_only"' not in clean_text
    assert '"filtername" "ct"' in clean_text

    # KV2 sanitizer also catches dangling filtername / damagefilter while keeping valid & special refs
    kv2_sample = (
        '"entity_properties" "EditGameClassProps"\n{\n'
        '\t"classname" "string" "trigger_once"\n'
        '\t"filtername" "string" "human_only"\n'
        '\t"damagefilter" "string" "missing_dmg"\n'
        '}\n'
        '"entity_properties" "EditGameClassProps"\n{\n'
        '\t"classname" "string" "trigger_once"\n'
        '\t"filtername" "string" "ct"\n'
        '\t"damagefilter" "string" "!activator"\n'
        '}\n'
    )
    kv2_fixed, n_flt = patch_dangling_filters_kv2(kv2_sample, {"ct"})
    assert n_flt == 2
    assert '"filtername" "string" "human_only"' not in kv2_fixed
    assert '"damagefilter" "string" "missing_dmg"' not in kv2_fixed
    assert '"filtername" "string" "ct"' in kv2_fixed
    assert '"damagefilter" "string" "!activator"' in kv2_fixed

    # point_servercommand `say ...` bridges to cs2port_ze_script + CustomHudLayout
    # Pre-seed a stale .js to verify export_ze_bridge never keeps stale JS across TS5033 fallbacks!
    addon_dir = tmp_path / "addon_ze"
    stale_js = addon_dir / "maps" / "scripts" / "cs2port_ze_bridge.js"
    stale_js.parent.mkdir(parents=True, exist_ok=True)
    stale_js.write_text("// STALE_OLD_JS\n", encoding="utf-8")
    bridge = export_ze_bridge(ir, addon_dir)
    assert bridge.enabled is True
    assert len(bridge.say_actions) == 1
    assert bridge.say_actions[0].message == "The door will open in 40 seconds"
    assert bridge.hud_xml_rel is not None
    assert bridge.bridge_js_rel is not None
    ts_src = (addon_dir / bridge.bridge_ts_rel).read_text(encoding="utf-8")  # type: ignore[operator]
    js_src = (addon_dir / bridge.bridge_js_rel).read_text(encoding="utf-8")
    assert "STALE_OLD_JS" not in js_src
    assert '[PR#]${HUD_LAYOUT_NAME}' in ts_src
    assert '[PR#]${HUD_LAYOUT_NAME}' in js_src
    assert 'Entities.FindByClass("custom_hud_layout")' in js_src
    assert "Console.ServerCommand(say.rawParam)" in js_src
    assert "The door will open in 40 seconds" in js_src

    gp_kv2 = (
        '"world" "CMapWorld"\n{\n\t"children" "element_array" \n\t[\n\t]\n}\n'
        '"DmeConnectionData"\n{\n'
        '\t"outputName" "string" "OnStartTouch"\n'
        '\t"targetName" "string" "text_command"\n'
        '\t"inputName" "string" "Command"\n'
        '\t"overrideParam" "string" "say The door will open in 40 seconds"\n'
        '}\n'
    )
    gp_patched, n_ent, n_io = patch_ze_bridge_kv2(gp_kv2, bridge, inject_entities=True)
    assert n_ent == 2
    assert n_io == 1
    assert '"targetName" "string" "cs2port_ze_script"' in gp_patched
    assert '"inputName" "string" "RunScriptInput"' in gp_patched
    assert '"overrideParam" "string" "say_0"' in gp_patched


def test_strip_missing_door_damage_stage_models(tmp_path: Path) -> None:
    """Missing door_options damage1..damage6 models are stripped to prevent runtime ERROR doors."""
    from cs2port.emitters.models import patch_vmdl_missing_materials

    addon_root = tmp_path / "addon_door"
    door_vmdl = addon_root / "models" / "props_doors" / "doormainmetalsmall01.vmdl"
    door_vmdl.parent.mkdir(parents=True, exist_ok=True)
    # Create only DM02 so we verify existing stages are preserved while missing ones are stripped
    (addon_root / "models" / "props_doors" / "doormainmetalsmall01_dm02.vmdl").write_text(
        "// exists\n", encoding="utf-8"
    )
    door_vmdl.write_text(
        """{
\tgame_class = "door_options"
\tgame_keys =
\t{
\t\tdefaults =
\t\t{
\t\t\topen = "Doors.Metal.FullOpen1"
\t\t\tdamage1 = "Props_Doors\\\\DoorMainMetalSmall01_DM02"
\t\t\tdamage5 = "Props_Doors\\\\DoorMainMetalSmall01_DM06"
\t\t\tdamage6 = "Props_Doors\\\\DoorMainMetalSmall01_DM07"
\t\t}
\t}
}
""",
        encoding="utf-8",
    )

    patch_vmdl_missing_materials(addon_root, ["models/props_doors/doormainmetalsmall01.vmdl"])
    out = door_vmdl.read_text(encoding="utf-8")
    assert 'open = "Doors.Metal.FullOpen1"' in out
    assert "DoorMainMetalSmall01_DM02" in out
    assert "DoorMainMetalSmall01_DM06" not in out
    assert "DoorMainMetalSmall01_DM07" not in out


def test_playerclip_button_and_selfillum_alpha_mask_fixes(tmp_path: Path) -> None:
    """Verify playerclip buttons upgrade to toolsinvisible and self-illum extracts alpha masks."""
    from PIL import Image

    from cs2port.emitters.materials import ensure_self_illum_mask, render_vmat_text
    from cs2port.emitters.vmap_patch import patch_interactive_buttons_kv2
    from cs2port.ir.models import MaterialIR

    # 1. VMF rewriter upgrades toolsplayerclip func_button -> toolsinvisible
    raw_vmf = tmp_path / "btn_clip.vmf"
    raw_vmf.write_text(
        """versioninfo
{
    "editorversion" "400"
}
world
{
    "id" "1"
    "classname" "worldspawn"
    "skyname" "italy"
}
entity
{
    "id" "10"
    "classname" "func_button"
    "spawnflags" "1024"
    solid
    {
        "id" "11"
        side
        {
            "id" "12"
            "plane" "(0 0 0) (0 16 0) (16 16 0)"
            "material" "TOOLS/TOOLSPLAYERCLIP"
            "uaxis" "[1 0 0 0] 0.25"
            "vaxis" "[0 -1 0 0] 0.25"
        }
    }
}
""",
        encoding="utf-8",
    )
    ir = ingest_source1_map(raw_vmf)
    clean_vmf = tmp_path / "btn_clip_clean.vmf"
    rewrite_vmf_for_cs2(raw_vmf, clean_vmf, ir)
    clean_txt = clean_vmf.read_text(encoding="utf-8")
    assert "tools/toolsinvisible" in clean_txt.lower()
    assert "toolsplayerclip" not in clean_txt.lower()

    # 2. KV2 patcher fixes existing playerclip func_button + expands vertexData outward by +2u
    kv2 = (
        '"$prefix_element$"\n{\n\t"map_asset_references" "string_array" \n\t[\n\t]\n}\n'
        '"world" "CMapWorld"\n{\n\t"children" "element_array" \n\t[\n'
        '\t\t"CMapEntity"\n\t\t{\n'
        '\t\t\t"children" "element_array"\n\t\t\t[\n'
        '\t\t\t\t"CMapMesh"\n\t\t\t\t{\n'
        '\t\t\t\t\t"vertexData" "CDmePolygonMeshDataArray"\n\t\t\t\t\t{\n'
        '\t\t\t\t\t\t"data" "vector3_array"\n\t\t\t\t\t\t[\n'
        '\t\t\t\t\t\t\t"8 24.5 7",\n'
        '\t\t\t\t\t\t\t"-8 -24.5 -7"\n'
        '\t\t\t\t\t\t]\n\t\t\t\t\t}\n'
        '\t\t\t\t\t"materials" "string_array" [ "materials/tools/toolsplayerclip.vmat" ]\n'
        '\t\t\t\t\t"scales" "vector3" "1 1 1"\n'
        '\t\t\t\t}\n\t\t\t]\n'
        '\t\t\t"entity_properties" "EditGameClassProps"\n\t\t\t{\n'
        '\t\t\t\t"classname" "string" "func_button"\n'
        '\t\t\t}\n'
        '\t\t\t"scales" "vector3" "1 1 1"\n'
        '\t\t}\n\t]\n}\n'
    )
    patched_kv2, n_btn = patch_interactive_buttons_kv2(kv2)
    assert n_btn == 1
    assert '"materials/tools/toolsinvisible.vmat"' in patched_kv2
    assert "toolsplayerclip" not in patched_kv2
    assert '"10 26.5 9"' in patched_kv2
    assert '"-10 -26.5 -9"' in patched_kv2

    # 3. Self-illum mask: partial alpha extracts mask; opaque metal disables; opaque light stays on
    led_png = tmp_path / "desk_console1b.png"
    im_led = Image.new("RGBA", (8, 8), (180, 180, 160, 0))
    im_led.putpixel((2, 2), (255, 60, 60, 255))
    im_led.save(led_png)
    mask_p, allow_led = ensure_self_illum_mask(
        led_png, mat_path="materials/models/props/de_prodigy/desk_console1b.vmt"
    )
    assert allow_led is True and mask_p is not None and mask_p.name.endswith("_cs2port_selfillum.png")

    opaque_console = tmp_path / "desk_console2.png"
    Image.new("RGBA", (8, 8), (210, 210, 190, 255)).save(opaque_console)
    mask_c2, allow_c2 = ensure_self_illum_mask(
        opaque_console, mat_path="materials/models/props/de_prodigy/desk_console2.vmt"
    )
    assert allow_c2 is False and mask_c2 is None
    mat_c2 = MaterialIR(path="materials/models/props/de_prodigy/desk_console2.vmt", self_illum=True)
    vmat_c2 = render_vmat_text(
        mat_c2,
        color_tex="materials/models/props/de_prodigy/desk_console2.png",
        normal_tex=None,
        rough_tex=None,
        self_illum_tex=None,
        allow_self_illum=allow_c2,
    )
    assert "F_SELF_ILLUM" not in vmat_c2

    opaque_light = tmp_path / "white.png"
    Image.new("RGBA", (8, 8), (255, 255, 255, 255)).save(opaque_light)
    mask_lt, allow_lt = ensure_self_illum_mask(opaque_light, mat_path="materials/lights/white.vmt")
    assert allow_lt is True and mask_lt == opaque_light


def test_ze_bridge_moving_platform_carrier_strict_ts_and_fallback(tmp_path: Path) -> None:
    """Maps with moving platforms enable cs_script carrier even without game_text/say."""
    import shutil
    import subprocess

    from cs2port.emitters.vmap_patch import patch_ze_bridge_kv2
    from cs2port.emitters.ze_bridge import _strip_ts_types_fallback, export_ze_bridge
    from cs2port.ir.models import EntityGraphIR, EntityNode, MapMeta, MapProjectIR

    ir = MapProjectIR(
        meta=MapMeta(source_path="fake.bsp", source_format="bsp", map_name="ze_heli_test"),
        entities=EntityGraphIR(
            nodes=[
                EntityNode(
                    index=1,
                    classname="func_tracktrain",
                    targetname="Helicopter",
                    kv={"target": "boat_path_1", "startspeed": "160"},
                ),
                EntityNode(
                    index=2,
                    classname="func_movelinear",
                    targetname="elv_body",
                    kv={"movedir": "-90 0 0", "speed": "15"},
                ),
            ],
            connections=[],
        ),
    )

    addon_dir = tmp_path / "addon_carrier"
    bridge = export_ze_bridge(ir, addon_dir)
    assert bridge.enabled is True
    assert bridge.moving_platform_count == 2
    assert bridge.hud_xml_rel is None
    assert bridge.bridge_ts_rel == "maps/scripts/cs2port_ze_bridge.ts"
    assert bridge.bridge_js_rel == "maps/scripts/cs2port_ze_bridge.js"
    assert bridge.tsc_status in {"passed", "skipped"}

    ts_src = (addon_dir / bridge.bridge_ts_rel).read_text(encoding="utf-8")
    js_src = (addon_dir / bridge.bridge_js_rel).read_text(encoding="utf-8")
    fallback_js = _strip_ts_types_fallback(ts_src)
    for src in (ts_src, js_src, fallback_js):
        assert "ENABLE_PLATFORM_CARRY = true" in src
        assert "QueueAfterThinks(stepPlatformCarry)" in src
        assert "Instance.TracePlayer(" in src
        assert "pawn.Move(" in src
        assert "Instance.OnPlayerJump(" in src
        assert "cs2port_platform_debug" in src

    # Ensure deterministic fallback JS has valid ES2022 module syntax
    node_exe = shutil.which("node")
    if node_exe:
        chk = subprocess.run(
            [node_exe, "--input-type=module", "--check"],
            input=fallback_js,
            text=True,
            capture_output=True,
            check=False,
        )
        assert chk.returncode == 0, f"fallback JS syntax error: {chk.stderr}"

    gp_kv2 = '"world" "CMapWorld"\n{\n\t"children" "element_array" \n\t[\n\t]\n}\n'
    patched, n_ent, n_io = patch_ze_bridge_kv2(gp_kv2, bridge, inject_entities=True)
    assert n_ent == 1
    assert n_io == 0
    assert '"cs2port_ze_script"' in patched
    assert '"cs2port_hud_layout"' not in patched


def test_skybox_occluder_extraction_and_kv2_injection(tmp_path: Path) -> None:
    """Pure tools/toolsskybox brushes become CS2 toolsskybox_occluder CMapMeshes."""
    from srctools import Vec
    from srctools.vmf import VMF

    from cs2port.emitters.vmap_patch import extract_vmf_skybox_boxes, inject_skybox_occluders_kv2

    vmf = VMF()
    sky_prism = vmf.make_prism(Vec(-5000, 6400, -1000), Vec(2000, 6479, 500), mat="TOOLS/TOOLSSKYBOX")
    sky_prism.bottom.mat = "TOOLS/TOOLSNODRAW"
    vmf.add_brush(sky_prism.solid)

    # Horizontal ceiling cap should be skipped to keep Source 2 VIS3 outside flood-fill open
    sky_roof = vmf.make_prism(Vec(-5000, 6479, 500), Vec(2000, 12000, 564), mat="TOOLS/TOOLSSKYBOX")
    vmf.add_brush(sky_roof.solid)

    # Sloped/diagonal skybox roof (e.g. surf ramp ceiling) MUST be skipped so its AABB does not
    # bloat into a giant 3D sky_occluder cube swallowing the playable ramp below it.
    sloped_sky = vmf.make_prism(Vec(-11264, -1664, 15000), Vec(-5120, 1664, 15064), mat="TOOLS/TOOLSSKYBOX")
    for side in (sloped_sky.top, sloped_sky.bottom):
        side.planes = [
            Vec(p.x, p.y, p.z - (3600.0 if p.x > -8000 else 0.0)) for p in side.planes
        ]
    vmf.add_brush(sloped_sky.solid)

    mixed_prism = vmf.make_prism(Vec(0, 0, 0), Vec(100, 100, 100), mat="TOOLS/TOOLSSKYBOX")
    mixed_prism.top.mat = "CONCRETE/FLOOR01"
    vmf.add_brush(mixed_prism.solid)

    vmf_path = tmp_path / "sample_sky.vmf"
    with vmf_path.open("w", encoding="utf-8") as f:
        vmf.export(f)

    boxes = extract_vmf_skybox_boxes(vmf_path)
    # Mixed concrete+skybox brush is skipped; pure skybox curtain is kept
    assert len(boxes) == 1
    (cx, cy, cz), (hx, hy, hz) = boxes[0]
    assert abs(cx - (-1500.0)) < 1.0 and abs(cy - 6439.5) < 1.0 and abs(cz - (-250.0)) < 1.0
    assert abs(hx - 3500.0) < 1.0 and abs(hy - 39.5) < 1.0 and abs(hz - 750.0) < 1.0

    # Excluded 3D skybox region filters out matching brushes
    assert (
        extract_vmf_skybox_boxes(
            vmf_path, exclude_bbox=((-5100.0, 6300.0, -1100.0), (2100.0, 6600.0, 600.0))
        )
        == []
    )

    env_kv2 = (
        '"map_asset_references" "string_array"\n[\n]\n'
        '"world" "CMapWorld"\n{\n\t"children" "element_array"\n\t[\n\t]\n}\n'
    )
    patched, n_occ = inject_skybox_occluders_kv2(env_kv2, boxes)
    assert n_occ == 1
    assert '"materials/tools/toolsskybox_occluder.vmat"' in patched
    assert '"bakelighting" "bool" "0"' in patched
    assert '"disableShadows" "int" "1"' in patched
    assert '"physicsType" "string" "none"' in patched
    # Idempotent on second call
    patched2, n_occ2 = inject_skybox_occluders_kv2(patched, boxes)
    assert n_occ2 == 0 and patched2 == patched


def test_tour_cfg_avoids_buddha_red_x_and_glow_sprite_fallback(tmp_path: Path) -> None:
    """Tour cfg omits buddha (CS2 bug #4411 red X) and env_particle_glow remaps missing light_glow01."""
    from cs2port.emitters.map_import import write_tour_config
    from cs2port.emitters.vmap_patch import patch_particle_entities_kv2

    written = write_tour_config(tmp_path, "test_addon", "ze_test", auto_load=True)
    assert len(written) == 2
    for cfg in written:
        txt = cfg.read_text(encoding="utf-8")
        assert "buddha" not in txt
        assert "sv_falldamage_scale 0" in txt
        assert "sv_regeneration_force_on 1" in txt

    kv2 = (
        '"map_asset_references" "string_array"\n[\n'
        '\t\t"materials/sprites/light_glow01.vtex",\n'
        '\t\t"particles/cs2port_weather/cs2port_rain.vpcf"\n'
        ']\n'
        '"entity_properties" "EditGameClassProps"\n{\n'
        '\t"classname" "string" "info_particle_system"\n'
        '\t"effect_name" "string" "particles/cs2port_weather/cs2port_rain.vpcf"\n'
        '}\n'
        '"entity_properties" "EditGameClassProps"\n{\n'
        '\t"classname" "string" "env_particle_glow"\n'
        '\t"effect_textureOverride" "string" "materials/sprites/light_glow01.vtex"\n'
        '}\n'
    )
    patched, count = patch_particle_entities_kv2(kv2)
    assert count == 1
    assert '"particles/cs2port_weather/cs2port_rain.vpcf"' in patched
    assert '"materials/sprites/light_glow02.vtex"' in patched
    assert "materials/sprites/light_glow01.vtex" not in patched


def test_ambustion_gibs_propdata_alt_skin_beams_and_prop_physics(tmp_path: Path) -> None:
    """Verify BreakPieceExternal strip, prop_data base fix, alt skin, beam, and prop_physics."""
    from cs2port.emitters.models import patch_vmdl_missing_materials
    from cs2port.emitters.vmap_patch import (
        patch_beam_entities_kv2,
        patch_particle_entities_kv2,
        patch_prop_physics_kv2,
    )

    addon = tmp_path / "addon"
    (addon / "materials" / "models" / "props_pipes").mkdir(parents=True)
    (addon / "materials" / "models" / "props_pipes" / "vp1.vmat").write_text("// ok\n", encoding="utf-8")
    (addon / "models" / "props_office").mkdir(parents=True)
    (addon / "models" / "props_office" / "valid_gib.vmdl").write_text("// gib\n", encoding="utf-8")
    (addon / "models" / "props_office" / "no_pd.vmdl").write_text(
        '<!-- kv3 -->\n{ rootNode = { _class = "RootNode" children = [ ] } }\n',
        encoding="utf-8",
    )

    vmdl = addon / "models" / "props_office" / "monitor.vmdl"
    vmdl.write_text(
        '<!-- kv3 -->\n'
        '{\n'
        '\trootNode = {\n'
        '\t\t_class = "RootNode"\n'
        '\t\tchildren = [\n'
        '\t\t\t{\n'
        '\t\t\t\t_class = "MaterialGroupList"\n'
        '\t\t\t\tchildren = [\n'
        '\t\t\t\t\t{\n'
        '\t\t\t\t\t\t_class = "MaterialGroup"\n'
        '\t\t\t\t\t\tname = "1"\n'
        '\t\t\t\t\t\tremaps = [\n'
        '\t\t\t\t\t\t\t{\n'
        '\t\t\t\t\t\t\t\tfrom = "materials/models/props_pipes/vp1.vmat"\n'
        '\t\t\t\t\t\t\t\tto = "vp2.vmat"\n'
        '\t\t\t\t\t\t\t},\n'
        '\t\t\t\t\t\t]\n'
        '\t\t\t\t\t},\n'
        '\t\t\t\t]\n'
        '\t\t\t},\n'
        '\t\t\t{\n'
        '\t\t\t\t_class = "BreakPieceList"\n'
        '\t\t\t\tchildren = [\n'
        '\t\t\t\t\t{\n'
        '\t\t\t\t\t\t_class = "BreakPieceExternal"\n'
        '\t\t\t\t\t\tmodel = "models/gibs/props_office/computer_monitor01_p1.vmdl"\n'
        '\t\t\t\t\t},\n'
        '\t\t\t\t\t{\n'
        '\t\t\t\t\t\t_class = "BreakPieceExternal"\n'
        '\t\t\t\t\t\tmodel = "models/props_office/valid_gib.vmdl"\n'
        '\t\t\t\t\t},\n'
        '\t\t\t\t]\n'
        '\t\t\t},\n'
        '\t\t\t{\n'
        '\t\t\t\t_class = "GenericGameData"\n'
        '\t\t\t\tgame_class = "prop_data"\n'
        '\t\t\t\tgame_keys = {\n'
        '\t\t\t\t\tbase = "Wooden.LargeNoBreak"\n'
        '\t\t\t\t}\n'
        '\t\t\t},\n'
        '\t\t]\n'
        '\t}\n'
        '}\n',
        encoding="utf-8",
    )
    _, remaps = patch_vmdl_missing_materials(addon, ["models/props_office/monitor.vmdl"])
    assert remaps >= 1
    out_vmdl = vmdl.read_text(encoding="utf-8")
    assert "computer_monitor01_p1.vmdl" not in out_vmdl
    assert "models/props_office/valid_gib.vmdl" in out_vmdl
    assert 'base = "Wooden.Large"' in out_vmdl
    assert 'to = "vp2.vmat"' not in out_vmdl
    assert 'to = "materials/' in out_vmdl

    # Beam texture remaps: lgtning.vmt -> lightning.vmat, sprites/laserbeam.vmat -> cable.vmat
    beam_kv2 = (
        '"map_asset_references" "string_array"\n[\n'
        '\t\t"sprites/lgtning.vmt",\n'
        '\t\t"sprites/laserbeam.vmat"\n'
        ']\n'
        '"world" "CMapWorld"\n{\n\t"children" "element_array"\n\t[\n'
        '\t\t"entity_properties" "EditGameClassProps"\n\t\t{\n'
        '\t\t\t"classname" "string" "env_laser"\n'
        '\t\t\t"texture" "string" "sprites/lgtning.vmt"\n'
        '\t\t}\n'
        '\t\t"entity_properties" "EditGameClassProps"\n\t\t{\n'
        '\t\t\t"classname" "string" "env_beam"\n'
        '\t\t\t"texture" "string" "sprites/laserbeam.vmat"\n'
        '\t\t}\n'
        '\t]\n}\n'
    )
    patched_beam, n_b = patch_beam_entities_kv2(beam_kv2, addon_content_root=addon)
    assert n_b == 2
    assert '"materials/cable/lightning.vmat"' in patched_beam
    assert '"materials/cable/cable.vmat"' in patched_beam
    assert "sprites/lgtning.vmt" not in patched_beam
    assert "sprites/laserbeam.vmat" not in patched_beam

    # Missing glow sprites glow08 & physcannon_blueflare1
    glow_kv2 = (
        '"map_asset_references" "string_array"\n[\n]\n'
        '"entity_properties" "EditGameClassProps"\n{\n'
        '\t"classname" "string" "env_particle_glow"\n'
        '\t"effect_textureOverride" "string" "materials/sprites/glow08.vtex"\n'
        '}\n'
        '"entity_properties" "EditGameClassProps"\n{\n'
        '\t"classname" "string" "env_particle_glow"\n'
        '\t"effect_textureOverride" "string" "materials/sprites/physcannon_blueflare1.vtex"\n'
        '}\n'
    )
    patched_glow, n_g = patch_particle_entities_kv2(glow_kv2)
    assert n_g == 2
    assert '"materials/sprites/glow07.vtex"' in patched_glow
    assert '"materials/sprites/light_glow02.vtex"' in patched_glow

    # prop_physics without prop_data upgrades to prop_physics_override; with prop_data stays prop_physics
    phys_kv2 = (
        '"entity_properties" "EditGameClassProps"\n{\n'
        '\t"classname" "string" "prop_physics"\n'
        '\t"model" "string" "models/props_office/no_pd.vmdl"\n'
        '}\n'
        '"entity_properties" "EditGameClassProps"\n{\n'
        '\t"classname" "string" "prop_physics"\n'
        '\t"model" "string" "models/props_office/monitor.vmdl"\n'
        '}\n'
    )
    patched_phys, n_p = patch_prop_physics_kv2(phys_kv2, addon_content_root=addon)
    assert n_p == 1
    assert patched_phys.count('"classname" "string" "prop_physics_override"') == 1
    assert patched_phys.count('"classname" "string" "prop_physics"') == 1

    # VIS3 auto-guard skips open Surf/KZ and >4e12 u^3 cavities while honoring explicit --vis
    from cs2port.emitters.map_import import decide_compile_vis

    use_vis, reason = decide_compile_vis(preset="fast", vis_override=None, map_archetype="surf_kz")
    assert not use_vis and reason is not None
    use_vis_big, reason_big = decide_compile_vis(
        preset="fast", vis_override=None, map_archetype="zombie_escape", world_volume=25.5e12
    )
    assert not use_vis_big and reason_big is not None
    use_vis_ok, _ = decide_compile_vis(
        preset="fast", vis_override=None, map_archetype="zombie_escape", world_volume=0.51e12
    )
    assert use_vis_ok
    use_vis_forced, _ = decide_compile_vis(preset="fast", vis_override=True, map_archetype="surf_kz")
    assert use_vis_forced


def test_translucent_glass_emissive_oidn_skybounce_and_lpv_anchors() -> None:
    """Verify translucent glass no-shadow, emissive EV, skybounce, and LPV anchor filtering."""
    from cs2port.emitters.materials import render_vmat_text
    from cs2port.emitters.vmap_patch import _compute_probe_clusters, patch_lighting_kv2_text
    from cs2port.ir.models import EntityGraphIR, EntityNode, MapMeta, MapProjectIR, MaterialIR

    # 1. Translucent glass gets F_DO_NOT_CAST_SHADOWS "1"; alpha_test fences do NOT
    glass_vmat = render_vmat_text(
        MaterialIR(path="materials/glass/glasswindow001a.vmt", translucent=True),
        color_tex="materials/glass/glasswindow001a.png",
        normal_tex=None,
        rough_tex=None,
        trans_tex="materials/glass/glasswindow001a_cs2port_trans.png",
    )
    assert 'F_TRANSLUCENT "1"' in glass_vmat
    assert 'F_DO_NOT_CAST_SHADOWS "1"' in glass_vmat

    fence_vmat = render_vmat_text(
        MaterialIR(path="materials/metal/fence01.vmt", alpha_test=True),
        color_tex="materials/metal/fence01.png",
        normal_tex=None,
        rough_tex=None,
        trans_tex="materials/metal/fence01_cs2port_trans.png",
    )
    assert 'F_ALPHA_TEST "1"' in fence_vmat
    assert "F_DO_NOT_CAST_SHADOWS" not in fence_vmat

    # 2. Light panels emit Valve EV brightness (3.000); regular props emit modest (1.000)
    light_vmat = render_vmat_text(
        MaterialIR(path="materials/lights/white001.vmt", shader="UnlitGeneric", self_illum=True),
        color_tex="materials/lights/white001.png",
        normal_tex=None,
        rough_tex=None,
        self_illum_tex="materials/lights/white001.png",
        allow_self_illum=True,
    )
    assert 'g_flSelfIllumAlbedoFactor "1.000"' in light_vmat
    assert 'g_flSelfIllumBrightness "3.000"' in light_vmat

    prop_vmat = render_vmat_text(
        MaterialIR(path="materials/models/props/panel.vmt", shader="VertexLitGeneric", self_illum=True),
        color_tex="materials/models/props/panel.png",
        normal_tex=None,
        rough_tex=None,
        self_illum_tex="materials/models/props/panel_cs2port_selfillum.png",
        allow_self_illum=True,
    )
    assert 'g_flSelfIllumBrightness "1.000"' in prop_vmat

    # 3. Daylight/overcast lighting patch populates zero skyambientbounce
    light_kv2 = (
        '"map_asset_references" "string_array"\n[\n]\n'
        '"entity_properties" "EditGameClassProps"\n{\n'
        '\t"classname" "string" "env_sky"\n'
        '\t"targetname" "string" "default_sky"\n'
        '\t"skyname" "string" ""\n'
        '\t"brightnessscale" "string" "1.0"\n'
        '\t"StartDisabled" "string" "0"\n'
        '}\n'
        '"entity_properties" "EditGameClassProps"\n{\n'
        '\t"classname" "string" "light_environment"\n'
        '\t"brightness" "string" "3.1"\n'
        '\t"skyintensity" "string" "1.6"\n'
        '\t"color" "string" "254 210 152"\n'
        '\t"skycolor" "string" "151 135 180"\n'
        '\t"skyambientbounce" "string" "0 0 0"\n'
        '\t"directlight" "string" "1"\n'
        '\t"indirectlight" "string" "1"\n'
        '\t"rendertocubemaps" "string" "1"\n'
        '}\n'
    )
    patched_day = patch_lighting_kv2_text(
        light_kv2, sky_vmat="materials/skybox/sky_de_dust2.vmat", atmosphere_mode="daylight"
    )
    assert '"skyambientbounce" "string" "110 120 135"' in patched_day
    patched_ov = patch_lighting_kv2_text(
        light_kv2, sky_vmat="materials/skybox/sky_de_dust2.vmat", atmosphere_mode="overcast"
    )
    assert '"skyambientbounce" "string" "90 100 115"' in patched_ov

    # 4. LPV cluster builder skips trigger_teleport fail-pits when real playable anchors exist
    ir = MapProjectIR(
        meta=MapMeta(source_path="surf.bsp", source_format="bsp", map_name="surf_test"),
        entities=EntityGraphIR(
            nodes=[
                EntityNode(index=1, classname="info_player_terrorist", origin=(-14000.0, 0.0, 12800.0)),
                EntityNode(index=2, classname="trigger_teleport", origin=(-4096.0, 1296.0, -8160.0)),
                EntityNode(index=3, classname="trigger_teleport", origin=(-4096.0, -1296.0, -8160.0)),
            ],
            connections=[],
        ),
    )
    clusters = _compute_probe_clusters(ir, include_outdoor_fallback=False)
    assert len(clusters) == 1
    assert abs(clusters[0][0][0] - (-14000.0)) < 1.0













