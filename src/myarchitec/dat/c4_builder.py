"""Constructeur et validateur de diagrammes C4 Mermaid pour le DAT Argos Architect.

Règles de modélisation (Section 3.3) :
- Niveaux supportés : Context, Container, et Component (uniquement si la décomposition est fiable).
- OIDC ou Ingress ne prouvent jamais un acteur humain métier : créés comme nœuds techniques
  (`external_system` / `container`) avec statut `DECLARED`/`INFERRED`, jamais comme `person` confirmé.
- Frontières explicites (`subgraph`), identifiants uniques sanitisés, relations confirmées (`-->`)
  distinguées des relations inférées (`-.->`).
- Légende obligatoire dans chaque diagramme (`DECLARED`, `OBSERVED`, `INFERRED`, `TO_CONFIRM`).
- Validation syntaxique Mermaid bloquante avant publication.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
import html
from pathlib import Path
import re
import tempfile
from typing import Any

from .models import C4DiagramSpec, C4Element, C4Relation

_ID_CLEAN_RE = re.compile(r"[^A-Za-z0-9_]+")
_RESERVED_IDS = frozenset({"end", "subgraph", "graph", "flowchart", "class", "classdef", "style", "click"})


def sanitize_mermaid_id(raw: str, used: set[str] | None = None) -> str:
    cleaned = _ID_CLEAN_RE.sub("_", raw.strip()).strip("_")
    if not cleaned or cleaned[0].isdigit():
        cleaned = f"n_{cleaned or 'node'}"
    if cleaned.lower() in _RESERVED_IDS:
        cleaned = f"{cleaned}_node"
    if used is None:
        return cleaned
    candidate = cleaned
    seq = 2
    while candidate in used:
        candidate = f"{cleaned}_{seq}"
        seq += 1
    used.add(candidate)
    return candidate


def _safe_label(text: str) -> str:
    return text.replace('"', "'").replace("\r", " ").replace("\n", " ").strip()


def _node_shape(el: C4Element) -> str:
    tech = f" / {el.technology}" if el.technology else ""
    label = _safe_label(f"{el.name}{tech} [{el.status}]")
    if el.kind == "database":
        return f'{el.id}[("{label}")]'
    if el.kind == "broker":
        return f'{el.id}{{{{"{label}"}}}}'
    if el.kind == "person":
        return f'{el.id}(["{label}"])'
    return f'{el.id}["{label}"]'


def _class_for_status(status: str) -> str:
    mapping = {
        "DECLARED": "stDeclared",
        "OBSERVED": "stObserved",
        "INFERRED": "stInferred",
        "TO_CONFIRM": "stConfirm",
    }
    return mapping.get(status, "stInferred")


def render_c4_mermaid(spec: C4DiagramSpec) -> str:
    """Rend un diagramme C4 structuré en flowchart Mermaid avec frontières et légende."""
    lines: list[str] = ["flowchart LR"]

    grouped: dict[str, list[C4Element]] = {}
    ungrouped: list[C4Element] = []
    for el in spec.elements:
        if el.boundary:
            grouped.setdefault(el.boundary, []).append(el)
        else:
            ungrouped.append(el)

    for el in ungrouped:
        lines.append(f"    {_node_shape(el)}:::{_class_for_status(el.status)}")

    used_sg: set[str] = {el.id for el in spec.elements}
    for boundary, members in grouped.items():
        sg_id = sanitize_mermaid_id(f"sg_{boundary}", used_sg)
        lines.append(f'    subgraph {sg_id}["{_safe_label(boundary)}"]')
        for el in members:
            lines.append(f"        {_node_shape(el)}:::{_class_for_status(el.status)}")
        lines.append("    end")

    for rel in spec.relations:
        proto = f" ({rel.protocol})" if rel.protocol else ""
        lbl = _safe_label(f"{rel.label}{proto} [{rel.status}]")
        arrow = "-->" if rel.status in ("DECLARED", "OBSERVED") else "-.->"
        lines.append(f'    {rel.source_id} {arrow}|"{lbl}"| {rel.target_id}')

    # Légende obligatoire
    lines.extend(
        [
            '    subgraph sg_legend["Légende statuts (--> confirmé / -.-> inféré)"]',
            '        leg_decl["DECLARED : déclaré Git/IaC"]:::stDeclared',
            '        leg_obs["OBSERVED : observé environnement"]:::stObserved',
            '        leg_inf["INFERRED : déduit analyse statique"]:::stInferred',
            '        leg_conf["TO_CONFIRM : à valider humainement"]:::stConfirm',
            "    end",
            "    classDef stDeclared fill:#DCFCE7,stroke:#166534,color:#14532D",
            "    classDef stObserved fill:#DBEAFE,stroke:#1D4ED8,color:#1E3A8A",
            "    classDef stInferred fill:#FEF3C7,stroke:#B45309,color:#78350F",
            "    classDef stConfirm fill:#F1F5F9,stroke:#64748B,stroke-dasharray: 4 3,color:#334155",
        ]
    )
    return "\n".join(lines)


def validate_mermaid_diagram(code: str) -> list[str]:
    """Valide syntaxiquement un diagramme Mermaid C4 avant publication."""
    errors: list[str] = []
    lines = [ln.strip() for ln in code.splitlines() if ln.strip()]
    if not lines:
        return ["Diagramme Mermaid vide."]
    if not lines[0].startswith(("flowchart ", "graph ")):
        errors.append(f"En-tête Mermaid invalide : '{lines[0]}'.")

    sg_depth = 0
    declared_ids: set[str] = set()
    dup_ids: set[str] = set()
    node_decl_re = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s*(?:\[\"|\[?\(\"|\(\[\"|\"|\{\{)")
    rel_re = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s*(?:-->|-\.->)\s*\|\"[^\"]*\"\|\s*([A-Za-z_][A-Za-z0-9_]*)$")

    referenced_rel_nodes: list[tuple[str, str]] = []
    for idx, ln in enumerate(lines[1:], start=2):
        if ln.startswith("subgraph "):
            sg_depth += 1
            continue
        if ln == "end":
            sg_depth -= 1
            if sg_depth < 0:
                errors.append(f"Ligne {idx} : 'end' sans 'subgraph' correspondant.")
            continue
        if ln.startswith(("classDef ", "%%")):
            continue
        rm = rel_re.match(ln)
        if rm:
            referenced_rel_nodes.append((rm.group(1), rm.group(2)))
            continue
        nm = node_decl_re.match(ln)
        if nm:
            nid = nm.group(1)
            if nid in declared_ids:
                dup_ids.add(nid)
            declared_ids.add(nid)
        else:
            errors.append(f"Ligne {idx} non reconnue dans le diagramme Mermaid : '{ln[:80]}'.")

    if sg_depth != 0:
        errors.append(f"Déséquilibre subgraph/end (profondeur finale={sg_depth}).")
    if dup_ids:
        errors.append(f"Identifiants Mermaid dupliqués : {', '.join(sorted(dup_ids))}.")
    if "sg_legend" not in code:
        errors.append("Légende obligatoire absente du diagramme C4.")
    for src, dst in referenced_rel_nodes:
        if src not in declared_ids:
            errors.append(f"Relation référence un nœud source non déclaré : '{src}'.")
        if dst not in declared_ids:
            errors.append(f"Relation référence un nœud cible non déclaré : '{dst}'.")
    return errors


def build_c4_diagrams(
    *,
    component_id: str,
    component_name: str,
    system_name: str | None,
    identity_declared: bool,
    containers: list[dict[str, object]],
    datastores: list[str],
    brokers: list[str],
    external_systems: list[tuple[str, str, str]],  # (name, tech, status)
    modules_for_components: list[str],
    ingress: str | None = None,
    identity_provider: tuple[str, str] | None = None,
    shared_brokers: Sequence[str] = (),
    databases: Sequence[Mapping[str, Any]] = (),
    absent: Collection[str] = (),
    context_notes: Sequence[str] = (),
    container_notes: Sequence[str] = (),
    module_links: Sequence[tuple[str, str]] = (),
    service_links: Sequence[dict[str, Any]] = (),
    external_callers: Mapping[str, Sequence[str]] | None = None,
) -> list[C4DiagramSpec]:
    """Construit et valide les 3 niveaux C4 (Context, Container, Component conditionnel).

    ``ingress``, ``identity_provider`` et ``shared_brokers`` : voisins lus dans le dépôt ; rien n'est dessiné sans eux.
    ``databases`` : bases logiques ``{name, engine, users}`` ; elles remplacent leur moteur, que l'appelant retire de ``datastores``.
    ``absent`` : blocs et moteurs que le déploiement décrit ne lance pas ; ils restent dessinés, à confirmer.
    """
    diagrams: list[C4DiagramSpec] = []

    # 1. C4 Context
    ctx_used: set[str] = set()
    sys_id = sanitize_mermaid_id(component_id, ctx_used)
    ctx_elements: list[C4Element] = [
        C4Element(
            id=sys_id,
            name=component_name,
            kind="system",
            technology=system_name or "Système applicatif",
            boundary=system_name or "Périmètre applicatif",
            status="DECLARED" if identity_declared else "INFERRED",
        )
    ]
    ctx_relations: list[C4Relation] = []

    # Règle 3.3 : OIDC/Ingress ne prouve PAS un acteur humain métier
    actor_id = sanitize_mermaid_id("business_actors", ctx_used)
    ctx_elements.append(
        C4Element(
            id=actor_id,
            name="Acteurs métier (à confirmer)",
            kind="person",
            description="Non déductible de l'Ingress ou OIDC seul",
            status="TO_CONFIRM",
        )
    )
    if ingress:
        gw_id = sanitize_mermaid_id("edge_gateway", ctx_used)
        ctx_elements.append(C4Element(id=gw_id, name=ingress, kind="external_system", technology="Point d'entrée réseau", status="DECLARED"))
        ctx_relations.append(C4Relation(source_id=actor_id, target_id=gw_id, label="Accès supposé", protocol="HTTPS", status="TO_CONFIRM"))
        ctx_relations.append(C4Relation(source_id=gw_id, target_id=sys_id, label="Achemine", protocol="HTTP", status="DECLARED"))
    else:
        ctx_relations.append(
            C4Relation(source_id=actor_id, target_id=sys_id, label="Utilise (à confirmer)", status="TO_CONFIRM")
        )
    if identity_provider:
        idp_name, idp_status = identity_provider
        idp_id = sanitize_mermaid_id("identity_provider", ctx_used)
        ctx_elements.append(C4Element(id=idp_id, name=idp_name, kind="external_system", technology="OIDC / OAuth2", status=idp_status))  # type: ignore[arg-type]
        ctx_relations.append(C4Relation(source_id=sys_id, target_id=idp_id, label="Fait confiance aux jetons de", protocol="OIDC", status=idp_status))  # type: ignore[arg-type]
    for name in shared_brokers:
        bid = sanitize_mermaid_id(f"broker_{name}", ctx_used)
        ctx_elements.append(C4Element(id=bid, name=name, kind="broker", technology="Infrastructure partagée", status="INFERRED"))
        ctx_relations.append(C4Relation(source_id=sys_id, target_id=bid, label="Publie / Consomme", status="INFERRED"))

    for ext_name, ext_tech, ext_status in external_systems[:12]:
        eid = sanitize_mermaid_id(f"ext_{ext_name}", ctx_used)
        st = ext_status if ext_status in ("DECLARED", "OBSERVED", "INFERRED", "TO_CONFIRM") else "INFERRED"
        ctx_elements.append(
            C4Element(id=eid, name=ext_name, kind="external_system", technology=ext_tech, status=st)  # type: ignore[arg-type]
        )
        ctx_relations.append(
            C4Relation(source_id=sys_id, target_id=eid, label="Intégration", protocol=ext_tech, status=st)  # type: ignore[arg-type]
        )

    ctx_spec = C4DiagramSpec(
        level="context",
        title="C4 Niveau 1 — Contexte système",
        elements=ctx_elements,
        relations=ctx_relations,
        notes=list(context_notes),
    )
    ctx_spec.mermaid_code = render_c4_mermaid(ctx_spec)
    ctx_spec.syntax_errors = validate_mermaid_diagram(ctx_spec.mermaid_code)
    ctx_spec.syntax_valid = len(ctx_spec.syntax_errors) == 0
    diagrams.append(ctx_spec)

    # 2. C4 Container
    cnt_used: set[str] = set()
    cnt_elements: list[C4Element] = []
    cnt_relations: list[C4Relation] = []
    boundary_name = f"Système {component_name}"

    app_ids: list[str] = []
    raw_containers = containers or [{"name": component_name, "technology": "Application", "status": "INFERRED"}]
    for c in raw_containers[:14]:
        cid = sanitize_mermaid_id(f"cnt_{c.get('name', 'app')}", cnt_used)
        c_status = str(c.get("status") or "INFERRED")
        if c_status not in ("DECLARED", "OBSERVED", "INFERRED", "TO_CONFIRM"):
            c_status = "INFERRED"
        if c.get("name") in absent:
            c_status = "TO_CONFIRM"
        cnt_elements.append(
            C4Element(
                id=cid,
                name=str(c.get("name") or component_name),
                kind="container",
                technology=str(c.get("technology") or "Service"),
                boundary=boundary_name,
                status=c_status,  # type: ignore[arg-type]
            )
        )
        app_ids.append(cid)

    primary_app = app_ids[0]

    def _users(name: str, key: str) -> list[str]:
        """Conteneurs dont les fichiers citent cette base ou ce broker. Un conteneur unique en est l'usager ; sinon, sans preuve, pas de lien."""
        if len(app_ids) == 1:
            return app_ids
        return [cid for cid, c in zip(app_ids, raw_containers, strict=False) if name in (c.get(key) or [])]

    by_name = {str(c.get("name")): cid for cid, c in reversed(list(zip(app_ids, raw_containers, strict=False)))}
    for link in service_links:
        if link["source"] in by_name and link["target"] in by_name:
            unsure = link["source"] in absent or link["target"] in absent
            cnt_relations.append(
                C4Relation(source_id=by_name[link["source"]], target_id=by_name[link["target"]], label="Appelle",
                           protocol=link["protocol"], status="TO_CONFIRM" if unsure else link.get("status") or "DECLARED")
            )
    for base in databases[:12]:
        db_id = sanitize_mermaid_id(f"db_{base['name']}", cnt_used)
        cnt_elements.append(C4Element(id=db_id, name=str(base["name"]), kind="database", technology=str(base["engine"]), boundary=boundary_name, status="DECLARED"))
        cnt_relations += [C4Relation(source_id=by_name[u], target_id=db_id, label="Lit / Écrit", status="DECLARED") for u in base["users"] if u in by_name]
    for db in datastores[:8]:
        db_id = sanitize_mermaid_id(f"db_{db}", cnt_used)
        cnt_elements.append(
            C4Element(id=db_id, name=db, kind="database", technology="Stockage", boundary=boundary_name, status="TO_CONFIRM" if db in absent else "INFERRED")
        )
        for app_cid in _users(db, "datastores"):
            cnt_relations.append(
                C4Relation(source_id=app_cid, target_id=db_id, label="Lit / Écrit", protocol="SQL/Data", status="TO_CONFIRM" if db in absent else "INFERRED")
            )

    for br in brokers[:6]:
        br_id = sanitize_mermaid_id(f"broker_{br}", cnt_used)
        cnt_elements.append(
            C4Element(id=br_id, name=br, kind="broker", technology="Messaging", boundary="Infrastructure partagée", status="INFERRED")
        )
        for app_cid in _users(br, "brokers"):
            way = str(raw_containers[app_ids.index(app_cid)].get("exchanges") or "Publie / Consomme")
            cnt_relations.append(
                C4Relation(source_id=app_cid, target_id=br_id, label=way, protocol="Async", status="INFERRED")
            )

    for ext_name, ext_tech, ext_status in external_systems[:8]:
        eid = sanitize_mermaid_id(f"ext_{ext_name}", cnt_used)
        st = ext_status if ext_status in ("DECLARED", "OBSERVED", "INFERRED", "TO_CONFIRM") else "INFERRED"
        cnt_elements.append(
            C4Element(id=eid, name=ext_name, kind="external_system", technology=ext_tech, status=st)  # type: ignore[arg-type]
        )
        callers = [by_name[c] for c in (external_callers or {}).get(ext_name, ()) if c in by_name]
        for caller in callers or ([primary_app] if len(app_ids) == 1 else []):
            cnt_relations.append(
                C4Relation(source_id=caller, target_id=eid, label="Appelle", protocol=ext_tech, status=st)  # type: ignore[arg-type]
            )

    cnt_spec = C4DiagramSpec(
        level="container",
        title="C4 Niveau 2 — Conteneurs",
        elements=cnt_elements,
        relations=cnt_relations,
        notes=list(container_notes),
    )
    cnt_spec.mermaid_code = render_c4_mermaid(cnt_spec)
    cnt_spec.syntax_errors = validate_mermaid_diagram(cnt_spec.mermaid_code)
    cnt_spec.syntax_valid = len(cnt_spec.syntax_errors) == 0
    diagrams.append(cnt_spec)

    # 3. C4 Component : les modules partagés et les blocs qui les utilisent. Un bloc déjà au niveau 2 n'y revient que comme usager.
    modules = sorted({m.strip() for m in modules_for_components if m and m.strip()})
    blocks = {str(c.get("name")) for c in raw_containers[:14]}
    shared = [m for m in modules if m not in blocks]
    links = [(a, b) for a, b in module_links if b in shared[:15] and (a in blocks or a in shared[:15])]
    if len(shared) >= 2 or links:
        cmp_used: set[str] = set()
        # Un module que rien ne relie n'apprend rien à côté de ceux qui le sont.
        drawn = [m for m in shared[:15] if not links or any(m in x for x in links)]
        users = [m for m in dict.fromkeys(a for a, _b in links) if m in blocks]
        ids = {m: sanitize_mermaid_id(f"cmp_{m}", cmp_used) for m in [*users, *drawn]}
        cmp_spec = C4DiagramSpec(
            level="component",
            title="C4 Niveau 3 — Composants internes",
            elements=[C4Element(id=ids[m], name=m, kind="container" if m in blocks else "component",
                                technology="Bloc livrable" if m in blocks else "Bibliothèque du dépôt" if links else "Module interne",
                                boundary=f"Conteneur {component_name}", status="DECLARED") for m in ids],
            relations=[C4Relation(source_id=ids[a], target_id=ids[b], label="Utilise", status="DECLARED") for a, b in dict.fromkeys(links)],
        )
        cmp_spec.mermaid_code = render_c4_mermaid(cmp_spec)
        cmp_spec.syntax_errors = validate_mermaid_diagram(cmp_spec.mermaid_code)
        cmp_spec.syntax_valid = len(cmp_spec.syntax_errors) == 0
        diagrams.append(cmp_spec)
    else:
        why = ("Chaque module du dépôt est déjà un bloc du niveau 2." if len(modules) >= 2 else "Moins de 2 modules de build distincts.")
        diagrams.append(
            C4DiagramSpec(
                level="component",
                title="C4 Niveau 3 — Composants internes",
                elements=[],
                relations=[],
                mermaid_code="",
                syntax_valid=True,
                omitted_reason=f"{why} Les composants internes (paquets, dépendances) sont dans le dossier d'architecture applicative (DAA).",
            )
        )

    return diagrams


