"""Batch custom Source 1 .mdl -> CS2 .vmdl importer via Valve's cs_mdl_import.exe."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from pydantic import BaseModel, Field

from cs2port.env.vpk_index import Cs2AssetIndex

_VMDL_FALLBACK_BUCKETS: list[tuple[tuple[str, ...], list[str]]] = [
    (
        ("fence", "chainlink", "grate", "barricade", "cage"),
        ["materials/cs_havana/metalfence007a.vmat", "materials/ar_baggage/trim/painted_metal_trim_1.vmat"],
    ),
    (
        ("glass", "bulb", "light", "lamp", "window"),
        ["materials/ar_baggage/baggage_glass_clear_01.vmat", "materials/buildings/glass01_small.vmat"],
    ),
    (
        ("wood", "plank", "crate", "tree", "trunk", "branch", "bark"),
        ["materials/anubis/anubis_wood_planks01.vmat", "materials/cs_italy/pwood1.vmat"],
    ),
    (
        (
            "metal",
            "pipe",
            "ladder",
            "container",
            "cargo",
            "box",
            "dumpster",
            "trash",
            "power",
            "iron",
            "steel",
        ),
        [
            "materials/ar_baggage/trim/painted_metal_trim_1.vmat",
            "materials/de_nuke/nuke_metaltrims_01.vmat",
            "materials/metal/metalwall031a.vmat",
        ],
    ),
    (
        ("concrete", "barrier", "wall", "debris", "chunk", "brick", "stone"),
        [
            "materials/ar_baggage/baggage_concrete_floor_01.vmat",
            "materials/concrete/concreteceiling001a.vmat",
        ],
    ),
]
_DEFAULT_VMDL_FALLBACKS = [
    "materials/ar_baggage/baggage_concrete_floor_01.vmat",
    "materials/dev/rtx/hitgroup_default_opaque.vmat",
]
_ALL_GENERIC_FALLBACKS: frozenset[str] = frozenset(
    {
        "materials/ar_baggage/trim/metal_trim_clean_1.vmat",
        *(cand for _, cands in _VMDL_FALLBACK_BUCKETS for cand in cands),
        *_DEFAULT_VMDL_FALLBACKS,
    }
)


class ModelImportSummary(BaseModel):
    """Structured report of custom pakfile .mdl -> .vmdl conversion."""

    total_mdls: int = 0
    converted_vmdls: list[str] = Field(default_factory=list)
    failed_mdls: dict[str, str] = Field(default_factory=dict)
    patched_vmdls: int = 0
    remapped_vmdl_materials: int = 0


def write_virtual_gameinfo(s1_game_root: Path) -> Path:
    """Create a minimal Source 1 gameinfo.txt so Valve tools run without CS:GO Legacy."""
    s1_game_root.mkdir(parents=True, exist_ok=True)
    gi_path = s1_game_root / "gameinfo.txt"
    gi_path.write_text(
        '"GameInfo"\n'
        "{\n"
        '\tgame\t"csgo"\n'
        "\tFileSystem\n"
        "\t{\n"
        "\t\tSteamAppId\t730\n"
        "\t\tSearchPaths\n"
        "\t\t{\n"
        "\t\t\tgame\t|gameinfo_path|.\n"
        "\t\t}\n"
        "\t}\n"
        "}\n",
        encoding="utf-8",
    )
    return gi_path


def import_custom_models(
    cs_mdl_import_exe: Path,
    s1_game_root: Path,
    addon_content_root: Path,
    *,
    batch_size: int = 24,
    timeout_sec: int = 600,
) -> ModelImportSummary:
    """Convert all custom .mdl files under s1_game_root/models into CS2 .vmdl files."""
    exe = Path(cs_mdl_import_exe).resolve()
    if not exe.exists():
        raise FileNotFoundError(f"cs_mdl_import.exe not found: {exe}")

    write_virtual_gameinfo(s1_game_root)
    mdls = sorted(s1_game_root.rglob("*.mdl"))
    summary = ModelImportSummary(total_mdls=len(mdls))
    if not mdls:
        return summary

    rel_paths = [m.relative_to(s1_game_root).as_posix() for m in mdls]
    # Remove stale .vmdl files that previously received generic fallback remaps so cs_mdl_import.exe
    # re-emits clean native bindings whenever Tier 3 VPK backfill supplies their original .vmts.
    for rel in rel_paths:
        existing_vmdl = addon_content_root / (rel[:-4] + ".vmdl")
        if existing_vmdl.exists():
            old_txt = existing_vmdl.read_text(encoding="utf-8", errors="ignore")
            if "DefaultMaterialGroup" in old_txt and any(
                fb in old_txt for fb in _ALL_GENERIC_FALLBACKS
            ):
                existing_vmdl.unlink(missing_ok=True)

    for start in range(0, len(rel_paths), batch_size):
        chunk = rel_paths[start : start + batch_size]
        cmd = [
            str(exe),
            "-nop4",
            "-i",
            str(s1_game_root.resolve()),
            "-o",
            str(addon_content_root.resolve()),
            *[p.replace("/", "\\") for p in chunk],
        ]
        proc = subprocess.run(
            cmd,
            cwd=str(exe.parent),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            timeout=timeout_sec,
            check=False,
        )
        for rel in chunk:
            vmdl_rel = rel[:-4] + ".vmdl"
            if (addon_content_root / vmdl_rel).exists():
                summary.converted_vmdls.append(vmdl_rel)
            else:
                tail = (proc.stderr or proc.stdout or "").strip()[-300:]
                summary.failed_mdls[rel] = f"exit={proc.returncode}: {tail}"

    manifest_path = addon_content_root / "model_manifest.json"
    manifest_path.write_text(summary.model_dump_json(indent=2), encoding="utf-8")
    return summary


def _pick_vmdl_fallback(raw_name: str, cs2_index: Cs2AssetIndex | None) -> str:
    low = raw_name.lower()
    candidates: list[str] = []
    for keywords, cands in _VMDL_FALLBACK_BUCKETS:
        if any(kw in low for kw in keywords):
            candidates.extend(cands)
            break
    candidates.extend(_DEFAULT_VMDL_FALLBACKS)
    if cs2_index is not None:
        for cand in candidates:
            if cs2_index.has_material(cand):
                return cand
    return candidates[0]


_ANIM_FILE_RE = re.compile(r'\{\s*_class\s*=\s*"AnimFile"[^}]*\}', flags=re.DOTALL)


def extract_vmdl_default_idle_anim(vmdl_text: str) -> tuple[str, bool] | None:
    """Return (anim_name, is_looping) for an imported ModelDoc .vmdl's default idle sequence."""
    if '"AnimationList"' not in vmdl_text or '"AnimGraph"' in vmdl_text:
        return None
    candidates: list[tuple[str, bool, bool]] = []
    for match in _ANIM_FILE_RE.finditer(vmdl_text):
        blk = match.group(0)
        m_name = re.search(r'\bname\s*=\s*"([^"]+)"', blk)
        if not m_name:
            continue
        name = m_name.group(1)
        if name.startswith("@"):
            continue
        is_def = bool(re.search(r'\bis_default_idle_anim\s*=\s*true\b', blk))
        looping = bool(re.search(r'\blooping\s*=\s*true\b', blk))
        candidates.append((name, is_def, looping))
    if not candidates:
        return None
    for name, is_def, looping in candidates:
        if is_def:
            return name, looping
    for name, _, looping in candidates:
        if name.lower() == "idle":
            return name, looping
    for name, _, looping in candidates:
        if name.lower().startswith("idle"):
            return name, looping
    return candidates[0][0], candidates[0][2]


