"""Cartographie multi-dépôts généralisée (`system_landscape`) : Kafka, HTTP/REST, BDD partagées et Backstage."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
import json
from pathlib import Path
import re
from typing import Any

import yaml

from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.exclusions import iter_audit_files
from myarchitec.common.redaction import contains_unredacted_secret, redact_text
from myarchitec.common.workspace import prepare_output_dir

from .data_model import TOOL_TABLES, expected_tables, extract_data_model
from .db_access import is_test_path
from .kafka_landscape import discover_repositories, extract_kafka_landscape, unique_label
from .service_links import _declared_names
from .topology import discover_project_topology

_HTTP_CALL_RE = re.compile(
    r"""(?:@FeignClient\s*\([^)]*(?:name|value)\s*=\s*["']([^"']+)["']|"""
    r"""https?://([a-zA-Z0-9][a-zA-Z0-9._-]+)(?::\d+)?(?:/[^\s"'`)]*)?)""",
    re.I,
)
_DB_URL_RE = re.compile(
    r"""(?:jdbc:(?:postgresql|mysql|mariadb|oracle:thin:@|sqlserver)://[^/\s"'`]+/([a-zA-Z0-9_.-]+)|"""
    r"""(?:postgres(?:ql)?|mysql|mongodb(?:\+srv)?)://[^/\s"'`]+/([a-zA-Z0-9_.-]+)|"""
    r"""Database=([a-zA-Z0-9_.-]+))""",
    re.I,
)
_SAFE_MMD_RE = re.compile(r"[^A-Za-z0-9_]+")
_SKIP_HOSTS = frozenset({"localhost", "127.0.0.1", "0.0.0.0", "example.com", "schema.org", "w3.org", "github.com"})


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


def _scan_http_and_db_signals(repo_root: Path, extra_excludes: Sequence[str]) -> tuple[set[str], set[str]]:
    http_targets: set[str] = set()
    db_schemas: set[str] = set()
    base = repo_root.resolve()
    for path in iter_audit_files(repo_root, extra_excludes=extra_excludes):
        if path.suffix.lower() not in (".java", ".cs", ".py", ".ts", ".tsx", ".js", ".yml", ".yaml", ".properties", ".json", ".config"):
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for m in _HTTP_CALL_RE.finditer(text):
            target = (m.group(1) or m.group(2) or "").strip().lower()
            if not target or target in _SKIP_HOSTS or target.startswith("maven."):
                continue
            # Garder le nom court du service (avant le premier point si DNS interne)
            short = target.split(".")[0]
            if short and short not in _SKIP_HOSTS:
                http_targets.add(short)
        if is_test_path(path.relative_to(base).as_posix()):
            continue  # une base de test ne se partage pas entre applications
        for m in _DB_URL_RE.finditer(text):
            db_name = (m.group(1) or m.group(2) or m.group(3) or "").strip().lower()
            if db_name:
                db_schemas.add(db_name)
    return http_targets, db_schemas


def _spring_names(repo_root: Path, extra_excludes: Sequence[str]) -> set[str]:
    names: set[str] = set()
    for path in iter_audit_files(repo_root, extra_excludes=extra_excludes):
        if path.name.lower().startswith(("application", "bootstrap")) and path.suffix.lower() in (".yml", ".yaml", ".properties"):
            if not is_test_path(path.relative_to(repo_root.resolve()).as_posix()):
                names.update(_declared_names(path.read_text(encoding="utf-8", errors="replace"), path.suffix.lower()))
    return names


_DEFAULT_SCHEMA_RE = re.compile(
    r"(?:default[_-]schema|currentSchema|flyway\.(?:schemas|default-?schema))[\"']?\s*[:=]\s*[\"']?([A-Za-z_][\w$]*)", re.I)


def _default_schema(repo_root: Path, extra_excludes: Sequence[str]) -> str | None:
    """Schéma par défaut écrit dans la configuration, s'il n'y en a qu'un."""
    base, found = repo_root.resolve(), set()
    for path in iter_audit_files(repo_root, extra_excludes=extra_excludes):
        if path.suffix.lower() in (".properties", ".yml", ".yaml", ".json", ".config") and not is_test_path(path.relative_to(base).as_posix()):
            found |= {m.group(1).casefold() for m in _DEFAULT_SCHEMA_RE.finditer(path.read_text(encoding="utf-8", errors="replace"))}
    return found.pop() if len(found) == 1 else None


