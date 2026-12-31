"""Ce que le déploiement déclaré dit des schémas C4 : blocs absents, base désactivée, liens de Docker Compose, systèmes voisins."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
import re
from typing import Any

from myarchitec.common.exclusions import iter_audit_files

from .models import RuntimeTopology, RuntimeWorkload
from .runtime_topology import DEV_PLATFORMS

_ENGINE_KEYS = {"mysql": "MySQL", "mariadb": "MySQL", "postgresql": "PostgreSQL", "postgres": "PostgreSQL", "mongodb": "MongoDB", "redis": "Redis",
                "sqlserver": "SQL Server", "mssql": "SQL Server"}
_WHERE = {"helm": "la charte Helm, avec ses valeurs par défaut,", "kubernetes": "les manifestes Kubernetes", "aspire": "l'AppHost Aspire"}
# Une bibliothèque cliente nomme le service que le code appelle, sans dire si l'appel est actif.
_CLIENTS = ((re.compile(r"azure.*openai", re.I), "Azure OpenAI"), (re.compile(r"openai", re.I), "OpenAI"), (re.compile(r"anthropic", re.I), "Anthropic"),
            (re.compile(r"\bstripe\b", re.I), "Stripe"), (re.compile(r"\btwilio\b", re.I), "Twilio"), (re.compile(r"\bsendgrid\b", re.I), "SendGrid"))
_OIDC_RE = re.compile(r"oidc|oauth|openid|keycloak|jwtbearer|\bmsal\b|microsoft\.identity", re.I)
_ISSUER_KEY_RE = re.compile(r"authority|issuer|jwk|openid|oidc", re.I)
_GATES = ("Ingress", "Route", "HTTPRoute", "IngressRoute", "VirtualService")


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


ENGINE_IMAGES = (("postgres", "PostgreSQL"), ("mysql", "MySQL"), ("mariadb", "MariaDB"), ("mssql", "SQL Server"), ("oracle", "Oracle DB"),
                 ("mongo", "MongoDB"), ("redis", "Redis"), ("elasticsearch", "Elasticsearch"))


def _is(w: RuntimeWorkload, name: str, path: str) -> bool:
    """Une charge est un bloc si elle en porte le nom, si son image le porte, ou si elle est construite depuis son dossier."""
    block = _norm(name)
    if _norm(w.name) == block or block.endswith("-" + _norm(w.name)):
        return True
    for image in w.images:
        if image.startswith("construite depuis "):
            if (image.removeprefix("construite depuis ").removeprefix("./").strip("/") or ".") == path:
                return True
        elif _norm(re.sub(r"[:@].*$", "", image.rsplit("/", 1)[-1])) == block:
            return True
    return False


def undeployed(runtime: RuntimeTopology | None, blocks: Sequence[Mapping[str, str]]) -> dict[str, Any]:
    """Blocs que le déploiement décrit ne lance pas : ``{names, where, evidence, compose}``. Vide s'il ne décrit pas la plupart des blocs."""
    if runtime is None:
        return {}
    ops = [w for w in runtime.workloads if w.platform not in DEV_PLATFORMS]
    served = [b for b in blocks if b["kind"] not in ("application cliente", "interface web")]
    here = [b["name"] for b in served if any(_is(w, b["name"], b["path"]) for w in ops)]
    if len(here) < 2 or len(here) * 2 < len(served) or len(here) == len(served):
        return {}
    gone = [b for b in served if b["name"] not in here]
    dev = [b["name"] for b in gone if any(_is(w, b["name"], b["path"]) for w in runtime.workloads if w.platform == "compose")]
    return {"names": [b["name"] for b in gone], "where": _WHERE[ops[0].platform], "evidence": ops[0].evidence, "compose": dev}


def disabled_engines(root: Path) -> dict[str, str]:
    """``{moteur: fichier:ligne}`` des bases qu'une charte sait lancer et que ses valeurs par défaut coupent (``mysql.enabled: false``)."""
    out: dict[str, str] = {}
    root = root.resolve()
    for f in iter_audit_files(root):
        if f.name != "values.yaml" or not (f.parent / "Chart.yaml").is_file():
            continue
        block = None
        for n, line in enumerate(f.read_text(encoding="utf-8-sig", errors="replace").splitlines(), 1):
            if m := re.match(r"([\w-]+):\s*(?:#.*)?$", line):
                block = _ENGINE_KEYS.get(m[1].lower())
            elif re.match(r"\S", line) and not line.startswith("#"):
                block = None
            elif block and re.match(r"\s+enabled:\s*false\b", line):
                out.setdefault(block, f"{f.relative_to(root).as_posix()}:{n}")
    return out


