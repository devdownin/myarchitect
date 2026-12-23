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

from collections.abc import Sequence
import html
import re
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
    has_oidc_or_ingress: bool,
    modules_for_components: list[str],
    service_links: Sequence[dict[str, Any]] = (),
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

    def _users(name: str, key: str) -> list[str]:
        """Conteneurs dont les fichiers citent cette base ou ce broker. Un conteneur unique en est l'usager ; sinon, sans preuve, pas de lien."""
        if len(app_ids) == 1:
            return app_ids
        return [cid for cid, c in zip(app_ids, raw_containers, strict=False) if name in (c.get(key) or [])]

    by_name = {str(c.get("name")): cid for cid, c in reversed(list(zip(app_ids, raw_containers, strict=False)))}
    for link in service_links:
        if link["source"] in by_name and link["target"] in by_name:
            cnt_relations.append(
                C4Relation(source_id=by_name[link["source"]], target_id=by_name[link["target"]], label="Appelle",
                           protocol=link["protocol"], status="DECLARED")
            )
    for db in datastores[:8]:
        db_id = sanitize_mermaid_id(f"db_{db}", cnt_used)
        cnt_elements.append(
            C4Element(id=db_id, name=db, kind="database", technology="Stockage", boundary=boundary_name, status="INFERRED")
        )
        for app_cid in _users(db, "datastores"):
            cnt_relations.append(
                C4Relation(source_id=app_cid, target_id=db_id, label="Lit / Écrit", protocol="SQL/Data", status="INFERRED")
            )

    for br in brokers[:6]:
        br_id = sanitize_mermaid_id(f"broker_{br}", cnt_used)
        cnt_elements.append(
            C4Element(id=br_id, name=br, kind="broker", technology="Messaging", boundary="Infrastructure partagée", status="INFERRED")
        )
        for app_cid in _users(br, "brokers"):
            cnt_relations.append(
                C4Relation(source_id=app_cid, target_id=br_id, label="Publie / Consomme", protocol="Async", status="INFERRED")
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
                    "Moins de 2 modules de build distincts. Les composants internes (paquets, dépendances) "
                    "sont dans le dossier d'architecture applicative (DAA)."
                ),
            )
        )

    return diagrams


_SVG_STATUS_STYLE: dict[str, tuple[str, str, str, str]] = {
    # status -> (fill, stroke, text_color, dasharray)
    "DECLARED": ("#DCFCE7", "#166534", "#14532D", ""),
    "OBSERVED": ("#DBEAFE", "#1D4ED8", "#1E3A8A", ""),
    "INFERRED": ("#FEF3C7", "#B45309", "#78350F", ""),
    "TO_CONFIRM": ("#F1F5F9", "#64748B", "#334155", "5 4"),
}


def _semantic_svg_columns(spec: C4DiagramSpec) -> list[tuple[str | None, list[C4Element]]]:
    """Organise les éléments C4 en colonnes sémantiques lisibles (évite les piles géantes)."""
    if spec.level == "context":
        col0 = [e for e in spec.elements if e.kind in ("person", "edge_gateway")]
        col1 = [e for e in spec.elements if e.kind == "system"]
        col2 = [e for e in spec.elements if e not in col0 and e not in col1]
        cols: list[tuple[str | None, list[C4Element]]] = []
        if col0:
            cols.append(("Acteurs & Accès", col0))
        if col1:
            cols.append((col1[0].boundary or "Système cible", col1))
        if col2:
            if len(col2) > 6:
                mid = (len(col2) + 1) // 2
                cols.append(("Systèmes externes (1/2)", col2[:mid]))
                cols.append(("Systèmes externes (2/2)", col2[mid:]))
            else:
                cols.append(("Systèmes externes", col2))
        return cols

    if spec.level == "container":
        conts = [e for e in spec.elements if e.kind == "container"]
        dbs = [e for e in spec.elements if e.kind == "database"]
        rest = [e for e in spec.elements if e not in conts and e not in dbs]
        cols = []
        if conts:
            if len(conts) > 6:
                mid = (len(conts) + 1) // 2
                b_lbl = conts[0].boundary or "Conteneurs"
                cols.append((f"{b_lbl} (1/2)", conts[:mid]))
                cols.append((f"{b_lbl} (2/2)", conts[mid:]))
            else:
                cols.append((conts[0].boundary or "Conteneurs", conts))
        if dbs:
            cols.append(("Persistance / BDD", dbs))
        if rest:
            cols.append(("Brokers & Externes", rest))
        return cols

    if spec.level == "deployment":
        cols = []
        for label, kinds in (("Exposition", ("external_system",)), ("Charges", ("container",)),
                             ("Données et messages", ("database", "broker"))):
            els = [e for e in spec.elements if e.kind in kinds]
            for i in range(0, len(els), 8):
                cols.append((label if i == 0 else f"{label} (suite)", els[i : i + 8]))
        return cols

    # Component : grille multi-colonnes (max 5 éléments par colonne)
    cols = []
    chunk = 5
    b_name = spec.elements[0].boundary if spec.elements else None
    for idx in range(0, len(spec.elements), chunk):
        grp = spec.elements[idx : idx + chunk]
        lbl = b_name if idx == 0 else None
        cols.append((lbl, grp))
    return cols


