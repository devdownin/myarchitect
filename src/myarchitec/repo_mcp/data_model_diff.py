"""Ce qu'un commit change aux tables : code, scripts, et écarts qu'il introduit.

Les deux versions sont lues dans les objets Git, sans extraction dans le dépôt analysé, puis passées au même lecteur
(``extract_data_model``). Un changement est un fait constaté des deux côtés ; un renommage n'est affirmé que si le même
champ, ou la même entité, porte un autre nom. Un nom non résolu ne donne aucun changement.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from pathlib import Path, PurePosixPath
import re
import subprocess
import tempfile
from typing import Any

from myarchitec.common.errors import AuditError, ErrorCode

from .data_model import TOOL_TABLES, expected_tables, extract_data_model
from .data_model_sql import VERSIONED_RE
from .kafka_topics import split_call_args

_READ_SUFFIXES = frozenset({".java", ".cs", ".sql", ".kt", ".csproj", ".props", ".sln", ".yml", ".yaml", ".properties", ".xml", ".json",
                            ".gradle", ".kts", ".toml"})
_MODEL_SUFFIXES = frozenset({".java", ".cs", ".sql", ".properties", ".yml", ".yaml", ".xml", ".props", ".csproj", ".kt", ".json"})
_MAX_BLOB = 4_000_000


def _git(root: Path, args: Sequence[str], stdin: bytes | None = None) -> bytes:
    proc = subprocess.run(["git", "-C", str(root), *args], input=stdin, capture_output=True, timeout=300, check=False)
    if proc.returncode != 0:
        raise AuditError(ErrorCode.INTERNAL_ERROR, f"git {args[0]} a échoué.",
                         {"stderr": proc.stderr.decode("utf-8", "replace").strip()[:500]})
    return proc.stdout


def _blobs(root: Path, sha: str) -> dict[str, str]:
    """``{chemin: identifiant du contenu}`` des fichiers utiles à la lecture du modèle."""
    out: dict[str, str] = {}
    # Sans --full-tree : les fichiers du dossier analysé, relatifs à lui, qui peut être un sous-dossier du dépôt.
    for entry in _git(root, ["ls-tree", "-r", "-z", "-l", sha]).split(b"\0"):
        if not entry:
            continue
        meta, _, raw = entry.partition(b"\t")
        mode, kind, oid, size = meta.split()
        path = raw.decode("utf-8", "surrogateescape")
        parts = PurePosixPath(path).parts
        if kind == b"blob" and mode != b"120000" and PurePosixPath(path).suffix.lower() in _READ_SUFFIXES and int(size) <= _MAX_BLOB \
                and ".." not in parts and ".git" not in parts:
            out[path] = oid.decode()
    return out


def _write_tree(root: Path, blobs: dict[str, str], dest: Path) -> None:
    """Dépose les contenus sous ``dest``, hors du dépôt analysé."""
    data = _git(root, ["cat-file", "--batch"], "".join(f"{oid}\n" for oid in blobs.values()).encode())
    pos = 0
    for path in blobs:
        end = data.index(b"\n", pos)
        size = int(data[pos:end].rsplit(b" ", 1)[1])
        target = dest / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data[end + 1 : end + 1 + size])
        pos = end + 1 + size + 1


# --- Comparaison ---------------------------------------------------------------------------------
def _code_tables(model: dict[str, Any]) -> dict[tuple[str, str], dict[str, Any]]:
    types: dict[tuple[str, int, str], tuple[str, Any]] = {}
    ids: dict[tuple[str, str], list[str]] = {}
    for e in model["entities"]:
        ids.setdefault((e["service"], e["table"].casefold()), []).append(e["id"])
        for a in e["attributes"]:
            types[(a["path"], a["line"], a["column"].casefold())] = (a["type"], a["length"])
    out = {}
    for key, t in expected_tables(model["entities"]).items():
        columns = {k: {**c, "type": types.get((c["path"], c["line"], k), (None, None))[0],
                       "length": types.get((c["path"], c["line"], k), (None, None))[1]}
                   for k, c in t["columns"].items() if c["qualification"] != "UNKNOWN"}
        unknown = any(c["qualification"] == "UNKNOWN" for c in t["columns"].values())
        out[key] = {**t, "columns": columns, "entity_ids": ids.get(key, []), "blurred": unknown or t["incomplete"]}
    return {k: t for k, t in out.items() if t["qualification"] != "UNKNOWN"}


def _at(item: dict[str, Any]) -> str:
    return f"{item['path']}:{item['line']}"


def _change(kind: str, detail: str, evidence: str, column: str | None = None, **more: Any) -> dict[str, Any]:
    return {"kind": kind, "column": column, "detail": detail, "evidence": evidence, **{k: v for k, v in more.items() if v is not None}}


def _required(value: bool | None) -> str:
    return "non précisé" if value is None else "facultatif" if value else "obligatoire"


def _code_changes(old: dict[str, Any], new: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    a, b = old["columns"], new["columns"]
    gone, born = [k for k in a if k not in b], [k for k in b if k not in a]
    for k in list(gone):
        same = [j for j in born if b[j]["field"] == a[k]["field"]]
        if len(same) == 1:
            j = same[0]
            out.append(_change("column_renamed", f"« {a[k]['field']} » : colonne « {a[k]['name']} » devenue « {b[j]['name']} »", _at(b[j]),
                               b[j]["name"], before=a[k]["name"]))
            gone.remove(k)
            born.remove(j)
    # Une colonne dont le nom n'est plus résolu, ou héritée d'une classe non lue, n'a pas disparu pour autant.
    out += [_change("column_removed", f"« {a[k]['field']} » ne porte plus cette colonne", _at(a[k]), a[k]["name"], side="base")
            for k in gone if not new["blurred"]]
    out += [_change("column_added", f"« {b[k]['field']} »" + (f", {b[k]['type']}" if b[k]["type"] else ""), _at(b[k]), b[k]["name"])
            for k in born if not old["blurred"]]
    for k in a:
        if k not in b:
            continue
        x, y = a[k], b[k]
        if x["type"] and y["type"] and x["type"] != y["type"]:
            out.append(_change("type_changed", f"« {y['field']} » : {x['type']} → {y['type']}", _at(y), y["name"]))
        elif x["length"] != y["length"]:
            out.append(_change("length_changed", f"« {y['field']} » : longueur {x['length'] or 'non précisée'} → {y['length'] or 'non précisée'}",
                               _at(y), y["name"]))
        if x["nullable"] != y["nullable"]:
            out.append(_change("nullability_changed", f"« {y['field']} » : {_required(x['nullable'])} → {_required(y['nullable'])}", _at(y), y["name"]))
    return out


class _Tables:
    """Tables touchées, réunies par nom : le code et les scripts d'une même table forment une entrée."""

    def __init__(self) -> None:
        self.items: dict[tuple[str, str], dict[str, Any]] = {}

    def get(self, service: str, name: str, code: bool = False) -> dict[str, Any]:
        key = (service, name.casefold())
        if key not in self.items and not code:
            same = [k for k in self.items if k[1] == key[1]]
            key = same[0] if len(same) == 1 else key  # scripts dans un module à part
        return self.items.setdefault(key, {"table": name, "service": service, "change": "modified", "entities": [], "entity_ids": [],
                                           "code": [], "database": [], "access": [], "risks": []})


