"""Ce que déclare un AppHost .NET Aspire : projets, bases, brokers, passerelles, références et cible d'hébergement.

L'AppHost ne lance pas seulement l'application sur le poste : c'est lui qui dit quelle base et quel service chacun reçoit,
et où l'ensemble se publie. Seul ce qui est écrit est repris ; une ressource créée sous condition est marquée ``optional``.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path, PurePosixPath
import re
from typing import Any, Final

from tree_sitter import Language, Node, Parser
import tree_sitter_c_sharp as ts_csharp

from myarchitec.common.exclusions import iter_audit_files

from .csharp_routes import _call, _string, _text, _value, _walk
from .db_access import is_test_path

_LANG: Final = Language(ts_csharp.language())
_CONST_RE = re.compile(r'\bconst\s+string\s+(\w+)\s*=\s*"([^"]*)"')
_PROJECT = frozenset({"AddProject", "AddDotnetProject", "AddCSharpApp"})
_FOLDER = frozenset({"AddNpmApp", "AddNodeApp", "AddViteApp", "AddJavaScriptApp", "AddPythonApp", "AddUvicornApp", "AddGolangApp", "AddSpringApp"})
_ENGINES = (
    (re.compile(r"Postgres"), "database", "PostgreSQL"), (re.compile(r"MySql"), "database", "MySQL"),
    (re.compile(r"Sql(?:Server)?$"), "database", "SQL Server"), (re.compile(r"Oracle"), "database", "Oracle DB"),
    (re.compile(r"Mongo"), "database", "MongoDB"), (re.compile(r"Cosmos"), "database", "Cosmos DB"),
    (re.compile(r"Redis|Valkey|Garnet"), "database", "Redis"), (re.compile(r"Elasticsearch"), "database", "Elasticsearch"),
    (re.compile(r"RabbitMQ"), "broker", "RabbitMQ"), (re.compile(r"Kafka"), "broker", "Apache Kafka"),
    (re.compile(r"ServiceBus"), "broker", "Azure Service Bus"), (re.compile(r"Nats"), "broker", "NATS"),
    (re.compile(r"^AddYarp$"), "gateway", "YARP"), (re.compile(r"^AddKeycloak"), "identity", "Keycloak"),
)
_HOSTING = {"AddAzureContainerAppEnvironment": "Azure Container Apps", "AddAzureAppServiceEnvironment": "Azure App Service",
            "AddKubernetesEnvironment": "Kubernetes", "AddAzureKubernetesEnvironment": "Azure Kubernetes Service",
            "AddDockerComposeEnvironment": "Docker Compose"}
# Une adresse donnée par variable est un appel ; l'adresse d'un client ou d'un retour de connexion n'en est pas un.
_CALLED_KEY_RE = re.compile(r"(?:url|uri|endpoint|address|host|authority|issuer)$", re.I)
_NOT_CALLED_KEY_RE = re.compile(r"callback|redirect|origin|cors|logout", re.I)
_TOKEN_KEY_RE = re.compile(r"identity|auth|issuer|oidc|openid|keycloak", re.I)


def _statements(root: Node) -> Iterator[tuple[Node, bool]]:
    """Instructions du programme, dans l'ordre, et vrai pour celles qu'une condition protège."""
    stack: list[tuple[Node, bool]] = [(root, False)]
    while stack:
        node, optional = stack.pop()
        if node.type == "local_function_statement":
            continue
        if node.type in ("local_declaration_statement", "expression_statement"):
            yield node, optional
            continue
        inside = optional or node.type in ("if_statement", "switch_statement", "conditional_expression")
        stack.extend((c, inside) for c in reversed(node.children))


def _links_of(node: Node, raw: bytes) -> tuple[Node | None, list[tuple[str, list[Node], Node]]]:
    """``(départ, [(méthode, arguments, appel)])`` d'une chaîne ``builder.AddX().WithY()``."""
    calls: list[tuple[str, list[Node], Node]] = []
    current: Node | None = node
    while current is not None and (call := _call(current, raw)):
        name, receiver, args = call
        calls.append((name, args, current))
        current = receiver
    return current, calls[::-1]


def _line_of(call: Node) -> int:
    """La ligne où le nom de la méthode est écrit, et non celle où commence la chaîne."""
    fn = call.named_children[0]
    return (fn.named_children[-1] if fn.type == "member_access_expression" else fn).start_point[0] + 1


