"""Schéma physique lu dans les scripts SQL : rejeu ordonné des ``CREATE``/``ALTER``/``DROP``.

Lecteur tolérant, sans dépendance ni connexion : il couvre le DDL courant de PostgreSQL, MySQL, H2,
Oracle et SQL Server. Une instruction de table qu'il ne sait pas interpréter rend la table
``uncertain`` : aucun écart de colonne n'est alors affirmé sur elle.
"""

from __future__ import annotations

from pathlib import PurePosixPath
import re
from typing import Any

VENDORS = frozenset(
    {"h2", "hsqldb", "mysql", "mariadb", "postgres", "postgresql", "oracle", "sqlserver", "mssql", "sqlite", "db2"}
)
# « V12__x.sql », et « 2017…__x.sql » quand le projet a retiré le préfixe : ne s'applique qu'une fois.
VERSIONED_RE = re.compile(r"^V?\d[\d._]*__.*\.sql$", re.I)
FLYWAY_RE = re.compile(r"^(?P<kind>[VRUB])(?P<version>[\d._]*)__.*\.sql$", re.I)
_VARIABLE = "__var_"
_TOKEN_RE = re.compile(
    r"""
    (?P<ident>"(?:[^"]|"")*"|`[^`]*`|\[[^\]]*\])
  | (?P<string>N?'(?:[^']|'')*')
  | (?P<word>[A-Za-z_\u00c0-\uffff][\w$\#\u00c0-\uffff]*)
  | (?P<num>\d+(?:\.\d+)?)
  | (?P<punct>[^\s])
    """,
    re.X,
)
_TABLE_CONSTRAINTS = frozenset(
    {"CONSTRAINT", "PRIMARY", "FOREIGN", "UNIQUE", "CHECK", "KEY", "INDEX", "EXCLUDE", "FULLTEXT", "SPATIAL", "PERIOD"}
)
# Ce qui ferme le type d'une colonne et ouvre ses contraintes.
_COLUMN_STOP = frozenset(
    {"NOT", "NULL", "PRIMARY", "UNIQUE", "DEFAULT", "REFERENCES", "CHECK", "CONSTRAINT", "GENERATED", "IDENTITY",
     "AUTO_INCREMENT", "AUTOINCREMENT", "COMMENT", "COLLATE", "ON", "AS", "ENABLE", "DISABLE", "FIRST", "AFTER"}
)


# « key varchar(255) » est une colonne, « KEY idx (a) » un index : le mot suivant tranche.
_SQL_TYPES = frozenset(
    "INT INTEGER BIGINT SMALLINT TINYINT MEDIUMINT NUMBER NUMERIC DECIMAL FLOAT DOUBLE REAL MONEY VARCHAR VARCHAR2 "
    "NVARCHAR NVARCHAR2 CHAR NCHAR CHARACTER TEXT NTEXT CLOB NCLOB BLOB BYTEA BINARY VARBINARY LONGTEXT MEDIUMTEXT "
    "TINYTEXT DATE TIME TIMESTAMP TIMESTAMPTZ DATETIME DATETIME2 DATETIMEOFFSET BOOLEAN BOOL BIT UUID UNIQUEIDENTIFIER "
    "JSON JSONB XML SERIAL BIGSERIAL ENUM RAW INTERVAL INET".split()
)


def _is_constraint(part: list[_Tok]) -> bool:
    if part[0].kind != "word" or part[0].up not in _TABLE_CONSTRAINTS or len(part) < 2:
        return False
    return not (part[0].up in ("KEY", "INDEX", "PERIOD", "CHECK") and part[1].up in _SQL_TYPES)


class _Tok:
    __slots__ = ("kind", "text", "up", "line")

    def __init__(self, kind: str, text: str, line: int) -> None:
        self.kind, self.text, self.line = kind, text, line
        self.up = text.upper() if kind == "word" else text


def _blank_comments(sql: str) -> str:
    """Remplace commentaires et corps ``$$…$$`` par des blancs, lignes conservées."""

    def blank(m: re.Match[str]) -> str:
        if m.group(0)[0] in "'\"`":
            return m.group(0)
        return re.sub(r"[^\n]", " ", m.group(0))

    return re.sub(
        r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"|`[^`]*`|--[^\n]*|/\*.*?\*/|\$(\w*)\$.*?\$\1\$|(?m:^\s*\#[^\n]*)",
        blank, sql, flags=re.S,
    )


