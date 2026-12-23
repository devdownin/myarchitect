"""Angular, AngularJS et Kendo UI : version installée, preuve, et licence quand elle est commerciale.

La version d'un paquet npm vient du fichier de verrouillage (npm, Yarn, pnpm, Bun) s'il existe : ``^15.2.0`` dans
``package.json`` est une plage, pas la version livrée. À défaut, la plage déclarée est restituée telle quelle.
Les bibliothèques sans paquet npm (Bower, WebJars, NuGet, CDN, fichier copié dans le dépôt) sont lues aussi.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass, field
import json
import os
from pathlib import Path, PurePosixPath
import re
from typing import Any

import yaml

from myarchitec.common.exclusions import is_excluded, iter_audit_files

UNSPECIFIED = "non précisée"
FLOATING = "non figée"

FRONT_NAMES = {"angular": "Angular", "angularjs": "AngularJS", "kendo-core": "Kendo UI Core"}
_PAID = "commerciale (Progress)"
# Produit -> (nom, licence). Une licence couvre un développeur, pas une application.
COMMERCIAL: dict[str, tuple[str, str]] = {
    "kendo-angular": ("Kendo UI for Angular", _PAID),
    "kendo-react": ("KendoReact", "commerciale (Progress), une partie des composants est gratuite"),
    "kendo-vue": ("Kendo UI for Vue", _PAID),
    "kendo-jquery": ("Kendo UI for jQuery", _PAID),
    "telerik-aspnet-core": ("Telerik UI for ASP.NET Core (Kendo UI)", _PAID),
    "telerik-aspnet-mvc": ("Telerik UI for ASP.NET MVC (Kendo UI)", _PAID),
    "telerik-jsp": ("Telerik UI for JSP (Kendo UI)", _PAID),
    "kendo-ui": ("Kendo UI", _PAID),
}

_SECTIONS = ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies")
_NUMBER = re.compile(r"[\^~>=v\s]*\d")
# Thèmes, icônes et outils publiés sous licence libre, ou sans composant d'interface.
_KENDO_FREE = re.compile(r"@progress/kendo-(?:theme-|svg-icons$|font-icons$|file-saver$|licensing$|e2e$)")
_KENDO_EDITIONS = (("@progress/kendo-angular-", "kendo-angular"), ("@progress/kendo-react-", "kendo-react"), ("@progress/kendo-vue-", "kendo-vue"))
_MARKUP = frozenset({".html", ".htm", ".xhtml", ".jsp", ".jspf", ".tag", ".cshtml", ".vbhtml", ".razor", ".aspx", ".ascx", ".master", ".ftl", ".php"})
_CDN: tuple[tuple[re.Pattern[str], str], ...] = tuple((re.compile(rx, re.I), p) for rx, p in (
    (r"(?:kendo\.cdn\.telerik\.com|cdn\.kendostatic\.com)/(?P<v>\d{4}\.\d+\.\d+)/[^\"'\s]*kendo\.", "kendo-jquery"),
    (r"@progress/kendo-ui@(?P<v>\d[\w.]*)?", "kendo-jquery"),
    (r"kendo-ui-core(?:@|/)(?P<v>\d{4}\.\d+\.\d+)", "kendo-core"),
    (r"/angular(?:\.?js)?[/@](?P<v>1\.\d+\.\d+)", "angularjs"), (r"\bangular-(?P<v>1\.\d+\.\d+)(?:\.min)?\.js", "angularjs")))
_VENDORED = re.compile(r"(?:angular(?:-1\.\d+\.\d+)?|kendo\.(?:all|web|ui\.core|core|mobile|dataviz))(?:\.min)?\.js", re.I)
_KEY_FILES = frozenset({"telerik-license.txt", "kendo-ui-license.txt"})
_KEY_USE = re.compile(r"\b(?:TELERIK_LICENSE|KENDO_UI_LICENSE)\b|kendo-ui-license\s+activate")
_KEY_USE_SUFFIX = frozenset({".yml", ".yaml", ".sh", ".ps1", ".cmd", ".bat", ".groovy", ".json"})


def installed_note(version: str, declared: str, lockfile: str) -> str:
    return f"`{declared}` déclaré, version installée lue dans `{lockfile}`" if lockfile and declared != version else ""


def commercial_line(component: dict[str, Any]) -> str:
    """Une ligne lisible : nom, version, licence, et clé trouvée dans le dossier."""
    keys = component.get("license_key_files") or []
    return (f"{component['name']} {component['version']} : licence {component['license']}, nominative par développeur"
            + (f". Clé présente dans le dossier ({', '.join(keys[:3])}), à ne pas versionner" if keys else ""))


@dataclass
class FrontHit:
    """Une bibliothèque lue à un endroit. ``version`` : installée si elle est connue, sinon la plage déclarée."""

    product: str
    version: str
    path: str
    line: int
    declared: str = ""
    lockfile: str = ""
    packages: list[str] = field(default_factory=list)
    peer: bool = False

    @property
    def name(self) -> str:
        return FRONT_NAMES.get(self.product) or COMMERCIAL[self.product][0]

    @property
    def evidence(self) -> str:
        return f"{self.path}:{self.line}"

    @property
    def note(self) -> str:
        return installed_note(self.version, self.declared, self.lockfile)


@dataclass
class FrontScan:
    hits: list[FrontHit] = field(default_factory=list)
    key_files: list[str] = field(default_factory=list)
    key_uses: list[str] = field(default_factory=list)

    def libraries(self) -> list[dict[str, Any]]:
        """Angular et AngularJS, au format de l'inventaire."""
        return [{**asdict(h), "name": h.name} for h in self.hits if h.product in ("angular", "angularjs")]

    def frameworks(self) -> list[dict[str, Any]]:
        out = []
        for product in dict.fromkeys(h.product for h in self.hits):
            mine = [h for h in self.hits if h.product == product]
            row: dict[str, Any] = {"name": mine[0].name, "evidence_files": sorted({h.path for h in mine})}
            if version := _versions(mine):
                row["version"] = version
            if product in COMMERCIAL:
                row["license"] = COMMERCIAL[product][1]
            out.append(row)
        return out

    def commercial(self) -> list[dict[str, Any]]:
        out = []
        for product in (p for p in COMMERCIAL if any(h.product == p for h in self.hits)):
            mine = [h for h in self.hits if h.product == product]
            out.append({
                "name": mine[0].name, "version": _versions(mine) or UNSPECIFIED, "license": COMMERCIAL[product][1],
                "packages": sorted({p for h in mine for p in h.packages}), "evidence_files": sorted({h.path for h in mine}),
                "license_key_files": self.key_files, "license_activation": self.key_uses,
            })
        return out


