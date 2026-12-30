"""Carte d'une application faite de plusieurs dépôts ou modules : ses parties, leurs échanges, et le code aux deux bouts.

Une vue transverse dit que A dépend de B. Pour comprendre l'application, il faut le passage qui envoie et celui qui reçoit :
c'est ce que la carte donne au LLM. Un dossier peut ranger plusieurs applications ; les dépôts qui échangent sont
réunis, et ``myarchitec.applications.yml`` a le dernier mot.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
import re
from typing import Any

import yaml

from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.exclusions import iter_audit_files
from myarchitec.common.workspace import IsolatedWorkspace, resolve_source

from .db_access import is_test_path, split_declared
from .kafka_flow import extract_kafka_flow
from .kafka_landscape import discover_repositories
from .rabbit_links import extract_rabbit_links
from .service_links import extract_service_links, gateway_paths
from .spec_surfaces import extract_specification_surfaces
from .topology import discover_project_topology
from .typed_links import extract_typed_links, without_grpc_addresses
from .yarp_code import yarp_routes

APPLICATIONS_FILENAME = "myarchitec.applications.yml"
KIND_FR = {"http": "appel HTTP", "grpc": "appel gRPC", "kafka": "message Kafka", "rabbitmq": "message RabbitMQ", "message": "message .NET",
           "database": "base partagée"}
CALLS = frozenset({"http", "grpc"})  # l'appelant attend la réponse
MESSAGES = frozenset({"kafka", "rabbitmq", "message"})
INFRA_RE = re.compile(r"(?:^|[-_/])(?:config|discovery|admin|eureka|registry)[-_]?(?:server|service)?$", re.I)
_PATH_LITERAL_RE = re.compile(r"[\"'`](?:https?://[^/\"'`]+)?(/?[\w{}$.:*-]+(?:/[\w{}$.:*-]+)+|/[\w-]+)/?(?:\?[^\"'`]*)?[\"'`]")

_CALLER_CODE = {".java", ".kt", ".cs", ".py", ".ts", ".tsx", ".js"}
_FALLBACK_RE = re.compile(r"circuit_?breaker|fallback|onErrorRe(?:turn|sume)|AddPolicyHandler|Add(?:Standard)?ResilienceHandler", re.I)
# L'emploi du repli prouve plus que la déclaration de son champ.
_APPLIED_RE = re.compile(r"\.create\(|\bfallback\w*\s*[=(:]|onErrorRe|@CircuitBreaker|\bname:|Handler\(", re.I)
_APPENDED_RE = re.compile(r"\+\s*[\"']([\w{}/-]{3,})[\"']")
_CREATE_RE = re.compile(r"\bCREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?[`\"\[]?(?:\w+[`\"\]]?\.[`\"\[]?)?(\w+)", re.I)
_REFERENCES_RE = re.compile(r"\bREFERENCES\s+[`\"\[]?(?:\w+[`\"\]]?\.[`\"\[]?)?(\w+)", re.I)


def _segments(route: str) -> list[str]:
    return ["{}" if re.search(r"[{*:$]", s) else s.casefold() for s in route.split("?")[0].strip("/").split("/") if s]


def _relayed(root: Path, sites: Sequence[dict[str, Any]], in_code: Mapping[tuple[str, int], list[str]]) -> list[str]:
    """Chemins qu'une passerelle (Spring Cloud, Ocelot, YARP) relaie au service, lus à côté de son adresse."""
    out = []
    for s in sites:
        out += in_code.get((s["path"], s["line"]), [])
        if re.search(r"\.ya?ml$", s["path"]):
            lines = (root / s["path"]).read_text(encoding="utf-8", errors="replace").splitlines()
            for line in lines[s["line"] : s["line"] + 6]:
                if re.match(r"\s*-\s*id:", line):
                    break
                out += [p.strip() for m in re.finditer(r"\bPath=([^\s\"']+)", line) for p in m[1].split(",")]
        elif s["path"].endswith(".json"):
            out += gateway_paths((root / s["path"]).read_text(encoding="utf-8", errors="replace")).get(s["line"], [])
    return list(dict.fromkeys(out))


