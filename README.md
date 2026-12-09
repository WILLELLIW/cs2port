<div align="center">

# cs2port

**Automated Source 1 (CS:GO / CS:S) → Counter-Strike 2 Map Porting Pipeline & Diagnostic Engine**

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB.svg)](https://www.python.org/)
[![Platform: Windows](https://img.shields.io/badge/CS2%20Tools-Windows%20x64-0078D6.svg)](#requirements)
[![PRs Welcome](https://img.shields.io/badge/PRs-welcome-brightgreen.svg)](CONTRIBUTING.md)

**English** | [简体中文](README.zh-CN.md)

</div>

---

**cs2port** converts legacy Source 1 (`.bsp` / `.vmf`) maps into playable Counter-Strike 2 Workshop addons (`.vmap` / `.vpk`).

Instead of running an opaque all-or-nothing script, `cs2port` executes a deterministic, inspectable pipeline: it unpacks embedded assets, maps native CS2 equivalents, generates PBR materials, migrates 3D skyboxes, patches lighting/probes/entities, bridges Zombie Escape HUDs and Squirrel VScripts to TypeScript `cs_script`, compiles through Valve's CS2 Workshop Tools, and produces a standalone HTML diagnostic report for anything that still needs manual polish in Hammer 2.

---

## Features

### Geometry, Visibility & Native 3D Skybox
- **Automatic BSP Decompile & VMF Cleanup**: Decompiles `.bsp` via portable BSPSource (auto-fetched on demand), repairs malformed floats / out-of-range `rendermode` values, strips deprecated entities, and runs `source1import.exe` using a virtual `gameinfo.txt` (no CS:GO Legacy installation required to get started).
- **Native CS2 3D Skybox Migration**: Detects isolated Source 1 `sky_camera` chambers (with safety guards against touching spawns or triggers), translates brushes, UV offsets, and displacement terrain (`disp_pos`) to `(0, 0, 0)`, creates and precompiles a standalone `<map>_3dskybox.vmap` (`mapUsageType = "skybox"`, `sky_camera` `editorOnly = 0`), and injects Valve's `skybox_reference` into the main map.
- **Visibility Culling (`-vis`)**: Enabled by default in `fast` and `full` compile presets (`world_visibility.vvis_c`) so `toolsskybox` walls properly occlude background rooms; pass `--no-vis` for rapid lighting/material iteration.

### Materials, Models & PBR Enhancement
- **Native CS2 Asset Matching & Tier-3 Legacy Extraction**: Indexes your local CS2 VPKs, applies curated YAML rules, and optionally pulls missing legacy props/textures (including recursive `.phy` breakable gibs and reference `.vmt` UV metadata) from mounted CS:GO Legacy, CS:S, or HL2 VPKs.
- **Source 2 Shaders**: Generates deterministic `.vmat` files for standard PBR (`csgo_complex`), dual-layer displacement blends (`WorldVertexTransition` → `csgo_environment_blend`), additive glows (`F_BLEND_MODE 4`), and high-contrast water normals (`csgo_water_fancy`).
- **Modular PBR Synthesis**: Multi-core `.vtf → .png` decoding with three backends:
  - `heuristic` (default): fast Sobel normal & roughness estimation.
  - `onnx`: lightweight built-in multi-scale ONNX Runtime filter graph, or any custom `--onnx-model`.
  - `deepbump`: on-demand downloader (`cs2port pbr-model download deepbump`) for the open-source `HugoTini/DeepBump` 256×256 tiled normal/curvature model with SHA-256 verification and automatic OpenGL `+Y` → Source 2 DirectX `-Y` normal conversion.

### Lighting, Atmosphere & VRAD3 Quality
- **Atmosphere & Weather Preservation (`--atmosphere`)**: Automatically classifies dark/rainy, overcast, and daylight maps (`auto` / `dark_rain` / `overcast` / `daylight`)—selecting matching skyboxes (such as `sky_rain_night_01.vmat`), fixing `source1import`'s quartic `env_gradient_fog` falloff (`4.0 → 1.15`), locking master `post_processing_volume` auto-exposure on night maps, and converting Source 1 `func_precipitation` volumes into native CS2 `particles/rain_fx/` emitters (`rain_sheet.vpcf`, `rain_volume.vpcf`, `snow_drift.vpcf`).
- **Auto `toolslightmapres` Volumes**: Automatically encloses playable areas (excluding extracted 3D skybox cavities) with valid `toolslightmapres.vmat` meshes so VRAD3 concentrates lightmap resolution indoors instead of wasting texels on distant geometry.
- **Room-Anchored LPVs + Outdoor Safety Net**: Splits playable space into compact `48u` room-anchored indoor light probe volumes (`indoor_outdoor_level = 1`) paired with one low-priority voxelized outdoor fallback volume (`indoor_outdoor_level = -2`, `108u`)—preventing outdoor skybox bleed inside dark rooms while keeping weapons and props properly lit on rooftops.
- **Indoor Light Calibration**: Compensates Source 1 point/spot light falloff under Source 2's physical lighting model.

### Gameplay, Audio & Scripts
- **Audio & SoundEvents**: Extracts custom/legacy `.wav` and `.mp3` tracks, generates `soundevents_addon.vsndevts`, and rewrites `ambient_generic` + `PlaySound`/`Volume 0` I/O into native `point_soundevent` chains.
- **Zombie Escape HUD & VScript Bridge**: Converts `game_text`, `env_hudhint`, and `game_player_equip` into Panorama `custom_hud_layout` + TypeScript `cs_script`, and transpiles Squirrel `.nut` scripts to TypeScript verified against Valve's `point_script.d.ts` via local `tsc`.
- **Crash & Mode-Specific Fixes**: Auto-anchors parentless `env_beam`/`env_laser` entities (fixing CS2 `server.dll` `0xC00000FD` stack overflow crashes), remaps missing legacy particles to verified CS2 `.vpcf` assets, repairs `prop_dynamic` idle animations, and applies Surf/KZ teleport, ramp smoothing (`60°`), and movement configs (`cs2port_surf.cfg`).

### Diagnostics, Launcher & Desktop GUI
- **Offline Map Inspection (`inspect`)**: Generates structured `map_ir.json` and a self-contained `report.html` detailing asset coverage, entity I/O issues, lighting warnings, and Surf ramp audits.
- **Direct CS2 Addon Launcher (`launch`)**: Starts CS2 directly with `-tools -addon <name> -insecure` and loads your ported map, bypassing stale Steam launch options.
- **Desktop GUI (`gui`) & Portable Build**: Includes a zero-dependency `tkinter/ttk` GUI and a Windows PyInstaller build script.

---

## Requirements

| Tier | Requirements | What You Can Run |
| :--- | :--- | :--- |
| **Offline / Inspect** | Python 3.10+ (Windows, Linux, or macOS) | `doctor`, `inspect`, `vscript`, `benchmark` |
| **Full Port & Compile** | Windows 10/11 (x64) + **CS2** + **Counter-Strike 2 Workshop Tools** | Full `port`, `.vmat`/`.vmdl`/`.vmap`/`.vpk` compilation, `launch`, `gui` |
| **Legacy Asset Extraction *(Optional)*** | Local CS:GO Legacy / CS:S / HL2 VPKs | Automatic extraction of missing legacy models, gibs, and textures not packed into the `.bsp` |

> **Need CS:S / HL2 legacy assets?** On Windows, you can mount your own local VPKs with `--s1-vpk-dir`, or run `pwsh scripts/fetch_css_hl2_vpk.ps1` to download the public SteamCMD CS:S / HL2 dedicated server packages into `work/css_hl2/` (auto-detected by `cs2port`).

---

## Installation

### From Source (Python 3.10+)

```powershell
git clone https://github.com/WILLELLIW/cs2port.git
cd cs2port

# Core CLI & GUI
pip install -e .

# Optional: ONNX Runtime backend (required for --pbr-mode onnx / deepbump)
pip install -e ".[onnx]"

# Optional: development tools & Windows standalone packaging
pip install -e ".[dev,packaging]"
```

### Build a Standalone Windows Portable Bundle

```powershell
pwsh scripts/build_windows.ps1 -PythonExe python -Clean
.\dist\cs2port\cs2port.exe --help
.\dist\cs2port\cs2port.exe gui
```

---

## Quick Start

### 1. Check your environment

```powershell
cs2port doctor
```

Verifies Steam, CS2, CS2 Workshop Tools (`source1import.exe`, `resourcecompiler.exe`, `dmxconvert.exe`), and any detected legacy VPKs.

### 2. Inspect a map before porting

```powershell
cs2port inspect path/to/map.bsp --out work/map_inspect
```

Opens nothing in CS2; produces `work/map_inspect/map_ir.json` and `work/map_inspect/report.html` showing asset resolution rates, broken I/O links, VScript files, and lighting/Surf findings.

### 3. One-command port and compile

Try the built-in original MIT/CC0 showcase map first, or point `cs2port` at any `.bsp` / `.vmf`:

```powershell
# Port & compile the included original showcase map (fast preset: Vis + 2048px GPU bake)
cs2port port examples/ze_cs2port_showcase/ze_cs2port_showcase.vmf `
  --addon cs2port_showcase --compile-map --compile-preset fast

# Port a community .bsp with pretrained DeepBump PBR synthesis
cs2port pbr-model download deepbump
cs2port port path/to/map.bsp `
  --addon my_cs2_addon --pbr-mode deepbump --compile-map --compile-preset fast

# Fast lighting/material iteration on very large maps (skip heavy -vis; optional --atmosphere dark_rain)
cs2port port path/to/large_ze_map.bsp `
  --addon my_cs2_addon --atmosphere auto --compile-map --compile-preset fast --no-vis
```

Compile presets:
- `preview`: geometry + physics only (`-world -phys`, fastest test build, skips `-vis` & lightmaps).
- `fast`: geometry + physics + Vis + 2048px GPU lightmaps (`-world -phys -vis -bakelighting`).
- `full`: release quality with Vis + 4096px GPU lightmaps.

### 4. Launch directly into CS2

```powershell
# List all locally installed CS2 addons
cs2port launch

# Launch CS2 directly into your ported addon & map (press V in-game for noclip in tour mode)
cs2port launch cs2port_showcase
```

### 5. Or use the Desktop GUI

```powershell
cs2port gui
```

---

## Command Reference

| Command | Purpose |
| :--- | :--- |
| `cs2port doctor` | Detect Steam, CS2 Workshop Tools, and mounted Source 1 VPKs |
| `cs2port inspect <map>` | Analyze a `.bsp`/`.vmf` and generate `map_ir.json` + `report.html` |
| `cs2port assets <map>` | Unpack custom textures/materials and compile `.vmat` assets standalone |
| `cs2port vscript <map>` | Transpile embedded Squirrel `.nut` scripts to TypeScript `cs_script` and run `tsc` |
| `cs2port port <map>` | End-to-end 6-stage migration into a CS2 addon (`.vmap` + optional `.vpk` compile) |
| `cs2port launch [addon]` | List local addons or launch CS2 directly into `<addon>` |
| `cs2port pbr-model <list\|download>` | List or download verified pretrained ONNX PBR models (e.g., `deepbump`) |
| `cs2port benchmark <paths...>` | Run multi-map regression analysis and generate JSON/HTML summaries |
| `cs2port gui` | Launch the desktop GUI wrapper (alias: `cs2port-gui`) |

Run `cs2port <command> --help` for full flag documentation.

---

## Included Showcase Map

`examples/ze_cs2port_showcase/` ships a 100% original MIT/CC0 map (`ze_cs2port_showcase.vmf`) containing brush geometry, a true 58° surf wedge and teleport pad, trigger chains, `env_beam`, `func_water`, a synthesized `.wav` audio track, and a `.nut` boss timer script. It serves as a clean, legally safe end-to-end test map for trying out `cs2port` or verifying changes.

---

## Known Limitations

1. **Local CS2 Workshop Tools required for compiling**: Final `.vmap` import and `.vpk` compilation depend on Valve's `source1import.exe` and `resourcecompiler.exe` (Windows 64-bit only). Without them, `cs2port` still runs offline inspection (`inspect`) and VScript static transpilation (`vscript`).
2. **External legacy game assets**: Maps referencing CS:S, HL2, or third-party mod assets that were not packed into the `.bsp` require mounting valid local VPKs (`--s1-vpk-dir` or `scripts/fetch_css_hl2_vpk.ps1`); otherwise `cs2port` applies safe native fallbacks.
3. **Manual polish for complex maps**: Intricate ZE boss mechanics, dynamic Squirrel VScripts, Surf/KZ ramp seams, and competitive Vis/grenade clips should still be playtested and fine-tuned in Hammer 2. On massive ZE maps, a full `-vis` build can take 10–15 minutes—use `--no-vis` during rapid iteration.
4. **Optional third-party ONNX weights**: Pretrained weights downloaded via `cs2port pbr-model download` are stored locally under `work/cache/models/`, are never redistributed with this repository, and remain subject to their upstream licenses (e.g., `DeepBump` is GPL-3.0).

---

## Documentation, Contributing & License

- **Architecture & verified CS2 internals**: [docs/architecture.md](docs/architecture.md)
- **Contributing & copyright guidelines**: [CONTRIBUTING.md](CONTRIBUTING.md)
- **License**: [MIT License](LICENSE)

> **Respect Map Authors**: Never commit or redistribute third-party `.bsp`/`.vpk` maps or Valve game assets in pull requests or public distributions without explicit permission from the original map creators.