def _compare_code(base: dict[str, Any], head: dict[str, Any], tables: _Tables) -> None:
    a, b = _code_tables(base), _code_tables(head)
    # Un module déplacé ou renommé garde ses tables : même nom, seul candidat de chaque côté.
    for key in [k for k in a if k not in b]:
        peers = [k for k in b if k[1] == key[1] and k not in a]
        if len(peers) == 1 and sum(k[1] == key[1] and k not in b for k in a) == 1:
            a[peers[0]] = a.pop(key)
    where = {(t["service"], i): k for k, t in b.items() for i in t["entity_ids"]}
    renamed: set[tuple[str, str]] = set()
    for key in [k for k in a if k not in b]:
        old = a[key]
        targets = {where[(old["service"], i)] for i in old["entity_ids"] if (old["service"], i) in where}
        fresh = [t for t in targets if t not in a]
        if len(targets) == 1 and fresh:
            new = b[fresh[0]]
            renamed.add(fresh[0])
            entry = tables.get(new["service"], new["name"], code=True)
            entry.update(change="renamed", before=old["name"], entities=new["entities"], entity_ids=new["entity_ids"])
            entry["code"] += [_change("table_renamed", f"« {old['name']} » devenue « {new['name']} »", _at(new)), *_code_changes(old, new)]
        else:
            entry = tables.get(old["service"], old["name"], code=True)
            entry.update(change="dropped", entities=old["entities"], entity_ids=old["entity_ids"])
            entry["code"].append(_change("table_removed", "plus aucune entité ne porte cette table", _at(old), side="base"))
    for key, new in b.items():
        if key in renamed:
            continue
        changes = _code_changes(a[key], new) if key in a else [
            _change("table_added", ("table de jointure, " if new["kind"] == "join" else "") + f"{len(new['columns'])} colonne(s)", _at(new))]
        if changes:
            entry = tables.get(new["service"], new["name"], code=True)
            entry.update(change="modified" if key in a else "created", entities=new["entities"], entity_ids=new["entity_ids"])
            entry["code"] += changes


