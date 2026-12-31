"""Appels entre services d'un même dépôt : l'hôte écrit dans le code ou la configuration est un service du dépôt.

Un hôte inconnu n'est jamais rapproché d'un service par ressemblance vague : il faut son nom exact, son
``spring.application.name``, ou une fin de nom qui ne désigne qu'un seul service.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
import re
from typing import Any

import yaml

from myarchitec.common.exclusions import iter_audit_files

from .db_access import is_test_path

_CODE = {".java", ".kt", ".cs", ".py", ".ts", ".tsx", ".js", ".go"}
_CONFIG = {".yml", ".yaml", ".properties", ".json", ".config"}
# Spring Cloud ``@FeignClient(name = "x")``, Micronaut ``@Client(id = "x")``.
_FEIGN_RE = re.compile(r"@(?:FeignClient|Client)\s*\(\s*(?:[^)]*?\b(?:name|value|id)\s*=\s*)?[\"']/?([\w.-]+)[\"']")
# Une adresse commence une valeur : après un guillemet, un « : », un « = », un espace ou un défaut ``${VAR:http://…}``.
_URL_RE = re.compile(r"(?<![\w/])(https\+http|https?|lb|grpc|dns)://+([A-Za-z0-9][\w.-]*)(?::(\d+))?")
# L'hôte est ajouté à part : ``"http://" + host``, ``"http://%s"``, `http://${host}`.
_ASSEMBLED_RE = re.compile(r"[\"'`](?:https?|grpc)://(?:[\"'`]|%s|\$?\{)")
_LITERAL_RE = re.compile(r"[\"']([A-Za-z][\w-]*)[\"']")
# Noms de service qui sont aussi des mots courants du code : une chaîne isolée ne les désigne pas.
_COMMON = frozenset({"api", "app", "application", "web", "data", "db", "test", "config", "admin", "server", "client", "service", "common", "core", "main", "default"})
_APP_NAME_RE = re.compile(r"^\s*spring\.application\.name\s*[=:]\s*([\w.-]+)\s*$", re.M)
_BLOCK_RE = re.compile(r"/\*.*?\*/", re.S)
# Une route Ocelot nomme son service (annuaire) ou son hôte et son port, sans écrire d'adresse.
_OCELOT = "DownstreamPathTemplate"
_OCELOT_RE = re.compile(r'"ServiceName"\s*:\s*"([\w.-]+)"|"Host"\s*:\s*"([\w.-]+)"\s*,\s*"Port"\s*:\s*"?(\d+)', re.I)
LOCAL = frozenset({"localhost", "127.0.0.1", "0.0.0.0", "host.docker.internal"})
# Trop de services y écoutent sans l'écrire : ces ports ne désignent personne.
_SHARED_PORTS = frozenset({80, 443, 8080})
_LISTEN_RES = (
    re.compile(r'"(?:applicationUrl|(?:server\.)?urls)"\s*:\s*"([^"]+)"', re.I), re.compile(r"\bUseUrls\(([^)]*)\)"),
    re.compile(r"\bListen(?:AnyIP|Localhost)\(\s*(\d+)"), re.compile(r"\.listen\(\s*(?:process\.env\.\w+\s*(?:\|\||\?\?)\s*)?(\d{4,5})\b"),
    re.compile(r"^\s*server\.port\s*[=:]\s*(?:\$\{[^:}]+:)?(\d+)", re.M),
    re.compile(r"^server:[ \t]*\n(?:(?:[ \t]+.*)?\n)*?[ \t]+port:\s*[\"']?(?:\$\{[^:}]+:)?(\d+)", re.M),
)
# Ce que dit la clé qui porte l'adresse : une origine autorisée n'est pas appelée, un émetteur de jetons ne l'est pas à chaque requête.
_KEY_RE = re.compile(r"([\w.-]+)[\"']?\s*[:=](?=[\s\"'\[{(@$]|$)|(\w+)\s*\((?=\s*(?:[\"'`]|$))")
_NOT_CALLED_RE = re.compile(r"origin|cors|redirect|logout|audience", re.I)
_AUTH_RE = re.compile(r"authority|issuer|jwk|openid|oidc", re.I)
_ASIDE_RE = re.compile(r"(?:\.[^/]+|docs?|scripts?|ci|tools?|evals?|bench(?:marks?)?|demos?|examples?|samples?|deploy(?:ment)?|infra)/", re.I)
_PROTOCOLS = {"lb": "HTTP réparti", "grpc": "gRPC", "dns": "gRPC"}


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def _without_comments(text: str, suffix: str) -> str:
    """Commentaires vidés, numéros de ligne conservés."""
    if suffix in _CODE and suffix != ".py":
        text = _BLOCK_RE.sub(lambda m: "\n" * m[0].count("\n"), text)
        return re.sub(r"^[ \t]*//.*$", "", text, flags=re.M)
    return re.sub(r"^[ \t]*#.*$", "", text, flags=re.M) if suffix in (".py", ".yml", ".yaml", ".properties") else text


def _declared_names(text: str, suffix: str) -> list[str]:
    """``spring.application.name``, à plat ou imbriqué ; une valeur calculée (``${…}``) ne nomme rien."""
    out = [m[1] for m in _APP_NAME_RE.finditer(text)]
    if suffix in (".yml", ".yaml"):
        try:
            for doc in yaml.safe_load_all(text):
                spring = doc.get("spring") if isinstance(doc, dict) else None
                app = spring.get("application") if isinstance(spring, dict) else None
                if isinstance(app, dict) and isinstance(app.get("name"), str) and "$" not in app["name"]:
                    out.append(app["name"])
        except yaml.YAMLError:
            pass  # gabarit ou YAML illisible : le nom du dossier reste connu
    return out


def _matcher(names: dict[str, set[str]]) -> Any:
    def find(host: str) -> str | None:
        # `ordering.api` est un nom de conteneur entier ; `orders.prod.svc` commence par le nom du service.
        whole = [n for n, aliases in names.items() if _norm(host) in aliases]
        if len(whole) == 1:
            return whole[0]
        wanted = _norm(host.split(".")[0])
        if not wanted:
            return None
        exact = [n for n, aliases in names.items() if wanted in aliases]
        if exact:
            return exact[0] if len(exact) == 1 else None
        ends = [n for n in names if "-" in wanted and _norm(n).endswith("-" + wanted)]
        return ends[0] if len(ends) == 1 else None
    return find


def _purpose(text: str, start: int) -> str:
    """``""`` pour un appel, ``auth`` pour l'émetteur de jetons, ``none`` pour une adresse qui n'est pas appelée."""
    said = text[max(text.rfind("\n", 0, start) + 1, start - 200) : start]
    if keys := _KEY_RE.findall(text[max(0, start - 600) : start]):
        said += " " + "".join(keys[-1])
    return "none" if _NOT_CALLED_RE.search(said) else "auth" if _AUTH_RE.search(said) else ""


def _host_sites(text: str, suffix: str, names: Mapping[str, set[str]]) -> list[tuple[int, str, str, str]]:
    """``(position, protocole, hôte, port)`` de chaque adresse, dans l'ordre du texte ; un protocole vide : adresse assemblée."""
    hits = [(m.start(), "http", m[1], "") for m in _FEIGN_RE.finditer(text)]
    hits += [(m.start(), m[1], m[2], m[3] or "") for m in _URL_RE.finditer(text)]
    if _OCELOT in text:
        hits += [(m.start(), "http", m[1] or m[2], m[3] or "") for m in _OCELOT_RE.finditer(text)]
    if suffix in _CODE and _ASSEMBLED_RE.search(text):
        known = {a for aliases in names.values() for a in aliases} - _COMMON
        hits += [(m.start(1), "", m[1], "") for m in _LITERAL_RE.finditer(text) if _norm(m[1]) in known]
    return sorted(hits)