def _generic(call: Node, raw: bytes) -> str | None:
    m = re.search(r"\bAdd\w+\s*<\s*(?:global::)?(?:\w+\.)*(\w+)\s*>\s*$", _text(call.named_children[0], raw))
    return m[1] if m else None


class _Host:
    def __init__(self, raw: bytes, rel: str) -> None:
        self.raw, self.rel = raw, rel
        self.constants = dict(_CONST_RE.findall(raw.decode("utf-8", errors="replace")))
        self.resources: dict[str, dict[str, Any]] = {}
        self.variables: dict[str, str] = {}  # variable -> ressource, y compris ``x.GetEndpoint(…)``
        self.hosting: list[dict[str, Any]] = []
        self.links: list[dict[str, Any]] = []

    def _named(self, node: Node) -> str | None:
        """La ressource que désigne un argument : sa variable, ou un point d'accès tiré d'elle."""
        start, _calls = _links_of(_value(node), self.raw)
        return self.variables.get(_text(start, self.raw)) if start is not None and start.type == "identifier" else None

    def _add(self, name: str, args: list[Node], call: Node, parent: str | None, optional: bool) -> str | None:
        said = _string(args[0], self.raw, self.constants) if args else None
        if name in _HOSTING:
            self.hosting.append({"name": said or "", "target": _HOSTING[name], "line": _line_of(call), "optional": optional})
            return None
        if not said:
            return None
        row: dict[str, Any] = {"name": said, "method": name, "line": _line_of(call), "optional": optional, "external": False}
        if name == "AddDatabase" and parent and (server := self.resources[parent])["kind"] == "database":
            row |= {"kind": "database", "engine": server["engine"], "server": parent}
        elif name in _PROJECT or name in _FOLDER:
            row |= {"kind": "project", "project": _generic(call, self.raw), "folder": _string(args[1], self.raw, self.constants) if len(args) > 1 else None}
        elif found := next(((kind, engine) for rx, kind, engine in _ENGINES if rx.search(name)), None):
            row |= {"kind": found[0], "engine": found[1]}
        elif name in ("AddContainer", "AddDockerfile"):
            image = _string(args[1], self.raw, self.constants) if len(args) > 1 else None
            row |= {"kind": "container", "image": image if name == "AddContainer" else None,
                    "tag": _string(args[2], self.raw, self.constants) if name == "AddContainer" and len(args) > 2 else None}
        elif name in ("AddConnectionString", "AddExternalService"):
            row |= {"kind": "external"}
        else:
            return None
        self.resources.setdefault(said, row)
        return said

    def _link(self, source: str, target: str | None, call: Node, optional: bool, key: str | None = None) -> None:
        if target and target != source:
            self.links.append({"source": source, "target": target, "line": _line_of(call), "key": key, "optional": optional})

    def read(self, statement: Node, optional: bool) -> None:
        declared = next((n for n in _walk(statement) if n.type == "variable_declarator"), None)
        value = declared.named_children[-1] if declared is not None and len(declared.named_children) >= 2 else statement.named_children[0] if statement.named_children else None
        if value is None:
            return
        start, calls = _links_of(value, self.raw)
        current = self.variables.get(_text(start, self.raw)) if start is not None else None
        for name, args, call in calls:
            if name.startswith("Add") and (made := self._add(name, args, call, current, optional)):
                current = made
                continue
            if current is None:
                continue
            row = self.resources[current]
            text = _string(args[0], self.raw, self.constants) if args else None
            if name == "WithReference" and args:
                self._link(current, self._named(args[0]), call, optional)
            elif name == "WithEnvironment" and len(args) > 1 and text and _CALLED_KEY_RE.search(text) and not _NOT_CALLED_KEY_RE.search(text):
                self._link(current, self._named(args[1]), call, optional, text)
            elif name == "WithExternalHttpEndpoints":
                row["external"] = True
            elif name in ("WithImage", "WithImageTag") and text:
                repo, _, tag = text.partition(":") if name == "WithImage" else (row.get("image"), "", text)
                row |= {"image": repo} | ({"tag": tag} if tag else {})
                if name == "WithImage" and len(args) > 1 and (tag := _string(args[1], self.raw, self.constants)):
                    row["tag"] = tag
                row["image_line"] = _line_of(call)
            elif row["kind"] == "gateway":
                # Les routes sont souvent posées par une méthode maison : elle reçoit les services relayés.
                for n in (n for a in args for n in _walk(a) if n.type == "identifier"):
                    if (target := self.variables.get(_text(n, self.raw))) and self.resources[target]["kind"] == "project":
                        self._link(current, target, call, optional)
        if declared is not None and current:
            self.variables[_text(declared.named_children[0], self.raw)] = current