def render_c4_svg(spec: C4DiagramSpec) -> str:
    """Rend un diagramme C4 en SVG vectoriel autonome offline (zéro CDN/JS)."""
    if not spec.elements:
        return ""

    columns = _semantic_svg_columns(spec)
    uid = sanitize_mermaid_id(spec.title) if spec.level == "deployment" else spec.level
    marker_solid_id = f"arrow-solid-{uid}"
    marker_dashed_id = f"arrow-dashed-{uid}"

    box_w = 210
    box_h = 62
    col_gap = 78
    row_gap = 28
    pad_x = 28
    pad_y = 48
    max_rows = max(len(els) for _, els in columns)
    width = max(720, pad_x * 2 + len(columns) * box_w + max(0, len(columns) - 1) * col_gap + 44)
    legend_h = 46
    height = pad_y + max_rows * (box_h + row_gap) + 32 + legend_h

    coords: dict[str, tuple[int, int]] = {}
    parts: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" class="c4-svg" viewBox="0 0 {width} {height}" '
        f'role="img" aria-label="{html.escape(spec.title)}" '
        'style="width:100%;height:auto;max-width:100%;display:block;background:var(--card,#FFFFFF);border-radius:8px;">',
        "<defs>",
        f'<marker id="{marker_solid_id}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
        '<path d="M 0 1 L 10 5 L 0 9 z" fill="#1B365D" /></marker>',
        f'<marker id="{marker_dashed_id}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
        '<path d="M 0 1 L 10 5 L 0 9 z" fill="#92400E" /></marker>',
        "</defs>",
        f'<text x="16" y="24" font-family="Segoe UI,system-ui,sans-serif" font-size="13" font-weight="700" fill="#1B365D">{html.escape(spec.title)}</text>',
    ]

    # Cadres de frontières + calcul des coordonnées
    for c_idx, (b_name, els) in enumerate(columns):
        cx = pad_x + c_idx * (box_w + col_gap)
        if b_name:
            bh = len(els) * (box_h + row_gap) + 18
            short_b = b_name if len(b_name) <= 34 else b_name[:33] + "…"
            parts.append(
                f'<rect x="{cx - 12}" y="{pad_y - 14}" width="{box_w + 24}" height="{bh}" '
                'rx="10" fill="#F8FAFC" stroke="#94A3B8" stroke-dasharray="6 4" stroke-width="1.2" />'
            )
            parts.append(
                f'<text x="{cx - 4}" y="{pad_y - 2}" font-family="Segoe UI,system-ui,sans-serif" '
                f'font-size="10.5" font-weight="700" fill="#475569"><title>{html.escape(b_name)}</title>{html.escape(short_b)}</text>'
            )
        for r_idx, el in enumerate(els):
            cy = pad_y + 12 + r_idx * (box_h + row_gap)
            coords[el.id] = (cx, cy)

    # Relations (flèches dessinées avant les boîtes pour rester propres)
    for rel in spec.relations:
        if rel.source_id not in coords or rel.target_id not in coords:
            continue
        sx, sy = coords[rel.source_id]
        tx, ty = coords[rel.target_id]
        confirmed = rel.status in ("DECLARED", "OBSERVED")
        stroke = "#1B365D" if confirmed else "#B45309"
        dash = "" if confirmed else ' stroke-dasharray="5 4"'
        marker = f"url(#{marker_solid_id})" if confirmed else f"url(#{marker_dashed_id})"
        # Vue de déploiement : colonnes et trait pointillé disent déjà le sens et le statut.
        lbl = "" if spec.level == "deployment" else f"{rel.label} [{rel.status}]"
        short_lbl = lbl if len(lbl) <= 32 else lbl[:31] + "…"
        if sx == tx:
            # Relation intra-colonne : courbe Bézier latérale droite pour éviter de traverser les boîtes
            x_edge = sx + box_w
            y1 = sy + box_h // 2
            y2 = ty + box_h // 2
            ctrl_x = x_edge + 38
            parts.append(
                f'<path d="M {x_edge} {y1} C {ctrl_x} {y1}, {ctrl_x} {y2}, {x_edge} {y2}" '
                f'fill="none" stroke="{stroke}" stroke-width="1.5"{dash} marker-end="{marker}" />'
            )
            mx = ctrl_x + 4
            my = (y1 + y2) // 2
            parts.append(
                f'<text x="{mx}" y="{my}" text-anchor="start" font-family="Segoe UI,system-ui,sans-serif" '
                f'font-size="9" fill="{stroke}"><title>{html.escape(lbl)}</title>{html.escape(short_lbl)}</text>'
            )
        else:
            x1 = sx + box_w if tx > sx else sx
            x2 = tx if tx > sx else tx + box_w
            y1 = sy + box_h // 2
            y2 = ty + box_h // 2
            mx = (x1 + x2) // 2
            my = (y1 + y2) // 2 - 5
            parts.append(
                f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{stroke}" stroke-width="1.5"{dash} marker-end="{marker}" />'
            )
            parts.append(
                f'<text x="{mx}" y="{my}" text-anchor="middle" font-family="Segoe UI,system-ui,sans-serif" '
                f'font-size="9.5" fill="{stroke}"><title>{html.escape(lbl)}</title>{html.escape(short_lbl)}</text>'
            )

    # Boîtes des éléments (groupes interactifs cliquables avec data-component-id)
    for el in spec.elements:
        if el.id not in coords:
            continue
        x, y = coords[el.id]
        fill, stroke, fg, dash = _SVG_STATUS_STYLE.get(el.status, _SVG_STATUS_STYLE["INFERRED"])
        dash_attr = f' stroke-dasharray="{dash}"' if dash else ""
        rx = "28" if el.kind == "person" else ("18" if el.kind == "database" else "8")
        raw_name = el.name
        short_name = raw_name if len(raw_name) <= 28 else raw_name[:27] + "…"
        raw_sub = f"{el.technology or el.kind} · {el.status}"
        short_sub = raw_sub if len(raw_sub) <= 34 else raw_sub[:33] + "…"
        aria = html.escape(f"{el.name} ({el.kind}, {el.status})", quote=True)
        parts.append(
            f'<g class="c4-node" data-component-id="{html.escape(el.id, quote=True)}" '
            f'data-component-name="{html.escape(el.name, quote=True)}" '
            f'data-component-kind="{html.escape(el.kind, quote=True)}" '
            f'data-component-status="{html.escape(el.status, quote=True)}" '
            f'tabindex="0" role="button" aria-label="{aria}" style="cursor:pointer;">'
        )
        parts.append(f"<title>{html.escape(raw_name)} — {html.escape(raw_sub)}</title>")
        parts.append(
            f'<rect x="{x}" y="{y}" width="{box_w}" height="{box_h}" rx="{rx}" '
            f'fill="{fill}" stroke="{stroke}" stroke-width="1.6"{dash_attr} />'
        )
        parts.append(
            f'<text x="{x + box_w // 2}" y="{y + 26}" text-anchor="middle" '
            f'font-family="Segoe UI,system-ui,sans-serif" font-size="11.5" font-weight="700" fill="{fg}">{html.escape(short_name)}</text>'
        )
        parts.append(
            f'<text x="{x + box_w // 2}" y="{y + 45}" text-anchor="middle" '
            f'font-family="Segoe UI,system-ui,sans-serif" font-size="9.5" fill="{fg}" opacity="0.88">{html.escape(short_sub)}</text>'
        )
        parts.append("</g>")

    # Légende intégrée en bas du SVG
    ly = height - legend_h + 12
    parts.append(f'<line x1="16" y1="{ly - 8}" x2="{width - 16}" y2="{ly - 8}" stroke="#E2E8F0" stroke-width="1" />')
    lx = 16
    for status_key, label in (
        ("DECLARED", "DECLARED (Git/IaC)"),
        ("OBSERVED", "OBSERVED (Env)"),
        ("INFERRED", "INFERRED (Statique)"),
        ("TO_CONFIRM", "TO_CONFIRM (Humain)"),
    ):
        fill, stroke, fg, dash = _SVG_STATUS_STYLE[status_key]
        dash_attr = f' stroke-dasharray="{dash}"' if dash else ""
        parts.append(
            f'<rect x="{lx}" y="{ly}" width="14" height="14" rx="3" fill="{fill}" stroke="{stroke}" stroke-width="1.2"{dash_attr} />'
        )
        parts.append(
            f'<text x="{lx + 20}" y="{ly + 11}" font-family="Segoe UI,system-ui,sans-serif" font-size="10" fill="#334155">{label}</text>'
        )
        lx += 162
    parts.append("</svg>")
    return "\n".join(parts)