def _events(table: dict[str, Any], known: int) -> list[dict[str, Any]]:
    """Instructions ``ALTER`` ajoutées depuis la version de base."""
    return (table.get("events") or [])[known:]


def _previous_set(new: dict[str, Any], old_sets: dict[str, dict[str, Any]], new_ids: set[str]) -> dict[str, Any] | None:
    """Le même lot de scripts avant la PR ; s'il a changé de dossier, celui qui partage au moins la moitié de ses tables."""
    if new["id"] in old_sets:
        return old_sets[new["id"]]
    names = {t["name"].casefold() for t in new["tables"]}
    best, score = None, 0.0
    for old in old_sets.values():
        if old["id"] in new_ids or (old["origin"], old["vendor"]) != (new["origin"], new["vendor"]):
            continue
        theirs = {t["name"].casefold() for t in old["tables"]}
        common = len(names & theirs) / max(1, min(len(names), len(theirs)))
        if common >= 0.5 and common > score:
            best, score = old, common
    return best


def _compare_schemas(base: dict[str, Any], head: dict[str, Any], tables: _Tables, changed_paths: set[str], ef_ops: list[dict[str, Any]]) -> None:
    old_sets, new_sets = ({s["id"]: s for s in m["schemas"]} for m in (base, head))
    seen: dict[tuple[int, str, str | None, str], dict[str, Any]] = {}

    def add(entry: dict[str, Any], change: dict[str, Any], set_id: str) -> None:
        same = seen.setdefault((id(entry), change["kind"], (change["column"] or "").casefold(), change["detail"].casefold()), change)
        same.setdefault("schemas", []).append(set_id)
        if same is change:
            entry["database"].append(change)

    for sid, new in sorted(new_sets.items()):
        # Un lot de scripts retiré en entier n'est pas une suppression de tables en base : il n'est pas comparé.
        old = _previous_set(new, old_sets, set(new_sets))
        snapshot = new["origin"] == "ef_snapshot"
        replayed = not snapshot and any(VERSIONED_RE.match(PurePosixPath(p).name) for p in new["scripts"])
        a = {t["name"].casefold(): t for t in old["tables"]} if old else {}
        b = {t["name"].casefold(): t for t in new["tables"]}

        def ef(op: str, table: str, column: str | None = None, ops: list[dict[str, Any]] = ef_ops if snapshot else []) -> dict[str, Any] | None:  # noqa: B006
            return next((o for o in ops if o["op"] == op and o["table"].casefold() == table.casefold()
                         and (o["column"] or "").casefold() == (column or "").casefold()), None)

        def entry_of(name: str, change: str | None = None, before: str | None = None, service: str = new["service"]) -> dict[str, Any]:
            entry = tables.get(service, name)
            if change and not entry["code"]:
                entry["change"] = change
                if before:
                    entry["before"] = before
            return entry

        # Renommages de tables, sur instruction écrite seulement.
        origin: dict[str, str] = {}
        for k, y in b.items():
            if k in a:
                continue
            ops = [e["before"] for e in y.get("events") or [] if e["op"] == "rename_table"] or [o["before"] for o in ef_ops if snapshot
                   and o["op"] == "rename_table" and o["table"].casefold() == k]
            source = next((x.casefold() for x in ops if x.casefold() in a and x.casefold() not in b), None)
            if source:
                origin[k] = source
        moved = set(origin.values())

        for k in sorted(set(a) | set(b)):
            x, y = a.get(origin.get(k, k)), b.get(k)
            if y is None:
                if x is None or k in moved:
                    continue
                entry = entry_of(x["name"], "dropped")
                proof = (new.get("dropped") or {}).get(k) or ef("drop_table", x["name"])
                add(entry, _change("table_dropped", "supprimée", _at(proof or x), side=None if proof else "base"), sid)
                if proof and (replayed or snapshot):
                    _risk(entry, "high", "data_loss", f"La table « {x['name']} » est supprimée en base : ses données sont perdues sans reprise.", _at(proof))
                continue
            if x is None:
                add(entry_of(y["name"], "created"), _change("table_created", f"{len(y['columns'])} colonne(s)", _at(y)), sid)
                continue
            events = _events(y, len(x.get("events") or []))
            erased = (new.get("dropped") or {}).get(k)
            if erased and (erased != ((old or {}).get("dropped") or {}).get(k)):
                events = y.get("events") or []
                entry = entry_of(y["name"])
                add(entry, _change("table_recreated", "supprimée puis recréée", _at(erased)), sid)
                if replayed:
                    _risk(entry, "high", "data_loss", f"La table « {y['name']} » est supprimée puis recréée : ses données sont perdues sans reprise.",
                          _at(erased))
            else:
                erased = None
            if k in origin:
                proof = next((e for e in events if e["op"] == "rename_table"), None) or next(
                    o for o in ef_ops if o["op"] == "rename_table" and o["table"].casefold() == k)
                add(entry_of(y["name"], "renamed", x["name"]), _change("table_renamed", f"« {x['name']} » devenue « {y['name']} »", _at(proof)), sid)
            ca, cb = ({c["name"].casefold(): c for c in t["columns"]} for t in (x, y))
            renamed: dict[str, dict[str, Any]] = {}
            for e in [*events, *(o for o in ef_ops if snapshot and o["table"].casefold() == k)]:
                if e["op"] == "rename_column" and e["before"].casefold() in ca and e["column"].casefold() in cb and e["column"].casefold() not in ca:
                    renamed[e["column"].casefold()] = e
            taken = {e["before"].casefold() for e in renamed.values()}
            blurred = x.get("uncertain") or y.get("uncertain")

            def proof_of(op: str, column: str, trail: list[dict[str, Any]] = events, name: str = y["name"]) -> dict[str, Any] | None:
                return next((e for e in reversed(trail) if e["op"] == op and (e["column"] or "").casefold() == column.casefold()), None) or ef(op, name, column)

            for ck in sorted(set(ca) | set(cb)):
                p, q = ca.get(renamed[ck]["before"].casefold() if ck in renamed else ck), cb.get(ck)
                if q is None:
                    if p is None or ck in taken:
                        continue
                    proof = proof_of("drop_column", p["name"]) or erased
                    if blurred and proof is None:
                        continue  # une instruction non comprise : l'absence n'est pas affirmée
                    entry = entry_of(y["name"])
                    add(entry, _change("column_dropped", "supprimée", _at(proof or p), p["name"], side=None if proof else "base"), sid)
                    if proof and (replayed or snapshot) and not erased:
                        _risk(entry, "high", "data_loss", f"La colonne « {y['name']}.{p['name']} » est supprimée en base : ses données sont perdues "
                              "sans reprise.", _at(proof))
                    continue
                if p is None:
                    if blurred and q["path"] not in changed_paths:
                        continue
                    entry = entry_of(y["name"])
                    say = f"{q['type'] or 'type non lu'}, {_required(q['nullable'])}" + (", avec valeur par défaut" if q["has_default"] else "")
                    proof = proof_of("add_column", q["name"]) or q
                    add(entry, _change("column_created", say, _at(proof), q["name"]), sid)
                    if replayed and q["nullable"] is False and not q["has_default"]:
                        _risk(entry, "medium", "required_without_default", f"« {y['name']}.{q['name']} » est obligatoire et sans valeur par défaut : "
                              "la migration peut échouer si la table contient déjà des lignes.", _at(proof))
                    continue
                lost = proof_of("drop_column", q["name"]) if ck not in renamed else None
                if lost and not erased:
                    entry = entry_of(y["name"])
                    add(entry, _change("column_recreated", "supprimée puis recréée", _at(lost), q["name"]), sid)
                    if replayed or snapshot:
                        _risk(entry, "high", "data_loss", f"La colonne « {y['name']}.{q['name']} » est supprimée puis recréée : ses données sont perdues "
                              "sans reprise.", _at(lost))
                if ck in renamed:
                    add(entry_of(y["name"]), _change("column_renamed", f"« {p['name']} » devenue « {q['name']} »", _at(renamed[ck]), q["name"],
                                                     before=p["name"]), sid)
                if (p["type"], p["nullable"]) == (q["type"], q["nullable"]) or blurred and not proof_of("alter_column", q["name"]):
                    continue
                entry = entry_of(y["name"])
                proof = proof_of("alter_column", q["name"]) or q
                if p["type"] != q["type"]:
                    add(entry, _change("type_changed", f"{p['type']} → {q['type']}", _at(proof), q["name"]), sid)
                    if replayed or snapshot and proof is not q:
                        _risk(entry, "medium", "type_change", f"« {y['name']}.{q['name']} » change de type ({p['type']} → {q['type']}) : conversion des "
                              "données existantes à vérifier.", _at(proof))
                if p["nullable"] != q["nullable"]:
                    add(entry, _change("nullability_changed", f"{_required(p['nullable'])} → {_required(q['nullable'])}", _at(proof), q["name"]), sid)
                    if q["nullable"] is False and (replayed or snapshot and proof is not q):
                        _risk(entry, "medium", "required_without_default", f"« {y['name']}.{q['name']} » devient obligatoire : la migration échoue si des "
                              "lignes n'ont pas de valeur.", _at(proof))