def _versions(hits: Iterable[FrontHit]) -> str:
    """Trois versions au plus, la plus répandue d'abord."""
    ranked = [v for v, _n in Counter(h.version for h in hits if h.version not in (UNSPECIFIED, FLOATING)).most_common()]
    return ", ".join(ranked[:3]) + (f" et {len(ranked) - 3} autres" if len(ranked) > 3 else "")


def _line(text: str, pos: int) -> int:
    return text.count("\n", 0, max(0, pos)) + 1


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return ""


def _load_yaml(text: str) -> list[Any]:
    try:
        return list(yaml.load_all(text, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader)))  # noqa: S506 (chargeur sûr)
    except (yaml.YAMLError, ValueError):
        return []


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


class NpmVersions:
    """Version installée d'un paquet, lue dans le fichier de verrouillage le plus proche du ``package.json``."""

    _LOCKS = ("package-lock.json", "npm-shrinkwrap.json", "pnpm-lock.yaml", "yarn.lock", "bun.lock")

    def __init__(self, root: Path) -> None:
        self.root = root
        self._cache: dict[Path, Any] = {}
        self._catalogs: dict[str, Any] | None = None

    def _content(self, path: Path) -> Any:
        if path not in self._cache:
            text = _read(path)
            if path.name.endswith(".json"):
                try:
                    data: Any = _dict(json.loads(text))
                except ValueError:
                    data = {}
            elif path.name == "pnpm-lock.yaml":  # ``packages`` et ``snapshots``, volumineux, ne servent pas
                kept = re.sub(r"(?ms)^(?:packages|snapshots):.*?(?=^---|\Z)", "", text)
                data = [d for d in _load_yaml(kept) if isinstance(d, dict)]
            else:
                data = text
            self._cache[path] = data
        return self._cache[path]

    def _catalog(self, name: str, spec: str) -> str:
        """``catalog:`` (pnpm) : la plage est écrite dans ``pnpm-workspace.yaml``."""
        if self._catalogs is None:
            docs = _load_yaml(_read(self.root / "pnpm-workspace.yaml"))
            self._catalogs = _dict(docs[0]) if docs else {}
        which = spec.partition(":")[2].strip()
        named = _dict(_dict(self._catalogs.get("catalogs")).get(which or "default"))
        found = named.get(name) or (_dict(self._catalogs.get("catalog")).get(name) if which in ("", "default") else None)
        return str(found or spec)

    def resolve(self, rel: str, name: str, raw: str) -> tuple[str, str, str]:
        """(version, plage déclarée, fichier de verrouillage) pour ``name`` déclaré ``raw`` dans ``rel``."""
        declared = self._catalog(name, raw) if raw.startswith("catalog:") else raw
        if declared.startswith("npm:"):
            declared = declared.rpartition("@")[2]
        here = PurePosixPath(rel).parent
        for folder in (here, *here.parents):
            for lock in self._LOCKS:
                path = self.root / folder / lock
                if not path.is_file() or path.is_symlink():
                    continue
                version = self._locked(path, here.relative_to(folder).as_posix(), name, raw)
                if version:
                    return version, declared, (folder / lock).as_posix()
        return (declared.strip() if _NUMBER.match(declared) else FLOATING), declared, ""

    def _locked(self, path: Path, sub: str, name: str, raw: str) -> str | None:
        data = self._content(path)
        found: Any = None
        if path.name.endswith(".json"):
            packages = _dict(data.get("packages"))
            parts = [] if sub == "." else sub.split("/")
            for n in range(len(parts), -1, -1):
                key = "/".join([*parts[:n], "node_modules", name])
                if key in packages:
                    found = _dict(packages[key]).get("version")
                    break
            found = found or _dict(_dict(data.get("dependencies")).get(name)).get("version")
        elif path.name == "pnpm-lock.yaml":
            for doc in data:
                scope = _dict(_dict(doc.get("importers")).get(sub)) if "importers" in doc else doc if sub == "." else {}
                for section in _SECTIONS:
                    entry = _dict(scope.get(section)).get(name)
                    found = found or (entry.get("version") if isinstance(entry, dict) else entry)
        elif path.name == "bun.lock":
            m = re.search(rf'(?m)^\s*"{re.escape(name)}": \["{re.escape(name)}@([^"]+)"', data)
            found = m[1] if m else None
        else:
            entries = re.findall(rf'(?m)^("?{re.escape(name)}@[^\n]*):\n\s+version:?\s+"?([^"\s]+)', data)
            wanted = {f"{name}@{raw}", f"{name}@npm:{raw}"}
            found = next((v for keys, v in entries if wanted & {k.strip().strip('"') for k in keys.replace('"', "").split(",")}), None)
            if found is None and len({v for _k, v in entries}) == 1:
                found = entries[0][1]
        m = re.match(r"\d+\.\d+[\w.+-]*", str(found or ""))
        return m[0].split("_")[0] if m else None


