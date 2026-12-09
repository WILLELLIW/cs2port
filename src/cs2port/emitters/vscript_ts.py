"""M3.3 Squirrel VScript (.nut) -> CS2 TypeScript cs_script analyzer & emitter."""

from __future__ import annotations

import json
import re
import shutil
import zipfile
from pathlib import Path

from pydantic import BaseModel, Field
from srctools.bsp import BSP

from cs2port.emitters.ze_bridge import _MINIMAL_POINT_SCRIPT_DTS
from cs2port.env.tools import find_point_script_dts, run_tsc_check
from cs2port.ir.models import MapProjectIR, VScriptUnit
from cs2port.plugins.base import VScriptTranslationRequest, VScriptTranslatorPlugin

_GLOBAL_CONST_RE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*<-\s*(.+?);?\s*$")
_FUNC_DECL_RE = re.compile(r"^\s*function\s+([A-Za-z_][A-Za-z0-9_]*)\s*\(([^)]*)\)")


class VScriptExportItem(BaseModel):
    """Per-script migration result."""

    source_path: str
    ts_rel: str
    js_rel: str | None = None
    functions: list[str] = Field(default_factory=list)
    todo_count: int = 0
    tsc_status: str = "skipped"
    tsc_output: str = ""


class VScriptExportSummary(BaseModel):
    """Aggregate summary of Squirrel -> TypeScript cs_script generation."""

    scripts: list[VScriptExportItem] = Field(default_factory=list)
    passed_tsc: int = 0
    failed_tsc: int = 0
    skipped_tsc: int = 0


def _slug_script_name(script_path: str) -> str:
    stem = Path(script_path.replace("\\", "/")).stem.lower()
    clean = re.sub(r"[^a-z0-9_]+", "_", stem).strip("_")
    return clean or "vscript"


def _extract_squirrel_blocks(source: str) -> tuple[list[tuple[str, str]], list[tuple[str, str, list[str]]]]:
    """Extract top-level `NAME <- val` globals and `function Foo(args) { ... }` blocks."""
    globals_list: list[tuple[str, str]] = []
    functions: list[tuple[str, str, list[str]]] = []
    lines = source.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        m_fn = _FUNC_DECL_RE.match(line)
        if m_fn:
            fn_name = m_fn.group(1)
            raw_args = m_fn.group(2).strip()
            body: list[str] = []
            depth = line.count("{") - line.count("}")
            started = "{" in line
            i += 1
            while i < len(lines):
                cur = lines[i]
                if not started:
                    if "{" in cur:
                        started = True
                        depth += cur.count("{") - cur.count("}")
                    i += 1
                    continue
                depth += cur.count("{") - cur.count("}")
                if depth <= 0:
                    i += 1
                    break
                body.append(cur)
                i += 1
            functions.append((fn_name, raw_args, body))
            continue

        m_gl = _GLOBAL_CONST_RE.match(line)
        if m_gl:
            val = m_gl.group(2).strip().rstrip(";")
            if re.fullmatch(r'-?\d+(?:\.\d+)?|true|false|"[^"]*"', val):
                globals_list.append((m_gl.group(1), val))
        i += 1
    return globals_list, functions