def _listened(text: str) -> set[int]:
    """Ports où le composant dit écouter : ``launchSettings.json``, ``server.port``, ``UseUrls``…"""
    found = [m[1] for rx in _LISTEN_RES for m in rx.finditer(text)]
    return {int(p) for v in found for p in ([v] if v.isdigit() else re.findall(r":(\d+)", v))} - _SHARED_PORTS


def _names_a_host(text: str) -> bool:
    return "://" in text or "@FeignClient" in text or "@Client(" in text or _OCELOT in text


def _object_around(text: str, at: int) -> tuple[int, int]:
    """Bornes de l'objet JSON qui contient ``at`` ; les accolades des chaînes vont par paires."""
    depth, start = 0, at
    while start > 0:
        start -= 1
        if text[start] == "}":
            depth += 1
        elif text[start] == "{":
            if depth == 0:
                break
            depth -= 1
    depth = 0
    for end in range(start, len(text)):
        depth += (text[end] == "{") - (text[end] == "}")
        if depth == 0:
            return start, end + 1
    return start, len(text)


def gateway_paths(text: str) -> dict[int, list[str]]:
    """``{ligne de l'adresse: [chemins publics relayés]}`` d'une passerelle .NET : routes Ocelot ou YARP écrites en JSON."""
    out: dict[int, list[str]] = {}

    def add(at: int, path: str) -> None:
        kept = out.setdefault(text.count("\n", 0, at) + 1, [])
        if path not in kept:
            kept.append(path)

    for m in re.finditer(r'"UpstreamPathTemplate"\s*:\s*"([^"]+)"', text, re.I) if _OCELOT in text else ():
        start, end = _object_around(text, m.start())
        for host in _OCELOT_RE.finditer(text, start, end):
            add(host.start(), m[1])
    for m in re.finditer(r'"ClusterId"\s*:\s*"([^"]+)"', text, re.I):
        start, end = _object_around(text, m.start())
        path = re.compile(r'"Path"\s*:\s*"([^"]+)"', re.I).search(text, start, end)
        # La route et son groupe de serveurs portent souvent le même nom : seul le second a une adresse.
        for cluster in re.finditer(r'"' + re.escape(m[1]) + r'"\s*:\s*\{', text) if path else ():
            first, last = _object_around(text, cluster.end())
            for address in re.compile(r'"Address"\s*:\s*"', re.I).finditer(text, first, last):
                add(address.start(), "/" + path[1].lstrip("/"))
    return out


