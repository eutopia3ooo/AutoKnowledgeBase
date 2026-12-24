"""Suggest filing paths solely from the local operator's own catalog."""
from __future__ import annotations

from collections import defaultdict
from .rules import main_markers, validate_route, VERSION
from ..terms import query_terms, norm


def suggest(title, first_page, catalog):
    # Every exemplar is a user-planned record. Do not learn from unconfirmed suggestions.
    query = set(query_terms(title + " " + first_page[:1800]))
    scores = defaultdict(float)
    signals = {}
    for row in catalog:
        path = (row["category"], *row.get("topic_path", []))
        terms = set(query_terms(" ".join([*path, row.get("title", "")])))
        matched = query & terms
        if not matched:
            continue
        score = len(matched) / (len(query) * len(terms))**.5
        if norm(path[0]) in norm(title):
            score += .2
        if score > scores[path]:
            scores[path] = score
            signals[path] = sorted(matched, key=lambda t: (-len(t), t))[:8]
    return [dict(category=path[0], topic_path=list(path[1:]), score=round(scores[path], 5),
                 signals=[dict(term=t) for t in signals[path]])
            for path in sorted(scores, key=lambda p: (-scores[p], p))[:5]]


def classify(title, first_page="", *, original_name="", input_path="", metadata=None,
             route=None, media_type=None, source_id=None, catalog=()):
    manual = validate_route(route)
    markers = main_markers(original_name, input_path, metadata, first_page)
    main_only = bool(markers or manual.get("main_only"))
    cat = manual.get("category")
    candidates = suggest(title, first_page, catalog)
    warnings = []
    if markers and manual.get("main_only") is False:
        warnings.append("原件标明仅主库，已保留该限制。")
    if not cat:
        warnings.append("可输入新分类。相似资料只用于提出建议。" if candidates else "请输入自定分类，允许稍后整理。")
    return dict(entry_version=VERSION, title=title, material_type=manual.get("material_type") or media_type,
                status="suggested" if cat else "review", category=cat, candidates=candidates,
                topic_path=manual.get("topic_path", []), secondary_topics=manual.get("secondary_topics", []),
                manual_route=manual, main_only=main_only, main_only_signals=markers, reasons=warnings,
                kb_mode="main_only" if main_only else "full", can_split_points=not main_only, warning=warnings,
                open_taxonomy=True, publication_authorized=False)
