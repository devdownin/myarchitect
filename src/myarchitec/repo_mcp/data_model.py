"""Modèle de données d'un dépôt : entités du code, schéma des scripts, et leurs écarts.

Deux lectures indépendantes sont rapprochées :

- le **code** : JPA/Hibernate (``data_model_jpa``), EF Core (``data_model_efcore``), SQLAlchemy, SQLModel et Django (``data_model_python``) ;
- le **schéma** : scripts SQL rejoués dans l'ordre (``data_model_sql``) et ``ModelSnapshot`` EF Core.

Rien n'est compilé ni exécuté. Un nom écrit est ``DECLARED``, un nom de convention ``INFERRED``, un nom non
résolu ``UNKNOWN`` : aucun écart n'est affirmé sur ce dernier.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
import json
from pathlib import Path
import re
from typing import Any

from myarchitec.common.exclusions import iter_audit_files

from .data_model_efcore import EfCoreReader
from .data_model_jpa import JpaReader
from .data_model_python import PythonOrmReader
from .data_model_sql import read_sql_sets, table_key
from .db_access import is_test_path
from .spec_surfaces import scan_roots, service_names

SCHEMA_VERSION = "1.0"
MERMAID_MAX_ENTITIES = 30
MERMAID_MAX_ATTRIBUTES = 12
# Tables d'outillage : leur absence du code n'est pas un écart.
TOOL_TABLES = re.compile(
    r"^(?:flyway_schema_history|schema_version|databasechangelog(?:lock)?|__efmigrationshistory|shedlock|qrtz_\w+"
    r"|batch_(?:job|step)_\w+|spring_session\w*|event_publication\w*|aspnet\w+|hibernate_sequences?|\w+_seq|revinfo|\w+_aud)$",
    re.I,
)
_BUILD_FILES = ("pom.xml", "build.gradle", "build.gradle.kts", "libs.versions.toml", "settings.gradle", "settings.gradle.kts")
_PYTHON_MIGRATION_RE = re.compile(r"^\s*(?:from\s+alembic\s+import\s+op\b|class\s+Migration\s*\(\s*migrations\.Migration\b)", re.M)
MISMATCH_LABELS = {
    "table_missing": "Table attendue par le code, absente des scripts",
    "column_missing": "Colonne attendue par le code, absente des scripts",
    "required_column_unmapped": "Colonne obligatoire en base, inconnue du code",
    "column_unmapped": "Colonne présente en base, non lue par le code",
    "table_unmapped": "Table présente en base, sans entité",
    "nullability": "Obligation différente entre le code et la base",
}


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return ""


def _collect(source_path: str | Path, ref: str | None, extra_excludes: Sequence[str]) -> dict[str, Any]:
    java: list[tuple[str, str, bytes]] = []
    cs: list[tuple[str, str, bytes]] = []
    sql: list[tuple[str, str, str]] = []
    python: list[tuple[str, str, str]] = []
    spring: dict[str, bool] = {}
    custom: set[str] = set()
    nullable_dirs: dict[str, bool] = {}
    limits: list[dict[str, Any]] = []
    unread_schema: dict[str, str] = {}
    files_scanned = 0
    with scan_roots(source_path, ref=ref, extra_excludes=extra_excludes) as (topology, roots):
        for root, prefix, label in roots:
            files = list(iter_audit_files(root, extra_excludes=extra_excludes))
            rels = [f.relative_to(root).as_posix() for f in files]
            service_of = service_names(root, rels, prefix or label, nested_prefix=prefix)
            root_spring = any(f.name in _BUILD_FILES and re.search(r"spring-boot|springframework\.boot", _read(f))
                              for f in files)
            for f, rel0 in zip(files, rels, strict=True):
                rel = f"{prefix}/{rel0}" if prefix else rel0
                svc, ext = service_of[rel0], f.suffix.lower()
                spring.setdefault(svc, root_spring)
                files_scanned += 1
                if is_test_path(rel):
                    continue
                if ext == ".java":
                    raw = f.read_bytes()
                    java.append((svc, rel, raw))
                    if re.search(rb"implements\s+[\w.,\s]*PhysicalNamingStrategy|extends\s+\w*(?:NamingStrategy)\w*", raw):
                        custom.add(svc)
                        limits.append({"kind": "custom_naming", "path": rel, "line": 1,
                                       "detail": "Stratégie de nommage Hibernate propre au projet : noms non affirmés."})
                elif ext == ".cs":
                    cs.append((svc, rel, f.read_bytes()))
                elif ext == ".py":
                    text = _read(f)
                    python.append((svc, rel, text))
                    if svc not in unread_schema and _PYTHON_MIGRATION_RE.search(text):
                        unread_schema[svc] = rel
                        limits.append({"kind": "python_migrations_unread", "path": rel, "line": 1,
                                       "detail": "Migrations Alembic ou Django non rejouées : aucune absence de table ou de colonne n'est affirmée."})
                elif ext == ".sql":
                    sql.append((svc, rel, _read(f)))
                elif ext in (".csproj", ".props"):
                    text = _read(f)
                    if m := re.search(r"<Nullable>\s*(\w+)", text):
                        nullable_dirs[Path(rel).parent.as_posix()] = m.group(1).lower() in ("enable", "annotations")
                elif ext in (".yml", ".yaml", ".properties", ".xml", ".json", ".kt"):
                    _side_file(f, rel, svc, ext, spring, custom, limits, unread_schema)
        return {"topology": topology["topology"], "source": topology["source"], "java": java, "cs": cs, "sql": sql, "python": python,
                "spring": spring, "custom": custom, "nullable": nullable_dirs, "limits": limits,
                "unread_schema": unread_schema, "files_scanned": files_scanned}


def _side_file(f: Path, rel: str, svc: str, ext: str, spring: dict[str, bool], custom: set[str],
               limits: list[dict[str, Any]], unread_schema: dict[str, str]) -> None:
    """Ce qui change la lecture sans être lu : nommage configuré, Liquibase, mapping XML, Kotlin."""
    text = _read(f)
    if ext in (".yml", ".yaml", ".properties"):
        m = re.search(r"physical[-_]strategy\s*[:=]\s*[\"']?([\w.]+)", text)
        if m and m.group(1).endswith("PhysicalNamingStrategyStandardImpl"):
            spring[svc] = False
        elif m and not re.search(r"CamelCaseToUnderscores|SpringPhysicalNamingStrategy|PhysicalNamingStrategySnakeCaseImpl", m.group(1)):
            custom.add(svc)
        elif m:
            spring[svc] = True
    if "databaseChangeLog" in text and ext != ".kt":
        if svc not in unread_schema:
            limits.append({"kind": "liquibase_unread", "path": rel, "line": 1,
                           "detail": "Changelog Liquibase non rejoué : aucune absence de table ou de colonne n'est affirmée."})
        unread_schema.setdefault(svc, rel)
    elif ext == ".xml" and re.search(r"<(?:hibernate-mapping|entity-mappings)\b", text):
        limits.append({"kind": "xml_mapping_unread", "path": rel, "line": 1,
                       "detail": "Mapping XML non lu : il peut compléter ou remplacer les annotations."})
    elif ext == ".kt" and re.search(r"^\s*@Entity\b", text, re.M):
        limits.append({"kind": "kotlin_entity_unread", "path": rel, "line": 1, "detail": "Entité Kotlin non lue."})


# --- Tables attendues par le code ----------------------------------------------------------------
def _entity_key(e: dict[str, Any]) -> tuple[str, str]:
    return e["service"], e["id"]


def _lineage(e: dict[str, Any], by_id: dict[tuple[str, str], dict[str, Any]]) -> list[dict[str, Any]]:
    out, cur, seen = [e], e, {e["id"]}
    while cur["extends"] and (up := by_id.get((e["service"], cur["extends"]))) and up["id"] not in seen:
        seen.add(up["id"])
        out.append(up)
        cur = up
    return out


def expected_tables(entities: list[dict[str, Any]]) -> dict[tuple[str, str], dict[str, Any]]:
    """``{(service, table repliée): {name, columns, entities, basis}}`` : ce que le code lit et écrit."""
    by_id = {_entity_key(e): e for e in entities}
    out: dict[tuple[str, str], dict[str, Any]] = {}

    def table(service: str, name: str, basis: str, src: dict[str, Any], kind: str = "entity") -> dict[str, Any]:
        t = out.setdefault((service, name.casefold()), {
            "name": name, "schema": src.get("schema"), "service": service, "qualification": basis, "kind": kind, "entities": [], "columns": {},
            "path": src["path"], "line": src["line"], "contexts": set(), "incomplete": False})
        t["incomplete"] = t["incomplete"] or bool(src.get("incomplete"))
        t["contexts"].update(src.get("contexts") or ())
        return t

    def column(t: dict[str, Any], name: str, basis: str, src: dict[str, Any], field: str,
               nullable: bool | None = None) -> None:
        t["columns"].setdefault(name.casefold(), {"name": name, "qualification": basis, "field": field, "nullable": nullable,
                                                  "path": src["path"], "line": src["line"]})

    for e in entities:
        if e.get("view"):
            continue
        parts = _lineage(e, by_id) if e["strategy"] == "TABLE_PER_CLASS" else [e]
        if e["strategy"] == "TABLE_PER_CLASS" and e["abstract"]:
            continue
        t = table(e["service"], e["table"], e["table_qualification"], e)
        t["entities"].append(e["name"])
        shared = e["strategy"] == "SINGLE_TABLE" and e["extends"]
        if e["strategy"] == "SINGLE_TABLE" and e["extends"] and e["discriminator"]:
            column(t, e["discriminator"], "INFERRED", e, "(discriminant)")
        if e["strategy"] == "JOINED" and e["extends"]:
            for up in _lineage(e, by_id)[1:]:
                for a in up["attributes"]:
                    if a["pk"]:
                        column(t, a["column"], "INFERRED", a, f"{e['name']}.{a['name']}")
        for part in parts:
            for a in part["attributes"]:
                if a["computed"] or a["secondary_table"]:
                    continue
                nullable = a["nullable"] if a["nullable_declared"] and not shared else None
                column(t, a["column"], a["qualification"], a, f"{e['name']}.{a['name']}", nullable)
            for r in part["relations"]:
                holder = t if r.get("column_table") == part["table"] else None
                if r["columns"] and holder is None and r.get("column_table"):
                    holder = table(e["service"], r["column_table"], "INFERRED", r)
                for c in r["columns"]:
                    if holder is not None:
                        column(holder, c["name"], c["qualification"], r, f"{e['name']}.{r['field']}")
                if r["join_table"] and r["owning"]:
                    jt = table(e["service"], r["join_table"], r["qualification"], {**r, "contexts": e.get("contexts")}, "join")
                    for c in r.get("join_table_columns", []):
                        column(jt, c["name"], c["qualification"], r, f"{e['name']}.{r['field']}")
    return out


_JPA_REPOSITORY_RE = re.compile(
    rb"\binterface\s+(\w+)(?:\s*<[^{]*?>)?\s+extends\b[^{]*?\b\w*Repository(?:Implementation)?\s*<\s*(?:[\w.]+\.)?(\w+)\s*,")
_CS_REPOSITORY_RE = re.compile(rb"\b(?:class|interface)\s+(\w*Repository)\b[^{;]*?:[^{;]*?\b\w*Repository(?:Base|Async)?\s*<\s*(\w+)\s*[,>]")


def _repositories(src: dict[str, Any], entities: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Dépôts d'accès dont le type d'entité est écrit : ``OrderRepository extends JpaRepository<Order, Long>``."""
    by_name: dict[str, list[dict[str, Any]]] = {}
    for e in entities:
        by_name.setdefault(e["name"], []).append(e)
    out = []
    for files, pattern in ((src["java"], _JPA_REPOSITORY_RE), (src["cs"], _CS_REPOSITORY_RE)):
        for svc, rel, raw in files:
            if b"Repository" not in raw:
                continue
            for m in pattern.finditer(raw):
                found = by_name.get(m.group(2).decode(), [])
                same = [e for e in found if e["service"] == svc] or found
                if len(same) == 1:  # deux entités homonymes : on ne choisit pas
                    out.append({"name": m.group(1).decode(), "entity": same[0]["name"], "entity_id": same[0]["id"], "service": same[0]["service"],
                                "path": rel, "line": raw.count(b"\n", 0, m.start(1)) + 1})
    return out


