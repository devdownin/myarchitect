"""Entités Python : SQLAlchemy (déclaratif et ``Table``), SQLModel et Django, lues par le module ``ast`` sans rien exécuter.

Un nom écrit est ``DECLARED``, un nom de convention ``INFERRED``, un nom calculé ``UNKNOWN``. Une classe de base absente du
dépôt rend l'entité ``incomplete`` : ses colonnes héritées peuvent manquer, et rien n'est affirmé sur elles.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator
import re
from typing import Any
import warnings

_ORM_RE = re.compile(r"\b(?:sqlalchemy|sqlmodel|flask_sqlalchemy|flask_appbuilder|django)\b|__tablename__|\bmodels\.Model\b|\bmapped_column\(")
_COLUMN_CALLS = frozenset({"Column", "mapped_column"})
_RELATION_CALLS = frozenset({"relationship", "Relationship"})
_WRAPPERS = frozenset({"deferred", "column_property"})
_ANNOTATED = frozenset({"Mapped", "WriteOnlyMapped", "DynamicMapped"})
_COLLECTIONS = frozenset({"list", "List", "set", "Set", "Sequence", "Collection", "dict", "Dict"})
_NOT_TYPES = frozenset({"ForeignKey", "Identity", "Sequence", "Computed", "CheckConstraint", "FetchedValue"})
_DJANGO_LINKS = {"ForeignKey": "N-1", "OneToOneField": "1-1", "ManyToManyField": "N-N"}
_DJANGO_VIRTUAL = frozenset({"GenericForeignKey", "GenericRelation", "GeneratedField"})
# Bases de bibliothèque qui n'apportent aucune colonne.
_NEUTRAL_BASES = frozenset({"object", "Model", "SQLModel", "Base", "DeclarativeBase", "MappedAsDataclass", "AsyncAttrs", "Generic", "ABC", "Protocol", "DeclarativeBaseNoMeta"})


def _name(node: ast.AST | None) -> str:
    """Dernier mot d'un nom, d'un attribut, d'un appel ou d'un générique : ``db.Column(…)`` donne ``Column``."""
    if isinstance(node, ast.Call):
        return _name(node.func)
    if isinstance(node, ast.Subscript):
        return _name(node.value)
    return node.attr if isinstance(node, ast.Attribute) else node.id if isinstance(node, ast.Name) else ""


def _const(node: ast.AST | None) -> Any:
    return node.value if isinstance(node, ast.Constant) else None


def _kw(call: ast.Call, name: str) -> ast.expr | None:
    return next((k.value for k in call.keywords if k.arg == name), None)


def _union(node: ast.expr) -> tuple[ast.expr, bool]:
    """``(type, vrai si None est admis)`` pour ``X | None`` et ``Optional[X]``."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        try:
            return _union(ast.parse(node.value, mode="eval").body)
        except SyntaxError:
            return node, False
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        left, right = node.left, node.right
        if _const(right) is None and isinstance(right, ast.Constant):
            return _union(left)[0], True
        if _const(left) is None and isinstance(left, ast.Constant):
            return _union(right)[0], True
    if isinstance(node, ast.Subscript) and _name(node) == "Optional":
        return _union(node.slice)[0], True
    if isinstance(node, ast.Subscript) and _name(node) == "Annotated":
        return _union(node.slice.elts[0]) if isinstance(node.slice, ast.Tuple) and node.slice.elts else (node.slice, False)
    return node, False


def _returned(fn: ast.FunctionDef) -> ast.expr | None:
    found = [n.value for n in ast.walk(fn) if isinstance(n, ast.Return) and n.value is not None]
    return found[0] if len(found) == 1 else None


