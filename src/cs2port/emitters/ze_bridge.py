"""M3.2 ZE entity bridge: native CS2 CustomHudLayout + TypeScript cs_script emitter."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

from pydantic import BaseModel, Field

from cs2port.env.tools import find_point_script_dts, run_tsc_check
from cs2port.ir.models import MapProjectIR

_MINIMAL_POINT_SCRIPT_DTS = """declare module "cs_script/point_script" {
    export const Instance: {
        Delay(delay: number): Promise<void>;
        GetGameTime(): number;
        SetThink(cb: () => void): void;
        SetNextThink(time: number): void;
        OnActivate(cb: () => void): void;
        OnScriptInput(name: string, cb: (inputData: { caller?: Entity; activator?: Entity }) => void): void;
        GetAllPlayerControllers(): CSPlayerController[];
    };
    export const Console: {
        Log(text: any): void;
        ServerCommand(command: string): void;
    };
    export const Entities: {
        FindByName(name: string): Entity[];
        FindByClass(className: string): Entity[];
        FireInput(config: { name: string; input: string; value?: any; delay?: number }): void;
    };
    export class Entity {
        IsValid(): boolean;
        GetEntityName(): string;
        SetHealth(health: number): void;
    }
    export class CSPlayerController extends Entity {
        GetPlayerSlot(): number;
        GetPlayerPawn(): CSPlayerPawn | undefined;
    }
    export class CSPlayerPawn extends Entity {
        GetPlayerController(): CSPlayerController | undefined;
        GiveNamedItem(name: string, autoDeploy?: boolean): void;
    }
    export class CustomHudLayout extends Entity {
        SetHasClass(panelId: string, className: string, hasClass?: boolean): void;
        SetHasClassForPlayer(
            playerSlot: number, panelId: string, className: string, hasClass?: boolean,
        ): void;
        SetDialogVariableString(panelId: string, variableName: string, value: string): void;
        SetDialogVariableStringForPlayer(
            playerSlot: number, panelId: string, variableName: string, value?: string,
        ): void;
    }
}
"""

_HUD_XML = """<root>
\t<styles>
\t\t<include src="file://{resources}/styles/custom_game/cs2port_hud.css" />
\t</styles>

\t<Panel class="Root">
\t\t<Panel id="cs2port_banner" class="Hidden">
\t\t\t<Label id="cs2port_label" class="BannerText" text="{s:msg}" />
\t\t</Panel>
\t</Panel>
</root>
"""

_HUD_CSS = """.Root {
    width: 100%;
    height: 100%;
}

#cs2port_banner {
    horizontal-align: center;
    vertical-align: top;
    margin-top: 96px;
    max-width: 960px;
    padding: 12px 28px;
    background-color: #0b0f17d8;
    border-top: 2px solid #f2b705;
    border-radius: 4px;
    transition-property: opacity;
    transition-duration: 0.25s;
    opacity: 1;

    &.Hidden {
        opacity: 0;
    }
}

