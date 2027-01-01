"""Alignement déterministe de concepts métier entre dépôts polyglottes Java, C# et Python (ONTO-2).

Combine :
1. Filtrage du boilerplate framework (`domain_filter.is_framework_boilerplate`),
2. Normalisation polyglotte des radicaux (`domain_filter.normalize_concept_stem`),
3. Similarité de forme de données via `code_types.Types` (`Member.keys` + types scalaires),
4. Preuves de canaux partagés (topics Kafka, messages bus .NET, tables partagées),
5. Clustering Union-Find avec qualification stricte `INFERRED` et détection de dérives de types (`SL-CONCEPT-DRIFT`).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from myarchitec.common.domain_filter import (
    concept_tokens,
    is_framework_boilerplate,
    normalize_concept_stem,
)
from myarchitec.common.exclusions import iter_audit_files

from .code_types import CODE, Types, _LISTS, _MAPS, _SCALARS, _WRAPPERS, split_generic
from .db_access import is_test_path

_SUFFIX_LANG = {".java": "java", ".cs": "csharp", ".py": "python"}
_GENERIC_FIELDS = frozenset({"id", "createdat", "updatedat", "version", "timestamp"})


@dataclass(frozen=True)
class ConceptCandidate:
    """Type métier extrait d'un dépôt avec sa signature lexicale, structurelle et ses canaux."""

    app: str
    language: str
    name: str
    path: str
    line: int
    evidence: str
    stem: str
    tokens: frozenset[str]
    field_keys: frozenset[str]
    field_types: dict[str, str]
    channels: frozenset[str]


def _scalar_kind(raw_type: str) -> str:
    cleaned = str(raw_type or "").strip().rstrip("?!")
    if not cleaned:
        return "unknown"
    if cleaned.endswith("[]"):
        return "binary" if cleaned in ("byte[]", "Byte[]") else "array"
    name, args = split_generic(cleaned)
    simple = name.rpartition(".")[2]
    if simple in _WRAPPERS and args:
        return _scalar_kind(args[0])
    if simple in _SCALARS:
        return _SCALARS[simple]
    if simple in _LISTS or simple == "List":
        return "array"
    if simple in _MAPS:
        return "map"
    return "object"


def _build_channels_by_type(
    edges: Sequence[Mapping[str, Any]],
    kafka_data: Mapping[str, Any] | None,
    shared_datastores: Sequence[Mapping[str, Any]],
    repo_to_app: Mapping[str, str] | None = None,
) -> dict[tuple[str, str], set[str]]:
    """Associe ``(app, nom_type_lower)`` aux canaux partagés prouvés (topic Kafka, message bus, table partagée)."""
    out: dict[tuple[str, str], set[str]] = defaultdict(set)
    r2a = dict(repo_to_app or {})

    if isinstance(kafka_data, Mapping):
        for topic in kafka_data.get("topics") or []:
            tname = str(topic.get("name") or "").strip()
            if not tname:
                continue
            channel = f"topic:{tname}"
            topic_types = [str(mt).rpartition(".")[2].lower() for mt in (topic.get("message_types") or []) if mt]
            participants: set[str] = set()
            for side in ("producers", "consumers"):
                for item in topic.get(side) or []:
                    if not isinstance(item, Mapping):
                        continue
                    repo = str(item.get("repository") or "")
                    app = r2a.get(repo, repo)
                    if app:
                        participants.add(app)
                    for mt in item.get("message_types") or []:
                        simple = str(mt).rpartition(".")[2].lower()
                        if app and simple:
                            out[(app, simple)].add(channel)
            for app in participants:
                for simple in topic_types:
                    out[(app, simple)].add(channel)

    for ds in shared_datastores:
        db_name = str(ds.get("datastore") or "").strip()
        for tbl in ds.get("tables") or []:
            tname = str(tbl.get("table") or "").strip()
            if not tname:
                continue
            channel = f"table:{db_name}.{tname}" if db_name else f"table:{tname}"
            for app_entry in tbl.get("applications") or []:
                app = str(app_entry.get("name") or "").strip()
                for ent in app_entry.get("entities") or []:
                    simple = str(ent).rpartition(".")[2].lower()
                    if app and simple:
                        out[(app, simple)].add(channel)

    for e in edges:
        if e.get("kind") == "message":
            detail = str(e.get("detail") or "")
            mtype = detail.removeprefix("type:").strip()
            if mtype:
                channel = f"message:{mtype}"
                for endpoint in (str(e.get("source") or ""), str(e.get("target") or "")):
                    if endpoint:
                        out[(endpoint, mtype.lower())].add(channel)

    return out


