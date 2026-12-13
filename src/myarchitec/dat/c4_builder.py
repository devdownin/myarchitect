"""Constructeur et validateur de diagrammes C4 Mermaid pour le DAT MyArchitect.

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

import re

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
    has_oidc_or_ingress: bool,
    modules_for_components: list[str],
) -> list[C4DiagramSpec]:
    """Construit et valide les 3 niveaux C4 (Context, Container, Component conditionnel)."""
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
    if has_oidc_or_ingress:
        gw_id = sanitize_mermaid_id("edge_gateway_oidc", ctx_used)
        ctx_elements.append(
            C4Element(
                id=gw_id,
                name="Passerelle Ingress / IdP OIDC",
                kind="external_system",
                technology="HTTP / OIDC",
                status="INFERRED",
            )
        )
        ctx_relations.append(
            C4Relation(source_id=actor_id, target_id=gw_id, label="Accès supposé", protocol="HTTPS", status="TO_CONFIRM")
        )
        ctx_relations.append(
            C4Relation(source_id=gw_id, target_id=sys_id, label="Achemine / authentifie", protocol="HTTP/OIDC", status="INFERRED")
        )
    else:
        ctx_relations.append(
            C4Relation(source_id=actor_id, target_id=sys_id, label="Utilise (à confirmer)", status="TO_CONFIRM")
        )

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
    for db in datastores[:8]:
        db_id = sanitize_mermaid_id(f"db_{db}", cnt_used)
        cnt_elements.append(
            C4Element(id=db_id, name=db, kind="database", technology="Stockage", boundary=boundary_name, status="INFERRED")
        )
        cnt_relations.append(
            C4Relation(source_id=primary_app, target_id=db_id, label="Lit / Écrit", protocol="SQL/Data", status="INFERRED")
        )

    for br in brokers[:6]:
        br_id = sanitize_mermaid_id(f"broker_{br}", cnt_used)
        cnt_elements.append(
            C4Element(id=br_id, name=br, kind="broker", technology="Messaging", boundary="Infrastructure partagée", status="INFERRED")
        )
        cnt_relations.append(
            C4Relation(source_id=primary_app, target_id=br_id, label="Publie / Consomme", protocol="Async", status="INFERRED")
        )

    for ext_name, ext_tech, ext_status in external_systems[:8]:
        eid = sanitize_mermaid_id(f"ext_{ext_name}", cnt_used)
        st = ext_status if ext_status in ("DECLARED", "OBSERVED", "INFERRED", "TO_CONFIRM") else "INFERRED"
        cnt_elements.append(
            C4Element(id=eid, name=ext_name, kind="external_system", technology=ext_tech, status=st)  # type: ignore[arg-type]
        )
        cnt_relations.append(
            C4Relation(source_id=primary_app, target_id=eid, label="Appelle", protocol=ext_tech, status=st)  # type: ignore[arg-type]
        )

    cnt_spec = C4DiagramSpec(
        level="container",
        title="C4 Niveau 2 — Conteneurs",
        elements=cnt_elements,
        relations=cnt_relations,
    )
    cnt_spec.mermaid_code = render_c4_mermaid(cnt_spec)
    cnt_spec.syntax_errors = validate_mermaid_diagram(cnt_spec.mermaid_code)
    cnt_spec.syntax_valid = len(cnt_spec.syntax_errors) == 0
    diagrams.append(cnt_spec)

    # 3. C4 Component — uniquement si la structure du code permet une décomposition fiable (>= 2 modules distincts)
    unique_mods = sorted({m.strip() for m in modules_for_components if m and m.strip()})
    if len(unique_mods) >= 2:
        cmp_used: set[str] = set()
        cmp_elements: list[C4Element] = []
        for mod in unique_mods[:15]:
            mid = sanitize_mermaid_id(f"cmp_{mod}", cmp_used)
            cmp_elements.append(
                C4Element(
                    id=mid,
                    name=mod,
                    kind="component",
                    technology="Module interne",
                    boundary=f"Conteneur {component_name}",
                    status="DECLARED",
                )
            )
        cmp_spec = C4DiagramSpec(
            level="component",
            title="C4 Niveau 3 — Composants internes",
            elements=cmp_elements,
            relations=[],
        )
        cmp_spec.mermaid_code = render_c4_mermaid(cmp_spec)
        cmp_spec.syntax_errors = validate_mermaid_diagram(cmp_spec.mermaid_code)
        cmp_spec.syntax_valid = len(cmp_spec.syntax_errors) == 0
        diagrams.append(cmp_spec)
    else:
        diagrams.append(
            C4DiagramSpec(
                level="component",
                title="C4 Niveau 3 — Composants internes",
                elements=[],
                relations=[],
                mermaid_code="",
                syntax_valid=True,
                omitted_reason=(
                    "Décomposition en composants internes omise : moins de 2 modules distincts "
                    "identifiés de manière fiable par l'analyse statique."
                ),
            )
        )

    return diagrams