def _link(texts: Iterable[tuple[str, str, str]], names: Mapping[str, set[str]],
          ports: Mapping[str, set[int]] | None = None) -> tuple[list[dict[str, Any]], dict[str, set[str]]]:
    """Liens entre services et hôtes écrits, depuis ``(service, chemin, texte sans commentaire)``.

    ``ports`` : ports où chaque service écoute. ``http://localhost:5052`` désigne le seul service qui écoute sur 5052.
    """
    find = _matcher(dict(names))
    listening: dict[int, set[str]] = {}
    for name, found in (ports or {}).items():
        for port in found:
            listening.setdefault(port, set()).add(name)
    links: dict[tuple[str, str], dict[str, Any]] = {}
    hosts: dict[str, set[str]] = {}
    for owner, rel, text in sorted(texts, key=lambda t: t[1]):
        for start, scheme, host, port in _host_sites(text, Path(rel).suffix.lower(), names):
            if scheme:
                hosts.setdefault(owner, set()).add(host.split(".")[0].lower())
            local = host.lower() in LOCAL
            there = listening.get(int(port), set()) if local and port else set()
            target = next(iter(there)) if len(there) == 1 else None if local else find(host)
            if target is None or target == owner or (purpose := _purpose(text, start)) == "none":
                continue
            site = {"path": rel, "line": text.count("\n", 0, start) + 1}
            kept = links.setdefault((owner, target), {"source": owner, "target": target, "host": f"{host}:{port}" if local else host,
                                                      "protocol": _PROTOCOLS.get(scheme, "HTTP"), **site, "assembled": True, "auth": True, "local": True, "sites": []})
            if kept["local"] and not local:
                kept["host"] = host  # le nom du service dit plus que l'adresse du poste de développement
            kept["assembled"] = kept["assembled"] and not scheme
            kept["auth"] = kept["auth"] and purpose == "auth"
            kept["local"] = kept["local"] and local
            if site not in kept["sites"]:
                kept["sites"].append(site)
    for x in links.values():
        x["protocol"] += " (jetons)" if x["auth"] else ""
    return sorted(links.values(), key=lambda x: (x["source"], x["target"])), hosts


