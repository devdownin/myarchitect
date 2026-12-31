"""Reverse engineering de l'architecture existante et génération de diagrammes Mermaid."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from contextlib import nullcontext
from pathlib import Path, PurePosixPath
import json
import re
import shutil
import subprocess
from typing import Any

from myarchitec.common.exclusions import iter_audit_files
from myarchitec.common.models import SourceDescriptor, SourceKind
from myarchitec.common.workspace import IsolatedWorkspace, prepare_output_dir, resolve_source
from myarchitec.common.scan_cache import digest, remember, tree_digest

from .aspire import read_app_host
from .db_access import split_declared
from .dependencies import extract_dependency_graph
from .diagram_renderer import (
    render_containers_diagram,
    render_context_diagram,
    render_dependency_graph,
)
from .inventory import collect_repository_inventory
from .kafka_flow import extract_kafka_flow
from .sequence import extract_critical_sequences

JAVA_ENTRY_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("rest_controller", re.compile(r"@(?:RestController|Controller)\b")),
    ("http_endpoint", re.compile(r"@(?:Get|Post|Put|Delete|Patch|Request)Mapping\s*(?:\(([^)]*)\))?")),
    ("kafka_listener", re.compile(r"@KafkaListener\s*\(([^)]*)\)")),
    ("rabbit_listener", re.compile(r"@RabbitListener\s*\(([^)]*)\)")),
    ("jms_listener", re.compile(r"@JmsListener\s*\(([^)]*)\)")),
    ("scheduled_job", re.compile(r"@Scheduled\s*\(([^)]*)\)")),
    ("cli_runner", re.compile(r"\bimplements\s+[^{]*\bCommandLineRunner\b")),
]

DOTNET_ENTRY_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("rest_controller", re.compile(r"\[ApiController\]|\bclass\s+\w+\s*:\s*Controller(?:Base)?\b")),
    ("http_endpoint", re.compile(r"\[(?:Http(?:Get|Post|Put|Delete|Patch)|Route)\s*(?:\(([^)]*)\))?\]")),
    ("minimal_api", re.compile(r"\.Map(?:Get|Post|Put|Delete|Patch)\s*\(\s*([^,\n]+)")),
    ("background_worker", re.compile(r"\bclass\s+\w+\s*:\s*(?:BackgroundService|IHostedService)\b")),
    ("messaging_consumer", re.compile(r"\bIConsumer<([^>]+)>")),
]

OUTBOUND_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("http_client", re.compile(r"\b(?:RestTemplate|WebClient|RestClient|FeignClient|HttpClient|IHttpClientFactory|Refit)\b")),
    ("kafka_producer", re.compile(r"\b(?:KafkaTemplate|KafkaProducer|IProducer<|MassTransit|IPublishEndpoint)\b")),
    ("jpa_repository", re.compile(r"\b(?:JpaRepository|CrudRepository|EntityManager|JdbcTemplate|DbContext)\b")),
    ("cache_client", re.compile(r"\b(?:RedisTemplate|StringRedisTemplate|IConnectionMultiplexer|IDistributedCache|@Cacheable)\b")),
]

# Un projet de test, ou celui qui lance les autres en local (Aspire), n'est pas un morceau de l'application.
SIDE_MODULE_RE = re.compile(r"(?:^|[._-])[Tt]ests?(?:$|[._-])|[a-z]Tests?$|\.AppHost$")

LAYER_KEYWORDS: dict[str, tuple[str, ...]] = {
    "presentation": ("controller", "controllers", "api", "web", "rest", "endpoints", "presentation"),
    "application": ("service", "services", "application", "usecase", "usecases", "handler", "handlers"),
    "domain": ("domain", "model", "models", "entity", "entities", "core", "aggregate"),
    "infrastructure": ("infra", "infrastructure", "repository", "repositories", "persistence", "adapter", "adapters", "client"),
    "messaging": ("messaging", "kafka", "rabbit", "events", "consumer", "producer", "listeners"),
    "config": ("config", "configuration", "security"),
}


def _safe_id(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_]", "_", value)
    if not cleaned or cleaned[0].isdigit():
        return f"n_{cleaned}"
    return cleaned


def _infer_layer(rel_posix: str) -> str | None:
    parts = [p.lower() for p in Path(rel_posix).parts[:-1]]
    for layer, keywords in LAYER_KEYWORDS.items():
        if any(kw in parts for kw in keywords):
            return layer
    return None


def _derive_project_label(descriptor: SourceDescriptor, inventory: dict[str, Any]) -> str:
    """Déduit un nom lisible de projet sans jamais exposer le nom d'un dossier temporaire."""
    if descriptor.kind == SourceKind.GIT_REMOTE:
        raw = str(descriptor.location).strip().rstrip("/")
        tail = raw.rsplit("/", 1)[-1].rsplit(":", 1)[-1]
        if tail.endswith(".git"):
            tail = tail[:-4]
        if tail:
            return tail

    loc_name = Path(descriptor.resolved_root or descriptor.location).name
    if loc_name.endswith("-audit-src") or loc_name.startswith(("tmp", "myarchitec-")):
        loc_base = Path(str(descriptor.location).rstrip("/\\")).name
        if loc_base and not loc_base.endswith("-audit-src") and not loc_base.startswith(("tmp", "myarchitec-")):
            return loc_base
        modules = inventory.get("modules") or []
        if modules and modules[0].get("name"):
            return str(modules[0]["name"])
    return loc_name or "Projet"


