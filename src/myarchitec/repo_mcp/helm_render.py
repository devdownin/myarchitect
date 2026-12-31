"""Rendu d'une charte Helm avec ses valeurs, sans Helm, sans réseau et sans rien exécuter.

Un sous-ensemble du langage de gabarit de Go est interprété. Une fonction inconnue, un gabarit absent du dépôt ou une valeur
obligatoire manquante arrête le rendu du seul fichier concerné, qui est rendu comme non lu avec sa raison : jamais un résultat
partiel présenté comme complet. Le nombre de pas et la taille produite sont bornés.
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Callable, Iterable, Mapping
import copy
from dataclasses import dataclass, field
import base64
import hashlib
import json
import math
from pathlib import Path, PurePosixPath
import re
from typing import Any

import yaml

from myarchitec.common.environments import NOT_OPERATED, environment_of

_MAX_STEPS = 200_000
_MAX_OUTPUT = 2_000_000
_MAX_DEPTH = 60
_ABSENT = "<no value>"  # ce que Go écrit pour une valeur absente ; Helm l'efface du manifeste final, pas avant
_API_VERSIONS = frozenset({
    "v1", "apps/v1", "batch/v1", "autoscaling/v1", "autoscaling/v2", "networking.k8s.io/v1", "networking.k8s.io/v1/Ingress", "policy/v1",
    "policy/v1/PodDisruptionBudget", "rbac.authorization.k8s.io/v1", "storage.k8s.io/v1", "apiextensions.k8s.io/v1", "scheduling.k8s.io/v1",
    "coordination.k8s.io/v1", "discovery.k8s.io/v1", "events.k8s.io/v1", "admissionregistration.k8s.io/v1", "autoscaling/v2/HorizontalPodAutoscaler",
})
KUBE_VERSION = "v1.34.0"


class RenderError(Exception):
    """Le gabarit ne peut pas être rendu fidèlement ; le message dit pourquoi."""


class _Break(Exception):
    pass


class _Continue(Exception):
    pass


# --- Découpage -----------------------------------------------------------------------------------
@dataclass
class _Node:
    kind: str
    line: int
    text: str = ""
    expr: Any = None
    names: tuple[str, ...] = ()
    body: list[_Node] = field(default_factory=list)
    other: list[_Node] = field(default_factory=list)


_TOKEN_RE = re.compile(r"""\s*(?:
    (?P<str>"(?:\\.|[^"\\])*"|`[^`]*`) | (?P<char>'(?:\\.|[^'\\])+') | (?P<num>[-+]?(?:0[xX][0-9a-fA-F]+|\d+(?:\.\d+)?(?:[eE][-+]?\d+)?))(?![\w.])
  | (?P<assign>:=|=) | (?P<punct>[()|,]) | (?P<var>\$\w*) | (?P<field>\.\w+) | (?P<dot>\.) | (?P<word>[A-Za-z_]\w*)
)""", re.X)
_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", '"': '"', "'": "'", "\\": "\\", "a": "\a", "b": "\b", "f": "\f", "v": "\v"}


def _unquote(raw: str) -> str:
    if raw[0] == "`":
        return raw[1:-1]
    return re.sub(r"\\(x[0-9a-fA-F]{2}|u[0-9a-fA-F]{4}|.)", lambda m: chr(int(m[1][1:], 16)) if len(m[1]) > 1 else _ESCAPES.get(m[1], m[1]), raw[1:-1])


def _tokens(text: str) -> list[tuple[str, str, bool]]:
    """``(nature, texte, précédé d'un blanc)`` ; ``.a.b`` et ``$x.a`` se lisent sans blanc entre les morceaux."""
    out, at = [], 0
    while at < len(text):
        if text[at:].isspace():
            break
        m = _TOKEN_RE.match(text, at)
        if m is None:
            raise RenderError(f"syntaxe non comprise : {text[at:at + 30].strip()}")
        kind = str(m.lastgroup)
        out.append((kind, m[kind], m.start(kind) > at or at == 0))
        at = m.end()
    return out


def _split(text: str) -> list[tuple[str, str, int]]:
    """``(texte|action, contenu, ligne)``, marques de coupe ``{{-`` et ``-}}`` appliquées."""
    out: list[tuple[str, str, int]] = []
    at, trim = 0, False
    while True:
        start = text.find("{{", at)
        chunk = text[at:] if start < 0 else text[at:start]
        offset = at
        if trim:
            stripped = chunk.lstrip()
            offset += len(chunk) - len(stripped)
            chunk = stripped
        if start < 0:
            out.append(("text", chunk, text.count("\n", 0, offset) + 1))
            return out
        inner = start + 2
        if text[inner : inner + 1] == "-" and text[inner + 1 : inner + 2].isspace():
            chunk, inner = chunk.rstrip(), inner + 1
        out.append(("text", chunk, text.count("\n", 0, offset) + 1))
        if comment := re.compile(r"\s*/\*.*?\*/\s*?(-?)\}\}", re.S).match(text, inner):
            at, trim = comment.end(), comment[1] == "-"
            continue
        end = re.compile(r"""(?:"(?:\\.|[^"\\])*"|`[^`]*`|'(?:\\.|[^'\\])+'|(?!\}\})[^"`'])*""", re.S).match(text, inner)
        stop = end.end() if end else -1
        if stop < 0 or text[stop : stop + 2] != "}}":
            raise RenderError("accolades non refermées")
        body = text[inner:stop]
        trim = bool(re.search(r"\s-$", body))
        out.append(("action", body[:-1] if trim else body, text.count("\n", 0, start) + 1))
        at = stop + 2


class _Parser:
    def __init__(self, text: str) -> None:
        self.parts = _split(text)
        self.at = 0
        self.defines: dict[str, list[_Node]] = {}

    def parse(self) -> list[_Node]:
        body, end = self.block()
        if end:
            raise RenderError(f"`{end[0]}` sans ouverture")
        return body

    def block(self) -> tuple[list[_Node], tuple[str, str, int] | None]:
        out: list[_Node] = []
        while self.at < len(self.parts):
            kind, text, line = self.parts[self.at]
            self.at += 1
            if kind == "text":
                if text:
                    out.append(_Node("text", line, text))
                continue
            m = re.match(r"\s*(if|with|range|else|end|template|define|block|break|continue)(?!\w)(.*)", text, re.S)
            word, rest = (m[1], m[2]) if m else ("", text)
            if word in ("end", "else"):
                return out, (word, rest.strip(), line)
            if word in ("if", "with", "range"):
                out.append(self.branch(word, rest, line))
            elif word in ("define", "block"):
                tokens = _tokens(rest)
                if not tokens or tokens[0][0] != "str":
                    raise RenderError(f"`{word}` sans nom")
                name = _unquote(tokens[0][1])
                body, end = self.block()
                if end is None or end[0] != "end":
                    raise RenderError(f"`{word}` sans fin")
                self.defines[name] = body
                if word == "block":
                    out.append(_Node("template", line, name, expr=_Expr(tokens[1:]).pipeline()))
            elif word == "template":
                tokens = _tokens(rest)
                out.append(_Node("template", line, _unquote(tokens[0][1]), expr=_Expr(tokens[1:]).pipeline() if tokens[1:] else None))
            elif word in ("break", "continue") and not rest.strip():
                out.append(_Node(word, line))
            else:
                names, op, expr = _declared(text)
                out.append(_Node("action" if not op else "declare" if op == ":=" else "assign", line, expr=expr, names=names))
        return out, None

    def branch(self, word: str, rest: str, line: int) -> _Node:
        names, op, expr = _declared(rest)
        node = _Node(word, line, op, expr=expr, names=names)
        node.body, end = self.block()
        if end and end[0] == "else":
            if m := re.match(r"(if|with)\s+(.*)", end[1], re.S):
                node.other = [self.branch(m[1], m[2], end[2])]
                return node  # le `end` final ferme toute la chaîne
            node.other, end = self.block()
        if end is None or end[0] != "end":
            raise RenderError(f"`{word}` sans fin")
        return node


def _declared(text: str) -> tuple[tuple[str, ...], str, Any]:
    tokens = _tokens(text)
    for i, (kind, value, _gap) in enumerate(tokens[:4]):
        if kind == "assign" and all(t[0] == "var" or t[1] == "," for t in tokens[:i]):
            return tuple(t[1] for t in tokens[:i] if t[0] == "var"), value, _Expr(tokens[i + 1 :]).whole()
    return (), "", _Expr(tokens).whole()


class _Expr:
    """``pipeline := commande ('|' commande)*`` ; rend un arbre de tuples."""

    def __init__(self, tokens: list[tuple[str, str, bool]]) -> None:
        self.tokens, self.at = tokens, 0

    def whole(self) -> Any:
        tree = self.pipeline()
        if self.at != len(self.tokens):
            raise RenderError("expression non comprise")
        return tree

    def pipeline(self) -> Any:
        stages = [self.command()]
        while self.at < len(self.tokens) and self.tokens[self.at][1] == "|" and self.tokens[self.at][0] == "punct":
            self.at += 1
            stages.append(self.command())
        return ("pipe", stages)

    def command(self) -> list[Any]:
        out = []
        while self.at < len(self.tokens) and not (self.tokens[self.at][0] == "punct" and self.tokens[self.at][1] in "|)"):
            out.append(self.operand())
        if not out:
            raise RenderError("commande vide")
        return out

    def operand(self) -> Any:
        kind, value, _gap = self.tokens[self.at]
        self.at += 1
        node: Any
        if kind == "str":
            node = ("const", _unquote(value))
        elif kind == "char":
            node = ("const", ord(_unquote(value)))
        elif kind == "num":
            node = ("const", int(value, 0) if re.fullmatch(r"[-+]?(?:0[xX][0-9a-fA-F]+|0|[1-9]\d*)", value) else float(value))
        elif kind == "var":
            node = ("var", value)
        elif kind == "field":
            node = ("field", ("dot",), value[1:])
        elif kind == "dot":
            node = ("dot",)
        elif kind == "word":
            node = ("const", {"true": True, "false": False, "nil": None}[value]) if value in ("true", "false", "nil") else ("call", value)
        elif value == "(":
            node = self.pipeline()
            if self.at >= len(self.tokens) or self.tokens[self.at][1] != ")":
                raise RenderError("parenthèse non refermée")
            self.at += 1
        else:
            raise RenderError(f"`{value}` inattendu")
        while self.at < len(self.tokens) and self.tokens[self.at][0] == "field" and not self.tokens[self.at][2]:
            node = ("field", node, self.tokens[self.at][1][1:])
            self.at += 1
        return node


# --- Valeurs -------------------------------------------------------------------------------------
def _show(v: Any) -> str:
    """``%v`` de Go."""
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        return str(int(v)) if v.is_integer() and abs(v) < 1e21 else repr(v)
    if isinstance(v, list):
        return "[" + " ".join(_show(x) for x in v) + "]"
    if isinstance(v, dict):
        return "map[" + " ".join(f"{k}:{_show(v[k])}" for k in sorted(v)) + "]"
    if callable(v):
        raise RenderError("fonction employée comme une valeur")
    return str(v)


def _plain(v: Any) -> Any:
    """Valeurs YAML ramenées aux types de JSON : une date redevient son texte, une clé une chaîne."""
    if isinstance(v, dict):
        return {_show(k): _plain(x) for k, x in v.items()}
    if isinstance(v, list | tuple | set):
        return [_plain(x) for x in v]
    return v if v is None or isinstance(v, bool | int | float | str) else v.isoformat() if hasattr(v, "isoformat") else str(v)


def _yaml(v: Any) -> str:
    return yaml.safe_dump(v, default_flow_style=False, sort_keys=True, allow_unicode=True, width=1_000_000).removesuffix("\n...\n").rstrip("\n")


def _from_yaml(text: Any) -> Any:
    try:
        return _plain(yaml.safe_load(_show(text)))
    except yaml.YAMLError as exc:
        raise RenderError("YAML produit illisible") from exc


def _number(v: Any) -> int | float:
    if isinstance(v, bool | int | float):
        return v
    try:
        return int(str(v), 0) if re.fullmatch(r"[-+]?\d+", str(v)) else float(str(v))
    except ValueError:
        return 0


def _int(v: Any) -> int:
    n = _number(v)
    return int(n) if math.isfinite(n) else 0


def merge(over: dict[str, Any], base: dict[str, Any]) -> dict[str, Any]:
    """Valeurs de ``base`` remplacées par celles de ``over`` ; ``null`` retire une clé, comme dans Helm."""
    out = copy.deepcopy(base)
    for k, v in over.items():
        if v is None and k in out:
            del out[k]
        else:
            out[k] = merge(v, out[k]) if isinstance(v, dict) and isinstance(out.get(k), dict) else copy.deepcopy(v)
    return out


def _fill(target: dict[str, Any], *others: Any) -> dict[str, Any]:
    """``merge`` de sprig : la destination l'emporte et elle est modifiée."""
    for other in others:
        for k, v in (other or {}).items():
            if isinstance(v, dict) and isinstance(target.get(k), dict):
                _fill(target[k], v)
            elif not target.get(k):
                target[k] = copy.deepcopy(v)
    return target


def _overwrite(target: dict[str, Any], *others: Any) -> dict[str, Any]:
    for other in others:
        for k, v in (other or {}).items():
            if isinstance(v, dict) and isinstance(target.get(k), dict):
                _overwrite(target[k], v)
            else:
                target[k] = copy.deepcopy(v)
    return target


def _printf(pattern: Any, *args: Any) -> str:
    left = list(args)

    def one(m: re.Match[str]) -> str:
        if m[2] == "%":
            return "%"
        if not left:
            raise RenderError("printf sans valeur")
        v = left.pop(0)
        if m[2] == "q":
            return json.dumps(_show(v), ensure_ascii=False)
        if m[2] in "sv":
            return f"%{m[1]}s" % _show(v)
        if m[2] == "t":
            return _show(bool(v))
        return f"%{m[1]}{m[2]}" % _number(v) if m[2] in "dfxXeg" else _show(v)
    return re.sub(r"%([-+ 0#]*\d*(?:\.\d+)?)([a-zA-Z%])", one, _show(pattern))


def _regex(pattern: Any) -> re.Pattern[str]:
    said = _show(pattern)
    simple = re.sub(r"\((?:\?:)?\\[.-]\[[^\]]*\][+*]\)[*+]", "", said)  # `(\.[a-z]+)*` : chaque tour commence par son séparateur
    if len(said) > 300 or re.search(r"[+*}]\)[+*{]", simple):  # répétition d'une répétition : temps de calcul sans borne
        raise RenderError("expression régulière refusée")
    try:
        return re.compile(re.sub(r"\[\[:(\w+):\]\]", lambda m: {"alnum": "[A-Za-z0-9]", "alpha": "[A-Za-z]", "digit": "[0-9]", "space": r"\s"}.get(m[1], m[0]), said))
    except re.error as exc:
        raise RenderError("expression régulière non comprise") from exc


def _version(text: Any) -> tuple[int, int, int] | None:
    m = re.match(r"\s*v?(\d+)(?:\.(\d+|[xX*]))?(?:\.(\d+|[xX*]))?", _show(text))
    return (int(m[1]), *(int(g) if g and g.isdigit() else 0 for g in m.groups()[1:])) if m else None  # type: ignore[return-value]


def _semver(constraint: Any, version: Any) -> bool:
    have = _version(version)
    if have is None:
        raise RenderError("version non comprise")

    def one(text: str) -> bool:
        m = re.fullmatch(r"(>=|<=|!=|=|>|<|\^|~)?\s*(v?[\d.xX*]+)(?:[-+][\w.-]+)?", text.strip())
        want = _version(m[2]) if m else None
        if m is None or want is None:
            raise RenderError("contrainte de version non comprise")
        op, size = m[1] or "=", len(re.findall(r"\d+", m[2]))
        if op == "^":
            return want <= have < ((want[0] + 1, 0, 0) if want[0] else (0, want[1] + 1, 0))
        if op == "~":
            return want <= have and have[: max(1, min(size, 2))] == want[: max(1, min(size, 2))]
        return {">=": have >= want, "<=": have <= want or have[:size] == want[:size], ">": have > want and have[:size] != want[:size], "<": have < want,
                "=": have[:size] == want[:size], "!=": have[:size] != want[:size]}[op]
    clean = re.sub(r"(>=|<=|!=|=|>|<|\^|~)\s+", r"\1", _show(constraint))
    return any(all(one(x) for x in re.split(r"[\s,]+", part.strip()) if x) for part in clean.split("||"))


def _kind(v: Any) -> str:
    return "invalid" if v is None else "bool" if isinstance(v, bool) else "string" if isinstance(v, str) else "map" if isinstance(v, dict) else "slice" if isinstance(v, list) \
        else "float64" if isinstance(v, int | float) else "func"


def _compare(a: Any, b: Any) -> int:
    if isinstance(a, str) != isinstance(b, str) or a is None or b is None:
        raise RenderError("comparaison de types différents")
    return (a > b) - (a < b)


def _index(value: Any, *keys: Any) -> Any:
    for k in keys:
        if isinstance(value, dict):
            value = value.get(_show(k))
        elif isinstance(value, list | str):
            at = _int(k)
            if not 0 <= at < len(value):
                raise RenderError("indice hors de la liste")
            value = value[at]
        else:
            raise RenderError("index d'une valeur absente")
    return value


def _dig(*args: Any) -> Any:
    *keys, default, value = args
    for k in keys:
        if not isinstance(value, dict) or k not in value:
            return default
        value = value[k]
    return value


def _words(s: Any) -> list[str]:
    return re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+", _show(s))


def _bounded(n: Any) -> int:
    if _int(n) > 10_000:
        raise RenderError("répétition trop longue")
    return _int(n)


def _fail(message: Any) -> Any:
    raise RenderError(f"la charte s'arrête : {_show(message)[:120]}")


def _required(message: Any, value: Any) -> Any:
    return _fail(message) if value is None or value == "" else value


def _set(d: dict[str, Any], k: Any, v: Any) -> dict[str, Any]:
    d[_show(k)] = v
    return d


def _unset(d: dict[str, Any], k: Any) -> dict[str, Any]:
    d.pop(_show(k), None)
    return d


def _indent(n: Any, text: Any) -> str:
    return "\n".join(" " * _bounded(n) + line for line in _show(text).split("\n"))


def _unique(values: list[Any]) -> list[Any]:
    out: list[Any] = []
    for v in values:
        if v not in out:
            out.append(v)
    return out


def _lines(v: Any) -> list[str]:
    return [_show(x) for x in v] if isinstance(v, list) else [_show(v)]


_FUNCTIONS: dict[str, Callable[..., Any]] = {
    "default": lambda d, *v: v[0] if v and v[0] else d, "empty": lambda v: not v, "not": lambda v: not v, "coalesce": lambda *v: next((x for x in v if x), None),
    "ternary": lambda a, b, c: a if c else b, "required": _required, "fail": _fail, "lookup": lambda *_a: {}, "all": lambda *v: all(v), "any": lambda *v: any(v),
    "eq": lambda a, *b: any(a == x and isinstance(a, bool) == isinstance(x, bool) for x in b), "ne": lambda a, b: a != b, "lt": lambda a, b: _compare(a, b) < 0,
    "le": lambda a, b: _compare(a, b) <= 0, "gt": lambda a, b: _compare(a, b) > 0, "ge": lambda a, b: _compare(a, b) >= 0,
    "quote": lambda *v: " ".join(json.dumps(_show(x), ensure_ascii=False) for x in v if x is not None), "squote": lambda *v: " ".join(f"'{_show(x)}'" for x in v if x is not None),
    "print": lambda *v: "".join(_show(x) for x in v), "println": lambda *v: " ".join(_show(x) for x in v) + "\n", "printf": _printf, "cat": lambda *v: " ".join(_show(x) for x in v if x is not None),
    "upper": lambda s: _show(s).upper(), "lower": lambda s: _show(s).lower(), "title": lambda s: _show(s).title(), "trim": lambda s: _show(s).strip(), "nospace": lambda s: re.sub(r"\s", "", _show(s)),
    "trunc": lambda n, s: _show(s)[: _int(n)] if _int(n) >= 0 else _show(s)[_int(n) :], "trimSuffix": lambda x, s: _show(s).removesuffix(_show(x)),
    "trimPrefix": lambda x, s: _show(s).removeprefix(_show(x)), "trimAll": lambda x, s: _show(s).strip(_show(x)), "replace": lambda a, b, s: _show(s).replace(_show(a), _show(b)),
    "contains": lambda x, s: _show(x) in _show(s), "hasPrefix": lambda x, s: _show(s).startswith(_show(x)), "hasSuffix": lambda x, s: _show(s).endswith(_show(x)),
    "repeat": lambda n, s: _show(s) * _bounded(n), "substr": lambda a, b, s: _show(s)[_int(a) : _int(b) if _int(b) >= 0 else None], "indent": _indent, "nindent": lambda n, s: "\n" + _indent(n, s),
    "kebabcase": lambda s: "-".join(_words(s)).lower(), "snakecase": lambda s: "_".join(_words(s)).lower(), "camelcase": lambda s: "".join(w[:1].upper() + w[1:] for w in re.split(r"[-_\s]+", _show(s))),
    "splitList": lambda sep, s: _show(s).split(_show(sep)), "split": lambda sep, s: {f"_{i}": x for i, x in enumerate(_show(s).split(_show(sep)))},
    "join": lambda sep, v: _show(sep).join(_lines(v)), "sortAlpha": lambda v: sorted(_lines(v)), "toStrings": _lines,
    "toYaml": _yaml, "toYamlPretty": _yaml, "fromYaml": lambda s: _from_yaml(s) or {}, "fromYamlArray": lambda s: _from_yaml(s) or [], "fromJson": lambda s: _from_yaml(s) or {}, "fromJsonArray": lambda s: _from_yaml(s) or [],
    "toJson": lambda v: json.dumps(v, ensure_ascii=False, separators=(",", ":"), sort_keys=True), "toRawJson": lambda v: json.dumps(v, ensure_ascii=False, separators=(",", ":"), sort_keys=True),
    "toPrettyJson": lambda v: json.dumps(v, ensure_ascii=False, indent=2, sort_keys=True), "toString": _show, "b64enc": lambda s: base64.b64encode(_show(s).encode()).decode(),
    "sha256sum": lambda s: hashlib.sha256(_show(s).encode()).hexdigest(), "sha1sum": lambda s: hashlib.sha256(_show(s).encode()).hexdigest()[:40], "adler32sum": lambda s: str(len(_show(s))),
    "list": lambda *v: list(v), "tuple": lambda *v: list(v), "first": lambda v: v[0] if v else None, "last": lambda v: v[-1] if v else None, "rest": lambda v: list(v[1:]), "initial": lambda v: list(v[:-1]),
    "append": lambda v, x: [*(v or []), x], "prepend": lambda v, x: [x, *(v or [])], "concat": lambda *v: [x for y in v for x in y or []], "uniq": _unique, "has": lambda x, v: x in (v or []),
    "without": lambda v, *x: [y for y in v if y not in x], "compact": lambda v: [x for x in v if x], "reverse": lambda v: list(reversed(v)), "len": lambda v: len(v) if v is not None else _fail("len d'une valeur absente"),
    "index": _index, "slice": lambda v, *a: v[_int(a[0]) if a else 0 : _int(a[1]) if len(a) > 1 else None], "until": lambda n: list(range(_bounded(n))),
    "untilStep": lambda a, b, s: list(range(_int(a), _bounded(b), _int(s) or 1)), "dict": lambda *v: {_show(k): x for k, x in zip(v[::2], v[1::2], strict=False)}, "get": lambda d, k: d.get(_show(k), ""),
    "set": _set, "unset": _unset, "hasKey": lambda d, k: _show(k) in (d or {}), "keys": lambda *d: [k for x in d for k in sorted(x)], "values": lambda d: [d[k] for k in sorted(d)],
    "pluck": lambda k, *d: [x[k] for x in d if k in x], "pick": lambda d, *k: {x: d[x] for x in k if x in d}, "omit": lambda d, *k: {x: v for x, v in d.items() if x not in k},
    "merge": _fill, "mustMerge": _fill, "mergeOverwrite": _overwrite, "mustMergeOverwrite": _overwrite, "deepCopy": copy.deepcopy, "mustDeepCopy": copy.deepcopy, "dig": _dig,
    "kindOf": _kind, "typeOf": lambda v: {"map": "map[string]interface {}", "slice": "[]interface {}"}.get(_kind(v), _kind(v)), "kindIs": lambda k, v: _kind(v) == k or k == "int" and _kind(v) == "float64" and False,
    "typeIs": lambda k, v: k in (_kind(v), {"map": "map[string]interface {}", "slice": "[]interface {}"}.get(_kind(v))),
    "int": _int, "int64": _int, "atoi": _int, "float64": lambda v: float(_number(v)), "add": lambda *v: sum(_int(x) for x in v), "add1": lambda v: _int(v) + 1, "sub": lambda a, b: _int(a) - _int(b),
    "mul": lambda *v: math.prod(_int(x) for x in v), "div": lambda a, b: int(_int(a) / _int(b)) if _int(b) else _fail("division par zéro"), "mod": lambda a, b: _int(a) % _int(b) if _int(b) else _fail("division par zéro"),
    "max": lambda *v: max(_int(x) for x in v), "min": lambda *v: min(_int(x) for x in v), "ceil": lambda v: float(math.ceil(_number(v))), "floor": lambda v: float(math.floor(_number(v))),
    "round": lambda v, n: round(float(_number(v)), _int(n)), "semverCompare": _semver,
    "regexMatch": lambda p, s: bool(_regex(p).search(_show(s)[:2000])), "regexFind": lambda p, s: m[0] if (m := _regex(p).search(_show(s)[:2000])) else "",
    "regexReplaceAll": lambda p, s, r: _regex(p).sub(re.sub(r"\$\{?(\d+)\}?", r"\\\1", _show(r).replace("\\", r"\\")), _show(s)[:2000]), "regexReplaceAllLiteral": lambda p, s, r: _regex(p).sub(lambda _m: _show(r), _show(s)[:2000]),
    # Une valeur tirée au hasard change à chaque rendu : seule sa présence compte.
    "randAlphaNum": lambda n: "x" * _bounded(n), "randAlpha": lambda n: "x" * _bounded(n), "randNumeric": lambda n: "0" * _bounded(n), "randAscii": lambda n: "x" * _bounded(n), "uuidv4": lambda: "00000000-0000-4000-8000-000000000000",
}
for _name in ("toJson", "fromJson", "regexMatch", "regexReplaceAll", "regexFind", "append", "prepend", "first", "last", "rest", "initial", "uniq", "without", "has", "compact", "reverse", "toYaml", "toPrettyJson", "regexReplaceAllLiteral"):
    _FUNCTIONS["must" + _name[0].upper() + _name[1:]] = _FUNCTIONS[_name]


# --- Rendu ---------------------------------------------------------------------------------------
class _Out:
    """Texte produit, et la ligne de gabarit d'où vient chaque morceau."""

    def __init__(self) -> None:
        self.parts: list[str] = []
        self.starts: list[int] = []
        self.lines: list[int] = []
        self.size = 0

    def write(self, text: str, line: int, *, literal: bool = False) -> None:
        # Un morceau de texte garde ses propres lignes ; une valeur rendue vaut la ligne de son action.
        for i, piece in enumerate(text.splitlines(keepends=True) if literal else [text]):
            self.starts.append(self.size)
            self.lines.append(line + i)
            self.parts.append(piece)
            self.size += len(piece)

    def text(self) -> str:
        return "".join(self.parts)

    def line_at(self, offset: int) -> int:
        return self.lines[max(0, bisect_right(self.starts, offset) - 1)] if self.lines else 1


class _Renderer:
    def __init__(self) -> None:
        self.namespace = ""
        self.templates: dict[str, list[_Node]] = {}
        self.broken: dict[str, str] = {}
        self.steps = 0
        self.produced = 0
        self.depth = 0

    def load(self, name: str, text: str) -> None:
        try:
            parser = _Parser(text)
            self.templates[name] = parser.parse()
            self.templates.update(parser.defines)
        except (RenderError, RecursionError) as exc:
            self.broken[name] = str(exc) or "gabarit trop imbriqué"

    def _tick(self) -> None:
        self.steps += 1
        if self.steps > _MAX_STEPS:
            raise RenderError("gabarit trop long à rendre")

    def run(self, nodes: list[_Node], dot: Any, scopes: list[dict[str, Any]], out: _Out) -> None:
        scopes = [*scopes, {}]
        for n in nodes:
            self._tick()
            if n.kind == "text":
                self._write(out, n.text, n.line, literal=True)
            elif n.kind == "action":
                value = self.eval(n.expr, dot, scopes)
                self._write(out, _ABSENT if value is None else _show(value), n.line)
            elif n.kind in ("declare", "assign"):
                self._bind(n, self.eval(n.expr, dot, scopes), scopes, n.kind == "declare")
            elif n.kind in ("if", "with"):
                value = self.eval(n.expr, dot, scopes)
                inner = [*scopes, {}]
                if n.names:
                    self._bind(n, value, inner, n.text != "=")
                self.run(n.body if value else n.other, value if n.kind == "with" and value else dot, inner, out)
            elif n.kind == "range":
                self._range(n, dot, scopes, out)
            elif n.kind == "template":
                self._write(out, self.include(n.text, self.eval(n.expr, dot, scopes) if n.expr else None), n.line)
            else:
                raise _Break if n.kind == "break" else _Continue

    def _write(self, out: _Out, text: str, line: int, *, literal: bool = False) -> None:
        self.produced += len(text)
        if self.produced > _MAX_OUTPUT:
            raise RenderError("gabarit trop long à rendre")
        out.write(text, line, literal=literal)

    @staticmethod
    def _bind(n: _Node, value: Any, scopes: list[dict[str, Any]], new: bool) -> None:
        if new:
            scopes[-1][n.names[0]] = value
            return
        for s in reversed(scopes):
            if n.names[0] in s:
                s[n.names[0]] = value
                return
        raise RenderError(f"variable {n.names[0]} inconnue")

    def _range(self, n: _Node, dot: Any, scopes: list[dict[str, Any]], out: _Out) -> None:
        value = self.eval(n.expr, dot, scopes)
        if isinstance(value, dict):
            items = [(k, value[k]) for k in sorted(value)]
        elif isinstance(value, bool | str) or callable(value):
            raise RenderError("range sur une valeur simple")
        else:
            items = list(enumerate(range(_bounded(value)) if isinstance(value, int | float) else value or []))
        if not items:
            self.run(n.other, dot, scopes, out)
        for key, item in items:
            scope = dict(zip(n.names, (key, item) if len(n.names) == 2 else (item,), strict=False))
            try:
                self.run(n.body, item, [*scopes, scope], out)
            except _Continue:
                continue
            except _Break:
                break

    def include(self, name: str, dot: Any) -> str:
        if name in self.broken:
            raise RenderError(self.broken[name])
        if name not in self.templates:
            raise RenderError(f"gabarit « {name} » absent du dépôt")
        self.depth += 1
        try:
            if self.depth > _MAX_DEPTH:
                raise RenderError("gabarits trop imbriqués")
            out = _Out()
            self.run(self.templates[name], dot, [{"$": dot}], out)
            return out.text()
        finally:
            self.depth -= 1

    def eval(self, node: Any, dot: Any, scopes: list[dict[str, Any]]) -> Any:
        self._tick()
        kind = node[0]
        if kind == "pipe":
            value: tuple[Any, ...] = ()
            for command in node[1]:
                value = (self._command(command, dot, scopes, value),)
            return value[0]
        if kind == "const":
            return node[1]
        if kind == "dot":
            return dot
        if kind == "var":
            for s in reversed(scopes):
                if node[1] in s:
                    return s[node[1]]
            raise RenderError(f"variable {node[1]} inconnue")
        if kind == "field":
            owner = self.eval(node[1], dot, scopes)
            if callable(owner):
                owner = owner()
            if owner is None:
                raise RenderError(f"`.{node[2]}` lu sur une valeur absente")
            if not isinstance(owner, dict):
                raise RenderError(f"`.{node[2]}` lu sur une valeur simple")
            if isinstance(owner, _Globbed) and node[2] in ("AsConfig", "AsSecrets"):
                return owner.manifest(encoded=node[2] == "AsSecrets")
            return owner.get(node[2])
        return self._command([node], dot, scopes, ())

    def _command(self, command: list[Any], dot: Any, scopes: list[dict[str, Any]], piped: tuple[Any, ...]) -> Any:
        head = command[0]
        if head[0] != "call":
            target = self.eval(head, dot, scopes)
            if callable(target):
                return target(*[self.eval(a, dot, scopes) for a in command[1:]], *piped)
            if len(command) > 1 or piped:
                raise RenderError("argument donné à une valeur")
            return target
        name = head[1]
        if name in ("and", "or"):  # l'évaluation s'arrête dès que le résultat est connu
            result: Any = None
            for i, a in enumerate([*command[1:], *piped]):
                result = self.eval(a, dot, scopes) if i < len(command) - 1 else a
                if bool(result) == (name == "or"):
                    break
            return result
        args = [*(self.eval(a, dot, scopes) for a in command[1:]), *piped]
        if name == "include":
            return self._include(*args)
        if name == "tpl":
            return self._tpl(*args)
        if name not in _FUNCTIONS:
            raise RenderError(f"fonction `{name}` non lue")
        try:
            return _FUNCTIONS[name](*args)
        except (TypeError, AttributeError, KeyError, IndexError, ValueError, OverflowError, yaml.YAMLError) as exc:
            raise RenderError(f"`{name}` reçoit une valeur inattendue") from exc

    def _include(self, name: Any, dot: Any = None) -> str:
        try:
            return self.include(_show(name), dot)
        except RenderError:
            # `include (print $.Template.BasePath "/config.yaml") . | sha256sum` : seule une empreinte en est tirée.
            if re.search(r"/templates/.*\.ya?ml$", _show(name)):
                return ""
            raise

    def _tpl(self, text: Any, dot: Any) -> str:
        if "{{" not in _show(text):
            return _show(text)
        parser = _Parser(_show(text))
        nodes = parser.parse()
        out = _Out()
        self.depth += 1
        try:
            if self.depth > _MAX_DEPTH:
                raise RenderError("gabarits trop imbriqués")
            self.run(nodes, dot, [{"$": dot}], out)
        finally:
            self.depth -= 1
        return out.text()


class _Globbed(dict[str, str]):
    """Résultat de ``.Files.Glob`` : des fichiers de la charte, à parcourir ou à écrire en ``data:``."""

    def manifest(self, *, encoded: bool) -> str:
        data = {PurePosixPath(k).name: base64.b64encode(v.encode()).decode() if encoded else v for k, v in self.items()}
        return yaml.safe_dump(data, allow_unicode=True).rstrip("\n") if data else ""


def _glob(pattern: str) -> re.Pattern[str]:
    out = ""
    for piece in re.findall(r"\*\*/?|\*|\?|\{[^{}]*\}|[^*?{]+|\{", pattern):
        if piece.startswith("**"):
            out += ".*"
        elif piece in "*?":
            out += "[^/]*" if piece == "*" else "[^/]"
        elif piece.startswith("{") and piece.endswith("}"):
            out += "(?:" + "|".join(re.escape(x) for x in piece[1:-1].split(",")) + ")"
        else:
            out += re.escape(piece)
    return re.compile(out)


@dataclass
class Rendered:
    """``docs`` : ``(fichier, ligne, document)`` ; ``unread`` : raison par fichier non rendu ; ``absent`` : dépendances hors du dépôt."""

    docs: list[tuple[str, int, dict[str, Any]]] = field(default_factory=list)
    unread: dict[str, str] = field(default_factory=dict)
    absent: list[str] = field(default_factory=list)


def _read_yaml(text: str | None) -> dict[str, Any]:
    try:
        found = _plain(yaml.safe_load(text or ""))
    except (yaml.YAMLError, RecursionError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def chart_files(folder: Path) -> dict[str, str]:
    """Fichiers texte d'une charte, en chemins relatifs ; les très gros fichiers ne sont pas des gabarits."""
    out = {}
    base = folder.resolve()
    for f in sorted(folder.rglob("*")):
        if f.is_file() and not f.is_symlink() and f.resolve().is_relative_to(base) and f.stat().st_size < 2_000_000:
            try:
                out[f.relative_to(folder).as_posix()] = f.read_text(encoding="utf-8-sig")
            except (UnicodeDecodeError, OSError):
                continue
    return out


def _path(values: dict[str, Any], dotted: str) -> Any:
    node: Any = values
    for part in dotted.split("."):
        node = node.get(part) if isinstance(node, dict) else None
    return node


def _gather(files: Mapping[str, str], over: dict[str, Any], label: str, prefix: str, out: Rendered,
            engine: _Renderer) -> list[tuple[str, str, dict[str, Any]]]:
    """Charge les gabarits d'une charte et de ses sous-chartes ; rend ``(chemin, nom du gabarit, contexte)`` à rendre."""
    chart = _read_yaml(files.get("Chart.yaml"))
    values = merge(over, _read_yaml(files.get("values.yaml") or files.get("values.yml")))
    listed = [d for d in chart.get("dependencies") or _read_yaml(files.get("requirements.yaml")).get("dependencies") or [] if isinstance(d, dict)]
    inside = sorted({p.split("/")[1] for p in files if re.match(r"charts/[^/]+/Chart\.yaml$", p)})
    context = {
        "Values": values, "Chart": {k[:1].upper() + k[1:]: v for k, v in chart.items()} | {"IsRoot": not prefix},
        "Release": {"Name": label, "Namespace": engine.namespace, "Service": "Helm", "IsInstall": True, "IsUpgrade": False, "Revision": 1},
        "Capabilities": {"KubeVersion": {"Version": KUBE_VERSION, "GitVersion": KUBE_VERSION, "Major": "1", "Minor": KUBE_VERSION.split(".")[1]},
                         "APIVersions": {"Has": lambda v: v in _API_VERSIONS}, "HelmVersion": {"Version": "v3.17.0"}},
        "Files": {"Get": lambda p: files.get(_show(p), ""), "Lines": lambda p: files.get(_show(p), "").splitlines(),
                  "Glob": lambda p: _Globbed({k: v for k, v in files.items() if _glob(_show(p)).fullmatch(k)})}, "Subcharts": {},
    }
    name = str(chart.get("name") or label)
    jobs = []
    for path, text in files.items():
        if not path.startswith("templates/") or not path.endswith((".yaml", ".yml", ".tpl", ".json")):
            continue
        full = f"{prefix}{name}/{path}"
        engine.load(full, text)
        if not PurePosixPath(path).name.startswith("_") and not path.endswith(".tpl"):
            jobs.append((path, full, {**context, "Template": {"Name": full, "BasePath": f"{prefix}{name}/templates"}}))
    for folder in inside:
        sub = {p.split("/", 2)[2]: t for p, t in files.items() if p.startswith(f"charts/{folder}/")}
        sub_name = str(_read_yaml(sub.get("Chart.yaml")).get("name") or folder)
        declared = [d for d in listed if d.get("name") == sub_name] or [{}]
        for d in declared:
            key = str(d.get("alias") or sub_name)
            condition = next((v for c in str(d.get("condition") or "").split(",") if isinstance(v := _path(values, c.strip()), bool)), True) if d.get("condition") else True
            if not condition:
                continue
            given = values.get(key) if isinstance(values.get(key), dict) else {}
            shared = {"global": merge(values.get("global") or {}, (given or {}).get("global") or {})} if isinstance(values.get("global"), dict) else {}
            jobs += [(f"charts/{folder}/{p}", full, ctx) for p, full, ctx in _gather(sub, merge(shared, given or {}), label, f"{prefix}{name}/charts/", out, engine)]
    known = {str(_read_yaml(files.get(f"charts/{f}/Chart.yaml")).get("name") or f) for f in inside}
    for d in listed:
        condition = _path(values, str(d["condition"]).split(",")[0].strip()) if d.get("condition") else True
        if d.get("name") not in known and condition is not False:
            out.absent.append(str(d.get("alias") or d.get("name")))
    return jobs


def render_chart(files: Mapping[str, str], over: dict[str, Any] | None = None, *, release: str = "", namespace: str = "") -> Rendered:
    """Manifestes d'une charte rendus avec ``values.yaml``, complété par ``over``."""
    out, engine = Rendered(), _Renderer()
    engine.namespace = namespace
    label = release or str(_read_yaml(files.get("Chart.yaml")).get("name") or "release")
    for path, full, context in _gather(files, _plain(over or {}), label, "", out, engine):
        engine.steps = engine.produced = 0
        # Une charte peut modifier ses valeurs (`set`) : chaque fichier part des siennes.
        context = {**context, "Values": copy.deepcopy(context["Values"])}
        if full in engine.broken:
            out.unread[path] = engine.broken[full]
            continue
        sink = _Out()
        try:
            engine.run(engine.templates[full], context, [{"$": context}], sink)
        except (_Break, _Continue, RecursionError):
            out.unread[path] = "gabarit trop imbriqué"
            continue
        except RenderError as exc:
            out.unread[path] = str(exc)
            continue
        text, start, found = sink.text(), 0, []
        try:
            for piece in re.split(r"(?m)^---.*$", text):
                at = text.index(piece, start)
                start = at + len(piece)
                doc = _plain(yaml.safe_load(piece.replace(_ABSENT, "")))
                if isinstance(doc, dict) and doc.get("kind"):
                    kind = re.search(r"(?m)^[\"']?kind[\"']?:", piece)
                    found.append((path, sink.line_at(at + (kind.start() if kind else 0)), doc))
        except (yaml.YAMLError, RecursionError, ValueError):
            out.unread[path] = "le YAML produit est illisible"
            continue
        out.docs += [x for x in found if "test" not in str(((x[2].get("metadata") or {}).get("annotations") or {}).get("helm.sh/hook", ""))]
    return out


WORKLOADS = frozenset({"Deployment", "StatefulSet", "DaemonSet", "CronJob", "Job", "Rollout", "DeploymentConfig"})


@dataclass
class Release:
    """Une charte rendue avec ses valeurs par défaut (``environment`` vide) ou celles d'un environnement."""

    values: str
    environment: str | None
    rendered: Rendered
    judged: bool = True  # les valeurs par défaut ne se jugent que si aucun environnement d'exploitation n'est décrit

    def workloads(self) -> list[tuple[str, int, dict[str, Any]]]:
        return [d for d in self.rendered.docs if d[2].get("kind") in WORKLOADS]


def is_subchart(folder: str, charts: Iterable[str]) -> bool:
    """Une sous-charte se rend avec celle qui la contient."""
    return any(folder.startswith("charts/" if c == "." else f"{c}/charts/") for c in charts if c != folder)


def chart_releases(folder: Path) -> list[Release]:
    """La charte rendue avec chaque jeu de valeurs du dossier : ``values.yaml``, puis ``values-prod.yaml``, ``env/prod.yaml``…"""
    files = chart_files(folder)
    default = next((n for n in ("values.yaml", "values.yml") if n in files), "")
    sets = [(default, None)]
    for rel in files:
        p = PurePosixPath(rel)
        named = len(p.parts) == 1 and re.match(r"values[-_.]", p.name) or p.parts[0] in ("values", "env", "envs", "environments")
        if rel != default and p.suffix in (".yaml", ".yml") and named and (env := environment_of(rel.removeprefix("env").removeprefix("values"))):
            sets.append((rel, env))
    out = [Release(rel, env, render_chart(files, _read_yaml(files.get(rel)) if env else {})) for rel, env in sets]
    operated = [r for r in out if r.environment and r.environment not in NOT_OPERATED]
    for r in out:
        r.judged = r in operated or not operated and r.environment is None
    return out


__all__ = ["WORKLOADS", "Release", "chart_releases", "is_subchart", "RenderError", "Rendered", "chart_files", "merge", "render_chart"]
