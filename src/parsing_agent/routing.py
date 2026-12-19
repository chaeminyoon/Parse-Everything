"""PDF routing policy with optional human approval evidence."""

from __future__ import annotations

from dataclasses import dataclass

from parsing_agent.filetype import is_pdf_source
from parsing_agent.pdf_context import get_pdf_context


@dataclass(frozen=True)
class Route:
    profile: str
    preferred: str
    reason: str
    features: dict


def route_document(source, base, config):
    if not is_pdf_source(source) or not source.path.is_file():
        return Route(source.path.suffix.lower(), base, "format", {})
    try:
        context = get_pdf_context(source.path)
        pages = context.page_profiles
    except Exception:  # noqa: BLE001 - profile failure must preserve configured fallback
        return Route("unknown", base, "profile_unavailable", {})
    n = max(1, len(pages))
    features = {
        "pages": len(pages),
        "multi": sum(p.is_multicolumn for p in pages) / n,
        "ruled": sum(p.has_ruled_drawings for p in pages) / n,
        "raster": sum(p.image_area_ratio for p in pages) / n,
        "chars": sum(p.text_length for p in pages) / n,
    }
    profile = (
        "scan"
        if features["raster"] >= 0.6 and features["chars"] < 150
        else "form"
        if n <= 4 and features["ruled"] >= 0.75 and features["chars"] >= 1000
        else "columns"
        if features["multi"] >= 0.5
        else "tables"
        if features["ruled"] >= 0.3
        else "prose"
    )
    if not config.dynamic_routing or base != "fast-pdf":
        return Route(profile, base, "configured", features)
    if (
        profile == "scan"
        and source.ocr_metadata.get("applied")
        and source.extracted_text
    ):
        return Route(profile, "source-text", "ocr_layer", features)
    allowed = [p for p in config.parser_names if p in ("fast-pdf", "layout-first-pdf")]
    preferred = base
    reason = "native"
    if profile == "form" and "layout-first-pdf" in allowed:
        preferred = "layout-first-pdf"
        reason = "short_ruled_compare"
    if config.contact_policy.get("router") is not None and len(set(allowed)) == 2:
        from parsing_agent.contact_structure import predict, route_features

        vector = route_features(context, features)
        if vector is not None:
            gain = predict(config.contact_policy["router"], vector)
            if abs(gain) >= 0.02:
                preferred = "fast-pdf" if gain > 0 else "layout-first-pdf"
                reason = "contact_gold"
    evidence = config.routing_evidence.get(profile, {})
    eligible = {
        p: (a + 1) / (a + b + 2)
        for p in allowed
        if p in evidence
        for a, b in [evidence[p]]
        if a + b >= 5
    }
    if len(eligible) >= 2 and max(eligible.values()) - min(eligible.values()) >= 0.15:
        preferred = max(eligible, key=eligible.get)
        reason = "review_posterior"
    learned = nearest_preference(features, config.routing_examples.get(profile, []))
    if learned in allowed:
        preferred, reason = learned, "paired_neighbors"
    return Route(profile, preferred, reason, features)


def train_policy(records):
    """Count the latest human verdict once per document and actual parser."""
    latest = {}
    for digest, profile, parser, decision in records:
        if digest and decision in ("approve", "reject"):
            latest[digest, profile, parser] = decision
    counts = {}
    for (_, profile, parser), decision in latest.items():
        pair = counts.setdefault(profile, {}).setdefault(parser, [0, 0])
        pair[int(decision == "reject")] += 1
    return counts


def nearest_preference(features, reviews):
    """Vote among the nine closest distinct paired, decisive human reviews."""
    neighbors = []
    for vector, winner in reviews:
        distance = sum(
            (features[k] - vector[k]) ** 2 for k in ("multi", "ruled", "raster")
        )
        for k in ("pages", "chars"):
            distance += (
                (features[k] - vector[k]) / max(features[k], vector[k], 1)
            ) ** 2
        neighbors.append((distance, winner))
    if len(neighbors) < 20:
        return None
    nearest = sorted(neighbors, key=lambda x: x[0])[:9]
    if nearest[-1][0] > 0.5:
        return None
    for parser in ("fast-pdf", "layout-first-pdf"):
        if sum(winner == parser for _, winner in nearest) >= 7:
            return parser
    return None


def paired_examples(rows):
    latest = {}
    for digest, profile, parser, vote, vector in rows:
        if parser in ("fast-pdf", "layout-first-pdf"):
            latest.setdefault((digest, profile), {})[parser] = (vote, vector)
    examples = {}
    for (_, profile), pair in latest.items():
        if len(pair) != 2 or {vote for vote, _ in pair.values()} != {
            "approve",
            "reject",
        }:
            continue
        if pair["fast-pdf"][1] != pair["layout-first-pdf"][1]:
            continue
        for parser, (vote, vector) in pair.items():
            if vote == "approve":
                examples.setdefault(profile, []).append((vector, parser))
    return examples
