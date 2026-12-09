"""Local CS2 addon discovery and direct `cs2.exe` launcher."""

from __future__ import annotations

import csv
import io
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from pydantic import BaseModel, Field

_ADDONINFO_MAPS_RE = re.compile(r'"maps"\s+"([^"]+)"', re.IGNORECASE)
_TEMPLATE_ADDONS = frozenset({"addon_template", "workshop_items"})


class LocalAddonInfo(BaseModel):
    """Metadata for a local unpacked addon under `game/csgo_addons/<name>`."""

    name: str
    game_dir: str
    content_dir: str | None = None
    compiled_maps: list[str] = Field(default_factory=list)
    addoninfo_maps: list[str] = Field(default_factory=list)
    has_tour_cfg: bool = False


class LaunchPlan(BaseModel):
    """Resolved `cs2.exe` launch command and working directory."""

    addon_name: str
    map_name: str | None = None
    cs2_exe: str
    cwd: str
    command: list[str]
    env_overrides: dict[str, str] = Field(default_factory=dict)


def parse_addoninfo_maps(addoninfo_path: Path) -> list[str]:
    """Extract declared map names from `addoninfo.txt`."""
    if not addoninfo_path.exists():
        return []
    text = addoninfo_path.read_text(encoding="utf-8", errors="ignore")
    maps: list[str] = []
    for match in _ADDONINFO_MAPS_RE.finditer(text):
        for token in match.group(1).split():
            cleaned = token.strip()
            if cleaned and cleaned not in maps:
                maps.append(cleaned)
    return maps


def list_local_addons(cs2_root: Path, *, include_templates: bool = False) -> list[LocalAddonInfo]:
    """Scan `game/csgo_addons/` (and `content/csgo_addons/`) for local CS2 addons."""
    root = Path(cs2_root).resolve()
    game_addons_dir = root / "game" / "csgo_addons"
    content_addons_dir = root / "content" / "csgo_addons"
    if not game_addons_dir.exists():
        return []

    addons: list[LocalAddonInfo] = []
    for entry in sorted(game_addons_dir.iterdir(), key=lambda p: p.name.lower()):
        if not entry.is_dir():
            continue
        if not include_templates and entry.name.lower() in _TEMPLATE_ADDONS:
            continue
        maps_dir = entry / "maps"
        compiled_maps = (
            sorted(p.stem for p in maps_dir.glob("*.vpk") if p.is_file())
            if maps_dir.exists()
            else []
        )
        addoninfo_maps = parse_addoninfo_maps(entry / "addoninfo.txt")
        content_cand = content_addons_dir / entry.name
        addons.append(
            LocalAddonInfo(
                name=entry.name,
                game_dir=str(entry),
                content_dir=str(content_cand) if content_cand.exists() else None,
                compiled_maps=compiled_maps,
                addoninfo_maps=addoninfo_maps,
                has_tour_cfg=(entry / "cfg" / "cs2port_tour.cfg").exists(),
            )
        )
    return addons


def resolve_local_addon(query: str, addons: list[LocalAddonInfo]) -> LocalAddonInfo:
    """Resolve an addon by exact name, `cs2port_<query>` shorthand, map name, or unique substring."""
    needle = query.strip().lower()
    if not needle:
        raise ValueError("Addon 名称不能为空。")

    # 1. Exact addon name match
    for addon in addons:
        if addon.name.lower() == needle:
            return addon

    # 2. Shorthand without `cs2port_` prefix (e.g. `ambustion` -> `cs2port_ambustion`)
    prefixed = f"cs2port_{needle}"
    for addon in addons:
        if addon.name.lower() == prefixed:
            return addon

    # 3. Exact compiled or declared map name match
    map_matches = [
        addon
        for addon in addons
        if any(m.lower() == needle for m in (*addon.compiled_maps, *addon.addoninfo_maps))
    ]
    if len(map_matches) == 1:
        return map_matches[0]
    if len(map_matches) > 1:
        names = ", ".join(a.name for a in map_matches)
        raise ValueError(f"地图名 '{query}' 匹配到多个 addon（{names}），请指定完整 addon 名。")

    # 4. Unique substring match on addon name or compiled map name
    sub_matches = [
        addon
        for addon in addons
        if needle in addon.name.lower()
        or any(needle in m.lower() for m in addon.compiled_maps)
    ]
    if len(sub_matches) == 1:
        return sub_matches[0]
    if len(sub_matches) > 1:
        names = ", ".join(a.name for a in sub_matches)
        raise ValueError(f"'{query}' 匹配到多个 addon（{names}），请指定更具体的名称。")

    avail = ", ".join(a.name for a in addons) if addons else "（无）"
    raise ValueError(f"未找到本地 addon '{query}'。当前可用：{avail}")


