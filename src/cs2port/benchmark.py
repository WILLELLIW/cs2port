"""Automated multi-map benchmark & golden regression runner (Milestone 4)."""

from __future__ import annotations

import html
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path

from pydantic import BaseModel, Field

from cs2port.emitters.s1_vpk_extract import Source1VpkBank
from cs2port.emitters.vscript_ts import export_vscripts_to_cs_script
from cs2port.env.vpk_index import Cs2AssetIndex
from cs2port.frontends import ingest_source1_map
from cs2port.passes import (
    AssetResolvePass,
    EntityAuditPass,
    LightingAssetAuditPass,
    PipelineRunner,
    SurfAuditPass,
)


def classify_map_archetype(map_name: str) -> str:
    low = map_name.lower()
    for prefix in ("ze_", "zm_", "surf_", "bhop_", "kz_", "aim_", "awp_", "de_", "cs_", "jb_", "mg_"):
        if low.startswith(prefix):
            return prefix.rstrip("_")
    return "other"


class MapBenchmarkEntry(BaseModel):
    """Standardized audit & porting metrics for one Source 1 map."""

    map_name: str
    map_path: str
    map_type: str
    file_size_mb: float
    elapsed_sec: float
    entity_count: int = 0
    connection_count: int = 0
    material_count: int = 0
    model_count: int = 0
    script_count: int = 0
    native_mapped_assets: int = 0
    custom_assets: int = 0
    missing_assets: int = 0
    asset_resolve_ratio: float = 1.0
    error_count: int = 0
    warning_count: int = 0
    info_count: int = 0
    ze_hud_entities: int = 0
    audio_entities: int = 0
    beam_entities: int = 0
    surf_ramp_faces: int = 0
    vscript_tsc_passed: int = 0
    vscript_tsc_failed: int = 0
    baseline_delta: dict[str, float] = Field(default_factory=dict)


class BenchmarkSuiteReport(BaseModel):
    """Aggregated golden regression report across multiple Source 1 maps."""

    generated_at: str
    tier: str
    cs2_index_enabled: bool
    total_maps: int = 0
    total_elapsed_sec: float = 0.0
    avg_resolve_ratio: float = 1.0
    total_errors: int = 0
    total_warnings: int = 0
    regressions: list[str] = Field(default_factory=list)
    entries: list[MapBenchmarkEntry] = Field(default_factory=list)


def benchmark_single_map(
    map_path: Path,
    *,
    cs2_index: Cs2AssetIndex | None = None,
    s1_vpk_bank: Source1VpkBank | None = None,
    cs2_root: Path | None = None,
    scratch_vscript_dir: Path | None = None,
) -> MapBenchmarkEntry:
    """Run deterministic M0-M4 audit & VScript checks on a single `.bsp` or `.vmf`."""
    t0 = time.perf_counter()
    p = Path(map_path).resolve()
    ir = ingest_source1_map(p)
    ir = PipelineRunner(
        [
            AssetResolvePass(
                cs2_index,
                allow_model_fallback=True,
                s1_vpk_bank=s1_vpk_bank,
            ),
            EntityAuditPass(),
            LightingAssetAuditPass(),
            SurfAuditPass(),
        ]
    ).run(ir)

    vscript_pass = 0
    vscript_fail = 0
    if ir.scripts and scratch_vscript_dir is not None:
        vs = export_vscripts_to_cs_script(
            p,
            ir,
            scratch_vscript_dir / p.stem,
            cs2_root=cs2_root,
        )
        vscript_pass = vs.passed_tsc
        vscript_fail = vs.failed_tsc

    assets = list(ir.assets.values())
    countable_assets = [a for a in assets if a.strategy != "drop"]
    native_mapped = sum(1 for a in countable_assets if a.strategy == "map_to_cs2_native")
    custom_cnt = sum(1 for a in countable_assets if a.strategy == "convert_custom")
    missing_cnt = sum(1 for a in countable_assets if a.strategy == "unresolved")
    resolve_ratio = (
        round((len(countable_assets) - missing_cnt) / len(countable_assets), 4)
        if countable_assets
        else 1.0
    )

    err_cnt = sum(1 for d in ir.diagnostics if d.severity == "error")
    warn_cnt = sum(1 for d in ir.diagnostics if d.severity == "warn")
    info_cnt = sum(1 for d in ir.diagnostics if d.severity == "info")

    ze_hud = sum(
        1
        for e in ir.entities.nodes
        if e.classname.lower() in {"game_text", "env_hudhint", "game_player_equip"}
    )
    audio_cnt = sum(1 for e in ir.entities.nodes if e.classname.lower() == "ambient_generic")
    beam_cnt = sum(1 for e in ir.entities.nodes if e.classname.lower() in {"env_beam", "env_laser"})
    surf_ramps = 0
    for d in ir.diagnostics:
        if d.code == "SURF_RAMP_SEAM_ADVISORY":
            m_ramp = re.search(r"检测到\s+(\d+)\s+个", d.message)
            if m_ramp:
                surf_ramps = int(m_ramp.group(1))

    return MapBenchmarkEntry(
        map_name=ir.meta.map_name,
        map_path=str(p),
        map_type=classify_map_archetype(ir.meta.map_name),
        file_size_mb=round(p.stat().st_size / 1_048_576.0, 3),
        elapsed_sec=round(time.perf_counter() - t0, 3),
        entity_count=len(ir.entities.nodes),
        connection_count=len(ir.entities.connections),
        material_count=len(ir.materials),
        model_count=sum(1 for a in assets if a.kind == "model"),
        script_count=len(ir.scripts),
        native_mapped_assets=native_mapped,
        custom_assets=custom_cnt,
        missing_assets=missing_cnt,
        asset_resolve_ratio=resolve_ratio,
        error_count=err_cnt,
        warning_count=warn_cnt,
        info_count=info_cnt,
        ze_hud_entities=ze_hud,
        audio_entities=audio_cnt,
        beam_entities=beam_cnt,
        surf_ramp_faces=surf_ramps,
        vscript_tsc_passed=vscript_pass,
        vscript_tsc_failed=vscript_fail,
    )


