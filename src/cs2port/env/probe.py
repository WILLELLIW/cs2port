"""Detect local Steam libraries, CS2 Workshop Tools, CS:GO Legacy, and helper CLIs."""

from __future__ import annotations

import os
import platform
import re
import shutil
import sys
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from cs2port.env.tools import find_bspsource

RunTier = Literal["tier1_offline", "tier2_cs2_mapped", "tier3_full_legacy"]


class EnvironmentReport(BaseModel):
    """Structured report emitted by `cs2port doctor`."""

    platform: str
    python_version: str
    steam_path: str | None = None
    steam_libraries: list[str] = Field(default_factory=list)
    cs2_root: str | None = None
    cs2_resourcecompiler: str | None = None
    cs2_source1import: str | None = None
    cs2_import_scripts_dir: str | None = None
    cs2_pak01_vpk: str | None = None
    cs2_addons_content_dir: str | None = None
    csgo_legacy_root: str | None = None
    csgo_pak01_vpk: str | None = None
    s1_extra_vpks: list[str] = Field(default_factory=list)
    external_tools: dict[str, str | None] = Field(default_factory=dict)
    tier: RunTier = "tier1_offline"
    tier_summary: str = ""
    recommendations: list[str] = Field(default_factory=list)

    def all_s1_vpk_paths(self) -> list[Path]:
        """Return ordered, deduplicated Tier 3 Source 1 VPKs (CS:GO Legacy -> CS:S -> HL2)."""
        out: list[Path] = []
        seen: set[str] = set()
        raw_list = ([self.csgo_pak01_vpk] if self.csgo_pak01_vpk else []) + list(
            self.s1_extra_vpks
        )
        for item in raw_list:
            p = Path(item)
            key = str(p.resolve()).lower() if p.exists() else str(p).lower()
            if key not in seen:
                seen.add(key)
                out.append(p)
        return out