def _key_line(text: str, key: str) -> list[int]:
    """Lignes d'un JSON où la clé ``A:B`` porte une adresse ; seul son dernier mot est comparé."""
    wanted = re.compile(r'"' + re.escape(key.split(":")[-1]) + r'"\s*:\s*"[a-z+]+://', re.I)
    return [n for n, line in enumerate(text.splitlines(), 1) if wanted.search(line)]


def _yarp_in_code(root: Path, folder: str, extra_excludes: Sequence[str]) -> tuple[dict[tuple[str, int], list[str]], list[str]]:
    """Routes YARP écrites en C# d'un composant : ``{(fichier, ligne de l'adresse): [chemins]}``, et celles sans adresse lue."""
    placed: dict[tuple[str, int], list[str]] = {}
    unread: list[str] = []
    settings: dict[str, str] | None = None
    for path in iter_audit_files(root / folder, extra_excludes=extra_excludes):
        rel = path.relative_to(root.resolve()).as_posix()
        if path.suffix.lower() != ".cs" or is_test_path(rel):
            continue
        for r in yarp_routes(path.read_bytes()):
            sites = [(rel, r["line"])] if "line" in r else []
            if "key" in r:
                if settings is None:
                    settings = {f.relative_to(root.resolve()).as_posix(): f.read_text(encoding="utf-8", errors="replace")
                                for f in iter_audit_files(root / folder, extra_excludes=extra_excludes) if re.match(r"appsettings.*\.json$", f.name, re.I)}
                sites = [(name, n) for name, text in settings.items() for n in _key_line(text, r["key"])]
            for site in sites:
                kept = placed.setdefault(site, [])
                if r["path"] not in kept:
                    kept.append(r["path"])
            if not sites:
                unread.append(f"`{r['path']}` ({rel}:{r['at']})")
    return placed, list(dict.fromkeys(unread))


def _foreign_tables(root: Path, owner: Callable[[str], str | None], extra_excludes: Sequence[str]) -> list[dict[str, Any]]:
    """Clé étrangère vers une table qu'une autre partie crée : les deux partagent une base, sans s'appeler."""
    made: dict[str, dict[str, list[str]]] = {}
    refers: dict[tuple[str, str], list[str]] = {}
    for path in iter_audit_files(root, extra_excludes=extra_excludes):
        rel = path.relative_to(root.resolve()).as_posix()
        if path.suffix.lower() != ".sql" or is_test_path(rel) or (o := owner(rel)) is None:
            continue
        for n, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            if m := _CREATE_RE.search(line):
                made.setdefault(m[1].casefold(), {}).setdefault(o, []).append(f"{rel}:{n}")
            for m in _REFERENCES_RE.finditer(line):
                refers.setdefault((o, m[1].casefold()), []).append(f"{rel}:{n}")
    return [{"source": o, "target": home, "kind": "database", "label": f"clé étrangère vers la table `{table}`", "sends": refs[:3],
             # Un même schéma écrit pour plusieurs bases : citer celui du même moteur.
             "receives": [next((m for m in made_at if Path(m).parent.name == Path(refs[0]).parent.name), made_at[0])]}
            for (o, table), refs in sorted(refers.items()) if o not in made.get(table, {}) and len(made.get(table, {})) == 1
            for home, made_at in made[table].items()]


def _fallbacks(root: Path, folder: str, sites: Sequence[str], extra_excludes: Sequence[str]) -> list[str]:
    """Repli ou disjoncteur écrit dans le fichier qui appelle, ou dans ceux du même composant qui se servent de sa classe."""
    direct = {s.rpartition(":")[0] for s in sites}
    users = {Path(p).stem for p in direct if Path(p).suffix.lower() in _CALLER_CODE}
    named = re.compile(r"\b(?:" + "|".join(map(re.escape, sorted(users))) + r")\b") if users else None
    out = []
    for path in iter_audit_files(root / folder, extra_excludes=extra_excludes):
        rel = path.relative_to(root.resolve()).as_posix()
        if rel not in direct and (named is None or path.suffix.lower() not in _CALLER_CODE) or is_test_path(rel):
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if rel in direct or named and named.search(text):
            hits = [(not _APPLIED_RE.search(line), n) for n, line in enumerate(text.splitlines(), 1) if _FALLBACK_RE.search(line)
                    and not line.lstrip().startswith(("import ", "using ", "//", "#", "*", "/*"))]
            out += [f"{rel}:{min(hits)[1]}"] if hits else []
    return sorted(out, key=lambda r: (r.rpartition(":")[0] not in direct, r))[:2]