class PythonOrmReader:
    """Deux passes, comme les lecteurs Java et C# : ``add`` indexe chaque fichier, ``build`` rend les entités."""

    def __init__(self) -> None:
        self.classes: dict[tuple[str, str], dict[str, Any]] = {}
        self.by_name: dict[tuple[str, str], list[dict[str, Any]]] = {}
        self.tables: list[dict[str, Any]] = []
        self.app_labels: dict[tuple[str, str], str] = {}
        self.user_models: dict[str, str] = {}
        self.limits: list[dict[str, Any]] = []

    # --- Passe 1 : index -------------------------------------------------------------------------
    def add(self, service: str, rel: str, text: str) -> None:
        folder, _, filename = rel.rpartition("/")
        if filename == "apps.py" and (m := re.search(r"^\s+label\s*=\s*[\"'](\w+)[\"']", text, re.M)):
            self.app_labels[service, folder] = m[1]
        if m := re.search(r"^AUTH_USER_MODEL\s*=\s*[\"']([\w.]+)[\"']", text, re.M):
            self.user_models[service] = m[1]
        # Un socle sans import d'ORM peut porter des colonnes : la classe est gardée si elle ressemble à un modèle.
        if not _ORM_RE.search(text) or "/migrations/" in f"/{rel}" or "/alembic/versions/" in f"/{rel}":
            return
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", SyntaxWarning)
                tree = ast.parse(text)
        except (SyntaxError, ValueError, RecursionError):
            if re.search(r"__tablename__|\bmodels\.Model\b|table\s*=\s*True", text):
                self.limits.append({"kind": "python_unread", "path": rel, "line": 1, "detail": "Fichier Python illisible : ses tables ne sont pas lues."})
            return
        module = rel.removesuffix(".py").removesuffix("/__init__").replace("/", ".")
        constants = {t.id: n.value.value for n in tree.body if isinstance(n, ast.Assign) and isinstance(n.value, ast.Constant) and isinstance(n.value.value, str)
                     for t in n.targets if isinstance(t, ast.Name)}
        origins = {a.asname or a.name: f"{n.module or ''}.{a.name}" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) for a in n.names}
        stars = [n.module for n in tree.body if isinstance(n, ast.ImportFrom) and n.module and any(a.name == "*" for a in n.names)]
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                cls = {"name": node.name, "qname": f"{module}.{node.name}", "module": module, "service": service, "path": rel, "node": node,
                       "constants": constants, "origins": origins, "stars": stars, "django": "django" in text}
                self.classes.setdefault((service, cls["qname"]), cls)
                self.by_name.setdefault((service, node.name), []).append(cls)
        for node in tree.body:
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call) and _name(node.value) == "Table" and len(node.value.args) >= 2 \
                    and "sqlalchemy" in text and isinstance(node.targets[0], ast.Name):
                self.tables.append({"variable": node.targets[0].id, "module": module, "service": service, "path": rel, "node": node, "constants": constants})

    # --- Classes et héritage ---------------------------------------------------------------------
    def _find(self, cls: dict[str, Any], name: str) -> dict[str, Any] | None:
        """Classe nommée depuis ``cls`` : même module, puis module importé, puis seule classe de ce nom."""
        found = self.by_name.get((cls["service"], name.rsplit(".", 1)[-1]), [])
        if found:
            here = [c for c in found if c["module"] == cls["module"]]
            hint = cls["origins"].get(name, "").rpartition(".")[0].strip(".")
            hints = [hint] if hint else cls["stars"]
            exact = [c for c in found if any(c["module"] == h or c["module"].endswith(f".{h}") for h in hints)]
            inside = [c for c in found if any(f".{h}." in f".{c['module']}." for h in hints)]
            # Un nom importé d'un autre module que les siens est un homonyme, pas la classe cherchée.
            found = here or exact or inside or ([] if hint else found)
        return found[0] if len(found) == 1 else None

    def _bases(self, cls: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
        known, unknown = [], []
        for b in cls["node"].bases:
            name = _name(b)
            base = self._find(cls, name)
            if base is not None and base is not cls:
                known.append(base)
            elif name and name not in _NEUTRAL_BASES:
                unknown.append(name)
        return known, unknown

    def _ancestors(self, cls: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
        """Ancêtres du dépôt, du plus proche au plus lointain, et noms des bases qu'il ne contient pas."""
        out, missing, queue = [], [], [cls]
        while queue:
            known, unknown = self._bases(queue.pop(0))
            missing += unknown
            for b in known:
                if b is not cls and b not in out:
                    out.append(b)
                    queue.append(b)
        return out, missing

    @staticmethod
    def _body(cls: dict[str, Any]) -> Iterator[tuple[str, ast.expr | None, ast.expr | None, int]]:
        """``(nom, annotation, valeur, ligne)`` de chaque champ ; un ``@declared_attr`` vaut ce qu'il rend."""
        for n in cls["node"].body:
            if isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name):
                yield n.target.id, n.annotation, n.value, n.lineno
            elif isinstance(n, ast.Assign):
                for t in n.targets:
                    if isinstance(t, ast.Name):
                        yield t.id, None, n.value, n.lineno
            elif isinstance(n, ast.FunctionDef) and any(_name(d) in ("declared_attr", "directive") or _name(getattr(d, "value", None)) == "declared_attr" for d in n.decorator_list):
                yield n.name, n.returns, _returned(n), n.lineno

    def _field(self, cls: dict[str, Any], name: str) -> ast.expr | None:
        return next((v for n, _a, v, _l in self._body(cls) if n == name), None)

    def _tabled(self, cls: dict[str, Any]) -> bool:
        """Vrai si la classe nomme sa table ; ``__tablename__ = None`` ne nomme rien."""
        said = self._field(cls, "__tablename__")
        return said is not None and not (isinstance(said, ast.Constant) and said.value is None)

    @staticmethod
    def _string(node: ast.expr | None, constants: dict[str, str]) -> str | None:
        said = _const(node)
        return said if isinstance(said, str) else constants.get(node.id) if isinstance(node, ast.Name) else None

    @staticmethod
    def _meta(cls: dict[str, Any]) -> dict[str, ast.expr]:
        meta = next((n for n in cls["node"].body if isinstance(n, ast.ClassDef) and n.name == "Meta"), None)
        return {t.id: n.value for n in (meta.body if meta else ()) if isinstance(n, ast.Assign) for t in n.targets if isinstance(t, ast.Name)}

    def _orm(self, cls: dict[str, Any], ancestors: list[dict[str, Any]]) -> str:
        node = cls["node"]
        if any(k.arg == "table" and _const(k.value) is True for k in node.keywords):
            return "SQLModel"
        family = [cls, *ancestors]
        if any(isinstance(b, ast.Attribute) and _name(b) == "Model" and _name(b.value) == "models" or _name(b) == "Model" and "django.db" in c["origins"].get("Model", "")
               or c["origins"].get(_name(b), "").startswith("django.contrib.auth.") and _name(b) in ("AbstractUser", "AbstractBaseUser")
               for c in family for b in c["node"].bases) and any(c["django"] for c in family):
            meta = self._meta(cls)
            return "" if _const(meta.get("abstract")) is True or _const(meta.get("proxy")) is True else "Django"
        if _const(self._field(cls, "__abstract__")) is True:
            return ""
        if self._tabled(cls) or self._field(cls, "__table__") is not None:
            # Un mélange (`class AuditMixin:`) qui calcule un nom de table n'est pas une table.
            return "SQLAlchemy" if node.bases else ""
        if any(isinstance(b, ast.Attribute) and _name(b) == "Model" and _name(b.value) == "db" for b in node.bases):
            return "SQLAlchemy" if any(_name(v) in _COLUMN_CALLS for _n, _a, v, _l in self._body(cls) if v is not None) else ""
        concrete = any(self._tabled(a) and a["node"].bases for a in ancestors)
        own = any(_name(v) in _COLUMN_CALLS | _RELATION_CALLS for _n, _a, v, _l in self._body(cls) if v is not None)
        mapped = self._field(cls, "__mapper_args__") is not None
        named = any(self._tabled(a) for a in ancestors)
        return "SQLAlchemy" if concrete and mapped or named and own and node.bases and "Mixin" not in cls["name"] else ""

    # --- Colonnes --------------------------------------------------------------------------------
    def _column(self, name: str, note: ast.expr | None, value: ast.expr | None, constants: dict[str, str], where: dict[str, Any]) -> tuple[dict[str, Any], str | None] | None:
        """Attribut SQLAlchemy et cible de sa clé étrangère (``table.colonne``)."""
        while isinstance(value, ast.Call) and _name(value) in _WRAPPERS and value.args:
            value = value.args[0]
        call = value if isinstance(value, ast.Call) and _name(value) in _COLUMN_CALLS else None
        mapped = note if isinstance(note, ast.Subscript) and _name(note) in _ANNOTATED else None
        if call is None and (mapped is None or value is not None and not isinstance(value, ast.Constant)):
            return None
        args = [a for a in (call.args if call else []) if not isinstance(a, ast.Starred)]
        column, basis = name, "INFERRED"
        given = _kw(call, "name") if call else None
        if args and (isinstance(_const(args[0]), str) or isinstance(args[0], ast.Name) and args[0].id in constants):
            given = args.pop(0)
        if given is not None:
            said = self._string(given, constants)
            column, basis = (said, "DECLARED") if said else (name, "UNKNOWN")
        inner, optional = _union(mapped.slice) if mapped else (None, False)
        links = [a for a in args if _name(a) == "ForeignKey" and isinstance(a, ast.Call)]
        kind = next((a for a in args if _name(a) and _name(a) not in _NOT_TYPES), None) or (_kw(call, "type_") if call else None) or inner
        size = kind.args[0] if isinstance(kind, ast.Call) and kind.args else _kw(kind, "length") if isinstance(kind, ast.Call) else None
        pk = call is not None and _const(_kw(call, "primary_key")) is True
        said_null = _const(_kw(call, "nullable")) if call else None
        nullable = False if pk else said_null if isinstance(said_null, bool) else optional if mapped else True
        target = self._string(links[0].args[0], constants) if links and links[0].args else None
        if links and target is None and links[0].args and isinstance(links[0].args[0], ast.Attribute):
            target = f"@{_name(links[0].args[0].value)}.{links[0].args[0].attr}"  # `ForeignKey(User.id)` : une classe, pas une table
        return {"name": name, "type": _name(kind) or "?", "column": column, "qualification": basis, "pk": pk, "nullable": nullable,
                "nullable_declared": pk or isinstance(said_null, bool) or mapped is not None, "unique": call is not None and _const(_kw(call, "unique")) is True,
                "length": size.value if isinstance(size, ast.Constant) and type(size.value) is int else None, "version": False,
                "generated": pk and _name(kind) in ("Integer", "BigInteger", "int"), "origin": None, "secondary_table": None,
                "computed": any(_name(a) == "Computed" for a in args), **where}, target

    def _sqlmodel_column(self, name: str, note: ast.expr, value: ast.expr | None, constants: dict[str, str], where: dict[str, Any]) -> tuple[dict[str, Any], str | None] | None:
        if _name(note) == "ClassVar" or name.startswith("model_config"):
            return None
        inner, optional = _union(note)
        call = value if isinstance(value, ast.Call) and _name(value) == "Field" else None
        raw = _kw(call, "sa_column") if call else None
        if isinstance(raw, ast.Call):
            found = self._column(name, None, raw, constants, where)
            if found and found[0]["type"] == "?":
                found[0]["type"] = _name(inner) or "?"
            return found
        pk = call is not None and _const(_kw(call, "primary_key")) is True
        said = _const(_kw(call, "nullable")) if call else None
        size = _const(_kw(call, "max_length")) if call else None
        return {"name": name, "type": _name(inner) or "?", "column": name, "qualification": "INFERRED" if raw is None else "UNKNOWN", "pk": pk,
                "nullable": False if pk else said if isinstance(said, bool) else optional, "nullable_declared": True,
                "unique": call is not None and _const(_kw(call, "unique")) is True, "length": size if isinstance(size, int) else None, "version": False,
                "generated": pk and _name(inner) == "int", "origin": None, "secondary_table": None, "computed": False, **where}, \
            self._string(_kw(call, "foreign_key"), constants) if call else None

    def _collect(self, cls: dict[str, Any], orm: str, ancestors: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
        """``(attributs, clés étrangères, relations écrites)``, champs hérités des mélanges compris."""
        attrs: dict[str, dict[str, Any]] = {}
        keys: dict[str, dict[str, Any]] = {}
        links: dict[str, dict[str, Any]] = {}
        read = self._django if orm == "Django" else self._alchemy
        for src in [*reversed(ancestors), cls]:
            for name, note, value, line in self._body(src):
                if name.startswith("__"):
                    continue
                where = {"path": src["path"], "line": line}
                for store in (attrs, keys, links):  # un champ redéfini remplace celui dont il hérite
                    store.pop(name, None)
                found = read(src, orm, name, note, value, where)
                if found is None:
                    continue
                attribute, key, link = found
                if attribute:
                    attrs[name] = {**attribute, "origin": None if src is cls else f"hérité de {src['name']}"}
                if key:
                    keys[name] = {**key, "unique": bool(attribute and attribute["unique"]) or key.get("unique", False)}
                if link:
                    links[name] = link
        return list(attrs.values()), list(keys.values()), list(links.values())

    def _alchemy(self, src: dict[str, Any], orm: str, name: str, note: ast.expr | None, value: ast.expr | None, where: dict[str, Any]) -> Any:
        if isinstance(value, ast.Call) and _name(value) in _RELATION_CALLS:
            inner = _union(note.slice if isinstance(note, ast.Subscript) and _name(note) in _ANNOTATED else note)[0] if note is not None else None
            many = _name(inner) in _COLLECTIONS and isinstance(inner, ast.Subscript)
            target = value.args[0] if value.args else _kw(value, "argument") or (_union(inner.slice)[0] if many and isinstance(inner, ast.Subscript) else inner)
            if isinstance(target, ast.Lambda):
                target = target.body
            wanted = _const(target) if isinstance(_const(target), str) else _name(target)
            secondary = _kw(value, "secondary")
            through = _kw(value, "link_model")
            back = _kw(value, "back_populates") or _kw(value, "backref")
            return None, None, {"field": name, "target_name": str(wanted or "?").rsplit(".", 1)[-1], "secondary": _const(secondary) or _name(secondary) or None,
                                "through": _name(through) or None, "back": _const(back), "back_only": _kw(value, "back_populates") is not None, **where}
        if orm == "SQLModel" and note is not None and not isinstance(note, ast.Subscript | type(None)) or orm == "SQLModel" and note is not None and _name(note) not in _ANNOTATED:
            found = self._sqlmodel_column(name, note, value, src["constants"], where)
        else:
            found = self._column(name, note, value, src["constants"], where)
        if found is None:
            return None
        attribute, target = found
        return attribute, ({"field": name, "column": attribute["column"], "qualification": attribute["qualification"], "to": target, "nullable": attribute["nullable"],
                            "pk": attribute["pk"], **where} if target else None), None

    def _is_django_field(self, src: dict[str, Any], value: ast.Call) -> str | None:
        """``INFERRED`` pour un champ de Django ou une classe du dépôt qui en dérive, ``UNKNOWN`` pour une bibliothèque."""
        called = value.func
        if isinstance(called, ast.Attribute) and _name(called.value) in ("models", "gis_models") or "django.db" in src["origins"].get(_name(called), "") \
                or "django.contrib.postgres" in src["origins"].get(_name(called), ""):
            return "INFERRED"
        own = self._find(src, _name(called))
        if own is not None:
            family = [own, *self._ancestors(own)[0]]
            return "INFERRED" if any(re.search(r"(?:Field|ForeignKey)$", _name(b)) for c in family for b in c["node"].bases) else None
        return "UNKNOWN" if re.search(r"(?:Field|ForeignKey)$", _name(called)) else None

    def _django(self, src: dict[str, Any], _orm: str, name: str, _note: ast.expr | None, value: ast.expr | None, where: dict[str, Any]) -> Any:
        if not isinstance(value, ast.Call) or _name(value) in _DJANGO_VIRTUAL or re.fullmatch(r"Generic\w*ForeignKey", _name(value)) or (basis := self._is_django_field(src, value)) is None:
            return None
        kind = _name(value)
        declared = self._string(_kw(value, "db_column"), src["constants"])
        pk, null = _const(_kw(value, "primary_key")) is True, _const(_kw(value, "null")) is True
        link = kind if kind in _DJANGO_LINKS else "ForeignKey" if kind.endswith("ForeignKey") else "ManyToManyField" if kind.endswith("ManyToManyField") else None
        if link:
            target = value.args[0] if value.args else _kw(value, "to")
            wanted = _const(target) if isinstance(_const(target), str) else ast.unparse(target) if target is not None else "?"
            if link == "ManyToManyField":
                through = _kw(value, "through")
                return None, None, {"field": name, "target_name": wanted, "secondary": self._string(_kw(value, "db_table"), src["constants"]), "django_many": True,
                                    "through": str(_const(through) or _name(through)).rsplit(".", 1)[-1] if through is not None else None, "back": None, **where}
            return None, {"field": name, "column": declared or f"{name}_id", "qualification": "DECLARED" if declared else basis, "to_class": wanted, "nullable": null,
                          "unique": link == "OneToOneField" or _const(_kw(value, "unique")) is True, "pk": pk, **where}, None
        size = _const(_kw(value, "max_length"))
        return {"name": name, "type": kind, "column": declared or name, "qualification": "DECLARED" if declared else basis, "pk": pk, "nullable": null and not pk,
                "nullable_declared": True, "unique": _const(_kw(value, "unique")) is True, "length": size if isinstance(size, int) else None, "version": False,
                "generated": kind.endswith("AutoField"), "origin": None, "secondary_table": None, "computed": False, **where}, None, None

    # --- Tables ----------------------------------------------------------------------------------
    def _django_label(self, cls: dict[str, Any], meta: dict[str, ast.expr]) -> str:
        if label := self._string(meta.get("app_label"), cls["constants"]):
            return label
        folder = re.sub(r"(?:^|/)models(?:/.*|\.py)$", "", cls["path"]) if re.search(r"(?:^|/)models(?:/|\.py$)", cls["path"]) else cls["path"].rpartition("/")[0]
        return self.app_labels.get((cls["service"], folder)) or folder.rpartition("/")[2]

    def _table_of(self, cls: dict[str, Any], orm: str, ancestors: list[dict[str, Any]]) -> tuple[str, str, str | None]:
        """``(table, qualification, schéma)``."""
        if orm == "Django":
            meta = self._meta(cls)
            if "db_table" in meta:
                said = self._string(meta["db_table"], cls["constants"])
                parts = (said or "").replace('"', "").split(".")
                return (parts[-1], "DECLARED", parts[0] if len(parts) == 2 else None) if said else (cls["name"], "UNKNOWN", None)
            label = self._django_label(cls, meta)
            return f"{label}_{cls['name'].lower()}", "INFERRED" if label else "UNKNOWN", None
        schema = None
        for src in (cls, *ancestors):
            args = self._field(src, "__table_args__")
            for d in (args.elts if isinstance(args, ast.Tuple) else [args]):
                if isinstance(d, ast.Dict):
                    schema = schema or next((self._string(v, src["constants"]) for k, v in zip(d.keys, d.values, strict=True) if _const(k) == "schema"), None)
        declared = self._field(cls, "__tablename__")
        if self._tabled(cls):
            said = self._string(declared, cls["constants"])
            return (said, "DECLARED", schema) if said else (cls["name"], "UNKNOWN", schema)
        if (whole := self._field(cls, "__table__")) is not None:
            said = self._string(whole.args[0], cls["constants"]) if isinstance(whole, ast.Call) and whole.args else None
            named = next((t for t in self.tables if t["service"] == cls["service"] and t["variable"] == _name(whole)), None)
            said = said or (self._string(named["node"].value.args[0], named["constants"]) if named else None)
            return (said, "DECLARED", schema) if said else (cls["name"], "UNKNOWN", schema)
        if orm == "SQLModel":
            return cls["name"].lower(), "INFERRED", schema
        if any(self._tabled(a) for a in ancestors):
            return cls["name"], "UNKNOWN", schema  # nom calculé par un mélange
        return re.sub(r"((?<=[a-z0-9])[A-Z]|(?!^)[A-Z](?=[a-z]))", r"_\1", cls["name"]).lower(), "INFERRED", schema  # Flask-SQLAlchemy

    def build(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        orms: dict[tuple[str, str], str] = {}
        family: dict[tuple[str, str], tuple[list[dict[str, Any]], list[str]]] = {}
        for key, cls in sorted(self.classes.items()):
            family[key] = self._ancestors(cls)
            if orm := self._orm(cls, family[key][0]):
                orms[key] = orm
        raw: list[tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]] = []
        for key, orm in orms.items():
            cls, (ancestors, missing) = self.classes[key], family[key]
            parent = next((a for a in ancestors if (a["service"], a["qname"]) in orms), None)
            above = {id(a) for a in family[(parent["service"], parent["qname"])][0]} | {id(parent)} if parent else set()
            mixins = [a for a in ancestors if id(a) not in above]
            attrs, keys, links = self._collect(cls, orm, mixins)
            table, basis, schema = self._table_of(cls, orm, mixins)
            whole = self._field(cls, "__table__") is not None
            node = cls["node"]
            missing = [m for m in missing if m != cls["name"]]
            strategy = None
            if parent and orm != "Django":
                strategy = "JOINED" if self._tabled(cls) else "SINGLE_TABLE"
            if orm == "Django" and not any(a["pk"] for a in attrs) and not any(k["pk"] for k in keys):
                where = {"path": cls["path"], "line": node.lineno}
                if parent:
                    keys.insert(0, {"field": f"{parent['name'].lower()}_ptr", "column": f"{parent['name'].lower()}_ptr_id", "qualification": "INFERRED", "to_class": parent["name"],
                                    "nullable": False, "unique": True, "pk": True, **where})
                else:
                    attrs.insert(0, {"name": "id", "type": "AutoField", "column": "id", "qualification": "INFERRED", "pk": True, "nullable": False, "nullable_declared": False,
                                     "unique": False, "length": None, "version": False, "generated": True, "origin": "ajouté par Django", "secondary_table": None, "computed": False, **where})
            if whole or missing:
                self.limits.append({"kind": "unread_superclass", "path": cls["path"], "line": node.lineno, "detail":
                                    f"{cls['name']} : colonnes déclarées par `__table__`, non lues." if whole else
                                    f"{cls['name']} étend {', '.join(dict.fromkeys(missing))}, hors du code lu : ses champs hérités peuvent manquer."})
            raw.append(({
                "id": cls["qname"], "name": cls["name"], "language": "python", "orm": orm, "service": cls["service"], "package": cls["module"], "table": table, "schema": schema,
                "table_qualification": basis, "abstract": False, "extends": parent["qname"] if parent else None, "strategy": strategy, "root": cls["qname"], "attributes": attrs,
                "relations": [], "path": cls["path"], "line": node.lineno, "end_line": node.end_lineno, "incomplete": whole or bool(missing), "discriminator": None,
                # `managed = False` : la table existe ailleurs, aucune migration du dépôt ne la crée.
                "view": orm == "Django" and _const(self._meta(cls).get("managed")) is False}, keys, links))
        by_id = {(e["service"], e["id"]): e for e, _k, _l in raw}
        for e, _k, _l in raw:
            up, seen = e, set()
            while up["strategy"] == "SINGLE_TABLE" and up["extends"] and up["id"] not in seen:
                seen.add(up["id"])
                up = by_id[up["service"], up["extends"]]
            if up is not e:
                e.update(table=up["table"], schema=up["schema"], table_qualification=up["table_qualification"], root=up["id"])
        used = {(e["service"], x["secondary"]) for e, _k, ls in raw for x in ls if x.get("secondary") and not x.get("django_many")}
        joins: dict[tuple[str, str], dict[str, Any]] = {}
        for t in self.tables:
            found = self._core_table(t)
            if found is None:
                continue
            entity, keys = found
            if used & {(t["service"], t["variable"]), (t["service"], entity["table"])}:
                joins[t["service"], t["variable"]] = joins[t["service"], entity["table"]] = {"table": entity["table"], "columns": [
                    {"name": a["column"], "qualification": a["qualification"]} for a in entity["attributes"]]}
            elif not any(e["service"] == t["service"] and e["table"].casefold() == entity["table"].casefold() for e, _k, _l in raw):
                raw.append((entity, keys, []))
        entities = [e for e, _k, _l in raw]
        for entity, keys, links in raw:
            self._relate(entity, keys, links, entities, joins)
        return entities, self.limits

    def _core_table(self, t: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]] | None:
        """``Table("nom", metadata, Column(…))`` écrit hors d'une classe."""
        call = t["node"].value
        name = self._string(call.args[0], t["constants"])
        if name is None or _kw(call, "autoload_with") is not None:
            return None
        attrs, keys = [], []
        for c in call.args[2:]:
            if not isinstance(c, ast.Call) or _name(c) != "Column" or not c.args or not (cname := self._string(c.args[0], t["constants"])):
                continue
            found = self._column(cname, None, c, t["constants"], {"path": t["path"], "line": c.lineno})
            if found:
                attrs.append(found[0])
                if found[1]:
                    keys.append({"field": cname, "column": cname, "qualification": "DECLARED", "to": found[1], "nullable": found[0]["nullable"], "unique": found[0]["unique"],
                                 "pk": found[0]["pk"], "path": t["path"], "line": c.lineno})
        qname = f"{t['module']}.{t['variable']}"
        return {"id": qname, "name": t["variable"], "language": "python", "orm": "SQLAlchemy", "service": t["service"], "package": t["module"], "table": name,
                "schema": self._string(_kw(call, "schema"), t["constants"]), "table_qualification": "DECLARED", "abstract": False, "extends": None, "strategy": None, "root": qname,
                "attributes": attrs, "relations": [], "path": t["path"], "line": t["node"].lineno, "end_line": t["node"].end_lineno, "view": False,
                "incomplete": any(isinstance(a, ast.Starred) for a in call.args), "discriminator": None}, keys

    # --- Relations -------------------------------------------------------------------------------
    def _class_target(self, entity: dict[str, Any], wanted: str, entities: list[dict[str, Any]]) -> dict[str, Any] | None:
        if wanted == "self":
            return entity
        if wanted.endswith("AUTH_USER_MODEL"):
            wanted = self.user_models.get(entity["service"], "auth.User")
        label, _, name = wanted.rpartition(".")
        found = [e for e in entities if e["name"] == name and e["service"] == entity["service"]] or [e for e in entities if e["name"] == name]
        if len(found) > 1:
            cls = self.classes.get((entity["service"], entity["id"]))
            near = self._find(cls, name) if cls else None
            found = [e for e in found if label and e["table"].startswith(f"{label}_")] or [e for e in found if near and e["id"] == near["qname"]] or found
        return found[0] if len(found) == 1 else None

    def _relate(self, entity: dict[str, Any], keys: list[dict[str, Any]], links: list[dict[str, Any]], entities: list[dict[str, Any]],
                joins: dict[tuple[str, str], dict[str, Any]]) -> None:
        covered: set[str] = set()
        for k in keys:
            if "to_class" in k:
                target, wanted, name = self._class_target(entity, k["to_class"], entities), k["to_class"], k["field"]
            else:
                table = k["to"].removeprefix("@").rsplit(".", 1)[0].rsplit(".", 1)[-1]
                if k["to"].startswith("@"):
                    target = self._class_target(entity, table, entities)
                else:
                    same = [e for e in entities if e["table"].casefold() == table.casefold() and e["strategy"] != "SINGLE_TABLE"]
                    same = [e for e in same if e["service"] == entity["service"]] or same
                    target = same[0] if len(same) == 1 else None
                wanted = table
                mine = [x["field"] for x in links if target and x["target_name"] == target["name"] and not x["secondary"] and not x["through"]]
                name = mine[0] if len(mine) == 1 and sum(o.get("to") == k["to"] for o in keys) == 1 else f"→ {k['field']}"
            # Une table du cadre lui-même (`auth.User`, `contenttypes.ContentType`) n'a pas à être dans le dépôt.
            framework = wanted.endswith(("AUTH_USER_MODEL", "ContentType")) or wanted.startswith(("auth.", "sites.", "sessions."))
            if target is None and wanted != "?" and not (entity["orm"] == "Django" and framework):
                self.limits.append({"kind": "unresolved_target", "detail": f"{entity['name']}.{k['field']} : cible « {wanted} » introuvable dans le code lu.",
                                    "path": k["path"], "line": k["line"]})
            if target:
                covered.add(target["id"])
            entity["relations"].append({
                "field": name, "target": target["id"] if target else None, "target_name": target["name"] if target else wanted, "cardinality": "1-1" if k["unique"] or k["pk"] and len(
                    [x for x in keys if x["pk"]]) + sum(a["pk"] and a["name"] != k["field"] for a in entity["attributes"]) == 1 else "N-1",
                "owning": True, "mapped_by": None, "optional": bool(k["nullable"]), "pk": k["pk"], "columns": [{"name": k["column"], "qualification": k["qualification"]}],
                "column_table": entity["table"], "join_table": None, "qualification": "DECLARED", "path": k["path"], "line": k["line"]})
        for x in links:
            target = self._class_target(entity, x["target_name"], entities)
            where = {"path": x["path"], "line": x["line"]}
            out = {"field": x["field"], "target": target["id"] if target else None, "target_name": target["name"] if target else x["target_name"], "mapped_by": x["back"],
                   "optional": True, "pk": False, "columns": [], "join_table": None, "qualification": "DECLARED", **where}
            if x["secondary"] or x.get("django_many") or x["through"]:
                # Les deux côtés d'un N-N se nomment l'un l'autre : un seul porte la table de jointure.
                first = not (x.get("back_only") and target and target["id"] < entity["id"] and any(r["field"] == x["back"] for r in target["relations"]))
                join = joins.get((entity["service"], x["secondary"] or ""))
                if x["through"]:
                    first = False  # la table de liaison est une entité, dont les clés étrangères portent déjà les liens
                name = join["table"] if join else x["secondary"] if x.get("django_many") and x["secondary"] else f"{entity['table']}_{x['field']}" if x.get("django_many") else None
                columns = join["columns"] if join else []
                if x.get("django_many") and target:  # noms posés par Django : `produit_id`, ou `from_…` et `to_…` vers la même table
                    a, b = (f"from_{entity['name']}", f"to_{entity['name']}") if target is entity else (entity["name"], target["name"])
                    columns = [{"name": n, "qualification": "INFERRED"} for n in ("id", f"{a.lower()}_id", f"{b.lower()}_id")]
                out |= {"cardinality": "N-N", "owning": first, "mapped_by": None if first else x["back"], "join_table": name if first else None, "join_table_columns": columns,
                        "qualification": "DECLARED" if join or x["secondary"] else "INFERRED"}
            elif target and target["id"] in covered:
                continue  # déjà dit par la clé étrangère
            else:
                out |= {"cardinality": "1-N", "owning": False}
            entity["relations"].append(out)


__all__ = ["PythonOrmReader"]
