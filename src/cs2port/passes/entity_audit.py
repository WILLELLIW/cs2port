"""Entity I/O directed graph resolver and ZE/Source 2 compatibility auditor."""

from __future__ import annotations

import fnmatch
import sys
from pathlib import Path
from typing import Any

import yaml

from cs2port.ir.models import EntityRewriteAction, MapProjectIR
from cs2port.passes.base import MapPass

_SPECIAL_IO_TARGETS = {
    "!self",
    "!activator",
    "!caller",
    "!player",
    "!pvsplayer",
    "!picker",
    "worldspawn",
    "player",
}


def _default_rules_path() -> Path:
    # Works in PyInstaller bundle, editable source tree, and cwd beside repo root.
    rel = Path("mappings") / "entities" / "source1_to_cs2.yaml"
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        mei_candidate = Path(meipass) / rel
        if mei_candidate.exists():
            return mei_candidate
    repo_candidate = Path(__file__).resolve().parents[3] / rel
    if repo_candidate.exists():
        return repo_candidate
    return Path.cwd() / rel


def load_entity_rules(rules_path: Path | None = None) -> dict[str, Any]:
    path = rules_path or _default_rules_path()
    if not path.exists():
        return {
            "valve_excluded_entities": [],
            "ze_critical_entities": [],
            "ze_indicator_classes": [],
        }
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return dict(data)