def _find_symbol_near(lines: list[str], idx: int) -> str | None:
    for lookahead in range(idx, min(idx + 6, len(lines))):
        m = re.search(r"\b(?:class|interface|record|enum)\s+([A-Za-z_][A-Za-z0-9_]*)", lines[lookahead])
        if m:
            return m.group(1)
        m_fn = re.search(r"\b([A-Za-z_][A-Za-z0-9_]*)\s*\(", lines[lookahead])
        if m_fn and not lines[lookahead].lstrip().startswith(("@", "[")):
            return m_fn.group(1)
    return None


def _scan_layers(root_path: Path, extra_excludes: Sequence[str]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], Counter[str], list[dict[str, Any]]]:
    """Points d'entrée, appels sortants, couches et fuites de couches, ligne par ligne."""
    entry_points: list[dict[str, Any]] = []
    outbound_integrations: list[dict[str, Any]] = []
    layer_counts: Counter[str] = Counter()
    layer_leaks: list[dict[str, Any]] = []
    for path in iter_audit_files(root_path, extra_excludes=extra_excludes):
        suffix = path.suffix.lower()
        if suffix not in (".java", ".kt", ".cs"):
            continue
        rel_posix = path.relative_to(root_path).as_posix()
        text = path.read_text(encoding="utf-8", errors="replace")
        lines = text.splitlines()

        layer = _infer_layer(rel_posix)
        if layer:
            layer_counts[layer] += 1

        # Fuites de couches simples (indices factuels)
        if layer == "domain" and re.search(
            r"org\.springframework|jakarta\.persistence|javax\.persistence|Microsoft\.EntityFrameworkCore|Microsoft\.AspNetCore",
            text,
        ):
            layer_leaks.append(
                {
                    "path": rel_posix,
                    "kind": "domain_depends_on_framework_or_orm",
                    "detail": "Le package/dossier domaine importe un framework web ou ORM.",
                }
            )
        if layer == "presentation" and re.search(r"Repository\b|DbContext\b|@Entity\b", text):
            layer_leaks.append(
                {
                    "path": rel_posix,
                    "kind": "controller_references_persistence",
                    "detail": "Un contrôleur/endpoint référence un repository, DbContext ou @Entity.",
                }
            )

        patterns = DOTNET_ENTRY_PATTERNS if suffix == ".cs" else JAVA_ENTRY_PATTERNS
        for idx, line in enumerate(lines, start=1):
            for kind, pat in patterns:
                m = pat.search(line)
                if m:
                    detail = m.group(1).strip() if m.lastindex and m.group(1) else None
                    entry_points.append(
                        {
                            "path": rel_posix,
                            "line": idx,
                            "kind": kind,
                            "symbol": _find_symbol_near(lines, idx - 1),
                            "detail": detail,
                        }
                    )
            for out_kind, out_pat in OUTBOUND_PATTERNS:
                if out_pat.search(line):
                    outbound_integrations.append(
                        {
                            "path": rel_posix,
                            "line": idx,
                            "kind": out_kind,
                            "symbol": _find_symbol_near(lines, idx - 1),
                        }
                    )
    return entry_points, outbound_integrations, layer_counts, layer_leaks


