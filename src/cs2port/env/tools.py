"""Managed helper tool discovery & portable BSPSource runner."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

_BSPSRC_LATEST_API = "https://api.github.com/repos/ata4/bspsrc/releases/latest"
_BSPSRC_JAVA17_ZIP = "https://github.com/ata4/bspsrc/releases/download/v1.4.3/bspsrc_1.4.3.zip"


def find_bspsource(extra_search_dirs: list[Path] | None = None) -> Path | None:
    """Locate bspsrc executable (.bat/.sh) or jar on the local machine."""
    for env_key in ("CS2PORT_BSPSRC", "CS2PORT_BSPSRC_JAR"):
        val = os.environ.get(env_key)
        if val and Path(val).exists():
            return Path(val).resolve()

    search_roots = list(extra_search_dirs or [])
    repo_root = Path(__file__).resolve().parents[3]
    for base in (Path.cwd(), repo_root):
        search_roots.extend(
            [
                base / "work" / "tools" / "bspsrc_v147",
                base / "work" / "tools" / "bspsrc_win",
                base / "work" / "tools" / "bspsrc",
            ]
        )

    has_java = shutil.which("java") is not None
    if sys.platform == "win32":
        preferred = ["bspsrc.jar", "bspsrc.bat"] if has_java else ["bspsrc.bat", "bspsrc.jar"]
    else:
        preferred = ["bspsrc.jar", "bspsrc.sh"] if has_java else ["bspsrc.sh", "bspsrc.jar"]
    for root in search_roots:
        for fname in preferred:
            cand = root / fname
            if cand.exists():
                return cand.resolve()

    for cmd in ("bspsrc", "bspsrc.bat", "bspsrc.sh"):
        found = shutil.which(cmd)
        if found:
            return Path(found).resolve()
    return None


def download_portable_bspsource(target_dir: Path) -> Path:
    """Download BSPSource: lightweight v1.4.3 jar if Java is present, else bundled-JRE release."""
    target_dir.mkdir(parents=True, exist_ok=True)
    if shutil.which("java") is not None:
        zip_path = target_dir / "bspsrc_1.4.3.zip"
        if not zip_path.exists():
            dreq = urllib.request.Request(_BSPSRC_JAVA17_ZIP, headers={"User-Agent": "cs2port/0.1"})
            with urllib.request.urlopen(dreq, timeout=120) as dresp, zip_path.open("wb") as out_f:
                while True:
                    buf = dresp.read(262144)
                    if not buf:
                        break
                    out_f.write(buf)
        with zipfile.ZipFile(zip_path) as zf:
            zf.extractall(target_dir)
        found = find_bspsource([target_dir])
        if found is not None:
            return found

    req = urllib.request.Request(
        _BSPSRC_LATEST_API,
        headers={"User-Agent": "cs2port/0.1", "Accept": "application/vnd.github+json"},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        rel = json.loads(resp.read().decode("utf-8"))

    assets = rel.get("assets", [])
    want_token = "windows" if sys.platform == "win32" else ("macos" if sys.platform == "darwin" else "linux")
    chosen = next(
        (a for a in assets if want_token in a["name"].lower() and a["name"].lower().endswith(".zip")),
        None,
    )
    if chosen is None:
        chosen = next((a for a in assets if a["name"].lower().endswith(".zip")), None)
    if chosen is None:
        raise RuntimeError("No downloadable BSPSource zip asset found in latest release.")

    zip_path = target_dir / chosen["name"]
    if not zip_path.exists():
        dreq = urllib.request.Request(
            chosen["browser_download_url"],
            headers={"User-Agent": "cs2port/0.1"},
        )
        with urllib.request.urlopen(dreq, timeout=180) as dresp, zip_path.open("wb") as out_f:
            while True:
                buf = dresp.read(262144)
                if not buf:
                    break
                out_f.write(buf)

    with zipfile.ZipFile(zip_path) as zf:
        zf.extractall(target_dir)

    found = find_bspsource([target_dir])
    if found is None:
        raise RuntimeError(f"BSPSource extracted to {target_dir} but launcher was not found.")
    return found


def decompile_bsp_to_vmf(
    bsp_path: Path,
    vmf_output: Path,
    *,
    bspsrc_path: Path | None = None,
    timeout_sec: int = 300,
) -> Path:
    """Decompile a Source 1 .bsp into an editable .vmf using BSPSource."""
    tool = bspsrc_path or find_bspsource()
    if tool is None:
        raise FileNotFoundError(
            "BSPSource not found. Set CS2PORT_BSPSRC or run with --auto-fetch-bspsrc."
        )

    bsp_abs = Path(bsp_path).resolve()
    vmf_abs = Path(vmf_output).resolve()
    vmf_abs.parent.mkdir(parents=True, exist_ok=True)
    if tool.suffix.lower() == ".jar":
        cmd = ["java", "-jar", str(tool), "-o", str(vmf_abs), str(bsp_abs)]
    else:
        cmd = [str(tool), "-o", str(vmf_abs), str(bsp_abs)]

    proc = subprocess.run(
        cmd,
        cwd=str(tool.parent),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="ignore",
        timeout=timeout_sec,
        check=False,
    )
    if proc.returncode != 0 or not vmf_abs.exists():
        msg = (proc.stderr or proc.stdout or "").strip()[-800:]
        raise RuntimeError(f"BSPSource failed (exit={proc.returncode}): {msg}")
    return vmf_abs


def find_tsc(extra_search_dirs: list[Path] | None = None) -> Path | None:
    """Locate TypeScript compiler (`tsc`) from env, PATH, or local portable work/tools/ts."""
    env_val = os.environ.get("CS2PORT_TSC")
    if env_val and Path(env_val).exists():
        return Path(env_val).resolve()

    on_path = shutil.which("tsc")
    if on_path:
        return Path(on_path).resolve()

    repo_root = Path(__file__).resolve().parents[3]
    bin_name = "tsc.cmd" if sys.platform == "win32" else "tsc"
    roots = list(extra_search_dirs or [])
    for base in (Path.cwd(), repo_root):
        roots.append(base / "work" / "tools" / "ts" / "node_modules" / ".bin")
    for root in roots:
        cand = root / bin_name
        if cand.exists():
            return cand.resolve()
    return None


def find_point_script_dts(cs2_root: Path | None) -> Path | None:
    """Locate Valve's official CS2 `point_script.d.ts` declaration file."""
    if cs2_root is None:
        return None
    root = Path(cs2_root)
    for rel in (
        "content/csgo_addons/cs_script_demo/maps/scripts/point_script.d.ts",
        "content/csgo/maps/editor/zoo/scripts/point_script.d.ts",
    ):
        cand = root / rel
        if cand.exists():
            return cand.resolve()
    return None