def _sources(root: Path, extra_excludes: Sequence[str]) -> Iterable[tuple[str, str, str]]:
    """``(chemin, nom du fichier, texte sans commentaire)`` du code et de la configuration, hors tests."""
    root = root.resolve()
    for f in iter_audit_files(root, extra_excludes=extra_excludes):
        suffix, rel = f.suffix.lower(), f.relative_to(root).as_posix()
        if suffix not in _CODE | _CONFIG or is_test_path(rel):
            continue
        try:
            yield rel, f.name.lower(), _without_comments(f.read_text(encoding="utf-8", errors="replace"), suffix)
        except OSError:
            continue


def links_between(folders: Mapping[str, Sequence[Path]], names: Mapping[str, set[str]],
                  extra_excludes: Sequence[str] = ()) -> tuple[list[dict[str, Any]], dict[str, set[str]]]:
    """Liens entre applications rangées dans des dossiers sans racine commune, et les hôtes que chacune écrit."""
    texts, ports = [], {}
    for app, found in folders.items():
        for rel, _name, text in (x for folder in found for x in _sources(folder, extra_excludes)):
            ports.setdefault(app, set()).update(_listened(text))
            if _names_a_host(text):
                texts.append((app, rel, text))
    return _link(texts, {app: {_norm(n) for n in found} - {""} for app, found in names.items()}, ports)


def host_finder(root: Path, applications: Sequence[dict[str, Any]], extra_excludes: Sequence[str] = ()) -> Callable[[str, str], str | None]:
    """``(hôte, port) → application``, avec les mêmes règles que ``extract_service_links`` ; ``None`` pour un hôte inconnu ou ambigu."""
    _texts, names, ports = _addresses(root, applications, extra_excludes)
    find = _matcher(names)

    def resolve(host: str, port: str = "") -> str | None:
        if host.lower() not in LOCAL:
            return find(host)
        there = [n for n, found in ports.items() if port.isdigit() and int(port) in found]
        return there[0] if len(there) == 1 else None
    return resolve


def extract_service_links(root: Path, applications: Sequence[dict[str, Any]], extra_excludes: Sequence[str] = ()) -> list[dict[str, Any]]:
    """``[{source, target, host, protocol, path, line, assembled, auth, local, sites}]`` ; ``applications`` porte ``name`` et ``path`` (voir ``topology``)."""
    texts, names, ports = _addresses(root, applications, extra_excludes)
    return _link(texts, names, ports)[0] if len(names) > 1 else []


def _of_the_application(rel: str, name: str) -> bool:
    """Un dépôt dont la racine est l'application mêle son code et ses manifestes : une adresse d'un fichier Compose n'est pas la sienne."""
    if _ASIDE_RE.match(rel):
        return False
    return Path(rel).suffix.lower() in _CODE or name.startswith(("application", "bootstrap", "appsettings"))


def _addresses(root: Path, applications: Sequence[dict[str, Any]],
               extra_excludes: Sequence[str]) -> tuple[list[tuple[str, str, str]], dict[str, set[str]], dict[str, set[int]]]:
    """Les textes qui nomment un hôte, et pour chaque application ses noms et les ports où elle écoute."""
    apps = {str(a["name"]): str(a.get("path") or ".") for a in applications if a.get("name") and a.get("role") not in ("test", "library", "orchestrator")}
    by_path = sorted(((p, n) for n, p in apps.items() if p != "."), key=lambda x: -len(x[0]))
    whole = next((n for n, p in apps.items() if p == "."), None)
    names = {n: {_norm(n), _norm(Path(p).name)} - {""} if p != "." else {_norm(n)} for n, p in apps.items()}
    texts: list[tuple[str, str, str]] = []
    ports: dict[str, set[int]] = {}
    for rel, name, text in _sources(root, extra_excludes):
        owner = next((n for p, n in by_path if rel.startswith(p + "/")), whole if _of_the_application(rel, name) else None)
        if owner is None:
            continue
        if name.startswith(("application", "bootstrap")):
            names[owner] |= {_norm(n) for n in _declared_names(text, Path(rel).suffix.lower())} - {""}
        ports.setdefault(owner, set()).update(_listened(text))
        if _names_a_host(text):
            texts.append((owner, rel, text))
    return texts, names, ports
