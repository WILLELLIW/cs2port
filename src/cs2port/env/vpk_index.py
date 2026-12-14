"""Fast local CS2 VPK asset indexer backed by srctools.vpk."""

from __future__ import annotations

import json
import re
from pathlib import Path

from pydantic import BaseModel, Field
from srctools.filesys import VPKFileSystem
from srctools.vpk import VPK

_DEFAULT_CACHE_NAME = "cs2_vpk_index.json"
_KNOWN_BROKEN_CS2_VMATS: frozenset[str] = frozenset(
    {
        # Valve left empty stub .vmat_c shells (0 shaders / missing flowmap) for legacy S1 dev waters
        "materials/dev/dev_water2.vmat",
        "materials/dev/dev_water2_cheap.vmat",
        "materials/dev/dev_water4.vmat",
        "materials/dev/dev_water5.vmat",
        "materials/dev/dev_waterbeneath2.vmat",
    }
)


class Cs2AssetIndex(BaseModel):
    """Indexed native CS2 asset paths extracted from pak01_dir.vpk."""

    cs2_root: str
    vpk_mtimes: dict[str, float] = Field(default_factory=dict)
    materials: list[str] = Field(default_factory=list)
    models: list[str] = Field(default_factory=list)
    sounds: list[str] = Field(default_factory=list)
    particles: list[str] = Field(default_factory=list)

    # Runtime lookup tables (excluded from JSON serialization)
    _mat_set: set[str] | None = None
    _mdl_set: set[str] | None = None
    _part_set: set[str] | None = None
    _mat_by_stem: dict[str, list[str]] | None = None
    _mdl_by_stem: dict[str, list[str]] | None = None
    _part_by_stem: dict[str, list[str]] | None = None
    _vpk_systems: list[VPKFileSystem] | None = None
    _vmat_health_cache: dict[str, bool] | None = None
    _vmdl_health_cache: dict[str, bool] | None = None
    _vmdl_propdata_cache: dict[str, bool] | None = None

    def _ensure_lookups(self) -> None:
        if self._mat_set is not None:
            return
        self._mat_set = set(self.materials)
        self._mdl_set = set(self.models)
        self._part_set = set(self.particles)
        mat_by_stem: dict[str, list[str]] = {}
        for path in self.materials:
            mat_by_stem.setdefault(Path(path).stem, []).append(path)
        mdl_by_stem: dict[str, list[str]] = {}
        for path in self.models:
            mdl_by_stem.setdefault(Path(path).stem, []).append(path)
        part_by_stem: dict[str, list[str]] = {}
        for path in self.particles:
            part_by_stem.setdefault(Path(path).stem, []).append(path)
        self._mat_by_stem = mat_by_stem
        self._mdl_by_stem = mdl_by_stem
        self._part_by_stem = part_by_stem

    def has_material(self, vmat_path: str) -> bool:
        self._ensure_lookups()
        assert self._mat_set is not None
        return vmat_path.lower() in self._mat_set

    def has_model(self, vmdl_path: str) -> bool:
        self._ensure_lookups()
        assert self._mdl_set is not None
        return vmdl_path.lower() in self._mdl_set

    def has_particle(self, vpcf_path: str) -> bool:
        self._ensure_lookups()
        assert self._part_set is not None
        norm = vpcf_path.replace("\\", "/").strip().lower()
        if not norm.endswith(".vpcf"):
            norm = f"{norm}.vpcf"
        return norm in self._part_set

    def find_particles_by_stem(self, stem: str) -> list[str]:
        self._ensure_lookups()
        assert self._part_by_stem is not None
        return list(self._part_by_stem.get(stem.lower(), []))

    def _ensure_vpk_systems(self) -> list[VPKFileSystem]:
        if self._vpk_systems is not None:
            return self._vpk_systems
        systems: list[VPKFileSystem] = []
        root = Path(self.cs2_root)
        if self.cs2_root and self.cs2_root != "fake" and root.exists():
            for sub in ("csgo", "core"):
                vpk_path = root / "game" / sub / "pak01_dir.vpk"
                if vpk_path.exists():
                    try:
                        systems.append(VPKFileSystem(str(vpk_path)))
                    except Exception:  # noqa: BLE001
                        pass
        self._vpk_systems = systems
        return systems

    def _vpk_has_compiled(self, rel_compiled: str) -> bool:
        return any(rel_compiled in sys for sys in self._ensure_vpk_systems())

    def _vpk_read_compiled(self, rel_compiled: str) -> bytes | None:
        for sys in self._ensure_vpk_systems():
            if rel_compiled in sys:
                try:
                    with sys[rel_compiled].open_bin() as f:
                        return f.read()
                except Exception:  # noqa: BLE001
                    return None
        return None

    def is_material_healthy(self, vmat_path: str) -> bool:
        """Verify a native CS2 .vmat_c in local VPKs has zero missing compiled .vtex_c dependencies.

        Catches Valve orphan/broken CS2 materials (e.g. effects/metaldoor017a.vmat,
        de_anubis/anubis_water_*) so AssetResolvePass can fall through to Tier 3 originals.
        """
        norm = vmat_path.replace("\\", "/").lower()
        if norm in _KNOWN_BROKEN_CS2_VMATS:
            return False
        if self._vmat_health_cache is None:
            self._vmat_health_cache = {}
        if norm in self._vmat_health_cache:
            return self._vmat_health_cache[norm]

        systems = self._ensure_vpk_systems()
        if not systems:
            # Offline/mock index without mounted VPK files: assume indexed paths are healthy
            return True

        raw = self._vpk_read_compiled(norm + "_c")
        if raw is None or b".vfx" not in raw:
            self._vmat_health_cache[norm] = False
            return False

        vtex_refs = {
            m.decode("ascii", "ignore").lower()
            for m in re.findall(rb"materials/[A-Za-z0-9_./-]+\.vtex", raw)
        }
        ok = all(self._vpk_has_compiled(vt + "_c") for vt in vtex_refs)
        self._vmat_health_cache[norm] = ok
        return ok

    def model_has_prop_data(self, vmdl_path: str) -> bool:
        """Check whether a native CS2 `.vmdl_c` defines a `prop_data` block.

        CS2's `prop_physics` deletes any entity whose model lacks `prop_data` at map spawn
        (e.g. `nuke_chair.vmdl`, `fire_extinguisher.vmdl`, `crate_extrasmall.vmdl`).
        """
        norm = vmdl_path.replace("\\", "/").strip().lower()
        if norm.endswith("_c"):
            norm = norm[:-2]
        if self._vmdl_propdata_cache is None:
            self._vmdl_propdata_cache = {}
        if norm in self._vmdl_propdata_cache:
            return self._vmdl_propdata_cache[norm]
        systems = self._ensure_vpk_systems()
        if not systems:
            return True
        raw = self._vpk_read_compiled(norm + "_c")
        if raw is None:
            self._vmdl_propdata_cache[norm] = False
            return False
        has_pd = b"prop_data" in raw
        self._vmdl_propdata_cache[norm] = has_pd
        return has_pd

    def is_model_healthy(self, vmdl_path: str) -> bool:
        """Verify a native CS2 .vmdl_c in local VPKs has all referenced .vmat_c/.vtex_c intact.

        Catches Valve broken CS2 models (e.g. cinderblock01a_static.vmdl, chainlinkgate.vmdl)
        whose materials or textures were removed from CS2 VPKs.
        """
        norm = vmdl_path.replace("\\", "/").lower()
        if self._vmdl_health_cache is None:
            self._vmdl_health_cache = {}
        if norm in self._vmdl_health_cache:
            return self._vmdl_health_cache[norm]

        systems = self._ensure_vpk_systems()
        if not systems:
            return True

        raw = self._vpk_read_compiled(norm + "_c")
        if raw is None:
            self._vmdl_health_cache[norm] = False
            return False

        vmat_refs = {
            m.decode("ascii", "ignore").lower()
            for m in re.findall(rb"materials/[A-Za-z0-9_./-]+\.vmat", raw)
        }
        ok = all(self.is_material_healthy(vm) for vm in vmat_refs)
        self._vmdl_health_cache[norm] = ok
        return ok

    def find_materials_by_stem(self, stem: str) -> list[str]:
        self._ensure_lookups()
        assert self._mat_by_stem is not None
        return self._mat_by_stem.get(stem.lower(), [])

    def find_models_by_stem(self, stem: str) -> list[str]:
        self._ensure_lookups()
        assert self._mdl_by_stem is not None
        return self._mdl_by_stem.get(stem.lower(), [])

    def find_best_material_candidate(self, source_vmt: str) -> tuple[str | None, str]:
        """Find best matching CS2 native .vmat for a Source 1 .vmt path.

        Returns (matched_vmat_path_or_None, match_tier) where match_tier is
        one of 'exact', 'stem', 'none'.
        """
        norm = source_vmt.replace("\\", "/").lower()
        target_vmat = norm[:-4] + ".vmat" if norm.endswith(".vmt") else f"{norm}.vmat"
        if self.has_material(target_vmat) and self.is_material_healthy(target_vmat):
            return target_vmat, "exact"

        stem = Path(target_vmat).stem
        candidates = self.find_materials_by_stem(stem)
        if not candidates:
            # Try stripping trailing Source 1 variant suffixes like _c17 or numeric padding
            clean_stem = re.sub(r"(_c17|_hdr|_cheap)$", "", stem)
            if clean_stem != stem:
                candidates = self.find_materials_by_stem(clean_stem)
        candidates = [c for c in candidates if self.is_material_healthy(c)]
        if not candidates:
            return None, "none"

        # Prefer world material paths over weapon/character/sticker materials
        skip_prefixes = (
            "materials/models/weapons/",
            "materials/models/player/",
            "materials/stickers/",
        )
        world_cands = [
            c
            for c in candidates
            if c.startswith("materials/") and not c.startswith(skip_prefixes)
        ]
        pool = world_cands or candidates
        src_parts = set(Path(norm).parent.parts)

        def _score(cand: str) -> tuple[int, int, str]:
            cand_parts = set(Path(cand).parent.parts)
            overlap = len(src_parts & cand_parts)
            return (-overlap, len(cand), cand)

        best = min(pool, key=_score)
        return best, "stem"

    def find_best_model_candidate(self, source_mdl: str) -> tuple[str | None, str]:
        """Find best matching CS2 native .vmdl for a Source 1 .mdl path."""
        norm = source_mdl.replace("\\", "/").lower()
        target_vmdl = norm[:-4] + ".vmdl" if norm.endswith(".mdl") else f"{norm}.vmdl"
        if self.has_model(target_vmdl) and self.is_model_healthy(target_vmdl):
            return target_vmdl, "exact"

        stem = Path(target_vmdl).stem
        candidates = [c for c in self.find_models_by_stem(stem) if self.is_model_healthy(c)]
        if not candidates:
            return None, "none"

        prop_cands = [c for c in candidates if c.startswith("models/")]
        pool = prop_cands or candidates
        src_parts = set(Path(norm).parent.parts)

        def _score(cand: str) -> tuple[int, int, str]:
            overlap = len(src_parts & set(Path(cand).parent.parts))
            return (-overlap, len(cand), cand)

        best = min(pool, key=_score)
        return best, "stem"

    def save_cache(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.model_dump_json(), encoding="utf-8")

    @classmethod
    def load_cache(cls, path: Path) -> Cs2AssetIndex | None:
        if not path.exists():
            return None
        try:
            return cls.model_validate(json.loads(path.read_text(encoding="utf-8")))
        except Exception:
            return None