def _module_dirs(inventory: dict[str, Any]) -> dict[str, str]:
    """Dossier de chaque module, lu dans l'inventaire. Le nom vient du manifeste."""
    out: dict[str, str] = {}
    for kind in ("maven", "gradle", "dotnet_projects", "node"):
        for m in inventory.get("modules", {}).get(kind, []):
            if m.get("name") and m.get("path"):
                out.setdefault(str(m["name"]), str(PurePosixPath(m["path"]).parent))
    return out


def _drawn_modules(inventory: dict[str, Any], nodes: list[str], edges: list[dict[str, str]]) -> tuple[list[str], list[dict[str, str]]]:
    """Un dossier qui porte deux manifestes (Maven et Gradle) est un seul module, dessiné une fois sous le nom Maven."""
    dirs = _module_dirs(inventory)
    first: dict[str, str] = {}
    for name, folder in dirs.items():
        if name in nodes:
            first.setdefault(folder, name)
    alias = {n: first.get(dirs.get(n, ""), n) for n in nodes}
    pairs = dict.fromkeys((alias[e["from"]], alias[e["to"]]) for e in edges if e["from"] in alias and e["to"] in alias)
    # Un POM parent réunit les modules sans rien exécuter : sans lien, sa boîte se lirait comme un service de plus.
    gathers = {str(m.get("artifact_id") or m.get("name")) for m in (inventory.get("modules") or {}).get("maven") or [] if m.get("submodules")}
    linked = {n for p in pairs for n in p}
    drawn = [n for n in dict.fromkeys(alias.values()) if n not in gathers or n in linked]
    return drawn or list(dict.fromkeys(alias.values())), [{"from": a, "to": b} for a, b in pairs if a != b]


def _module_owners(inventory: dict[str, Any], modules: list[str]) -> dict[str, list[str]]:
    """Modules dont un fichier cite chaque base ou broker. Un fichier appartient au module le plus profond qui le contient.

    Un module qui en contient d'autres n'est retenu que si aucun d'eux n'est cité : sa preuve est souvent un fichier commun.
    """
    dirs = _module_dirs(inventory)
    parts = {m: () if dirs[m] == "." else PurePosixPath(dirs[m]).parts for m in modules if m in dirs}
    parents = {m for m, p in parts.items() if any(o != m and q != p and q[: len(p)] == p for o, q in parts.items())}
    out: dict[str, list[str]] = {}
    for item in [*inventory.get("datastores", []), *inventory.get("brokers", [])]:
        users: set[str] = set()
        for f in item.get("evidence_files", []):
            path = PurePosixPath(f).parts
            inside = [m for m, p in parts.items() if path[: len(p)] == p]
            depth = max((len(parts[m]) for m in inside), default=0)
            users |= {m for m in inside if len(parts[m]) == depth}
        users = users - parents or users
        if parents and users <= parents:
            users = set()  # fichier commun (Compose, Helm) : il ne dit pas quel module s'en sert
        out[item["name"]] = [m for m in modules if m in users] if len(modules) > 1 else modules[:1] or ["app"]
    return out


