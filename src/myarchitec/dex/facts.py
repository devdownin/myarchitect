"""Faits d'exploitation lus dans le dépôt, chacun avec sa preuve ``fichier:ligne``. Rien n'est exécuté ni contacté."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import date
import json
from pathlib import Path, PurePosixPath
import re
from typing import Any

import yaml

from myarchitec.common.exclusions import iter_audit_files
from myarchitec.common.french import JOB_FR, ROLE_FR
from myarchitec.common.redaction import redact_text
from myarchitec.common.workspace import IsolatedWorkspace, infer_project_name, resolve_source
from myarchitec.repo_mcp.helm_render import chart_releases, is_subchart
from myarchitec.dat.runtime_topology import DEV_PLATFORMS, _dict, _documents, _list, build_runtime_topology
from myarchitec.dat.system_graph import system_graph
from myarchitec.repo_mcp.catalog_info import IdentityResolver
from myarchitec.repo_mcp.db_access import is_test_path, split_declared
from myarchitec.repo_mcp.eol import EOL_CATALOG_DATE, classify
from myarchitec.repo_mcp.inventory import collect_repository_inventory
from myarchitec.repo_mcp.kafka_flow import extract_kafka_flow
from myarchitec.repo_mcp.metrics import extract_metrics
from myarchitec.repo_mcp.purpose import read_purpose
from myarchitec.repo_mcp.architecture_risks import startup_migrations
from myarchitec.repo_mcp.aspire import databases, read_app_host
from myarchitec.repo_mcp.csharp_env import development_only
from myarchitec.repo_mcp.block_links import extract_block_links, named_root
from myarchitec.repo_mcp.spec_surfaces import extract_specification_surfaces
from myarchitec.repo_mcp.support_table import JAVA_PRODUCTS, build_support_table
from myarchitec.repo_mcp.topology import NOT_DEPLOYED_ROLES, discover_project_topology

_SENSITIVE_RE = re.compile(r"passw|pwd|secret|token|api[-_.]?key|private[-_.]?key|credential|connectionstring|database[-_.]?url|(?:^|_)dsn$", re.I)
# Une durée de vie de jeton se publie : le nom parle d'un secret, la valeur n'en est pas un.
_DURATION_RE = re.compile(r"(?:lifetime|expir\w*|validity|ttl|timeout|(?:milli)?seconds?|minutes?|hours?|days?)$", re.I)
_DOTENV_RE = re.compile(r"^\.env(?:\.(?:example|sample|template|dist))?$", re.I)
_MIGRATIONS = ((re.compile(r"(?:^|/)Migrations/[^/]*ModelSnapshot\.cs$"), "Entity Framework Core"),
               (re.compile(r"/db/migration/(?:.*/)?[VR]\w*__.*\.sql$"), "Flyway"),
               (re.compile(r"(?:^|/)(?:db/)?changelog/.*\.(?:xml|ya?ml|sql)$"), "Liquibase"),
               (re.compile(r"(?:^|/)alembic/versions/.*\.py$"), "Alembic"))
_CONFIG_RE = re.compile(r"^(?:application|bootstrap)(?:-[\w.-]+)?\.(?:ya?ml|properties)$", re.I)
_SETTINGS_RE = re.compile(r"^appsettings(?:\.(?!Development)[\w-]+)?\.json$", re.I)
_PLACEHOLDER_RE = re.compile(r"\$\{([A-Z][A-Z0-9_]*)(?::([^${}]*))?\}")
_HEALTH_RE = re.compile(r"\.MapHealthChecks\(\s*\"([^\"]+)\"")
# Un Compose lance un poste ; un AppHost Aspire n'est pas un manifeste : ses charges n'ont ni sonde ni instance à lire ici.
_NOT_MANIFESTS = frozenset({"compose", "aspire", "aspire-local"})
_NON_PROD = frozenset({"dev", "local", "test", "ci", "int", "demo"})
_PROBES = {"startupProbe": "démarrage", "readinessProbe": "disponibilité", "livenessProbe": "vivacité"}


def is_sensitive(name: str) -> bool:
    return bool(_SENSITIVE_RE.search(name)) and not _DURATION_RE.search(name)


def mutable_image(image: str) -> bool:
    """Image dont le contenu peut changer sans que la référence change : ni empreinte, ni version, ou ``latest``."""
    if "@sha256:" in image or image.startswith("construite depuis"):
        return False
    _repo, sep, tag = image.rsplit("/", 1)[-1].partition(":")
    return not sep or tag.lower() == "latest"


def _probe(raw: dict[str, Any]) -> str:
    http, tcp, grpc = _dict(raw.get("httpGet")), _dict(raw.get("tcpSocket")), _dict(raw.get("grpc"))
    what = (f"HTTP {http.get('path') or '/'} sur {http.get('port')}" if http else f"TCP {tcp.get('port')}" if tcp
            else f"gRPC {grpc.get('port')}" if grpc else "commande" if raw.get("exec") else "")
    limits = [f"{label} {raw[key]}{unit}" for key, label, unit in (("periodSeconds", "toutes les", " s"), ("failureThreshold", "échecs admis :", ""))
              if raw.get(key) is not None]
    return ", ".join([what, *limits]) if what else ""


def _detail_key(w: Any) -> str:
    # Un gabarit Helm écrit plusieurs charges à la même ligne, et une par jeu de valeurs.
    return f"{w.evidence}|{w.name}|{w.environment}" if w.platform == "helm" else str(w.evidence)


def _manifest_details(root: Path, deployed: Sequence[Any]) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """Sondes, arrêt gracieux, stratégie et noms de variables des charges déjà repérées par la topologie."""
    wanted = {_detail_key(w) for w in deployed}
    found: list[tuple[str, str, Any]] = []
    if any(w.platform == "helm" for w in deployed):
        charts = {f.parent.relative_to(root).as_posix() for f in iter_audit_files(root) if f.name == "Chart.yaml"}
        for c in sorted(c for c in charts if not is_subchart(c, charts)):
            base = "" if c == "." else f"{c}/"
            for r in chart_releases(root / c):
                found += [(f"{base}{rel}:{line}", f"{base}{rel}:{line}|{_dict(d.get('metadata')).get('name')}|{r.environment}", d) for rel, line, d in r.workloads()]
    details: dict[str, dict[str, Any]] = {}
    params: list[dict[str, Any]] = []
    for rel in sorted({w.evidence.rsplit(":", 1)[0] for w in deployed if w.platform != "helm"}):
        path = root / rel
        if not path.is_file():
            continue
        try:
            docs = list(_documents(path.read_text(encoding="utf-8-sig", errors="replace")))
        except yaml.YAMLError:
            continue
        found += [(f"{rel}:{line}", f"{rel}:{line}", d) for line, _node, doc in docs if isinstance(doc, dict)
                  for d in (_list(doc.get("items")) if doc.get("kind") == "List" else [doc])]
    for ref, key, doc in found:
        if key in wanted:
            spec = _dict(_dict(doc).get("spec"))
            tpl = _dict(_dict(spec.get("jobTemplate")).get("spec")) or spec
            pod = _dict(_dict(tpl.get("template")).get("spec"))
            containers = [_dict(c) for c in _list(pod.get("containers"))]
            if not containers:
                continue
            strategy = _dict(spec.get("strategy") or spec.get("updateStrategy")).get("type")
            details[key] = {"probes": {lbl: text for key, lbl in _PROBES.items() if (text := _probe(_dict(containers[0].get(key))))},
                            "grace": pod.get("terminationGracePeriodSeconds"), "strategy": str(strategy) if strategy else None,
                            "pre_stop": any(_dict(c.get("lifecycle")).get("preStop") for c in containers)}
            for c in containers:
                for e in map(_dict, _list(c.get("env"))):
                    if not e.get("name"):
                        continue
                    src = _dict(e.get("valueFrom"))
                    sec, cfg = _dict(src.get("secretKeyRef")), _dict(src.get("configMapKeyRef"))
                    name = str(e["name"])
                    origin = (f"Secret `{sec.get('name')}`" if sec else f"ConfigMap `{cfg.get('name')}`" if cfg
                              else "champ Kubernetes" if src else "manifeste")
                    params.append({"name": name, "value": None, "origin": origin, "sensitive": bool(sec) or is_sensitive(name), "evidence": ref})
    return details, params


def _shown_default(name: str, value: Any) -> str | None:
    """Valeur par défaut publiable : jamais celle d'un paramètre sensible, ni un texte qui ressemble à un secret."""
    text = str(value if value is not None else "").strip()
    if not text or len(text) > 60 or is_sensitive(name):
        return None
    if _DURATION_RE.search(name) and re.fullmatch(r"\d{1,9}|\d+[smhdj]", text):
        return text
    if redact_text(f"{name}={text}").redaction_count or re.search(r"://[^/]*@", text):
        return None
    return text