_EF_OPS = {"DropColumn": "drop_column", "AddColumn": "add_column", "AlterColumn": "alter_column", "RenameColumn": "rename_column",
           "DropTable": "drop_table", "RenameTable": "rename_table"}
_EF_CALL_RE = re.compile(r"\bmigrationBuilder\s*\.\s*(" + "|".join(_EF_OPS) + r")\s*(?:<[^(]*>)?\s*\(")


def _ef_operations(files: Iterable[tuple[str, str]]) -> list[dict[str, Any]]:
    """Opérations écrites dans la méthode ``Up`` des migrations EF Core ; ``Down`` ne s'applique pas."""
    out = []
    for path, text in files:
        end = re.search(r"\bvoid\s+Down\s*\(", text)
        up = text[: end.start()] if end else text
        for m in _EF_CALL_RE.finditer(up):
            args = split_call_args(up, m.end() - 1) or []
            named = dict(x.groups() for x in (re.match(r'\s*(\w+)\s*:\s*"([^"]*)"\s*$', a) for a in args) if x)
            op, name, table = _EF_OPS[m.group(1)], named.get("name"), named.get("table")
            line = up.count("\n", 0, m.start()) + 1
            if op == "drop_table" and name:
                out.append({"op": op, "table": name, "column": None, "before": None, "path": path, "line": line})
            elif op == "rename_table" and name and named.get("newName"):
                out.append({"op": op, "table": named["newName"], "column": None, "before": name, "path": path, "line": line})
            elif table and name and op not in ("drop_table", "rename_table"):
                new = named.get("newName")
                if op == "rename_column" and not new:
                    continue
                out.append({"op": op, "table": table, "column": new if op == "rename_column" else name, "before": name if op == "rename_column" else None,
                            "path": path, "line": line})
    return out