def _detect_steam_path() -> Path | None:
    env_override = os.environ.get("CS2PORT_STEAM_PATH")
    if env_override:
        candidate = Path(env_override)
        if candidate.exists():
            return candidate

    if sys.platform == "win32":
        import winreg

        reg_targets = [
            (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam", "SteamPath"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam", "InstallPath"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Valve\Steam", "InstallPath"),
        ]
        for root, subkey, value_name in reg_targets:
            try:
                with winreg.OpenKey(root, subkey) as key:
                    val, _ = winreg.QueryValueEx(key, value_name)
                    if val:
                        path = Path(str(val))
                        if path.exists():
                            return path
            except OSError:
                continue

    for fallback in (
        Path.home() / ".local" / "share" / "Steam",
        Path.home() / ".steam" / "steam",
        Path(r"C:\Program Files (x86)\Steam"),
        Path(r"D:\Steam"),
    ):
        if fallback.exists():
            return fallback
    return None


def parse_steam_libraries(vdf_path: Path) -> list[Path]:
    """Parse Steam libraryfolders.vdf and return existing library root directories."""
    if not vdf_path.exists():
        return []
    text = vdf_path.read_text(encoding="utf-8", errors="ignore")
    matches = re.findall(r'"path"\s+"([^"]+)"', text)
    libraries: list[Path] = []
    seen: set[str] = set()
    for raw in matches:
        normalized = Path(raw.replace("\\\\", "\\"))
        key = str(normalized).lower()
        if key not in seen and normalized.exists():
            seen.add(key)
            libraries.append(normalized)
    return libraries


def _which_or_env(env_var: str, candidates: list[str]) -> str | None:
    override = os.environ.get(env_var)
    if override and Path(override).exists():
        return str(Path(override))
    for name in candidates:
        found = shutil.which(name)
        if found:
            return found
    return None


def probe_environment(steam_path_override: Path | None = None) -> EnvironmentReport:
    """Inspect local machine for Steam, CS2 Tools, CS:GO Legacy, and companion CLIs."""
    steam_path = steam_path_override or _detect_steam_path()
    libraries: list[Path] = []
    if steam_path:
        libraries.append(steam_path)
        for lib in parse_steam_libraries(steam_path / "steamapps" / "libraryfolders.vdf"):
            if all(str(lib).lower() != str(existing).lower() for existing in libraries):
                libraries.append(lib)

    cs2_root: Path | None = None
    csgo_legacy_root: Path | None = None
    for lib in libraries:
        candidate = lib / "steamapps" / "common" / "Counter-Strike Global Offensive"
        if candidate.exists():
            if (candidate / "game" / "csgo" / "pak01_dir.vpk").exists() and cs2_root is None:
                cs2_root = candidate
            if (candidate / "csgo" / "pak01_dir.vpk").exists() and csgo_legacy_root is None:
                csgo_legacy_root = candidate
        # Also detect standalone Steam console `download_depot 730 731` output without moving files
        depot_731 = lib / "steamapps" / "content" / "app_730" / "depot_731"
        if (depot_731 / "csgo" / "pak01_dir.vpk").exists() and csgo_legacy_root is None:
            csgo_legacy_root = depot_731

    def _opt(base: Path | None, rel: str) -> str | None:
        if base is None:
            return None
        target = base / rel
        return str(target) if target.exists() else None

    cs2_rc = _opt(cs2_root, "game/bin/win64/resourcecompiler.exe")
    cs2_s1import = _opt(cs2_root, "game/bin/win64/source1import.exe")
    cs2_scripts = _opt(cs2_root, "game/csgo/import_scripts")
    cs2_pak = _opt(cs2_root, "game/csgo/pak01_dir.vpk")
    cs2_addons = _opt(cs2_root, "content/csgo_addons")
    csgo_pak = _opt(csgo_legacy_root, "csgo/pak01_dir.vpk")

    # Auto-discover sidecar CS:GO Legacy VPK (e.g. downloaded via DepotDownloader into work/csgo_legacy)
    if csgo_pak is None and steam_path_override is None:
        sidecar_dirs: list[Path] = []
        env_legacy = os.environ.get("CS2PORT_CSGO_LEGACY_DIR")
        if env_legacy:
            sidecar_dirs.append(Path(env_legacy))
        sidecar_dirs.extend(
            [
                Path.cwd() / "work" / "csgo_legacy",
                Path(__file__).resolve().parents[3] / "work" / "csgo_legacy",
            ]
        )
        for sdir in sidecar_dirs:
            for cand in (sdir / "csgo" / "pak01_dir.vpk", sdir / "pak01_dir.vpk"):
                if cand.exists():
                    csgo_legacy_root = sdir
                    csgo_pak = str(cand.resolve())
                    break
            if csgo_pak is not None:
                break

    # Auto-discover CS:S (`cstrike_pak_dir.vpk`) and HL2 (`hl2_*_dir.vpk`, ep1/ep2) VPKs
    s1_extra_vpks: list[str] = []
    seen_s1: set[str] = set()
    if csgo_pak:
        seen_s1.add(str(Path(csgo_pak).resolve()).lower())

    def _add_s1_vpk(path: Path) -> None:
        if not path.is_file():
            return
        # Guard against header-only dedicated-server `_dir.vpk` stubs (missing `*_000.vpk` data chunks)
        low_name = path.name.lower()
        if low_name.endswith("_dir.vpk") and path.stat().st_size > 1024:
            chunk0 = path.with_name(path.name[:-7] + "000.vpk")
            if not chunk0.is_file():
                return
        key = str(path.resolve()).lower()
        if key not in seen_s1:
            seen_s1.add(key)
            s1_extra_vpks.append(str(path.resolve()))

    def _scan_s1_tree(base: Path) -> None:
        if not base.exists():
            return
        # Prioritize CS:S over HL2 base over episodic packs
        ordered_rels = (
            "cstrike/cstrike_pak_dir.vpk",
            "cstrike_pak_dir.vpk",
            "hl2/hl2_textures_dir.vpk",
            "hl2/hl2_misc_dir.vpk",
            "hl2/hl2_sound_misc_dir.vpk",
            "sourceengine/hl2_textures_dir.vpk",
            "sourceengine/hl2_misc_dir.vpk",
            "sourceengine/hl2_sound_misc_dir.vpk",
            "hl2_textures_dir.vpk",
            "hl2_misc_dir.vpk",
            "hl2_sound_misc_dir.vpk",
            "episodic/ep1_pak_dir.vpk",
            "ep2/ep2_pak_dir.vpk",
        )
        for rel in ordered_rels:
            _add_s1_vpk(base / rel)

    for lib in libraries:
        for game_dir in (
            lib / "steamapps" / "common" / "Counter-Strike Source",
            lib / "steamapps" / "common" / "Half-Life 2",
            lib / "steamapps" / "common" / "GarrysMod",
            lib / "steamapps" / "content" / "app_232330",
        ):
            _scan_s1_tree(game_dir)

    if steam_path_override is None:
        env_extra = os.environ.get("CS2PORT_S1_VPK_DIRS", "")
        for raw_entry in env_extra.split(os.pathsep):
            tok = raw_entry.strip()
            if not tok:
                continue
            ep = Path(tok)
            if ep.is_file() and ep.suffix.lower() == ".vpk":
                _add_s1_vpk(ep)
            elif ep.is_dir():
                _scan_s1_tree(ep)
                for vpk in sorted(ep.glob("*_dir.vpk")):
                    _add_s1_vpk(vpk)

        for sidecar_css in (
            Path.cwd() / "work" / "css_hl2",
            Path(__file__).resolve().parents[3] / "work" / "css_hl2",
        ):
            _scan_s1_tree(sidecar_css)

    bspsrc_found = find_bspsource()
    external_tools = {
        "source2viewer_cli": _which_or_env(
            "CS2PORT_S2V_CLI", ["Source2Viewer-CLI", "Decompiler", "Decompiler.exe"]
        ),
        "bspsource": str(bspsrc_found) if bspsrc_found else None,
        "java": shutil.which("java"),
        "node": shutil.which("node"),
        "tsc": shutil.which("tsc"),
        "git": shutil.which("git"),
    }

    recommendations: list[str] = []
    has_cs2_tools = cs2_rc is not None and cs2_pak is not None
    has_csgo = csgo_pak is not None or len(s1_extra_vpks) > 0

    if has_cs2_tools and has_csgo:
        tier: RunTier = "tier3_full_legacy"
        extra_note = (
            f" + {len(s1_extra_vpks)} 个 CS:S/HL2 扩展 VPK" if s1_extra_vpks else ""
        )
        tier_summary = (
            f"Tier 3（完整模式）：本机同时具备 CS2 Workshop Tools 与 Source 1 原版资源{extra_note}。"
        )
    elif has_cs2_tools:
        tier = "tier2_cs2_mapped"
        tier_summary = (
            "Tier 2（CS2 映射降级模式）：本机已具备 CS2 Workshop Tools，缺少 CS:GO Legacy；"
            "老图原版素材将优先通过映射表替换为 CS2 原生资产。"
        )
    else:
        tier = "tier1_offline"
        tier_summary = (
            "Tier 1（纯离线模式）：未检出本地 CS2 Workshop Tools；"
            "可执行深度体检、资产与实体分析、离线导出工程与报告，但无法自动编译 .vmap_c。"
        )
        recommendations.append(
            "在 Steam 中安装 Counter-Strike 2 并勾选「Counter-Strike 2 Workshop Tools」DLC，"
            "以启用自动编译与 CS2 原生资产校验。"
        )

    if has_cs2_tools and not s1_extra_vpks:
        recommendations.append(
            "若老图引用了 CS:S / HL2 独有模型或贴图（如 computer_monitor 碎块、alarm1.wav），"
            "可运行 `pwsh scripts/fetch_css_hl2_vpk.ps1` 匿名拉取官方 App 232330 VPK "
            "到 work/css_hl2/ 自动挂载。"
        )

    if external_tools["source2viewer_cli"] is None:
        recommendations.append(
            "建议下载开源 Source2Viewer-CLI 并加入 PATH（或设 CS2PORT_S2V_CLI），"
            "用于 M1 阶段自动扫描 CS2 原生 VPK 资产索引。"
        )
    if external_tools["bspsource"] is None:
        recommendations.append(
            "若后续需要把 .bsp 反编译为 .vmf 参与几何导出（M2 阶段），"
            "请准备 BSPSource 并设置 CS2PORT_BSPSRC_JAR。"
        )
    if external_tools["tsc"] is None:
        recommendations.append(
            "若后续需要启用 ZE VScript → TypeScript cs_script 自动编译校验（M3 阶段），"
            "建议安装 TypeScript (`npm i -g typescript`)。"
        )

    return EnvironmentReport(
        platform=f"{platform.system()} {platform.release()} ({platform.machine()})",
        python_version=platform.python_version(),
        steam_path=str(steam_path) if steam_path else None,
        steam_libraries=[str(p) for p in libraries],
        cs2_root=str(cs2_root) if cs2_root else None,
        cs2_resourcecompiler=cs2_rc,
        cs2_source1import=cs2_s1import,
        cs2_import_scripts_dir=cs2_scripts,
        cs2_pak01_vpk=cs2_pak,
        cs2_addons_content_dir=cs2_addons,
        csgo_legacy_root=str(csgo_legacy_root) if csgo_legacy_root else None,
        csgo_pak01_vpk=csgo_pak,
        s1_extra_vpks=s1_extra_vpks,
        external_tools=external_tools,
        tier=tier,
        tier_summary=tier_summary,
        recommendations=recommendations,
    )