def _leaves(node: Any, prefix: str = "") -> Iterable[tuple[str, Any]]:
    if isinstance(node, dict):
        for k, v in node.items():
            yield from _leaves(v, f"{prefix}__{k}" if prefix else str(k))
    elif not isinstance(node, list):
        yield prefix, node


def _parameters(files: Sequence[tuple[str, Path]]) -> tuple[list[dict[str, Any]], list[str]]:
    """Variables ``${NOM:défaut}`` de Spring et clés ``appsettings`` surchargeables par variable (``A__B``)."""
    out: list[dict[str, Any]] = []
    limits: list[str] = []
    for rel, path in files:
        if _CONFIG_RE.match(path.name):
            for n, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                if line.lstrip().startswith("#"):
                    continue
                key = re.split(r"[:=]", line.strip(), maxsplit=1)[0].strip()
                for m in _PLACEHOLDER_RE.finditer(line):
                    secret = is_sensitive(m[1]) or is_sensitive(key)
                    out.append({"name": m[1], "value": None if secret else _shown_default(m[1], m[2]), "origin": f"clé `{key}`",
                                "empty": m[2] is not None and not m[2].strip(),
                                "sensitive": secret, "required": m[2] is None, "evidence": f"{rel}:{n}"})
        elif _DOTENV_RE.match(path.name):
            for n, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                # La valeur d'un `.env` est celle de quelqu'un ; celle d'un modèle est écrite pour être lue.
                if m := re.match(r"\s*(?:export\s+)?([A-Z][A-Z0-9_]*)\s*=(.*)", line):
                    model = path.name.lower() != ".env"
                    text = re.sub(r"(?:^|\s)#.*$", "", m[2]).strip().strip("\"'")
                    out.append({"name": m[1], "value": None, "example": _shown_default(m[1], text) if model else None, "empty": model and not text,
                                "origin": f"fichier `{path.name}`", "sensitive": is_sensitive(m[1]), "evidence": f"{rel}:{n}"})
        elif _SETTINGS_RE.match(path.name):
            text = path.read_text(encoding="utf-8-sig", errors="replace")
            try:
                data = json.loads(re.sub(r"^\s*//.*$", "", text, flags=re.M))
            except ValueError:
                limits.append(f"`{rel}` n'est pas un JSON lisible : ses paramètres ne sont pas repris.")
                continue
            lines = text.splitlines()
            for name, value in _leaves(data):
                if name.startswith(("Logging__", "$schema")):
                    continue
                last = name.rsplit("__", 1)[-1]
                n = next((i for i, line in enumerate(lines, 1) if f'"{last}"' in line), 1)
                secret = is_sensitive(name)
                out.append({"name": name, "value": None if secret else _shown_default(name, value), "origin": "appsettings",
                            "sensitive": secret, "evidence": f"{rel}:{n}"})
    return out, limits