def _statements(sql: str) -> list[list[_Tok]]:
    out: list[list[_Tok]] = []
    cur: list[_Tok] = []
    line, pos = 1, 0
    # Variables Flyway et psql : « ${schema}.t » désigne la table t d'un schéma choisi au déploiement.
    text = _blank_comments(re.sub(r"\$\{([\w.-]+)\}", lambda m: _VARIABLE + re.sub(r"\W", "_", m.group(1)), sql))
    for m in _TOKEN_RE.finditer(text):
        line += text.count("\n", pos, m.start())
        pos = m.start()
        tok = _Tok(str(m.lastgroup), m.group(0), line)
        starts_line = not text[text.rfind("\n", 0, m.start()) + 1 : m.start()].strip()
        if tok.text == ";" or (starts_line and tok.up in ("GO", "/")):
            if cur:
                out.append(cur)
            cur = []
            continue
        cur.append(tok)
    if cur:
        out.append(cur)
    return out


def unquote(text: str) -> str:
    return text[1:-1] if len(text) > 1 and text[0] in "\"`[" else text


class _Reader:
    def __init__(self, toks: list[_Tok]) -> None:
        self.toks, self.i = toks, 0

    def peek(self, ahead: int = 0) -> str:
        j = self.i + ahead
        return self.toks[j].up if j < len(self.toks) else ""

    def accept(self, *words: str) -> bool:
        if all(self.peek(k) == w for k, w in enumerate(words)):
            self.i += len(words)
            return True
        return False

    def name(self) -> tuple[str | None, str] | None:
        """``schema.table`` ou ``table`` ; ``None`` si le lecteur n'est pas sur un identifiant."""
        parts: list[str] = []
        while self.i < len(self.toks) and self.toks[self.i].kind in ("word", "ident"):
            parts.append(unquote(self.toks[self.i].text))
            self.i += 1
            if self.peek() != ".":
                break
            self.i += 1
        if not parts:
            return None
        schema = parts[-2] if len(parts) > 1 else None
        return (None if schema and schema.startswith(_VARIABLE) else schema, parts[-1])

    def group(self) -> list[_Tok] | None:
        """Contenu de la parenthèse ouvrante courante."""
        if self.peek() != "(":
            return None
        depth, start = 0, self.i + 1
        while self.i < len(self.toks):
            if self.toks[self.i].text == "(":
                depth += 1
            elif self.toks[self.i].text == ")":
                depth -= 1
                if not depth:
                    self.i += 1
                    return self.toks[start : self.i - 1]
            self.i += 1
        return self.toks[start:]


def _split(toks: list[_Tok]) -> list[list[_Tok]]:
    parts: list[list[_Tok]] = [[]]
    depth = 0
    for t in toks:
        if t.text == "," and not depth:
            parts.append([])
            continue
        depth += (t.text == "(") - (t.text == ")")
        parts[-1].append(t)
    return [p for p in parts if p]


def _names(toks: list[_Tok] | None) -> list[str]:
    return [unquote(p[0].text) for p in _split(toks or []) if p[0].kind in ("word", "ident")]


def _key(name: str) -> str:
    return name.casefold()


def table_key(tables: dict[str, dict[str, Any]], schema: str | None, name: str) -> str:
    """Clé d'une table : son nom, ou ``schéma.nom`` si le nom seul désigne déjà la table d'un autre schéma."""
    k = _key(name)
    qualified = f"{_key(schema)}.{k}" if schema else k
    other = tables.get(k, {}).get("schema")
    if qualified in tables or (schema and other and _key(other) != _key(schema)):
        return qualified
    return k


def _new_table(name: str, schema: str | None, path: str, line: int) -> dict[str, Any]:
    return {"name": name, "schema": schema, "path": path, "line": line, "columns": {}, "primary_key": [],
            "foreign_keys": [], "indexes": [], "uncertain": False, "events": []}