def _translate_statement(raw_line: str) -> tuple[list[str], int]:
    """Deterministically translate safe 1:1 Squirrel statements; flag anything else with TODO."""
    s = raw_line.strip()
    if not s or s.startswith("//") or s in {"{", "}"}:
        return [], 0

    # 1. SendToConsoleServer("...") -> Console.ServerCommand("...")
    m_srv = re.match(r'^SendToConsoleServer\(\s*("(?:[^"\\]|\\.)*")\s*\)\s*;?$', s)
    if m_srv:
        return [f"Console.ServerCommand({m_srv.group(1)});"], 0

    # 2. printl(...) / print(...) -> Console.Log(...)
    m_pr = re.match(r'^printl?\(\s*("(?:[^"\\]|\\.)*")\s*\)\s*;?$', s)
    if m_pr:
        return [f"Console.Log({m_pr.group(1)});"], 0

    # 3. EntFire("target", "Input", "param", delay, ...) -> Entities.FireInput({...})
    m_ef = re.match(
        r'^EntFire\(\s*("[^"]*")\s*,\s*("[^"]*")(?:\s*,\s*("[^"]*"))?(?:\s*,\s*([0-9.]+))?',
        s,
    )
    if m_ef:
        tgt, inp = m_ef.group(1), m_ef.group(2)
        val = m_ef.group(3) or '""'
        delay = m_ef.group(4) or "0"
        return [
            f"Entities.FireInput({{ name: {tgt}, input: {inp}, value: {val}, delay: {delay} }});"
        ], 0

    # 4. local x = Entities.FindByName(null, "foo");
    m_find = re.match(
        r'^local\s+([A-Za-z_]\w*)\s*=\s*Entities\.FindByName\(\s*[^,]+\s*,\s*("[^"]*")\s*\)\s*;?$',
        s,
    )
    if m_find:
        return [f"const {m_find.group(1)} = Entities.FindByName({m_find.group(2)})[0];"], 0

    # 5. local x = Entities.FindByClassname(null, "foo");
    m_fcls = re.match(
        r'^local\s+([A-Za-z_]\w*)\s*=\s*Entities\.FindByClassname\(\s*[^,]+\s*,\s*("[^"]*")\s*\)\s*;?$',
        s,
    )
    if m_fcls:
        return [f"const {m_fcls.group(1)} = Entities.FindByClass({m_fcls.group(2)})[0];"], 0

    # 6. NetProps.SetPropInt(ent, "m_iHealth", val) -> ent.SetHealth(val)
    m_hp = re.match(
        r'^NetProps\.SetPropInt\(\s*([A-Za-z_]\w*)\s*,\s*"m_iHealth"\s*,\s*([A-Za-z0-9_.-]+)\s*\)\s*;?$',
        s,
    )
    if m_hp:
        return [f"{m_hp.group(1)}?.SetHealth({m_hp.group(2)});"], 0

    # 7. AddThinkToEnt(ent, "FuncName") -> Instance.SetThink + SetNextThink
    m_th = re.match(r'^AddThinkToEnt\(\s*[^,]+\s*,\s*"([A-Za-z_]\w*)"\s*\)\s*;?$', s)
    if m_th:
        fn = m_th.group(1)
        return [
            f"Instance.SetThink(() => {{ const dt = {fn}(); "
            "if (typeof dt === 'number' && dt > 0) Instance.SetNextThink(Instance.GetGameTime() + dt); });",
            "Instance.SetNextThink(Instance.GetGameTime() + 0.1);",
        ], 0

    # 8. return <number>; (common Think return interval)
    m_ret = re.match(r"^return\s+(-?\d+(?:\.\d+)?)\s*;?$", s)
    if m_ret:
        return [f"return {m_ret.group(1)};"], 0

    # 9. Simple null check `if (x != null)` — skip bare wrapper and comment
    if re.match(r"^if\s*\(\s*[A-Za-z_]\w*\s*!=\s*null\s*\)$", s):
        return [f"// Guard from Squirrel: {s}"], 0

    # Anything not safely 1:1 translatable gets an explicit review TODO (never hallucinate)
    return [f"// TODO(cs2port-review): manual port required -> {s}"], 1


