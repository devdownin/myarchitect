"""Cartographie multi-dépôts généralisée (`system_landscape`) : Kafka, HTTP/REST, BDD partagées et Backstage."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
import json
from pathlib import Path
import re
from typing import Any

import yaml

from myarchitec.common.domain_filter import DOMAIN_SYNONYMS_FILENAME, load_domain_synonyms
from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.exclusions import iter_audit_files
from myarchitec.common.redaction import contains_unredacted_secret, redact_text
from myarchitec.common.workspace import prepare_output_dir

from .concept_alignment import align_polyglot_concepts
from .db_access import is_test_path
from .kafka_landscape import discover_repositories, extract_kafka_landscape, unique_label
from .rabbit_links import extract_rabbit_links
from .service_links import _declared_names, links_between
from .shared_data import database_addresses, shared_databases
from .topology import discover_project_topology
from .typed_links import extract_typed_links, without_grpc_addresses

_SAFE_MMD_RE = re.compile(r"[^A-Za-z0-9_]+")


def _mmd_id(raw: str) -> str:
    cleaned = _SAFE_MMD_RE.sub("_", str(raw or "").strip()).strip("_")
    return f"n_{cleaned}" if (not cleaned or cleaned[0].isdigit()) else cleaned


def _norm_name(raw: str) -> str:
    return re.sub(r"[^a-z0-9-]+", "-", str(raw or "").strip().lower()).strip("-")


def _read_catalog_info(repo_root: Path) -> dict[str, Any]:
    info: dict[str, Any] = {
        "component_id": None,
        "system": None,
        "owner": None,
        "depends_on": [],
        "provides_apis": [],
        "consumes_apis": [],
    }
    for cand in sorted(repo_root.rglob("catalog-info.yaml"))[:5]:
        try:
            docs = list(yaml.safe_load_all(cand.read_text(encoding="utf-8", errors="replace")))
        except Exception:
            continue
        for doc in docs:
            if not isinstance(doc, dict) or str(doc.get("kind") or "").lower() != "component":
                continue
            meta = doc.get("metadata") or {}
            spec = doc.get("spec") or {}
            if meta.get("name"):
                info["component_id"] = str(meta["name"])
            if spec.get("system"):
                info["system"] = str(spec["system"])
            if spec.get("owner"):
                info["owner"] = str(spec["owner"])
            for dep in spec.get("dependsOn") or []:
                dep_clean = str(dep).split(":")[-1].split("/")[-1].strip()
                if dep_clean and dep_clean not in info["depends_on"]:
                    info["depends_on"].append(dep_clean)
            for api in spec.get("providesApis") or []:
                if str(api) not in info["provides_apis"]:
                    info["provides_apis"].append(str(api))
            for api in spec.get("consumesApis") or []:
                if str(api) not in info["consumes_apis"]:
                    info["consumes_apis"].append(str(api))
            return info
    return info


def _spring_names(repo_root: Path, extra_excludes: Sequence[str]) -> set[str]:
    names: set[str] = set()
    for path in iter_audit_files(repo_root, extra_excludes=extra_excludes):
        if path.name.lower().startswith(("application", "bootstrap")) and path.suffix.lower() in (".yml", ".yaml", ".properties"):
            if not is_test_path(path.relative_to(repo_root.resolve()).as_posix()):
                names.update(_declared_names(path.read_text(encoding="utf-8", errors="replace"), path.suffix.lower()))
    return names


def extract_system_landscape(
    sources: Sequence[str | Path],
    *,
    output_dir: str | Path | None = None,
    formats: Sequence[str] = ("json", "md", "mmd", "html", "docx"),
    extra_excludes: Sequence[str] = (),
    discover: bool = True,
    summary_only: bool = False,
) -> dict[str, Any]:
    """Construit la cartographie transverse multi-dépôts (Kafka, HTTP/REST, BDD partagées et Backstage)."""
    raw_sources = [str(s) for s in sources if str(s).strip()]
    if not raw_sources:
        raise AuditError(ErrorCode.VALIDATION_FAILED, "Au moins une source est requise pour system_landscape.")

    repo_paths: list[Path] = []
    if discover:
        for src in raw_sources:
            p = Path(src).expanduser().resolve()
            if p.is_dir():
                found = discover_repositories(p)
                if found:
                    repo_paths.extend(Path(f) for f in found)
                else:
                    # Fallback : sous-dossiers directs contenant un manifest ou du code
                    subs = [d for d in sorted(p.iterdir()) if d.is_dir() and not d.name.startswith(".")]
                    repo_paths.extend(subs if subs else [p])
    else:
        repo_paths = [Path(s).expanduser().resolve() for s in raw_sources if Path(s).expanduser().resolve().is_dir()]

    # Déduplication ordonnée
    unique_repos: list[Path] = []
    seen_rp: set[Path] = set()
    for rp in repo_paths:
        if rp not in seen_rp and rp.is_dir():
            seen_rp.add(rp)
            unique_repos.append(rp)

    if not unique_repos:
        raise AuditError(ErrorCode.REPO_INACCESSIBLE, "Aucun dépôt ou dossier analysable trouvé.")

    # 1. Collecte par application
    apps: list[dict[str, Any]] = []
    app_by_norm: dict[str, str] = {}
    app_by_repo: dict[str, str] = {}  # nom du dépôt dans la vue Kafka → application
    seen_labels: set[str] = set()
    folders: dict[str, list[Path]] = defaultdict(list)
    databases: dict[str, dict[str, Any]] = {}

    aliases: dict[str, set[str]] = defaultdict(set)
    unread: dict[str, str] = {}
    for rp in unique_repos:
        cat = _read_catalog_info(rp)
        topo: dict[str, Any] = {}
        bases: dict[str, Any] = {}
        try:
            topo = discover_project_topology(rp, extra_excludes=list(extra_excludes))
            bases = database_addresses(rp, extra_excludes)
        except Exception as exc:  # noqa: BLE001 — un dépôt illisible (sans commit, vide…) ne doit pas cacher les autres
            if len(unique_repos) == 1:
                raise
            unread[str(rp)] = exc.message if isinstance(exc, AuditError) else f"{type(exc).__name__}: {exc}"

        app_name = cat["component_id"] or rp.name
        # Deux applications sur PostgreSQL n'ont pas la même base : le moteur est noté à part, seul un nom de base se partage.
        engines = sorted({str(ds).strip() for a in (topo.get("applications") or []) for ds in (a.get("datastores") or []) if str(ds).strip()})
        folders[app_name].append(rp)
        for db, found in bases.items():
            kept = databases.setdefault(app_name, {}).setdefault(db, {"servers": set(), "evidence": found["evidence"]})
            kept["servers"] |= found["servers"]

        apps.append(
            {
                "name": app_name,
                "repository": rp.name,
                "path": str(rp),
                "system": cat["system"],
                "owner": cat["owner"],
                "backstage_depends_on": cat["depends_on"],
                "provides_apis": cat["provides_apis"],
                "consumes_apis": cat["consumes_apis"],
                "datastores": sorted(bases),
                "engines": engines,
                "http_targets_raw": [],
            }
        )
        app_by_repo[unique_label(rp.name, seen_labels)] = app_name
        for alias in _spring_names(rp, extra_excludes) | {str(a["name"]) for a in topo.get("applications") or [] if a.get("role") not in ("test", "library", "orchestrator")}:
            aliases[_norm_name(alias)].add(app_name)
        app_by_norm[_norm_name(app_name)] = app_name
        app_by_norm[_norm_name(rp.name)] = app_name

    # Le nom du dépôt n'est pas celui du service : `shop-orders` répond souvent à `http://orders-service`.
    for alias, owners in aliases.items():
        if len(owners) == 1:
            app_by_norm.setdefault(alias, next(iter(owners)))

    # 2. Flux Kafka multi-dépôts
    # Un dépôt illisible ne lève rien : son erreur est dans ``repositories``, et reprise dans les constats.
    kafka_data = extract_kafka_landscape([str(p) for p in unique_repos], discover=False, extra_excludes=list(extra_excludes))

    # 3. Arêtes consolidées (Backstage, HTTP, Kafka, BDD partagée)
    edges: list[dict[str, Any]] = []
    seen_edges: set[tuple[str, str, str, str]] = set()
    findings: list[dict[str, Any]] = []

    for app in apps:
        if reason := unread.get(app["path"]):
            findings.append({"code": "SL-REPO-UNREAD", "severity": "moyenne", "subject": app["name"],
                             "message": f"Dépôt '{app['name']}' non lu : {reason}"})

    def _add_edge(src: str, dst: str, kind: str, detail: str = "", evidence: Sequence[str] = ()) -> None:
        if src == dst:
            return
        key = (src, dst, kind, detail)
        if key not in seen_edges:
            seen_edges.add(key)
            edges.append({"source": src, "target": dst, "kind": kind, "detail": detail, "evidence": list(evidence)[:3]})

    # La même lecture que le dossier d'application : les deux vues ne peuvent pas se contredire.
    names: dict[str, set[str]] = {name: {name, *(rp.name for rp in found)} for name, found in folders.items()}
    for alias, owners in aliases.items():
        if len(owners) == 1:
            names[next(iter(owners))].add(alias)
    links, hosts = links_between(folders, names, extra_excludes)
    typed = extract_typed_links(folders, extra_excludes)
    links = without_grpc_addresses(links, typed)
    for app in apps:
        app["http_targets_raw"] = sorted(hosts.get(app["name"], ()))
        src = app["name"]
        declared_deps = {_norm_name(d) for d in app["backstage_depends_on"]}
        for dep in app["backstage_depends_on"]:
            target = app_by_norm.get(_norm_name(dep), dep)
            _add_edge(src, target, "backstage_depends_on", "catalog-info.yaml")

        for link in (x for x in links if x["source"] == src):
            target = link["target"]
            _add_edge(src, target, "http", f"{'jetons' if link['auth'] else 'HTTP/REST'} → {link['host']}", [f"{x['path']}:{x['line']}" for x in link["sites"]])
        for link in (x for x in typed if x["source"] == src):
            _add_edge(src, link["target"], link["kind"], f"{'service' if link['kind'] == 'grpc' else 'type'}:{link['name']}", link["sends"])

        # Ce que l'application appelle, quelle que soit la façon : un appel gRPC non déclaré manque autant qu'un appel HTTP.
        called = {x["target"]: "HTTP" for x in links if x["source"] == src} | {x["target"]: "gRPC" for x in typed if x["source"] == src and x["kind"] == "grpc"}
        for target, nature in called.items():
            if app["backstage_depends_on"] and _norm_name(target) not in declared_deps:
                findings.append(
                    {
                        "code": "SL-UNDECLARED-DEP",
                        "severity": "moyenne",
                        "subject": f"{src} -> {target}",
                        "message": f"Appel {nature} observé de '{src}' vers '{target}' absent de `spec.dependsOn` dans catalog-info.yaml.",
                    }
                )

    # Arêtes Kafka (producteur -> consommateur via topic)
    for topic in kafka_data.get("topics") or []:
        tname = str(topic.get("name") or "")
        # Cette vue compte une application par dépôt : les services d'un même dépôt sont dans la vue Kafka.
        for p in topic.get("producers") or []:
            for c in topic.get("consumers") or []:
                _add_edge(app_by_repo[p["repository"]], app_by_repo[c["repository"]], "kafka", f"topic:{tname}", p.get("sites") or [])

    for x in extract_rabbit_links(folders, extra_excludes):
        _add_edge(x["source"], x["target"], "rabbitmq", f"queue:{x['queue']}", x["sends"])

    for kf in kafka_data.get("findings") or []:
        findings.append(dict(kf))
    for repo in kafka_data.get("repositories") or []:
        if repo.get("error"):
            findings.append({"code": "SL-KAFKA-UNREAD", "severity": "moyenne", "subject": repo["name"],
                             "message": f"Flux Kafka non lus pour '{repo['name']}' : {repo['error']}"})

    # Bases de données partagées (`SL-SHARED-DB`)
    shared_datastores = shared_databases(databases, folders, extra_excludes)
    for d in shared_datastores:
        db, sharing_apps, shared, blind = d["datastore"], d["applications"], d["tables"], d["applications_without_tables_read"]
        for app_name in sharing_apps:
            seen_at = databases[app_name].get(db.partition(" (")[0], {}).get("evidence")
            _add_edge(app_name, f"db:{db}", "shared_db", db, [seen_at] if seen_at else [])
        message = f"Base/schéma '{db}' partagé directement par {len(sharing_apps)} applications : {', '.join(sharing_apps)}."
        if shared:
            message += f" {len(shared)} table(s) commune(s) : {', '.join(t['table'] for t in shared[:8])}{'…' if len(shared) > 8 else ''}."
            rivals = [t["table"] for t in shared if sum(a["creates"] for a in t["applications"]) > 1]
            if rivals:
                message += f" Créée(s) par plusieurs applications : {', '.join(rivals[:5])}{'…' if len(rivals) > 5 else ''}."
        elif not blind:
            message += " Aucune table commune parmi celles lues."
        if blind:
            message += f" Tables non lues pour {', '.join(blind)} : le partage n'y est pas vérifié."
        if unsure := d["applications_without_server"]:
            message += f" Serveur de base non écrit pour {', '.join(unsure)} : vérifier que c'est le même."
        findings.append(
            {
                "code": "SL-SHARED-DB",
                # Sans table commune alors que toutes ont été lues, le couplage passe par le serveur, pas par les données.
                "severity": "élevée" if shared or (blind and not unsure) else "moyenne",
                "subject": db,
                "message": message,
                "tables": [t["table"] for t in shared],
            }
        )

    # 3bis. Alignement polyglotte de concepts métier (ONTO-2 / ONTO-4)
    synonyms: dict[str, str] = {}
    syn_candidates: list[Path] = []
    for raw_src in sources:
        sp = Path(raw_src).expanduser().resolve()
        if sp.is_dir():
            syn_candidates.append(sp / DOMAIN_SYNONYMS_FILENAME)
    for rp in unique_repos:
        syn_candidates.append(rp / DOMAIN_SYNONYMS_FILENAME)
        syn_candidates.append(rp.parent / DOMAIN_SYNONYMS_FILENAME)
    if output_dir is not None:
        syn_candidates.append(Path(output_dir).expanduser().resolve() / DOMAIN_SYNONYMS_FILENAME)
    seen_syn: set[Path] = set()
    for cand in syn_candidates:
        if cand not in seen_syn and cand.is_file():
            seen_syn.add(cand)
            synonyms.update(load_domain_synonyms(cand))

    domain_ontology = align_polyglot_concepts(
        folders,
        edges=edges,
        kafka_data=kafka_data,
        shared_datastores=shared_datastores,
        repo_to_app=app_by_repo,
        extra_excludes=extra_excludes,
        synonyms=synonyms or None,
    )
    for drift in domain_ontology.get("drift_findings") or []:
        findings.append(dict(drift))

    # 4. Diagramme Mermaid consolidé
    from .system_landscape_render import KIND_FR, edge_detail, system_sections

    mmd_lines = ["flowchart LR"]
    for app in apps:
        mmd_lines.append(f'    {_mmd_id(app["name"])}["{app["name"]}"]')
    for sd in shared_datastores:
        db_lbl = sd["datastore"]
        mmd_lines.append(f'    {_mmd_id("db_" + db_lbl)}[("{db_lbl}")]')
    for e in edges:
        s_id = _mmd_id(e["source"])
        t_id = _mmd_id("db_" + e["target"].removeprefix("db:")) if e["target"].startswith("db:") else _mmd_id(e["target"])
        lbl = KIND_FR.get(e["kind"], e["kind"]) + ("" if e["kind"] in ("shared_db", "backstage_depends_on") else f" : {edge_detail(e)}")
        mmd_lines.append(f'    {s_id} -->|"{lbl[:60]}"| {t_id}')
    mermaid = "\n".join(mmd_lines) + "\n"

    onto_sum = domain_ontology.get("summary") or {}
    summary = {
        "repositories_count": len(unique_repos),
        "applications_count": len(apps),
        "edges_count": len(edges),
        "edges_by_kind": {
            k: sum(1 for e in edges if e["kind"] == k)
            for k in sorted({e["kind"] for e in edges})
        },
        "shared_datastores_count": len(shared_datastores),
        "shared_tables_count": sum(len(d["tables"]) for d in shared_datastores),
        "canonical_concepts_count": int(onto_sum.get("canonical_concepts_count") or 0),
        "cross_language_concepts_count": int(onto_sum.get("cross_language_concepts_count") or 0),
        "concept_drifts_count": int(onto_sum.get("concept_drifts_count") or 0),
        "boilerplate_filtered_count": int(onto_sum.get("boilerplate_filtered_count") or 0),
        "findings_count": len(findings),
    }

    written: dict[str, str] = {}
    if output_dir is not None:
        out = prepare_output_dir(Path(output_dir), create_evidence=False, create_work=False)
        fmts = {f.strip().lower() for f in formats}
        if "mmd" in fmts:
            mmd_file = out / "system-landscape.mmd"
            mmd_file.write_text(redact_text(mermaid).text, encoding="utf-8")
            written["mmd"] = str(mmd_file)
        if "md" in fmts:
            md_lines = [
                "# Cartographie transverse multi-dépôts (System Landscape)",
                "",
                f"- **Applications :** {summary['applications_count']} · **Relations :** {summary['edges_count']} · **BDD partagées :** {summary['shared_datastores_count']} · **Constats :** {summary['findings_count']}",
                "",
                "```mermaid",
                mermaid.strip(),
                "```",
            ]
            title, head, rows, _empty = system_sections({"summary": summary, "applications": apps, "edges": edges, "shared_datastores": shared_datastores, "findings": findings})[0]
            if rows:
                md_lines.extend(["", f"## {title}", "", f"| {' | '.join(head)} |", "|" + "---|" * len(head), *(f"| {' | '.join(c.replace('|', '/') for c in row)} |" for row in rows)])
            if findings:
                md_lines.extend(["", "## Constats transverses", ""])
                for fl in findings:
                    # Le message d'un constat Kafka ne nomme pas son topic ou son groupe.
                    subject = f"`{fl['subject']}` : " if fl["code"].startswith("KL-") else ""
                    md_lines.append(f"- **`{fl['code']}`** ({fl['severity']}) — {subject}{fl['message']}")
            shared_rows = [(d["datastore"], t) for d in shared_datastores for t in d["tables"]]
            if shared_rows:
                md_lines.extend(["", "## Tables partagées", "", "| Base | Table | Application | Entités | Crée la table | Preuve |", "|---|---|---|---|---|---|"])
                for db, t in shared_rows:
                    table = f"{t['schema']}.{t['table']}" if t["schema"] else t["table"]
                    for a in t["applications"]:
                        md_lines.append(f"| `{db}` | `{table}` | {a['name']} | {', '.join(a['entities']) or '–'} | {'oui' if a['creates'] else 'non'} | `{a['evidence']}` |")
            concepts = domain_ontology.get("canonical_concepts") or []
            if concepts:
                md_lines.extend(
                    [
                        "",
                        "## Ontologie métier & concepts partagés",
                        "",
                        "| Concept | Applications | Langages | Score | Canaux / Champs communs | Statut |",
                        "|---|---|---|---|---|---|",
                    ]
                )
                for c in concepts:
                    ev_txt = ", ".join(c.get("shared_channels") or c.get("shared_fields", [])[:5]) or "–"
                    md_lines.append(
                        f"| **{c['canonical_name']}** (`{c['concept_id']}`) | {', '.join(c['applications'])} | "
                        f"{', '.join(c['languages'])} | {c['score']} | {ev_txt} | `{c['qualification']}` |"
                    )
            md_txt = "\n".join(md_lines) + "\n"
            if contains_unredacted_secret(md_txt):
                raise AuditError(ErrorCode.SECRET_EXPOSURE_BLOCKED, "Secret détecté dans system-landscape.md.")
            md_file = out / "system-landscape.md"
            md_file.write_text(md_txt, encoding="utf-8")
            written["md"] = str(md_file)
        if "json" in fmts:
            full_json = json.dumps(
                {
                    "summary": summary,
                    "applications": apps,
                    "edges": edges,
                    "shared_datastores": shared_datastores,
                    "domain_ontology": domain_ontology,
                    "findings": findings,
                },
                indent=2,
                ensure_ascii=False,
            ) + "\n"
            if contains_unredacted_secret(full_json):
                raise AuditError(ErrorCode.SECRET_EXPOSURE_BLOCKED, "Secret détecté dans system-landscape.json.")
            j_file = out / "system-landscape.json"
            j_file.write_text(full_json, encoding="utf-8")
            written["json"] = str(j_file)
        from .system_landscape_render import write_system_documents

        written.update(write_system_documents(
            {"summary": summary, "applications": apps, "edges": edges, "shared_datastores": shared_datastores, "domain_ontology": domain_ontology, "findings": findings},
            out, fmts))

    if summary_only:
        return {
            "summary_only": True,
            "summary": summary,
            "shared_datastores": shared_datastores,
            "domain_ontology": {"summary": onto_sum},
            "findings": findings,
            "written_files": written,
        }

    return {
        "summary": summary,
        "applications": apps,
        "edges": edges,
        "shared_datastores": shared_datastores,
        "domain_ontology": domain_ontology,
        "findings": findings,
        "mermaid": mermaid,
        "written_files": written,
    }
