"""Tier 3 Source 1 VPK asset bank and on-demand extractor for CS:GO Legacy / HL2 / CS:S.

When a Source 1 map references stock CS:GO / HL2 models or materials that are absent from CS2,
this module extracts *only* the exact missing .mdl bundles (.mdl/.vvd/.vtx/.phy/.ani) and their
referenced .vmt/.vtf textures from mounted Source 1 VPK archives or loose game directories,
feeding them seamlessly into cs2port's existing PBR .vmat and cs_mdl_import.exe pipeline.
"""

from __future__ import annotations

import os
import re
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from pydantic import BaseModel, Field
from srctools.filesys import FileSystemChain, RawFileSystem, VPKFileSystem
from srctools.mdl import MDL_EXTS, Model

from cs2port.emitters.materials import (
    _convert_vtf_worker,
    _safe_rel_path,
    _tex_rel_to_png,
    ensure_self_illum_mask,
    ensure_translucency_mask,
    ensure_water_textures,
    infer_base_roughness,
    render_vmat_text,
)
from cs2port.frontends.source1 import _parse_vmt_text, normalize_asset_path
from cs2port.ir.models import MapProjectIR, MaterialIR
from cs2port.plugins.base import PbrEnhancerPlugin


class S1VpkExtractSummary(BaseModel):
    """Structured summary of Tier 3 on-demand Source 1 VPK extraction."""

    mounted_sources: list[str] = Field(default_factory=list)
    extracted_models: int = 0
    extracted_gib_models: int = 0
    extracted_model_files: int = 0
    extracted_vmts: int = 0
    extracted_vtfs: int = 0
    converted_vtfs: int = 0
    failed_vtfs: dict[str, str] = Field(default_factory=dict)
    synthesized_pbr_pairs: int = 0
    backfilled_pak_vmats: int = 0
    backfilled_pak_mdl_vmts: int = 0
    staged_reference_vmts: int = 0
    generated_vmats: list[str] = Field(default_factory=list)