def _fix_default_idle_anim(vmdl_text: str) -> tuple[str, bool]:
    """Ensure imported animated Source 1 .vmdls mark a default idle sequence (ACT_IDLE).

    Maya-authored Source 1 models (e.g. props_mill/elevator01_cagedoor02.mdl) store their
    Y-up -> Z-up root rotation inside sequence #0 (`idle`) rather than the raw bind pose.
    Without `is_default_idle_anim = true`, CS2 renders them sideways/half-buried in bind pose.
    """
    if '"AnimationList"' not in vmdl_text or "is_default_idle_anim = true" in vmdl_text:
        return vmdl_text, False
    info = extract_vmdl_default_idle_anim(vmdl_text)
    if info is None:
        return vmdl_text, False
    target_name, _ = info
    changed = False

    def _patch_anim(match: re.Match[str]) -> str:
        nonlocal changed
        if changed:
            return match.group(0)
        blk = match.group(0)
        m_name = re.search(r'\bname\s*=\s*"([^"]+)"', blk)
        if not m_name or m_name.group(1) != target_name:
            return blk
        new_blk = re.sub(
            r'\bis_default_idle_anim\s*=\s*false\b',
            "is_default_idle_anim = true",
            blk,
            count=1,
        )
        new_blk = re.sub(
            r'\bactivity_name\s*=\s*""',
            'activity_name = "ACT_IDLE"',
            new_blk,
            count=1,
        )
        if new_blk != blk:
            changed = True
        return new_blk

    out = _ANIM_FILE_RE.sub(_patch_anim, vmdl_text)
    return out, changed


