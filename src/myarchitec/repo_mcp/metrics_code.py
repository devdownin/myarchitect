"""Métriques déclarées dans le code : nom, type, description, unité, étiquettes et preuve.

Lus : Micrometer (fabriques, ``MeterRegistry``, annotations, Observation), clients Prometheus (Java, .NET, Python, Node, Go),
OpenTelemetry, ``System.Diagnostics.Metrics``, MicroProfile et Dropwizard. Beaucoup de projets passent par leur propre
fabrique (``statsFactory.createCounter("x")``) : ses appels sont suivis, et la métrique est rattachée à l'appelant.

Rien n'est compilé. Une partie de nom que le code calcule est écrite ``{expression}``, jamais devinée.
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import PurePosixPath
import re
from typing import Any

from .kafka_topics import blank_java_comments, method_end, split_call_args

CODE_EXTENSIONS = frozenset({".java", ".kt", ".cs", ".py", ".ts", ".tsx", ".js", ".mjs", ".cjs", ".go"})
MAX_HOPS = 4

COUNTER, GAUGE, TIMER, SUMMARY, HISTOGRAM = "compteur", "jauge", "minuteur", "distribution", "histogramme"
UPDOWN, LONG_TASK, OBSERVATION, INFO = "compteur montant et descendant", "minuteur de tâche longue", "observation", "information"

_MARKER = re.compile(
    r"io\.micrometer|io\.prometheus|io\.opentelemetry|microprofile\.metrics|com\.codahale\.metrics|io\.dropwizard\.metrics"
    r"|MeterRegistry|using\s+Prometheus|System\.Diagnostics\.Metrics|IMeterFactory|\bCreate(?:Observable)?(?:Counter|Histogram|Gauge|Summary)\b"
    r"|prometheus_client|opentelemetry|prom-client|nestjs-prometheus|client_golang")
_TYPE_RE = re.compile(r"\b(?:class|interface|enum|record|struct|object)\s+(\w+)([^{;]*)")
_HEADER_RE = re.compile(
    r"(?<![\w.@])(?P<new>new\s+)?(?P<name>[A-Za-z_]\w*)\s*(?:<[\w<>?,. ]+>\s*)?\((?P<params>[^(){};]*(?:\([^(){};]*\)[^(){};]*)*)\)"
    r"\s*(?::\s*(?:base|this)\s*\([^{;]*\)\s*|:\s*[\w<>?,. ]+\s*)?(?:throws\s+[\w.,\s]+)?(?:where\s+[^{;]+)?\s*(?P<open>\{|=>|=(?!=))")
_NOT_METHODS = frozenset({"if", "for", "while", "switch", "catch", "synchronized", "return", "using", "lock", "foreach", "when", "try", "func"})
_CONST_RE = re.compile(
    r"\b(?:String|string|var|val|const|let|final|readonly|str)\s+(\w+)\s*(?::\s*\w+\s*)?=(?!=)\s*([^;\n]+(?:\n\s*\+[^;\n]+)*)|^(\w+)\s*(?::\s*\w+\s*)?=\s*([\"'][^\"'\n]*[\"'])\s*$",
    re.M)
_ENUM_CONST_RE = re.compile(r'(?:^|[,{])\s*([A-Z][A-Z0-9_]*)\s*\(\s*("(?:[^"\\\n]|\\.)*")', re.M)
_STRING_RE = re.compile(r'^[$@frbuFRBU]*("""|"|\'|`)(.*)\1$', re.S)
_IDENT = re.compile(r"^[A-Za-z_]\w*$")
_PY_COMMENT = re.compile(r"(\"\"\".*?\"\"\"|'''.*?'''|\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*')|#[^\n]*", re.S)


def _split_plus(expr: str) -> list[str]:
    """Les termes d'une concaténation, sans couper une chaîne ni un appel."""
    parts, depth, start, i = [], 0, 0, 0
    while i < len(expr):
        c = expr[i]
        if c in "\"'`":
            i += 1
            while i < len(expr) and expr[i] != c:
                i += 2 if expr[i] == "\\" else 1
        elif c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
        elif c == "+" and depth == 0:
            parts.append(expr[start:i].strip())
            start = i + 1
        i += 1
    return [*parts, expr[start:].strip()]


def _hole(expr: str) -> str:
    """Le nom lisible d'une partie calculée : ``this.type.getName()`` devient ``{type.getName}``."""
    text = re.sub(r"\s+", "", expr)
    text = re.sub(r"\(.*\)", "", text, flags=re.S).removeprefix("this.").removeprefix("self.")
    return "{" + (re.sub(r"[^\w.]", "", text)[-40:].strip(".") or "calculé") + "}"