.BannerText {
    horizontal-align: center;
    text-align: center;
    font-size: 26px;
    font-weight: bold;
    color: #f8fafc;
    text-shadow: 0px 2px 4px #000000cc;
}
"""

_SKIP_EQUIP_KEYS = {
    "id",
    "classname",
    "targetname",
    "origin",
    "angles",
    "spawnflags",
    "vscripts",
    "hammerid",
}


class GameTextSpec(BaseModel):
    """Source 1 game_text / env_hudhint entity bridged to CS2 CustomHudLayout."""

    targetname: str
    key: str
    message: str
    holdtime: float = 4.0
    all_players: bool = True
    kind: str = "game_text"


class SetTextAction(BaseModel):
    """Runtime SetText I/O action bridged to a deterministic RunScriptInput key."""

    input_key: str
    target_key: str
    new_text: str


class EquipAction(BaseModel):
    """Source 1 game_player_equip entity bridged to CSPlayerPawn.GiveNamedItem."""

    input_key: str
    targetname: str
    weapons: list[str] = Field(default_factory=list)


class SayAction(BaseModel):
    """Source 1 point_servercommand `say ...` announcement bridged to CS2 CustomHudLayout."""

    input_key: str
    targetname: str
    raw_param: str
    message: str
    holdtime: float = 5.0


class ZeBridgeSummary(BaseModel):
    """Summary of generated ZE CS2 HUD/cs_script bridge artifacts & I/O mappings."""

    enabled: bool = False
    hud_xml_rel: str | None = None
    hud_css_rel: str | None = None
    bridge_ts_rel: str | None = None
    bridge_js_rel: str | None = None
    tsc_status: str = "skipped"
    tsc_output: str = ""
    game_texts: list[GameTextSpec] = Field(default_factory=list)
    settext_actions: list[SetTextAction] = Field(default_factory=list)
    equip_actions: list[EquipAction] = Field(default_factory=list)
    say_actions: list[SayAction] = Field(default_factory=list)
    display_key_by_target: dict[str, str] = Field(default_factory=dict)
    hide_key_by_target: dict[str, str] = Field(default_factory=dict)
    settext_key_by_pair: dict[str, str] = Field(default_factory=dict)
    equip_key_by_target: dict[str, str] = Field(default_factory=dict)
    say_key_by_pair: dict[str, str] = Field(default_factory=dict)


def _slug(text: str, fallback: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")
    return re.sub(r"_+", "_", s) or fallback


def _safe_float(val: str | None, default: float) -> float:
    if not val:
        return default
    try:
        v = float(val.strip())
        return v if v > 0.0 else default
    except ValueError:
        return default


def _safe_int(val: str | None, default: int) -> int:
    if not val:
        return default
    try:
        return int(float(val.strip()))
    except ValueError:
        return default


def render_ze_bridge_ts(summary: ZeBridgeSummary) -> str:
    """Render strictly-typed CS2 cs_script TypeScript bridge (passes strict tsc + point_script.d.ts)."""
    gt_payload = {
        gt.key: {
            "message": gt.message,
            "holdtime": gt.holdtime,
            "allPlayers": gt.all_players,
        }
        for gt in summary.game_texts
    }
    settext_payload = [
        {"inputKey": act.input_key, "targetKey": act.target_key, "newText": act.new_text}
        for act in summary.settext_actions
    ]
    equip_payload = [
        {"inputKey": act.input_key, "weapons": act.weapons}
        for act in summary.equip_actions
    ]
    say_payload = [
        {
            "inputKey": act.input_key,
            "rawParam": act.raw_param,
            "message": act.message,
            "holdtime": act.holdtime,
        }
        for act in summary.say_actions
    ]

    gt_json = json.dumps(gt_payload, ensure_ascii=False, indent=4)
    settext_json = json.dumps(settext_payload, ensure_ascii=False, indent=4)
    equip_json = json.dumps(equip_payload, ensure_ascii=False, indent=4)
    say_json = json.dumps(say_payload, ensure_ascii=False, indent=4)

    return f"""// GENERATED BY cs2port (M3.2 ZE entity -> CS2 cs_script + CustomHudLayout bridge)
import {{
    Console,
    CSPlayerPawn,
    CustomHudLayout,
    Entities,
    Entity,
    Instance,
}} from "cs_script/point_script";

interface HudTextEntry {{
    message: string;
    holdtime: number;
    allPlayers: boolean;
}}

interface SetTextItem {{
    inputKey: string;
    targetKey: string;
    newText: string;
}}

interface SayActionItem {{
    inputKey: string;
    rawParam: string;
    message: string;
    holdtime: number;
}}

const HUD_LAYOUT_NAME = "cs2port_hud_layout";
const TEXT_STATE: Record<string, HudTextEntry> = {gt_json};
const SET_TEXT_ACTIONS: ReadonlyArray<SetTextItem> = {settext_json};
const EQUIP_ACTIONS: ReadonlyArray<{{ inputKey: string; weapons: string[] }}> = {equip_json};
const SAY_ACTIONS: ReadonlyArray<SayActionItem> = {say_json};