STATUS_FR = {"DECLARED": "déclaré", "OBSERVED": "observé", "INFERRED": "déduit", "TO_CONFIRM": "à confirmer"}
_KIND_ROLE = {"database": "database", "broker": "topic", "person": "link", "external_system": "link", "edge_gateway": "link", "component": "component"}
C4_LINES = "arrow=Lien déclaré ou observé|soft=Lien déduit ou à confirmer"


def c4_drawing(spec: C4DiagramSpec) -> tuple[list[Any], list[Any], str]:
    """Nœuds, liens et légende d'un diagramme C4, communs au SVG et à Word.

    La couleur dit le rôle ; la provenance se lit dans le trait et dans la note. Une provenance commune à tous les
    éléments et un préfixe commun à tous les services sont dits une seule fois, dans la légende.
    """
    from myarchitec.common.diagram_labels import shared_prefix, shared_services, users_note
    from myarchitec.daa.figures import DiagramEdge, DiagramNode

    known = {e.id for e in spec.elements}
    services = [e for e in spec.elements if e.kind in ("container", "component")]
    prefix = shared_prefix(e.name for e in services)
    label = {e.id: e.name.removeprefix(prefix) if e in services else e.name for e in spec.elements}
    relations = [r for r in spec.relations if {r.source_id, r.target_id} <= known]
    hubs = shared_services([e.id for e in services], [(r.source_id, r.target_id) for r in relations]) if spec.level != "context" else {}
    statuses = {e.status for e in spec.elements}
    common = next(iter(statuses)) if len(statuses) == 1 and len(spec.elements) > 1 else None
    nodes = []
    for e in spec.elements:
        note = [e.technology or "", "" if common or STATUS_FR[e.status] in e.name else STATUS_FR[e.status], users_note(hubs[e.id], len(services) - 1, label) if e.id in hubs else ""]
        attrs = " ".join(f'{k}="{html.escape(v, quote=True)}"' for k, v in (
            ("data-component-id", e.id), ("data-component-name", e.name), ("data-component-kind", e.kind),
            ("data-component-status", e.status), ("tabindex", "0"), ("role", "button"),
            ("aria-label", f"{e.name} ({e.technology or e.kind}, {STATUS_FR[e.status]})")))
        nodes.append(DiagramNode(e.id, label[e.id], " · ".join(x for x in note if x), "platform" if e.id in hubs else _KIND_ROLE.get(e.kind, "app"),
                                 dashed=e.status == "TO_CONFIRM", attrs=attrs,
                                 full=f"{e.name} — {e.technology or e.kind}, {STATUS_FR[e.status]}"))
    edges = [DiagramEdge(r.source_id, r.target_id, r.status not in ("DECLARED", "OBSERVED"), r.source_id)
             for r in relations if r.target_id not in hubs]
    used = {"soft" if e.dashed else "arrow" for e in edges}
    legend = [x for x in C4_LINES.split("|") if x.split("=")[0] in used]
    if common:
        legend.append(f"=Tous les éléments : {STATUS_FR[common]}")
    if prefix:
        legend.append(f"=Préfixe commun retiré : {prefix}")
    return nodes, edges, "|".join(legend)


def render_c4_svg(spec: C4DiagramSpec) -> str:
    """Rend un diagramme C4 en SVG autonome (ni CDN ni script), lisible en mode clair et en mode sombre."""
    if not spec.elements:
        return ""
    from myarchitec.common.visual_theme import page_svg
    from myarchitec.daa.figures import render_diagram

    nodes, edges, legend = c4_drawing(spec)
    with tempfile.TemporaryDirectory() as tmp:
        svg = render_diagram(nodes, edges, Path(tmp) / "c4.svg", legend=legend).path.read_text(encoding="utf-8")
    return page_svg(svg.replace('class="node"', 'class="node c4-node" style="cursor:pointer"'), spec.title, "c4-svg")