def discover_vmdl_default_idle_anims(addon_content_root: Path) -> dict[str, tuple[str, bool]]:
    """Map addon-relative .vmdl paths (lowercase) to (default_idle_anim, is_looping)."""
    root = Path(addon_content_root).resolve()
    models_dir = root / "models"
    result: dict[str, tuple[str, bool]] = {}
    if not models_dir.exists():
        return result
    for vmdl_path in sorted(models_dir.rglob("*.vmdl")):
        text = vmdl_path.read_text(encoding="utf-8", errors="ignore")
        info = extract_vmdl_default_idle_anim(text)
        if info is not None:
            rel = vmdl_path.relative_to(root).as_posix().lower()
            result[rel] = info
    return result


def _fix_unnamed_bodygroup_choices(vmdl_text: str) -> tuple[str, bool]:
    """Ensure every ModelDoc BodyGroupChoice block has a non-empty `name = "..."` field."""
    if '"BodyGroupChoice"' not in vmdl_text:
        return vmdl_text, False

    counter = 0
    changed = False

    def _patch_choice(match: re.Match[str]) -> str:
        nonlocal counter, changed
        block = match.group(0)
        if re.search(r'\bname\s*=\s*"[^"]+"', block):
            return block
        counter += 1
        changed = True
        if re.search(r'\bname\s*=\s*""', block):
            return re.sub(r'\bname\s*=\s*""', f'name = "choice_{counter}"', block, count=1)
        return block.replace(
            '_class = "BodyGroupChoice"',
            f'_class = "BodyGroupChoice"\n\t\t\t\t\t\t\t\tname = "choice_{counter}"',
            1,
        )

    out = re.sub(
        r'\{\s*_class\s*=\s*"BodyGroupChoice"[^}]*\}',
        _patch_choice,
        vmdl_text,
        flags=re.DOTALL,
    )
    return out, changed


def _strip_missing_door_damage_models(
    vmdl_text: str,
    addon_root: Path,
    *,
    cs2_index: Cs2AssetIndex | None = None,
) -> tuple[str, int]:
    """Strip `door_options` `damageN` model swaps whose target `.vmdl` does not exist.

    Source 1 door models (e.g. `doormainmetalsmall01.mdl`) embed `damage1..damage6` keys
    pointing to `Props_Doors\\DoorMainMetalSmall01_DM02..DM07`. If those damaged-stage models
    were not extracted, CS2 swaps an intact `prop_door_rotating` into a giant red ERROR on the
    first bullet or nearby explosion.
    """
    if "door_options" not in vmdl_text:
        return vmdl_text, 0

    removed = 0

    def _check_damage_line(match: re.Match[str]) -> str:
        nonlocal removed
        raw_ref = match.group(1).replace("\\", "/").strip().lstrip("/")
        if not raw_ref:
            return match.group(0)
        low = raw_ref.lower()
        if not low.startswith("models/"):
            low = f"models/{low}"
        if not low.endswith(".vmdl"):
            low = f"{low}.vmdl"
        if (addon_root / low).exists():
            return match.group(0)
        if cs2_index is not None and cs2_index.has_model(low):
            return match.group(0)
        removed += 1
        return ""

    out = re.sub(
        r'^[ \t]*damage\d+\s*=\s*"([^"]+)"[ \t]*\r?\n?',
        _check_damage_line,
        vmdl_text,
        flags=re.MULTILINE | re.IGNORECASE,
    )
    return out, removed