def run_benchmark_suite(
    map_paths: list[Path],
    *,
    tier: str = "tier1_offline",
    cs2_index: Cs2AssetIndex | None = None,
    s1_vpk_bank: Source1VpkBank | None = None,
    cs2_root: Path | None = None,
    baseline_path: Path | None = None,
    scratch_vscript_dir: Path | None = None,
) -> BenchmarkSuiteReport:
    """Execute golden benchmark checks across `map_paths` and compare against optional baseline."""
    t0 = time.perf_counter()
    entries: list[MapBenchmarkEntry] = []
    for mp in map_paths:
        entries.append(
            benchmark_single_map(
                mp,
                cs2_index=cs2_index,
                s1_vpk_bank=s1_vpk_bank,
                cs2_root=cs2_root,
                scratch_vscript_dir=scratch_vscript_dir,
            )
        )

    regressions: list[str] = []
    if baseline_path and baseline_path.exists():
        raw_base = json.loads(baseline_path.read_text(encoding="utf-8"))
        prev_report = BenchmarkSuiteReport.model_validate(raw_base)
        prev_by_name = {e.map_name: e for e in prev_report.entries}
        for cur in entries:
            prev = prev_by_name.get(cur.map_name)
            if prev is None:
                continue
            d_err = cur.error_count - prev.error_count
            d_miss = cur.missing_assets - prev.missing_assets
            d_res = round(cur.asset_resolve_ratio - prev.asset_resolve_ratio, 4)
            cur.baseline_delta = {
                "error_count": float(d_err),
                "missing_assets": float(d_miss),
                "asset_resolve_ratio": d_res,
            }
            if d_err > 0:
                regressions.append(
                    f"{cur.map_name}: error_count increased {prev.error_count} -> {cur.error_count}"
                )
            if d_miss > 0:
                regressions.append(
                    f"{cur.map_name}: missing_assets increased {prev.missing_assets} -> {cur.missing_assets}"
                )
            if d_res < -0.01:
                regressions.append(
                    f"{cur.map_name}: resolve_ratio dropped "
                    f"{prev.asset_resolve_ratio:.2%} -> {cur.asset_resolve_ratio:.2%}"
                )
            if cur.vscript_tsc_failed > prev.vscript_tsc_failed:
                regressions.append(
                    f"{cur.map_name}: vscript_tsc_failed increased "
                    f"{prev.vscript_tsc_failed} -> {cur.vscript_tsc_failed}"
                )

    avg_res = (
        round(sum(e.asset_resolve_ratio for e in entries) / len(entries), 4)
        if entries
        else 1.0
    )
    return BenchmarkSuiteReport(
        generated_at=datetime.now(timezone.utc).isoformat(),
        tier=tier,
        cs2_index_enabled=cs2_index is not None,
        total_maps=len(entries),
        total_elapsed_sec=round(time.perf_counter() - t0, 3),
        avg_resolve_ratio=avg_res,
        total_errors=sum(e.error_count for e in entries),
        total_warnings=sum(e.warning_count for e in entries),
        regressions=regressions,
        entries=entries,
    )


