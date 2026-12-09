"""Unit tests for M1: CS2 VPK asset resolution, heuristic PBR synthesis, and .vmat emission."""

from __future__ import annotations

from pathlib import Path

import numpy as np
from PIL import Image

from cs2port.emitters.materials import (
    infer_base_roughness,
    render_vmat_text,
    synthesize_normal_and_roughness,
)
from cs2port.env.vpk_index import Cs2AssetIndex
from cs2port.ir.models import AssetEntry, MapMeta, MapProjectIR, MaterialIR
from cs2port.passes.asset_resolve import AssetResolvePass


def test_asset_resolve_tiered_matching() -> None:
    index = Cs2AssetIndex(
        cs2_root="fake_cs2",
        materials=[
            "materials/concrete/concretefloor011a.vmat",
            "materials/ar_baggage/baggage_concrete_floor_01.vmat",
            "materials/ar_baggage/trim/metal_trim_clean_1.vmat",
            "materials/de_nuke/custom_wall_a.vmat",
            "materials/tools/toolsnodraw.vmat",
        ],
        models=[
            "models/props/cs_office/bookshelf1.vmdl",
            "models/props/de_vertigo/concretebags2.vmdl",
        ],
    )
    ir = MapProjectIR(
        meta=MapMeta(source_path="fake.bsp", source_format="bsp", map_name="ze_test"),
        assets={
            # 1. Exact material hit
            "materials/concrete/concretefloor011a.vmt": AssetEntry(
                path="materials/concrete/concretefloor011a.vmt", kind="material", origin="missing"
            ),
            # 2. Stem hit with _c17 suffix stripped
            "materials/concrete/concretefloor011a_c17.vmt": AssetEntry(
                path="materials/concrete/concretefloor011a_c17.vmt", kind="material", origin="missing"
            ),
            # 3. Semantic fallback hit (metal keyword)
            "materials/custom_hl2/rusty_metal_plate09.vmt": AssetEntry(
                path="materials/custom_hl2/rusty_metal_plate09.vmt", kind="material", origin="missing"
            ),
            # 4. Exact model hit
            "models/props/cs_office/bookshelf1.mdl": AssetEntry(
                path="models/props/cs_office/bookshelf1.mdl", kind="model", origin="missing"
            ),
            # 5. Prefix rewrite model hit (de_prodigy -> de_vertigo)
            "models/props/de_prodigy/concretebags2.mdl": AssetEntry(
                path="models/props/de_prodigy/concretebags2.mdl", kind="model", origin="missing"
            ),
            # 6. Unresolved HL2 model
            "models/props_c17/oildrum001.mdl": AssetEntry(
                path="models/props_c17/oildrum001.mdl", kind="model", origin="missing"
            ),
        },
        materials={
            "materials/concrete/concretefloor011a.vmt": MaterialIR(
                path="materials/concrete/concretefloor011a.vmt", origin="missing"
            ),
            "materials/concrete/concretefloor011a_c17.vmt": MaterialIR(
                path="materials/concrete/concretefloor011a_c17.vmt", origin="missing"
            ),
            "materials/custom_hl2/rusty_metal_plate09.vmt": MaterialIR(
                path="materials/custom_hl2/rusty_metal_plate09.vmt", origin="missing"
            ),
        },
    )

    out = AssetResolvePass(index).run(ir)
    assert out.assets["materials/concrete/concretefloor011a.vmt"].target_path == (
        "materials/concrete/concretefloor011a.vmat"
    )
    assert out.assets["materials/concrete/concretefloor011a_c17.vmt"].target_path == (
        "materials/concrete/concretefloor011a.vmat"
    )
    assert out.assets["materials/custom_hl2/rusty_metal_plate09.vmt"].target_path == (
        "materials/ar_baggage/trim/metal_trim_clean_1.vmat"
    )
    assert out.assets["models/props/cs_office/bookshelf1.mdl"].target_path == (
        "models/props/cs_office/bookshelf1.vmdl"
    )
    assert out.assets["models/props/de_prodigy/concretebags2.mdl"].target_path == (
        "models/props/de_vertigo/concretebags2.vmdl"
    )
    assert out.assets["models/props_c17/oildrum001.mdl"].strategy == "unresolved"