# Verified valid `base` keys from CS2 `game/csgo/pak01_dir.vpk` -> `scripts/propdata.txt`
_CS2_VALID_PROPDATA_BASES: dict[str, str] = {
    b.lower(): b
    for b in (
        "Cloth.Base",
        "Cloth.Small",
        "Cloth.Medium",
        "Cloth.Large",
        "Cloth.Object",
        "Door.Standard",
        "Flesh.Base",
        "Flesh.Tiny",
        "Flesh.Small",
        "Glass.Base",
        "Glass.Small",
        "Glass.Window",
        "Glass.CSWindow",
        "Glass.picture",
        "Glass.CSWindow2",
        "Glass.WindowStrong",
        "Item.Base",
        "Item.Small",
        "Item.Medium",
        "Item.Large",
        "Metal.Base",
        "Metal.Small",
        "Metal.Medium",
        "Metal.Large",
        "Metal.break",
        "Metal.break2",
        "Metal.MediumClient",
        "Cardboard.Base",
        "Cardboard.Small",
        "Cardboard.physics",
        "Cardboard.Medium",
        "Cardboard.Large",
        "Cardboard.break",
        "Cardboard.Indestructable",
        "Cardboard.breakclient",
        "Plastic.Base",
        "Plastic.Small",
        "Plastic.Medium",
        "Plastic.Large",
        "Plastic.break",
        "PlasticSmall.break",
        "PlasticSmall.NoBreak",
        "Plastic.Small2",
        "Plastic.SmallClient",
        "Pottery.Base",
        "Pottery.Small",
        "Pottery.Medium",
        "Pottery.Large",
        "Pottery.Huge",
        "Pottery.break",
        "Pottery.Plant",
        "Pottery.break2",
        "Pottery.PlantBreak",
        "Stone.Base",
        "Stone.Small",
        "Stone.Medium",
        "Stone.Large",
        "Stone.Huge",
        "Stone.Gigantic",
        "Wooden.Base",
        "Wooden.Tiny",
        "Wooden.Small",
        "Wooden.chair",
        "Wooden.Medium",
        "Wooden.MediumNobreak",
        "Wooden.Large",
        "Wooden.Huge",
        "Wooden.sticks",
        "Wooden.Barrel",
        "Wooden.Small2",
        "Wooden.Barrel2",
    )
}


def _strip_missing_break_pieces(
    vmdl_text: str,
    addon_root: Path,
    *,
    cs2_index: Cs2AssetIndex | None = None,
) -> tuple[str, int]:
    """Strip `BreakPieceExternal` entries whose target gib `.vmdl` does not exist.

    Prevents compile/runtime `ERROR_FILEOPEN` spam for legacy Source 1 gib chunks (e.g.
    `models/gibs/props_office/computer_monitor01_p1.vmdl`) absent from all VPK sources.
    """
    if '"BreakPieceExternal"' not in vmdl_text:
        return vmdl_text, 0

    removed = 0

    def _check_piece(match: re.Match[str]) -> str:
        nonlocal removed
        blk = match.group(0)
        m_mdl = re.search(r'\bmodel\s*=\s*"([^"]+)"', blk)
        if not m_mdl:
            return blk
        raw_ref = m_mdl.group(1).replace("\\", "/").strip().lstrip("/")
        if not raw_ref:
            return blk
        low = raw_ref.lower()
        if not low.startswith("models/"):
            low = f"models/{low}"
        if not low.endswith(".vmdl"):
            low = f"{low}.vmdl"
        if (addon_root / low).exists():
            return blk
        if cs2_index is not None and cs2_index.has_model(low):
            return blk
        removed += 1
        return ""

    out = re.sub(
        r'[ \t]*\{\s*_class\s*=\s*"BreakPieceExternal"[^}]*\},?[ \t]*\r?\n?',
        _check_piece,
        vmdl_text,
        flags=re.DOTALL,
    )
    return out, removed