def _event(table: dict[str, Any], op: str, tok: _Tok, path: str, column: str | None = None, before: str | None = None) -> None:
    """Trace d'une instruction ``ALTER`` : ce qu'elle fait, et la ligne qui le dit."""
    table["events"].append({"op": op, "column": column, "before": before, "path": path, "line": tok.line})


def _references(r: _Reader, columns: list[str], line: int) -> dict[str, Any] | None:
    target = r.name()
    if not target:
        return None
    cols = _names(r.group()) if r.peek() == "(" else []
    return {"columns": columns, "table": target[1], "target_columns": cols, "line": line}


def _column(toks: list[_Tok], table: dict[str, Any], path: str) -> None:
    name = unquote(toks[0].text)
    i, type_parts, depth = 1, [], 0
    while i < len(toks) and (depth or toks[i].up not in _COLUMN_STOP):
        depth += (toks[i].text == "(") - (toks[i].text == ")")
        type_parts.append(toks[i].text)
        i += 1
    sql_type = re.sub(r"\s*([(),])\s*", r"\1", " ".join(type_parts))
    col: dict[str, Any] = {"name": name, "type": sql_type or None, "nullable": True, "pk": False, "unique": False,
                           "has_default": bool(re.match(r"(?:big|small)?serial", sql_type, re.I)),
                           "path": path, "line": toks[0].line}
    r = _Reader(toks)
    r.i = i
    while r.i < len(toks):
        if r.accept("NOT", "NULL"):
            col["nullable"] = False
        elif r.accept("PRIMARY", "KEY"):
            col["pk"], col["nullable"] = True, False
            table["primary_key"] = [name]
        elif r.accept("UNIQUE"):
            col["unique"] = True
        elif r.peek() in ("DEFAULT", "GENERATED", "IDENTITY", "AUTO_INCREMENT", "AUTOINCREMENT", "AS"):
            col["has_default"] = True
            r.i += 1
            if r.peek() == "NULL":  # « DEFAULT NULL » ne rend pas la valeur facultative à l'insertion d'un NOT NULL
                r.i += 1
        elif r.accept("REFERENCES"):
            fk = _references(r, [name], toks[0].line)
            if fk:
                table["foreign_keys"].append(fk)
        elif r.peek() == "(":
            r.group()
        else:
            r.i += 1
    table["columns"][_key(name)] = col


def _constraint(toks: list[_Tok], table: dict[str, Any]) -> bool:
    r = _Reader(toks)
    if r.accept("CONSTRAINT") and r.peek() not in _TABLE_CONSTRAINTS:
        r.i += 1
    if r.accept("PRIMARY", "KEY"):
        while r.i < len(toks) and r.peek() != "(":
            r.i += 1
        table["primary_key"] = _names(r.group())
        for c in table["primary_key"]:
            if _key(c) in table["columns"]:
                table["columns"][_key(c)].update(pk=True, nullable=False)
        return True
    if r.accept("FOREIGN", "KEY"):
        while r.i < len(toks) and r.peek() != "(":
            r.i += 1
        cols = _names(r.group())
        if r.accept("REFERENCES"):
            fk = _references(r, cols, toks[0].line)
            if fk:
                table["foreign_keys"].append(fk)
        return True
    unique = r.accept("UNIQUE")
    if unique or r.peek() in ("KEY", "INDEX"):
        while r.i < len(toks) and r.peek() != "(":
            r.i += 1
        cols = _names(r.group())
        if cols:
            table["indexes"].append({"columns": cols, "unique": unique})
            if unique and len(cols) == 1 and _key(cols[0]) in table["columns"]:
                table["columns"][_key(cols[0])]["unique"] = True
        return True
    return r.peek() in ("CHECK", "EXCLUDE", "FULLTEXT", "SPATIAL", "PERIOD")