def _merge_parameters(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for r in rows:
        kept = out.setdefault(r["name"], r)
        if kept is not r:
            kept["sensitive"] = kept["sensitive"] or r["sensitive"]
            for key in ("value", "example"):
                kept[key] = None if kept["sensitive"] else kept.get(key) or r.get(key)
            kept["empty"] = bool(kept.get("empty") or r.get("empty"))
            if kept.get("required") is None:
                kept["required"] = r.get("required")
            if r["origin"].startswith("Secret"):
                kept["origin"] = r["origin"]  # le Secret de la plateforme dit où est la valeur
    return sorted(out.values(), key=lambda r: r["name"])


def _modules(inv: dict[str, Any], apps: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Modules livrables, à défaut de charge déployée : un agrégateur ou une bibliothèque partagée n'en est pas un."""
    m = inv["modules"]
    out = [{"name": x.get("artifact_id") or x.get("name"), "version": x.get("version"), "runtime": "java", "evidence": x["path"]}
           for x in m["maven"] if not x.get("submodules")]
    out += [{"name": x.get("name"), "version": x.get("version"), "runtime": "java", "evidence": x["path"]} for x in m["gradle"]] if not out else []
    net = [x for x in m["dotnet_projects"] if not is_test_path(x["path"]) and not re.search(r"\.Tests?$|Tests$", str(x.get("name") or ""))]
    hosts = [x for x in net if re.search(r"\.(?:Web|Worker)\b", str(x.get("sdk") or ""))]
    out += [{"name": x.get("name"), "version": None, "runtime": "dotnet", "evidence": x["path"]} for x in hosts or net]
    # Ce que Maven, Gradle et MSBuild ne décrivent pas (Python, Node, applications mobiles) vient de la structure du dépôt.
    known = {str(x["name"]).casefold() for x in out}
    dirs = {PurePosixPath(x["evidence"]).parent.as_posix() for x in out}
    for a in deployed_apps(apps):
        if a["name"].casefold() in known or (a.get("path") or ".") in dirs or a.get("ecosystem") in ("maven", "gradle") and out:
            continue
        eco = str(a.get("ecosystem") or "")
        client = ".NET MAUI" in (a.get("frameworks") or [])
        out.append({"name": a["name"], "version": None, "runtime": {"npm": "node"}.get(eco, eco) or "autre", "evidence": a.get("entry_manifest") or a.get("path"),
                    "format": "Application mobile ou de bureau" if client else "Image (Dockerfile)" if a.get("has_dockerfile") else "",
                    "type": "Application cliente" if client else None})
    roles = {str(a["name"]).casefold(): a.get("role") for a in deployed_apps(apps)}
    for x in out:
        role = str(roles.get(str(x["name"]).casefold()) or "")
        x["type"] = x.get("type") or ("Service" if role == "module" else ROLE_FR.get(role, role).capitalize()) or None
    return [x for x in out if x["name"]]


def deployed_apps(apps: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    return [a for a in apps if a.get("role") not in NOT_DEPLOYED_ROLES]


def _stores(root: Path, inv: dict[str, Any], apps: Sequence[dict[str, Any]], kind: str) -> list[dict[str, Any]]:
    """Base ou broker de chaque application, avec le fichier de cette application qui le cite."""
    out = []
    live = deployed_apps(apps)
    libraries = [root / str(a.get("path") or ".") for a in apps if a.get("role") == "library"]
    found = {a["name"]: [str(d) for d in a.get(kind) or []] for a in live}
    # Un pilote déclaré sans accès lu ne compte pas quand une autre application y accède vraiment.
    read = {a["name"]: split_declared(root / str(a.get("path") or "."), found[a["name"]], libraries=libraries)[0] if kind == "datastores" else found[a["name"]]
            for a in live if a.get("path") not in (None, "", ".")}
    proven = {d for names in read.values() for d in names}
    for item in inv[kind]:
        for a in live:
            name = item["name"]
            if name not in found[a["name"]] or a["name"] not in read or name in proven and name not in read[a["name"]]:
                continue
            files = [f for f in item["evidence_files"] if f.startswith(f"{a['path']}/") and not is_test_path(f)]
            out.append({"service": a["name"], "name": name, "evidence": files[0] if files else a.get("entry_manifest")})
    return out


def _named_stores(rows: list[dict[str, Any]], host: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Une base que l'AppHost nomme porte son nom : quatre bases sur un serveur ne sont pas une seule base commune."""
    declared = databases(host) if host else []
    said = {(u, d["engine"]) for d in declared for u in d["users"]}
    out = [r for r in rows if (r["service"], r["name"]) not in said]
    for d in declared:
        name = d["engine"] if str(d["engine"]).casefold() == str(d["name"]).casefold() else f"{d['name']} ({d['engine']})"
        out += [{"service": u, "name": name, "engine": d["engine"], "evidence": f"{host['path']}:{d['line']}"} for u in d["users"]] if host else []
    return out


def _with_run_java(rows: list[dict[str, Any]], root: Path, extra_excludes: Sequence[str]) -> list[dict[str, Any]]:
    """L'exploitation a besoin du Java de l'image livrée, pas de celui que vise la compilation."""
    image = next((r for r in build_support_table(root, extra_excludes) if r["product"] in JAVA_PRODUCTS and r["note"].startswith("code compilé pour Java")), None)
    if image is None or sum(r["technology"] == "Java" for r in rows) != 1:
        return rows
    status, end = classify(image["product"], image["version"], date.fromisoformat(EOL_CATALOG_DATE))
    run = {"technology": "Java", "version": image["version"], "status": status, "eol_date": end, "evidence_path": image["evidence"], "targets": []}
    others = [r for r in rows if r["technology"] != "Java"]
    return [run, *others]


def _versions(inv: dict[str, Any]) -> list[dict[str, Any]]:
    """``net11.0-ios`` et ``net11.0`` demandent le même runtime : une ligne, pas cinq."""
    rows: dict[tuple[str, str], dict[str, Any]] = {}
    for i in inv["eol_assessment"]["items"]:
        version, _, target = str(i["version"]).partition("-") if re.match(r"net\d+\.\d+-", str(i["version"])) else (i["version"], "", "")
        row = rows.setdefault((i["technology"], version), {**{k: i[k] for k in ("technology", "status", "eol_date", "evidence_path")}, "version": version, "targets": []})
        if target:
            row["targets"].append(re.sub(r"[\d.]+$", "", target))
    return list(rows.values())


def _runtimes(inv: dict[str, Any]) -> tuple[list[str], list[str]]:
    m = inv["modules"]
    known = [r for r, on in (("java", m["maven"] or m["gradle"]), ("dotnet", m["dotnet_projects"])) if on]
    langs = {x["name"] for x in inv["languages"]}
    return known, sorted(langs & {"Python", "Go", "PHP", "Ruby", "Rust", "JavaScript", "TypeScript"})


def collect_facts(source_path: str | Path, ref: str | None = None, extra_excludes: Sequence[str] = ()) -> dict[str, Any]:
    source = resolve_source(source_path, ref=ref, extra_excludes=extra_excludes)
    with IsolatedWorkspace(source, extra_excludes=extra_excludes) as root:
        return {"project_name": infer_project_name(source, fallback=root.name),
                "source": {"location": source.location, "branch": source.branch, "tag": source.tag, "commit": source.commit},
                **_collect(root, extra_excludes, infer_project_name(source, fallback=root.name))}


def _collect(root: Path, extra_excludes: Sequence[str], project: str) -> dict[str, Any]:
    root = root.resolve()
    inv = collect_repository_inventory(root, extra_excludes=extra_excludes, include_git_hotspots=False)
    topo, _diagrams = build_runtime_topology(root)
    kafka = extract_kafka_flow(root, extra_excludes=extra_excludes, write_if_empty=False)
    surfaces = extract_specification_surfaces(root, extra_excludes=extra_excludes, max_items_per_category=2000)["surfaces"]
    files = [(rel, f) for f in iter_audit_files(root, extra_excludes=extra_excludes)
             if not is_test_path(rel := f.relative_to(root).as_posix())]

    apps = named_root(root, discover_project_topology(root, extra_excludes=extra_excludes)["applications"], project)
    host = read_app_host(root, apps, extra_excludes)
    every = topo.workloads if topo else []
    deployed = [w for w in every if w.platform not in _NOT_MANIFESTS]
    details, env_params = _manifest_details(root, deployed)
    workloads: dict[tuple[str, str | None], dict[str, Any]] = {}
    for w in deployed:
        # Un même composant décrit deux fois (base Kustomize et manifeste rendu) n'est listé qu'une fois.
        workloads.setdefault((w.name, w.environment), {
            **w.model_dump(mode="json", exclude={"probes", "qualification"}), "probes": details.get(_detail_key(w), {}).get("probes")
            or {p: "déclarée" for p in w.probes}, "grace": details.get(_detail_key(w), {}).get("grace"),
            "strategy": details.get(_detail_key(w), {}).get("strategy"), "pre_stop": details.get(_detail_key(w), {}).get("pre_stop", False)})
    params, limits = _parameters(files)
    migrations: dict[str, dict[str, Any]] = {}
    for rel, _f in files:
        if tool := next((label for pat, label in _MIGRATIONS if pat.search(f"/{rel}")), None):
            row = migrations.setdefault(f"{tool}|{PurePosixPath(rel).parent}", {"tool": tool, "folder": str(PurePosixPath(rel).parent), "files": 0})
            row["files"] += 1
    observed = [{"service": a["name"], **a["observability"], "sets": a["set_names"], "custom": a["custom"], "exposure": a["exposure"]}
                for a in extract_metrics(root, extra_excludes=extra_excludes)["applications"]]
    runtimes, others = _runtimes(inv)

    health = [{"path": m[1], "development_only": development_only(text, m.start()), "evidence": f"{rel}:{text.count(chr(10), 0, m.start()) + 1}"} for rel, f in files if f.suffix == ".cs"
              for text in [f.read_text(encoding="utf-8", errors="replace")] for m in _HEALTH_RE.finditer(text)]
    actuator = next((d["module"] for d in inv["dependencies"] if "spring-boot-starter-actuator" in str(d.get("artifact_id") or d.get("name"))), None)
    if actuator:
        health.append({"path": "/actuator/health", "evidence": next(
            (m["path"] for m in [*inv["modules"]["maven"], *inv["modules"]["gradle"]] if m.get("name") == actuator), "pom.xml")})

    literals = []
    compose = {w.evidence for w in every if w.platform in DEV_PLATFORMS}
    for f in topo.findings if topo else []:
        if f.title.startswith("Secret écrit en clair"):
            literals = [{"evidence": e, "compose": e in compose} for e in f.evidence]
    jobs = [{"name": j.get("symbol"), "kind": JOB_FR.get(j["kind"], j["kind"]), "schedule": (j.get("details") or {}).get("cron") or (j.get("details") or {}).get("schedule"),
             "evidence": f"{j['path']}:{j.get('start_line') or 1}"} for j in surfaces["scheduled_and_async_jobs"] if not is_test_path(j["path"])]
    jobs += [{"name": w["name"], "kind": w["kind"], "schedule": w["schedule"], "evidence": w["evidence"]}
             for w in workloads.values() if w["kind"] in ("CronJob", "Job")]
    seen: set[tuple[Any, ...]] = set()
    exposures = []
    for e in topo.exposures if topo else []:
        key = (e.name, e.kind, e.environment)
        if e.platform not in DEV_PLATFORMS and key not in seen:
            seen.add(key)
            exposures.append(e.model_dump(mode="json"))
    identity = IdentityResolver(root).identity_of(root)
    prod_files = [d for d in inv["deployment"] if not is_test_path(d["path"]) and not PurePosixPath(d["path"]).parts[0].startswith(".")]
    owners = sorted(((str(a.get("path") or "."), str(a["name"])) for a in apps if a.get("role") not in NOT_DEPLOYED_ROLES), key=lambda x: -len(x[0]))

    def owner(evidence: str, default: str) -> str:
        return next((n for folder, n in owners if folder == "." or evidence.startswith(folder + "/")), default)

    return {
        "system_graph": system_graph(root, project, extra_excludes),
        "identity": identity if identity.get("status") == "declared" else {},
        "purpose": read_purpose(root, extra_excludes=extra_excludes),
        "runtimes": runtimes, "other_languages": others, "versions": [
            *_with_run_java(_versions(inv), root, extra_excludes)] + [
            {"technology": c["name"], "version": c["version"], "status": "commercial", "eol_date": None, "evidence_path": c["evidence_files"][0]}
            for c in inv["commercial_components"]],
        "modules": _modules(inv, apps), "service_stores": _named_stores(_stores(root, inv, apps, "datastores"), host), "service_brokers": _stores(root, inv, apps, "brokers"),
        "migrations": list(migrations.values()), "startup_migrations": startup_migrations(files), "observed": observed, "workloads": list(workloads.values()), "exposures": exposures,
        "app_host": {"path": host["path"], "hosting": host["hosting"], "resources": len(host["resources"])} if host else None,
        "compose": sorted({w.name for w in every if w.platform == "compose"}),
        "datastores": [{"name": d["name"], "evidence": min(files_, key=_own_file)} for d in inv["datastores"]
                       if (files_ := [f for f in d["evidence_files"] if not is_test_path(f) and not f.startswith(".")
                                      and (not f.endswith(".json") or "appsettings" in f.lower())])],
        "brokers": [{"name": b["name"], "evidence": min(files_, key=_own_file)} for b in inv["brokers"]
                    if (files_ := [f for f in b["evidence_files"] if not is_test_path(f) and not f.startswith(".")])],
        "topics": [{"service": owner(e["sites"][0], e["service"]), "topic": e["topic"], "kind": e["kind"], "groups": e.get("groups") or [], "evidence": e["sites"][0]}
                   for e in kafka["edges"] if e["kind"] in ("produces", "consumes") and e.get("sites")],
        "service_links": extract_block_links(root, apps, extra_excludes), "charts": topo.unrendered_charts if topo else [],
        "jobs": jobs, "health": health, "parameters": _merge_parameters([*params, *env_params]),
        "pipelines": inv["ci_cd"], "deployment_files": prod_files, "network_policies": topo.network_policies if topo else [],
        "literal_secrets": literals, "limits": [*limits, *(topo.limits if topo else [])],
    }


def _own_file(path: str) -> bool:
    """Un manifeste commun de la racine déclare une version ; celui d'un projet s'en sert : il passe devant."""
    return "/" not in path


def is_production(environment: str | None, production: str) -> bool | None:
    """``None`` quand le dépôt ne nomme pas l'environnement : la charge peut aller en production."""
    if environment is None:
        return None
    return environment.lower() == production.lower() or (environment == "prod" and production.lower() == "production")


def is_non_production(environment: str | None) -> bool:
    return environment in _NON_PROD