def resolve_addon_map(addon: LocalAddonInfo, requested_map: str | None = None) -> str | None:
    """Resolve which compiled `.vpk` map to load for an addon."""
    if requested_map:
        cleaned = requested_map.strip()
        if cleaned.lower().endswith(".vpk"):
            cleaned = cleaned[:-4]
        for cand in addon.compiled_maps:
            if cand.lower() == cleaned.lower():
                return cand
        avail = ", ".join(addon.compiled_maps) if addon.compiled_maps else "（无已编译 .vpk）"
        raise ValueError(
            f"addon '{addon.name}' 中未找到已编译地图 '{requested_map}'。当前可用：{avail}"
        )

    compiled_by_lower = {m.lower(): m for m in addon.compiled_maps}
    for declared in addon.addoninfo_maps:
        if declared.lower() in compiled_by_lower:
            return compiled_by_lower[declared.lower()]
    if addon.compiled_maps:
        return addon.compiled_maps[0]
    return None


def find_cs2_executable(cs2_root: Path) -> Path | None:
    """Locate the native `cs2` binary under `<cs2_root>/game/bin/`."""
    root = Path(cs2_root).resolve()
    candidates = (
        [root / "game" / "bin" / "win64" / "cs2.exe"]
        if sys.platform == "win32"
        else [
            root / "game" / "bin" / "linuxsteamrt64" / "cs2",
            root / "game" / "bin" / "win64" / "cs2.exe",
        ]
    )
    for cand in candidates:
        if cand.exists():
            return cand
    return None


def find_running_cs2_pids() -> list[int]:
    """Return PIDs of currently running `cs2.exe` / `cs2` processes."""
    if sys.platform == "win32":
        proc = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq cs2.exe", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            check=False,
        )
        pids: list[int] = []
        for row in csv.reader(io.StringIO(proc.stdout or "")):
            if len(row) >= 2 and row[0].strip().lower() == "cs2.exe":
                try:
                    pids.append(int(row[1].strip()))
                except ValueError:
                    continue
        return pids

    proc = subprocess.run(
        ["pgrep", "-x", "cs2"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="ignore",
        check=False,
    )
    pids = []
    for line in (proc.stdout or "").splitlines():
        try:
            pids.append(int(line.strip()))
        except ValueError:
            continue
    return pids


def terminate_cs2_processes(pids: list[int], *, timeout_sec: float = 8.0) -> list[int]:
    """Terminate the specified CS2 PIDs when the user explicitly opts into `--restart`."""
    stopped: list[int] = []
    for pid in pids:
        if sys.platform == "win32":
            res = subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                capture_output=True,
                text=True,
                check=False,
            )
            if res.returncode == 0:
                stopped.append(pid)
        else:
            try:
                os.kill(pid, 15)
                stopped.append(pid)
            except OSError:
                continue

    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        remaining = set(find_running_cs2_pids()) & set(pids)
        if not remaining:
            break
        time.sleep(0.25)
    return stopped


def build_cs2_launch_plan(
    cs2_root: Path,
    addon: LocalAddonInfo,
    *,
    map_name: str | None = None,
    auto_map: bool = True,
    tools: bool = True,
    insecure: bool = True,
    condebug: bool = True,
    worldwide: bool = True,
    extra_args: list[str] | None = None,
) -> LaunchPlan:
    """Build a direct `cs2.exe` command that mounts `<addon>` without Steam Launch Option conflicts."""
    cs2_exe = find_cs2_executable(cs2_root)
    if cs2_exe is None:
        raise FileNotFoundError(f"在 {cs2_root} 下未找到 cs2 可执行文件。")

    resolved_map = resolve_addon_map(addon, map_name) if (auto_map or map_name) else None

    cmd: list[str] = [str(cs2_exe), "-steam"]
    if worldwide:
        cmd.append("-worldwide")
    if tools:
        cmd.append("-tools")
    cmd.extend(["-addon", addon.name])
    if insecure:
        cmd.append("-insecure")
    if condebug:
        cmd.append("-condebug")
    if extra_args:
        cmd.extend(extra_args)
    if auto_map and resolved_map:
        cmd.extend(["+map_workshop", addon.name, resolved_map])

    return LaunchPlan(
        addon_name=addon.name,
        map_name=resolved_map,
        cs2_exe=str(cs2_exe),
        cwd=str(cs2_exe.parent),
        command=cmd,
        env_overrides={"SteamAppId": "730"},
    )


def launch_cs2(plan: LaunchPlan) -> int:
    """Spawn CS2 as a detached background process and return its PID."""
    env = os.environ.copy()
    env.update(plan.env_overrides)
    if sys.platform == "win32":
        creationflags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        proc = subprocess.Popen(
            plan.command,
            cwd=plan.cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            creationflags=creationflags,
        )
    else:
        proc = subprocess.Popen(
            plan.command,
            cwd=plan.cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            start_new_session=True,
        )
    return int(proc.pid)