# --- Rapprochement -------------------------------------------------------------------------------
def _link_sets(expected: dict[tuple[str, str], dict[str, Any]],
               sets: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Les schémas qui décrivent la base de chaque service.

    Même service et au moins une table commune ; ou instantané EF du même contexte ; ou, pour un module de
    migrations séparé, un schéma qui contient au moins la moitié des tables attendues par le service.
    """
    out: dict[str, list[dict[str, Any]]] = {}
    for svc in {s for s, _k in expected}:
        keys = {k for s, k in expected if s == svc}
        contexts = {c.rsplit(".", 1)[-1] for (s, _k), t in expected.items() if s == svc for c in t["contexts"]}
        for s in sets:
            common = keys & set(s["tables"])
            if s["origin"] == "ef_snapshot" and s.get("context"):
                linked = bool(common) and s["context"] in contexts
            else:
                linked = bool(common) if s["service"] == svc else 2 * len(common) >= len(keys) and len(common) >= 3
            if linked:
                out.setdefault(svc, []).append(s)
    return out


def _covers(t: dict[str, Any], s: dict[str, Any]) -> bool:
    """Un instantané ne parle que des entités de son contexte."""
    return s["origin"] != "ef_snapshot" or not s.get("context") or not t["contexts"] or any(
        c.rsplit(".", 1)[-1] == s["context"] for c in t["contexts"])


def find_mismatches(expected: dict[tuple[str, str], dict[str, Any]], sets: list[dict[str, Any]],
                    unread_schema: Iterable[str] = ()) -> list[dict[str, Any]]:
    """Écarts entre le code et les scripts, chacun avec ses deux preuves quand elles existent."""
    unread = set(unread_schema)
    found: dict[tuple[str, ...], dict[str, Any]] = {}
    def add(kind: str, severity: str, table: str, column: str | None, detail: str, code: dict[str, Any] | None,
            schema: dict[str, Any] | None, set_id: str, service: str) -> None:
        key = (kind, service, table.casefold(), (column or "").casefold())
        item = found.setdefault(key, {
            "kind": kind, "label": MISMATCH_LABELS[kind], "severity": severity, "service": service, "table": table,
            "column": column, "detail": detail, "qualification": "CONFLICT", "schemas": [],
            "code_evidence": f"{code['path']}:{code['line']}" if code else None,
            "schema_evidence": f"{schema['path']}:{schema['line']}" if schema else None})
        item["schemas"].append(set_id)

    links = _link_sets(expected, sets)
    for (svc, k), t in sorted(expected.items()):
        if svc in unread:
            continue  # le schéma final dépend de changelogs non rejoués
        relevant = [s for s in links.get(svc, []) if _covers(t, s)]
        holders = [s for s in relevant if table_key(s["tables"], t["schema"], t["name"]) in s["tables"]]
        if any(k in s["views"] for s in relevant):
            continue
        if relevant and not holders and not any(s["partial"] for s in relevant) and t["qualification"] != "UNKNOWN":
            for s in relevant:
                add("table_missing", "high" if t["qualification"] == "DECLARED" else "medium", t["name"], None,
                    f"« {t['name']} » ({', '.join(t['entities']) or 'table de jointure'}) n'est créée par aucun script lu.",
                    t, None, s["id"], svc)
        for s in holders:
            st = s["tables"][table_key(s["tables"], t["schema"], t["name"])]
            if st["uncertain"]:
                continue
            for ck, c in t["columns"].items():
                sc = st["columns"].get(ck)
                if sc is None:
                    if c["qualification"] != "UNKNOWN" and not s["partial"]:
                        add("column_missing", "high" if c["qualification"] == "DECLARED" else "medium", t["name"], c["name"],
                            f"« {c['field']} » attend la colonne « {c['name']} ».", c, st, s["id"], svc)
                elif c["nullable"] is not None and not sc["pk"] and c["nullable"] != sc["nullable"]:
                    if sc["nullable"] is False and sc["has_default"] or sc.get("optional_owner"):
                        continue
                    say = "facultative" if c["nullable"] else "obligatoire"
                    db = "facultative" if sc["nullable"] else "obligatoire"
                    add("nullability", "low", t["name"], c["name"], f"« {c['field']} » : {say} dans le code, {db} en base.",
                        c, sc, s["id"], svc)
            if t["incomplete"] or any(c["qualification"] == "UNKNOWN" for c in t["columns"].values()):
                continue  # champs hérités non lus, ou nom non résolu : la colonne peut être portée
            for ck, sc in st["columns"].items():
                if ck in t["columns"]:
                    continue
                blocking = not sc["nullable"] and not sc["has_default"] and t["kind"] == "entity"
                if t["kind"] == "join":
                    continue
                kind = "required_column_unmapped" if blocking else "column_unmapped"
                add(kind, "high" if blocking else "low", t["name"], sc["name"],
                    f"« {sc['name']} » n'est portée par aucun champ lu"
                    + (" : une insertion par ce code échouerait." if blocking else "."), t, sc, s["id"], svc)
    known = {k for _svc, k in expected}
    for svc, linked in links.items():
        for s in linked:
            for k, st in s["tables"].items():
                if st["name"].casefold() not in known and svc not in unread and not TOOL_TABLES.match(st["name"]):
                    add("table_unmapped", "low", st["name"], None, f"« {st['name']} » n'a pas d'entité dans le code lu.",
                        None, st, s["id"], svc)
    for m in found.values():
        peers = [s["id"] for s in links.get(m["service"], []) if m["table"].casefold() in s["tables"]]
        if m["kind"] in ("column_missing", "required_column_unmapped") and set(m["schemas"]) < set(peers):
            # Conforme dans un autre schéma lu : c'est ce schéma-ci qui est en retard, pas le code.
            m["severity"] = "low"
            m["detail"] += " D'autres schémas lus sont conformes : celui-ci semble en retard."
    order = {"high": 0, "medium": 1, "low": 2}
    return sorted(found.values(), key=lambda m: (order[m["severity"]], m["kind"], m["table"].lower(), m["column"] or ""))


# --- Rendu ---------------------------------------------------------------------------------------
_CARD = {"N-1": "}o--||", "1-1": "|o--||", "1-N": "||--o{", "N-N": "}o--o{"}


def _mmd_word(text: str) -> str:
    word = re.sub(r"[^A-Za-z0-9_]+", "_", text).strip("_") or "x"
    return f"_{word}" if word[0].isdigit() else word


def display_names(entities: list[dict[str, Any]]) -> dict[tuple[str, str], str]:
    count: dict[str, int] = {}
    for e in entities:
        count[e["name"]] = count.get(e["name"], 0) + 1
    return {_entity_key(e): _mmd_word(e["name"] if count[e["name"]] == 1 else f"{e['service']}_{e['package']}_{e['name']}")
            for e in entities}


def render_mermaid(entities: list[dict[str, Any]], *, attributes: bool = True) -> str:
    """``erDiagram`` du modèle ; une relation bidirectionnelle n'est tracée qu'une fois, côté propriétaire."""
    names = display_names(entities)
    lines = ["erDiagram"]
    for e in entities:
        me = names[_entity_key(e)]
        fk = {c["name"].casefold() for r in e["relations"] if r["owning"] for c in r["columns"]
              if r.get("column_table") == e["table"]}
        rows = [f"        {_mmd_word(a['type'])} {_mmd_word(a['name'])}"
                + (" PK" if a["pk"] else " FK" if a["column"].casefold() in fk else " UK" if a["unique"] else "")
                for a in e["attributes"][:MERMAID_MAX_ATTRIBUTES]] if attributes else []
        if len(e["attributes"]) > MERMAID_MAX_ATTRIBUTES and attributes:
            rows.append(f"        autres {_mmd_word(str(len(e['attributes']) - MERMAID_MAX_ATTRIBUTES))}_attributs")
        lines += [f"    {me} {{", *rows, "    }"] if rows else [f"    {me}"]
    for e in entities:
        me = names[_entity_key(e)]
        for r in e["relations"]:
            other = names.get((e["service"], r["target"])) or next(
                (n for (_s, i), n in names.items() if i == r["target"]), None)
            if other and r["owning"]:
                card = _CARD[r["cardinality"]]
                if r["cardinality"] in ("N-1", "1-1") and r["optional"]:
                    card = card[:-2] + "o|"
                lines.append(f'    {me} {card} {other} : "{r["field"].removeprefix("→ ")}"')
        if e["extends"] and (up := names.get((e["service"], e["extends"]))):
            lines.append(f'    {up} ||--o| {me} : "hérite"')
    return "\n".join(lines) + "\n"


def group_entities(entities: list[dict[str, Any]], limit: int = MERMAID_MAX_ENTITIES) -> list[tuple[str, list[dict[str, Any]]]]:
    """Un seul diagramme sous ``limit`` entités ; au-delà, un par service et paquet."""
    if len(entities) <= limit:
        return [("", entities)] if entities else []
    groups: dict[str, list[dict[str, Any]]] = {}
    for e in entities:
        groups.setdefault(f"{e['service']} · {e['package'] or '(racine)'}", []).append(e)
    return sorted(groups.items())


def extract_data_model(
    source_path: str | Path,
    ref: str | None = None,
    extra_excludes: Sequence[str] = (),
    output_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Entités, relations, schéma des scripts et écarts d'un dépôt Java, C# ou Python, sans compilation."""
    src = _collect(source_path, ref, extra_excludes)
    jpa = JpaReader(spring_naming=src["spring"], custom_naming=src["custom"])
    for svc, rel, raw in src["java"]:
        jpa.add(svc, rel, raw)
    entities, j_limits = jpa.build()

    snapshots: list[dict[str, Any]] = []
    e_limits: list[dict[str, Any]] = []
    if any(b"DbContext" in raw or b"ModelSnapshot" in raw for _s, _r, raw in src["cs"]):
        ef = EfCoreReader(nullable_dirs=src["nullable"])
        for svc, rel, raw in src["cs"]:
            ef.add(svc, rel, raw)
        ef_entities, snapshots, e_limits = ef.build()
        entities = [*entities, *ef_entities]

    if src["python"]:
        py = PythonOrmReader()
        for svc, rel, text in src["python"]:
            py.add(svc, rel, text)
        py_entities, p_limits = py.build()
        entities = [*entities, *py_entities]
        e_limits = [*e_limits, *p_limits]

    sets = [*read_sql_sets(src["sql"]), *snapshots]
    expected = expected_tables(entities)
    unread = set(src["unread_schema"])
    if unread and src["topology"] != "multi_microservices":
        unread |= {svc for svc, _k in expected}  # un seul dépôt : les changelogs peuvent viser la base de tous
    mismatches = find_mismatches(expected, sets, unread)
    limits = [*src["limits"], *j_limits, *e_limits, *(lim for s in sets for lim in s["limits"])]
    compared = {s["id"] for svc, linked in _link_sets(expected, sets).items() if svc not in unread for s in linked}
    result: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "topology": src["topology"],
        "source": src["source"],
        "summary": {
            "entities": len(entities),
            "attributes": sum(len(e["attributes"]) for e in entities),
            "relations": sum(1 for e in entities for r in e["relations"] if r["owning"]),
            "schemas": len(sets),
            "mismatches": len(mismatches),
            "mismatches_high": sum(m["severity"] == "high" for m in mismatches),
            "limits": len(limits),
        },
        "entities": entities,
        "repositories": _repositories(src, entities),
        "schemas": [{"id": s["id"], "service": s["service"], "origin": s["origin"], "vendor": s["vendor"],
                     "scripts": s["scripts"], "compared": s["id"] in compared, "dropped": s.get("dropped") or {},
                     "tables": [{**t, "columns": list(t["columns"].values())} for t in s["tables"].values()]}
                    for s in sets],
        "mismatches": mismatches,
        "limits": limits,
        "coverage": {
            "files_scanned": src["files_scanned"],
            "languages": sorted({e["language"] for e in entities}),
            "note": "Lecture statique : JPA/Hibernate, EF Core, SQLAlchemy, SQLModel et Django. Dapper, JDBC, MyBatis et NHibernate ne sont pas lus ; "
                    "une absence dans ce relevé n'est pas une preuve d'absence.",
        },
        "diagrams": [{"title": title, "mermaid": render_mermaid(group)} for title, group in group_entities(entities)],
        "artifacts": {},
    }
    if output_dir is not None:
        out = Path(output_dir).expanduser().resolve()
        (out / "work").mkdir(parents=True, exist_ok=True)
        diagrams = out / "evidence" / "diagrams"
        mmd: list[str] = []
        for i, d in enumerate(result["diagrams"], 1):
            diagrams.mkdir(parents=True, exist_ok=True)
            p = diagrams / ("data-model.mmd" if len(result["diagrams"]) == 1 else f"data-model-{i:02d}.mmd")
            p.write_text(d["mermaid"], encoding="utf-8")
            mmd.append(str(p))
        target = out / "work" / "data-model.json"
        result["artifacts"] = {"json": str(target), "mmd_files": mmd}
        target.write_text(json.dumps(result, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8")
    return result


__all__ = ["MISMATCH_LABELS", "expected_tables", "extract_data_model", "find_mismatches", "group_entities",
           "render_mermaid"]