def _create_table(r: _Reader, tables: dict[str, dict[str, Any]], path: str, line: int) -> None:
    exists_ok = r.accept("IF", "NOT", "EXISTS")
    name = r.name()
    if not name:
        return
    key = table_key(tables, name[0], name[1])
    if exists_ok and key in tables:
        return
    table = _new_table(name[1], name[0], path, line)
    tables[key] = table
    body = r.group()
    if body is None:  # CREATE TABLE … AS SELECT / LIKE : colonnes non lisibles ici
        table["uncertain"] = True
        return
    later: list[list[_Tok]] = []
    for part in _split(body):
        if part[0].kind == "word" and part[0].up == "LIKE":
            table["uncertain"] = True
        elif _is_constraint(part):
            later.append(part)
        elif part[0].kind in ("word", "ident"):
            _column(part, table, path)
    for part in later:
        _constraint(part, table)
    if r.peek() == "AS":
        table["uncertain"] = True


def _drop_column(table: dict[str, Any], name: str) -> None:
    k = _key(name)
    table["columns"].pop(k, None)
    table["foreign_keys"] = [fk for fk in table["foreign_keys"] if k not in map(_key, fk["columns"])]
    table["indexes"] = [ix for ix in table["indexes"] if k not in map(_key, ix["columns"])]


def _rename_column(table: dict[str, Any], old: str, new: str) -> bool:
    col = table["columns"].pop(_key(old), None)
    if col is None:
        return False
    col["name"] = new
    table["columns"][_key(new)] = col
    for group in [table["primary_key"], *(fk["columns"] for fk in table["foreign_keys"]),
                  *(ix["columns"] for ix in table["indexes"])]:
        group[:] = [new if _key(c) == _key(old) else c for c in group]
    return True


def _rename_table(tables: dict[str, dict[str, Any]], old: str, new: str) -> None:
    table = tables.pop(_key(old), None)
    if table is None:
        return
    table["name"] = new
    tables[_key(new)] = table
    for other in tables.values():
        for fk in other["foreign_keys"]:
            if _key(fk["table"]) == _key(old):
                fk["table"] = new


def _alter_action(toks: list[_Tok], table: dict[str, Any], tables: dict[str, dict[str, Any]], path: str) -> bool:
    r = _Reader(toks)
    while r.peek() == "WITH" or (r.peek() in ("CHECK", "NOCHECK") and r.peek(1) == "ADD"):
        r.i += 1  # SQL Server : ALTER TABLE t WITH CHECK ADD CONSTRAINT …
    if r.peek() == "CHECK" and r.peek(1) == "CONSTRAINT":
        return True
    if r.accept("ADD"):
        r.accept("COLUMN")
        r.accept("IF", "NOT", "EXISTS")
        if r.peek() == "(":
            ok = True
            for part in _split(r.group() or []):
                if _is_constraint(part):
                    ok = _constraint(part, table) and ok
                else:
                    _column(part, table, path)
                    _event(table, "add_column", part[0], path, unquote(part[0].text))
            return ok
        rest = toks[r.i :]
        if not rest:
            return False
        if _is_constraint(rest):
            return _constraint(rest, table) or "DEFAULT" in {t.up for t in rest}
        _column(rest, table, path)
        _event(table, "add_column", rest[0], path, unquote(rest[0].text))
        return True
    if r.accept("DROP"):
        if r.peek() in ("CONSTRAINT", "PRIMARY", "INDEX", "KEY", "FOREIGN"):
            return True  # la clé perdue ne change pas les colonnes
        r.accept("COLUMN")
        r.accept("IF", "EXISTS")
        targets = _names(r.group()) if r.peek() == "(" else [n[1]] if (n := r.name()) else []
        for t in targets:
            _drop_column(table, t)
            _event(table, "drop_column", toks[0], path, t)
        return bool(targets)
    if r.accept("RENAME"):
        if r.accept("TO") or r.accept("AS"):
            new = r.name()
            if new:
                _event(table, "rename_table", toks[0], path, before=table["name"])
                _rename_table(tables, table["name"], new[1])
            return bool(new)
        if r.peek() in ("CONSTRAINT", "INDEX", "KEY"):
            return True
        r.accept("COLUMN")
        old = r.name()
        new = r.name() if old and r.accept("TO") else None
        if not (old and new and _rename_column(table, old[1], new[1])):
            return False
        _event(table, "rename_column", toks[0], path, new[1], old[1])
        return True
    if r.accept("CHANGE"):  # MySQL : CHANGE [COLUMN] ancien nouveau définition
        r.accept("COLUMN")
        old = r.name()
        if not old or r.i >= len(toks) or not _rename_column(table, old[1], unquote(toks[r.i].text)):
            return False
        name = unquote(toks[r.i].text)
        if _key(name) != _key(old[1]):
            _event(table, "rename_column", toks[0], path, name, old[1])
        _event(table, "alter_column", toks[0], path, name)
        _column(toks[r.i :], table, path)
        return True
    if r.peek() in ("MODIFY", "ALTER"):
        r.i += 1
        r.accept("COLUMN")
        if r.peek() == "(":
            for part in _split(r.group() or []):
                _column(part, table, path)
                _event(table, "alter_column", part[0], path, unquote(part[0].text))
            return True
        start = r.i
        name = r.name()
        col = table["columns"].get(_key(name[1])) if name else None
        if col is None or name is None:
            return False
        _event(table, "alter_column", toks[0], path, name[1])
        if r.accept("SET", "NOT", "NULL"):
            col["nullable"] = False
        elif r.accept("DROP", "NOT", "NULL"):
            col["nullable"] = True
        elif r.accept("SET", "DEFAULT"):
            col["has_default"] = True
        elif r.accept("DROP", "DEFAULT"):
            col["has_default"] = False
        elif r.accept("TYPE") or r.accept("SET", "DATA", "TYPE"):
            col["type"] = re.sub(r"\s*([(),])\s*", r"\1", " ".join(t.text for t in toks[r.i :])).split(" USING ")[0]
        elif r.peek() in ("SET", "DROP", "ADD", "RESTART"):
            return True
        else:
            pk = col["pk"]
            _column(toks[start:], table, path)
            table["columns"][_key(name[1])]["pk"] = pk
        return True
    return r.peek() in ("ENABLE", "DISABLE", "OWNER", "SET", "COMMENT", "ENGINE", "CONVERT", "DEFAULT", "AUTO_INCREMENT",
                        "REPLICA", "VALIDATE", "CLUSTER", "INHERIT", "FORCE", "CHARACTER", "ATTACH", "DETACH")