def _app_tables(repo_root: Path, extra_excludes: Sequence[str]) -> dict[str, Any]:
    """Tables qu'une application lit ou crée : ``{nom replié: {name, schema, entities, created, evidence}}``."""
    model = extract_data_model(repo_root, extra_excludes=extra_excludes)
    tables: dict[str, dict[str, Any]] = {}
    for (_svc, key), t in expected_tables(model["entities"]).items():
        if t["qualification"] != "UNKNOWN":
            item = tables.setdefault(key, {"name": t["name"], "schema": t["schema"], "entities": [], "created": None, "evidence": f"{t['path']}:{t['line']}"})
            item["entities"] += t["entities"]
    for s in model["schemas"]:
        for t in s["tables"] if s["origin"] == "sql" else []:
            key = t["name"].casefold()
            if TOOL_TABLES.match(t["name"]):
                continue
            item = tables.setdefault(key, {"name": t["name"], "schema": t["schema"], "entities": [], "created": None, "evidence": f"{t['path']}:{t['line']}"})
            item["created"] = item["created"] or f"{t['path']}:{t['line']}"
    default = _default_schema(repo_root, extra_excludes) if tables else None
    for item in tables.values():
        item["schema"] = item["schema"] or default
    return tables


def _shared_tables(apps: Sequence[str], tables: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """Tables portées par au moins deux applications ; deux schémas écrits et différents désignent deux tables."""
    out = []
    for key in sorted({k for a in apps for k in tables[a]}):
        holders = [(a, tables[a][key]) for a in sorted(apps) if key in tables[a]]
        schemas = {str(t["schema"]).casefold() for _a, t in holders if t["schema"]}
        groups = [[(a, t) for a, t in holders if not t["schema"] or str(t["schema"]).casefold() == s] for s in sorted(schemas)] if len(schemas) > 1 else [holders]
        for group in groups:
            if len(group) < 2:
                continue
            out.append({"table": group[0][1]["name"], "schema": next((t["schema"] for _a, t in group if t["schema"]), None),
                        "applications": [{"name": a, "entities": t["entities"], "creates": bool(t["created"]), "evidence": t["created"] or t["evidence"]}
                                         for a, t in group]})
    return out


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
    db_to_apps: dict[str, list[str]] = defaultdict(list)

    aliases: dict[str, set[str]] = defaultdict(set)
    unread: dict[str, str] = {}
    for rp in unique_repos:
        cat = _read_catalog_info(rp)
        topo: dict[str, Any] = {}
        http_targets, db_schemas = set(), set()
        try:
            topo = discover_project_topology(rp, extra_excludes=list(extra_excludes))
            http_targets, db_schemas = _scan_http_and_db_signals(rp, extra_excludes)
        except Exception as exc:  # noqa: BLE001 — un dépôt illisible (sans commit, vide…) ne doit pas cacher les autres
            if len(unique_repos) == 1:
                raise
            unread[str(rp)] = exc.message if isinstance(exc, AuditError) else f"{type(exc).__name__}: {exc}"

        app_name = cat["component_id"] or rp.name
        # Deux applications sur PostgreSQL n'ont pas la même base : le moteur est noté à part, seul un nom de base se partage.
        engines = sorted({str(ds).strip() for a in (topo.get("applications") or []) for ds in (a.get("datastores") or []) if str(ds).strip()})
        all_dbs = sorted(db_schemas)
        for db in all_dbs:
            if app_name not in db_to_apps[db]:
                db_to_apps[db].append(app_name)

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
                "datastores": all_dbs,
                "engines": engines,
                "http_targets_raw": sorted(http_targets),
            }
        )
        app_by_repo[unique_label(rp.name, seen_labels)] = app_name
        for alias in _spring_names(rp, extra_excludes):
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

    def _add_edge(src: str, dst: str, kind: str, detail: str = "") -> None:
        if src == dst:
            return
        key = (src, dst, kind, detail)
        if key not in seen_edges:
            seen_edges.add(key)
            edges.append({"source": src, "target": dst, "kind": kind, "detail": detail})

    for app in apps:
        src = app["name"]
        declared_deps = {_norm_name(d) for d in app["backstage_depends_on"]}
        for dep in app["backstage_depends_on"]:
            target = app_by_norm.get(_norm_name(dep), dep)
            _add_edge(src, target, "backstage_depends_on", "catalog-info.yaml")

        for raw_t in app["http_targets_raw"]:
            nt = _norm_name(raw_t)
            if nt in app_by_norm:
                target = app_by_norm[nt]
                _add_edge(src, target, "http", f"HTTP/REST → {raw_t}")
                if app["backstage_depends_on"] and _norm_name(target) not in declared_deps:
                    findings.append(
                        {
                            "code": "SL-UNDECLARED-DEP",
                            "severity": "moyenne",
                            "subject": f"{src} -> {target}",
                            "message": f"Appel HTTP observé de '{src}' vers '{target}' absent de `spec.dependsOn` dans catalog-info.yaml.",
                        }
                    )

    # Arêtes Kafka (producteur -> consommateur via topic)
    for topic in kafka_data.get("topics") or []:
        tname = str(topic.get("name") or "")
        # Cette vue compte une application par dépôt : les services d'un même dépôt sont dans la vue Kafka.
        for p in topic.get("producers") or []:
            for c in topic.get("consumers") or []:
                _add_edge(app_by_repo[p["repository"]], app_by_repo[c["repository"]], "kafka", f"topic:{tname}")

    for kf in kafka_data.get("findings") or []:
        findings.append(dict(kf))
    for repo in kafka_data.get("repositories") or []:
        if repo.get("error"):
            findings.append({"code": "SL-KAFKA-UNREAD", "severity": "moyenne", "subject": repo["name"],
                             "message": f"Flux Kafka non lus pour '{repo['name']}' : {repo['error']}"})

    # Bases de données partagées (`SL-SHARED-DB`)
    shared_datastores: list[dict[str, Any]] = []
    app_tables: dict[str, dict[str, Any]] = {}
    for db, sharing_apps in sorted(db_to_apps.items()):
        if len(sharing_apps) >= 2:
            for app_name in sharing_apps:
                if app_name not in app_tables:
                    app_tables[app_name] = {}
                    for app in (a for a in apps if a["name"] == app_name):
                        app_tables[app_name].update(_app_tables(Path(app["path"]), extra_excludes))
            shared = _shared_tables(sharing_apps, app_tables)
            unread = sorted(a for a in sharing_apps if not app_tables[a])
            shared_datastores.append({"datastore": db, "applications": sorted(sharing_apps), "tables": shared, "applications_without_tables_read": unread})
            for app_name in sharing_apps:
                _add_edge(app_name, f"db:{db}", "shared_db", db)
            message = f"Base/schéma '{db}' partagé directement par {len(sharing_apps)} applications : {', '.join(sorted(sharing_apps))}."
            if shared:
                message += f" {len(shared)} table(s) commune(s) : {', '.join(t['table'] for t in shared[:8])}{'…' if len(shared) > 8 else ''}."
                rivals = [t["table"] for t in shared if sum(a["creates"] for a in t["applications"]) > 1]
                if rivals:
                    message += f" Créée(s) par plusieurs applications : {', '.join(rivals[:5])}{'…' if len(rivals) > 5 else ''}."
            elif not unread:
                message += " Aucune table commune parmi celles lues."
            if unread:
                message += f" Tables non lues pour {', '.join(unread)} : le partage n'y est pas vérifié."
            findings.append(
                {
                    "code": "SL-SHARED-DB",
                    # Sans table commune alors que toutes ont été lues, le couplage passe par le serveur, pas par les données.
                    "severity": "élevée" if shared or unread else "moyenne",
                    "subject": db,
                    "message": message,
                    "tables": [t["table"] for t in shared],
                }
            )

    # 4. Diagramme Mermaid consolidé
    mmd_lines = ["flowchart LR"]
    for app in apps:
        mmd_lines.append(f'    {_mmd_id(app["name"])}["{app["name"]}"]')
    for sd in shared_datastores:
        db_lbl = sd["datastore"]
        mmd_lines.append(f'    {_mmd_id("db_" + db_lbl)}[("{db_lbl}")]')
    for e in edges:
        s_id = _mmd_id(e["source"])
        t_id = _mmd_id("db_" + e["target"].removeprefix("db:")) if e["target"].startswith("db:") else _mmd_id(e["target"])
        lbl = f"{e['kind']}: {e['detail']}" if e["detail"] else e["kind"]
        mmd_lines.append(f'    {s_id} -->|"{lbl[:40]}"| {t_id}')
    mermaid = "\n".join(mmd_lines) + "\n"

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
            {"summary": summary, "applications": apps, "edges": edges, "shared_datastores": shared_datastores, "findings": findings},
            out, fmts))

    if summary_only:
        return {
            "summary_only": True,
            "summary": summary,
            "shared_datastores": shared_datastores,
            "findings": findings,
            "written_files": written,
        }

    return {
        "summary": summary,
        "applications": apps,
        "edges": edges,
        "shared_datastores": shared_datastores,
        "findings": findings,
        "mermaid": mermaid,
        "written_files": written,
    }