def _proven_owners(root: Path, inventory: dict[str, Any], owners: dict[str, list[str]], edges: list[dict[str, str]],
                   extra_excludes: Sequence[str]) -> dict[str, list[str]]:
    """Retire les modules qui déclarent une base sans s'en servir, quand un autre s'en sert vraiment : un pilote laissé dans un manifeste,
    ou l'AppHost Aspire, qui lance la base pour les autres. Même règle que le DAT et le DEX."""
    dirs = _module_dirs(inventory)
    needs: dict[str, set[str]] = {}
    for e in edges:
        needs.setdefault(e["from"], set()).add(e["to"])

    def libraries(module: str) -> list[Path]:
        seen: set[str] = set()
        todo = [module]
        while todo:
            todo += (new := needs.get(todo.pop(), set()) - seen - {module})
            seen |= new
        return [root / dirs[m] for m in sorted(seen) if m in dirs]

    host = read_app_host(root, None, extra_excludes) if any(len(v) > 1 for v in owners.values()) else None
    launcher = {m for m, d in dirs.items() if host and str(host["path"]).startswith(f"{d}/")}
    stores = {str(d["name"]) for d in inventory.get("datastores", [])}
    out = {}
    for name, users in owners.items():
        kept = [m for m in users if m not in launcher] or users
        if name in stores and len(kept) > 1 and all(dirs.get(m) not in (None, ".") for m in kept):
            kept = [m for m in kept if split_declared(root / dirs[m], [name], extra_excludes, libraries(m))[0]] or kept
        out[name] = kept
    return out