def extract_repo_concepts(
    app: str,
    folders: Sequence[Path],
    *,
    channels_by_type: Mapping[tuple[str, str], set[str]] | None = None,
    extra_excludes: Sequence[str] = (),
    synonyms: Mapping[str, str] | None = None,
    max_types_per_app: int = 250,
) -> tuple[list[ConceptCandidate], int]:
    """Extrait les concepts métier d'une application via `code_types.Types` en filtrant le boilerplate."""
    file_texts: dict[str, str] = {}
    file_order: list[str] = []

    for folder in folders:
        root = folder.resolve()
        if not root.is_dir():
            continue
        for path in iter_audit_files(root, extra_excludes=extra_excludes):
            if path.suffix.lower() not in CODE:
                continue
            rel = path.relative_to(root).as_posix()
            if is_test_path(rel):
                continue
            key = rel if len(folders) == 1 else f"{root.name}/{rel}"
            if key in file_texts:
                continue
            try:
                file_texts[key] = path.read_text(encoding="utf-8", errors="replace")
                file_order.append(key)
            except OSError:
                continue

    if not file_order:
        return [], 0

    types_index = Types(file_order, lambda p: file_texts.get(p, ""), lambda _p: 0)
    candidates: list[ConceptCandidate] = []
    boilerplate_filtered = 0
    seen_keys: set[tuple[str, str]] = set()

    for rel in file_order:
        suffix = Path(rel).suffix.lower()
        lang = _SUFFIX_LANG.get(suffix, "unknown")
        try:
            decls = types_index.declared(rel)
        except Exception:
            continue
        for d in decls:
            if d.kind != "class" or not d.members:
                continue
            if is_framework_boilerplate(d.name, bases=d.supers, path=d.path):
                boilerplate_filtered += 1
                continue
            dedup_key = (d.name.lower(), d.path)
            if dedup_key in seen_keys:
                continue
            seen_keys.add(dedup_key)

            toks = concept_tokens(d.name, synonyms=synonyms)
            stem = normalize_concept_stem(d.name, synonyms=synonyms)
            if not stem:
                continue

            f_keys: set[str] = set()
            f_types: dict[str, str] = {}
            for m in d.members:
                skind = _scalar_kind(m.type)
                for k in m.keys:
                    f_keys.add(k)
                    if k not in f_types or f_types[k] == "unknown":
                        f_types[k] = skind

            if not f_keys:
                continue

            ch = frozenset((channels_by_type or {}).get((app, d.name.lower()), ()))
            candidates.append(
                ConceptCandidate(
                    app=app,
                    language=lang,
                    name=d.name,
                    path=d.path,
                    line=d.line,
                    evidence=f"{d.path}:{d.line}",
                    stem=stem,
                    tokens=frozenset(toks),
                    field_keys=frozenset(f_keys),
                    field_types=f_types,
                    channels=ch,
                )
            )
            if len(candidates) >= max_types_per_app:
                return candidates, boilerplate_filtered

    return candidates, boilerplate_filtered