def apply_sql(sql: str, path: str, tables: dict[str, dict[str, Any]], limits: list[dict[str, Any]],
              views: set[str] | None = None, dropped: dict[str, dict[str, Any]] | None = None) -> None:
    """Applique le DDL de ``sql`` à ``tables`` (indexées par nom replié) ; ``dropped`` reçoit les ``DROP TABLE``."""
    for toks in _statements(sql):
        r = _Reader(toks)
        line = toks[0].line
        if r.accept("CREATE"):
            r.accept("OR", "REPLACE") or r.accept("OR", "ALTER")
            while r.peek() in ("FORCE", "MATERIALIZED", "EDITIONABLE"):
                r.i += 1
            if r.accept("VIEW"):
                r.accept("IF", "NOT", "EXISTS")
                view = r.name()
                if view and views is not None:
                    views.add(_key(view[1]))
                continue
            if r.peek() in ("GLOBAL", "LOCAL"):
                r.i += 1
            if r.peek() in ("TEMP", "TEMPORARY"):
                continue
            while r.peek() in ("UNLOGGED", "CACHED", "MEMORY", "COLUMN", "ROW", "CLUSTERED", "NONCLUSTERED"):
                r.i += 1
            unique = r.accept("UNIQUE")
            while r.peek() in ("CLUSTERED", "NONCLUSTERED"):
                r.i += 1
            if r.accept("TABLE"):
                if r.peek() != "#":
                    _create_table(r, tables, path, line)
            elif r.accept("INDEX"):
                while r.i < len(toks) and r.peek() != "ON":
                    r.i += 1
                r.accept("ON")
                r.accept("ONLY")
                target = r.name()
                if r.accept("USING"):
                    r.i += 1
                cols = _names(r.group())
                table = tables.get(table_key(tables, *target)) if target else None
                if table is not None and cols:
                    table["indexes"].append({"columns": cols, "unique": unique})
                    if unique and len(cols) == 1 and _key(cols[0]) in table["columns"]:
                        table["columns"][_key(cols[0])]["unique"] = True
        elif r.accept("DROP", "TABLE"):
            r.accept("IF", "EXISTS")
            while name := r.name():
                gone = tables.pop(table_key(tables, *name), None)
                if gone is not None and dropped is not None:
                    dropped[_key(gone["name"])] = {"path": path, "line": line}
                if not r.accept(","):
                    break
        elif r.accept("RENAME", "TABLE"):
            old = r.name()
            new = r.name() if r.accept("TO") else None
            if old and new and _key(old[1]) in tables:
                _event(tables[_key(old[1])], "rename_table", toks[0], path, before=tables[_key(old[1])]["name"])
                _rename_table(tables, old[1], new[1])
        elif r.accept("ALTER", "TABLE"):
            r.accept("IF", "EXISTS")
            r.accept("ONLY")
            target = r.name()
            table = tables.get(table_key(tables, *target)) if target else None
            if table is None:
                if target:
                    limits.append({"kind": "alter_unknown_table", "path": path, "line": line,
                                   "detail": f"ALTER TABLE {target[1]} : table non créée dans ce lot de scripts."})
                continue
            previous: list[_Tok] = []
            for part in _split(toks[r.i :]):
                # SQL Server et Oracle : « ADD a INT, b INT » ne répète pas le verbe.
                if previous and part[0].up not in ("ADD", "DROP", "ALTER", "MODIFY", "RENAME", "CHANGE"):
                    part = [*previous, *part]
                previous = [part[0]] if part[0].up in ("ADD", "DROP") else []
                if previous and len(part) > 1 and part[1].up == "COLUMN":
                    previous.append(part[1])
                if not _alter_action(part, table, tables, path):
                    table["uncertain"] = True
                    limits.append({"kind": "unread_alter", "path": path, "line": line,
                                   "detail": f"ALTER TABLE {table['name']} non interprété : colonnes incertaines."})