class EntityAuditPass(MapPass):
    """Resolve entity I/O targets, detect dangling links, and audit ZE / Valve exclusions."""

    name = "entity_audit"

    def __init__(self, rules_path: Path | None = None) -> None:
        self.rules = load_entity_rules(rules_path)

    def run(self, ir: MapProjectIR) -> MapProjectIR:
        nodes = ir.entities.nodes
        by_targetname: dict[str, list[int]] = {}
        by_classname: dict[str, list[int]] = {}
        for node in nodes:
            by_classname.setdefault(node.classname.lower(), []).append(node.index)
            if node.targetname:
                by_targetname.setdefault(node.targetname.lower(), []).append(node.index)

        # 1. Resolve directed I/O connections and detect dangling references.
        dangling_count = 0
        dangling_by_target: dict[str, list[tuple[str, str, str]]] = {}
        gmod_zs_dangling: list[tuple[str, str, str]] = []
        say_commands: list[tuple[str, str]] = []
        non_say_commands: list[tuple[str, str]] = []
        for conn in ir.entities.connections:
            raw_target = conn.target.strip().lower()
            if not raw_target:
                continue
            if raw_target in _SPECIAL_IO_TARGETS or raw_target.startswith("!"):
                conn.is_dangling = False
                continue

            matched: list[int] = []
            if "*" in raw_target:
                for tname, idxs in by_targetname.items():
                    if fnmatch.fnmatchcase(tname, raw_target):
                        matched.extend(idxs)
            else:
                matched.extend(by_targetname.get(raw_target, []))
                if not matched:
                    matched.extend(by_classname.get(raw_target, []))

            conn.resolved_target_indices = sorted(set(matched))
            conn.is_dangling = len(conn.resolved_target_indices) == 0

            if conn.is_dangling:
                dangling_count += 1
                src_label = f"{conn.src_classname}({conn.src_targetname or f'#{conn.src_index}'})"
                dangling_by_target.setdefault(conn.target.strip(), []).append(
                    (src_label, conn.output, conn.input)
                )
                if raw_target.startswith(("zsmessage", "hu_hint", "zs_")) or (
                    raw_target == "difficulty" and "zombie" in conn.input.lower()
                ):
                    gmod_zs_dangling.append((conn.target.strip(), conn.input, conn.param.strip()))

            # Capture console commands dispatched to point_servercommand / point_clientcommand
            if conn.input.lower() == "command" and conn.param.strip():
                for target_idx in conn.resolved_target_indices:
                    target_node = nodes[target_idx]
                    if target_node.classname in {"point_servercommand", "point_clientcommand"}:
                        src_label = f"{conn.src_classname}({conn.src_targetname or f'#{conn.src_index}'})"
                        cmd_text = conn.param.strip()
                        if cmd_text.lower().startswith("say "):
                            say_commands.append((src_label, cmd_text))
                        else:
                            non_say_commands.append((src_label, cmd_text))

        ir.entities.dangling_connection_count = dangling_count

        if gmod_zs_dangling:
            sample_msgs = [p for _, _, p in gmod_zs_dangling if p][:3]
            preview = " / ".join(sample_msgs) if sample_msgs else "无文本参数"
            ir.add_diagnostic(
                severity="warn",
                code="ZE_GMOD_ZS_LEFTOVER_IO",
                category="ze",
                message=(
                    f"检测到 {len(gmod_zs_dangling)} 条源自 GMod Zombie Survival 的残留断链 I/O"
                    f"（如 zsmessage / hu_hint / difficulty，示例：{preview}）。"
                ),
                fix_hint=(
                    "原图在从 GMod 移植到 CS:GO 时删除了 ZS 专用实体但未清理输出；"
                    "M3 阶段可自动将 zsmessage 文本恢复为 CS2 cs_script 聊天或 HUD 公告。"
                ),
            )

        sorted_dangling = sorted(
            dangling_by_target.items(),
            key=lambda kv: (-len(kv[1]), kv[0].lower()),
        )
        for target_name, hits in sorted_dangling[:20]:
            inputs = sorted({inp for _, _, inp in hits})[:4]
            sample_src = hits[0][0]
            ir.add_diagnostic(
                severity="warn",
                code="ENTITY_IO_DANGLING",
                category="entity",
                entity_ref=f"目标 {target_name} (断链 {len(hits)} 次)",
                message=(
                    f"I/O 断链：共 {len(hits)} 条输出指向不存在的目标 `{target_name}`"
                    f"（输入 {', '.join(inputs)}，示例来源 {sample_src}）。"
                ),
                fix_hint="若目标由 point_template 动态生成可忽略；否则请核对目标名或清理失效输出。",
            )
        if len(sorted_dangling) > 20:
            rest_targets = len(sorted_dangling) - 20
            rest_conns = sum(len(hits) for _, hits in sorted_dangling[20:])
            ir.add_diagnostic(
                severity="info",
                code="ENTITY_IO_DANGLING_OVERFLOW",
                category="entity",
                message=(
                    f"另有 {rest_targets} 个缺失目标（共 {rest_conns} 条断链）已折叠，"
                    "明细见 map_ir.json。"
                ),
            )

        # 2. Apply Valve exclusion rules & ZE critical entity rules.
        valve_rules = {
            item["classname"].lower(): item
            for item in self.rules.get("valve_excluded_entities", [])
        }
        ze_rules = {
            item["classname"].lower(): item
            for item in self.rules.get("ze_critical_entities", [])
        }
        ze_indicators = {cls.lower() for cls in self.rules.get("ze_indicator_classes", [])}

        rewrite_actions: list[EntityRewriteAction] = []
        ze_score = 0
        # Group repeated identical class diagnostics to avoid spamming 500 ambient_generics
        class_hit_counter: dict[str, int] = {}

        for node in nodes:
            cls = node.classname.lower()
            if cls in ze_indicators:
                ze_score += 1

            rule = ze_rules.get(cls) or valve_rules.get(cls)
            if rule is None:
                continue

            is_ze_rule = cls in ze_rules
            rule_id = f"{'ze' if is_ze_rule else 'valve'}:{cls}"
            rewrite_actions.append(
                EntityRewriteAction(
                    entity_index=node.index,
                    classname=cls,
                    targetname=node.targetname,
                    action=rule["action"],
                    target_classname=rule.get("target_classname"),
                    reason=rule["reason"],
                    rule_id=rule_id,
                )
            )
            class_hit_counter[cls] = class_hit_counter.get(cls, 0) + 1

        for cls, count in sorted(class_hit_counter.items()):
            is_ze_rule = cls in ze_rules
            rule = ze_rules[cls] if is_ze_rule else valve_rules[cls]
            ir.add_diagnostic(
                severity=rule.get("severity", "warn"),
                code=f"ENTITY_{'ZE' if is_ze_rule else 'EXCLUDED'}_{cls.upper()}",
                category="ze" if is_ze_rule else "entity",
                entity_ref=f"{cls} (共 {count} 个)",
                message=f"发现 {count} 个 `{cls}`：{rule['reason']}",
                fix_hint=rule.get("fix_hint"),
            )

        # Surface captured console commands (split harmless `say` broadcasts vs risky cvars)
        if say_commands:
            preview = " | ".join(cmd for _, cmd in say_commands[:3])
            ir.add_diagnostic(
                severity="info",
                code="ZE_SERVER_COMMAND_SAY",
                category="ze",
                entity_ref=f"point_servercommand ({len(say_commands)} 条 say)",
                message=f"捕获 {len(say_commands)} 条 `say` 倒计时/提示公告（示例：{preview}）。",
                fix_hint="此类纯公告指令迁移风险低，M3 阶段可自动转为 CS2 point_script / custom_hud_layout。",
            )
        for src_label, cmd_str in non_say_commands[:25]:
            ir.add_diagnostic(
                severity="warn",
                code="ZE_SERVER_COMMAND_CALL",
                category="ze",
                entity_ref=src_label,
                message=f"实体通过 I/O 发送非公告服务端指令：`{cmd_str}`",
                fix_hint="确认该指令在 CS2 中仍受允许，或改用 cs_script (point_script) 实现对应逻辑。",
            )
        if len(non_say_commands) > 25:
            ir.add_diagnostic(
                severity="info",
                code="ZE_SERVER_COMMAND_OVERFLOW",
                category="ze",
                message=(
                    f"还有 {len(non_say_commands) - 25} 条非公告服务端指令未逐条展开，"
                    "详见 map_ir.json。"
                ),
            )

        # 3. Finalize ZE score and archetype promotion.
        if ir.scripts:
            ze_score += len(ir.scripts) * 3
        ir.entities.rewrite_actions = rewrite_actions
        ir.entities.ze_indicator_score = ze_score
        if ir.meta.map_archetype == "unknown" and ze_score >= 6:
            ir.meta.map_archetype = "ze"

        # 4. Audit high-risk VScript units.
        for unit in ir.scripts:
            if unit.risk_level == "high":
                ir.add_diagnostic(
                    severity="error",
                    code="VSCRIPT_HIGH_RISK",
                    category="vscript",
                    asset_ref=unit.path,
                    message=(
                        f"高风险 VScript `{unit.path}`（{unit.line_count} 行），"
                        f"检测到敏感/已变 API：{', '.join(unit.detected_apis)}。"
                    ),
                    fix_hint=(
                        "M3 阶段建议用 VScript→cs_script 插件生成 TypeScript 初稿，"
                        "并重点人工复核 NetProps/控制台/Think 逻辑。"
                    ),
                )
            elif unit.origin != "missing":
                ir.add_diagnostic(
                    severity="warn",
                    code="VSCRIPT_REQUIRES_MIGRATION",
                    category="vscript",
                    asset_ref=unit.path,
                    message=(
                        f"发现 Squirrel 脚本 `{unit.path}`（{unit.line_count} 行，"
                        f"函数数 {len(unit.detected_functions)}），"
                        "CS2 不支持旧版 Squirrel VScript。"
                    ),
                    fix_hint="需要迁移至 CS2 point_script (TypeScript/JavaScript cs_script)。",
                )

        return ir