@dataclass
class _File:
    module: str
    rel: str
    text: str

    @property
    def ext(self) -> str:
        return PurePosixPath(self.rel).suffix.lower()

    @cached_property
    def code(self) -> str:
        if self.ext == ".py":
            return _PY_COMMENT.sub(lambda m: m[1] or " " * len(m[0]), self.text)
        return blank_java_comments(self.text)

    @cached_property
    def _lines(self) -> list[int]:
        return [m.start() for m in re.finditer("\n", self.text)]

    def line(self, pos: int) -> int:
        return bisect_right(self._lines, pos - 1) + 1

    @cached_property
    def types(self) -> list[tuple[int, str, str]]:
        return [(m.start(), m[1], m[2]) for m in _TYPE_RE.finditer(self.code)]

    def owner(self, pos: int) -> str:
        """Le type qui contient ``pos``, sinon le nom du fichier."""
        inside = [n for s, n, _h in self.types if s < pos and (b := self.code.find("{", s)) >= 0 and b < pos <= method_end(self.code, b)]
        return inside[-1] if inside else PurePosixPath(self.rel).stem

    @cached_property
    def methods(self) -> list[tuple[int, int, int, str, list[str]]]:
        """(début, début du corps, fin, nom, paramètres) des méthodes et constructeurs."""
        if self.ext == ".py":
            return self._python_methods()
        out = []
        for m in _HEADER_RE.finditer(self.code):
            if m["name"] in _NOT_METHODS or m["new"] or (m["open"] == "=" and self.ext != ".kt"):
                continue
            if m["open"] == "{":
                end = method_end(self.code, m.end() - 1)
            else:
                end = self.code.find(";" if m["open"] == "=>" else "\n\n", m.end())
            out.append((m.start("name"), m.end(), end if end > 0 else len(self.code), m["name"], _params(m["params"], self.ext)))
        return out

    def _python_methods(self) -> list[tuple[int, int, int, str, list[str]]]:
        out = []
        for m in re.finditer(r"^([ \t]*)(?:async\s+)?def\s+(\w+)\s*\(([^)]*)\)[^\n]*:", self.code, re.M):
            stop = re.compile(rf"^[ \t]{{0,{len(m[1])}}}\S", re.M).search(self.code, m.end() + 1)
            out.append((m.start(2), m.end(), stop.start() if stop else len(self.code), m[2],
                        [p for p in _params(m[3], ".py") if p not in ("self", "cls")]))
        return out

    def method(self, pos: int) -> tuple[int, int, int, str, list[str]] | None:
        return max((x for x in self.methods if x[1] <= pos <= x[2]), key=lambda x: x[1], default=None)

    @cached_property
    def constants(self) -> dict[str, set[str]]:
        out: dict[str, set[str]] = {}
        for m in _CONST_RE.finditer(self.code):
            out.setdefault(m[1] or m[3], set()).add((m[2] or m[4]).strip())
        if self.ext == ".go":
            for m in re.finditer(r'^\s*(\w+)\s*(?:string\s*)?:?=\s*("[^"\n]*")\s*$', self.code, re.M):
                out.setdefault(m[1], set()).add(m[2])
        return out


def _params(raw: str, ext: str) -> list[str]:
    out = []
    for p in split_call_args(f"({raw})", 0) or []:
        p = re.sub(r"@\w+(?:\([^)]*\))?\s*", "", p.split("=")[0]).strip()
        words = re.findall(r"\w+", p.split(":")[0] if ext in (".kt", ".py", ".ts", ".tsx", ".js") else p)
        if words:
            out.append(words[0] if ext == ".go" else words[-1])
    return out


@dataclass
class _Constants:
    """Constantes du dépôt, lues seulement si un nom de métrique en dépend."""

    files: list[_File]

    @cached_property
    def by_owner(self) -> dict[tuple[str, str], set[tuple[int, str]]]:
        out: dict[tuple[str, str], set[tuple[int, str]]] = {}
        for i, f in enumerate(self.files):
            if f.ext not in (".java", ".kt", ".cs", ".ts", ".js", ".py", ".go"):
                continue
            pats = [(_CONST_RE, 1, 2)] + ([(_ENUM_CONST_RE, 1, 2)] if re.search(r"\benum\b", f.text) else [])
            starts = [(s, n) for s, n, _h in f.types] if f.types else []
            for pat, name, val in pats:
                for m in pat.finditer(f.code):
                    if not m[name] or not re.match(r"[A-Z_]", m[name]) and f.ext != ".cs":
                        continue
                    before = [n for s, n in starts if s < m.start()]
                    out.setdefault((before[-1] if before else PurePosixPath(f.rel).stem, m[name]), set()).add((i, m[val].strip()))
        return out

    @cached_property
    def by_name(self) -> dict[str, set[tuple[int, str]]]:
        out: dict[str, set[tuple[int, str]]] = {}
        for (_o, name), vals in self.by_owner.items():
            out.setdefault(name, set()).update(vals)
        return out