def _sanitize_prop_data_base(vmdl_text: str) -> tuple[str, bool]:
    """Sanitize Source 1 `prop_data.base` entries missing from CS2 `scripts/propdata.vdata`.

    CS2 deletes any `prop_physics` whose `.vmdl` references an unknown `prop_data` base (e.g.
    HL2/CS:S `Wooden.LargeNoBreak`). Maps to the closest verified CS2 base.
    """
    if '"prop_data"' not in vmdl_text:
        return vmdl_text, False

    changed = False

    def _fix_pd_block(match: re.Match[str]) -> str:
        nonlocal changed
        blk = match.group(0)
        m_base = re.search(r'(\bbase\s*=\s*)"([^"]*)"', blk)
        if not m_base:
            return blk
        cur = m_base.group(2).strip()
        if not cur:
            return blk
        low = cur.lower()
        target = _CS2_VALID_PROPDATA_BASES.get(low)
        if target is None:
            # Strip Source 1 `NoBreak` / `Client` suffixes (e.g. Wooden.LargeNoBreak -> Wooden.Large)
            stripped = re.sub(r"(?:nobreak|client)$", "", low)
            target = _CS2_VALID_PROPDATA_BASES.get(stripped)
        if target is None and "." in low:
            family = low.split(".", 1)[0]
            target = _CS2_VALID_PROPDATA_BASES.get(f"{family}.medium") or _CS2_VALID_PROPDATA_BASES.get(
                f"{family}.base"
            )
        if target is None:
            target = "Metal.Medium"
        if target != cur:
            changed = True
            return blk[: m_base.start(2)] + target + blk[m_base.end(2) :]
        return blk

    out = re.sub(
        r'game_class\s*=\s*"prop_data"\s*game_keys\s*=\s*\{[^}]*\}',
        _fix_pd_block,
        vmdl_text,
        flags=re.DOTALL,
    )
    return out, changed


def _resolve_vmdl_material_target(
    raw_mat: str,
    *,
    local_vmats: set[str],
    local_by_stem: dict[str, str],
    cs2_index: Cs2AssetIndex | None,
) -> str:
    """Resolve a missing or bare-named material inside a ModelDoc `.vmdl`."""
    low = raw_mat.replace("\\", "/").strip().lower()
    if low.endswith(".vmt"):
        low = low[:-4] + ".vmat"
    with_prefix = low if low.startswith("materials/") else f"materials/{low}"
    if with_prefix in local_vmats:
        return with_prefix
    if cs2_index is not None and cs2_index.has_material(with_prefix):
        return with_prefix
    if Path(with_prefix).stem in local_by_stem:
        return local_by_stem[Path(with_prefix).stem]
    if cs2_index is not None:
        cand, tier = cs2_index.find_best_material_candidate(
            with_prefix[:-5] + ".vmt" if with_prefix.endswith(".vmat") else with_prefix
        )
        if cand is not None and tier in {"exact", "stem"}:
            return cand
    return _pick_vmdl_fallback(low, cs2_index)


def _fix_alt_material_group_targets(
    vmdl_text: str,
    *,
    local_vmats: set[str],
    local_by_stem: dict[str, str],
    cs2_index: Cs2AssetIndex | None,
) -> tuple[str, int]:
    """Fix missing or bare-named `to = "..."` material targets inside alternate `MaterialGroup` skins.

    CS2 resolves alternate skin `MaterialGroup` targets directly rather than chaining through
    `DefaultMaterialGroup`, so bare entries like `to = "vp2.vmat"` fail map/model compile.
    """
    if '"MaterialGroup"' not in vmdl_text:
        return vmdl_text, 0

    fixed = 0

    def _fix_to(m: re.Match[str]) -> str:
        nonlocal fixed
        cur = m.group(2).strip()
        low = cur.replace("\\", "/").lower()
        is_valid = low.startswith("materials/") and (
            low in local_vmats or (cs2_index is not None and cs2_index.has_material(low))
        )
        if is_valid:
            return m.group(0)
        resolved = _resolve_vmdl_material_target(
            cur,
            local_vmats=local_vmats,
            local_by_stem=local_by_stem,
            cs2_index=cs2_index,
        )
        if resolved != cur:
            fixed += 1
            return f'{m.group(1)}"{resolved}"'
        return m.group(0)

    def _patch_mg(match: re.Match[str]) -> str:
        blk = match.group(0)
        return re.sub(r'(\bto\s*=\s*)"([^"]+)"', _fix_to, blk)

    out = re.sub(
        r'\{\s*_class\s*=\s*"MaterialGroup"\s.*?\]\s*\}',
        _patch_mg,
        vmdl_text,
        flags=re.DOTALL,
    )
    return out, fixed


