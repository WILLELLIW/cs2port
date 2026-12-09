"""Base Pass protocol and deterministic IR pipeline runner."""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path

from cs2port.ir.models import MapProjectIR


class MapPass(ABC):
    """Stateless transform or audit pass consuming and returning a MapProjectIR."""

    name: str = "unnamed_pass"

    @abstractmethod
    def run(self, ir: MapProjectIR) -> MapProjectIR:
        """Execute pass logic and return updated IR."""


class PipelineRunner:
    """Execute ordered passes with optional per-stage JSON snapshots."""

    def __init__(self, passes: list[MapPass]) -> None:
        self.passes = passes

    def run(
        self,
        ir: MapProjectIR,
        *,
        snapshot_dir: Path | None = None,
    ) -> MapProjectIR:
        current = ir
        if snapshot_dir is not None:
            snapshot_dir.mkdir(parents=True, exist_ok=True)
            current.save_json(snapshot_dir / "00_ingested_ir.json")

        for idx, pass_obj in enumerate(self.passes, start=1):
            current = pass_obj.run(current)
            if snapshot_dir is not None:
                safe_name = pass_obj.name.replace(" ", "_").lower()
                current.save_json(snapshot_dir / f"{idx:02d}_{safe_name}.json")
        return current