class _Reader:
    def __init__(self, files: list[_File]) -> None:
        self.files = files
        self.consts = _Constants(files)
        self.found: list[dict[str, Any]] = []

    # --- valeur d'une expression -------------------------------------------------------------------
    def value(self, expr: str, f: _File, pos: int, env: dict[str, str] | None = None, depth: int = 0) -> str:
        """La chaîne que vaut ``expr``, ses parties calculées entre accolades."""
        expr = expr.strip()
        if depth > 6 or not expr:
            return _hole(expr)
        parts = _split_plus(expr)
        if len(parts) > 1:
            return "".join(self.value(p, f, pos, env, depth + 1) for p in parts)
        if m := _STRING_RE.match(expr):
            inner = m[2]
            if expr[0] in "$fF" or m[1] == "`" or f.ext == ".kt":
                inner = re.sub(r"\$?\{([^{}]*)\}|\$(\w+)", lambda x: self._inner(x[1] or x[2], f, pos, env, depth), inner)
            return inner
        if m := re.match(r"nameof\(([\w.]+)\)$", expr):
            return m[1].rpartition(".")[2]
        if m := re.match(r"(?:MetricRegistry\s*\.\s*)?name\((.*)\)$", expr, re.S):  # Dropwizard
            args = split_call_args(f"({m[1]})", 0) or []
            return ".".join(a.removesuffix(".class") if a.endswith(".class") else self.value(a, f, pos, env, depth + 1) for a in args)
        bare = re.sub(r"^(?:this|self)\.", "", expr)
        if env and bare in env:
            return env[bare]
        if _IDENT.match(bare):
            method = f.method(pos)
            if method and bare in method[4]:
                return _hole(bare)
            hits = {(self.files.index(f), e) for e in f.constants.get(bare, ())}
            if not hits and bare.isupper():
                hits = self.consts.by_name.get(bare, set())
        else:
            chain = re.sub(r"\.\w+\(\)$|\.(?:value|key|Value)$", "", bare).split(".")
            hits = self.consts.by_owner.get((chain[-2], chain[-1]), set()) if len(chain) > 1 else set()
        values = {self.value(e, self.files[i], 0, None, depth + 1) for i, e in hits if e != expr}
        return values.pop() if len(values) == 1 else _hole(expr)

    def _inner(self, expr: str, f: _File, pos: int, env: dict[str, str] | None, depth: int) -> str:
        return self.value(re.sub(r"[,:][^()]*$", "", expr), f, pos, env, depth + 1)

    def tags(self, args: Iterable[str], f: _File, pos: int) -> list[dict[str, Any]]:
        """Étiquettes d'une suite ``clé, valeur, …`` ou de ``Tag.of(clé, valeur)``."""
        out: list[dict[str, Any]] = []
        args = [a for a in args if a]
        joined = ", ".join(args)
        if re.search(r"\b(?:Tag|Tags|KeyValue|KeyValues|ImmutableTag)\s*\.?\s*(?:of\s*)?\(", joined):
            for m in re.finditer(r"\b(?:Tags?|KeyValues?|ImmutableTag)\s*(?:\.\s*of\s*)?\(", joined):
                inner = split_call_args(joined, m.end() - 1) or []
                if inner and not re.match(r"(?:Tags?|KeyValues?)\s*\.", inner[0]):
                    out += self.tags(inner, f, pos)
            return out
        if len(args) == 1:
            array = re.match(r"(?:new\s+(?:String|string)?\s*\[\s*\]\s*|arrayOf\s*)?[({\[](.*)[)}\]]$", args[0], re.S)
            if array:
                return self.tags(split_call_args(f"({array[1]})", 0) or [], f, pos)
            return [{"key": _hole(args[0].removesuffix("...")), "values": []}]
        for key, val in zip(args[::2], args[1::2], strict=False):
            v = self.value(val, f, pos)
            out.append({"key": self.value(key, f, pos), "values": [] if "{" in v else [v]})
        return out

    def labels(self, args: Iterable[str], f: _File, pos: int) -> list[dict[str, Any]]:
        """Étiquettes d'un client Prometheus : des noms seuls."""
        out: list[dict[str, Any]] = []
        for a in args:
            array = re.match(r"(?:new\s*(?:string|String)?\s*\[\s*\]\s*|\[\]string\s*|listOf|as\s+const)?\s*[\[{(](.*)[\]})](?:\s*as\s+const)?$", a.strip(), re.S)
            for x in (split_call_args(f"({array[1]})", 0) or []) if array else [a]:
                if x:
                    out.append({"key": self.value(x, f, pos), "values": []})
        return out

    def chain(self, code: str, close: int) -> list[tuple[str, list[str]]]:
        """Les appels enchaînés après une parenthèse fermante : ``.tag("a", b).register(r)``."""
        out = []
        while m := re.compile(r"\s*\??\.\s*(\w+)\s*(?:<[^>()]*>\s*)?\(").match(code, close):
            args = split_call_args(code, m.end() - 1)
            if args is None:
                break
            out.append((m[1], args))
            close = _close(code, m.end() - 1)
        return out

    # --- déclaration -------------------------------------------------------------------------------
    def add(self, f: _File, pos: int, name: str, kind: str, api: str, *, description: str | None = None, unit: str | None = None,
            tags: list[dict[str, Any]] | None = None, options: list[str] | None = None, symbol: str | None = None,
            name_of: Callable[[dict[str, str] | None], str] | None = None, default_name: str | None = None) -> None:
        """Enregistre une déclaration ; ``name`` est une expression, ou ``name_of`` la calcule."""
        compute = name_of or (lambda env: self.value(name, f, pos, env))
        said = self.value(description, f, pos) if description else None
        base = self.value(unit, f, pos) if unit else None
        method = f.method(pos)
        where = symbol or f.owner(pos) + (f".{method[3]}" if method and method[3] != f.owner(pos) else "")
        self.found.append({
            "file": f, "pos": pos, "name_of": compute, "expr": name, "default_name": default_name, "type": kind, "api": api,
            "description": None if said and re.fullmatch(r"\{[^{}]*\}", said) else said, "unit": base or None,
            "tags": tags or [], "options": options or [], "symbol": where})

    # --- lecture par langage -----------------------------------------------------------------------
    def read(self) -> None:
        for f in self.files:
            if not _MARKER.search(f.text):
                continue
            if f.ext in (".java", ".kt"):
                self._micrometer(f)
                self._annotations(f)
                self._prometheus_java(f)
                self._dropwizard(f)
                self._otel_builders(f)
            elif f.ext == ".cs":
                self._dotnet(f)
            elif f.ext == ".py":
                self._python(f)
            elif f.ext == ".go":
                self._go(f)
            else:
                self._node(f)

    def _calls(self, f: _File, pattern: str) -> Iterable[tuple[re.Match[str], list[str], int]]:
        for m in re.finditer(pattern, f.code):
            args = split_call_args(f.code, m.end() - 1)
            if args is not None and not _in_string(f.code, m.start()):
                yield m, args, _close(f.code, m.end() - 1)

    def _micrometer(self, f: _File) -> None:
        kinds = {"Counter": COUNTER, "FunctionCounter": COUNTER, "Timer": TIMER, "FunctionTimer": TIMER, "Gauge": GAUGE, "MultiGauge": GAUGE,
                 "TimeGauge": GAUGE, "DistributionSummary": SUMMARY, "LongTaskTimer": LONG_TASK}
        for m, args, close in self._calls(f, rf"\b({'|'.join(kinds)})\s*\.\s*builder\s*\("):
            if not args:
                continue  # client Prometheus 1.x
            info: dict[str, Any] = {"tags": [], "options": []}
            for call, a in self.chain(f.code, close):
                if call == "description" and a:
                    info["description"] = a[0]
                elif call == "baseUnit" and a:
                    info["unit"] = a[0]
                elif call in ("tag", "tags"):
                    info["tags"] += self.tags(a, f, m.start())
                elif call == "publishPercentileHistogram" and a[:1] != ["false"]:
                    info["options"].append("histogramme")
                elif call == "publishPercentiles" and a:
                    info["options"].append("centiles " + ", ".join(x if re.match(r"[\d.]", x) else _hole(x) for x in a))
                elif call in ("serviceLevelObjectives", "sla") and a:
                    info["options"].append("seuils " + ", ".join(re.sub(r"^Duration\.of(\w+)\((.*)\)$", r"\2 \1", x).lower() for x in a))
            self.add(f, m.start(), args[0], kinds[m[1]], "Micrometer", **info)
        names = set(re.findall(r"\b\w*MeterRegistry\??\s+(\w+)\b", f.code)) | set(re.findall(r"\b(\w+)\s*:\s*\w*MeterRegistry\b", f.code))
        if re.search(r"io\.micrometer|MeterRegistry", f.text):
            names |= {"registry", "meterRegistry", "getMeterRegistry", "getRegistry"}
        if re.search(r"import\s+io\.micrometer\.core\.instrument\.(?:Metrics|\*)", f.text):
            names.add("Metrics")
        if names:
            kinds = {"counter": COUNTER, "timer": TIMER, "summary": SUMMARY, "gauge": GAUGE, "longTaskTimer": LONG_TASK, "timeGauge": GAUGE,
                     "gaugeCollectionSize": GAUGE, "gaugeMapSize": GAUGE}
            who = "|".join(sorted(map(re.escape, names)))
            dropwizard = bool(re.search(r"\bMetricRegistry\b", f.text)) and "MeterRegistry" not in f.text
            for m, args, _c in self._calls(f, rf"(?<![\w])(?:{who})\s*(?:\(\s*\))?\s*\.\s*(?:more\s*\(\s*\)\s*\.\s*)?({'|'.join(kinds)})\s*\("):
                if not args or dropwizard:
                    continue
                rest = args[1:]
                if m[1] in ("gauge", "gaugeCollectionSize", "gaugeMapSize", "timeGauge"):
                    rest = [a for a in rest[:1] if re.search(r"\bTags?\b|KeyValue", a)]
                elif rest and re.fullmatch(r"(?:Tags|Collections|List)\s*\.\s*(?:empty|emptyList|of)\s*\(\s*\)", rest[0]):
                    rest = []
                self.add(f, m.start(), args[0], kinds[m[1]], "Micrometer", tags=self.tags(rest, f, m.start()))
        for m, args, _c in self._calls(f, r"\bTimer\s*\.\s*resource\s*\("):
            if len(args) > 1:
                self.add(f, m.start(), args[1], TIMER, "Micrometer", tags=self.tags(args[2:], f, m.start()))
        for m, args, close in self._calls(f, r"\bObservation\s*\.\s*(?:createNotStarted|start)\s*\("):
            if args and not re.search(r"Convention|Documentation", args[0]):
                keys = [t for c, a in self.chain(f.code, close) if c in ("lowCardinalityKeyValue", "lowCardinalityKeyValues") for t in self.tags(a, f, m.start())]
                self.add(f, m.start(), args[0], OBSERVATION, "Micrometer Observation", tags=keys)

    def _annotations(self, f: _File) -> None:
        for lib, api in (("io.micrometer", "Micrometer"), ("org.eclipse.microprofile.metrics", "MicroProfile Metrics"),
                         ("com.codahale.metrics", "Dropwizard Metrics"), ("io.dropwizard.metrics", "Dropwizard Metrics")):
            if not re.search(re.escape(lib) + r"[\w.]*\.(?:annotation|\*|Timed|Counted|Observed)", f.text):
                continue
            kinds = {"Timed": TIMER, "Counted": COUNTER, **({"Observed": OBSERVATION} if api == "Micrometer" else
                     {"Gauge": GAUGE, "Metered": COUNTER, "SimplyTimed": TIMER, "ConcurrentGauge": GAUGE, "ExceptionMetered": COUNTER})}
            for m in re.finditer(rf"@(?:[\w.]+\.)?({'|'.join(kinds)})\b(\s*\()?", f.code):
                if _in_string(f.code, m.start()):
                    continue
                args = split_call_args(f.code, m.end() - 1) if m[2] else []
                end = _close(f.code, m.end() - 1) if m[2] else m.end()
                named = {k: v for a in args or [] if (x := re.match(r"(\w+)\s*=\s*(?!=)(.*)$", a, re.S)) for k, v in [(x[1], x[2])]}
                name = named.get("value") or named.get("name") or next((a for a in args or [] if not re.match(r"\w+\s*=", a)), "")
                target, on_type = _annotated(f.code, end)
                owner = target if on_type else f.owner(m.start())
                symbol = owner if on_type or not target else f"{owner}.{target}"
                options = ["histogramme"] if named.get("histogram") == "true" else []
                if "percentiles" in named:
                    options.append("centiles " + named["percentiles"].strip("{} "))
                default = {"Timed": "method.timed", "Counted": "method.counted", "Observed": "method.observed"}.get(m[1]) if api == "Micrometer" else symbol
                kind = LONG_TASK if named.get("longTask") == "true" else kinds[m[1]]
                raw_tags = named.get("extraTags") or named.get("lowCardinalityKeyValues")
                tags = self.tags([raw_tags], f, m.start()) if raw_tags else []
                if api == "MicroProfile Metrics" and "tags" in named:
                    tags = [{"key": k, "values": [v]} for k, v in re.findall(r'"([^"=]+)=([^"]*)"', named["tags"])]
                self.add(f, m.start(), name, kind, f"{api} (@{m[1]})", description=named.get("description"), unit=named.get("unit"),
                         tags=tags, options=options, symbol=symbol, default_name=default)

    def _prometheus_java(self, f: _File) -> None:
        if "io.prometheus" not in f.text:
            return
        kinds = {"Counter": COUNTER, "Gauge": GAUGE, "Histogram": HISTOGRAM, "Summary": SUMMARY, "Info": INFO, "StateSet": GAUGE,
                 "GaugeWithCallback": GAUGE, "CounterWithCallback": COUNTER}
        for m, args, close in self._calls(f, rf"\b({'|'.join(kinds)})\s*\.\s*(build|builder)\s*\("):
            calls = dict(self.chain(f.code, close))
            name = args[0] if args else (calls.get("name") or [""])[0]
            if not name or m[2] == "builder" and args:
                continue
            prefix = [calls[k][0] for k in ("namespace", "subsystem") if calls.get(k)]
            full = ' + "_" + '.join([*prefix, name])
            help_ = args[1] if len(args) > 1 else (calls.get("help") or [None])[0]
            options = ["bornes " + ", ".join(calls[k]) for k in ("buckets", "classicUpperBounds") if calls.get(k)]
            self.add(f, m.start(), full, kinds[m[1]], "Client Prometheus Java", description=help_, unit=(calls.get("unit") or [None])[0],
                     tags=self.labels(calls.get("labelNames") or [], f, m.start()), options=options)

    def _dropwizard(self, f: _File) -> None:
        names = set(re.findall(r"\bMetricRegistry\s+(\w+)\b", f.code))
        if not names or "MeterRegistry" in f.text:
            return
        kinds = {"counter": COUNTER, "timer": TIMER, "meter": COUNTER, "histogram": HISTOGRAM, "register": GAUGE, "gauge": GAUGE}
        for m, args, _c in self._calls(f, rf"\b(?:{'|'.join(sorted(names))})\s*\.\s*({'|'.join(kinds)})\s*\("):
            if args:
                self.add(f, m.start(), args[0], kinds[m[1]], "Dropwizard Metrics")

    def _otel_builders(self, f: _File) -> None:
        if "opentelemetry" not in f.text:
            return
        kinds = {"counterBuilder": COUNTER, "histogramBuilder": HISTOGRAM, "gaugeBuilder": GAUGE, "upDownCounterBuilder": UPDOWN}
        for m, args, close in self._calls(f, rf"\.\s*({'|'.join(kinds)})\s*\("):
            calls = dict(self.chain(f.code, close))
            if args:
                self.add(f, m.start(), args[0], kinds[m[1]], "OpenTelemetry", description=(calls.get("setDescription") or [None])[0],
                         unit=(calls.get("setUnit") or [None])[0])

    def _dotnet(self, f: _File) -> None:
        kinds = {"Counter": COUNTER, "Histogram": HISTOGRAM, "Gauge": GAUGE, "Summary": SUMMARY, "UpDownCounter": UPDOWN}
        prom = bool(re.search(r"using\s+(?:static\s+)?Prometheus\b|\bPrometheus\.Metrics\b", f.text))
        for m, args, _c in self._calls(
                f, r"\.\s*Create(Observable)?(Counter|Histogram|Gauge|Summary|UpDownCounter)\s*(<[^>()]+>)?\s*\("):
            if not args or prom and not m[1] and not m[3]:
                if args:
                    config = " ".join(args[2:])
                    listed = re.search(r"LabelNames\s*=\s*((?:new\s*(?:string)?\s*\[\s*\]\s*)?[{\[][^}\]]*[}\]])", config)
                    raw = [listed[1]] if listed else [re.sub(r"^labelNames\s*:\s*", "", a) for a in args[2:] if re.match(r'(?:labelNames\s*:|"|new\s*(?:string)?\s*\[|\[)', a)]
                    self.add(f, m.start(), args[0], kinds[m[2]], "prometheus-net", description=args[1] if len(args) > 1 else None,
                             tags=self.labels(raw, f, m.start()))
                continue
            if not m[3] and not re.search(r"System\.Diagnostics\.Metrics|IMeterFactory|\bMeter\b", f.text):
                continue
            named = {x[1]: x[2] for a in args if (x := re.match(r"(name|unit|description)\s*:\s*(?!:)(.*)$", a, re.S))}
            plain = [a for a in args if not re.match(r"\w+\s*:\s*(?!:)", a)]
            if m[1] and len(plain) > 1:
                plain.pop(1)  # fonction de lecture
            unit = named.get("unit") or (plain[1] if len(plain) > 1 else None)
            desc = named.get("description") or (plain[2] if len(plain) > 2 else None)
            self.add(f, m.start(), named.get("name") or plain[0], kinds[m[2]], "System.Diagnostics.Metrics",
                     unit=None if unit == "null" else unit, description=None if desc == "null" else desc)

    def _python(self, f: _File) -> None:
        kinds = {"Counter": COUNTER, "Gauge": GAUGE, "Histogram": HISTOGRAM, "Summary": SUMMARY, "Info": INFO, "Enum": GAUGE}
        if "prometheus_client" in f.text:
            local = {}
            for m in re.finditer(r"from\s+prometheus_client(?:\.\w+)?\s+import\s+(\([^)]*\)|[^\n]+)", f.code):
                for item in m[1].strip("()").split(","):
                    words = item.split()
                    if words and words[0] in kinds:
                        local[words[-1]] = kinds[words[0]]
            alias = [m[1] or "prometheus_client" for m in re.finditer(r"^\s*import\s+prometheus_client(?:\s+as\s+(\w+))?", f.code, re.M)]
            pats = [rf"(?<![\w.])({'|'.join(local)})\s*\("] if local else []
            pats += [rf"\b{a}\s*\.\s*({'|'.join(kinds)})\s*\(" for a in alias]
            for pat in pats:
                for m, args, _c in self._calls(f, pat):
                    named = {x[1]: x[2] for a in args if (x := re.match(r"(\w+)\s*=\s*(?!=)(.*)$", a, re.S))}
                    plain = [a for a in args if not re.match(r"\w+\s*=(?!=)", a)]
                    name = named.get("name") or (plain[0] if plain else "")
                    if not name:
                        continue
                    labels = named.get("labelnames") or (plain[2] if len(plain) > 2 else None)
                    prefix = [named[k] for k in ("namespace", "subsystem") if k in named]
                    self.add(f, m.start(), ' + "_" + '.join([*prefix, name]), {**kinds, **local}[m[1]], "prometheus_client",
                             description=named.get("documentation") or (plain[1] if len(plain) > 1 else None), unit=named.get("unit"),
                             tags=self.labels([labels], f, m.start()) if labels else [])
        if "opentelemetry" in f.text:
            self._otel_create(f, r"\.\s*create_(?:observable_)?(up_down_counter|counter|histogram|gauge)\s*\(", "=")

    def _otel_create(self, f: _File, pattern: str, sep: str) -> None:
        kinds = {"counter": COUNTER, "histogram": HISTOGRAM, "gauge": GAUGE, "updowncounter": UPDOWN}
        for m, args, _c in self._calls(f, pattern):
            joined = "\n".join(args)
            opt = {k: x[1] for k in ("name", "unit", "description")
                   if (x := re.search(rf"\b{k}\s*{sep}\s*([\"'`][^\"'`\n]*[\"'`]|[\w.]+)", joined))}
            name = next((a for a in args[:1] if not re.match(r"\w+\s*=", a)), opt.get("name", ""))
            if name:
                self.add(f, m.start(), name, kinds[m[1].replace("_", "").lower()], "OpenTelemetry", unit=opt.get("unit"), description=opt.get("description"))

    def _node(self, f: _File) -> None:
        kinds = {"Counter": COUNTER, "Gauge": GAUGE, "Histogram": HISTOGRAM, "Summary": SUMMARY}
        if re.search(r"prom-client|nestjs-prometheus", f.text):
            for m, args, _c in self._calls(f, r"(?:\bnew\s+(?:[\w$]+\.)?|\bmake)(Counter|Gauge|Histogram|Summary)(?:Provider)?\s*(?:<[^>()]*>\s*)?\("):
                body = args[0] if args else ""
                name = re.search(r"\bname\s*:\s*([^,\n}]+)", body)
                if not name:
                    continue
                help_ = re.search(r"\bhelp\s*:\s*(\"[^\"\n]*\"|'[^'\n]*'|`[^`]*`|[\w.]+)", body)
                labels = re.search(r"\blabelNames\s*:\s*(\[[^\]]*\])", body)
                self.add(f, m.start(), name[1], kinds[m[1]], "prom-client", description=help_[1] if help_ else None,
                         tags=self.labels([labels[1]], f, m.start()) if labels else [])
        if "opentelemetry" in f.text:
            self._otel_create(f, r"\.\s*create(?:Observable)?(UpDownCounter|Counter|Histogram|Gauge)\s*(?:<[^>()]*>\s*)?\(", ":")

    def _go(self, f: _File) -> None:
        if "client_golang" not in f.text:
            return
        kinds = {"Counter": COUNTER, "Gauge": GAUGE, "Histogram": HISTOGRAM, "Summary": SUMMARY}
        for m, args, _c in self._calls(f, r"\bNew(Counter|Gauge|Histogram|Summary)(?:Vec|Func)?\s*\("):
            opts = args[0] if args else ""
            field_ = {k: x[1] for k in ("Namespace", "Subsystem", "Name", "Help")
                      if (x := re.search(rf"\b{k}\s*:\s*((?:\"(?:[^\"\\\n]|\\.)*\"|`[^`]*`|[\w.()]+)(?:\s*\+\s*(?:\"[^\"\n]*\"|[\w.()]+))*)", opts))}
            if "Name" in field_:
                full = ' + "_" + '.join(field_[k] for k in ("Namespace", "Subsystem", "Name") if k in field_ and field_[k] != '""')
                self.add(f, m.start(), full, kinds[m[1]], "client_golang", description=field_.get("Help"),
                         tags=self.labels(args[1:2], f, m.start()))

    # --- fabriques du projet -----------------------------------------------------------------------
    def follow_factories(self) -> None:
        """Remplace la déclaration d'une fabrique, dont le nom est un paramètre, par ses appels."""
        kept: list[dict[str, Any]] = []
        pending = [(d, 0) for d in self.found]
        seen: set[tuple[str, int, str]] = set()
        callers: dict[str, list[tuple[_File, re.Match[str]]]] = {}
        while pending:
            d, hop = pending.pop(0)
            f, pos = d["file"], d["pos"]
            method = f.method(pos)
            used = [p for p in (method[4] if method else []) if "{" + p + "}" in d["name_of"](None)]
            if not used or hop >= MAX_HOPS or f.ext == ".go":
                kept.append(d)
                continue
            _s, begin, end, m_name, params = method  # type: ignore[misc]
            index, param = params.index(used[0]), used[0]
            owner = f.owner(pos)
            types = {owner, *(w for _s, n, h in f.types if n == owner for w in re.findall(r"\b[A-Z]\w+", h))}
            if m_name not in callers:
                pat = re.compile(rf"(?<![\w$]){re.escape(m_name)}\s*(?:<[^>()]*>\s*)?\(")
                callers[m_name] = [(g, m) for g in self.files if m_name in g.text and g.ext == f.ext for m in pat.finditer(g.code)]
            sites = []
            for g, m in callers[m_name]:
                if g is not f and not any(re.search(rf"\b{t}\b", g.text) for t in types):
                    continue
                if g is f and begin <= m.start() <= end or any(x[0] == m.start() for x in g.methods):
                    continue
                args = split_call_args(g.code, m.end() - 1)
                if args is None or len(args) <= index or re.match(r"(?:final\s+)?[\w.]+(?:<[^()]*>)?(?:\[\]|\.\.\.)?\s+\w+$", args[index]):
                    continue  # déclaration d'interface
                sites.append((g, m, args))
            if not sites:
                kept.append(d)
                continue
            for g, m, args in sites:
                key = (g.rel, m.start(), f"{d['type']}{hop}{f.rel}{pos if hop else ''}")
                if key in seen:
                    continue
                seen.add(key)
                build, arg = d["name_of"], re.sub(rf"^{param}\s*[:=]\s*", "", args[index])

                def name_of(env: dict[str, str] | None, build: Any = build, arg: str = arg, g: _File = g, at: int = m.start(),
                            param: str = param) -> str:
                    return build({param: self.value(arg, g, at, env)})

                caller = g.method(m.start())
                where = g.owner(m.start())
                fixed = [t for t in d["tags"] if not re.fullmatch(r"\{.*\}", t["key"])]
                pending.append(({**d, "file": g, "pos": m.start(), "name_of": name_of, "via": d.get("via") or f"{owner}.{m_name}",
                                 "tags": fixed + [t for t in d["tags"] if t not in fixed],
                                 "symbol": where + (f".{caller[3]}" if caller and caller[3] != where else "")}, hop + 1))
        self.found = kept