def transpile_squirrel_to_cs_script_ts(
    unit: VScriptUnit,
    squirrel_source: str,
    *,
    run_script_code_calls: list[str] | None = None,
) -> tuple[str, int]:
    """Deterministically generate strict TypeScript cs_script from a Squirrel .nut unit."""
    globals_list, functions = _extract_squirrel_blocks(squirrel_source)
    todo_count = 0

    lines = [
        f"// GENERATED BY cs2port (M3.3 Squirrel -> CS2 cs_script): {unit.path}",
        f"// Attached entities: {', '.join(unit.attached_entities) or 'none'}",
        f"// Detected S1 APIs : {', '.join(unit.detected_apis) or 'none'}",
        'import { Console, Entities, Instance } from "cs_script/point_script";',
        "",
    ]

    for g_name, g_val in globals_list:
        lines.append(f"let {g_name} = {g_val};")
    if globals_list:
        lines.append("")

    emitted_fn_names: list[str] = []
    for fn_name, raw_args, body_lines in functions:
        emitted_fn_names.append(fn_name)
        arg_names = [
            re.sub(r"[^A-Za-z0-9_]", "", a.split("=")[0].strip())
            for a in raw_args.split(",")
            if a.strip()
        ]
        ts_args = ", ".join(f"{a}: unknown" for a in arg_names if a)
        # Inspect body to see if function returns a number (e.g. Think interval)
        translated_body: list[str] = []
        returns_num = False
        for raw_ln in body_lines:
            st_lines, todos = _translate_statement(raw_ln)
            todo_count += todos
            for tl in st_lines:
                if tl.startswith("return "):
                    returns_num = True
                translated_body.append(f"    {tl}")

        ret_type = "number | void" if returns_num else "void"
        lines.append(f"export function {fn_name}({ts_args}): {ret_type} {{")
        if translated_body:
            lines.extend(translated_body)
        else:
            lines.append("    // TODO(cs2port-review): empty or unparsed Squirrel function body")
            todo_count += 1
        lines.append("}")
        lines.append("")

    # Register Instance.OnScriptInput hooks for every top-level function and RunScriptCode target
    hook_names = list(dict.fromkeys(emitted_fn_names))
    for call_expr in run_script_code_calls or []:
        m_call = re.match(r"^\s*([A-Za-z_]\w*)\s*\(", call_expr)
        if m_call and m_call.group(1) not in hook_names:
            hook_names.append(m_call.group(1))

    if hook_names:
        lines.append("// Hook Hammer `RunScriptInput` events (migrated from Source 1 `RunScriptCode`)")
        for h_name in hook_names:
            if h_name in emitted_fn_names:
                lines.append(f'Instance.OnScriptInput("{h_name}", () => {{ {h_name}(); }});')
            else:
                lines.append(
                    f'Instance.OnScriptInput("{h_name}", () => {{\n'
                    f'    Console.Log("[cs2port] TODO implement RunScriptCode target: {h_name}");\n'
                    "});"
                )
                todo_count += 1
        lines.append("")
    else:
        lines.append(
            f'Instance.OnActivate(() => {{ Console.Log("[cs2port] Loaded migrated script: {unit.path}"); }});'
        )
        lines.append("")

    return "\n".join(lines), todo_count


def _read_vscript_source(map_path: Path, script_path: str) -> str | None:
    norm = script_path.replace("\\", "/").lstrip("/")
    if not norm.lower().startswith("scripts/vscripts/"):
        norm = f"scripts/vscripts/{norm}"

    if map_path.suffix.lower() == ".bsp" and map_path.exists():
        try:
            bsp = BSP(map_path)
            pak: zipfile.ZipFile = bsp.pakfile
            for entry in pak.namelist():
                if entry.replace("\\", "/").lstrip("/").lower() == norm.lower():
                    return pak.read(entry).decode("utf-8", errors="ignore")
        except Exception:  # noqa: BLE001
            return None

    # Loose file lookup relative to .vmf directory
    cand = map_path.parent / norm
    if cand.exists():
        return cand.read_text(encoding="utf-8", errors="ignore")
    return None