def migration_set_key(rel: str) -> str:
    """Le lot auquel appartient un script : même répertoire, ou même racine Flyway et même moteur."""
    p = PurePosixPath(rel)
    if FLYWAY_RE.match(p.name):
        parts = p.parts[:-1]
        for i in range(len(parts) - 1, -1, -1):
            if parts[i].lower() in ("migration", "migrations"):
                vendor = next((x for x in parts[i + 1 :] if x.lower() in VENDORS), None)
                return "/".join([*parts[: i + 1], *([vendor] if vendor else [])])
    return p.parent.as_posix()


def script_order(rel: str) -> tuple[Any, ...]:
    m = FLYWAY_RE.match(PurePosixPath(rel).name)
    if not m or m["kind"].upper() == "R":
        return (1, (), rel)
    return (0, tuple(int(x) for x in re.findall(r"\d+", m["version"])), rel)


def read_sql_sets(files: list[tuple[str, str, str]]) -> list[dict[str, Any]]:
    """``(service, chemin, contenu)`` → un schéma final par lot de scripts qui crée au moins une table."""
    groups: dict[tuple[str, str], list[tuple[str, str]]] = {}
    for service, rel, text in files:
        m = FLYWAY_RE.match(PurePosixPath(rel).name)
        if m and m["kind"].upper() == "U":
            continue  # annulation : ne s'applique pas au rejeu nominal
        groups.setdefault((service, migration_set_key(rel)), []).append((rel, text))
    out: list[dict[str, Any]] = []
    for (service, key), scripts in sorted(groups.items()):
        tables: dict[str, dict[str, Any]] = {}
        limits: list[dict[str, Any]] = []
        views: set[str] = set()
        dropped: dict[str, dict[str, Any]] = {}
        ordered = sorted(scripts, key=lambda s: script_order(s[0]))
        for rel, text in ordered:
            apply_sql(text, rel, tables, limits, views, dropped)
        if tables:
            vendor = next((x.lower() for x in reversed(key.split("/")) if x.lower() in VENDORS), None)
            out.append({"id": key, "service": service, "origin": "sql", "vendor": vendor,
                        "scripts": [rel for rel, _ in ordered], "tables": tables, "limits": limits, "views": views,
                        "dropped": dropped,
                        # Un ALTER sur une table jamais créée : le lot n'est qu'une partie de l'historique.
                        "partial": any(x["kind"] == "alter_unknown_table" for x in limits)})
    return out