def build_or_load_cs2_index(
    cs2_root: Path,
    *,
    cache_dir: Path | None = None,
    force_refresh: bool = False,
) -> Cs2AssetIndex:
    """Scan local CS2 game/csgo and game/core pak01_dir.vpk into a cached asset index."""
    root = Path(cs2_root).resolve()
    vpk_paths = [
        root / "game" / "csgo" / "pak01_dir.vpk",
        root / "game" / "core" / "pak01_dir.vpk",
    ]
    existing_vpks = [p for p in vpk_paths if p.exists()]
    current_mtimes = {str(p): p.stat().st_mtime for p in existing_vpks}

    cache_file = (cache_dir / _DEFAULT_CACHE_NAME) if cache_dir else None
    if cache_file and not force_refresh:
        cached = Cs2AssetIndex.load_cache(cache_file)
        if cached is not None and cached.cs2_root == str(root) and cached.vpk_mtimes == current_mtimes:
            return cached

    materials: set[str] = set()
    models: set[str] = set()
    sounds: set[str] = set()
    particles: set[str] = set()

    for vpk_path in existing_vpks:
        with VPK(vpk_path) as vpk:
            for entry in vpk:
                name = entry.filename.replace("\\", "/").lower()
                if name.endswith(".vmat_c"):
                    materials.add(name[:-2])
                elif name.endswith(".vmdl_c"):
                    models.add(name[:-2])
                elif name.endswith(".vsnd_c"):
                    sounds.add(name[:-2])
                elif name.endswith(".vpcf_c"):
                    particles.add(name[:-2])

    index = Cs2AssetIndex(
        cs2_root=str(root),
        vpk_mtimes=current_mtimes,
        materials=sorted(materials),
        models=sorted(models),
        sounds=sorted(sounds),
        particles=sorted(particles),
    )
    if cache_file:
        index.save_cache(cache_file)
    return index