let bannerSeq = 0;

function getHudLayout(): CustomHudLayout | undefined {{
    const candidates = [
        ...Entities.FindByName(HUD_LAYOUT_NAME),
        ...Entities.FindByName(`[PR#]${{HUD_LAYOUT_NAME}}`),
        ...Entities.FindByClass("custom_hud_layout"),
    ];
    for (const ent of candidates) {{
        if (ent instanceof CustomHudLayout && ent.IsValid()) {{
            return ent;
        }}
    }}
    return undefined;
}}

function hideBanner(playerSlot?: number): void {{
    const hud = getHudLayout();
    if (!hud) return;
    if (playerSlot !== undefined) {{
        hud.SetHasClassForPlayer(playerSlot, "cs2port_banner", "Hidden", true);
    }} else {{
        hud.SetHasClass("cs2port_banner", "Hidden", true);
    }}
}}

function showBanner(entry: HudTextEntry, activator?: Entity): void {{
    const msg = entry.message.trim();
    if (!msg) return;
    Console.Log(`[cs2port HUD] ${{msg}}`);
    const hud = getHudLayout();
    if (!hud) return;

    let slot: number | undefined = undefined;
    if (!entry.allPlayers && activator instanceof CSPlayerPawn) {{
        slot = activator.GetPlayerController()?.GetPlayerSlot();
    }}

    if (slot !== undefined) {{
        hud.SetDialogVariableStringForPlayer(slot, "cs2port_label", "msg", msg);
        hud.SetHasClassForPlayer(slot, "cs2port_banner", "Hidden", false);
    }} else {{
        hud.SetDialogVariableString("cs2port_label", "msg", msg);
        hud.SetHasClass("cs2port_banner", "Hidden", false);
    }}

    const seq = ++bannerSeq;
    const holdSec = Math.max(0.5, entry.holdtime);
    void (async () => {{
        await Instance.Delay(holdSec);
        if (bannerSeq === seq) {{
            hideBanner(slot);
        }}
    }})();
}}

for (const key of Object.keys(TEXT_STATE)) {{
    Instance.OnScriptInput(`display_${{key}}`, (inputData) => {{
        const entry = TEXT_STATE[key];
        if (entry) {{
            showBanner(entry, inputData.activator);
        }}
    }});
    Instance.OnScriptInput(`hide_${{key}}`, (inputData) => {{
        let slot: number | undefined = undefined;
        if (inputData.activator instanceof CSPlayerPawn) {{
            slot = inputData.activator.GetPlayerController()?.GetPlayerSlot();
        }}
        hideBanner(slot);
    }});
}}

for (const action of SET_TEXT_ACTIONS) {{
    Instance.OnScriptInput(action.inputKey, () => {{
        const entry = TEXT_STATE[action.targetKey];
        if (entry) {{
            entry.message = action.newText;
        }}
    }});
}}

for (const eq of EQUIP_ACTIONS) {{
    Instance.OnScriptInput(eq.inputKey, (inputData) => {{
        if (inputData.activator instanceof CSPlayerPawn) {{
            for (const weapon of eq.weapons) {{
                inputData.activator.GiveNamedItem(weapon, false);
            }}
            return;
        }}
        for (const ctrl of Instance.GetAllPlayerControllers()) {{
            const pawn = ctrl.GetPlayerPawn();
            if (pawn && pawn.IsValid()) {{
                for (const weapon of eq.weapons) {{
                    pawn.GiveNamedItem(weapon, false);
                }}
            }}
        }}
    }});
}}