def _close(code: str, open_idx: int) -> int:
    """Position après la parenthèse qui ferme celle de ``open_idx``."""
    depth, i = 0, open_idx
    while i < len(code):
        c = code[i]
        if c in "\"'":
            i += 1
            while i < len(code) and code[i] != c:
                i += 2 if code[i] == "\\" else 1
        elif c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return len(code)


def _in_string(code: str, pos: int) -> bool:
    line = code[code.rfind("\n", 0, pos) + 1: pos]
    return re.sub(r"\\.", "", line).count('"') % 2 == 1


def _annotated(code: str, pos: int) -> tuple[str, bool]:
    """Ce que porte une annotation : (nom, vrai si c'est un type)."""
    while m := re.compile(r"\s*@[\w.]+(\s*\()?").match(code, pos):
        pos = _close(code, m.end() - 1) if m[1] else m.end()
    head = code[pos: pos + 600]
    kind = re.match(r"[^({;=]*?\b(?:class|interface|record|object)\s+(\w+)", head)
    if kind:
        return kind[1], True
    method = re.match(r"[^({;=]*?(\w+)\s*\(", head)
    return (method[1] if method else ""), False


def _merge_tags(into: list[dict[str, Any]], more: list[dict[str, Any]]) -> None:
    for t in more:
        same = next((x for x in into if x["key"] == t["key"]), None)
        if same is None:
            into.append({"key": t["key"], "values": list(t["values"])})
        else:
            same["values"] += [v for v in t["values"] if v not in same["values"]]