def render_benchmark_html(report: BenchmarkSuiteReport, output_html: Path) -> Path:
    """Render a clean white-background Chinese HTML benchmark comparison dashboard."""
    rows_html: list[str] = []
    for e in report.entries:
        pct = f"{e.asset_resolve_ratio * 100:.1f}%"
        delta_bits: list[str] = []
        if e.baseline_delta:
            de = int(e.baseline_delta.get("error_count", 0))
            dm = int(e.baseline_delta.get("missing_assets", 0))
            if de != 0:
                delta_bits.append(f"Err {de:+d}")
            if dm != 0:
                delta_bits.append(f"Miss {dm:+d}")
        delta_txt = ", ".join(delta_bits) if delta_bits else "—"
        rows_html.append(
            "<tr>"
            f"<td><strong>{html.escape(e.map_name)}</strong></td>"
            f"<td><span class='badge'>{html.escape(e.map_type)}</span></td>"
            f"<td class='num'>{e.file_size_mb:.2f} MB</td>"
            f"<td class='num'>{e.entity_count} / {e.connection_count}</td>"
            f"<td class='num'>{e.material_count} / {e.model_count}</td>"
            f"<td class='num'>{pct} (缺 {e.missing_assets})</td>"
            f"<td class='num'>{e.error_count} / {e.warning_count}</td>"
            f"<td class='num'>{e.ze_hud_entities} / {e.audio_entities} / {e.vscript_tsc_passed}</td>"
            f"<td class='num'>{e.elapsed_sec:.2f}s</td>"
            f"<td class='num'>{html.escape(delta_txt)}</td>"
            "</tr>"
        )

    reg_section = ""
    if report.regressions:
        items = "".join(f"<li>{html.escape(r)}</li>" for r in report.regressions)
        reg_section = (
            f"<div class='alert'><strong>回归告警（{len(report.regressions)} 项）：</strong>"
            f"<ul>{items}</ul></div>"
        )

    cs2_idx_label = "开启" if report.cs2_index_enabled else "离线"
    doc = f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<title>cs2port 多图基准与回归报告</title>
<style>
  body {{
    font-family: "Microsoft YaHei", "Segoe UI", sans-serif;
    background: #ffffff;
    color: #1f2937;
    margin: 28px auto;
    max-width: 1180px;
    padding: 0 20px;
  }}
  h1 {{ font-size: 22px; margin: 0 0 6px; }}
  .meta {{ color: #6b7280; font-size: 13px; margin-bottom: 18px; }}
  .cards {{ display: grid; grid-template-columns: repeat(4, 1fr); gap: 12px; margin-bottom: 18px; }}
  .card {{ border: 1px solid #e5e7eb; border-radius: 8px; padding: 12px 14px; background: #fafafa; }}
  .card .label {{ font-size: 12px; color: #6b7280; }}
  .card .val {{ font-size: 22px; font-weight: 700; margin-top: 4px; color: #111827; }}
  .alert {{
    border: 1px solid #ef4444;
    background: #fef2f2;
    color: #991b1b;
    padding: 12px 14px;
    border-radius: 8px;
    margin-bottom: 16px;
  }}
  table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
  th, td {{ border-bottom: 1px solid #e5e7eb; padding: 9px 10px; text-align: left; }}
  th {{ background: #f3f4f6; font-weight: 600; color: #374151; }}
  td.num, th.num {{ text-align: right; font-variant-numeric: tabular-nums; }}
  .badge {{
    display: inline-block;
    padding: 2px 7px;
    border-radius: 10px;
    background: #e0f2fe;
    color: #0369a1;
    font-size: 11px;
    font-weight: 600;
  }}
</style>
</head>
<body>
  <h1>cs2port 多图基准与黄金回归报告</h1>
  <div class="meta">
    生成时间：{html.escape(report.generated_at)}
    | 环境分级：{html.escape(report.tier)}
    | CS2 原生索引：{cs2_idx_label}
  </div>
  <div class="cards">
    <div class="card">
      <div class="label">基准地图数</div>
      <div class="val">{report.total_maps}</div>
    </div>
    <div class="card">
      <div class="label">平均资产解析率</div>
      <div class="val">{report.avg_resolve_ratio * 100:.1f}%</div>
    </div>
    <div class="card">
      <div class="label">阻断 Error / 警告</div>
      <div class="val">{report.total_errors} / {report.total_warnings}</div>
    </div>
    <div class="card">
      <div class="label">总耗时</div>
      <div class="val">{report.total_elapsed_sec:.2f}s</div>
    </div>
  </div>
  {reg_section}
  <table>
    <thead>
      <tr>
        <th>地图</th><th>类型</th><th class="num">体积</th>
        <th class="num">实体 / I/O</th><th class="num">材质 / 模型</th>
        <th class="num">资产解析率</th><th class="num">Error / Warn</th>
        <th class="num">HUD / 音频 / TS</th><th class="num">耗时</th><th class="num">基线变化</th>
      </tr>
    </thead>
    <tbody>
      {"".join(rows_html)}
    </tbody>
  </table>
</body>
</html>
"""
    out = Path(output_html).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(doc, encoding="utf-8")
    return out
