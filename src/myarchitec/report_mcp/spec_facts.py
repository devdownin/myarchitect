"""Ce que les spécifications disent du projet au-delà de ses points d'entrée : versions, entités, supervision, livraison.

Mêmes lectures que le DAA et le DEX : deux documents du même dépôt ne donnent pas deux réponses.
"""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path, PurePosixPath
import re
from typing import Any

from myarchitec.common.dockerfiles import is_dockerfile
from myarchitec.common.french import CI_FR, ECOSYSTEM_FR, count
from myarchitec.common.workspace import IsolatedWorkspace, infer_project_name, resolve_source
from myarchitec.dat.system_graph import system_graph
from myarchitec.repo_mcp.data_model import extract_data_model
from myarchitec.repo_mcp.db_access import is_test_path
from myarchitec.repo_mcp.inventory import collect_repository_inventory
from myarchitec.repo_mcp.metrics import extract_metrics
from myarchitec.repo_mcp.block_links import extract_block_links, named_root
from myarchitec.repo_mcp.support_table import collect_support_table, support_name, support_rows
from myarchitec.repo_mcp.topology import NOT_DEPLOYED_ROLES
from myarchitec.repo_mcp.purpose import read_purpose

MAX_ENTITIES = 60
MAX_REFS = 3


def deployed(apps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Applications qu'on livre ; à défaut (un dépôt de bibliothèques), tout sauf les tests."""
    return [a for a in apps if a.get("role") not in NOT_DEPLOYED_ROLES] or [a for a in apps if a.get("role") != "test"] or apps


def collect_spec_facts(source_path: str | Path, ref: str | None = None, apps: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    inventory = collect_repository_inventory(source_path, ref=ref, include_git_hotspots=False)
    source = resolve_source(source_path, ref=ref)
    with IsolatedWorkspace(source) as root:
        name = infer_project_name(source, fallback=root.name)
        links = extract_block_links(root, named_root(root, apps or [], name))
        graph = system_graph(root, name)
        purpose = read_purpose(root)
    return {
        "links": links,
        "graph": graph,
        "purpose": purpose,
        "support": collect_support_table(source_path, ref=ref),
        "entities": extract_data_model(source_path, ref=ref)["entities"],
        "metrics": extract_metrics(source_path, ref=ref),
        "inventory": {k: inventory.get(k) or [] for k in ("ci_cd", "deployment", "datastores", "brokers", "dependencies")},
    }


def infra_evidence(facts: dict[str, Any], kind: str) -> dict[str, str]:
    """Base ou messagerie → fichier de l'application qui la cite, plutôt que le manifeste de la racine."""
    out: dict[str, str] = {}
    for item in (facts.get("inventory") or {}).get(kind) or []:
        files = [f for f in item.get("evidence_files") or [] if not is_test_path(f) and not f.startswith(".")]
        # Un manifeste commun à tout le dépôt déclare une version ; un projet ou sa configuration s'en sert.
        files.sort(key=lambda f: ("/" not in f, f.endswith(".json") and "appsettings" not in f.lower()))
        if files:
            out[str(item["name"])] = f"`{files[0]}:1`"
    return out


# Bibliothèque de référence d'un cadriciel nommé par la topologie : c'est elle qui porte sa version.
_FRAMEWORK_PACKAGE = {"Entity Framework Core": r"^Microsoft\.EntityFrameworkCore(?:\.|$)", "OpenTelemetry": r"^OpenTelemetry(?:\.|$)|opentelemetry-api",
                      "Hibernate / JPA": r"hibernate-core|spring-boot-starter-data-jpa"}
_ARTIFACT_KEYS = ("artifact_id", "name", "package", "id")


def _framework_version(deps: list[dict[str, Any]], framework: str) -> tuple[str, str] | None:
    pattern = re.compile(_FRAMEWORK_PACKAGE.get(framework) or r"(?:^|[./:_-])" + re.escape(framework.split()[0]) + r"(?:$|[./:_-])", re.IGNORECASE)
    for dep in deps:
        name = next((str(dep[k]) for k in _ARTIFACT_KEYS if dep.get(k)), "")
        version = str(dep.get("version") or "")
        if pattern.search(name) and re.match(r"\d", version):
            return version, name
    return None


def tech_stack(facts: dict[str, Any], apps: list[dict[str, Any]]) -> list[dict[str, str]]:
    """Les versions du tableau de support du DAA, puis les cadriciels qu'il ne suit pas."""
    table = facts.get("support") or []
    rows = [{"component": cells[0].strip("*"), "version": cells[1], "evidence": cells[5],
             "role": f"Socle, fin de support : {cells[3]}" if re.match(r"\d", cells[3]) else "Socle"}
            for cells in support_rows(table)]
    known = " ".join(support_name(r) for r in table).lower()
    dotnet = next((r for r in rows if r["component"].startswith(".NET")), None)
    users: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for app in deployed(apps):
        for fw in app.get("frameworks") or []:
            users[fw].append(app)
    for fw, mine in sorted(users.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        if fw.lower() in known:
            continue
        found = _framework_version((facts.get("inventory") or {}).get("dependencies") or [], fw)
        version = f"{found[0]} (`{found[1]}`)" if found else f"celle de .NET ({dotnet['version']})" if fw == "ASP.NET Core" and dotnet else "non précisée"
        names = [str(a["name"]) for a in mine]
        manifest = next((a["entry_manifest"] for a in mine if a.get("entry_manifest")), None)
        rows.append({"component": fw, "version": version, "evidence": f"`{manifest}:1`" if manifest else f"`{mine[0].get('path') or '.'}`",
                     "role": "Cadriciel" + (" de " + ", ".join(names[:5]) + (f" et {count(len(names) - 5, 'autre')}" if len(names) > 5 else "")
                                            if len(deployed(apps)) > 1 else "")})
    return rows


def data_models(facts: dict[str, Any]) -> list[dict[str, str]]:
    """Une ligne par entité persistée : sa table, sa clé, ses attributs et ses liens."""
    rows = []
    for e in (facts.get("entities") or [])[:MAX_ENTITIES]:
        keys = [a["name"] for a in e["attributes"] if a["pk"]]
        others = [a["name"] for a in e["attributes"] if not a["pk"]]
        links = list(dict.fromkeys(f"{r['target_name']} ({r['cardinality']})" for r in e["relations"] if r["owning"]))
        detail = [f"clé {', '.join(keys)}" if keys else "clé héritée" if e["extends"] else "clé non lue"]
        if others:
            detail.append("attributs " + ", ".join(others[:8]) + (f" et {count(len(others) - 8, 'autre')}" if len(others) > 8 else ""))
        rows.append({
            "store": f"Table `{e['schema'] + '.' if e['schema'] else ''}{e['table']}`" if e.get("table") else "Table non résolue",
            "name": e["name"], "role": " ; ".join(detail), "retention": "Liens : " + ", ".join(links) if links else "Aucun lien porté",
            "evidence": f"`{e['path']}:{e['line']}`"})
    return rows


def _where(refs: dict[str, list[str]], total: int) -> str:
    """« dans les 9 applications (`Extensions.cs:118`) » : une preuve partagée n'est écrite qu'une fois."""
    apps = list(dict.fromkeys(a for names in refs.values() for a in names))
    scope = "" if total < 2 else f" dans les {total} applications" if len(apps) == total else " dans " + ", ".join(apps[:6]) + (
        f" et {count(len(apps) - 6, 'autre')}" if len(apps) > 6 else "")
    shown = list(refs)[:MAX_REFS]
    return scope + " (" + ", ".join(f"`{r}`" for r in shown) + ")"


def observability(facts: dict[str, Any]) -> str | None:
    metrics = facts.get("metrics") or {}
    apps = metrics.get("applications") or []
    if not apps:
        return None
    parts, missing = [], []
    summary = metrics.get("summary") or {}
    sets = sorted({n for a in apps for n in a.get("set_names") or []})
    if sets or summary.get("custom"):
        parts.append("métriques : " + " et ".join([*([f"{count(summary['custom'], 'métrique spécifique', 'métriques spécifiques')}"] if summary.get("custom") else []),
                                                   *([f"ensembles de librairie {', '.join(sets[:6])}"] if sets else [])]))
    else:
        missing.append("métrique")
    for key, label, absent in (("health", "contrôle de santé", "contrôle de santé"), ("traces", "traces réparties", "trace répartie"),
                               ("logs", "journaux structurés", "journal structuré")):
        refs: dict[str, list[str]] = defaultdict(list)
        for a in apps:
            if ev := (a.get("observability") or {}).get(key):
                refs[ev].append(a["name"])
        if refs:
            parts.append(label + _where(refs, len(apps)))
        else:
            served = next((e for a in apps if key == "health" and (e := (a.get("observability") or {}).get("health_development"))), None)
            missing.append(f"{absent} hors du mode développement (`{served}`)" if served else absent)
    text = " ; ".join(parts)
    text = text[:1].upper() + text[1:] + "." if text else ""
    return (text + (" Non trouvé dans le code : " + ", ".join(missing) + "." if missing else "")).strip()


def delivery(facts: dict[str, Any], apps: list[dict[str, Any]]) -> dict[str, str]:
    inv = facts.get("inventory") or {}
    pipelines: dict[str, list[str]] = defaultdict(list)
    for p in inv.get("ci_cd") or []:
        pipelines[CI_FR.get(p["kind"], p["kind"].replace("_", " "))].append(p["path"])
    cicd = [f"{name} : " + ", ".join(f"`{f}`" for f in files[:6]) + (f" et {count(len(files) - 6, 'autre')}" if len(files) > 6 else "")
            for name, files in pipelines.items()]
    images = [d["path"] for d in inv.get("deployment") or [] if is_dockerfile(PurePosixPath(d["path"]).name) and not is_test_path(d["path"])]
    if images:
        cicd.append(f"{count(len(images), 'image de conteneur', 'images de conteneur')} : " + ", ".join(f"`{f}`" for f in images[:4]))
    else:
        cicd.append("aucun Dockerfile")
    if not pipelines:
        cicd.insert(0, "aucune chaîne d'intégration trouvée dans le dépôt")
    text = " ; ".join(cicd)
    tests = [str(a["name"]) for a in apps if a.get("role") == "test"]
    with_tests = [str(a["name"]) for a in apps if a.get("role") != "test" and a.get("has_tests")]
    if tests:
        covered = f"Présents : {count(len(tests), 'projet de tests', 'projets de tests')} ({', '.join(tests[:8])}{'…' if len(tests) > 8 else ''})."
    elif with_tests:
        covered = "Présents" + (f" dans {', '.join(with_tests[:8])}{'…' if len(with_tests) > 8 else ''}" if len(apps) > 1 else "") + "."
    else:
        covered = "Aucun test trouvé dans le dépôt."
    ecosystems = list(dict.fromkeys(ECOSYSTEM_FR.get(str(a["ecosystem"]), str(a["ecosystem"])) for a in apps if a.get("ecosystem") not in (None, "", "generic")))
    return {"build": ", ".join(ecosystems) or "Aucun outil de construction reconnu.", "tests": covered, "cicd": text[:1].upper() + text[1:] + "."}