def outages(parts: Sequence[dict[str, Any]], links: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Qui est touché quand une partie s'arrête, déduit du sens des échanges ; les arrêts les plus larges d'abord.

    Un appel échoue chez l'appelant. Un consommateur de messages ne reçoit plus rien, un producteur ne remarque rien.
    Une base commune n'est pas arrêtée avec le dépôt qui s'en sert.
    """
    callers: dict[str, list[dict[str, Any]]] = {}
    for x in links:
        if x["kind"] in CALLS:
            callers.setdefault(x["target"], []).append(x)
    out = []
    for name in (p["name"] for p in parts):
        failing = [{"name": x["source"], "fallback": x.get("fallback") or [], "auth": bool(x.get("auth"))} for x in callers.get(name, [])]
        starved = [{"name": x["target"], "label": x["label"]} for x in links if x["kind"] in MESSAGES and x["source"] == name]
        waiting = [x["label"] for x in links if x["kind"] in MESSAGES and x["target"] == name]
        direct = {x["name"] for x in (*failing, *starved)}
        reached, queue = {name, *direct}, [x["name"] for x in failing]
        while queue:
            found = [x["source"] for x in callers.get(queue.pop(0), []) if x["source"] not in reached]
            reached.update(found)
            queue += found
        out.append({"part": name, "failing": failing, "starved": starved, "waiting": list(dict.fromkeys(waiting)), "indirect": sorted(reached - direct - {name})})
    return sorted(out, key=lambda o: (-len({x["name"] for x in (*o["failing"], *o["starved"])}), -len(o["indirect"]), o["part"]))


def _unlabelled(x: dict[str, Any]) -> str:
    """Ce qui se dit d'un appel dont la route n'a pas été lue."""
    if x["auth"]:
        return "vérification des jetons d'accès"
    how = "adresse assemblée dans le code" if x["assembled"] else f"adresse de développement `{x['host']}`" if x["local"] else f"hôte `{x['host']}`"
    return how if x["protocol"] == "HTTP" else f"{x['protocol']}, {how}"


def _called(text: str, endpoints: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Routes du service appelé que le fichier appelant écrit en toutes lettres, la plus précise d'abord."""
    # Une adresse assemblée : `hostname + "vets"`.
    literals = [_segments(m[1]) for rx in (_PATH_LITERAL_RE, _APPENDED_RE) for m in rx.finditer(text)]
    found = []
    for ep in endpoints:
        route = _segments(str((ep.get("details") or {}).get("route") or ""))
        fixed = [s for s in route if s != "{}"]
        # L'appelant ajoute souvent un préfixe de passerelle ou le nom du service : seule la fin compte.
        if fixed and any(lit[-len(route):] == route for lit in literals if len(lit) >= len(route)):
            found.append((len(fixed), ep))
    return [ep for _n, ep in sorted(found, key=lambda x: -x[0])]


def _span(item: dict[str, Any]) -> str:
    start = max(1, int(item.get("start_line") or item.get("line") or 1))
    end = max(start, int(item.get("end_line") or start))
    return f"{item['path']}:{start}-{end}" if end != start else f"{item['path']}:{start}"


def repositories_of(source_path: str | Path) -> dict[str, bool]:
    """Dépôts d'un dossier local, en chemins relatifs, et vrai pour ceux qui portent un ``.git``. À lire avant l'isolement : la copie perd les ``.git`` qui font reconnaître un dépôt sans manifeste."""
    local = Path(str(source_path)).expanduser()
    if not local.is_dir():
        return {}
    base = local.resolve()
    return {r.resolve().relative_to(base).as_posix(): (r / ".git").exists() for r in discover_repositories(base)}


def _parts(root: Path, extra_excludes: Sequence[str], label: str, repositories: Mapping[str, bool]) -> list[dict[str, Any]]:
    known = [root / r for r in repositories]
    repos = known if known and all(r.is_dir() for r in known) else discover_repositories(root)
    alone = len(repos) == 1
    out: list[dict[str, Any]] = []
    for repo in repos:
        base = "" if repo.resolve() == root.resolve() else repo.relative_to(root).as_posix()
        try:
            apps = discover_project_topology(repo, extra_excludes=extra_excludes, single_repository=repositories.get(base or ".", False))["applications"]
        except AuditError:
            apps = []
        run = [a for a in apps if a.get("role") not in ("test", "library", "orchestrator")]
        libraries = [repo / str(a.get("path") or ".") for a in apps if a.get("role") == "library"]
        if len(run) <= 1 and base:
            run = [{**(run[0] if run else {}), "name": base, "path": "."}]
        for a in run:
            if a.get("path") in (None, ".") and not base:
                a = {**a, "name": label}
            path = "/".join(x for x in (base, "" if str(a.get("path") or ".") == "." else str(a["path"])) if x)
            name = str(a["name"]) if alone or a["name"] == base else f"{base}/{a['name']}"
            used, idle = split_declared(root / path, sorted(set(a.get("datastores") or [])), extra_excludes, libraries)
            out.append({"name": name, "path": path or ".", "repository": base or label, "stack": sorted(set(a.get("frameworks") or [])),
                        "datastores": used, "declared_datastores": idle, "brokers": sorted(set(a.get("brokers") or []))})
    return out


def _declared_groups(folders: Sequence[Path], parts: Sequence[dict[str, Any]]) -> dict[str, list[str]]:
    path = next((f / APPLICATIONS_FILENAME for f in folders if (f / APPLICATIONS_FILENAME).is_file()), None)
    if path is None:
        return {}
    try:
        doc = yaml.safe_load(path.read_text(encoding="utf-8-sig")) or {}
        data = doc.get("applications")
    except (yaml.YAMLError, AttributeError) as exc:
        raise AuditError(ErrorCode.INVALID_INPUT, f"`{APPLICATIONS_FILENAME}` : YAML invalide.") from exc
    if not isinstance(data, dict):
        raise AuditError(ErrorCode.INVALID_INPUT, f"`{APPLICATIONS_FILENAME}` attend `applications:`, puis pour chaque nom la liste de ses dépôts.")
    repos = {p["repository"] for p in parts}
    anchor = path.parent.resolve()
    parsed: dict[str, list[str]] = {}
    for app_name, raw_val in data.items():
        if isinstance(raw_val, list) and all(isinstance(x, str) for x in raw_val):
            items = [x.strip("/") for x in raw_val]
        elif isinstance(raw_val, dict):
            raw_services = raw_val.get("services") if raw_val.get("services") is not None else raw_val.get("repositories")
            if not isinstance(raw_services, list):
                raise AuditError(ErrorCode.INVALID_INPUT, f"`{APPLICATIONS_FILENAME}` ({app_name}) : attend une liste `services:`.")
            items = []
            for svc in raw_services:
                src = svc if isinstance(svc, str) else (svc.get("source") or svc.get("repo") or svc.get("url") if isinstance(svc, dict) else None)
                if not isinstance(src, str) or not src.strip():
                    raise AuditError(ErrorCode.INVALID_INPUT, f"`{APPLICATIONS_FILENAME}` ({app_name}) : chaque service attend `source`.")
                src_clean = src.strip().split("@")[0] if not src.strip().startswith(("git@", "ssh://")) else src.strip()
                if src_clean.startswith(("https://", "http://", "ssh://", "git://", "file://")) or re.match(r"^[A-Za-z0-9_.-]+@[A-Za-z0-9_.-]+:", src_clean):
                    continue  # dépôt distant résolu par `application_scope.py`, absent du dossier local
                cand = Path(src_clean).expanduser()
                if cand.is_absolute():
                    try:
                        rel = cand.resolve().relative_to(anchor).as_posix()
                    except ValueError:
                        continue
                else:
                    rel = cand.as_posix().lstrip("./").strip("/")
                if rel:
                    items.append(rel)
        else:
            raise AuditError(ErrorCode.INVALID_INPUT, f"`{APPLICATIONS_FILENAME}` attend `applications:`, puis pour chaque nom la liste de ses dépôts.")
        if items:
            parsed[str(app_name)] = items
    if unknown := sorted({r for v in parsed.values() for r in v} - repos):
        raise AuditError(ErrorCode.INVALID_INPUT, f"`{APPLICATIONS_FILENAME}` : dépôt(s) inconnu(s) {', '.join(unknown)}. Dépôts trouvés : {', '.join(sorted(repos))}.")
    return parsed


def _groups(root: Path, parts: list[dict[str, Any]], links: list[dict[str, Any]], folders: Sequence[Path], label: str) -> list[dict[str, Any]]:
    declared = _declared_groups(folders, parts)
    taken = {r for v in declared.values() for r in v}
    out = [{"name": n, "repositories": v, "declared": True} for n, v in declared.items()]
    repo_of = {p["name"]: p["repository"] for p in parts}
    left = [r for r in dict.fromkeys(p["repository"] for p in parts) if r not in taken]
    parent = {r: r for r in left}

    def top(r: str) -> str:
        while parent[r] != r:
            r = parent[r]
        return r

    for x in links:
        a, b = repo_of[x["source"]], repo_of[x["target"]]
        # Un serveur de configuration ou d'annuaire sert tout le monde : il ne fait pas de ses clients une même application.
        if a in parent and b in parent and not (INFRA_RE.search(a) or INFRA_RE.search(b)):
            parent[top(a)] = top(b)
    clusters: dict[str, list[str]] = {}
    for r in left:
        clusters.setdefault(top(r), []).append(r)
    several = [v for v in clusters.values() if len(v) > 1]
    for v in several:
        words = [re.split(r"[-_./]", r) for r in v]
        shared = []
        for column in zip(*words, strict=False):
            if len(set(column)) > 1:
                break
            shared.append(column[0])
        # Un nom lisible quand les dépôts partagent un préfixe ; sinon celui du dossier s'il ne contient qu'elle.
        name = "-".join(shared) or (label if len(several) == 1 and not declared else f"application-{v[0]}")
        out.append({"name": name, "repositories": v, "declared": False})
    names: set[str] = set()
    for g in out:
        base, n = g["name"], 2
        while g["name"] in names:
            g["name"], n = f"{base}-{n}", n + 1
        names.add(g["name"])
        g["parts"] = [p["name"] for p in parts if p["repository"] in g["repositories"]]
    return out


def _surfaces(root: Path, extra_excludes: Sequence[str]) -> dict[str, list[dict[str, Any]]]:
    """Surfaces de tous les composants, aux chemins relatifs à ``root``.

    Un dépôt rangé dans un sous-dossier, ou un projet pris pour un dépôt dans une copie sans ``.git``, y est lu sous son seul nom.
    """
    found = extract_specification_surfaces(root, max_items_per_category=5000, extra_excludes=extra_excludes)
    real = {}
    for x in found["source"].get("services") or []:
        at = Path(x["source"]["location"])
        if at.is_relative_to(root.resolve()) and (rel := at.relative_to(root.resolve()).as_posix()) != x["name"]:
            real[f"{x['name']}/"] = f"{rel}/"

    def placed(value: Any) -> Any:
        if isinstance(value, list):
            return [placed(v) for v in value]
        if not isinstance(value, dict):
            return value
        out = {k: placed(v) for k, v in value.items()}
        if isinstance(path := value.get("path"), str) and (name := next((n for n in real if path.startswith(n)), None)):
            out["path"] = real[name] + path[len(name):]
        return out

    return placed(found["surfaces"]) if real else found["surfaces"]


def map_root(root: Path, *, label: str = "", folders: Sequence[Path] = (), extra_excludes: Sequence[str] = (),
             repositories: Mapping[str, bool] | None = None, read: dict[str, Any] | None = None) -> dict[str, Any]:
    """``repositories`` : voir ``repositories_of``, à fournir quand ``root`` est une copie.

    ``read`` reçoit ce que la carte a lu et ne rend pas : ``endpoints``, et ``messages`` par composant, topic et sens.
    """
    label = label or root.name
    parts = _parts(root, extra_excludes, label, repositories or {})
    if len(parts) < 2:
        return {"parts": parts, "links": [], "applications": []}
    by_path = sorted((p for p in parts if p["path"] != "."), key=lambda p: -len(p["path"]))

    def owner(path: str) -> str | None:
        return next((p["name"] for p in by_path if path.startswith(p["path"] + "/")), None)

    surfaces = _surfaces(root, extra_excludes)
    endpoints: dict[str, list[dict[str, Any]]] = {}
    for ep in surfaces["endpoints"]:
        if not is_test_path(ep["path"]) and (o := owner(ep["path"])):
            endpoints.setdefault(o, []).append(ep)
    links: list[dict[str, Any]] = []
    folder_of = {p["name"]: p["path"] for p in parts}
    folder_map = {p["name"]: [root / p["path"]] for p in parts if p["path"] != "."}
    in_code: dict[tuple[str, int], list[str]] = {}
    for p in by_path:
        placed, unread = _yarp_in_code(root, p["path"], extra_excludes)
        in_code.update(placed)
        if unread:
            p["unread_relays"] = unread
    typed = extract_typed_links(folder_map, extra_excludes, {n: f"{folder_of[n]}/" for n in folder_map})
    for x in without_grpc_addresses(extract_service_links(root, parts, extra_excludes), typed):
        code = [s for s in x["sites"] if not re.search(r"\.(?:ya?ml|properties|json|config)$", s["path"])]
        texts = {s["path"]: (root / s["path"]).read_text(encoding="utf-8", errors="replace") for s in code}
        hits = {_span(ep): ep for t in texts.values() for ep in _called(t, endpoints.get(x["target"], []))}
        # Le chemin seul : l'adresse écrite chez l'appelant ne dit pas quel verbe il utilise.
        labels = [f"`{ep['details'].get('route')}`" for ep in hits.values()]
        if relayed := _relayed(root, x["sites"], in_code):
            labels.append(f"relais de {', '.join(f'`{p}`' for p in relayed)}")
        links.append({"source": x["source"], "target": x["target"], "kind": "http", "label": ", ".join(dict.fromkeys(labels)) or _unlabelled(x), "relay": bool(relayed), "auth": x["auth"],
                      **({"relays": relayed} if relayed else {}),
                      "fallback": _fallbacks(root, folder_of[x["source"]], [f"{s['path']}:{s['line']}" for s in x["sites"]], extra_excludes),
                      "sends": [f"{s['path']}:{s['line']}" for s in (code or x["sites"])][:3], "receives": list(hits)[:3]})
    for x in typed:
        links.append({"source": x["source"], "target": x["target"], "kind": x["kind"], "label": f"{'service' if x['kind'] == 'grpc' else 'message'} `{x['name']}`",
                      "sends": x["sends"], "receives": x["receives"], **{k: x[k] for k in ("built_only", "namespaces") if x.get(k)},
                      **({"fallback": _fallbacks(root, folder_of[x["source"]], x["sends"], extra_excludes)} if x["kind"] == "grpc" else {})})
    sites: dict[tuple[str, str, bool], list[str]] = {}
    for ev in surfaces["messaging_and_events"]:
        det = ev.get("details") or {}
        for topic in re.split(r"[\s,|]+", str(det.get("topic") or "")) + re.findall(r"[\"']([\w.-]+)[\"']", str(det.get("annotation") or "")):
            if topic and (o := owner(ev["path"])) and not is_test_path(ev["path"]):
                sites.setdefault((o, topic, bool(re.search(r"consum|listen|subscri", str(ev["kind"]), re.I))), []).append(_span(ev))
    flow = extract_kafka_flow(root, extra_excludes=extra_excludes)
    makes: dict[str, set[str]] = {}
    takes: dict[str, set[str]] = {}
    group_sites: dict[tuple[str, str], list[str]] = {}
    names = {p["name"] for p in parts}

    def part_of(service: str, refs: Sequence[str]) -> str | None:
        if service in names:
            return service
        return next((o for r in refs if (o := owner(r.rpartition(":")[0]))), None) or next(
            (p["name"] for p in parts if p["path"].rpartition("/")[2] == service), None)

    for s in flow.get("services") or []:
        refs = [r for g in s.get("consumer_groups") or [] for r in g.get("sites") or []]
        if (o := part_of(str(s["name"]), refs)) is None:
            continue
        for t in s.get("produces") or []:
            makes.setdefault(t, set()).add(o)
        for t in s.get("consumes") or []:
            takes.setdefault(t, set()).add(o)
        for g in s.get("consumer_groups") or []:
            for t in g.get("topics") or []:
                group_sites.setdefault((o, t), []).extend(g.get("sites") or [])
    if read is not None:
        read["endpoints"], messages = surfaces["endpoints"], read.setdefault("messages", {})
        for e in flow.get("edges") or []:
            if e["kind"] in ("produces", "consumes") and (o := part_of(str(e["service"]), e["sites"])):
                kept = messages.setdefault((o, e["topic"], e["kind"]), {"types": set(), "sites": []})
                kept["types"].update(e.get("message_types") or [])
                kept["sites"] += e["sites"]
    for topic in sorted(set(makes) & set(takes)):
        for a in sorted(makes[topic]):
            for b in sorted(takes[topic] - {a}):
                links.append({"source": a, "target": b, "kind": "kafka", "label": f"topic `{topic}`", "sends": list(dict.fromkeys(sites.get((a, topic, False), [])))[:3],
                              "receives": list(dict.fromkeys(sites.get((b, topic, True)) or group_sites.get((b, topic), [])))[:3]})
    links += [{"source": x["source"], "target": x["target"], "kind": "rabbitmq", "label": f"file `{x['queue']}`", "sends": x["sends"][:3], "receives": x["receives"]}
              for x in extract_rabbit_links(folder_map, extra_excludes, {n: f"{folder_of[n]}/" for n in folder_map})]
    # Une base commune relie deux parties sans qu'aucune n'appelle l'autre : le couplage le plus facile à oublier.
    stores: dict[str, dict[str, str]] = {}
    for s in flow.get("services") or []:
        for t in (s.get("database") or {}).get("targets") or []:
            if not t.get("default_only") and (o := owner(str(t["path"]))) and not re.search(r"localhost|127\.0\.0\.1|\$\{|:h2:|mem:", str(t["target"])):
                stores.setdefault(str(t["target"]), {}).setdefault(o, f"{t['path']}:{t['line']}")
    for target, users in sorted(stores.items()):
        ordered = sorted(users)
        links += [{"source": a, "target": b, "kind": "database", "label": f"base `{target}`", "sends": [users[a]], "receives": [users[b]]}
                  for a, b in zip(ordered, ordered[1:], strict=False)]
    links += [x for x in _foreign_tables(root, owner, extra_excludes)
              if not any(y["kind"] == "database" and {x["source"], x["target"]} == {y["source"], y["target"]} for y in links)]
    return {"parts": parts, "links": links, "applications": _groups(root, parts, links, [root, *folders], label)}


def source_label(source_path: str | Path) -> str:
    """Nom lisible de la source ; une copie de travail temporaire n'en porte pas."""
    return Path(str(source_path).rstrip("/")).expanduser().name.removesuffix(".git") or "application"


def build_application_map(source_path: str | Path, *, ref: str | None = None, folders: Sequence[Path] = (), extra_excludes: Sequence[str] = ()) -> dict[str, Any]:
    """``{"parts", "links", "applications"}`` d'un dossier de dépôts ou d'un dépôt à plusieurs modules."""
    with IsolatedWorkspace(resolve_source(source_path, ref=ref)) as root:
        return map_root(Path(root), label=source_label(source_path), folders=folders, extra_excludes=extra_excludes, repositories=repositories_of(source_path))


def application_view(amap: dict[str, Any], name: str) -> dict[str, Any]:
    """Les parties et les échanges d'une seule application."""
    group = next(g for g in amap["applications"] if g["name"] == name)
    inside = set(group["parts"])
    return {"group": group, "parts": [p for p in amap["parts"] if p["name"] in inside],
            "links": [x for x in amap["links"] if x["source"] in inside and x["target"] in inside],
            "outside": [x for x in amap["links"] if (x["source"] in inside) != (x["target"] in inside)]}


__all__ = ["APPLICATIONS_FILENAME", "CALLS", "INFRA_RE", "KIND_FR", "MESSAGES", "application_view", "build_application_map", "map_root", "outages", "repositories_of", "source_label"]
