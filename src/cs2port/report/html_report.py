"""Single-file offline interactive HTML diagnostic report generator."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

from cs2port.ir.models import MapProjectIR

_TEMPLATE_DIR = Path(__file__).resolve().parent / "templates"


def render_html_report(ir: MapProjectIR, output_path: Path) -> Path:
    """Render a standalone offline HTML diagnostic report from MapProjectIR."""
    env = Environment(
        loader=FileSystemLoader(str(_TEMPLATE_DIR)),
        autoescape=select_autoescape(["html", "xml"]),
    )
    template = env.get_template("report.html.j2")

    summary = ir.diagnostic_summary()
    categories = sorted({d.category for d in ir.diagnostics})

    by_kind_total: Counter[str] = Counter()
    by_kind_embedded: Counter[str] = Counter()
    by_kind_native: Counter[str] = Counter()
    by_kind_unresolved: Counter[str] = Counter()
    for asset in ir.assets.values():
        by_kind_total[asset.kind] += 1
        if asset.origin == "pakfile":
            by_kind_embedded[asset.kind] += 1
        if asset.strategy == "map_to_cs2_native":
            by_kind_native[asset.kind] += 1
        elif asset.strategy == "unresolved":
            by_kind_unresolved[asset.kind] += 1

    asset_stats = [
        {
            "kind": kind,
            "total": total,
            "embedded": by_kind_embedded[kind],
            "native": by_kind_native[kind],
            "unresolved": by_kind_unresolved[kind],
        }
        for kind, total in sorted(by_kind_total.items())
    ]

    top_entities = sorted(
        ir.entities.classname_counts.items(),
        key=lambda item: (-item[1], item[0]),
    )[:20]

    html = template.render(
        ir=ir,
        summary=summary,
        categories=categories,
        asset_stats=asset_stats,
        top_entities=top_entities,
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(html, encoding="utf-8")
    return output_path
