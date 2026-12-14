"""Typer CLI entry point for cs2port."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from cs2port import __version__
from cs2port.benchmark import render_benchmark_html, run_benchmark_suite
from cs2port.emitters import (
    AtmosphereMode,
    S1VpkExtractSummary,
    Skybox3DSummary,
    Source1VpkBank,
    VmapPatchSummary,
    compile_resources,
    compile_vmap,
    decide_compile_vis,
    export_map_assets_and_materials,
    export_sounds_and_soundevents,
    export_vscripts_to_cs_script,
    export_ze_bridge,
    extract_3d_skybox_from_vmf,
    extract_s1_vpk_assets,
    import_custom_models,
    import_vmf_to_vmap,
    patch_imported_vmap_lighting_and_probes,
    patch_skybox3d_vmap_kv2,
    patch_vmdl_missing_materials,
    resolve_atmosphere_profile,
    select_cs2_sky_material,
    write_addon_info,
    write_tour_config,
)
from cs2port.env import (
    Cs2AssetIndex,
    build_cs2_launch_plan,
    build_or_load_cs2_index,
    find_running_cs2_pids,
    launch_cs2,
    list_local_addons,
    probe_environment,
    resolve_local_addon,
    terminate_cs2_processes,
)
from cs2port.env.tools import decompile_bsp_to_vmf, download_portable_bspsource, find_bspsource
from cs2port.frontends import ingest_source1_map
from cs2port.passes import (
    AssetResolvePass,
    EntityAuditPass,
    LightingAssetAuditPass,
    PipelineRunner,
    SurfAuditPass,
)
from cs2port.passes.vmf_rewrite import rewrite_vmf_for_cs2
from cs2port.plugins.onnx_pbr import create_pbr_enhancer
from cs2port.report import render_html_report

app = typer.Typer(
    name="cs2port",
    help="CS:GO / Source 1 -> CS2 开源地图移植与体检流水线",
    no_args_is_help=True,
)
console = Console()


@app.command()
def version() -> None:
    """打印 cs2port 当前版本。"""
    console.print(f"cs2port {__version__}")


@app.command()
def doctor(
    as_json: Annotated[
        bool,
        typer.Option("--json", help="以 JSON 格式输出环境检测结果。"),
    ] = False,
) -> None:
    """检测本机 Steam、CS2 Workshop Tools、CS:GO Legacy 与外部 CLI 工具链。"""
    report = probe_environment()
    if as_json:
        typer.echo(report.model_dump_json(indent=2))
        return

    console.print(
        Panel.fit(
            f"[bold]{report.tier_summary}[/bold]\n"
            f"平台：{report.platform} | Python {report.python_version}",
            title="cs2port doctor",
        )
    )

    table = Table(title="核心路径检测", show_header=True)
    table.add_column("组件", style="cyan")
    table.add_column("状态")
    table.add_column("路径 / 说明")

    rows = [
        ("Steam 目录", report.steam_path),
        ("CS2 本体 VPK", report.cs2_pak01_vpk),
        ("CS2 resourcecompiler", report.cs2_resourcecompiler),
        ("CS2 source1import", report.cs2_source1import),
        ("CS2 import_scripts", report.cs2_import_scripts_dir),
        ("CS2 addons content", report.cs2_addons_content_dir),
        ("CS:GO Legacy VPK", report.csgo_pak01_vpk),
        (
            "CS:S / HL2 扩展 VPK",
            f"{len(report.s1_extra_vpks)} 个 ({', '.join(Path(p).name for p in report.s1_extra_vpks)})"
            if report.s1_extra_vpks
            else None,
        ),
    ]
    for label, val in rows:
        status = "[green]OK[/green]" if val else "[yellow]缺失[/yellow]"
        table.add_row(label, status, val or "-")
    console.print(table)

    ext_table = Table(title="辅助外部 CLI", show_header=True)
    ext_table.add_column("工具", style="cyan")
    ext_table.add_column("状态")
    ext_table.add_column("路径")
    for name, val in report.external_tools.items():
        status = "[green]OK[/green]" if val else "[dim]未安装[/dim]"
        ext_table.add_row(name, status, val or "-")
    console.print(ext_table)

    if report.recommendations:
        console.print("\n[bold]建议：[/bold]")
        for rec in report.recommendations:
            console.print(f"  - {rec}")


def _try_load_local_cs2_index(use_cs2_index: bool) -> Cs2AssetIndex | None:
    if not use_cs2_index:
        return None
    env_report = probe_environment()
    if not env_report.cs2_root:
        return None
    cache_dir = Path("work") / "cache"
    return build_or_load_cs2_index(Path(env_report.cs2_root), cache_dir=cache_dir)


@app.command()
def inspect(
    map_path: Annotated[
        Path,
        typer.Argument(exists=True, readable=True, help="待体检的 .bsp 或 .vmf 地图文件。"),
    ],
    out: Annotated[
        Path | None,
        typer.Option("--out", "-o", help="输出目录（默认 work/<map_name>_inspect）。"),
    ] = None,
    dump_stage_ir: Annotated[
        bool,
        typer.Option("--dump-stage-ir", help="将每个 Pass 的中间 IR 快照落盘便于排错。"),
    ] = False,
    use_cs2_index: Annotated[
        bool,
        typer.Option("--cs2-index/--no-cs2-index", help="是否扫描本地 CS2 VPK 做原生资产映射校验。"),
    ] = True,
) -> None:
    """解析 Source 1 地图，执行资产映射与实体/ZE/光照体检，输出 map_ir.json 与 report.html。"""
    out_dir = out or (Path("work") / f"{map_path.stem}_inspect")
    out_dir.mkdir(parents=True, exist_ok=True)

    console.print(f"[bold]正在解析：[/bold]{map_path}")
    ir = ingest_source1_map(map_path)
    cs2_index = _try_load_local_cs2_index(use_cs2_index)

    runner = PipelineRunner(
        passes=[
            AssetResolvePass(cs2_index),
            EntityAuditPass(),
            LightingAssetAuditPass(),
            SurfAuditPass(),
        ]
    )
    snapshot_dir = (out_dir / "stages") if dump_stage_ir else None
    ir = runner.run(ir, snapshot_dir=snapshot_dir)

    ir_path = out_dir / "map_ir.json"
    html_path = out_dir / "report.html"
    ir.save_json(ir_path)
    render_html_report(ir, html_path)

    summary = ir.diagnostic_summary()
    table = Table(title=f"体检摘要：{ir.meta.map_name} ({ir.meta.map_archetype})")
    table.add_column("指标", style="cyan")
    table.add_column("数值", justify="right")
    fmt_str = (
        f"{ir.meta.source_format.upper()} (BSP v{ir.meta.bsp_version})"
        if ir.meta.bsp_version
        else "VMF"
    )
    table.add_row("源文件格式", fmt_str)
    table.add_row("实体数 / I/O 连接数", f"{len(ir.entities.nodes)} / {len(ir.entities.connections)}")
    table.add_row("I/O 断链数", str(ir.entities.dangling_connection_count))
    table.add_row(
        "资产数 / 材质数 / Pakfile 条目",
        f"{len(ir.assets)} / {len(ir.materials)} / {ir.meta.pakfile_entry_count}",
    )
    native_mapped = sum(1 for a in ir.assets.values() if a.strategy == "map_to_cs2_native")
    table.add_row("映射至 CS2 原生资产", str(native_mapped))
    table.add_row("VScript 脚本数", str(len(ir.scripts)))
    table.add_row("ZE 复杂度指标", str(ir.entities.ze_indicator_score))
    table.add_row("阻断错误 (Error)", f"[red]{summary['error']}[/red]")
    table.add_row("警告 (Warn)", f"[yellow]{summary['warn']}[/yellow]")
    table.add_row("提示 (Info)", f"[blue]{summary['info']}[/blue]")
    console.print(table)

    errors = [d for d in ir.diagnostics if d.severity == "error"]
    if errors:
        console.print("\n[bold red]高优先级阻断项：[/bold red]")
        for item in errors[:10]:
            console.print(f"  - [{item.code}] {item.message}")

    console.print(f"\n[green]已输出 IR：[/green]{ir_path.resolve()}")
    console.print(f"[green]已输出报告：[/green]{html_path.resolve()}")


@app.command()
def assets(
    map_path: Annotated[
        Path,
        typer.Argument(exists=True, readable=True, help="待提取和转换资产的 .bsp 或 .vmf 地图。"),
    ],
    out: Annotated[
        Path | None,
        typer.Option("--out", "-o", help="自定义输出目录（与 --addon 二选一）。"),
    ] = None,
    addon: Annotated[
        str | None,
        typer.Option("--addon", help="直接导出到本机 CS2 content/csgo_addons/<addon>/。"),
    ] = None,
    compile_vmat: Annotated[
        bool,
        typer.Option("--compile", help="导出后调用本机 resourcecompiler.exe 实机编译 .vmat。"),
    ] = False,
    synth_pbr: Annotated[
        bool,
        typer.Option("--synth-pbr/--no-synth-pbr", help="是否为缺法线的老材质合成基础法线与粗糙度贴图。"),
    ] = True,
    pbr_mode: Annotated[
        str,
        typer.Option(
            "--pbr-mode",
            help="PBR 合成后端：heuristic（默认 Sobel）/ onnx / deepbump（按需下载预训练权重）/ auto。",
        ),
    ] = "heuristic",
    onnx_model: Annotated[
        Path | None,
        typer.Option("--onnx-model", help="自定义外部 ONNX PBR 模型路径（可选，默认使用内置多尺度图）。"),
    ] = None,
    onnx_device: Annotated[
        str,
        typer.Option("--onnx-device", help="ONNX 执行设备：auto / cuda / dml / cpu。"),
    ] = "auto",
    workers: Annotated[
        int | None,
        typer.Option("--workers", help="多核 VTF 转换进程数（默认自动分配）。"),
    ] = None,
    use_cs2_index: Annotated[
        bool,
        typer.Option("--cs2-index/--no-cs2-index", help="是否扫描本地 CS2 VPK 做原生资产映射校验。"),
    ] = True,
) -> None:
    """解包 Pakfile，多核转出 PNG/PBR 贴图与 .vmat，可选调用 resourcecompiler.exe 编译验证。"""
    env_report = probe_environment()
    if addon:
        if not env_report.cs2_addons_content_dir:
            console.print("[red]未检出本机 CS2 content/csgo_addons 目录，无法使用 --addon。[/red]")
            raise typer.Exit(code=1)
        out_root = Path(env_report.cs2_addons_content_dir) / addon
    else:
        out_root = out or (Path("work") / f"{map_path.stem}_assets")

    console.print(f"[bold]正在解析并映射资产：[/bold]{map_path}")
    ir = ingest_source1_map(map_path)
    cs2_index = (
        build_or_load_cs2_index(Path(env_report.cs2_root), cache_dir=Path("work") / "cache")
        if (use_cs2_index and env_report.cs2_root)
        else None
    )
    ir = PipelineRunner([AssetResolvePass(cs2_index), EntityAuditPass(), LightingAssetAuditPass()]).run(ir)

    pbr_enhancer = None
    if synth_pbr:
        try:
            pbr_enhancer = create_pbr_enhancer(
                pbr_mode,
                model_path=onnx_model,
                cache_dir=Path("work") / "cache" / "models",
                device=onnx_device,
            )
        except (ValueError, RuntimeError, FileNotFoundError) as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(code=1) from exc

    console.print(f"[bold]正在解包并多核转换材质到：[/bold]{out_root.resolve()}")
    summary = export_map_assets_and_materials(
        map_path,
        ir,
        out_root,
        synthesize_pbr=synth_pbr,
        pbr_enhancer=pbr_enhancer,
        workers=workers,
    )
    ir.save_json(out_root / "map_ir.json")
    render_html_report(ir, out_root / "report.html")

    table = Table(title=f"资产导出摘要：{ir.meta.map_name}")
    table.add_column("项目", style="cyan")
    table.add_column("数量", justify="right")
    table.add_row("提取 Pakfile 原始文件", str(summary.extracted_raw_files))
    table.add_row("VTF -> PNG 成功 / 失败", f"{summary.converted_vtfs} / {len(summary.failed_vtfs)}")
    table.add_row("合成启发式 PBR (法线+粗糙度) 组数", str(summary.synthesized_pbr_pairs))
    table.add_row("PBR 合成后端", summary.pbr_backend)
    table.add_row("生成自定义 CS2 .vmat", str(len(summary.generated_vmats)))
    table.add_row("跳过 Patch 材质", str(summary.skipped_patch_materials))
    table.add_row("映射到 CS2 原生材质", str(len(summary.mapped_native_materials)))
    table.add_row("映射到 CS2 原生模型", str(len(summary.mapped_native_models)))
    table.add_row("提取自定义音频 / 模型文件", f"{summary.extracted_sounds} / {summary.extracted_models}")
    console.print(table)

    if summary.failed_vtfs:
        console.print(
            f"[yellow]有 {len(summary.failed_vtfs)} 个 VTF 解码失败，"
            "详见 material_manifest.json。[/yellow]"
        )

    if compile_vmat:
        if not env_report.cs2_resourcecompiler:
            console.print("[red]未检出本地 resourcecompiler.exe，跳过实机编译。[/red]")
            raise typer.Exit(code=1)
        if not addon:
            console.print(
                "[yellow]提示：resourcecompiler.exe 通常要求源文件位于 content/csgo_addons/<addon>/ 下，"
                "如遇路径报错请改用 --addon <名称> --compile。[/yellow]"
            )
        vmat_files = [out_root / rel for rel in summary.generated_vmats]
        console.print(f"[bold]正在调用 resourcecompiler.exe 编译 {len(vmat_files)} 个 .vmat...[/bold]")
        res = compile_resources(
            Path(env_report.cs2_resourcecompiler),
            vmat_files,
            work_dir=out_root / "_compile_logs",
        )
        console.print(
            f"编译结束 (exit={res.returncode})：成功 {res.compiled_count} / 请求 {res.total_requested}，"
            f"失败 {res.failed_count} | 日志：{res.log_path}"
        )
        if res.error_lines:
            console.print("[red]部分编译错误：[/red]")
            for err_ln in res.error_lines[:10]:
                console.print(f"  - {err_ln}")
        if res.returncode != 0:
            raise typer.Exit(code=res.returncode)


@app.command()
def port(
    map_path: Annotated[
        Path,
        typer.Argument(exists=True, readable=True, help="待一键移植的 CS:GO .bsp 或 .vmf 地图。"),
    ],
    addon: Annotated[
        str | None,
        typer.Option("--addon", help="目标 CS2 Addon 名称（默认 cs2port_<map_name>）。"),
    ] = None,
    compile_assets: Annotated[
        bool,
        typer.Option("--compile-assets/--no-compile-assets", help="是否自动编译自定义 .vmat 与 .vmdl。"),
    ] = True,
    compile_map: Annotated[
        bool,
        typer.Option(
            "--compile-map/--no-compile-map",
            help="是否调用 resourcecompiler.exe 编译 .vmap 整图。",
        ),
    ] = False,
    compile_preset: Annotated[
        str,
        typer.Option(
            "--compile-preset",
            help="整图编译预设：preview（极速几何+物理）/ fast（Vis+快速光照）/ full（Vis+全量光照）。",
        ),
    ] = "preview",
    vis: Annotated[
        bool | None,
        typer.Option(
            "--vis/--no-vis",
            help="是否编译可见性剔除（world_visibility.vvis_c）；默认 fast/full 开启、preview 关闭。",
        ),
    ] = None,
    synth_pbr: Annotated[
        bool,
        typer.Option("--synth-pbr/--no-synth-pbr", help="是否为缺法线的自定义贴图合成基础法线与粗糙度。"),
    ] = True,
    pbr_mode: Annotated[
        str,
        typer.Option(
            "--pbr-mode",
            help="PBR 合成后端：heuristic（默认 Sobel）/ onnx / deepbump（按需下载预训练权重）/ auto。",
        ),
    ] = "heuristic",
    onnx_model: Annotated[
        Path | None,
        typer.Option("--onnx-model", help="自定义外部 ONNX PBR 模型路径（可选）。"),
    ] = None,
    onnx_device: Annotated[
        str,
        typer.Option("--onnx-device", help="ONNX 执行设备：auto / cuda / dml / cpu。"),
    ] = "auto",
    sky: Annotated[
        str | None,
        typer.Option(
            "--sky",
            help="手动指定 CS2 原生天空盒 .vmat（如 sky_rain_night_01）；默认按氛围自动匹配。",
        ),
    ] = None,
    atmosphere: Annotated[
        str,
        typer.Option(
            "--atmosphere",
            help=(
                "画面光照与雾效氛围模式：auto（自动识别）/ dark_rain（暗夜阴雨）"
                "/ overcast（阴天）/ daylight（白天）。"
            ),
        ),
    ] = "auto",
    model_fallback: Annotated[
        bool,
        typer.Option(
            "--model-fallback/--no-model-fallback",
            help="是否用相近 CS2 原生模型替代缺失的 HL2/CS:GO 模型，消除红字 ERROR。",
        ),
    ] = True,
    tour_mode: Annotated[
        bool,
        typer.Option(
            "--tour-mode/--no-tour-mode",
            help="是否在 addon 内写入跑图配置（无限时长、免踢、无敌、按 V 键飞行）。",
        ),
    ] = True,
    boost_indoor_lights: Annotated[
        bool,
        typer.Option(
            "--boost-indoor-lights/--no-boost-indoor-lights",
            help="是否自动补偿 Source 1 室内暗点光源在 Source 2 下的物理衰减。",
        ),
    ] = True,
    s1_vpk_dir: Annotated[
        list[Path] | None,
        typer.Option(
            "--s1-vpk-dir",
            help=(
                "Tier 3：指定 CS:GO Legacy / HL2 / CS:S VPK 文件或目录（可多次传入），"
                "自动按需抽提原模与贴图。"
            ),
        ),
    ] = None,
    auto_fetch_bspsrc: Annotated[
        bool,
        typer.Option("--auto-fetch-bspsrc/--no-auto-fetch-bspsrc", help="缺 BSPSource 时自动下载开源版本。"),
    ] = True,
) -> None:
    """端到端一键移植：解包资产 -> PBR 材质 -> 模型导入 -> VMF 清洗 -> 生成 .vmap -> 可选编译整图。"""
    env_report = probe_environment()
    if not env_report.cs2_addons_content_dir or not env_report.cs2_source1import:
        console.print(
            "[red]未检出本机 CS2 Workshop Tools (source1import.exe / csgo_addons)，无法执行 port。[/red]"
        )
        raise typer.Exit(code=1)

    addon_name = addon or f"cs2port_{map_path.stem.lower()}"
    out_root = Path(env_report.cs2_addons_content_dir) / addon_name
    out_root.mkdir(parents=True, exist_ok=True)
    map_name = map_path.stem

    # Stage 1: Ingest + CS2 VPK mapping + audits
    console.print(f"[bold][1/6] 解析地图与 CS2 原生资产映射：[/bold]{map_path.name}")
    ir = ingest_source1_map(map_path)
    cs2_index = (
        build_or_load_cs2_index(Path(env_report.cs2_root), cache_dir=Path("work") / "cache")
        if env_report.cs2_root
        else None
    )
    # Build optional Tier 3 Source 1 VPK bank (CLI --s1-vpk-dir + csgo_legacy + CS:S/HL2 auto-mount)
    s1_sources: list[Path] = list(s1_vpk_dir or [])
    s1_sources.extend(env_report.all_s1_vpk_paths())
    s1_bank = Source1VpkBank(s1_sources) if s1_sources else None
    if s1_bank and not s1_bank.is_empty:
        console.print(f"  已挂载 Tier 3 Source 1 资源库：{len(s1_bank.mounted_sources)} 个来源")

    ir = PipelineRunner(
        [
            AssetResolvePass(
                cs2_index,
                s1_vpk_bank=s1_bank,
                allow_model_fallback=model_fallback,
            ),
            EntityAuditPass(),
            LightingAssetAuditPass(),
            SurfAuditPass(),
        ]
    ).run(ir)
    ir.save_json(out_root / "map_ir.json")
    render_html_report(ir, out_root / "report.html")

    # Stage 2: Pakfile extract + VTF->PNG/PBR + .vmat
    # Keep Source 1 staging outside csgo_addons/ with leaf folder named 'csgo'
    # so source1import.exe never autoblacklists or prompts interactively.
    stage_base = (Path("work") / "s1_staging" / addon_name).resolve()
    s1_game_root = stage_base / "game" / "csgo"
    s1_content_root = stage_base / "content" / "csgo"

    pbr_enhancer = None
    if synth_pbr:
        try:
            pbr_enhancer = create_pbr_enhancer(
                pbr_mode,
                model_path=onnx_model,
                cache_dir=Path("work") / "cache" / "models",
                device=onnx_device,
            )
        except (ValueError, RuntimeError, FileNotFoundError) as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(code=1) from exc

    console.print(f"[bold][2/6] 解包自定义资产并生成 PBR .vmat：[/bold]{out_root}")
    mat_summary = export_map_assets_and_materials(
        map_path,
        ir,
        out_root,
        raw_staging_root=s1_game_root,
        synthesize_pbr=synth_pbr,
        pbr_enhancer=pbr_enhancer,
    )
    s1_extract: S1VpkExtractSummary | None = None
    if s1_bank and not s1_bank.is_empty:
        s1_extract = extract_s1_vpk_assets(
            s1_bank,
            ir,
            s1_game_root=s1_game_root,
            output_root=out_root,
            map_path=map_path,
            synthesize_pbr=synth_pbr,
            pbr_enhancer=pbr_enhancer,
        )
        if s1_extract.extracted_models or s1_extract.generated_vmats:
            gib_hint = (
                f"（含 {s1_extract.extracted_gib_models} 个碎块 gib）"
                if s1_extract.extracted_gib_models
                else ""
            )
            console.print(
                f"  Tier 3 原版 VPK 按需抽提：{s1_extract.extracted_models} 个原模{gib_hint}、"
                f"{len(s1_extract.generated_vmats)} 个原版材质。"
            )
    sound_summary = export_sounds_and_soundevents(
        map_path, ir, out_root, s1_vpk_bank=s1_bank
    )
    if sound_summary.extracted_sound_files:
        console.print(
            f"  自定义/原版音频导出：{len(sound_summary.extracted_sound_files)} 个音轨"
            f"（pak {sound_summary.pakfile_sounds} + VPK {sound_summary.s1_vpk_sounds}），"
            f"已生成 {len(sound_summary.events)} 条 SoundEvent。"
        )
    ze_bridge_summary = export_ze_bridge(
        ir,
        out_root,
        cs2_root=Path(env_report.cs2_root) if env_report.cs2_root else None,
    )
    if ze_bridge_summary.enabled:
        console.print(
            f"  ZE 逻辑桥接：生成 cs_script + Panorama HUD（{len(ze_bridge_summary.game_texts)} 个 "
            f"HUD 文本 / {len(ze_bridge_summary.settext_actions)} 条 SetText / "
            f"{len(ze_bridge_summary.equip_actions)} 个配装；tsc={ze_bridge_summary.tsc_status}）。"
        )
    vscript_summary = export_vscripts_to_cs_script(
        map_path,
        ir,
        out_root,
        cs2_root=Path(env_report.cs2_root) if env_report.cs2_root else None,
    )
    if vscript_summary.scripts:
        ir.save_json(out_root / "map_ir.json")
        console.print(
            f"  VScript -> cs_script：{len(vscript_summary.scripts)} 个脚本"
            f"（tsc passed={vscript_summary.passed_tsc}, failed={vscript_summary.failed_tsc}, "
            f"skipped={vscript_summary.skipped_tsc}）。"
        )

    # Stage 3: Custom .mdl -> .vmdl via cs_mdl_import.exe + patch missing materials
    mdl_exe = Path(env_report.cs2_source1import).parent / "cs_mdl_import.exe"
    console.print("[bold][3/6] 批量导入自定义 .mdl -> .vmdl 并修补缺失模型材质...[/bold]")
    mdl_summary = import_custom_models(mdl_exe, s1_game_root, out_root)
    patched_cnt, remap_cnt = patch_vmdl_missing_materials(
        out_root, mdl_summary.converted_vmdls, cs2_index=cs2_index
    )
    mdl_summary.patched_vmdls = patched_cnt
    mdl_summary.remapped_vmdl_materials = remap_cnt
    if patched_cnt:
        console.print(f"  已自动为 {patched_cnt} 个 .vmdl 注入 {remap_cnt} 条缺失材质重定向。")

    # Stage 4: Compile custom .vmat and .vmdl
    if compile_assets and env_report.cs2_resourcecompiler:
        rc_exe = Path(env_report.cs2_resourcecompiler)
        all_vmat_rels = list(
            dict.fromkeys(
                list(mat_summary.generated_vmats)
                + (list(s1_extract.generated_vmats) if s1_extract else [])
            )
        )
        vmat_files = [out_root / rel for rel in all_vmat_rels]
        vmdl_files = [out_root / rel for rel in mdl_summary.converted_vmdls]
        if vmat_files:
            console.print(
                f"[bold][4/6] 编译 {len(vmat_files)} 个 .vmat 与 {len(vmdl_files)} 个 .vmdl...[/bold]"
            )
            res_mat = compile_resources(
                rc_exe, vmat_files, work_dir=out_root / "_compile_logs" / "materials"
            )
            console.print(
                f"  材质编译 (exit={res_mat.returncode})："
                f"成功 {res_mat.compiled_count}，失败 {res_mat.failed_count}"
            )
        if vmdl_files:
            res_mdl = compile_resources(
                rc_exe, vmdl_files, work_dir=out_root / "_compile_logs" / "models"
            )
            console.print(
                f"  模型编译 (exit={res_mdl.returncode})："
                f"成功 {res_mdl.compiled_count}，失败 {res_mdl.failed_count}"
            )
        sound_files = [out_root / rel for rel in sound_summary.extracted_sound_files]
        if sound_summary.soundevents_rel:
            sound_files.append(out_root / sound_summary.soundevents_rel)
        if sound_files:
            res_snd = compile_resources(
                rc_exe, sound_files, work_dir=out_root / "_compile_logs" / "sounds"
            )
            console.print(
                f"  音频/SoundEvent 编译 (exit={res_snd.returncode})："
                f"成功 {res_snd.compiled_count}，失败 {res_snd.failed_count}"
            )
        bridge_files: list[Path] = []
        if ze_bridge_summary.enabled:
            for rel in (
                ze_bridge_summary.hud_css_rel,
                ze_bridge_summary.hud_xml_rel,
                ze_bridge_summary.bridge_js_rel,
            ):
                if rel:
                    bridge_files.append(out_root / rel)
        for item in vscript_summary.scripts:
            if item.js_rel:
                bridge_files.append(out_root / item.js_rel)
        if bridge_files:
            res_br = compile_resources(
                rc_exe, bridge_files, work_dir=out_root / "_compile_logs" / "ze_bridge"
            )
            console.print(
                f"  ZE HUD/cs_script 编译 (exit={res_br.returncode})："
                f"成功 {res_br.compiled_count}，失败 {res_br.failed_count}"
            )

    # Stage 5: BSP -> VMF -> rewrite -> source1import -> .vmap
    raw_vmf = stage_base / "raw" / f"{map_name}_raw.vmf"
    clean_vmf = s1_content_root / "maps" / f"{map_name}.vmf"
    console.print("[bold][5/6] 反编译/清洗 VMF 并调用 source1import.exe 生成 .vmap...[/bold]")
    if map_path.suffix.lower() == ".bsp":
        bspsrc = find_bspsource()
        if bspsrc is None and auto_fetch_bspsrc:
            console.print("  未检出 BSPSource，正在自动下载开源版本...")
            bspsrc = download_portable_bspsource(Path("work") / "tools" / "bspsrc")
        decompile_bsp_to_vmf(map_path, raw_vmf, bspsrc_path=bspsrc)
    else:
        raw_vmf.parent.mkdir(parents=True, exist_ok=True)
        raw_vmf.write_text(map_path.read_text(encoding="utf-8", errors="ignore"), encoding="utf-8")

    rw_summary = rewrite_vmf_for_cs2(
        raw_vmf,
        clean_vmf,
        ir,
        boost_indoor_lights=boost_indoor_lights,
    )

    # Extract isolated Source 1 `sky_camera` 3D skybox chamber into a dedicated CS2 skybox .vmf
    sky_map_name = f"{map_name}_3dskybox"
    skybox_vmf = s1_content_root / "maps" / f"{sky_map_name}.vmf"
    sky3d: Skybox3DSummary = extract_3d_skybox_from_vmf(clean_vmf, clean_vmf, skybox_vmf)
    if sky3d.found:
        console.print(
            f"  检出 Source 1 3D 天空盒（scale=1:{sky3d.scale}，"
            f"{sky3d.extracted_brushes} 笔刷 / {sky3d.extracted_entities} 实体），"
            f"已拆分为原生 CS2 天空盒地图 `{sky_map_name}.vmf`。"
        )
    elif sky3d.skipped_reason:
        console.print(f"  [dim]跳过 3D 天空盒拆分：{sky3d.skipped_reason}[/dim]")

    if env_report.cs2_root:
        write_addon_info(Path(env_report.cs2_root), addon_name, map_name)
        write_tour_config(
            Path(env_report.cs2_root),
            addon_name,
            map_name,
            auto_load=tour_mode,
            is_surf=(ir.meta.map_archetype == "surf_kz"),
        )
    imp_res = import_vmf_to_vmap(
        Path(env_report.cs2_source1import),
        s1_game_root=s1_game_root,
        s1_content_root=s1_content_root,
        addon_name=addon_name,
        addon_content_root=out_root,
        map_name=map_name,
    )

    if atmosphere not in {"auto", "dark_rain", "overcast", "daylight"}:
        console.print(
            f"[red]无效的 --atmosphere: {atmosphere}，可选 auto / dark_rain / overcast / daylight。[/red]"
        )
        raise typer.Exit(code=1)
    atmo_mode: AtmosphereMode = atmosphere  # type: ignore[assignment]

    dmx_exe = Path(env_report.cs2_source1import).parent / "dmxconvert.exe"
    atmo_profile = resolve_atmosphere_profile(ir, raw_vmf=raw_vmf, atmosphere=atmo_mode)
    sky_vmat_resolved = select_cs2_sky_material(
        ir,
        cs2_index,
        sky_override=sky,
        atmosphere_mode=atmo_profile.mode,
    )
    if sky3d.found:
        sky_imp = import_vmf_to_vmap(
            Path(env_report.cs2_source1import),
            s1_game_root=s1_game_root,
            s1_content_root=s1_content_root,
            addon_name=addon_name,
            addon_content_root=out_root,
            map_name=sky_map_name,
        )
        if sky_imp.vmap_path and dmx_exe.exists():
            sky3d.skybox_vmap_path = sky_imp.vmap_path
            sky3d.skybox_vmap_rel = f"maps/{sky_map_name}.vmap"
            patch_skybox3d_vmap_kv2(
                dmx_exe,
                out_root,
                sky_map_name,
                sky_vmat=sky_vmat_resolved,
                scale=sky3d.scale,
                translated_bbox=sky3d.translated_bbox,
                atmosphere_mode=atmo_profile.mode,
            )

    # Patch empty env_sky / light_environment / fog / weather / LPVs / 3D skybox ref via dmxconvert
    patch_summary: VmapPatchSummary | None = None
    if imp_res.vmap_path and dmx_exe.exists():
        patch_summary = patch_imported_vmap_lighting_and_probes(
            dmx_exe,
            out_root,
            map_name,
            ir,
            cs2_index=cs2_index,
            sky_override=sky,
            atmosphere=atmo_mode,
            raw_vmf=raw_vmf,
            fix_indoor_lights=boost_indoor_lights,
            sound_message_to_event=sound_summary.message_to_event,
            ze_bridge=ze_bridge_summary,
            exclude_bbox=sky3d.skybox_bbox if sky3d.found else None,
            skybox_3d_vmap_rel=sky3d.skybox_vmap_rel,
        )
        if (
            patch_summary.generated_weather_vpcfs
            and env_report.cs2_resourcecompiler
            and (compile_assets or compile_map)
        ):
            res_wx = compile_resources(
                Path(env_report.cs2_resourcecompiler),
                [Path(p) for p in patch_summary.generated_weather_vpcfs],
                work_dir=out_root / "_compile_logs" / "weather",
            )
            console.print(
                f"  天气粒子 .vpcf 编译 (exit={res_wx.returncode})："
                f"成功 {res_wx.compiled_count}，失败 {res_wx.failed_count}"
            )
        sky3d_note = (
            f"、原生 3D 天空盒（`{sky3d.skybox_vmap_rel}`）"
            if patch_summary.skybox_3d_injected and sky3d.skybox_vmap_rel
            else ""
        )
        weather_note = (
            f"、天气粒子（+{patch_summary.injected_weather_particles} 组）"
            if patch_summary.injected_weather_particles
            else ""
        )
        console.print(
            f"  已自动修复氛围（`{patch_summary.atmosphere_mode}` / `{patch_summary.selected_sky_vmat}`"
            f" / 雾 {patch_summary.patched_fog_entities} / 曝光锁 {patch_summary.patched_exposure_volumes}）"
            f"{sky3d_note}{weather_note}、"
            f"室内异常光源（{patch_summary.fixed_env_lights} 盏）、"
            f"动态模型初始动画（{patch_summary.fixed_prop_dynamic_anims} 个）、"
            f"物理模型升级（{patch_summary.upgraded_prop_physics} 个）、"
            f"光束修补（{patch_summary.fixed_beam_entities} 个）、"
            f"天空遮挡片（+{patch_summary.injected_skybox_occluders} 块）、"
            f"粒子重定向（{patch_summary.remapped_particles} 个）、"
            f"Surf/传送修补（{patch_summary.fixed_surf_entities} 处）、"
            f"SoundEvent 音频（{patch_summary.converted_soundevents} 实体 / "
            f"{patch_summary.rewritten_sound_io} 条 I/O）、"
            f"ZE HUD 桥接（+{patch_summary.injected_ze_bridge_entities} 实体 / "
            f"{patch_summary.rewritten_ze_hud_io} 条 I/O）、"
            f"光照分辨率体积（+{patch_summary.injected_lightmap_res_volumes} 组）"
            f"与光照探针（+{patch_summary.injected_probe_count} 组分区探针体积）。"
        )

    # Summary table
    table = Table(title=f"一键移植摘要：{map_name} -> addon `{addon_name}`")
    table.add_column("阶段 / 指标", style="cyan")
    table.add_column("结果", justify="right")
    table.add_row(
        "自定义 .vmat / PBR 贴图组",
        f"{len(mat_summary.generated_vmats)} / {mat_summary.synthesized_pbr_pairs}",
    )
    table.add_row(
        "CS2 原生材质 / 模型映射",
        f"{len(mat_summary.mapped_native_materials)} / {len(mat_summary.mapped_native_models)}",
    )
    table.add_row(
        "自定义模型 .mdl -> .vmdl",
        f"{len(mdl_summary.converted_vmdls)} / {mdl_summary.total_mdls}",
    )
    table.add_row(
        "VMF 材质面 / 模型重写数",
        f"{rw_summary.brush_sides_remapped} / {rw_summary.models_remapped}",
    )
    table.add_row(
        "VMF 清理 / 转换 / 暗灯补偿",
        f"{rw_summary.entities_removed} / {rw_summary.entities_converted} "
        f"/ {rw_summary.indoor_lights_boosted}",
    )
    if s1_extract and (s1_extract.extracted_models or s1_extract.generated_vmats):
        table.add_row(
            "Tier 3 VPK 抽提原模 / 材质",
            f"{s1_extract.extracted_models} / {len(s1_extract.generated_vmats)}",
        )
    if sound_summary.extracted_sound_files:
        snd_conv = patch_summary.converted_soundevents if patch_summary else 0
        snd_io = patch_summary.rewritten_sound_io if patch_summary else 0
        table.add_row(
            "自定义音频 / SoundEvent / I/O",
            f"{len(sound_summary.extracted_sound_files)} / {len(sound_summary.events)} "
            f"/ {snd_conv} 实体 ({snd_io} 条)",
        )
    if ze_bridge_summary.enabled:
        ze_io = patch_summary.rewritten_ze_hud_io if patch_summary else 0
        table.add_row(
            "ZE HUD / cs_script 桥接",
            f"{len(ze_bridge_summary.game_texts)} 文本 / {ze_io} 条 I/O "
            f"(tsc={ze_bridge_summary.tsc_status})",
        )
    if vscript_summary.scripts:
        table.add_row(
            "VScript -> cs_script (TS)",
            f"{len(vscript_summary.scripts)} 个 "
            f"(tsc pass={vscript_summary.passed_tsc} / fail={vscript_summary.failed_tsc})",
        )
    vmap_label = imp_res.vmap_path or f"[red]失败 (exit={imp_res.returncode})[/red]"
    table.add_row("source1import 生成 .vmap", vmap_label)
    if patch_summary is not None:
        table.add_row(
            "氛围 / 天空盒 / 雾 / 探针 / LMRes",
            f"{patch_summary.atmosphere_mode} / {Path(patch_summary.selected_sky_vmat).stem} / "
            f"雾 {patch_summary.patched_fog_entities} / +{patch_summary.injected_probe_count} 探针 / "
            f"+{patch_summary.injected_lightmap_res_volumes} 体积",
        )
        if (
            patch_summary.remapped_particles
            or patch_summary.injected_weather_particles
            or patch_summary.fixed_surf_entities
        ):
            table.add_row(
                "粒子映射 / 天气粒子 / Surf 修补",
                f"{patch_summary.remapped_particles} 重映射 / "
                f"+{patch_summary.injected_weather_particles} 天气 / "
                f"{patch_summary.fixed_surf_entities} Surf",
            )
        if patch_summary.skybox_3d_injected and sky3d.skybox_vmap_rel:
            table.add_row(
                "CS2 原生 3D 天空盒",
                f"{sky3d.skybox_vmap_rel} (1:{sky3d.scale}, "
                f"{sky3d.extracted_brushes} 笔刷 / {sky3d.extracted_entities} 实体)",
            )
    tour_label = (
        "已开启（含 Surf 滑翔物理 + exec cs2port_tour）"
        if (tour_mode and ir.meta.map_archetype == "surf_kz")
        else ("已开启（进图自动生效 + exec cs2port_tour）" if tour_mode else "仅手动 exec cs2port_tour")
    )
    table.add_row("跑图模式配置", tour_label)
    console.print(table)

    # Stage 6: Optional full .vmap compile
    if compile_map:
        if not imp_res.vmap_path or not env_report.cs2_resourcecompiler:
            console.print("[red]缺少 .vmap 或 resourcecompiler.exe，无法编译整图。[/red]")
            raise typer.Exit(code=1)
        if compile_preset not in {"preview", "fast", "full"}:
            console.print(f"[red]无效的 --compile-preset: {compile_preset}，可选 preview/fast/full。[/red]")
            raise typer.Exit(code=1)
        if sky3d.found and sky3d.skybox_vmap_path:
            console.print(
                f"  正在预编译 3D 天空盒地图（预设 {compile_preset}）：{sky3d.skybox_vmap_path}"
            )
            sky_compile_res = compile_vmap(
                Path(env_report.cs2_resourcecompiler),
                Path(sky3d.skybox_vmap_path),
                work_dir=out_root / "_compile_logs" / "map",
                preset=compile_preset,  # type: ignore[arg-type]
                vis=vis,
                log_name=f"resourcecompiler_3dskybox_{compile_preset}.log",
            )
            console.print(
                f"  3D 天空盒编译结束 (exit={sky_compile_res.returncode}) | "
                f"日志：{sky_compile_res.log_path}"
            )
            if sky_compile_res.returncode != 0:
                for err_ln in sky_compile_res.error_lines[:8]:
                    console.print(f"    [yellow]- {err_ln}[/yellow]")

        world_vol: float | None = None
        if ir.meta.world_bounds is not None:
            wb = ir.meta.world_bounds
            world_vol = (
                max(0.0, wb.max_xyz[0] - wb.min_xyz[0])
                * max(0.0, wb.max_xyz[1] - wb.min_xyz[1])
                * max(0.0, wb.max_xyz[2] - wb.min_xyz[2])
            )
        effective_vis, vis_skip_reason = decide_compile_vis(
            preset=compile_preset,  # type: ignore[arg-type]
            vis_override=vis,
            map_archetype=ir.meta.map_archetype,
            world_volume=world_vol,
        )
        if vis_skip_reason:
            console.print(f"  [yellow]VIS3 保护：{vis_skip_reason}[/yellow]")

        console.print(
            f"[bold][6/6] 正在调用 resourcecompiler.exe 编译整图（预设 {compile_preset}，"
            f"vis={'on' if effective_vis else 'off'}）：{imp_res.vmap_path}[/bold]"
        )
        map_res = compile_vmap(
            Path(env_report.cs2_resourcecompiler),
            Path(imp_res.vmap_path),
            work_dir=out_root / "_compile_logs" / "map",
            preset=compile_preset,  # type: ignore[arg-type]
            vis=effective_vis,
        )
        console.print(
            f"整图编译结束 (exit={map_res.returncode}) | 日志：{map_res.log_path}"
        )
        if map_res.returncode != 0:
            for err_ln in map_res.error_lines[:10]:
                console.print(f"  [red]- {err_ln}[/red]")
            raise typer.Exit(code=map_res.returncode)
        console.print(
            f"\n[green]整图编译完成！[/green] 可直接运行 [bold]cs2port launch {addon_name}[/bold]，"
            f"或在 CS2 (-tools -addon {addon_name} -insecure) 控制台输入：\n"
            f"  1. [bold]map_workshop {addon_name} {map_name}[/bold]\n"
            f"  2. [bold]exec cs2port_tour[/bold]（若需重新应用跑图规则，按 [bold]V[/bold] 键开关飞行）"
        )
    else:
        console.print(
            f"\n[green]已完成导出！[/green] 可在 Hammer 2 中打开 `{imp_res.vmap_path}`，"
            f"或追加 `--compile-map` 直接命令行编译整图。"
        )


@app.command()
def vscript(
    map_path: Annotated[
        Path,
        typer.Argument(exists=True, readable=True, help="包含 VScript (.nut) 的 .bsp 或 .vmf 地图。"),
    ],
    out: Annotated[
        Path | None,
        typer.Option("--out", "-o", help="输出 TypeScript cs_script 的目录。"),
    ] = None,
) -> None:
    """将地图中的 Squirrel VScript (.nut) 离线分析并生成通过 tsc 校验的 CS2 TypeScript cs_script。"""
    env_report = probe_environment()
    out_dir = out or (Path("work") / f"{map_path.stem}_vscript")
    ir = ingest_source1_map(map_path)
    ir = PipelineRunner([EntityAuditPass()]).run(ir)
    if not ir.scripts:
        console.print(f"[yellow]{map_path.name} 中未检出任何 VScript (.nut) 脚本。[/yellow]")
        return
    summary = export_vscripts_to_cs_script(
        map_path,
        ir,
        out_dir,
        cs2_root=Path(env_report.cs2_root) if env_report.cs2_root else None,
    )
    ir.save_json(out_dir / "map_ir.json")
    table = Table(title=f"VScript -> cs_script 迁移结果：{map_path.name}")
    table.add_column("源脚本 (.nut)", style="cyan")
    table.add_column("目标 TypeScript")
    table.add_column("TODO 数", justify="right")
    table.add_column("tsc 校验", justify="right")
    for item in summary.scripts:
        table.add_row(item.source_path, item.ts_rel, str(item.todo_count), item.tsc_status)
    console.print(table)
    console.print(f"[green]已输出至：[/green]{out_dir.resolve()}")


@app.command()
def launch(
    addon: Annotated[
        str | None,
        typer.Argument(
            help="要启动的本地 addon 名称、简写（如 ambustion/blackout）或地图名；留空则列出可用 addon。",
        ),
    ] = None,
    map_name: Annotated[
        str | None,
        typer.Option("--map", "-m", help="指定进图名称（默认自动选用该 addon 中已编译的 .vpk）。"),
    ] = None,
    list_only: Annotated[
        bool,
        typer.Option("--list", "-l", help="仅列出本机 game/csgo_addons/ 下的可用 addon。"),
    ] = False,
    auto_map: Annotated[
        bool,
        typer.Option(
            "--auto-map/--no-auto-map",
            help="启动后自动执行 +map_workshop <addon> <map> 直接进图。",
        ),
    ] = True,
    tools: Annotated[
        bool,
        typer.Option(
            "--tools/--no-tools",
            help="是否带 -tools 启动（本地未打包 csgo_addons 必须开启 -tools 才能挂载）。",
        ),
    ] = True,
    insecure: Annotated[
        bool,
        typer.Option("--insecure/--no-insecure", help="是否附带 -insecure 允许未签名本地 VPK。"),
    ] = True,
    condebug: Annotated[
        bool,
        typer.Option("--condebug/--no-condebug", help="是否附带 -condebug 输出 game/csgo/console.log。"),
    ] = True,
    worldwide: Annotated[
        bool,
        typer.Option("--worldwide/--no-worldwide", help="是否附带 -worldwide（国际服直启，海外无副作用）。"),
    ] = True,
    restart: Annotated[
        bool,
        typer.Option(
            "--restart",
            "-r",
            help="若检测到 CS2 正在运行，先关闭旧进程再切换到目标 addon 启动。",
        ),
    ] = False,
    extra_arg: Annotated[
        list[str] | None,
        typer.Option("--arg", help="透传给 cs2.exe 的额外参数（可重复传入，如 --arg -windowed）。"),
    ] = None,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="仅打印最终启动命令，不实际启动 CS2。"),
    ] = False,
) -> None:
    """绕开 Steam 残留启动项，直接以指定本地 addon 启动 CS2 并可选自动进图。"""
    env_report = probe_environment()
    if not env_report.cs2_root:
        console.print("[red]未检出本机 CS2 安装目录，无法启动。请先运行 cs2port doctor。[/red]")
        raise typer.Exit(code=1)

    cs2_root = Path(env_report.cs2_root)
    addons = list_local_addons(cs2_root)

    if list_only or addon is None:
        if not addons:
            console.print("[yellow]未在 game/csgo_addons/ 下找到任何本地 addon。[/yellow]")
            return
        table = Table(title="本机可用 CS2 Addon（cs2port launch <名称>）")
        table.add_column("Addon", style="cyan")
        table.add_column("已编译地图 (.vpk)")
        table.add_column("跑图配置", justify="center")
        for item in addons:
            maps_text = ", ".join(item.compiled_maps) if item.compiled_maps else "[dim]未编译[/dim]"
            tour_text = "[green]有[/green]" if item.has_tour_cfg else "[dim]-[/dim]"
            table.add_row(item.name, maps_text, tour_text)
        console.print(table)
        return

    try:
        selected = resolve_local_addon(addon, addons)
        plan = build_cs2_launch_plan(
            cs2_root,
            selected,
            map_name=map_name,
            auto_map=auto_map,
            tools=tools,
            insecure=insecure,
            condebug=condebug,
            worldwide=worldwide,
            extra_args=extra_arg,
        )
    except (ValueError, FileNotFoundError) as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc

    if auto_map and not plan.map_name:
        console.print(
            f"[yellow]提示：addon `{selected.name}` 尚未编译出 .vpk，将仅启动 CS2 主菜单/工具。[/yellow]"
        )

    cmd_preview = " ".join(f'"{tok}"' if " " in tok else tok for tok in plan.command)
    if dry_run:
        console.print(f"[bold]Addon：[/bold]{plan.addon_name}")
        console.print(f"[bold]目标地图：[/bold]{plan.map_name or '（仅主菜单）'}")
        console.print(f"[bold]工作目录：[/bold]{plan.cwd}", soft_wrap=True)
        console.print(f"[bold]启动命令：[/bold]{cmd_preview}", soft_wrap=True)
        return

    running_pids = find_running_cs2_pids()
    if running_pids:
        if not restart:
            pid_str = ", ".join(str(p) for p in running_pids)
            console.print(
                f"[yellow]检测到 CS2 已在运行（PID: {pid_str}）。[/yellow]\n"
                f"请先关闭当前 CS2，或追加 [bold]--restart[/bold] 由 cs2port 自动关闭旧进程并切换 addon：\n"
                f"  cs2port launch {selected.name} --restart"
            )
            raise typer.Exit(code=2)
        stopped = terminate_cs2_processes(running_pids)
        console.print(f"[dim]已结束旧 CS2 进程（PID: {', '.join(str(p) for p in stopped)}）...[/dim]")

    pid = launch_cs2(plan)
    map_msg = f" 并自动加载地图 [bold]{plan.map_name}[/bold]" if (auto_map and plan.map_name) else ""
    console.print(
        f"[green]已启动 CS2[/green]（PID {pid}），挂载 addon [bold]{plan.addon_name}[/bold]{map_msg}。"
    )
    console.print(f"[dim]命令：{cmd_preview}[/dim]", soft_wrap=True)


@app.command()
def benchmark(
    targets: Annotated[
        list[Path] | None,
        typer.Argument(
            help="要纳入基准测试的 .bsp/.vmf 文件或目录（默认扫描 tests/fixtures、examples 与 work/maps）。",
        ),
    ] = None,
    out: Annotated[
        Path,
        typer.Option("--out", "-o", help="基准报告输出目录（生成 benchmark_report.json 与 .html）。"),
    ] = Path("work/benchmark"),
    baseline: Annotated[
        Path | None,
        typer.Option("--baseline", help="可选：与历史 benchmark_report.json 做前后回归对比。"),
    ] = None,
    fail_on_regression: Annotated[
        bool,
        typer.Option("--fail-on-regression", help="若相对基线出现指标倒退则返回非零退出码（适合 CI）。"),
    ] = False,
    use_cs2_index: Annotated[
        bool,
        typer.Option("--cs2-index/--no-cs2-index", help="是否挂载本地 CS2 原生 VPK 资产索引。"),
    ] = True,
) -> None:
    """跨多张 aim_/de_/surf_/ze_ 地图批量执行体检回归基准，输出 JSON 与 HTML 对比报告。"""
    env_report = probe_environment()
    search_items = (
        list(targets)
        if targets
        else [
            Path("tests/fixtures"),
            Path("examples"),
            Path("work/maps"),
        ]
    )
    map_files: list[Path] = []
    seen: set[str] = set()
    for item in search_items:
        if not item.exists():
            continue
        cands = (
            [item]
            if item.is_file()
            else sorted(
                [*item.rglob("*.bsp"), *item.rglob("*.vmf")],
                key=lambda p: p.name.lower(),
            )
        )
        for cand in cands:
            if cand.suffix.lower() not in {".bsp", ".vmf"}:
                continue
            key = str(cand.resolve()).lower()
            if key not in seen:
                seen.add(key)
                map_files.append(cand.resolve())

    if not map_files:
        console.print("[yellow]未找到任何可评测的 .bsp 或 .vmf 地图文件。[/yellow]")
        raise typer.Exit(code=1)

    cs2_index = _try_load_local_cs2_index(use_cs2_index)
    s1_all = env_report.all_s1_vpk_paths()
    s1_bank: Source1VpkBank | None = Source1VpkBank(s1_all) if s1_all else None

    out_dir = out.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    report = run_benchmark_suite(
        map_files,
        tier=env_report.tier,
        cs2_index=cs2_index,
        s1_vpk_bank=s1_bank,
        cs2_root=Path(env_report.cs2_root) if env_report.cs2_root else None,
        baseline_path=baseline,
        scratch_vscript_dir=out_dir / "_vscript_check",
    )

    json_path = out_dir / "benchmark_report.json"
    html_path = out_dir / "benchmark_report.html"
    json_path.write_text(report.model_dump_json(indent=2), encoding="utf-8")
    render_benchmark_html(report, html_path)

    table = Table(
        title=f"cs2port 多图基准汇总（共 {report.total_maps} 张，耗时 {report.total_elapsed_sec:.2f}s）"
    )
    table.add_column("地图", style="cyan")
    table.add_column("类型")
    table.add_column("实体 / I/O", justify="right")
    table.add_column("资产解析率", justify="right")
    table.add_column("Error / Warn", justify="right")
    table.add_column("HUD / 音 / TS", justify="right")
    for e in report.entries:
        table.add_row(
            e.map_name,
            e.map_type,
            f"{e.entity_count} / {e.connection_count}",
            f"{e.asset_resolve_ratio * 100:.1f}% (缺 {e.missing_assets})",
            f"{e.error_count} / {e.warning_count}",
            f"{e.ze_hud_entities} / {e.audio_entities} / {e.vscript_tsc_passed}",
        )
    console.print(table)
    console.print(f"[green]JSON 报告：[/green]{json_path}")
    console.print(f"[green]HTML 报告：[/green]{html_path}")

    if report.regressions:
        console.print(f"\n[bold red]检测到 {len(report.regressions)} 项回归倒退：[/bold red]")
        for reg in report.regressions:
            console.print(f"  - {reg}")
        if fail_on_regression:
            raise typer.Exit(code=2)


@app.command(name="pbr-model")
def pbr_model(
    action: Annotated[
        str,
        typer.Argument(help="操作：list（查看可用预训练模型与缓存状态）或 download（按需下载）。"),
    ] = "list",
    name: Annotated[
        str,
        typer.Argument(help="预训练模型标识（默认 deepbump）。"),
    ] = "deepbump",
    force: Annotated[
        bool,
        typer.Option("--force", help="忽略已有缓存强制重新下载并校验 SHA-256。"),
    ] = False,
) -> None:
    """管理可选开源预训练 ONNX PBR 权重（按需下载到 work/cache/models/，不随仓库分发）。"""
    from cs2port.plugins.onnx_pbr import (
        PRETRAINED_PBR_MODELS,
        download_pretrained_pbr_model,
        find_cached_pretrained_pbr_model,
        get_pretrained_model_spec,
    )

    cache_dir = Path("work") / "cache" / "models"
    act = action.strip().lower()
    if act == "list":
        table = Table(title="可选开源预训练 ONNX PBR 模型")
        table.add_column("模型", style="cyan")
        table.add_column("体积", justify="right")
        table.add_column("协议")
        table.add_column("本地缓存状态")
        table.add_column("说明")
        for key, spec in sorted(PRETRAINED_PBR_MODELS.items()):
            cached = find_cached_pretrained_pbr_model(key, cache_dir=cache_dir)
            status = f"[green]已缓存[/green] ({cached.name})" if cached else "[dim]未下载[/dim]"
            table.add_row(key, f"{spec.size_mb:.1f} MB", spec.license_name, status, spec.description)
        console.print(table)
        return

    if act == "download":
        try:
            spec = get_pretrained_model_spec(name)
            console.print(
                f"正在按需获取开源模型 [cyan]{spec.key}[/cyan] ({spec.size_mb:.1f} MB, "
                f"{spec.license_name} by {spec.author}) -> {cache_dir}"
            )
            dst = download_pretrained_pbr_model(name, cache_dir=cache_dir, force=force)
            console.print(f"[green]下载并校验完成：[/green]{dst}")
            console.print("后续使用 `--pbr-mode deepbump` 或 `--pbr-mode onnx` 将自动调用该模型。")
        except (ValueError, RuntimeError) as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(code=1) from exc
        return

    console.print(f"[red]不支持的操作 '{action}'（请使用 list 或 download）。[/red]")
    raise typer.Exit(code=1)


@app.command()
def gui(
    map_path: Annotated[
        Path | None,
        typer.Option("--map", "-m", help="启动 GUI 时预填的 .bsp 或 .vmf 地图路径。"),
    ] = None,
    addon: Annotated[
        str | None,
        typer.Option("--addon", help="启动 GUI 时预填的目标 CS2 Addon 名称。"),
    ] = None,
) -> None:
    """启动轻量本地桌面 GUI（严格调用 CLI 子进程，零额外重型运行时依赖）。"""
    from cs2port.gui import launch_gui

    rc = launch_gui(initial_map=map_path, initial_addon=addon)
    if rc != 0:
        raise typer.Exit(code=rc)


if __name__ == "__main__":
    app()