def patch_vmdl_missing_materials(
    addon_content_root: Path,
    vmdl_rel_paths: list[str],
    *,
    cs2_index: Cs2AssetIndex | None = None,
) -> tuple[int, int]:
    """Inject DefaultMaterialGroup remaps into .vmdl files whose referenced materials are missing.

    CS2 sets `content_consider_missing_materials_fatal`, so any bare or missing material name
    written by `cs_mdl_import.exe` causes `resourcecompiler.exe` to fail the entire model.
    Returns (patched_model_count, total_remapped_material_entries).
    """
    addon_root = Path(addon_content_root).resolve()
    local_vmats: set[str] = set()
    local_by_stem: dict[str, str] = {}
    mat_root = addon_root / "materials"
    if mat_root.exists():
        for p in mat_root.rglob("*.vmat"):
            rel = p.relative_to(addon_root).as_posix().lower()
            local_vmats.add(rel)
            local_by_stem.setdefault(p.stem.lower(), rel)

    patched_models = 0
    total_remaps = 0

    for vmdl_rel in vmdl_rel_paths:
        vmdl_path = addon_root / vmdl_rel
        if not vmdl_path.exists():
            continue

        text = vmdl_path.read_text(encoding="utf-8", errors="ignore")
        text, bg_fixed = _fix_unnamed_bodygroup_choices(text)
        text, idle_fixed = _fix_default_idle_anim(text)
        text, door_dmg_fixed = _strip_missing_door_damage_models(
            text, addon_root, cs2_index=cs2_index
        )
        text, gibs_fixed = _strip_missing_break_pieces(
            text, addon_root, cs2_index=cs2_index
        )
        text, pd_fixed = _sanitize_prop_data_base(text)
        text, alt_mg_fixed = _fix_alt_material_group_targets(
            text,
            local_vmats=local_vmats,
            local_by_stem=local_by_stem,
            cs2_index=cs2_index,
        )
        if bg_fixed or idle_fixed or door_dmg_fixed or gibs_fixed or pd_fixed or alt_mg_fixed:
            vmdl_path.write_text(text, encoding="utf-8")
            if alt_mg_fixed > 0:
                total_remaps += alt_mg_fixed

        refs_path = vmdl_path.with_name(f"{vmdl_path.stem}_refs.txt")
        if not refs_path.exists():
            continue

        if "DefaultMaterialGroup" in text:
            # Upgrade any previously injected generic fallback remaps if real materials now exist
            upgraded_count = 0

            def _upgrade_remap(m: re.Match[str]) -> str:
                nonlocal upgraded_count
                src_raw, cur_dst = m.group(1), m.group(2)
                if cur_dst.lower() not in _ALL_GENERIC_FALLBACKS:
                    return m.group(0)
                src_low = src_raw.replace("\\", "/").strip().lower()
                with_pfx = src_low if src_low.startswith("materials/") else f"materials/{src_low}"
                better: str | None = None
                if with_pfx in local_vmats:
                    better = with_pfx
                elif cs2_index is not None and cs2_index.has_material(with_pfx):
                    better = with_pfx
                elif Path(with_pfx).stem in local_by_stem:
                    better = local_by_stem[Path(with_pfx).stem]
                elif cs2_index is not None:
                    cand, tier = cs2_index.find_best_material_candidate(
                        with_pfx[:-5] + ".vmt" if with_pfx.endswith(".vmat") else with_pfx
                    )
                    if cand is not None and tier in {"exact", "stem"}:
                        better = cand
                if better is None:
                    better = _pick_vmdl_fallback(src_low, cs2_index)
                if better != cur_dst:
                    upgraded_count += 1
                    return m.group(0).replace(f'to = "{cur_dst}"', f'to = "{better}"', 1)
                return m.group(0)

            new_text = re.sub(
                r'from\s*=\s*"([^"]+)"\s*\r?\n\s*to\s*=\s*"([^"]+)"',
                _upgrade_remap,
                text,
            )
            if upgraded_count > 0:
                vmdl_path.write_text(new_text, encoding="utf-8")
                patched_models += 1
                total_remaps += upgraded_count
            continue

        refs_text = refs_path.read_text(encoding="utf-8", errors="ignore")
        raw_files = re.findall(r'"file"\s+"([^"]+)"', refs_text, flags=re.IGNORECASE)
        if not raw_files:
            continue

        remaps: list[tuple[str, str]] = []
        seen_from: set[str] = set()
        for raw_file in raw_files:
            norm_raw = raw_file.replace("\\", "/").strip()
            from_vmat = norm_raw[:-4] + ".vmat" if norm_raw.lower().endswith(".vmt") else norm_raw
            from_low = from_vmat.lower()
            if from_low in seen_from:
                continue
            seen_from.add(from_low)

            # Valid as-is if it already starts with materials/ and exists locally or in CS2 VPK
            is_valid = from_low.startswith("materials/") and (
                from_low in local_vmats
                or (cs2_index is not None and cs2_index.has_material(from_low))
            )
            if is_valid:
                continue

            # Try resolving missing / bare-named material
            with_prefix = from_low if from_low.startswith("materials/") else f"materials/{from_low}"
            target: str | None = None
            if with_prefix in local_vmats:
                target = with_prefix
            elif cs2_index is not None and cs2_index.has_material(with_prefix):
                target = with_prefix
            elif Path(with_prefix).stem in local_by_stem:
                target = local_by_stem[Path(with_prefix).stem]
            elif cs2_index is not None:
                cand, tier = cs2_index.find_best_material_candidate(
                    with_prefix[:-5] + ".vmt" if with_prefix.endswith(".vmat") else with_prefix
                )
                if cand is not None and tier in {"exact", "stem"}:
                    target = cand

            if target is None:
                target = _pick_vmdl_fallback(from_low, cs2_index)

            remaps.append((from_vmat, target))

        if not remaps:
            continue

        remap_entries = "".join(
            "\t\t\t\t\t\t\t{\n"
            f'\t\t\t\t\t\t\t\tfrom = "{src}"\n'
            f'\t\t\t\t\t\t\t\tto = "{dst}"\n'
            "\t\t\t\t\t\t\t},\n"
            for src, dst in remaps
        )
        default_group_block = (
            "\t\t\t\t\t{\n"
            '\t\t\t\t\t\t_class = "DefaultMaterialGroup"\n'
            "\t\t\t\t\t\tremaps = \n"
            "\t\t\t\t\t\t[\n"
            f"{remap_entries}"
            "\t\t\t\t\t\t]\n"
            "\t\t\t\t\t\tuse_global_default = false\n"
            '\t\t\t\t\t\tglobal_default_material = ""\n'
            "\t\t\t\t\t},\n"
        )
        mgl_anchor = '_class = "MaterialGroupList"\n\t\t\t\tchildren = \n\t\t\t\t[\n'
        root_anchor = "\t\tchildren = \n\t\t[\n"
        if mgl_anchor in text:
            vmdl_path.write_text(
                text.replace(mgl_anchor, mgl_anchor + default_group_block, 1),
                encoding="utf-8",
            )
            patched_models += 1
            total_remaps += len(remaps)
        elif root_anchor in text:
            mg_block = (
                "\t\t\t{\n"
                '\t\t\t\t_class = "MaterialGroupList"\n'
                "\t\t\t\tchildren = \n"
                "\t\t\t\t[\n"
                f"{default_group_block}"
                "\t\t\t\t]\n"
                "\t\t\t},\n"
            )
            vmdl_path.write_text(text.replace(root_anchor, root_anchor + mg_block, 1), encoding="utf-8")
            patched_models += 1
            total_remaps += len(remaps)

    return patched_models, total_remaps