class Source1VpkBank:
    """Mounted chain of Source 1 VPK archives (e.g. csgo/pak01_dir.vpk, hl2_misc_dir.vpk) & dirs."""

    def __init__(self, sources: list[Path]) -> None:
        self.chain = FileSystemChain()
        self.mounted_sources: list[str] = []
        self._model_vmt_stems: dict[str, list[str]] | None = None
        seen: set[Path] = set()

        for raw_src in sources:
            src = Path(raw_src).resolve()
            if not src.exists() or src in seen:
                continue
            seen.add(src)

            if src.is_file() and src.suffix.lower() == ".vpk":
                self._mount_vpk(src)
                continue

            if src.is_dir():
                # Mount loose directory first (overrides VPKs just like Source 1 search paths)
                self.chain.add_sys(RawFileSystem(str(src)))
                self.mounted_sources.append(str(src))

                # Discover *_dir.vpk in this directory and 1 level below (e.g. csgo/, hl2/, cstrike/)
                vpk_candidates = sorted(src.glob("*_dir.vpk"))
                for sub in sorted(src.iterdir()):
                    if sub.is_dir():
                        vpk_candidates.extend(sorted(sub.glob("*_dir.vpk")))
                for vpk_file in vpk_candidates:
                    vpk_res = vpk_file.resolve()
                    if vpk_res not in seen:
                        seen.add(vpk_res)
                        self._mount_vpk(vpk_res)

    def _mount_vpk(self, vpk_path: Path) -> None:
        try:
            # Skip header-only dedicated-server `*_dir.vpk` stubs whose `*_000.vpk` chunk is absent
            if vpk_path.name.lower().endswith("_dir.vpk") and vpk_path.stat().st_size > 1024:
                chunk0 = vpk_path.with_name(vpk_path.name[:-7] + "000.vpk")
                if not chunk0.is_file():
                    return
            self.chain.add_sys(VPKFileSystem(str(vpk_path)))
            self.mounted_sources.append(str(vpk_path))
        except Exception:  # noqa: BLE001 - ignore unreadable/corrupt VPK files cleanly
            pass

    @property
    def is_empty(self) -> bool:
        return len(self.mounted_sources) == 0

    def has_file(self, rel_path: str) -> bool:
        norm = normalize_asset_path(rel_path)
        return norm in self.chain

    def read_bytes(self, rel_path: str) -> bytes | None:
        norm = normalize_asset_path(rel_path)
        try:
            entry = self.chain[norm]
            with entry.open_bin() as f:
                return f.read()
        except (FileNotFoundError, KeyError, OSError):
            return None

    def discover_model_materials(self, mdl_rel_path: str) -> list[str]:
        """Parse a Source 1 .mdl inside the mounted bank and yield its referenced .vmt paths."""
        norm = normalize_asset_path(mdl_rel_path)
        if norm not in self.chain:
            return []
        try:
            mdl_obj = Model(self.chain, self.chain[norm])
            found: list[str] = []
            for mat_path in mdl_obj.iter_textures():
                m_norm = normalize_asset_path(mat_path)
                if not m_norm.startswith("materials/"):
                    m_norm = f"materials/{m_norm}"
                if not m_norm.endswith(".vmt"):
                    m_norm = f"{m_norm}.vmt"
                if m_norm not in found:
                    found.append(m_norm)
            return found
        except Exception:  # noqa: BLE001 - fallback to cs_mdl_import refs if MDL header is non-standard
            return []

    def get_model_vmt_stem_index(self) -> dict[str, list[str]]:
        """Lazily index all materials/models/**/*.vmt files in the bank by lowercase stem."""
        if self._model_vmt_stems is not None:
            return self._model_vmt_stems
        index: dict[str, list[str]] = {}
        try:
            for entry in self.chain.walk_folder("materials/models"):
                rel = normalize_asset_path(entry.path)
                if rel.endswith(".vmt"):
                    stem = Path(rel).stem.lower()
                    bucket = index.setdefault(stem, [])
                    if rel not in bucket:
                        bucket.append(rel)
        except (FileNotFoundError, KeyError, OSError):
            pass
        self._model_vmt_stems = index
        return index

    def resolve_local_mdl_missing_vmts(self, raw_root: Path, mdl_rel_path: str) -> list[str]:
        """Inspect a loose .mdl under raw_root and find any missing stock .vmts inside this bank.

        Handles BSP pakfile models (e.g. props_equipment/cargo_container02.mdl, props_pipes/*,
        props_fortifications/*) whose .mdl was packed into the BSP while its textures were left
        in stock CS:GO pak01_dir.vpk.
        """
        norm = normalize_asset_path(mdl_rel_path)
        mdl_abs = raw_root / norm
        if not mdl_abs.exists():
            return []
        try:
            raw_fs = RawFileSystem(str(raw_root))
            mdl_obj = Model(raw_fs, raw_fs[norm])
        except Exception:  # noqa: BLE001
            return []

        tex_names: list[str] = []
        for skin in mdl_obj.skins:
            for tex in skin:
                t_clean = str(tex).replace("\\", "/").strip()
                if t_clean and t_clean not in tex_names:
                    tex_names.append(t_clean)
        if not tex_names:
            return []

        cdmats = [str(cd).replace("\\", "/").strip("/") for cd in mdl_obj.cdmaterials]
        if "" not in cdmats:
            cdmats.append("")
        # Folder hint from the .mdl path (e.g. "props_equipment") to disambiguate stem collisions
        mdl_parts = [p.lower() for p in Path(norm).parent.parts if p.lower() != "models"]

        resolved: list[str] = []
        stem_index: dict[str, list[str]] | None = None

        for tex in tex_names:
            tex_low = tex.lower().lstrip("/")
            if tex_low.endswith(".vmt"):
                tex_low = tex_low[:-4]

            # 1. Check whether the pakfile already provides this VMT locally
            already_local = False
            exact_bank_hit: str | None = None
            for cd in cdmats:
                sub = f"{cd.lower()}/{tex_low}" if cd else tex_low
                sub = sub.lstrip("/")
                cand = sub if sub.startswith("materials/") else f"materials/{sub}"
                cand = f"{cand}.vmt"
                if (raw_root / _safe_rel_path(cand)).exists():
                    already_local = True
                    break
                if exact_bank_hit is None and self.has_file(cand):
                    exact_bank_hit = cand

            if already_local:
                continue
            if exact_bank_hit is not None:
                if exact_bank_hit not in resolved:
                    resolved.append(exact_bank_hit)
                continue

            # 2. Stem fallback across materials/models/** in the Source 1 VPK bank
            if stem_index is None:
                stem_index = self.get_model_vmt_stem_index()
            stem = Path(tex_low).stem.lower()
            candidates = stem_index.get(stem, [])
            if not candidates:
                continue
            chosen = candidates[0]
            if len(candidates) > 1 and mdl_parts:
                for cand in candidates:
                    if any(part in cand for part in mdl_parts):
                        chosen = cand
                        break
            if chosen not in resolved:
                resolved.append(chosen)

        return resolved


_PHY_BREAK_MODEL_RE = re.compile(rb'break\s*\{[^}]*"model"\s+"([^"]+)"', re.IGNORECASE)