def _risk(entry: dict[str, Any], severity: str, kind: str, detail: str, evidence: str) -> None:
    if not any(r["detail"] == detail for r in entry["risks"]):
        entry["risks"].append({"severity": severity, "kind": kind, "detail": detail, "evidence": evidence})


def _mismatch_key(m: dict[str, Any]) -> tuple[str, str, str]:
    # Sans le module : le déplacer n'introduit pas d'écart.
    return m["kind"], m["table"].casefold(), (m["column"] or "").casefold()


def _forgotten_schema(m: dict[str, Any], base: dict[str, Any]) -> dict[str, Any]:
    """Colonne ajoutée dans un schéma et pas dans un autre qui, jusque-là, suivait le code : un oubli de la PR, pas un retard ancien."""
    if m["severity"] != "low" or m["kind"] != "column_missing":
        return m
    late = {sid for x in base["mismatches"] if x["kind"] in ("column_missing", "table_missing") for sid in x["schemas"]}
    known = {s["id"] for s in base["schemas"] if s["compared"]}
    forgotten = [sid for sid in m["schemas"] if sid in known and sid not in late]
    if not forgotten:
        return m
    detail = m["detail"].split(" D'autres schémas lus")[0]
    return {**m, "severity": "medium", "detail": f"{detail} Schéma(s) à compléter : {', '.join(forgotten)}."}


