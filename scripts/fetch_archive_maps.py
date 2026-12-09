"""Download CS:GO community maps from the public Internet Archive mirror and decompress them.

Usage:
    python scripts/fetch_archive_maps.py ze/ze_obj_ambustion.bsp.bz2 ze/ze_obj_blackout_v1.bsp.bz2
"""

from __future__ import annotations

import bz2
import sys
import time
import urllib.request
from pathlib import Path

BASE_URL = "https://archive.org/download/csgo-community-maps/"
OUT_DIR = Path(__file__).resolve().parents[1] / "work" / "maps"
CHUNK = 1024 * 1024


def download(rel_path: str) -> Path:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    name = Path(rel_path).name
    bz2_path = OUT_DIR / name
    bsp_path = OUT_DIR / name.removesuffix(".bz2")

    if bsp_path.exists() and bsp_path.stat().st_size > 0:
        print(f"[skip] {bsp_path.name} already exists ({bsp_path.stat().st_size / 1e6:.1f} MB)")
        return bsp_path

    if not bz2_path.exists():
        url = BASE_URL + rel_path
        print(f"[download] {url}")
        req = urllib.request.Request(url, headers={"User-Agent": "cs2port/0.1"})
        tmp = bz2_path.with_suffix(".part")
        t0 = time.time()
        with urllib.request.urlopen(req, timeout=60) as resp, tmp.open("wb") as f:
            total = int(resp.headers.get("Content-Length") or 0)
            done = 0
            last = 0.0
            while True:
                buf = resp.read(CHUNK)
                if not buf:
                    break
                f.write(buf)
                done += len(buf)
                now = time.time()
                if now - last > 5:
                    pct = f"{done / total * 100:.1f}%" if total else "?"
                    print(f"  {name}: {done / 1e6:.1f} MB / {total / 1e6:.1f} MB ({pct})", flush=True)
                    last = now
        tmp.rename(bz2_path)
        print(f"[done] {name} in {time.time() - t0:.0f}s")

    print(f"[decompress] {bz2_path.name} -> {bsp_path.name}")
    with bz2.open(bz2_path, "rb") as src, bsp_path.open("wb") as dst:
        while True:
            buf = src.read(CHUNK * 8)
            if not buf:
                break
            dst.write(buf)
    print(f"[ok] {bsp_path} ({bsp_path.stat().st_size / 1e6:.1f} MB)")
    return bsp_path


if __name__ == "__main__":
    targets = sys.argv[1:] or ["ze/ze_obj_ambustion.bsp.bz2", "ze/ze_obj_blackout_v1.bsp.bz2"]
    for t in targets:
        download(t)
