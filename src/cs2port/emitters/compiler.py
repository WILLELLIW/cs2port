"""Wrapper around CS2 Workshop Tools resourcecompiler.exe with structured log parsing."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from pydantic import BaseModel, Field


class CompileResult(BaseModel):
    """Structured result from invoking Valve's resourcecompiler.exe."""

    command: list[str]
    returncode: int
    total_requested: int = 0
    compiled_count: int = 0
    failed_count: int = 0
    error_lines: list[str] = Field(default_factory=list)
    stdout_tail: str = ""
    log_path: str | None = None


def compile_resources(
    resourcecompiler_exe: Path,
    resource_files: list[Path],
    *,
    work_dir: Path,
    force: bool = False,
    timeout_sec: int = 600,
) -> CompileResult:
    """Invoke CS2 resourcecompiler.exe on a list of addon content files (.vmat/.vmdl/.vmap)."""
    rc_path = Path(resourcecompiler_exe).resolve()
    if not rc_path.exists():
        raise FileNotFoundError(f"resourcecompiler.exe not found: {rc_path}")

    work_dir.mkdir(parents=True, exist_ok=True)
    filelist_path = work_dir / "resourcecompiler_filelist.txt"
    filelist_path.write_text(
        "\n".join(str(p.resolve()) for p in resource_files) + "\n",
        encoding="utf-8",
    )

    cmd = [
        str(rc_path),
        "-retail",
        "-nop4",
        "-game",
        "csgo",
        "-filelist",
        str(filelist_path),
    ]
    if force:
        cmd.insert(3, "-f")

    proc = subprocess.run(
        cmd,
        cwd=str(rc_path.parent),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="ignore",
        timeout=timeout_sec,
        check=False,
    )

    full_output = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
    log_path = work_dir / "resourcecompiler.log"
    log_path.write_text(full_output, encoding="utf-8")

    # Parse standard resourcecompiler summary lines & errors
    compiled_count = 0
    failed_count = 0
    error_lines: list[str] = []
    for line in full_output.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        low = stripped.lower()
        m_summary = re.search(r"(?:ok|error):\s*(\d+)\s+compiled,\s*(\d+)\s+failed", low)
        if m_summary:
            compiled_count = int(m_summary.group(1))
            failed_count = int(m_summary.group(2))
            continue
        m_ok = re.search(r"(\d+)\s+compiled\s+successfully", low)
        if m_ok:
            compiled_count = int(m_ok.group(1))
            continue
        if ("error" in low or "failed" in low) and "0 failed" not in low and "0 errors" not in low:
            if len(error_lines) < 50:
                error_lines.append(stripped)

    if compiled_count == 0 and proc.returncode == 0 and failed_count == 0:
        compiled_count = len(resource_files)

    tail = "\n".join(full_output.splitlines()[-25:])
    return CompileResult(
        command=cmd,
        returncode=proc.returncode,
        total_requested=len(resource_files),
        compiled_count=compiled_count,
        failed_count=failed_count,
        error_lines=error_lines,
        stdout_tail=tail,
        log_path=str(log_path),
    )