def compare_models(base: dict[str, Any], head: dict[str, Any], changed_types: Iterable[str] = (), changed_paths: Iterable[str] = (),
                   ef_ops: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Tables touchées entre deux modèles, risques de migration et écarts code/base introduits ou résolus.

    ``changed_types`` : noms simples des classes modifiées, pour relever les dépôts d'accès (``Repository``) touchés.
    """
    tables = _Tables()
    _compare_code(base, head, tables)
    _compare_schemas(base, head, tables, set(changed_paths), ef_ops or [])
    by_id = {(e["service"], e["id"]): e for e in head["entities"]}
    changed = set(changed_types)
    for repo in head.get("repositories") or []:
        entity = by_id.get((repo["service"], repo["entity_id"]))
        if entity and repo["name"] in changed and entity["table_qualification"] != "UNKNOWN":
            entry = tables.items.get((entity["service"], entity["table"].casefold()))
            if entry is None:
                entry = tables.get(entity["service"], entity["table"], code=True)
                entry.update(change="access", entities=[entity["name"]], entity_ids=[entity["id"]])
            entry["access"].append({"component": repo["name"], "evidence": _at(repo)})
    before, after = ({_mismatch_key(m): m for m in model["mismatches"]} for model in (base, head))
    introduced = [_forgotten_schema(m, base) for k, m in after.items() if k not in before]
    # Une table d'outillage (historique Flyway, verrous) n'est pas une table de l'application.
    for key in [k for k, t in tables.items.items() if TOOL_TABLES.match(t["table"]) and not t["code"]]:
        del tables.items[key]
    order = {"renamed": 0, "dropped": 1, "modified": 2, "created": 3, "access": 4}
    return {
        "tables": sorted(tables.items.values(), key=lambda t: (order[t["change"]], t["service"], t["table"].casefold())),
        "introduced_mismatches": introduced,
        "resolved_mismatches": [m for k, m in before.items() if k not in after],
    }


def _edited_migrations(old: dict[str, str], new: dict[str, str]) -> list[dict[str, Any]]:
    """Migrations Flyway versionnées déjà présentes dans la base de la PR, puis modifiées ou retirées."""
    out = []
    for path, oid in sorted(old.items()):
        if not VERSIONED_RE.match(PurePosixPath(path).name) or new.get(path) == oid:
            continue
        moved = next((p for p, o in new.items() if o == oid and p not in old), None)
        if moved and PurePosixPath(moved).name == PurePosixPath(path).name:
            continue  # déplacée sans changement : Flyway ne regarde ni le dossier ni la date
        verb = "modifiée" if path in new else f"renommée en « {PurePosixPath(moved).name} »" if moved else "supprimée"
        out.append({"severity": "high", "kind": "applied_migration_edited", "path": path,
                    "detail": f"« {PurePosixPath(path).name} » est {verb} alors qu'elle existait déjà : Flyway refusera de démarrer sur une base où "
                              "elle a été appliquée.", "evidence": f"{path}:1"})
    return out


def analyze_data_impact(git_root: Path, base_sha: str, head_sha: str, changed_paths: Iterable[str],
                        changed_types: Iterable[str] = ()) -> dict[str, Any]:
    """Impact d'un commit ou d'une PR sur les données, preuves ``fichier:ligne`` à l'appui."""
    empty: dict[str, Any] = {"tables": [], "introduced_mismatches": [], "resolved_mismatches": [], "migrations": [], "limits": [],
                             "analyzed": False}
    changed_paths = set(changed_paths)
    if not any(PurePosixPath(p).suffix.lower() in _MODEL_SUFFIXES for p in changed_paths):
        return {**empty, "note": "Aucun fichier de code, de configuration ou de script SQL modifié."}
    old, new = _blobs(git_root, base_sha), _blobs(git_root, head_sha)
    with tempfile.TemporaryDirectory(prefix="myarchitec-model-") as tmp:
        models = []
        for side, blobs in (("base", old), ("head", new)):
            dest = Path(tmp).resolve() / side / (git_root.resolve().name or "application")
            dest.mkdir(parents=True)
            _write_tree(git_root, blobs, dest)
            models.append(extract_data_model(dest))
        migrations = ((p, (dest / p).read_text(encoding="utf-8-sig", errors="replace")) for p in sorted(changed_paths)
                      if p.endswith(".cs") and not p.endswith(".Designer.cs") and p in new and p not in old)
        ef_ops = _ef_operations((p, t) for p, t in migrations if "migrationBuilder" in t)
    result = compare_models(models[0], models[1], changed_types, changed_paths, ef_ops)
    limits = [f"{x['path']}:{x['line']} : {x['detail']}" for x in models[1]["limits"] if x["path"] in changed_paths]
    return {**empty, **result, "migrations": _edited_migrations(old, new), "limits": limits, "analyzed": True,
            "note": models[1]["coverage"]["note"]}