for (const say of SAY_ACTIONS) {{
    Instance.OnScriptInput(say.inputKey, () => {{
        Console.ServerCommand(say.rawParam);
        showBanner({{
            message: say.message,
            holdtime: say.holdtime,
            allPlayers: true,
        }});
    }});
}}
"""


def _strip_ts_types_fallback(ts_source: str) -> str:
    """Deterministic JS fallback if `tsc` is absent on a Tier 1 offline machine."""
    # Emit clean ES2022 JS by removing TS-only interface/type annotations from our own template.
    out = re.sub(r"interface HudTextEntry \{[^}]*\}\n\n", "", ts_source, flags=re.DOTALL)
    out = re.sub(r"interface SetTextItem \{[^}]*\}\n\n", "", out, flags=re.DOTALL)
    out = re.sub(r"interface SayActionItem \{[^}]*\}\n\n", "", out, flags=re.DOTALL)
    out = out.replace("    Entity,\n", "")
    out = out.replace(": Record<string, HudTextEntry>", "")
    out = out.replace(": ReadonlyArray<SetTextItem>", "")
    out = out.replace(": ReadonlyArray<SayActionItem>", "")
    out = out.replace(": ReadonlyArray<{ inputKey: string; weapons: string[] }>", "")
    out = out.replace("): CustomHudLayout | undefined {", ") {")
    out = out.replace("(playerSlot?: number): void {", "(playerSlot) {")
    out = out.replace("(entry: HudTextEntry, activator?: Entity): void {", "(entry, activator) {")
    out = out.replace("let slot: number | undefined = undefined;", "let slot = undefined;")
    return out


def export_ze_bridge(
    ir: MapProjectIR,
    output_root: Path,
    *,
    cs2_root: Path | None = None,
) -> ZeBridgeSummary:
    """Export native CS2 CustomHudLayout + TypeScript cs_script bridge for ZE HUD & equip entities."""
    out = Path(output_root).resolve()
    summary = ZeBridgeSummary()

    used_keys: set[str] = set()
    target_to_key: dict[str, str] = {}
    server_cmd_targets: set[str] = set()

    for node in ir.entities.nodes:
        cls = node.classname.lower()
        tn = (node.targetname or "").strip()
        if not tn:
            continue
        tn_low = tn.lower()

        if cls in {"point_servercommand", "point_clientcommand"}:
            server_cmd_targets.add(tn_low)
            continue

        if cls in {"game_text", "env_hudhint"}:
            if tn_low in target_to_key:
                continue
            key = _slug(tn, f"hud_{node.index}")
            if key in used_keys:
                key = f"{key}_{node.index}"
            used_keys.add(key)
            target_to_key[tn_low] = key
            sf = _safe_int(node.kv.get("spawnflags"), 1)
            all_players = True if cls == "env_hudhint" else bool(sf & 1)
            hold = _safe_float(node.kv.get("holdtime"), 4.0)
            msg = node.kv.get("message", "")
            summary.game_texts.append(
                GameTextSpec(
                    targetname=tn,
                    key=key,
                    message=msg,
                    holdtime=hold,
                    all_players=all_players,
                    kind=cls,
                )
            )
            summary.display_key_by_target[tn_low] = f"display_{key}"
            summary.hide_key_by_target[tn_low] = f"hide_{key}"

        elif cls == "game_player_equip":
            if tn_low in summary.equip_key_by_target:
                continue
            weapons = [
                k
                for k in sorted(node.kv)
                if k.lower() not in _SKIP_EQUIP_KEYS
                and (k.lower().startswith("weapon_") or k.lower().startswith("item_"))
            ]
            if not weapons:
                continue
            eq_key = f"equip_{len(summary.equip_actions)}"
            summary.equip_actions.append(
                EquipAction(input_key=eq_key, targetname=tn, weapons=weapons)
            )
            summary.equip_key_by_target[tn_low] = eq_key

    # Collect dynamic SetText I/O mutations targeting bridged game_text entities
    for conn in ir.entities.connections:
        if conn.input.strip().lower() != "settext":
            continue
        tgt_low = conn.target.strip().lower()
        tgt_key = target_to_key.get(tgt_low)
        if tgt_key is None:
            continue
        pair_key = f"{tgt_low}::{conn.param}"
        if pair_key in summary.settext_key_by_pair:
            continue
        act_key = f"settext_{len(summary.settext_actions)}"
        summary.settext_key_by_pair[pair_key] = act_key
        summary.settext_actions.append(
            SetTextAction(input_key=act_key, target_key=tgt_key, new_text=conn.param)
        )

    # Collect point_servercommand / point_clientcommand `say ...` announcements
    for conn in ir.entities.connections:
        if conn.input.strip().lower() != "command":
            continue
        tgt_low = conn.target.strip().lower()
        if tgt_low not in server_cmd_targets:
            continue
        raw_param = conn.param
        m_say = re.match(
            r"^\s*(?:say|sm_csay|sm_hsay|sm_msay|echo)\s+(.+?)\s*$",
            raw_param,
            flags=re.IGNORECASE,
        )
        if not m_say:
            continue
        msg = m_say.group(1).strip()
        if len(msg) >= 2 and msg[0] == msg[-1] and msg[0] in {'"', "'"}:
            msg = msg[1:-1].strip()
        if not msg:
            continue
        pair_key = f"{tgt_low}::{raw_param}"
        if pair_key in summary.say_key_by_pair:
            continue
        say_key = f"say_{len(summary.say_actions)}"
        summary.say_key_by_pair[pair_key] = say_key
        summary.say_actions.append(
            SayAction(
                input_key=say_key,
                targetname=conn.target.strip(),
                raw_param=raw_param,
                message=msg,
                holdtime=5.0,
            )
        )

    if not summary.game_texts and not summary.equip_actions and not summary.say_actions:
        return summary

    summary.enabled = True
    out.mkdir(parents=True, exist_ok=True)

    # 1. Emit Panorama HUD XML + CSS when game_text/env_hudhint or say announcements exist
    if summary.game_texts or summary.say_actions:
        xml_rel = "panorama/layout/custom_game/cs2port_hud.xml"
        css_rel = "panorama/styles/custom_game/cs2port_hud.css"
        (out / xml_rel).parent.mkdir(parents=True, exist_ok=True)
        (out / css_rel).parent.mkdir(parents=True, exist_ok=True)
        (out / xml_rel).write_text(_HUD_XML, encoding="utf-8")
        (out / css_rel).write_text(_HUD_CSS, encoding="utf-8")
        summary.hud_xml_rel = xml_rel
        summary.hud_css_rel = css_rel

    # 2. Emit point_script.d.ts + tsconfig.json + cs2port_ze_bridge.ts
    scripts_dir = out / "maps" / "scripts"
    scripts_dir.mkdir(parents=True, exist_ok=True)
    dts_dst = scripts_dir / "point_script.d.ts"
    dts_src = find_point_script_dts(cs2_root)
    if dts_src is not None:
        shutil.copy2(dts_src, dts_dst)
    elif not dts_dst.exists():
        dts_dst.write_text(_MINIMAL_POINT_SCRIPT_DTS, encoding="utf-8")

    ts_rel = "maps/scripts/cs2port_ze_bridge.ts"
    js_rel = "maps/scripts/cs2port_ze_bridge.js"
    ts_source = render_ze_bridge_ts(summary)
    (out / ts_rel).write_text(ts_source, encoding="utf-8")
    summary.bridge_ts_rel = ts_rel

    tsconfig_path = scripts_dir / "tsconfig.json"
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
                "include": ["cs2port_ze_bridge.ts", "point_script.d.ts"],
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    # 3. Compile & strictly type-check with tsc against official point_script.d.ts.
    # Remove any pre-existing .js first so a TS5033 --noEmit fallback never leaves a stale .js behind.
    js_path = out / js_rel
    js_path.unlink(missing_ok=True)
    status, tsc_out = run_tsc_check(tsconfig_path, emit_js=True)
    summary.tsc_status = status
    summary.tsc_output = tsc_out[:1200]
    if status == "passed" and js_path.exists():
        summary.bridge_js_rel = js_rel
    else:
        # Offline / TS5033 fallback: emit deterministic ES2022 JS from our strictly typed template
        js_path.write_text(_strip_ts_types_fallback(ts_source), encoding="utf-8")
        summary.bridge_js_rel = js_rel

    (out / "ze_bridge_manifest.json").write_text(summary.model_dump_json(indent=2), encoding="utf-8")
    return summary