def _common_version(versions: Sequence[str]) -> str:
    """Version la plus fréquente, puis la plus haute."""
    counts = Counter(v for v in versions if v != FLOATING)
    if not counts:
        return FLOATING
    return max(counts, key=lambda v: (counts[v], [int(n) for n in re.findall(r"\d+", v)]))


def _npm(rel: str, text: str, npm: NpmVersions, scan: FrontScan) -> None:
    try:
        data = json.loads(text)
    except ValueError:
        return
    deps: dict[str, tuple[str, bool]] = {}
    for section in _SECTIONS:
        for name, raw in _dict(_dict(data).get(section)).items():
            if isinstance(raw, str):
                deps.setdefault(name, (raw, section == "peerDependencies"))

    def line(name: str) -> int:
        return _line(text, m.start() if (m := re.search(rf'"{re.escape(name)}"\s*:', text)) else 0)

    core = next((n for n in ("@angular/core", "@angular/common", "@angular/platform-browser") if n in deps), None)
    for name in filter(None, (core, "angular", "kendo-ui-core")):
        if name not in deps:
            continue
        version, declared, lock = npm.resolve(rel, name, deps[name][0])
        product = "kendo-core" if name == "kendo-ui-core" else "angularjs" if name == "angular" else "angular"
        scan.hits.append(FrontHit(product, version, rel, line(name), declared, lock, [name], deps[name][1]))

    editions: dict[str, list[str]] = {}
    for name in deps:
        if name.startswith("@progress/kendo-") and not _KENDO_FREE.match(name):
            product = "kendo-jquery" if name == "@progress/kendo-ui" else next((p for prefix, p in _KENDO_EDITIONS if name.startswith(prefix)), "kendo-ui")
            editions.setdefault(product, []).append(name)
    if len(editions) > 1:
        editions.pop("kendo-ui", None)  # socle commun (dessin, dates) d'une édition déjà nommée
    for product, names in editions.items():
        resolved = {n: npm.resolve(rel, n, deps[n][0]) for n in names}
        version = _common_version([r[0] for r in resolved.values()])
        shown = next((n for n in names if resolved[n][0] == version), names[0])
        scan.hits.append(FrontHit(product, version, rel, line(shown), resolved[shown][1], resolved[shown][2], sorted(names),
                                  all(deps[n][1] for n in names)))


