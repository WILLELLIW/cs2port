"""Tiered CS:GO -> CS2 native asset resolution pass backed by local CS2 VPK index."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Protocol

import yaml

from cs2port.env.vpk_index import Cs2AssetIndex
from cs2port.ir.models import MapProjectIR
from cs2port.passes.base import MapPass


class S1AssetLookup(Protocol):
    """Minimal read-only lookup protocol for a mounted Tier 3 Source 1 VPK/dir bank."""

    @property
    def is_empty(self) -> bool: ...

    def has_file(self, rel_path: str) -> bool: ...


def _load_yaml_rules(rel_path: str) -> dict[str, Any]:
    candidates: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / rel_path)
    candidates.append(Path(__file__).resolve().parents[3] / rel_path)
    candidates.append(Path.cwd() / rel_path)
    for path in candidates:
        if path.exists():
            return dict(yaml.safe_load(path.read_text(encoding="utf-8")) or {})
    return {}


class AssetResolvePass(MapPass):
    """Resolve missing Source 1 materials & models against CS2 native VPK + YAML rules."""

    name = "asset_resolve"

    def __init__(
        self,
        cs2_index: Cs2AssetIndex | None = None,
        *,
        s1_vpk_bank: S1AssetLookup | None = None,
        allow_semantic_fallback: bool = True,
        allow_model_fallback: bool = True,
    ) -> None:
        self.cs2_index = cs2_index
        self.s1_vpk_bank = s1_vpk_bank if (s1_vpk_bank and not s1_vpk_bank.is_empty) else None
        self.allow_semantic_fallback = allow_semantic_fallback
        self.allow_model_fallback = allow_model_fallback
        self.mat_rules = _load_yaml_rules("mappings/materials/csgo_to_cs2.yaml")
        self.mdl_rules = _load_yaml_rules("mappings/models/csgo_to_cs2.yaml")

    def _pick_valid_vmat(self, candidates: list[str]) -> str | None:
        if self.cs2_index is None:
            return candidates[0] if candidates else None
        for cand in candidates:
            if self.cs2_index.has_material(cand) and self.cs2_index.is_material_healthy(cand):
                return cand
        return None

    def _pick_valid_vmdl(self, candidates: list[str]) -> str | None:
        if self.cs2_index is None:
            return candidates[0] if candidates else None
        for cand in candidates:
            if self.cs2_index.has_model(cand) and self.cs2_index.is_model_healthy(cand):
                return cand
        return None

    def _semantic_fallback_vmat(self, source_vmt: str) -> tuple[str | None, str | None]:
        low = source_vmt.lower()
        buckets = self.mat_rules.get("semantic_fallbacks", [])
        generic_bucket: dict[str, Any] | None = None
        for bucket in buckets:
            kws = [str(k).lower() for k in bucket.get("keywords", [])]
            if not kws:
                generic_bucket = bucket
                continue
            if any(kw in low for kw in kws):
                picked = self._pick_valid_vmat(list(bucket.get("candidates", [])))
                if picked:
                    return picked, str(bucket.get("id", "semantic"))
        if generic_bucket is not None:
            picked = self._pick_valid_vmat(list(generic_bucket.get("candidates", [])))
            if picked:
                return picked, str(generic_bucket.get("id", "generic_fallback"))
        return None, None

    def _semantic_fallback_vmdl(self, source_mdl: str) -> tuple[str | None, str | None]:
        low = source_mdl.lower()
        buckets = self.mdl_rules.get("semantic_fallbacks", [])
        generic_bucket: dict[str, Any] | None = None
        for bucket in buckets:
            kws = [str(k).lower() for k in bucket.get("keywords", [])]
            if not kws:
                generic_bucket = bucket
                continue
            if any(kw in low for kw in kws):
                picked = self._pick_valid_vmdl(list(bucket.get("candidates", [])))
                if picked:
                    return picked, str(bucket.get("id", "semantic"))
        if generic_bucket is not None:
            picked = self._pick_valid_vmdl(list(generic_bucket.get("candidates", [])))
            if picked:
                return picked, str(generic_bucket.get("id", "generic_fallback"))
        return None, None

    def run(self, ir: MapProjectIR) -> MapProjectIR:
        exact_mats = {
            str(k).lower(): str(v).lower()
            for k, v in (self.mat_rules.get("exact") or {}).items()
        }
        exact_mdls = {
            str(k).lower(): str(v).lower()
            for k, v in (self.mdl_rules.get("exact") or {}).items()
        }
        mdl_prefixes = list(self.mdl_rules.get("prefix_rewrites") or [])

        mat_exact_hits = 0
        mat_s1_vpk_hits = 0
        mat_stem_hits = 0
        mat_semantic_hits = 0
        mat_unresolved = 0

        # 1. Resolve materials
        for path, mat in ir.materials.items():
            if mat.patch_of is not None:
                # Patch materials will redirect to their parent material
                parent_vmat = mat.patch_of[:-4] + ".vmat" if mat.patch_of.endswith(".vmt") else mat.patch_of
                if path in ir.assets:
                    ir.assets[path].strategy = "drop"
                    ir.assets[path].target_path = parent_vmat
                continue

            if mat.origin == "pakfile":
                mat.pbr_plan = "rule_only"
                if path in ir.assets:
                    ir.assets[path].strategy = "convert_custom"
                    vmat_rel = path[:-4] + ".vmat" if path.endswith(".vmt") else f"{path}.vmat"
                    ir.assets[path].target_path = vmat_rel
                continue

            # Tool or missing (external Source 1) material
            target: str | None = None
            tier = "none"

            if path in exact_mats:
                cand = exact_mats[path]
                if self.cs2_index is None or (
                    self.cs2_index.has_material(cand) and self.cs2_index.is_material_healthy(cand)
                ):
                    target, tier = cand, "exact"

            exact_vmat = path[:-4] + ".vmat" if path.endswith(".vmt") else f"{path}.vmat"
            if (
                target is None
                and self.cs2_index is not None
                and self.cs2_index.has_material(exact_vmat)
                and self.cs2_index.is_material_healthy(exact_vmat)
            ):
                target, tier = exact_vmat, "exact"

            # Tier 3: extract authentic original Source 1 .vmt/.vtf from mounted VPK before guessing
            if (
                target is None
                and not mat.is_tool_material
                and self.s1_vpk_bank is not None
                and self.s1_vpk_bank.has_file(path)
            ):
                mat.origin = "csgo_vpk"
                mat.pbr_plan = "rule_only"
                if path in ir.assets:
                    ir.assets[path].origin = "csgo_vpk"
                    ir.assets[path].strategy = "convert_custom"
                    ir.assets[path].target_path = exact_vmat
                mat_s1_vpk_hits += 1
                continue

            if target is None and self.cs2_index is not None:
                target, tier = self.cs2_index.find_best_material_candidate(path)

            if target is None and self.allow_semantic_fallback and not mat.is_tool_material:
                fb_target, _ = self._semantic_fallback_vmat(path)
                if fb_target is not None:
                    target, tier = fb_target, "semantic"

            if target is not None:
                mat.pbr_plan = "native_replace"
                if path in ir.assets:
                    ir.assets[path].strategy = "map_to_cs2_native"
                    ir.assets[path].target_path = target
                if not mat.is_tool_material:
                    if tier == "exact":
                        mat_exact_hits += 1
                    elif tier == "stem":
                        mat_stem_hits += 1
                    else:
                        mat_semantic_hits += 1
            else:
                mat.pbr_plan = "unresolved"
                if not mat.is_tool_material:
                    mat_unresolved += 1

        # 2. Resolve models
        mdl_exact_hits = 0
        mdl_s1_vpk_hits = 0
        mdl_stem_hits = 0
        mdl_semantic_hits = 0
        mdl_unresolved = 0
        hl2_like_models = 0

        for path, asset in ir.assets.items():
            if asset.kind != "model" or asset.origin == "pakfile":
                continue

            target_mdl: str | None = None
            mdl_tier = "none"
            exact_vmdl = path[:-4] + ".vmdl" if path.endswith(".mdl") else f"{path}.vmdl"

            # Priority 1: identical-path native CS2 HD remake (verified healthy in local VPK)
            if (
                self.cs2_index is not None
                and self.cs2_index.has_model(exact_vmdl)
                and self.cs2_index.is_model_healthy(exact_vmdl)
            ):
                target_mdl, mdl_tier = exact_vmdl, "exact"

            # Priority 2 (Tier 3): authentic original .mdl in mounted Source 1 VPK/dir
            if target_mdl is None and self.s1_vpk_bank is not None and self.s1_vpk_bank.has_file(path):
                asset.origin = "csgo_vpk"
                asset.strategy = "convert_custom"
                asset.target_path = exact_vmdl
                mdl_s1_vpk_hits += 1
                continue

            # Priority 3 (Tier 2): curated YAML exact substitutes & prefix rewrites
            if target_mdl is None and path in exact_mdls:
                cand = exact_mdls[path]
                if self.cs2_index is None or (
                    self.cs2_index.has_model(cand) and self.cs2_index.is_model_healthy(cand)
                ):
                    target_mdl, mdl_tier = cand, "exact"

            if target_mdl is None and self.cs2_index is not None:
                for rule in mdl_prefixes:
                    fp = str(rule.get("from_prefix", "")).lower()
                    tp = str(rule.get("to_prefix", "")).lower()
                    if fp and path.startswith(fp):
                        rewritten = (tp + path[len(fp) :]).replace(".mdl", ".vmdl")
                        if self.cs2_index.has_model(rewritten) and self.cs2_index.is_model_healthy(rewritten):
                            target_mdl, mdl_tier = rewritten, "exact"
                            break

            if target_mdl is None and self.cs2_index is not None:
                target_mdl, mdl_tier = self.cs2_index.find_best_model_candidate(path)

            if target_mdl is None and self.allow_model_fallback:
                fb_mdl, _ = self._semantic_fallback_vmdl(path)
                if fb_mdl is not None:
                    target_mdl, mdl_tier = fb_mdl, "semantic"

            if target_mdl is not None:
                asset.strategy = "map_to_cs2_native"
                asset.target_path = target_mdl
                if mdl_tier == "exact":
                    mdl_exact_hits += 1
                elif mdl_tier == "stem":
                    mdl_stem_hits += 1
                else:
                    mdl_semantic_hits += 1
            else:
                asset.strategy = "unresolved"
                mdl_unresolved += 1
                if any(
                    tok in path
                    for tok in ("props_c17", "props_wasteland", "props_lab", "props_combine", "props_junk")
                ):
                    hl2_like_models += 1

        # 3. Emit concise resolution diagnostics
        idx_mode = "本地 CS2 VPK 实机校验" if self.cs2_index is not None else "纯离线规则表（未加载 CS2 VPK）"
        if self.s1_vpk_bank is not None:
            idx_mode += " + Tier 3 Source 1 VPK"
        ir.add_diagnostic(
            severity="info",
            code="ASSET_RESOLVE_MAT_SUMMARY",
            category="material",
            message=(
                f"外部材质解析（{idx_mode}）：精确命中 CS2 原生 {mat_exact_hits} 个，"
                + (f"Tier 3 原版 VPK 抽提 {mat_s1_vpk_hits} 个，" if mat_s1_vpk_hits else "")
                + f"文件名匹配 {mat_stem_hits} 个，语义兜底替换 {mat_semantic_hits} 个，"
                f"仍未解析 {mat_unresolved} 个。"
            ),
            fix_hint=(
                "语义兜底材质可彻底避免紫黑格子，进 Hammer 2 后可按实际美术观感微调。"
                if mat_semantic_hits > 0
                else None
            ),
        )
        ir.add_diagnostic(
            severity="warn" if mdl_unresolved > 0 else "info",
            code="ASSET_RESOLVE_MODEL_SUMMARY",
            category="asset",
            message=(
                f"外部模型解析（{idx_mode}）：精确命中 CS2 原生 {mdl_exact_hits} 个，"
                + (f"Tier 3 原版 VPK 抽提 {mdl_s1_vpk_hits} 个，" if mdl_s1_vpk_hits else "")
                + f"文件名匹配 {mdl_stem_hits} 个，语义替代 {mdl_semantic_hits} 个，"
                f"仍缺失 {mdl_unresolved} 个"
                + (f"（其中约 {hl2_like_models} 个疑似 HL2/GMod 跨游戏模型）。" if hl2_like_models else "。")
            ),
            fix_hint=(
                "已用 CS2 原生相近模型消灭红字 ERROR；如需 100% 还原外观，"
                "可在 Tier 3 提取原模或进 Hammer 2 替换。"
                if mdl_semantic_hits > 0 and mdl_unresolved == 0
                else (
                    "缺失的 CS:GO Legacy / HL2 模型可在 Tier 3 模式提取，或在 mappings/models/ 中补充替代。"
                    if mdl_unresolved > 0
                    else None
                )
            ),
        )
        return ir