def export_vscripts_to_cs_script(
    map_path: Path,
    ir: MapProjectIR,
    output_root: Path,
    *,
    cs2_root: Path | None = None,
    translator_plugin: VScriptTranslatorPlugin | None = None,
    max_repair_rounds: int = 2,
) -> VScriptExportSummary:
    """Export all Squirrel VScripts in `ir.scripts` to strict TypeScript cs_script + tsc check."""
    summary = VScriptExportSummary()
    if not ir.scripts:
        return summary

    out = Path(output_root).resolve()
    scripts_dir = out / "maps" / "scripts"
    scripts_dir.mkdir(parents=True, exist_ok=True)

    dts_dst = scripts_dir / "point_script.d.ts"
    dts_src = find_point_script_dts(cs2_root)
    if dts_src is not None:
        shutil.copy2(dts_src, dts_dst)
    elif not dts_dst.exists():
        dts_dst.write_text(_MINIMAL_POINT_SCRIPT_DTS, encoding="utf-8")
    dts_excerpt = dts_dst.read_text(encoding="utf-8", errors="ignore")[:4000]

    # Collect RunScriptCode expressions per targetname from IR connections
    run_calls_by_target: dict[str, list[str]] = {}
    for conn in ir.entities.connections:
        if conn.input.strip().lower() == "runscriptcode" and conn.param.strip():
            run_calls_by_target.setdefault(conn.target.strip().lower(), []).append(conn.param.strip())

    for unit in ir.scripts:
        src = _read_vscript_source(map_path, unit.path) or ""
        calls: list[str] = []
        for ent_ref in unit.attached_entities:
            tn = ent_ref.split(":", 1)[1].lower() if ":" in ent_ref else ent_ref.lower()
            calls.extend(run_calls_by_target.get(tn, []))

        ts_code, todo_cnt = transpile_squirrel_to_cs_script_ts(
            unit, src, run_script_code_calls=calls
        )
        slug = _slug_script_name(unit.path)
        ts_rel = f"maps/scripts/cs2port_vscript_{slug}.ts"
        js_rel = f"maps/scripts/cs2port_vscript_{slug}.js"
        ts_path = out / ts_rel
        ts_path.write_text(ts_code, encoding="utf-8")

        tsconfig_path = scripts_dir / f"tsconfig_{slug}.json"
        tsconfig_path.write_text(
            json.dumps(
                {
                    "compilerOptions": {
                        "strict": True,
                        "target": "es2022",
                        "module": "es2022",
                        "skipLibCheck": True,
                        "noEmit": False,
                    },
                    "include": [ts_path.name, "point_script.d.ts"],
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )

        # Optional LLM plugin hook with bounded tsc self-repair loop
        if translator_plugin is not None and src.strip():
            prev_err: str | None = None
            for _ in range(max_repair_rounds + 1):
                candidate = translator_plugin.translate(
                    VScriptTranslationRequest(
                        script_path=unit.path,
                        squirrel_source=src,
                        attached_entities=list(unit.attached_entities),
                        detected_apis=list(unit.detected_apis),
                        deterministic_ts_draft=ts_code,
                        point_script_dts_excerpt=dts_excerpt,
                        previous_tsc_error=prev_err,
                    )
                )
                ts_path.write_text(candidate, encoding="utf-8")
                st, tsc_out = run_tsc_check(tsconfig_path, emit_js=True)
                if st == "passed":
                    ts_code = candidate
                    break
                prev_err = tsc_out
            else:
                # Revert to verified deterministic skeleton if plugin failed after max rounds
                ts_path.write_text(ts_code, encoding="utf-8")

        (out / js_rel).unlink(missing_ok=True)
        status, tsc_out = run_tsc_check(tsconfig_path, emit_js=True)
        unit.generated_ts_path = ts_rel
        if status == "passed":
            unit.tsc_status = "passed"
            summary.passed_tsc += 1
        elif status == "failed":
            unit.tsc_status = "needs_manual_fix"
            summary.failed_tsc += 1
        else:
            unit.tsc_status = "skipped"
            summary.skipped_tsc += 1

        summary.scripts.append(
            VScriptExportItem(
                source_path=unit.path,
                ts_rel=ts_rel,
                js_rel=js_rel if (out / js_rel).exists() else None,
                functions=list(unit.detected_functions),
                todo_count=todo_cnt,
                tsc_status=status,
                tsc_output=tsc_out[:1000],
            )
        )

    (out / "vscript_manifest.json").write_text(summary.model_dump_json(indent=2), encoding="utf-8")
    return summary