def compute_pair_similarity(
    a: ConceptCandidate,
    b: ConceptCandidate,
) -> tuple[float, dict[str, Any]]:
    """Score composite explicable (forme `code_types` 0.40 + lexical 0.35 + canal 0.25) + détection de dérives."""
    # 1. Recouvrement lexical
    if a.stem == b.stem:
        lexical_sim = 1.0
    else:
        union_t = a.tokens | b.tokens
        inter_t = a.tokens & b.tokens
        lexical_sim = (len(inter_t) / len(union_t)) if union_t else 0.0
        if inter_t and (a.tokens < b.tokens or b.tokens < a.tokens):
            lexical_sim = min(1.0, lexical_sim + 0.15)

    # 2. Similarité de forme de données (exige >= 2 champs communs pour éviter les coïncidences sur 'id')
    shared_fields = sorted(a.field_keys & b.field_keys)
    meaningful_shared = [k for k in shared_fields if k not in _GENERIC_FIELDS]
    divergences: list[dict[str, Any]] = []
    if len(shared_fields) < 2 or not meaningful_shared:
        schema_sim = 0.0
    else:
        union_f = a.field_keys | b.field_keys
        jaccard_f = len(shared_fields) / len(union_f)
        compatible = 0
        known_pairs = 0
        for k in shared_fields:
            ta, tb = a.field_types.get(k, "unknown"), b.field_types.get(k, "unknown")
            if ta != "unknown" and tb != "unknown":
                known_pairs += 1
                if ta == tb or {ta, tb} == {"integer", "number"}:
                    compatible += 1
                else:
                    divergences.append(
                        {
                            "field": k,
                            "left": {"app": a.app, "type": ta, "evidence": a.evidence},
                            "right": {"app": b.app, "type": tb, "evidence": b.evidence},
                        }
                    )
        type_factor = (0.75 + 0.25 * (compatible / known_pairs)) if known_pairs else 0.9
        schema_sim = min(1.0, jaccard_f * type_factor)

    # 3. Preuve de canal partagé (Kafka / bus .NET / table partagée)
    shared_channels = sorted(a.channels & b.channels)
    channel_sim = 1.0 if shared_channels else 0.0

    score = 0.40 * schema_sim + 0.35 * lexical_sim + 0.25 * channel_sim

    # Bonus d'évidence directe : même canal prouvé + forme fortement partagée, ou même radical + schéma quasi identique
    if (channel_sim == 1.0 and schema_sim >= 0.45) or (lexical_sim == 1.0 and schema_sim >= 0.75):
        score = max(score, 0.75)

    # Garde-fou anti-faux-positifs : pas de fusion purement lexicale faible sans preuve structurelle ni canal
    if schema_sim == 0.0 and channel_sim == 0.0 and a.stem != b.stem:
        score = min(score, 0.45)

    return round(score, 3), {
        "lexical": round(lexical_sim, 3),
        "schema": round(schema_sim, 3),
        "channel": round(channel_sim, 3),
        "shared_fields": shared_fields,
        "shared_channels": shared_channels,
        "field_divergences": divergences,
    }


class _UnionFind:
    def __init__(self, n: int) -> None:
        self.parent = list(range(n))

    def find(self, x: int) -> int:
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, x: int, y: int) -> None:
        rx, ry = self.find(x), self.find(y)
        if rx != ry:
            if rx < ry:
                self.parent[ry] = rx
            else:
                self.parent[rx] = ry