def _application_of(row: Mapping[str, Any], folder: str, applications: Sequence[Mapping[str, Any]]) -> str | None:
    """L'application du dépôt que désigne un projet de l'AppHost, par son dossier ou par le nom généré ``Projects.X_Y``."""
    if row.get("folder"):
        parts: list[str] = [] if folder == "." else folder.split("/")
        for p in PurePosixPath(str(row["folder"]).replace("\\", "/")).parts:
            if p == "..":
                parts = parts[:-1]
            elif p != ".":
                parts.append(p)
        path = "/".join(parts)
        if path.endswith("proj"):
            path = PurePosixPath(path).parent.as_posix()
        return next((str(a["name"]) for a in applications if str(a.get("path")) == path), None)
    if row.get("project"):
        found = [str(a["name"]) for a in applications if re.sub(r"\W", "_", PurePosixPath(str(a.get("entry_manifest") or a["name"])).stem) == row["project"]
                 or re.sub(r"\W", "_", str(a["name"])) == row["project"]]
        return found[0] if len(found) == 1 else None
    return None


def read_app_host(root: Path, applications: Sequence[Mapping[str, Any]] | None = None, extra_excludes: Sequence[str] = ()) -> dict[str, Any] | None:
    """``{path, hosting, resources, links}`` du premier AppHost du dépôt, ou ``None``.

    ``resources`` : ``{nom: {kind, engine, server, image, tag, external, optional, line, application}}``.
    ``links`` : ``[{source, target, line, key, optional, auth}]`` entre noms de ressources.
    ``applications`` : celles de ``topology`` ; lues ici si l'appelant ne les a pas.
    """
    root = root.resolve()
    for f in iter_audit_files(root, extra_excludes=extra_excludes):
        rel = f.relative_to(root).as_posix()
        if f.suffix.lower() != ".cs" or is_test_path(rel):
            continue
        raw = f.read_bytes()
        if b"DistributedApplication.CreateBuilder" not in raw:
            continue
        host = _Host(raw, rel)
        for statement, optional in _statements(Parser(_LANG).parse(raw).root_node):
            host.read(statement, optional)
        if not host.resources:
            continue
        if applications is None:
            from .topology import discover_project_topology

            applications = discover_project_topology(source_path=root, extra_excludes=extra_excludes).get("applications") or []
        folder = PurePosixPath(rel).parent.as_posix()
        for row in host.resources.values():
            row["application"] = _application_of(row, folder, applications) if row["kind"] == "project" else None
        seen: dict[tuple[str, str], dict[str, Any]] = {}
        for x in host.links:
            x["auth"] = bool(x["key"] and _TOKEN_KEY_RE.search(x["key"])) or host.resources[x["target"]]["kind"] == "identity"
            kept = seen.setdefault((x["source"], x["target"]), x)
            kept["optional"] = kept["optional"] and x["optional"]
            kept["auth"] = kept["auth"] and x["auth"]
        return {"path": rel, "hosting": host.hosting, "resources": host.resources, "links": list(seen.values())}
    return None


def project_links(host: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Appels entre applications du dépôt que l'AppHost déclare : ``[{source, target, line, auth}]``. Une passerelle sans projet garde son nom."""
    rows = host["resources"]
    name = {n: r["application"] or (n if r["kind"] == "gateway" else None) for n, r in rows.items()}
    return [{"source": name[x["source"]], "target": name[x["target"]], "line": x["line"], "auth": x["auth"]}
            for x in host["links"] if name[x["source"]] and name[x["target"]] and not x["optional"]]


def databases(host: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Bases logiques et caches : ``[{name, engine, line, users}]``. Un serveur qui porte des bases nommées ne compte pas en plus d'elles."""
    rows = host["resources"]
    servers = {r.get("server") for r in rows.values()}
    return [{"name": n, "engine": r["engine"], "line": r["line"],
             "users": list(dict.fromkeys(rows[x["source"]]["application"] for x in host["links"]
                                         if x["target"] == n and rows[x["source"]].get("application") and not x["optional"]))}
            for n, r in rows.items() if r["kind"] == "database" and not r["optional"] and n not in servers]


__all__ = ["databases", "project_links", "read_app_host"]