def _blank_comments(text: str) -> str:
    return re.sub(r"<!--.*?-->|@\*.*?\*@|<%--.*?--%>", lambda m: re.sub(r"[^\n]", " ", m[0]), text, flags=re.S)


def _dotnet_product(package: str) -> str | None:
    low = package.lower()
    if re.fullmatch(r"telerik\.ui\.for\.aspnet\.core(?:\.trial)?", low):
        return "telerik-aspnet-core"
    if re.fullmatch(r"telerik\.ui\.for\.aspnet\.mvc\d?(?:\.trial)?|kendo\.mvc", low):
        return "telerik-aspnet-mvc"
    if low == "kendouicore":
        return "kendo-core"
    if re.fullmatch(r"kendoui(?:professional|complete|enterprise|web|dataviz|mobile)[\w.]*", low):
        return "kendo-jquery"
    return "angularjs" if re.fullmatch(r"angularjs(?:\.core)?", low) else None


def _dotnet(rel: str, text: str, central: dict[str, str], scan: FrontScan) -> None:
    found: dict[str, FrontHit] = {}
    for m in re.finditer(r"<(PackageReference|Reference|package)\s([^>]*?)(/?)>", text, re.S):
        attrs = {k.lower(): v for k, v in re.findall(r'([\w:]+)\s*=\s*"([^"]*)"', m[2])}
        package, _, rest = (attrs.get("include") or attrs.get("id") or "").partition(",")
        product = _dotnet_product(package.strip())
        if product is None:
            continue
        inner = "" if m[3] else text[m.end():].partition(f"</{m[1]}>")[0]
        nested = re.search(r"<Version>\s*([^<\s]+)", inner)
        assembly = re.search(r"Version=([\d.]+)", rest)
        version = (attrs.get("version") or attrs.get("versionoverride") or (nested[1] if nested else "") or central.get(package.strip().lower())
                   or (assembly[1] if assembly else ""))
        hit = FrontHit(product, version if _NUMBER.match(version) else UNSPECIFIED if not version or "$" in version else FLOATING, rel,
                       _line(text, m.start()), version, "", [package.strip()])
        if product not in found or found[product].version == UNSPECIFIED:
            found[product] = hit
    scan.hits += found.values()


def _maven(rel: str, text: str, props: dict[str, str], scan: FrontScan) -> None:
    for m in re.finditer(r"<dependency>(.*?)</dependency>", text, re.S):
        group, artifact, version = ((t[1] if (t := re.search(rf"<{tag}>\s*([^<\s]+)", m[1])) else "") for tag in ("groupId", "artifactId", "version"))
        webjar = group.startswith("org.webjars")
        product = ("telerik-jsp" if group == "com.kendoui" else "angularjs" if webjar and artifact in ("angularjs", "angular")
                   else "kendo-core" if webjar and artifact == "kendo-ui-core" else None)
        if product:
            version = re.sub(r"\$\{([^}]+)\}", lambda v: props.get(v[1], v[0]), version)
            scan.hits.append(FrontHit(product, version if _NUMBER.match(version) else UNSPECIFIED, rel, _line(text, m.start(1)), version, "", [f"{group}:{artifact}"]))


def _markup(rel: str, text: str, scan: FrontScan) -> None:
    text = _blank_comments(text).replace("@@", "@")
    for rx, product in _CDN:
        found = list(rx.finditer(text))
        if found:
            best = next((m for m in found if m["v"]), found[0])
            version = (best["v"] or "").rstrip(".") or UNSPECIFIED
            if not any(h.product == product and h.path == rel for h in scan.hits):
                scan.hits.append(FrontHit(product, version, rel, _line(text, best.start()), version))


