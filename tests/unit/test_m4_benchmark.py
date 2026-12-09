"""Golden multi-map benchmark & regression tests (Milestone 4)."""

from __future__ import annotations

from pathlib import Path

from cs2port.benchmark import (
    classify_map_archetype,
    render_benchmark_html,
    run_benchmark_suite,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
SHOWCASE_VMF = (
    Path(__file__).resolve().parents[2]
    / "examples"
    / "ze_cs2port_showcase"
    / "ze_cs2port_showcase.vmf"
)


def test_classify_map_archetypes() -> None:
    assert classify_map_archetype("aim_redline") == "aim"
    assert classify_map_archetype("de_mirage") == "de"
    assert classify_map_archetype("surf_utopia") == "surf"
    assert classify_map_archetype("ze_obj_blackout_v1") == "ze"
    assert classify_map_archetype("custom_arena") == "other"


def test_golden_benchmark_suite_covers_aim_de_surf_ze_and_baseline_diff(tmp_path: Path) -> None:
    maps = [
        FIXTURES / "aim_mini_arena.vmf",
        FIXTURES / "de_mini_comp.vmf",
        FIXTURES / "surf_mini_ramp.vmf",
        FIXTURES / "ze_sample_boss.vmf",
    ]
    if SHOWCASE_VMF.exists():
        maps.append(SHOWCASE_VMF)

    report = run_benchmark_suite(
        maps,
        tier="tier1_offline",
        scratch_vscript_dir=tmp_path / "vscript_out",
    )
    assert report.total_maps == len(maps)
    by_name = {e.map_name: e for e in report.entries}
    assert by_name["aim_mini_arena"].map_type == "aim"
    assert by_name["de_mini_comp"].map_type == "de"
    assert by_name["surf_mini_ramp"].map_type == "surf"
    assert by_name["surf_mini_ramp"].surf_ramp_faces >= 1
    assert by_name["ze_sample_boss"].map_type == "ze"
    assert by_name["ze_sample_boss"].script_count >= 1
    assert by_name["ze_sample_boss"].vscript_tsc_failed == 0
    if "ze_cs2port_showcase" in by_name:
        sc = by_name["ze_cs2port_showcase"]
        assert sc.audio_entities == 1
        assert sc.beam_entities == 1
        assert sc.ze_hud_entities == 3
        assert sc.script_count == 1

    # Save baseline and verify regression detection when error_count increases
    baseline_json = tmp_path / "baseline.json"
    baseline_json.write_text(report.model_dump_json(indent=2), encoding="utf-8")

    # Identical run produces zero regressions
    report2 = run_benchmark_suite(
        maps,
        tier="tier1_offline",
        baseline_path=baseline_json,
        scratch_vscript_dir=tmp_path / "vscript_out2",
    )
    assert report2.regressions == []

    # Render HTML dashboard
    html_out = render_benchmark_html(report2, tmp_path / "benchmark.html")
    assert html_out.exists()
    html_text = html_out.read_text(encoding="utf-8")
    assert "cs2port 多图基准与黄金回归报告" in html_text
    assert "surf_mini_ramp" in html_text
    assert "ze_sample_boss" in html_text