def run_tsc_check(
    tsconfig_path: Path,
    *,
    emit_js: bool = True,
    tsc_path: Path | None = None,
    timeout_sec: int = 60,
) -> tuple[str, str]:
    """Run `tsc -p <tsconfig.json>` and return (status, output) where status is passed/failed/skipped."""
    tool = tsc_path or find_tsc()
    if tool is None:
        return "skipped", "tsc not found"
    cmd = [str(tool), "-p", str(tsconfig_path.resolve())]
    if not emit_js:
        cmd.append("--noEmit")
    proc = subprocess.run(
        cmd,
        cwd=str(tsconfig_path.resolve().parent),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="ignore",
        timeout=timeout_sec,
        check=False,
    )
    output = ((proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")).strip()
    if proc.returncode != 0 and emit_js and "TS5033" in output:
        # Restricted temp dirs (e.g. %TEMP% under Windows pytest) can block tsgo file writes;
        # verify strict type safety with --noEmit so callers can still emit JS deterministically.
        proc2 = subprocess.run(
            [*cmd, "--noEmit"],
            cwd=str(tsconfig_path.resolve().parent),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            timeout=timeout_sec,
            check=False,
        )
        out2 = ((proc2.stdout or "") + ("\n" + proc2.stderr if proc2.stderr else "")).strip()
        return ("passed" if proc2.returncode == 0 else "failed"), out2
    return ("passed" if proc.returncode == 0 else "failed"), output
