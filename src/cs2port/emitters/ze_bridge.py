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
    type Vector = { x: number; y: number; z: number };
    type RotationVector = { x: number; y: number; z: number };
    type QAngle = { pitch: number; yaw: number; roll: number };
    export enum CSMoveType {
        INVALID = -1,
        NONE,
        WALK,
        FLYGRAVITY,
        VPHYSICS,
        NOCLIP,
        OBSERVER,
        LADDER,
        CUSTOM,
    }
    export enum CSInputs {
        NONE = 0,
        JUMP = 1 << 6,
    }
    export const Instance: {
        Delay(delay: number): Promise<void>;
        GetGameTime(): number;
        SetThink(cb: () => void): void;
        SetNextThink(time: number): void;
        QueueAfterThinks(cb: () => void): void;
        OnActivate(cb: () => void): void;
        OnRoundStart(cb: () => void): void;
        OnBeginRoundRestart(cb: () => void): void;
        OnScriptReload<T>(config: { before?: () => T; after?: (memory: T) => void }): void;
        OnPlayerJump(cb: (event: { player: CSPlayerPawn }) => void): void;
        OnScriptInput(name: string, cb: (inputData: { caller?: Entity; activator?: Entity }) => void): void;
        GetAllPlayerControllers(): CSPlayerController[];
        TracePlayer(trace: {
            start: Vector;
            end?: Vector;
            player: CSPlayerPawn;
            isDucked?: boolean;
        }): {
            fraction: number;
            end: Vector;
            didHit: boolean;
            startedInSolid: boolean;
            normal: Vector;
            hitEntity?: Entity;
        };
    };
    export const Console: {
        Log(text: any): void;
        ServerCommand(command: string): void;
        RegisterCheatCommand(name: string, cb: (args: string) => void): void;
    };
    export const Entities: {
        FindByName(name: string): Entity[];
        FindByClass(className: string): Entity[];
        FireInput(config: { name: string; input: string; value?: any; delay?: number }): void;
    };
    export class Entity {
        IsValid(): boolean;
        IsWorld(): boolean;
        IsAlive(): boolean;
        GetClassName(): string;
        GetEntityName(): string;
        GetParent(): Entity | undefined;
        GetGroundEntity(): Entity | undefined;
        GetAbsOrigin(): Vector;
        GetAbsAngles(): QAngle;
        GetAbsVelocity(): Vector;
        GetMoveType(): CSMoveType;
        Move(newValues: {
            position?: Vector;
            angles?: QAngle;
            velocity?: Vector;
            angularVelocity?: RotationVector;
        }): void;
        Teleport(newValues: {
            position?: Vector;
            angles?: QAngle;
            velocity?: Vector;
            angularVelocity?: RotationVector;
        }): void;
        SetHealth(health: number): void;
    }
    export class CSPlayerController extends Entity {
        GetPlayerSlot(): number;
        GetPlayerPawn(): CSPlayerPawn | undefined;
    }
    export class CSPlayerPawn extends Entity {
        GetPlayerController(): CSPlayerController | undefined;
        GiveNamedItem(name: string, autoDeploy?: boolean): void;
        IsNoclipping(): boolean;
        WasInputJustPressed(inputs: CSInputs): boolean;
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


_MOVING_PLATFORM_TRIGGER_CLASSES = {
    "func_tracktrain",
    "func_tanktrain",
    "func_movelinear",
    "func_platrot",
    "func_rotating",
}


class ZeBridgeSummary(BaseModel):
    """Summary of generated ZE CS2 HUD/cs_script bridge artifacts & I/O mappings."""

    enabled: bool = False
    hud_xml_rel: str | None = None
    hud_css_rel: str | None = None
    bridge_ts_rel: str | None = None
    bridge_js_rel: str | None = None
    tsc_status: str = "skipped"
    tsc_output: str = ""
    moving_platform_count: int = 0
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
    enable_platform_carry = "true" if summary.moving_platform_count > 0 else "false"

    return f"""// GENERATED BY cs2port (M3.2 ZE cs_script + CustomHudLayout + Platform Carrier)
import {{
    Console,
    CSInputs,
    CSMoveType,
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

interface Vec3 {{
    x: number;
    y: number;
    z: number;
}}

interface Ang3 {{
    pitch: number;
    yaw: number;
    roll: number;
}}

interface PlatformTrackState {{
    prevOrigin: Vec3;
    prevAngles: Ang3;
    curOrigin: Vec3;
    curAngles: Ang3;
    vel: Vec3;
    lastMoveTime: number;
    movedThisPass: boolean;
    angChanged: boolean;
    teleported: boolean;
}}

interface PlayerCarryState {{
    lastCarrier?: Entity;
    lastPos: Vec3;
    lastVel: Vec3;
    hasLast: boolean;
    wasDescending: boolean;
    jumpGraceUntil: number;
}}

const HUD_LAYOUT_NAME = "cs2port_hud_layout";
const ENABLE_PLATFORM_CARRY = {enable_platform_carry};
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

// --- CS2 Moving Platform / Helicopter Player Carrier ---
// Recent CS2 engine updates no longer impart horizontal/diagonal ground carry on
// func_tracktrain / func_movelinear platforms. Track rigid-body per-tick motion and
// smoothly carry grounded players with Entity.Move() + TracePlayer() anti-clipping.
const MOVER_CLASSES: ReadonlyArray<string> = [
    "func_tracktrain",
    "func_tanktrain",
    "func_movelinear",
    "func_platrot",
    "func_rotating",
    "func_door",
    "func_door_rotating",
];
const MOVER_CLASS_SET = new Set<string>(MOVER_CLASSES);
const DEG_TO_RAD = Math.PI / 180;

const platformStates = new Map<Entity, PlatformTrackState>();
const playerStates = new Map<Entity, PlayerCarryState>();
let lastCarryTime = 0;
let nextScanTime = 0;
let platformDebug = false;
let nextDebugLogTime = 0;

function angleBasis(a: Ang3): [Vec3, Vec3, Vec3] {{
    const sp = Math.sin(a.pitch * DEG_TO_RAD);
    const cp = Math.cos(a.pitch * DEG_TO_RAD);
    const sy = Math.sin(a.yaw * DEG_TO_RAD);
    const cy = Math.cos(a.yaw * DEG_TO_RAD);
    const sr = Math.sin(a.roll * DEG_TO_RAD);
    const cr = Math.cos(a.roll * DEG_TO_RAD);
    const fwd: Vec3 = {{ x: cp * cy, y: cp * sy, z: -sp }};
    const left: Vec3 = {{
        x: sr * sp * cy - cr * sy,
        y: sr * sp * sy + cr * cy,
        z: sr * cp,
    }};
    const up: Vec3 = {{
        x: cr * sp * cy + sr * sy,
        y: cr * sp * sy - sr * cy,
        z: cr * cp,
    }};
    return [fwd, left, up];
}}

function computeRigidDelta(point: Vec3, plat: PlatformTrackState): Vec3 {{
    if (!plat.angChanged) {{
        return {{
            x: plat.curOrigin.x - plat.prevOrigin.x,
            y: plat.curOrigin.y - plat.prevOrigin.y,
            z: plat.curOrigin.z - plat.prevOrigin.z,
        }};
    }}
    const rx = point.x - plat.prevOrigin.x;
    const ry = point.y - plat.prevOrigin.y;
    const rz = point.z - plat.prevOrigin.z;
    const [pf, pl, pu] = angleBasis(plat.prevAngles);
    const lx = rx * pf.x + ry * pf.y + rz * pf.z;
    const ly = rx * pl.x + ry * pl.y + rz * pl.z;
    const lz = rx * pu.x + ry * pu.y + rz * pu.z;
    const [cf, cl, cu] = angleBasis(plat.curAngles);
    const nx = plat.curOrigin.x + lx * cf.x + ly * cl.x + lz * cu.x;
    const ny = plat.curOrigin.y + lx * cf.y + ly * cl.y + lz * cu.y;
    const nz = plat.curOrigin.z + lx * cf.z + ly * cl.z + lz * cu.z;
    return {{ x: nx - point.x, y: ny - point.y, z: nz - point.z }};
}}

function findMoverAncestor(ent: Entity | undefined): Entity | undefined {{
    let cur = ent;
    for (let depth = 0; depth < 8 && cur && cur.IsValid(); depth++) {{
        if (cur.IsWorld()) return undefined;
        if (MOVER_CLASS_SET.has(cur.GetClassName())) {{
            return cur;
        }}
        cur = cur.GetParent();
    }}
    return undefined;
}}

function isPlatformCarrier(ent: Entity | undefined): boolean {{
    return findMoverAncestor(ent) !== undefined;
}}

function sameCarrierFamily(a: Entity | undefined, b: Entity | undefined): boolean {{
    if (!a || !b || !a.IsValid() || !b.IsValid()) return false;
    if (a === b) return true;
    const ra = findMoverAncestor(a);
    const rb = findMoverAncestor(b);
    return ra !== undefined && ra === rb;
}}

function resolveCarrierEntity(pawn: CSPlayerPawn): Entity | undefined {{
    let cur: Entity | undefined = pawn.GetGroundEntity();
    for (let depth = 0; depth < 6 && cur && cur.IsValid(); depth++) {{
        if (cur.IsWorld()) return undefined;
        if (cur.GetClassName() === "player") {{
            cur = cur.GetGroundEntity();
            continue;
        }}
        return isPlatformCarrier(cur) ? cur : undefined;
    }}
    return undefined;
}}

function findPlatformUnderFeet(pawn: CSPlayerPawn, pos: Vec3, maxDrop: number): Entity | undefined {{
    const tr = Instance.TracePlayer({{
        start: pos,
        end: {{ x: pos.x, y: pos.y, z: pos.z - maxDrop }},
        player: pawn,
    }});
    if (!tr.didHit || !tr.hitEntity || !tr.hitEntity.IsValid() || tr.hitEntity.IsWorld()) {{
        return undefined;
    }}
    if (tr.hitEntity.GetClassName() === "player") {{
        return resolveCarrierEntity(tr.hitEntity as CSPlayerPawn);
    }}
    return isPlatformCarrier(tr.hitEntity) ? tr.hitEntity : undefined;
}}

function movePawn(pawn: CSPlayerPawn, position?: Vec3, velocity?: Vec3): void {{
    const payload: {{ position?: Vec3; velocity?: Vec3 }} = {{}};
    if (position !== undefined) payload.position = position;
    if (velocity !== undefined) payload.velocity = velocity;
    if (typeof pawn.Move === "function") {{
        pawn.Move(payload);
    }} else {{
        pawn.Teleport(payload);
    }}
}}

function trackPlatformEntity(ent: Entity): PlatformTrackState {{
    let st = platformStates.get(ent);
    if (!st) {{
        const org = ent.GetAbsOrigin();
        const ang = ent.GetAbsAngles();
        st = {{
            prevOrigin: org,
            prevAngles: ang,
            curOrigin: org,
            curAngles: ang,
            vel: {{ x: 0, y: 0, z: 0 }},
            lastMoveTime: Instance.GetGameTime(),
            movedThisPass: false,
            angChanged: false,
            teleported: false,
        }};
        platformStates.set(ent, st);
    }}
    return st;
}}

function scanMoverEntities(): void {{
    for (const cls of MOVER_CLASSES) {{
        for (const ent of Entities.FindByClass(cls)) {{
            if (ent && ent.IsValid()) {{
                trackPlatformEntity(ent);
            }}
        }}
    }}
}}

function resetPlatformCarryState(): void {{
    platformStates.clear();
    playerStates.clear();
    lastCarryTime = 0;
    nextScanTime = 0;
}}

function stepPlatformCarry(): void {{
    const now = Instance.GetGameTime();
    if (now >= nextScanTime) {{
        scanMoverEntities();
        nextScanTime = now + 1.0;
    }}

    const tickDt = now - lastCarryTime;
    const isNewTick = lastCarryTime <= 0 || tickDt > 0.0001;
    const stepDt = isNewTick && lastCarryTime > 0 && tickDt < 0.25 ? tickDt : 1 / 64;
    if (isNewTick) {{
        lastCarryTime = now;
    }}

    // 1. Snapshot all tracked platforms' per-pass displacement (supports pre+post think)
    let anyMoved = false;
    for (const [ent, st] of platformStates) {{
        if (!ent.IsValid()) {{
            platformStates.delete(ent);
            continue;
        }}
        const curO = ent.GetAbsOrigin();
        const curA = ent.GetAbsAngles();
        st.curOrigin = curO;
        st.curAngles = curA;
        const dx = curO.x - st.prevOrigin.x;
        const dy = curO.y - st.prevOrigin.y;
        const dz = curO.z - st.prevOrigin.z;
        const distSq = dx * dx + dy * dy + dz * dz;
        const angChanged =
            Math.abs(curA.pitch - st.prevAngles.pitch) > 0.0001 ||
            Math.abs(curA.yaw - st.prevAngles.yaw) > 0.0001 ||
            Math.abs(curA.roll - st.prevAngles.roll) > 0.0001;
        st.angChanged = angChanged;
        st.movedThisPass = distSq > 1e-8 || angChanged;
        if (st.movedThisPass) {{
            anyMoved = true;
            const pDt = Math.max(1 / 128, Math.min(0.25, now - st.lastMoveTime));
            st.teleported = distSq > 16384; // >128u in 1 tick = teleport/reset
            st.vel = st.teleported
                ? {{ x: 0, y: 0, z: 0 }}
                : {{ x: dx / pDt, y: dy / pDt, z: dz / pDt }};
            st.lastMoveTime = now;
        }} else if (now - st.lastMoveTime > 0.05) {{
            st.vel = {{ x: 0, y: 0, z: 0 }};
            st.teleported = false;
        }}
    }}

    if (!anyMoved && !isNewTick) {{
        return;
    }}

    // 2. Carry every alive, walking player standing on a moving platform
    const activePawns = new Set<Entity>();
    for (const ctrl of Instance.GetAllPlayerControllers()) {{
        const pawn = ctrl.GetPlayerPawn();
        if (!pawn || !pawn.IsValid()) continue;
        activePawns.add(pawn);

        let pState = playerStates.get(pawn);
        if (!pState) {{
            pState = {{
                lastPos: pawn.GetAbsOrigin(),
                lastVel: pawn.GetAbsVelocity(),
                hasLast: false,
                wasDescending: false,
                jumpGraceUntil: 0,
            }};
            playerStates.set(pawn, pState);
        }}

        const moveType = pawn.GetMoveType();
        if (
            !pawn.IsAlive() ||
            pawn.IsNoclipping() ||
            moveType === CSMoveType.NOCLIP ||
            moveType === CSMoveType.LADDER ||
            moveType === CSMoveType.OBSERVER
        ) {{
            pState.lastCarrier = undefined;
            pState.hasLast = false;
            pState.wasDescending = false;
            continue;
        }}

        if (pawn.WasInputJustPressed(CSInputs.JUMP)) {{
            pState.jumpGraceUntil = Math.max(pState.jumpGraceUntil, now + 0.18);
        }}

        let curPos = pawn.GetAbsOrigin();
        let curVel = pawn.GetAbsVelocity();
        const notJumping = now >= pState.jumpGraceUntil && curVel.z <= 160;

        let carrier = resolveCarrierEntity(pawn);
        if (!carrier && notJumping) {{
            const maxDrop = pState.lastCarrier ? 28 : 8;
            carrier = findPlatformUnderFeet(pawn, curPos, maxDrop);
        }}

        let carriedDescendingNow = false;
        if (carrier) {{
            const hadOwn = platformStates.has(carrier);
            let plat = trackPlatformEntity(carrier);
            if (!hadOwn) {{
                const ancestor = findMoverAncestor(carrier);
                if (ancestor && ancestor !== carrier) {{
                    const ancState = platformStates.get(ancestor);
                    if (ancState) plat = ancState;
                }}
            }}

            if (plat.movedThisPass && !plat.teleported) {{
                const refPos = pState.hasLast ? pState.lastPos : curPos;
                const carryDelta = computeRigidDelta(refPos, plat);
                const moveMagSq =
                    carryDelta.x * carryDelta.x +
                    carryDelta.y * carryDelta.y +
                    carryDelta.z * carryDelta.z;

                if (moveMagSq > 1e-8) {{
                    const dpX = pState.hasLast ? curPos.x - pState.lastPos.x : 0;
                    const dpY = pState.hasLast ? curPos.y - pState.lastPos.y : 0;
                    const dpZ = pState.hasLast ? curPos.z - pState.lastPos.z : 0;
                    const selfX = pState.hasLast
                        ? 0.5 * (pState.lastVel.x + curVel.x) * stepDt
                        : 0;
                    const selfY = pState.hasLast
                        ? 0.5 * (pState.lastVel.y + curVel.y) * stepDt
                        : 0;
                    const selfZ = pState.hasLast
                        ? 0.5 * (pState.lastVel.z + curVel.z) * stepDt
                        : 0;

                    let missX = 0;
                    let missY = 0;
                    const lenXY = Math.hypot(carryDelta.x, carryDelta.y);
                    if (lenXY > 0.0001) {{
                        const ux = carryDelta.x / lenXY;
                        const uy = carryDelta.y / lenXY;
                        const engXY = (dpX - selfX) * ux + (dpY - selfY) * uy;
                        const alreadyXY = pState.hasLast
                            ? Math.max(0, Math.min(lenXY, engXY))
                            : 0;
                        const remXY = lenXY - alreadyXY;
                        missX = ux * remXY;
                        missY = uy * remXY;
                    }}

                    let missZ = 0;
                    const descending = carryDelta.z < -0.0001 && notJumping;
                    if (carryDelta.z > 0.0001) {{
                        const engZ = dpZ - selfZ;
                        const alreadyZ = pState.hasLast
                            ? Math.max(0, Math.min(carryDelta.z, engZ))
                            : 0;
                        missZ = carryDelta.z - alreadyZ;
                    }} else if (descending) {{
                        const alreadyDrop = pState.hasLast ? Math.min(0, dpZ) : 0;
                        missZ = Math.min(0, carryDelta.z - alreadyDrop);
                    }}

                    let nextPos = curPos;
                    let rescuedFromSolid = false;
                    if (
                        Math.abs(missX) > 0.0001 ||
                        Math.abs(missY) > 0.0001 ||
                        Math.abs(missZ) > 0.0001
                    ) {{
                        const target: Vec3 = {{
                            x: curPos.x + missX,
                            y: curPos.y + missY,
                            z: curPos.z + missZ,
                        }};
                        const tr = Instance.TracePlayer({{
                            start: curPos,
                            end: target,
                            player: pawn,
                        }});
                        if (!tr.startedInSolid) {{
                            nextPos = tr.end;
                        }} else {{
                            // Moving wall/step/roof overlapped player before carry ran: rescue.
                            const rescueOffsets: ReadonlyArray<Vec3> = [
                                {{ x: 0, y: 0, z: 0 }},
                                {{ x: 0, y: 0, z: 1 }},
                                {{ x: 0, y: 0, z: 2 }},
                                {{ x: 0, y: 0, z: 4 }},
                                {{ x: 0, y: 0, z: 8 }},
                                {{ x: 0, y: 0, z: 16 }},
                                {{ x: 0, y: 0, z: -missZ }},
                                {{ x: 0, y: 0, z: -missZ + 4 }},
                            ];
                            for (const off of rescueOffsets) {{
                                const cand: Vec3 = {{
                                    x: target.x + off.x,
                                    y: target.y + off.y,
                                    z: target.z + off.z,
                                }};
                                const chk = Instance.TracePlayer({{ start: cand, player: pawn }});
                                if (!chk.startedInSolid && !chk.didHit) {{
                                    nextPos = cand;
                                    rescuedFromSolid = true;
                                    break;
                                }}
                            }}
                        }}
                    }}

                    let nextVel: Vec3 | undefined = undefined;
                    if (rescuedFromSolid && pState.hasLast && notJumping) {{
                        // Damp sudden Rubikon depenetration kick while preserving walk speed.
                        const dv = Math.hypot(
                            curVel.x - pState.lastVel.x,
                            curVel.y - pState.lastVel.y,
                            curVel.z - pState.lastVel.z,
                        );
                        if (dv > 80) {{
                            nextVel = {{
                                x: pState.lastVel.x,
                                y: pState.lastVel.y,
                                z: Math.min(curVel.z, 0),
                            }};
                        }}
                    }}

                    if (descending) {{
                        const snapDist = Math.max(10, Math.abs(carryDelta.z) + 10);
                        const down = Instance.TracePlayer({{
                            start: nextPos,
                            end: {{ x: nextPos.x, y: nextPos.y, z: nextPos.z - snapDist }},
                            player: pawn,
                        }});
                        if (
                            down.didHit &&
                            !down.startedInSolid &&
                            sameCarrierFamily(down.hitEntity, carrier)
                        ) {{
                            nextPos = down.end;
                            carriedDescendingNow = true;
                            // Match descending deck speed so next-tick gravity keeps feet flush.
                            const targetVz = Math.max(-350, Math.min(0, plat.vel.z));
                            const baseV = nextVel ?? curVel;
                            if (Math.abs(baseV.z - targetVz) > 4) {{
                                nextVel = {{ x: baseV.x, y: baseV.y, z: targetVz }};
                            }}
                        }}
                    }}

                    const movedSq =
                        (nextPos.x - curPos.x) * (nextPos.x - curPos.x) +
                        (nextPos.y - curPos.y) * (nextPos.y - curPos.y) +
                        (nextPos.z - curPos.z) * (nextPos.z - curPos.z);
                    if (movedSq > 1e-8 || nextVel !== undefined) {{
                        movePawn(pawn, nextPos, nextVel);
                        curPos = nextPos;
                        if (nextVel) curVel = nextVel;
                        if (platformDebug && now >= nextDebugLogTime) {{
                            const dxStr = carryDelta.x.toFixed(2);
                            const dyStr = carryDelta.y.toFixed(2);
                            const dzStr = carryDelta.z.toFixed(2);
                            const gnd = pawn.GetGroundEntity()?.GetEntityName() ?? "air";
                            Console.Log(
                                `[cs2port carry] ${{carrier.GetClassName()}}` +
                                `(${{carrier.GetEntityName()}}) gnd=${{gnd}} ` +
                                `solid=${{rescuedFromSolid}} ` +
                                `d=(${{dxStr}},${{dyStr}},${{dzStr}}) ` +
                                `vz=${{curVel.z.toFixed(1)}}`,
                            );
                            nextDebugLogTime = now + 0.4;
                        }}
                    }}
                }}
            }} else if (pState.wasDescending && curVel.z < -5 && notJumping) {{
                // Platform just stopped descending: clear residual matching fall velocity.
                const zeroZ: Vec3 = {{ x: curVel.x, y: curVel.y, z: 0 }};
                movePawn(pawn, undefined, zeroZ);
                curVel = zeroZ;
            }}
        }}

        pState.lastCarrier = carrier;
        pState.lastPos = curPos;
        pState.lastVel = curVel;
        pState.hasLast = true;
        pState.wasDescending = carriedDescendingNow;
    }}

    for (const p of playerStates.keys()) {{
        if (!activePawns.has(p)) {{
            playerStates.delete(p);
        }}
    }}

    // 3. Advance snapshots only for platforms that moved in this pass
    for (const st of platformStates.values()) {{
        if (st.movedThisPass) {{
            st.prevOrigin = st.curOrigin;
            st.prevAngles = st.curAngles;
            st.movedThisPass = false;
            st.teleported = false;
        }}
    }}
}}

if (ENABLE_PLATFORM_CARRY) {{
    const armPlatformCarry = (): void => {{
        resetPlatformCarryState();
        scanMoverEntities();
        Instance.SetNextThink(Instance.GetGameTime());
    }};

    Instance.SetThink(() => {{
        Instance.SetNextThink(Instance.GetGameTime());
        stepPlatformCarry();
        Instance.QueueAfterThinks(stepPlatformCarry);
    }});

    Instance.OnActivate(() => {{
        armPlatformCarry();
        Console.Log(`[cs2port] Moving-platform carrier active (${{platformStates.size}} movers)`);
    }});

    Instance.OnRoundStart(() => {{
        armPlatformCarry();
    }});

    Instance.OnBeginRoundRestart(() => {{
        resetPlatformCarryState();
    }});

    Instance.OnScriptReload({{
        after: () => {{
            armPlatformCarry();
        }},
    }});

    Instance.OnPlayerJump(({{ player }}) => {{
        const st = playerStates.get(player);
        if (!st) return;
        st.jumpGraceUntil = Instance.GetGameTime() + 0.15;
        const carrier = st.lastCarrier;
        if (!carrier || !carrier.IsValid()) return;
        const plat =
            platformStates.get(carrier) ??
            (() => {{
                const anc = findMoverAncestor(carrier);
                return anc ? platformStates.get(anc) : undefined;
            }})();
        if (!plat || plat.teleported) return;
        const addX = plat.vel.x;
        const addY = plat.vel.y;
        if (Math.abs(addX) <= 1 && Math.abs(addY) <= 1) return;
        Instance.QueueAfterThinks(() => {{
            if (!player.IsValid() || !player.IsAlive() || player.IsNoclipping()) return;
            const v = player.GetAbsVelocity();
            movePawn(player, undefined, {{ x: v.x + addX, y: v.y + addY, z: v.z }});
        }});
    }});

    Console.RegisterCheatCommand("cs2port_platform_debug", (args) => {{
        const low = args.trim().toLowerCase();
        platformDebug = low === "1" || low === "true" || (low === "" && !platformDebug);
        Console.Log(
            `[cs2port] platformDebug=${{platformDebug}} (tracked=${{platformStates.size}})`,
        );
    }});

    Instance.SetNextThink(Instance.GetGameTime());
}}
"""


def _strip_ts_types_fallback(ts_source: str) -> str:
    """Deterministic JS fallback if `tsc` is absent on a Tier 1 offline machine."""
    # Emit clean ES2022 JS by removing TS-only interface/type annotations from our own template.
    out = re.sub(r"interface \w+ \{[^}]*\}\n\n", "", ts_source, flags=re.DOTALL)
    out = out.replace("    Entity,\n", "")
    out = out.replace(": Record<string, HudTextEntry>", "")
    out = out.replace(": ReadonlyArray<SetTextItem>", "")
    out = out.replace(": ReadonlyArray<SayActionItem>", "")
    out = out.replace(": ReadonlyArray<{ inputKey: string; weapons: string[] }>", "")
    out = out.replace(": ReadonlyArray<string>", "")
    out = out.replace(": ReadonlyArray<Vec3>", "")
    out = out.replace("new Set<string>(", "new Set(")
    out = out.replace("new Set<Entity>()", "new Set()")
    out = out.replace("new Map<Entity, PlatformTrackState>()", "new Map()")
    out = out.replace("new Map<Entity, PlayerCarryState>()", "new Map()")
    out = out.replace("): CustomHudLayout | undefined {", ") {")
    out = out.replace("(playerSlot?: number): void {", "(playerSlot) {")
    out = out.replace("(entry: HudTextEntry, activator?: Entity): void {", "(entry, activator) {")
    out = out.replace("(a: Ang3): [Vec3, Vec3, Vec3] {", "(a) {")
    out = out.replace("(point: Vec3, plat: PlatformTrackState): Vec3 {", "(point, plat) {")
    out = out.replace("(ent: Entity | undefined): Entity | undefined {", "(ent) {")
    out = out.replace("(ent: Entity | undefined): boolean {", "(ent) {")
    out = out.replace("(a: Entity | undefined, b: Entity | undefined): boolean {", "(a, b) {")
    out = out.replace("(pawn: CSPlayerPawn): Entity | undefined {", "(pawn) {")
    out = out.replace(
        "(pawn: CSPlayerPawn, pos: Vec3, maxDrop: number): Entity | undefined {",
        "(pawn, pos, maxDrop) {",
    )
    out = out.replace(
        "(pawn: CSPlayerPawn, position?: Vec3, velocity?: Vec3): void {",
        "(pawn, position, velocity) {",
    )
    out = out.replace("(ent: Entity): PlatformTrackState {", "(ent) {")
    out = out.replace("(): void {", "() {")
    out = out.replace("(): void => {", "() => {")
    out = out.replace("const fwd: Vec3 = {", "const fwd = {")
    out = out.replace("const left: Vec3 = {", "const left = {")
    out = out.replace("const up: Vec3 = {", "const up = {")
    out = out.replace("const target: Vec3 = {", "const target = {")
    out = out.replace("const cand: Vec3 = {", "const cand = {")
    out = out.replace("const zeroZ: Vec3 = {", "const zeroZ = {")
    out = out.replace("const payload: { position?: Vec3; velocity?: Vec3 } = {};", "const payload = {};")
    out = out.replace("let cur: Entity | undefined = ", "let cur = ")
    out = out.replace("let slot: number | undefined = undefined;", "let slot = undefined;")
    out = out.replace("let nextVel: Vec3 | undefined = undefined;", "let nextVel = undefined;")
    out = out.replace(" as CSPlayerPawn", "")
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
        if cls in _MOVING_PLATFORM_TRIGGER_CLASSES:
            summary.moving_platform_count += 1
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

    if (
        not summary.game_texts
        and not summary.equip_actions
        and not summary.say_actions
        and summary.moving_platform_count == 0
    ):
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