def align_polyglot_concepts(
    folders: Mapping[str, Sequence[Path]],
    *,
    edges: Sequence[Mapping[str, Any]] = (),
    kafka_data: Mapping[str, Any] | None = None,
    shared_datastores: Sequence[Mapping[str, Any]] = (),
    repo_to_app: Mapping[str, str] | None = None,
    extra_excludes: Sequence[str] = (),
    threshold: float = 0.72,
    review_threshold: float = 0.48,
    synonyms: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Construit l'ontologie métier transverse entre plusieurs applications (Java / C# / Python)."""
    channels_by_type = _build_channels_by_type(edges, kafka_data, shared_datastores, repo_to_app=repo_to_app)

    all_candidates: list[ConceptCandidate] = []
    boilerplate_total = 0
    for app in sorted(folders):
        cands, bp = extract_repo_concepts(
            app,
            folders[app],
            channels_by_type=channels_by_type,
            extra_excludes=extra_excludes,
            synonyms=synonyms,
        )
        all_candidates.extend(cands)
        boilerplate_total += bp

    n = len(all_candidates)
    uf = _UnionFind(n)
    pair_scores: dict[tuple[int, int], tuple[float, dict[str, Any]]] = {}
    ambiguous: list[dict[str, Any]] = []

    for i in range(n):
        ci = all_candidates[i]
        for j in range(i + 1, n):
            cj = all_candidates[j]
            if ci.app == cj.app:
                continue
            # Pré-filtre rapide : aucun token commun, aucun canal commun et moins de 2 champs communs -> skip
            if not (ci.tokens & cj.tokens) and not (ci.channels & cj.channels) and len(ci.field_keys & cj.field_keys) < 2:
                continue
            score, breakdown = compute_pair_similarity(ci, cj)
            if score >= threshold:
                uf.union(i, j)
                pair_scores[(i, j)] = (score, breakdown)
            elif score >= review_threshold:
                ambiguous.append(
                    {
                        "score": score,
                        "left": {"app": ci.app, "language": ci.language, "name": ci.name, "evidence": ci.evidence},
                        "right": {"app": cj.app, "language": cj.language, "name": cj.name, "evidence": cj.evidence},
                        "shared_fields": breakdown["shared_fields"][:12],
                        "shared_channels": breakdown["shared_channels"],
                    }
                )

    clusters: dict[int, list[int]] = defaultdict(list)
    for idx in range(n):
        clusters[uf.find(idx)].append(idx)

    canonical_concepts: list[dict[str, Any]] = []
    drift_findings: list[dict[str, Any]] = []
    concept_seq = 0

    for members_idx in sorted(clusters.values(), key=lambda idxs: (-len({all_candidates[k].app for k in idxs}), all_candidates[idxs[0]].stem)):
        apps_in_cluster = sorted({all_candidates[k].app for k in members_idx})
        if len(apps_in_cluster) < 2:
            continue
        concept_seq += 1
        cid = f"CONCEPT-{concept_seq:03d}"
        cands = [all_candidates[k] for k in members_idx]
        langs = sorted({c.language for c in cands})
        cross_lang = len(langs) > 1

        # Agréger scores, champs communs, canaux et dérives sur les paires retenues du cluster
        cluster_scores: list[float] = []
        shared_fields_set: set[str] = set()
        shared_channels_set: set[str] = set()
        divergences: list[dict[str, Any]] = []
        seen_div: set[tuple[str, str, str]] = set()
        for a_idx in members_idx:
            for b_idx in members_idx:
                if a_idx >= b_idx:
                    continue
                pair = pair_scores.get((a_idx, b_idx))
                if not pair:
                    continue
                sc, bd = pair
                cluster_scores.append(sc)
                shared_fields_set.update(bd["shared_fields"])
                shared_channels_set.update(bd["shared_channels"])
                for dv in bd["field_divergences"]:
                    dkey = (dv["field"], dv["left"]["app"], dv["right"]["app"])
                    if dkey not in seen_div:
                        seen_div.add(dkey)
                        divergences.append(dv)

        avg_score = round(sum(cluster_scores) / len(cluster_scores), 3) if cluster_scores else threshold
        # Nom canonique : titre du stem le plus court / fréquent
        best_stem = min((c.stem for c in cands), key=lambda s: (len(s), s))
        canonical_name = " ".join(w.capitalize() for w in best_stem.split())
        confidence = "high" if (shared_channels_set or avg_score >= 0.85) else "medium"

        concept_entry = {
            "concept_id": cid,
            "canonical_name": canonical_name,
            "canonical_stem": best_stem,
            "qualification": "INFERRED",
            "confidence": confidence,
            "score": avg_score,
            "languages": langs,
            "applications": apps_in_cluster,
            "cross_language": cross_lang,
            "occurrences": [
                {
                    "app": c.app,
                    "language": c.language,
                    "name": c.name,
                    "path": c.path,
                    "line": c.line,
                    "evidence": c.evidence,
                    "fields_count": len(c.field_keys),
                }
                for c in sorted(cands, key=lambda x: (x.app, x.name))
            ],
            "shared_fields": sorted(shared_fields_set),
            "shared_channels": sorted(shared_channels_set),
            "field_divergences": divergences,
        }
        canonical_concepts.append(concept_entry)

        if divergences and (shared_channels_set or cross_lang):
            sample = divergences[0]
            drift_findings.append(
                {
                    "code": "SL-CONCEPT-DRIFT",
                    "severity": "moyenne",
                    "subject": f"{canonical_name} ({', '.join(apps_in_cluster)})",
                    "message": (
                        f"Divergence de type sur le concept partagé '{canonical_name}' ({cid}) : "
                        f"champ `{sample['field']}` typé `{sample['left']['type']}` chez {sample['left']['app']} "
                        f"({sample['left']['evidence']}) vs `{sample['right']['type']}` chez {sample['right']['app']} "
                        f"({sample['right']['evidence']})."
                    ),
                    "concept_id": cid,
                    "divergences": divergences[:10],
                }
            )

    # Induction de relations sémantiques inter-dépôts à partir des canaux prouvés
    semantic_relations: list[dict[str, Any]] = []
    seen_rel: set[tuple[str, str, str, str]] = set()
    for concept in canonical_concepts:
        cid = concept["concept_id"]
        cname = concept["canonical_name"]
        apps_set = set(concept["applications"])
        for ch in concept["shared_channels"]:
            if ch.startswith("topic:"):
                tname = ch.removeprefix("topic:")
                for e in edges:
                    if e.get("kind") == "kafka" and e.get("detail") == f"topic:{tname}":
                        src, dst = str(e["source"]), str(e["target"])
                        if src in apps_set and dst in apps_set:
                            for r_src, r_dst, r_kind in (
                                (src, cid, "publishes_concept"),
                                (dst, cid, "consumes_concept"),
                                (src, dst, "triggers"),
                            ):
                                rkey = (r_src, r_dst, r_kind, ch)
                                if rkey not in seen_rel:
                                    seen_rel.add(rkey)
                                    semantic_relations.append(
                                        {
                                            "source": r_src,
                                            "target": r_dst,
                                            "relation": r_kind,
                                            "concept": cname,
                                            "channel": ch,
                                            "qualification": "INFERRED",
                                            "evidence": list(e.get("evidence") or [])[:3],
                                        }
                                    )
            elif ch.startswith("table:"):
                for occ in concept["occurrences"]:
                    rkey = (occ["app"], cid, "persists_concept", ch)
                    if rkey not in seen_rel:
                        seen_rel.add(rkey)
                        semantic_relations.append(
                            {
                                "source": occ["app"],
                                "target": cid,
                                "relation": "persists_concept",
                                "concept": cname,
                                "channel": ch,
                                "qualification": "INFERRED",
                                "evidence": [occ["evidence"]],
                            }
                        )

    ambiguous.sort(key=lambda x: (-float(x["score"]), x["left"]["app"], x["left"]["name"], x["right"]["app"], x["right"]["name"]))
    top_ambiguous: list[dict[str, Any]] = []
    for idx, item in enumerate(ambiguous[:30], 1):
        top_ambiguous.append({"pair_id": f"AMB-{idx:03d}", **item})
    summary = {
        "candidates_extracted": len(all_candidates),
        "boilerplate_filtered_count": boilerplate_total,
        "canonical_concepts_count": len(canonical_concepts),
        "cross_language_concepts_count": sum(1 for c in canonical_concepts if c["cross_language"]),
        "semantic_relations_count": len(semantic_relations),
        "ambiguous_candidates_count": len(top_ambiguous),
        "concept_drifts_count": len(drift_findings),
    }

    return {
        "summary": summary,
        "canonical_concepts": canonical_concepts,
        "semantic_relations": semantic_relations,
        "ambiguous_candidates": top_ambiguous,
        "drift_findings": drift_findings,
    }


__all__ = [
    "ConceptCandidate",
    "align_polyglot_concepts",
    "compute_pair_similarity",
    "extract_repo_concepts",
]