def _forget_previous_sequences(out: Path, diagrams_dir: Path, slugs: list[str]) -> None:
    """Retire les séquences que l'outil avait dessinées et ne retient plus. Celles d'un auditeur ne sont pas touchées."""
    listing = out / "work" / "generated-sequences.json"
    try:
        old = json.loads(listing.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        old = []
    for slug in old if isinstance(old, list) else []:
        if slug not in slugs and re.fullmatch(r"[a-z0-9-]+", str(slug)):
            for suffix in (".mmd", ".png", ".svg"):
                (diagrams_dir / f"sequence-{slug}{suffix}").unlink(missing_ok=True)
    listing.write_text(json.dumps(slugs), encoding="utf-8")


def build_architecture_map(
    source_path: str | Path,
    ref: str | None = None,
    output_dir: str | Path | None = None,
    render_png: bool = False,
    extra_excludes: Sequence[str] = (),
) -> dict[str, Any]:
    """Reconstitue les composants, points d'entrée, flux sortants et diagrammes Mermaid."""
    descriptor = resolve_source(source_path, ref=ref, extra_excludes=extra_excludes)
    inventory = collect_repository_inventory(
        source_path, ref=ref, extra_excludes=extra_excludes, include_git_hotspots=False
    )
    dep_graph = extract_dependency_graph(
        source_path, ref=ref, granularity="both", extra_excludes=extra_excludes
    )

    use_isolated = descriptor.kind == SourceKind.GIT_REMOTE or (
        ref is not None and descriptor.kind == SourceKind.GIT_LOCAL
    )
    ctx = (
        IsolatedWorkspace(descriptor, extra_excludes=extra_excludes)
        if use_isolated
        else nullcontext(Path(descriptor.resolved_root))
    )

    with ctx as root:
        root_path = Path(root)
        content = tree_digest(root_path, extra_excludes)
        entry_points, outbound_integrations, layer_counts, layer_leaks = remember(
            digest("layers", content), lambda: _scan_layers(root_path, extra_excludes))
        critical_flows = remember(digest("critical-sequences", content),
                                  lambda: extract_critical_sequences(root_path, extra_excludes=extra_excludes))
        module_graph = dep_graph.get("module_graph", {})
        module_nodes: list[str] = module_graph.get("nodes", [])
        module_edges: list[dict[str, str]] = module_graph.get("edges", [])
        drawn_nodes, drawn_edges = _drawn_modules(inventory, module_nodes, module_edges)
        owners = _proven_owners(root_path, inventory, _module_owners(inventory, drawn_nodes), drawn_edges, extra_excludes)

    # Inférence prudente du style architectural
    delivered = [n for n in module_nodes if not SIDE_MODULE_RE.search(n)]
    if len(delivered) > 1:
        style_hypothesis = f"Système multi-modules ({len(delivered)} modules, tests exclus)"
    elif any(f["name"] in ("Spring Boot", "ASP.NET Core") for f in inventory.get("frameworks", [])):
        style_hypothesis = "Service/application web en couches"
    else:
        style_hypothesis = "Application logicielle (style à confirmer par lecture métier)"

    # Génération context.mmd
    project_label = _derive_project_label(descriptor, inventory)
    ctx_lines = [
        "flowchart LR",
        '    Clients["Clients / Consommateurs API"] -.-> System',
        f'    System["{project_label}"]',
    ]
    for ds in inventory.get("datastores", []):
        ds_id = _safe_id(f"ds_{ds['name']}")
        ctx_lines.append(f'    {ds_id}[("{ds["name"]}")]')
        ctx_lines.append(f"    System --> {ds_id}")
    for br in inventory.get("brokers", []):
        br_id = _safe_id(f"br_{br['name']}")
        ctx_lines.append(f'    {br_id}[["{br["name"]}"]]')
        ctx_lines.append(f"    System --> {br_id}")
    if any(o["kind"] == "http_client" for o in outbound_integrations):
        ctx_lines.append('    ExtHTTP["Services externes HTTP"]')
        ctx_lines.append("    System -.-> ExtHTTP")
    context_mmd = "\n".join(ctx_lines) + "\n"

    # Génération containers.mmd
    cnt_lines = ["flowchart TD"]
    if drawn_nodes:
        for mod in drawn_nodes:
            cnt_lines.append(f'    {_safe_id(mod)}["{mod}"]')
        for edge in drawn_edges:
            cnt_lines.append(f"    {_safe_id(edge['from'])} --> {_safe_id(edge['to'])}")
    else:
        cnt_lines.append(f'    app["{project_label}"]')

    for ds in inventory.get("datastores", []):
        ds_id = _safe_id(f"ds_{ds['name']}")
        cnt_lines.append(f'    {ds_id}[("{ds["name"]}")]')
        cnt_lines += [f"    {_safe_id(m) if drawn_nodes else 'app'} --> {ds_id}" for m in owners.get(ds["name"], [])]
    for br in inventory.get("brokers", []):
        br_id = _safe_id(f"br_{br['name']}")
        cnt_lines.append(f'    {br_id}[["{br["name"]}"]]')
        cnt_lines += [f"    {_safe_id(m) if drawn_nodes else 'app'} --> {br_id}" for m in owners.get(br["name"], [])]
    containers_mmd = "\n".join(cnt_lines) + "\n"

    artifacts: dict[str, Any] = {"mmd_files": [], "png_files": [], "svg_files": [], "limitations": []}
    if output_dir is not None:
        out = prepare_output_dir(
            Path(output_dir),
            source_root=Path(descriptor.resolved_root) if descriptor.resolved_root else None,
        )
        diagrams_dir = out / "evidence" / "diagrams"
        diagrams_dir.mkdir(parents=True, exist_ok=True)
        context_path = diagrams_dir / "context.mmd"
        containers_path = diagrams_dir / "containers.mmd"
        context_path.write_text(context_mmd, encoding="utf-8")
        containers_path.write_text(containers_mmd, encoding="utf-8")
        artifacts["mmd_files"] = [str(context_path), str(containers_path)]
        _forget_previous_sequences(out, diagrams_dir, [flow["slug"] for flow in critical_flows])
        for flow in critical_flows:
            seq_mmd = diagrams_dir / f"sequence-{flow['slug']}.mmd"
            seq_mmd.write_text(flow["mermaid"], encoding="utf-8")
            artifacts["mmd_files"].append(str(seq_mmd))

        if render_png:
            mmdc = shutil.which("mmdc")
            mmdc_ok = False
            if mmdc:
                all_ok = True
                for mmd_file in (context_path, containers_path):
                    png_file = mmd_file.with_suffix(".png")
                    proc = subprocess.run(
                        [mmdc, "-i", str(mmd_file), "-o", str(png_file), "-s", "2"],
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        check=False,
                    )
                    if proc.returncode == 0 and png_file.exists():
                        artifacts["png_files"].append(str(png_file))
                    else:
                        all_ok = False
                        artifacts["limitations"].append(
                            f"Échec du rendu PNG via mmdc pour {mmd_file.name}: {proc.stderr.strip()}"
                        )
                mmdc_ok = all_ok
                if mmdc_ok:
                    artifacts["renderer"] = "mmdc"

            # Le SVG est la version écran, pour les pages HTML : texte net, et couleurs qui suivent le mode sombre.
            for suffix, key in ((".png", "png_files"), (".svg", "svg_files")):
                if not mmdc_ok:
                    artifacts[key] += [
                        str(render_context_diagram(
                            project_name=project_label,
                            datastores=inventory.get("datastores", []),
                            brokers=inventory.get("brokers", []),
                            has_external_http=any(o["kind"] == "http_client" for o in outbound_integrations),
                            output_path=diagrams_dir / f"context{suffix}",
                        )),
                        str(render_containers_diagram(
                            module_nodes=drawn_nodes or [project_label],
                            module_edges=drawn_edges,
                            module_cycles=module_graph.get("cycles", []),
                            datastores=inventory.get("datastores", []),
                            brokers=inventory.get("brokers", []),
                            owners=owners if drawn_nodes else {k: [project_label] for k in owners},
                            output_path=diagrams_dir / f"containers{suffix}",
                        )),
                    ]
                    artifacts["renderer"] = "native_matplotlib"

                # Toujours générer le graphe de dépendances analytique (packages ou modules)
                pkg_graph = dep_graph.get("package_graph", {})
                target_graph = pkg_graph if pkg_graph.get("nodes") else module_graph
                dep = render_dependency_graph(
                    nodes=target_graph.get("nodes", []),
                    edges=target_graph.get("edges", []),
                    cycles=target_graph.get("cycles", []),
                    metrics=target_graph.get("metrics", []),
                    output_path=diagrams_dir / f"dependency-graph{suffix}",
                )
                if dep is not None:
                    artifacts[key].append(str(dep))

                for flow in critical_flows:
                    # Même dessin que le DAA : la boîte s'adapte au nom, qui n'est jamais tronqué.
                    from myarchitec.daa.figures import render_figure

                    for fig in render_figure(flow["mermaid"], diagrams_dir / f"sequence-{flow['slug']}{suffix}"):
                        artifacts[key].append(str(fig.path))

    # Flux Kafka : lus dans le code, pas déduits du manifeste — un module peut employer spring-kafka
    # par un parent ou une BOM que l'inventaire ne voit pas. Sans aucun échange, ni fichier ni section.
    kafka_flow: dict[str, Any] | None = None
    try:
        kafka_flow = extract_kafka_flow(
            source_path,
            ref=ref,
            extra_excludes=extra_excludes,
            output_dir=output_dir,
            render_png=render_png,
            write_if_empty=False,
        )
    except Exception as exc:  # le graphe ne doit pas faire tomber la cartographie
        artifacts.setdefault("limitations", []).append(f"Graphe des flux Kafka non produit : {exc}")
    if kafka_flow is not None and not kafka_flow["has_kafka"]:
        kafka_flow = None
    if kafka_flow is not None:
        flow_artifacts = kafka_flow.pop("artifacts", {})
        artifacts["mmd_files"].extend(flow_artifacts.get("mmd_files", []))
        artifacts["png_files"].extend(flow_artifacts.get("png_files", []))
        if flow_artifacts.get("json_files"):
            artifacts["json_files"] = flow_artifacts["json_files"]

    return {
        "source": descriptor.model_dump(mode="json"),
        "architectural_style_observation": style_hypothesis,
        "layers_distribution": dict(sorted(layer_counts.items())),
        "layer_leak_signals": layer_leaks,
        "entry_points": entry_points,
        "outbound_integrations": outbound_integrations,
        "datastores": inventory.get("datastores", []),
        "brokers": inventory.get("brokers", []),
        "modules": module_nodes,
        "critical_flows": critical_flows,
        "diagrams_mermaid": {
            "context": context_mmd,
            "containers": containers_mmd,
            "sequences": {flow["slug"]: flow["mermaid"] for flow in critical_flows},
            **({"kafka_flow": kafka_flow["mermaid"]} if kafka_flow else {}),
        },
        "kafka_flow": kafka_flow,
        "artifacts": artifacts,
    }