@dataclass
class CodeMetrics:
    """Entrées : ``(module, chemin, texte)``. Sortie : une métrique par nom et type, avec toutes ses preuves."""

    files: list[tuple[str, str, str]] = field(default_factory=list)

    def extract(self) -> list[dict[str, Any]]:
        reader = _Reader([_File(*f) for f in self.files])
        reader.read()
        reader.follow_factories()
        out: dict[tuple[str, ...], dict[str, Any]] = {}
        for d in reader.found:
            f: _File = d["file"]
            name = d["name_of"](None) if d["expr"] else d["default_name"] or ""
            if not name:
                continue
            line = f.line(d["pos"])
            resolved = "{" not in name
            key = (name, d["type"], d["api"].split(" (")[0], "" if resolved else f.rel)
            evidence = {"path": f.rel, "line": line, "symbol": d["symbol"]}
            if key in out:
                m = out[key]
                if f.module not in m["modules"]:
                    m["modules"].append(f.module)
                if evidence not in m["evidence"]:
                    m["evidence"].append(evidence)
                _merge_tags(m["tags"], d["tags"])
                m["description"], m["unit"] = m["description"] or d["description"], m["unit"] or d["unit"]
                m["options"] += [o for o in d["options"] if o not in m["options"]]
                continue
            tags: list[dict[str, Any]] = []
            _merge_tags(tags, d["tags"])
            out[key] = {"name": name, "name_resolved": resolved, "default_name": not d["expr"], "type": d["type"], "api": d["api"],
                        "description": d["description"], "unit": d["unit"], "tags": tags, "options": d["options"], "via": d.get("via"),
                        "modules": [f.module], "evidence": [evidence]}
        return sorted(out.values(), key=lambda m: (not m["name_resolved"], m["name"], m["type"], m["evidence"][0]["path"]))