def test_asset_resolve_model_semantic_fallback_and_decals() -> None:
    index = Cs2AssetIndex(
        cs2_root="fake_cs2",
        materials=[
            "materials/decals/bloodstain_001.vmat",
            "materials/ar_baggage/baggage_concrete_floor_01.vmat",
        ],
        models=[
            "models/props/de_nuke/hr_nuke/nuke_forklift/nuke_forklift_base.vmdl",
            "models/props/coop_cementplant/coop_military_crate/coop_military_crate.vmdl",
        ],
    )
    ir = MapProjectIR(
        meta=MapMeta(source_path="fake.bsp", source_format="bsp", map_name="ze_test"),
        assets={
            "materials/decals/bloodstain_002.vmt": AssetEntry(
                path="materials/decals/bloodstain_002.vmt", kind="material", origin="missing"
            ),
            "models/props/cs_assault/forklift.mdl": AssetEntry(
                path="models/props/cs_assault/forklift.mdl", kind="model", origin="missing"
            ),
            "models/props_c17/mystery_prop_xyz.mdl": AssetEntry(
                path="models/props_c17/mystery_prop_xyz.mdl", kind="model", origin="missing"
            ),
        },
        materials={
            "materials/decals/bloodstain_002.vmt": MaterialIR(
                path="materials/decals/bloodstain_002.vmt", origin="missing"
            ),
        },
    )
    out = AssetResolvePass(index, allow_model_fallback=True).run(ir)
    assert out.assets["materials/decals/bloodstain_002.vmt"].target_path == (
        "materials/decals/bloodstain_001.vmat"
    )
    assert out.assets["models/props/cs_assault/forklift.mdl"].target_path == (
        "models/props/de_nuke/hr_nuke/nuke_forklift/nuke_forklift_base.vmdl"
    )
    assert out.assets["models/props_c17/mystery_prop_xyz.mdl"].target_path == (
        "models/props/coop_cementplant/coop_military_crate/coop_military_crate.vmdl"
    )


def test_synthesize_normal_and_roughness_and_vmat() -> None:
    arr = np.zeros((32, 32, 3), dtype=np.uint8)
    arr[:, 16:, :] = 200  # vertical step edge
    img = Image.fromarray(arr, mode="RGB")

    normal_img, rough_img = synthesize_normal_and_roughness(img, base_roughness=0.80)
    assert normal_img.size == (32, 32)
    assert normal_img.mode == "RGB"
    assert rough_img.size == (32, 32)
    assert rough_img.mode == "L"
    # Blue (Z) channel should always point outward (> 128)
    assert int(np.asarray(normal_img)[:, :, 2].min()) > 128

    assert infer_base_roughness("materials/glass/window01.vmt") < infer_base_roughness(
        "materials/concrete/wall01.vmt"
    )

    mat = MaterialIR(
        path="materials/custom/sign01.vmt",
        origin="pakfile",
        base_texture="custom/sign01",
        alpha_test=True,
        self_illum=True,
    )
    vmat = render_vmat_text(
        mat,
        color_tex="materials/custom/sign01.png",
        normal_tex="materials/custom/sign01_cs2port_normal.png",
        rough_tex="materials/custom/sign01_cs2port_rough.png",
        trans_tex="materials/custom/sign01_cs2port_trans.png",
    )
    assert 'shader "csgo_complex.vfx"' in vmat
    assert 'F_ALPHA_TEST "1"' in vmat
    assert 'g_flAlphaTestReference "0.500"' in vmat
    assert 'F_SELF_ILLUM "1"' in vmat
    assert 'TextureColor "materials/custom/sign01.png"' in vmat
    assert 'TextureNormal "materials/custom/sign01_cs2port_normal.png"' in vmat
    assert 'TextureRoughness "materials/custom/sign01_cs2port_rough.png"' in vmat
    assert 'TextureTranslucency "materials/custom/sign01_cs2port_trans.png"' in vmat


def test_ensure_translucency_mask_extracts_real_alpha_channel(tmp_path: Path) -> None:
    from cs2port.emitters.materials import ensure_translucency_mask

    # Dark wire pixels (RGB=25, Alpha=255) over transparent background (Alpha=0)
    rgba = np.zeros((16, 16, 4), dtype=np.uint8)
    rgba[:, 4:8, :3] = 25
    rgba[:, 4:8, 3] = 255
    png_path = tmp_path / "fence_alpha.png"
    Image.fromarray(rgba, mode="RGBA").save(png_path)

    mask_path = ensure_translucency_mask(png_path)
    assert mask_path is not None and mask_path.exists()
    mask_arr = np.asarray(Image.open(mask_path))
    assert mask_arr.ndim == 2
    assert int(mask_arr[:, 4:8].min()) == 255
    assert int(mask_arr[:, 0:4].max()) == 0


def test_vpk_index_cache_roundtrip(tmp_path: Path) -> None:
    idx = Cs2AssetIndex(
        cs2_root="D:/Steam/CS2",
        vpk_mtimes={"a.vpk": 123.0},
        materials=["materials/concrete/test.vmat"],
        models=["models/props/test.vmdl"],
    )
    cache = tmp_path / "idx.json"
    idx.save_cache(cache)
    loaded = Cs2AssetIndex.load_cache(cache)
    assert loaded is not None
    assert loaded.has_material("materials/concrete/test.vmat")
    assert loaded.has_model("models/props/test.vmdl")