def _vendored(root: Path, extra_excludes: Sequence[str], scan: FrontScan) -> None:
    """Fichiers copiés dans le dépôt : l'inventaire écarte ``*.min.js``, leur en-tête donne pourtant la version."""
    for current, dirs, names in os.walk(root, followlinks=False):
        rel_dir = Path(current).relative_to(root)
        dirs[:] = sorted(d for d in dirs if not is_excluded(f"{(rel_dir / d).as_posix()}/", extra_excludes))
        for name in sorted(names):
            path, rel = Path(current) / name, (rel_dir / name).as_posix()
            if path.is_symlink():
                continue
            if name.lower() in _KEY_FILES:
                scan.key_files.append(rel)
                continue
            if not _VENDORED.fullmatch(name) or is_excluded(rel.replace(".min.js", ".js"), extra_excludes):
                continue
            try:
                with path.open(encoding="utf-8-sig", errors="replace") as fh:
                    head = fh.read(4000)
            except OSError:
                continue
            if m := re.search(r"AngularJS v(1\.\d+\.\d+)", head):
                scan.hits.append(FrontHit("angularjs", m[1], rel, _line(head, m.start())))
            elif m := re.search(r"Kendo UI(?: \w+)? v(\d{4}\.\d+\.\d+)", head):
                core = "Licensed under the Apache License" in head
                scan.hits.append(FrontHit("kendo-core" if core else "kendo-jquery", m[1], rel, _line(head, m.start())))


def scan_frontend(root: Path, extra_excludes: Sequence[str] = (), files: Iterable[Path] | None = None) -> FrontScan:
    """Bibliothèques d'interface suivies sous ``root``. ``files`` évite un second parcours quand l'appelant l'a déjà fait."""
    if files is None:
        root = root.resolve()
    scan, npm = FrontScan(), NpmVersions(root)
    central: dict[str, str] = {}
    props: dict[str, str] = {}
    poms, projects = [], []
    for path in files if files is not None else iter_audit_files(root, extra_excludes=extra_excludes):
        rel, name, suffix = path.relative_to(root).as_posix(), path.name.lower(), path.suffix.lower()
        if name == "package.json":
            _npm(rel, _read(path), npm, scan)
        elif name == "bower.json":
            text = _read(path)
            if m := re.search(r'"angular"\s*:\s*"(?:[^"#]*#)?([^"]+)"', text):
                scan.hits.append(FrontHit("angularjs", m[1] if _NUMBER.match(m[1]) else FLOATING, rel, _line(text, m.start()), m[1], "", ["angular"]))
            if m := re.search(r'"kendo-ui(-core)?"\s*:\s*"(?:[^"#]*#)?([^"]+)"', text):
                scan.hits.append(FrontHit("kendo-core" if m[1] else "kendo-jquery", m[2] if _NUMBER.match(m[2]) else FLOATING, rel, _line(text, m.start()), m[2]))
        elif name == "pom.xml":
            text = _blank_comments(_read(path))
            poms.append((rel, text))
            for block in re.findall(r"<properties>(.*?)</properties>", text, re.S):
                for key, value in re.findall(r"<([\w.-]+)>([^<]+)</\1>", block):
                    props.setdefault(key, value.strip())
        elif suffix in (".csproj", ".fsproj", ".vbproj") or name in ("packages.config", "directory.build.props"):
            projects.append((rel, _blank_comments(_read(path))))
        elif name == "directory.packages.props":
            for tag in re.findall(r"<PackageVersion\s[^>]*>", _blank_comments(_read(path))):
                attrs = {k.lower(): v for k, v in re.findall(r'(\w+)\s*=\s*"([^"]*)"', tag)}
                central[attrs.get("include", "").lower()] = attrs.get("version", "")
        elif suffix in _MARKUP:
            _markup(rel, _read(path), scan)
        if suffix in _KEY_USE_SUFFIX or name in ("jenkinsfile", "dockerfile"):
            text = _read(path)
            if m := _KEY_USE.search(text):
                scan.key_uses.append(f"{rel}:{_line(text, m.start())}")
    for rel, text in projects:
        _dotnet(rel, text, central, scan)
    for rel, text in poms:
        _maven(rel, text, props, scan)
    _vendored(root, extra_excludes, scan)
    # Une dépendance « peer » dit avec quoi une bibliothèque est compatible : elle ne compte que si rien d'autre n'est déclaré.
    direct = {h.product for h in scan.hits if not h.peer}
    scan.hits = [h for h in scan.hits if not h.peer or h.product not in direct]
    return scan


__all__ = ["COMMERCIAL", "FRONT_NAMES", "FrontHit", "FrontScan", "NpmVersions", "commercial_line", "installed_note", "scan_frontend"]