def discover_phy_gib_models(phy_bytes: bytes) -> list[str]:
    """Extract normalized `models/.../*.mdl` breakable gib paths from a Source 1 `.phy` file."""
    gibs: list[str] = []
    for match in _PHY_BREAK_MODEL_RE.finditer(phy_bytes):
        raw = match.group(1).decode("utf-8", errors="ignore").replace("\\", "/").strip().lstrip("/")
        if not raw:
            continue
        low = raw.lower()
        if not low.startswith("models/"):
            low = f"models/{low}"
        if not low.endswith(".mdl"):
            low = f"{low}.mdl"
        if low not in gibs:
            gibs.append(low)
    return gibs


def _normalize_vtf_rel(tex_ref: str) -> str:
    norm = _safe_rel_path(tex_ref)
    if not norm.startswith("materials/"):
        norm = f"materials/{norm}"
    if not norm.endswith(".vtf"):
        norm = f"{norm}.vtf"
    return norm


def extract_s1_vpk_assets(
    bank: Source1VpkBank,
    ir: MapProjectIR,
    *,
    s1_game_root: Path,
    output_root: Path,
    map_path: Path | None = None,
    synthesize_pbr: bool = True,
    pbr_enhancer: PbrEnhancerPlugin | None = None,
    workers: int | None = None,
) -> S1VpkExtractSummary:
    """Extract missing models (.mdl bundles) + referenced .vmt/.vtf from Source 1 VPKs into CS2."""
    summary = S1VpkExtractSummary(mounted_sources=list(bank.mounted_sources))
    if bank.is_empty:
        return summary

    raw_root = Path(s1_game_root).resolve()
    out_root = Path(output_root).resolve()
    raw_root.mkdir(parents=True, exist_ok=True)
    out_root.mkdir(parents=True, exist_ok=True)

    # 1. Extract all Tier-3 resolved models (.mdl + .vvd/.vtx/.phy/.ani) and collect their .vmts
    vmts_to_extract: set[str] = set()
    for path, asset in sorted(ir.assets.items()):
        if asset.origin != "csgo_vpk" or asset.strategy != "convert_custom":
            continue
        if asset.kind == "model" and path.endswith(".mdl"):
            stem = path[:-4]
            extracted_any = False
            for ext in MDL_EXTS:
                cand = f"{stem}{ext}"
                data = bank.read_bytes(cand)
                if data is None:
                    continue
                dst = raw_root / _safe_rel_path(cand)
                if not dst.exists():
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    dst.write_bytes(data)
                    summary.extracted_model_files += 1
                extracted_any = True
            if extracted_any:
                summary.extracted_models += 1
                for vmt_ref in bank.discover_model_materials(path):
                    vmts_to_extract.add(vmt_ref)
        elif asset.kind == "material" and path.endswith(".vmt"):
            vmts_to_extract.add(path)

    # 1b. Recursively discover & extract breakable gib models referenced in `.phy` `break {}` blocks
    #     (scanning both staged Tier-3 `.phy` files AND BSP pakfile `.phy` files so custom/pakfile
    #     props like computer_monitor01 pull their stock CS:S/HL2 gibs cleanly).
    models_dir = raw_root / "models"
    scanned_phys: set[str] = set()
    pak_phy_payloads: list[tuple[str, bytes]] = []
    if map_path is not None and map_path.suffix.lower() == ".bsp" and map_path.exists():
        try:
            from srctools.bsp import BSP

            bsp = BSP(map_path)
            pak = bsp.pakfile
            for info in pak.infolist():
                if not info.is_dir() and info.filename.lower().endswith(".phy"):
                    pak_phy_payloads.append((info.filename.lower(), pak.read(info)))
        except Exception:  # noqa: BLE001
            pass

    for _gib_depth in range(2):
        newly_discovered_gibs: list[str] = []
        if _gib_depth == 0:
            for rel_phy, phy_bytes in pak_phy_payloads:
                if rel_phy in scanned_phys:
                    continue
                scanned_phys.add(rel_phy)
                for gib_mdl in discover_phy_gib_models(phy_bytes):
                    dst_gib = raw_root / _safe_rel_path(gib_mdl)
                    if not dst_gib.exists() and bank.has_file(gib_mdl):
                        if gib_mdl not in newly_discovered_gibs:
                            newly_discovered_gibs.append(gib_mdl)
        if models_dir.exists():
            for phy_file in sorted(models_dir.rglob("*.phy")):
                rel_phy = phy_file.relative_to(raw_root).as_posix().lower()
                if rel_phy in scanned_phys:
                    continue
                scanned_phys.add(rel_phy)
                try:
                    phy_bytes = phy_file.read_bytes()
                except OSError:
                    continue
                for gib_mdl in discover_phy_gib_models(phy_bytes):
                    dst_gib = raw_root / _safe_rel_path(gib_mdl)
                    if not dst_gib.exists() and bank.has_file(gib_mdl):
                        if gib_mdl not in newly_discovered_gibs:
                            newly_discovered_gibs.append(gib_mdl)
        if not newly_discovered_gibs:
            break
        for gib_mdl in newly_discovered_gibs:
            stem = gib_mdl[:-4]
            extracted_any = False
            for ext in MDL_EXTS:
                cand = f"{stem}{ext}"
                data = bank.read_bytes(cand)
                if data is None:
                    continue
                dst = raw_root / _safe_rel_path(cand)
                if not dst.exists():
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    dst.write_bytes(data)
                    summary.extracted_model_files += 1
                extracted_any = True
            if extracted_any:
                summary.extracted_gib_models += 1
                summary.extracted_models += 1
                for vmt_ref in bank.discover_model_materials(gib_mdl):
                    vmts_to_extract.add(vmt_ref)

    # 1c. Scan ALL loose .mdl files already unpacked under raw_root/models (including BSP pakfile
    #     models like cargo_container02.mdl, props_pipes/*, props_fortifications/*, and newly
    #     extracted gibs) and pull any missing stock .vmt/.vtf materials from the Source 1 VPK bank.
    if models_dir.exists():
        for mdl_file in sorted(models_dir.rglob("*.mdl")):
            rel_mdl = mdl_file.relative_to(raw_root).as_posix()
            for vmt_ref in bank.resolve_local_mdl_missing_vmts(raw_root, rel_mdl):
                if vmt_ref not in vmts_to_extract:
                    vmts_to_extract.add(vmt_ref)
                    summary.backfilled_pak_mdl_vmts += 1

    # 2. Extract .vmt files (following Patch `include` up to depth 3) & discover referenced .vtfs
    parsed_mats: dict[str, MaterialIR] = {}
    vtfs_to_extract: set[str] = set()
    processed_vmts: set[str] = set()
    queue = sorted(vmts_to_extract)
    depth = 0

    while queue and depth < 4:
        next_queue: list[str] = []
        for vmt_rel in queue:
            norm_vmt = _safe_rel_path(vmt_rel)
            if norm_vmt in processed_vmts:
                continue
            processed_vmts.add(norm_vmt)
            data = bank.read_bytes(norm_vmt)
            if data is None:
                continue
            dst_vmt = raw_root / norm_vmt
            if not dst_vmt.exists():
                dst_vmt.parent.mkdir(parents=True, exist_ok=True)
                dst_vmt.write_bytes(data)
                summary.extracted_vmts += 1

            mat = _parse_vmt_text(norm_vmt, data.decode("utf-8", errors="ignore"), origin="csgo_vpk")
            if mat.patch_of is not None:
                next_queue.append(mat.patch_of)
            parsed_mats[norm_vmt] = mat
            for tex_ref in (
                mat.base_texture,
                mat.bump_map,
                mat.envmap_mask,
                mat.params.get("$normalmap"),
                mat.params.get("$basetexture2"),
                mat.params.get("$bumpmap2"),
                mat.params.get("$blendmodulatetexture"),
            ):
                if tex_ref:
                    vtfs_to_extract.add(_normalize_vtf_rel(tex_ref))
        queue = next_queue
        depth += 1

    # 2b. Backfill missing .vtf textures referenced by pakfile .vmt materials
    #     (e.g. wvt_patch displacement blends whose .vmt is in pakfile but .vtf lives in csgo_legacy)
    pak_backfill_mats: dict[str, MaterialIR] = {}
    for mat_path, mat in sorted(ir.materials.items()):
        if mat.origin != "pakfile" or mat.patch_of is not None:
            continue
        vmat_abs = out_root / (mat_path[:-4] + ".vmat")
        vmat_txt = vmat_abs.read_text(encoding="utf-8", errors="ignore") if vmat_abs.exists() else ""
        vmat_needs_color = vmat_abs.exists() and "default_color.tga" in vmat_txt
        is_wvt = (mat.shader or "").strip().lower() == "worldvertextransition"
        vmat_needs_blend = is_wvt and '"csgo_environment_blend.vfx"' not in vmat_txt
        missing_any = False
        for tex_ref in (
            mat.base_texture,
            mat.bump_map,
            mat.envmap_mask,
            mat.params.get("$basetexture2"),
            mat.params.get("$bumpmap2"),
            mat.params.get("$blendmodulatetexture"),
        ):
            if not tex_ref:
                continue
            vtf_rel = _normalize_vtf_rel(tex_ref)
            png_abs = out_root / (vtf_rel[:-4] + ".png")
            if bank.has_file(vtf_rel) and (not png_abs.exists() or vmat_needs_color or vmat_needs_blend):
                vtfs_to_extract.add(vtf_rel)
                missing_any = True
        if missing_any or vmat_needs_blend:
            pak_backfill_mats[mat_path] = mat

    # 2c. Stage Source 1 reference .vmt + $basetexture .vtf files into raw_root ONLY for
    #     CS2-native brush/overlay materials (do NOT generate .vmat in out_root so CS2 keeps
    #     rendering its high-res native .vmat). Without these S1 headers in -src1gameinfodir,
    #     source1import.exe fails GetMappingDimensionsForVMTCached and falls back to 16x16px,
    #     shrinking brush UVs by 8x-32x (turning doors into tiny tiled grids).
    ref_vmt_targets: list[tuple[str, str]] = []
    for mat_path, asset in sorted(ir.assets.items()):
        if asset.kind != "material" or asset.strategy != "map_to_cs2_native":
            continue
        if mat_path.startswith("materials/tools/"):
            continue
        dst_vmt_rel = (
            asset.target_path[:-5] + ".vmt"
            if asset.target_path and asset.target_path.endswith(".vmat")
            else mat_path
        )
        dst_vmt_rel = _safe_rel_path(dst_vmt_rel)
        # Prefer exact match for the target name in VPK, else fall back to original S1 material name
        if bank.has_file(dst_vmt_rel):
            ref_vmt_targets.append((dst_vmt_rel, dst_vmt_rel))
        elif bank.has_file(mat_path):
            ref_vmt_targets.append((mat_path, dst_vmt_rel))

    for src_vmt_rel, dst_vmt_rel in ref_vmt_targets:
        vmt_bytes = bank.read_bytes(src_vmt_rel)
        if vmt_bytes is None:
            continue
        dst_vmt_abs = raw_root / dst_vmt_rel
        if not dst_vmt_abs.exists():
            dst_vmt_abs.parent.mkdir(parents=True, exist_ok=True)
            dst_vmt_abs.write_bytes(vmt_bytes)
            summary.staged_reference_vmts += 1
        ref_mat = _parse_vmt_text(
            src_vmt_rel, vmt_bytes.decode("utf-8", errors="ignore"), origin="csgo_vpk"
        )
        # Follow 1-level Patch include if needed to locate $basetexture for VTF dimensions
        if ref_mat.patch_of and not ref_mat.base_texture:
            inc_bytes = bank.read_bytes(ref_mat.patch_of)
            if inc_bytes is not None:
                inc_mat = _parse_vmt_text(
                    ref_mat.patch_of,
                    inc_bytes.decode("utf-8", errors="ignore"),
                    origin="csgo_vpk",
                )
                inc_abs = raw_root / _safe_rel_path(ref_mat.patch_of)
                if not inc_abs.exists():
                    inc_abs.parent.mkdir(parents=True, exist_ok=True)
                    inc_abs.write_bytes(inc_bytes)
                ref_mat = inc_mat
        # Stage $basetexture + $normalmap/$bumpmap/%tooltexture VTFs so Water shaders without
        # $basetexture also give source1import.exe exact pixel dimensions.
        dim_tex_refs = [
            ref_mat.base_texture,
            ref_mat.bump_map,
            ref_mat.params.get("$normalmap"),
            ref_mat.params.get("%tooltexture"),
        ]
        for tex_ref in dim_tex_refs:
            if not tex_ref:
                continue
            ref_vtf_rel = _normalize_vtf_rel(tex_ref)
            ref_vtf_abs = raw_root / ref_vtf_rel
            if not ref_vtf_abs.exists():
                vtf_bytes = bank.read_bytes(ref_vtf_rel)
                if vtf_bytes is not None:
                    ref_vtf_abs.parent.mkdir(parents=True, exist_ok=True)
                    ref_vtf_abs.write_bytes(vtf_bytes)

    # 3. Extract referenced .vtf textures and batch-convert VTF -> PNG + heuristic PBR
    albedo_roughness: dict[str, float] = {}
    has_real_bump: set[str] = set()
    for mat_path, mat in (*parsed_mats.items(), *pak_backfill_mats.items()):
        for bt_ref, bm_ref in (
            (mat.base_texture, mat.bump_map),
            (mat.params.get("$basetexture2"), mat.params.get("$bumpmap2")),
        ):
            if bt_ref:
                base_vtf = _normalize_vtf_rel(bt_ref)
                albedo_roughness[base_vtf] = infer_base_roughness(mat_path)
                if bm_ref:
                    has_real_bump.add(base_vtf)

    tasks: list[tuple[str, str, bool, float]] = []
    vtf_rel_by_abs: dict[str, str] = {}
    converted_pngs: set[str] = set()
    synth_normals: dict[str, str] = {}
    synth_roughs: dict[str, str] = {}
    extracted_trans: dict[str, str] = {}
    onnx_pending: list[tuple[str, float]] = []

    for vtf_rel in sorted(vtfs_to_extract):
        png_rel = vtf_rel[:-4] + ".png"
        png_abs = out_root / png_rel
        # Skip decoding if pakfile pass already produced this PNG
        if png_abs.exists():
            converted_pngs.add(png_rel)
            continue
        data = bank.read_bytes(vtf_rel)
        if data is None:
            continue
        dst_vtf = raw_root / vtf_rel
        if not dst_vtf.exists():
            dst_vtf.parent.mkdir(parents=True, exist_ok=True)
            dst_vtf.write_bytes(data)
            summary.extracted_vtfs += 1

        wants_pbr = synthesize_pbr and (vtf_rel in albedo_roughness) and (vtf_rel not in has_real_bump)
        base_rough = albedo_roughness.get(vtf_rel, 0.78)
        need_cpu_pbr = wants_pbr and pbr_enhancer is None
        if wants_pbr and pbr_enhancer is not None:
            onnx_pending.append((png_rel, base_rough))
        tasks.append((str(dst_vtf), str(png_abs), need_cpu_pbr, base_rough))
        vtf_rel_by_abs[str(dst_vtf)] = vtf_rel

    if tasks:
        max_workers = workers or min(12, max(1, (os.cpu_count() or 4) - 2))
        if len(tasks) < 4 or max_workers <= 1:
            results = [_convert_vtf_worker(t) for t in tasks]
        else:
            with ProcessPoolExecutor(max_workers=max_workers) as pool:
                results = list(pool.map(_convert_vtf_worker, tasks))

        for vtf_abs, ok, err, normal_abs, rough_abs, trans_abs in results:
            rel_vtf = vtf_rel_by_abs[vtf_abs]
            if ok:
                summary.converted_vtfs += 1
                png_rel = rel_vtf[:-4] + ".png"
                converted_pngs.add(png_rel)
                if normal_abs and rough_abs:
                    summary.synthesized_pbr_pairs += 1
                    synth_normals[png_rel] = Path(normal_abs).relative_to(out_root).as_posix()
                    synth_roughs[png_rel] = Path(rough_abs).relative_to(out_root).as_posix()
                if trans_abs:
                    extracted_trans[png_rel] = Path(trans_abs).relative_to(out_root).as_posix()
            else:
                summary.failed_vtfs[rel_vtf] = err or "unknown VTF decode error"

    if pbr_enhancer is not None and onnx_pending:
        from PIL import Image

        for png_rel, base_rough in onnx_pending:
            if png_rel not in converted_pngs:
                continue
            png_abs = out_root / png_rel
            try:
                with Image.open(png_abs) as img:
                    n_img, r_img = pbr_enhancer.enhance(
                        img,
                        material_path=png_rel,
                        base_roughness=base_rough,
                    )
                n_path = png_abs.with_name(f"{png_abs.stem}_cs2port_normal.png")
                r_path = png_abs.with_name(f"{png_abs.stem}_cs2port_rough.png")
                n_img.save(n_path, format="PNG")
                r_img.save(r_path, format="PNG")
                summary.synthesized_pbr_pairs += 1
                synth_normals[png_rel] = n_path.relative_to(out_root).as_posix()
                synth_roughs[png_rel] = r_path.relative_to(out_root).as_posix()
            except Exception:  # noqa: BLE001
                continue

    # 4. Emit CS2 Layer0 .vmat files for every newly extracted VMT (without clobbering pakfile overrides)
    #    Also emit underscore-sanitized alias copies for paths containing spaces (source1import converts
    #    spaces in VMF material paths to underscores, e.g. 'environment maps/' -> 'environment_maps/'),
    #    and heal legacy alpha-tested/translucent .vmats that lacked a dedicated alpha mask PNG.
    for mat_path, mat in sorted(parsed_mats.items()):
        if mat.patch_of is not None:
            continue
        vmat_rel = mat_path[:-4] + ".vmat"
        vmat_abs = out_root / vmat_rel
        alias_rel = vmat_rel.replace(" ", "_") if " " in vmat_rel else None
        alias_abs = (out_root / alias_rel) if alias_rel else None

        def _resolve_png(ref: str | None) -> str | None:
            if not ref:
                return None
            found = _tex_rel_to_png(ref, converted_pngs)
            if found is not None:
                return found
            cand = _normalize_vtf_rel(ref)[:-4] + ".png"
            return cand if (out_root / cand).exists() else None

        color_png = _resolve_png(mat.base_texture)
        bump_png = _resolve_png(mat.bump_map)
        color_png2 = _resolve_png(mat.params.get("$basetexture2"))
        bump_png2 = _resolve_png(mat.params.get("$bumpmap2"))
        blend_mod_png = _resolve_png(mat.params.get("$blendmodulatetexture"))
        trans_tex = extracted_trans.get(color_png) if color_png else None
        if trans_tex is None and color_png and (mat.alpha_test or mat.translucent):
            t_mask = ensure_translucency_mask(out_root / color_png)
            if t_mask is not None:
                trans_tex = t_mask.relative_to(out_root).as_posix()

        existing_txt = vmat_abs.read_text(encoding="utf-8", errors="ignore") if vmat_abs.exists() else ""
        needs_trans_heal = (
            vmat_abs.exists()
            and trans_tex is not None
            and (mat.alpha_test or mat.translucent)
            and "_cs2port_trans.png" not in existing_txt
        )
        is_wvt = (mat.shader or "").strip().lower() == "worldvertextransition"
        is_special_decal = (
            (mat.shader or "").strip().lower() == "decalmodulate"
            or mat.params.get("$additive", "").strip().lower() in {"1", "true", "yes"}
            or (
                (
                    mat.params.get("$decal", "").strip().lower() in {"1", "true", "yes"}
                    or mat.path.lower().startswith("materials/decals/")
                )
                and (mat.translucent or mat.alpha_test)
            )
        )
        needs_shader_upgrade = vmat_abs.exists() and (
            (
                is_wvt
                and color_png is not None
                and color_png2 is not None
                and '"csgo_environment_blend.vfx"' not in existing_txt
            )
            or (
                is_special_decal
                and ('"csgo_complex.vfx"' in existing_txt or "F_ADDITIVE_BLEND" in existing_txt)
            )
            or (
                mat.translucent
                and not mat.alpha_test
                and '"csgo_complex.vfx"' in existing_txt
                and "F_DO_NOT_CAST_SHADOWS" not in existing_txt
            )
            or (
                mat.self_illum
                and '"csgo_complex.vfx"' in existing_txt
                and 'F_SELF_ILLUM "1"' in existing_txt
                and "g_flSelfIllumBrightness" not in existing_txt
            )
            or (
                mat.is_water
                and (
                    '"csgo_water.vfx"' not in existing_txt
                    or "dudv" in existing_txt.lower()
                    or "water_normal.png" in existing_txt.lower()
                    or "water_frame01_normal.png" in existing_txt.lower()
                    or "g_flNormalUvScale" not in existing_txt
                    or "g_vWaterFogColor" not in existing_txt
                )
            )
        )
        needs_regen = needs_trans_heal or needs_shader_upgrade
        if vmat_abs.exists() and not needs_regen and (alias_abs is None or alias_abs.exists()):
            continue

        normal_tex = bump_png or (synth_normals.get(color_png) if color_png else None)
        rough_tex = synth_roughs.get(color_png) if color_png else None
        if normal_tex is None and color_png is not None:
            cand_n = color_png[:-4] + "_cs2port_normal.png"
            if (out_root / cand_n).exists():
                normal_tex = cand_n
        if rough_tex is None and color_png is not None:
            cand_r = color_png[:-4] + "_cs2port_rough.png"
            if (out_root / cand_r).exists():
                rough_tex = cand_r

        normal_tex2 = bump_png2 or (synth_normals.get(color_png2) if color_png2 else None)
        rough_tex2 = synth_roughs.get(color_png2) if color_png2 else None
        if normal_tex2 is None and color_png2 is not None:
            cand_n2 = color_png2[:-4] + "_cs2port_normal.png"
            if (out_root / cand_n2).exists():
                normal_tex2 = cand_n2
        if rough_tex2 is None and color_png2 is not None:
            cand_r2 = color_png2[:-4] + "_cs2port_rough.png"
            if (out_root / cand_r2).exists():
                rough_tex2 = cand_r2

        water_flow_tex: str | None = None
        water_noise_tex: str | None = None
        if mat.is_water:
            # Prefer real tangent-space $normalmap over legacy DX8 $bumpmap (e.g. dev/water_dudv)
            water_norm: str | None = None
            if mat.params.get("$normalmap"):
                water_norm = _tex_rel_to_png(mat.params["$normalmap"], converted_pngs)
                if water_norm is None:
                    cand_wn = _normalize_vtf_rel(mat.params["$normalmap"])[:-4] + ".png"
                    if (out_root / cand_wn).exists():
                        water_norm = cand_wn
            if water_norm is None and normal_tex and "dudv" not in normal_tex.lower():
                water_norm = normal_tex
            normal_tex, water_flow_tex, water_noise_tex = ensure_water_textures(
                out_root, water_norm
            )

        self_illum_tex: str | None = None
        allow_self_illum: bool | None = None
        if mat.self_illum:
            if mat.params.get("$selfillummask"):
                cand_si = _normalize_vtf_rel(mat.params["$selfillummask"])[:-4] + ".png"
                if (out_root / cand_si).exists():
                    self_illum_tex = cand_si
                    allow_self_illum = True
            if self_illum_tex is None and color_png is not None:
                si_path, allow_self_illum = ensure_self_illum_mask(
                    out_root / color_png, mat_path=mat.path
                )
                if si_path is not None:
                    self_illum_tex = si_path.relative_to(out_root).as_posix().lower()

        vmat_text = render_vmat_text(
            mat,
            color_tex=color_png,
            normal_tex=normal_tex,
            rough_tex=rough_tex,
            trans_tex=trans_tex,
            self_illum_tex=self_illum_tex,
            allow_self_illum=allow_self_illum,
            water_flow_tex=water_flow_tex,
            water_noise_tex=water_noise_tex,
            color_tex2=color_png2,
            normal_tex2=normal_tex2,
            rough_tex2=rough_tex2,
            blend_mod_tex=blend_mod_png,
        )
        if not vmat_abs.exists() or needs_regen:
            vmat_abs.parent.mkdir(parents=True, exist_ok=True)
            vmat_abs.write_text(vmat_text, encoding="utf-8")
            summary.generated_vmats.append(vmat_rel)
        if alias_rel and alias_abs and (not alias_abs.exists() or needs_regen):
            alias_abs.parent.mkdir(parents=True, exist_ok=True)
            alias_abs.write_text(vmat_text, encoding="utf-8")
            summary.generated_vmats.append(alias_rel)

    # 5. Regenerate pakfile .vmat files whose missing VTFs were just backfilled from Source 1 VPK
    for mat_path, mat in sorted(pak_backfill_mats.items()):
        vmat_rel = mat_path[:-4] + ".vmat"
        vmat_abs = out_root / vmat_rel
        def _find_png(ref: str | None) -> str | None:
            if not ref:
                return None
            found = _tex_rel_to_png(ref, converted_pngs)
            if found is not None:
                return found
            cand_rel = _normalize_vtf_rel(ref)[:-4] + ".png"
            return cand_rel if (out_root / cand_rel).exists() else None

        color_png = _find_png(mat.base_texture)
        color_png2 = _find_png(mat.params.get("$basetexture2"))
        bump_png = _find_png(mat.bump_map)
        bump_png2 = _find_png(mat.params.get("$bumpmap2"))
        blend_mod_png = _find_png(mat.params.get("$blendmodulatetexture"))
        if color_png is None and bump_png is None and color_png2 is None:
            continue

        normal_tex = bump_png or (synth_normals.get(color_png) if color_png else None)
        rough_tex = synth_roughs.get(color_png) if color_png else None
        if normal_tex is None and color_png is not None:
            cand_n = color_png[:-4] + "_cs2port_normal.png"
            if (out_root / cand_n).exists():
                normal_tex = cand_n
        if rough_tex is None and color_png is not None:
            cand_r = color_png[:-4] + "_cs2port_rough.png"
            if (out_root / cand_r).exists():
                rough_tex = cand_r

        normal_tex2 = bump_png2 or (synth_normals.get(color_png2) if color_png2 else None)
        rough_tex2 = synth_roughs.get(color_png2) if color_png2 else None
        if normal_tex2 is None and color_png2 is not None:
            cand_n2 = color_png2[:-4] + "_cs2port_normal.png"
            if (out_root / cand_n2).exists():
                normal_tex2 = cand_n2
        if rough_tex2 is None and color_png2 is not None:
            cand_r2 = color_png2[:-4] + "_cs2port_rough.png"
            if (out_root / cand_r2).exists():
                rough_tex2 = cand_r2

        si_tex_bf: str | None = None
        allow_si_bf: bool | None = None
        if mat.self_illum and color_png is not None:
            si_p, allow_si_bf = ensure_self_illum_mask(out_root / color_png, mat_path=mat.path)
            if si_p is not None:
                si_tex_bf = si_p.relative_to(out_root).as_posix().lower()

        vmat_text = render_vmat_text(
            mat,
            color_tex=color_png,
            normal_tex=normal_tex,
            rough_tex=rough_tex,
            self_illum_tex=si_tex_bf,
            allow_self_illum=allow_si_bf,
            color_tex2=color_png2,
            normal_tex2=normal_tex2,
            rough_tex2=rough_tex2,
            blend_mod_tex=blend_mod_png,
        )
        vmat_abs.parent.mkdir(parents=True, exist_ok=True)
        vmat_abs.write_text(vmat_text, encoding="utf-8")
        summary.backfilled_pak_vmats += 1
        if vmat_rel not in summary.generated_vmats:
            summary.generated_vmats.append(vmat_rel)

    return summary