def compose_links(runtime: RuntimeTopology | None, blocks: Sequence[Mapping[str, str]], known: set[tuple[str, str]]) -> list[dict[str, Any]]:
    """Liens entre blocs que seul Docker Compose montre : l'adresse y est une variable, le code n'en a pas de valeur."""
    out: dict[tuple[str, str], dict[str, Any]] = {}
    dev = [w for w in runtime.workloads if w.platform == "compose"] if runtime else []
    owner = {id(w): next((b["name"] for b in blocks if _is(w, b["name"], b["path"])), None) for w in dev}
    by_name = {w.name: owner[id(w)] for w in sorted(dev, key=lambda w: owner[id(w)] is None, reverse=True)}
    for w in dev:
        for x in w.depends_on:
            pair = (owner[id(w)], by_name.get(x.target))
            if x.reason.startswith("variable ") and pair[0] and pair[1] and pair[0] != pair[1] and pair not in known:
                out.setdefault(pair, {"source": pair[0], "target": pair[1], "protocol": f"{x.reason}, Docker Compose", "status": "INFERRED"})
    return list(out.values())


def compose_engines(runtime: RuntimeTopology | None, blocks: Sequence[Mapping[str, str]]) -> dict[str, list[str]]:
    """Bloc → moteurs de base que Docker Compose lui fait attendre (``depends_on``), quand le code n'en nomme aucun."""
    dev = [w for w in runtime.workloads if w.platform == "compose"] if runtime else []
    stores = {w.name: next((label for word, label in ENGINE_IMAGES if any(word in i.casefold() for i in w.images)), None) for w in dev if w.role == "database"}
    out: dict[str, list[str]] = {}
    for w in dev:
        block = next((b["name"] for b in blocks if _is(w, b["name"], b["path"])), None)
        for x in w.depends_on:
            if block and (engine := stores.get(x.target)) and engine not in out.setdefault(block, []):
                out[block].append(engine)
    return {b: engines for b, engines in out.items() if engines}


def neighbours(hosts: Sequence[Mapping[str, Any]], dependencies: Sequence[Mapping[str, Any]], blocks: Sequence[Mapping[str, str]],
               taken: Sequence[str]) -> tuple[list[tuple[str, str, str]], dict[str, list[str]]]:
    """Systèmes tiers et blocs qui les appellent : adresses publiques de la configuration, puis services nommés par leur bibliothèque cliente."""
    found: list[tuple[str, str, str]] = []
    callers: dict[str, list[str]] = {}
    known = [t.casefold() for t in taken]
    paths = sorted(blocks, key=lambda b: -len(b["path"]) if b["path"] != "." else 0)

    def add(name: str, tech: str, status: str, caller: str | None) -> None:
        if not any(name.casefold() in t or t in name.casefold() for t in known) and name not in callers:
            found.append((name, tech, status))
            callers[name] = []
        if caller and name in callers and caller not in callers[name]:
            callers[name].append(caller)

    for h in hosts:
        if not _ISSUER_KEY_RE.search(str(h["key"])):
            owner = next((b["name"] for b in paths if b["path"] == "." or str(h["path"]).startswith(b["path"] + "/")), None)
            add(str(h["host"]), "HTTPS", "DECLARED", owner)
    names = {b["name"] for b in blocks}
    for d in dependencies:
        said = f"{d.get('group_id') or ''}:{d.get('artifact_id') or d.get('name') or ''}"
        if service := next((label for rx, label in _CLIENTS if rx.search(said)), None):
            module = str(d.get("module") or "")
            add(service, "bibliothèque cliente déclarée", "INFERRED", module if module in names else next((b["name"] for b in blocks if b["path"] == "."), None))
    return found, callers


def entrance(runtime: RuntimeTopology | None) -> str | None:
    """Le point d'entrée réseau que les manifestes déclarent ; jamais supposé."""
    gates = [e for e in runtime.exposures if e.platform not in DEV_PLATFORMS and e.kind in _GATES] if runtime else []
    return f"{gates[0].kind} {', '.join(gates[0].hosts[:2]) or gates[0].name}" if gates else None


def identity_provider(links: Sequence[Mapping[str, Any]], hosts: Sequence[Mapping[str, Any]], dependencies: Sequence[Mapping[str, Any]],
                      runtime: RuntimeTopology | None) -> tuple[str | None, tuple[str, str] | None]:
    """``(bloc du dépôt, (système tiers, statut))`` : l'un des deux au plus. Une bibliothèque OIDC seule ne nomme pas l'émetteur : il reste à confirmer."""
    if inside := next((str(x["target"]) for x in links if x.get("auth")), None):
        return inside, None
    if host := next((str(h["host"]) for h in hosts if _ISSUER_KEY_RE.search(str(h["key"]))), None):
        return None, (host, "DECLARED")
    if any("keycloak" in i.lower() for w in (runtime.workloads if runtime else []) for i in w.images):
        return None, ("Keycloak", "INFERRED")
    if any(_OIDC_RE.search(f"{d.get('group_id') or ''}:{d.get('artifact_id') or d.get('name') or ''}") for d in dependencies):
        return None, ("Fournisseur d'identité, à nommer", "TO_CONFIRM")
    return None, None


__all__ = ["compose_links", "disabled_engines", "entrance", "identity_provider", "neighbours", "undeployed"]
