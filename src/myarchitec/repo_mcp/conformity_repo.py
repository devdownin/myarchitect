"""Lecture partagée d'un dépôt pour les preuves de conformité : fichiers, réglages, CI, images, charges Kubernetes."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from functools import cached_property
import os
from pathlib import Path, PurePosixPath
import re
from typing import Any

import yaml

from myarchitec.common.dockerfiles import is_dev_dockerfile, is_dockerfile
from myarchitec.common.exclusions import iter_audit_files

from .conformity_gitlab import Pipeline, read_pipeline
from .gitlab_neighbours import neighbour_reader
from .helm_render import chart_releases, is_subchart
from .db_access import _flatten
from .heuristics import _without_comments, is_audit_test_path

Site = dict[str, Any]


@dataclass
class Check:
    """Un critère d'une exigence : prouvé (``gap`` vide, avec ses emplacements) ou non, avec ce qui manque."""

    text: str
    sites: list[Site] = field(default_factory=list)
    gap: str = ""

    @property
    def proved(self) -> bool:
        return not self.gap


@dataclass(frozen=True)
class SourceFile:
    rel: str
    path: Path
    text: str

    @property
    def name(self) -> str:
        return self.rel.rsplit("/", 1)[-1]

    @property
    def suffix(self) -> str:
        return PurePosixPath(self.rel).suffix.lower()

    @cached_property
    def lines(self) -> list[str]:
        """Lignes sans les commentaires : un réglage en commentaire ne prouve rien."""
        return _without_comments(self.text.splitlines(), self.suffix, self.name.lower())

    @cached_property
    def code(self) -> str:
        return "\n".join(self.lines)

    def site(self, pattern: str | re.Pattern[str]) -> Site | None:
        rx = re.compile(pattern) if isinstance(pattern, str) else pattern
        # Écarter d'un coup un fichier sans correspondance : bien plus rapide que ligne à ligne sur un grand dépôt.
        # `\\s` ne franchit pas les fins de ligne, faute de quoi de longues plages vides coûteraient très cher.
        if not re.search(r"\(\?!|\[[^\]]*\\s", rx.pattern) and not re.compile(rx.pattern.replace(r"\s", r"[^\S\n]"), rx.flags | re.M).search(self.code):
            return None
        return next(({"path": self.rel, "line": i} for i, line in enumerate(self.lines, 1) if rx.search(line)), None)

    def at(self, line: int) -> Site:
        return {"path": self.rel, "line": line}


@dataclass(frozen=True)
class Step:
    """Étape de CI active, avec ce qui la déclenche."""

    file: SourceFile
    uses: str
    run: str
    options: dict[str, Any]
    events: frozenset[str]
    # Étape sous condition, ou dont l'échec ne bloque rien : elle existe, mais ne contrôle pas chaque passage.
    optional: bool = False
    job: str = ""  # tâche GitLab
    borrowed: str = ""  # fichier d'un autre projet GitLab qui écrit la tâche

    def site(self) -> Site:
        if self.borrowed:
            project = re.split(r"[@:]", self.borrowed, maxsplit=1)[0]
            return self.file.site(rf"project[\"']?\s*:\s*[\"']?/?{re.escape(project)}\b") or self.file.site(r"^include\s*:") or self.file.at(1)
        if self.job:
            return self.file.site(rf"^[\"']?{re.escape(self.job)}[\"']?\s*:") or self.file.at(1)
        first = next((x.strip() for x in self.run.splitlines() if x.strip()), "")
        return self.file.site(re.escape(self.uses or first)) or self.file.at(1)


@dataclass(frozen=True)
class Workload:
    file: SourceFile
    line: int
    name: str
    containers: list[dict[str, Any]]


BUILD_FILES = ("pom.xml", "build.gradle", "build.gradle.kts")
_WORKFLOW_RE = re.compile(r"(?:^|/)\.github/workflows/[^/]+\.ya?ml$")
_OTHER_CI_RE = re.compile(r"(?:^|/)(?:Jenkinsfile[^/]*|azure-pipelines[^/]*\.ya?ml|bitbucket-pipelines\.yml|\.travis\.yml|\.drone\.yml)$|(?:^|/)\.circleci/config\.yml$|(?:^|/)\.teamcity/|(?:^|/)cloudbuild\.ya?ml$", re.I)
# Azure Pipelines n'impose aucun nom de fichier : on le reconnaît à son contenu.
_AZURE_RE = re.compile(r"^(?:trigger|pr|pool|stages|extends|resources)\s*:", re.M)
_CONFIG_RE = re.compile(r"(?:^|/)(?:application|bootstrap)[\w.-]*\.(?:ya?ml|properties)$")
# Autres langages de serveur : chaque exigence dit lesquels elle sait lire, et ne conclut pas si un autre est présent.
_BACKEND_SUFFIXES = {".kt": "Kotlin", ".scala": "Scala", ".groovy": "Groovy", ".py": "Python", ".go": "Go", ".rb": "Ruby", ".php": "PHP",
                     ".rs": "Rust", ".vb": "Visual Basic", ".fs": "F#"}
_NODE_SERVER_RE = re.compile(r'"(?:express|fastify|koa|@nestjs/core|@hapi/hapi|@grpc/grpc-js)"\s*:')


class Repo:
    def __init__(self, root: Path, extra_excludes: Sequence[str] = (), beside: Path | None = None) -> None:
        """``beside`` : dépôt d'origine, quand ``root`` n'en est qu'une copie ; ses voisins complètent la CI GitLab."""
        self.root = root.resolve()
        self.beside = beside or self.root
        self.files = [SourceFile(p.relative_to(self.root).as_posix(), p, p.read_text(encoding="utf-8", errors="replace"))
                      for p in iter_audit_files(self.root, extra_excludes=extra_excludes)]
        self.prod = [f for f in self.files if not is_audit_test_path(f.rel)]
        self.tests = [f for f in self.files if is_audit_test_path(f.rel)]

    def of(self, *suffixes: str, tests: bool = False) -> list[SourceFile]:
        return [f for f in (self.tests if tests else self.prod) if f.suffix in suffixes]

    # --- Modules --------------------------------------------------------------------------------------------

    @cached_property
    def _build_dirs(self) -> set[str]:
        return {f.rel.rpartition("/")[0] for f in self.files if f.name in BUILD_FILES or f.suffix == ".csproj"}

    def module(self, rel: str) -> str:
        """Dossier du manifeste de construction le plus proche ; vide à la racine."""
        folder = rel.rpartition("/")[0]
        while folder and folder not in self._build_dirs:
            folder = folder.rpartition("/")[0]
        return folder

    def manifests(self, module: str) -> str:
        """Texte des manifestes du module et de ses parents : une dépendance peut venir du parent."""
        dirs = {module}
        while module:
            module = module.rpartition("/")[0]
            dirs.add(module)
        return "\n".join(f.code for f in self.files if (f.name in BUILD_FILES or f.suffix == ".csproj") and f.rel.rpartition("/")[0] in dirs)

    @cached_property
    def other_backends(self) -> list[str]:
        """Langages de serveur du dépôt hors Java et C#, y compris Node."""
        found = {_BACKEND_SUFFIXES[f.suffix] for f in self.prod if f.suffix in _BACKEND_SUFFIXES}
        # Des scripts d'appoint ou de construction ne sont pas un serveur.
        if not any(re.fullmatch(r"pyproject\.toml|setup\.py|Pipfile|requirements[\w.-]*\.txt", f.name) for f in self.prod) and not any(
                f.suffix == ".py" and re.search(r"^[ \t]*(?:import|from)\s+(?:flask|fastapi|django|sqlalchemy|aiohttp|tornado|grpc)\b", f.code, re.M) for f in self.prod):
            found.discard("Python")
        if not any(f.suffix == ".groovy" and "/src/main/" in f"/{f.rel}" and "buildSrc" not in f.rel.split("/") for f in self.prod):
            found.discard("Groovy")
        if any(f.name == "package.json" and _NODE_SERVER_RE.search(f.text) for f in self.prod):
            found.add("Node.js")
        return sorted(found)

    # --- Réglages -------------------------------------------------------------------------------------------

    @cached_property
    def settings(self) -> list[tuple[SourceFile, str, str]]:
        """Couples clé, valeur des ``application*`` de Spring, tous profils ; clés en minuscules, sans tirets."""
        out: list[tuple[SourceFile, str, str]] = []
        for f in self.prod:
            if not _CONFIG_RE.search(f.rel):
                continue
            pairs: list[tuple[str, Any]] = []
            if f.suffix == ".properties":
                pairs = [(m[1], m[2]) for line in f.lines if (m := re.match(r"\s*([^=:\s]+)\s*[=:]\s*(.*)$", line))]
            else:
                for doc in self.yaml_docs(f) or []:
                    pairs += _flatten(doc)
            for key, value in pairs:
                values = value if isinstance(value, list) else [value]
                shown = str(value).lower() if isinstance(value, bool) else ",".join("" if v is None else str(v) for v in values)
                out.append((f, key.replace("-", "").lower(), shown.strip()))
        return out

    @cached_property
    def unreadable_settings(self) -> list[str]:
        return [f.rel for f in self.prod if _CONFIG_RE.search(f.rel) and f.suffix != ".properties" and self.yaml_docs(f) is None]

    @cached_property
    def external_settings(self) -> bool:
        """Réglages servis par un dépôt ou un serveur de configuration : ce qui est lu ici peut y être remplacé."""
        return any(re.search(r"spring-cloud-(?:starter-)?config\b|spring-cloud-config-client|spring-cloud-starter-(?:consul|zookeeper)-config", f.code)
                   for f in self.files if f.name in BUILD_FILES) or any(k == "spring.config.import" and re.search(r"configserver|consul|vault|zookeeper", v)
                                                                       for _, k, v in self.settings)

    def setting(self, *keys: str) -> list[tuple[SourceFile, str]]:
        wanted = {k.replace("-", "").lower() for k in keys}
        return [(f, v) for f, k, v in self.settings if k in wanted]

    def env_setting(self, name: str) -> list[tuple[SourceFile, str]]:
        """La même clé passée par variable d'environnement ou en ligne de commande, où que ce soit dans le dépôt."""
        rx = re.compile(re.escape(name) + r"\b[\"']?\s*[:=,]?\s*(?:\n\s*value\s*:\s*)?[\"']?([^\s\"'}]*)", re.I)
        return [(f, m[1]) for f in self.prod for m in rx.finditer(f.code)]

    @staticmethod
    def yaml_docs(f: SourceFile) -> list[Any] | None:
        """Documents YAML, ou ``None`` si le fichier est un gabarit ou n'est pas lisible."""
        try:
            return [d for d in yaml.safe_load_all(f.text) if d is not None]
        except (yaml.YAMLError, ValueError, RecursionError):
            return None

    # --- CI -------------------------------------------------------------------------------------------------

    @cached_property
    def workflows(self) -> list[tuple[SourceFile, dict[Any, Any] | None]]:
        out: list[tuple[SourceFile, dict[Any, Any] | None]] = []
        for f in self.files:
            if _WORKFLOW_RE.search(f.rel) and "/" not in f.rel.replace(".github/workflows/", "", 1):
                docs = self.yaml_docs(f)
                out.append((f, docs[0] if docs and isinstance(docs[0], dict) else None))
        return out

    @cached_property
    def gitlab(self) -> Pipeline | None:
        by_rel = {f.rel: f.text for f in self.files}
        return read_pipeline(by_rel.get, projects=neighbour_reader(self.beside))

    @cached_property
    def other_ci(self) -> list[str]:
        """Ce qui, dans la CI, n'a pas pu être lu."""
        unread = [f"inclusion GitLab {x}" for x in self.gitlab.unread] if self.gitlab else []
        return unread + [f.rel for f in self.files if _OTHER_CI_RE.search(f.rel) or f.suffix in (".yml", ".yaml") and ".github/" not in f.rel
                and len(set(_AZURE_RE.findall(f.text))) >= 2 and re.search(r"^\s*(?:-\s*)?(?:steps|jobs|stages|template)\s*:", f.text, re.M)]

    @staticmethod
    def jobs(doc: dict[Any, Any] | None) -> list[dict[str, Any]]:
        jobs = (doc or {}).get("jobs")
        return [j for j in jobs.values() if isinstance(j, dict) and not _never(j)] if isinstance(jobs, dict) else []

    @cached_property
    def steps(self) -> list[Step]:
        out: list[Step] = []
        for f, doc in self.workflows:
            on = (doc or {}).get("on", (doc or {}).get(True))
            events = frozenset([on] if isinstance(on, str) else [str(e) for e in on or []])
            if "push" in events and isinstance(on, dict) and isinstance(on["push"], dict) and set(on["push"]) & {"tags"} and "branches" not in on["push"]:
                events = events - {"push"} | {"tag"}
            for job in self.jobs(doc):
                for s in job.get("steps") or []:
                    if isinstance(s, dict) and not _never(s):
                        options = s.get("with") if isinstance(s.get("with"), dict) else {}
                        run = "\n".join(x for x in str(s.get("run") or "").splitlines() if not x.lstrip().startswith("#"))
                        optional = _optional(job) or _optional(s) or bool(re.search(r"\|\|\s*(?:true|:|exit 0|echo)\b", run))
                        out.append(Step(f, str(s.get("uses") or ""), run, options, events, optional))
        files = {f.rel: f for f in self.files}
        out += [Step(files[j.path], "", j.run, {"kept": _kept(j.options)}, j.events, j.optional, j.name, j.borrowed) for j in (self.gitlab.jobs if self.gitlab else [])]
        return out

    def ci_paths(self) -> set[str]:
        return {f.rel for f, _ in self.workflows} | set(self.gitlab.paths if self.gitlab else [])

    def ci_test_step(self, language: str) -> Step | None:
        """Étape qui lance les tests de ce langage à chaque demande de fusion."""
        return next((s for s in self.steps if "pull_request" in s.events and not s.optional and runs_tests(s.run, language)), None)

    # --- Images et charges ----------------------------------------------------------------------------------

    @cached_property
    def dockerfiles(self) -> list[SourceFile]:
        return [f for f in self.prod if is_dockerfile(f.name) and not is_dev_dockerfile(f.rel)]

    @cached_property
    def unseen_dockerfiles(self) -> list[str]:
        """Dockerfile rangés dans un dossier que l'audit écarte (``build/``, ``bin/``…)."""
        seen, out = {f.rel for f in self.files}, []
        for folder, dirs, names in os.walk(self.root):
            dirs[:] = [d for d in dirs if d not in (".git", "node_modules", ".venv", "venv")]
            for n in names:
                rel = (Path(folder) / n).relative_to(self.root).as_posix()
                if is_dockerfile(n) and not is_dev_dockerfile(rel) and rel not in seen:
                    out.append(rel)
        return out

    @cached_property
    def _manifests(self) -> tuple[list[Workload], list[str]]:
        found, unread = self._charts
        found, unread, rendered = [*found], [*unread], self._chart_folders
        for f in self.prod:
            if any(f.rel.startswith(f"{c}templates/") or f.rel.startswith(f"{c}charts/") for c in rendered):
                continue
            if f.suffix not in (".yml", ".yaml", ".tpl") or not re.search(r"^kind:\s*[\"']?(?:Deployment|StatefulSet|DaemonSet|List)\b", f.code, re.M):
                continue
            docs = None if "{{" in f.code else self.yaml_docs(f)
            if docs is None:
                unread.append(f.rel)
                continue
            items = [i for d in docs if isinstance(d, dict) for i in (d.get("items") if d.get("kind") == "List" else [d]) or [] if isinstance(i, dict)]
            for d in items:
                if d.get("kind") not in ("Deployment", "StatefulSet", "DaemonSet"):
                    continue
                name = str((d.get("metadata") or {}).get("name") or "?")
                pod = ((d.get("spec") or {}).get("template") or {}).get("spec") or {}
                line = next((i for i, x in enumerate(f.lines, 1) if re.match(rf"\s*name:\s*[\"']?{re.escape(name)}[\"']?\s*$", x)), 1)
                found.append(Workload(f, line, name, [c for c in pod.get("containers") or [] if isinstance(c, dict)]))
        return found, unread

    @cached_property
    def _chart_folders(self) -> list[str]:
        folders = {f.rel.rpartition("/")[0] or "." for f in self.prod if f.name == "Chart.yaml"}
        return ["" if c == "." else f"{c}/" for c in sorted(folders) if not is_subchart(c, folders)]

    @cached_property
    def _charts(self) -> tuple[list[Workload], list[str]]:
        """Charges des chartes Helm, rendues avec les valeurs de chaque environnement d'exploitation, sinon celles par défaut."""
        found, unread, files = [], [], {f.rel: f for f in self.files}
        for base in self._chart_folders:
            for r in chart_releases(self.root / base):
                if not r.judged:
                    continue
                for rel in r.rendered.unread:
                    kinds = re.findall(r"^\s*kind:\s*[\"']?(\S+)", f.code if (f := files.get(base + rel)) else "", re.M)
                    if not kinds or any(re.match(r"Deployment|StatefulSet|DaemonSet|List|\{\{", k) for k in kinds):
                        unread.append(base + rel)
                for rel, line, d in r.workloads():
                    if d["kind"] in ("Deployment", "StatefulSet", "DaemonSet") and (f := files.get(base + rel)):
                        pod = ((d.get("spec") or {}).get("template") or {}).get("spec") or {}
                        name = str((d.get("metadata") or {}).get("name") or "?")
                        found.append(Workload(f, line, name, [c for c in pod.get("containers") or [] if isinstance(c, dict)]))
        return found, list(dict.fromkeys(unread))

    @property
    def workloads(self) -> list[Workload]:
        return self._manifests[0]

    @property
    def unread_manifests(self) -> list[str]:
        return self._manifests[1]

    @cached_property
    def applications(self) -> list[SourceFile]:
        """Points d'entrée des applications à déployer : classe Spring Boot, programme ASP.NET, application Python."""
        web = {self.module(f.rel) for f in self.prod if f.suffix == ".csproj" and "Microsoft.NET.Sdk.Web" in f.text}
        return [f for f in self.prod if f.suffix in (".java", ".kt") and re.search(r"@SpringBootApplication\b", f.code)
                or f.name in ("Program.cs", "Startup.cs") and self.module(f.rel) in web and (f.name == "Program.cs")
                or f.suffix == ".py" and re.search(r"^\w+(?:\s*:\s*\w+)?\s*=\s*(?:FastAPI|Flask|Starlette)\s*\(|\breturn\s+(?:FastAPI|Flask)\s*\(|\bWSGI_APPLICATION\s*=", f.code, re.M)]


def _never(node: dict[str, Any]) -> bool:
    return str(node.get("if", "")).strip().lower() in ("false", "${{ false }}")


def _kept(job: dict[str, Any]) -> bool:
    """Artefact gardé sans limite : par défaut, GitLab efface les siens après quelques semaines."""
    kept = job.get("artifacts")
    return isinstance(kept, dict) and str(kept.get("expire_in", "")).strip().lower() == "never"


def _optional(node: dict[str, Any]) -> bool:
    condition = re.sub(r"[${}\s]", "", str(node.get("if", "")))
    return condition not in ("", "always()", "success()", "true", "!cancelled()") or node.get("continue-on-error", False) is not False


_TEST_RUN_RE = {
    "Java": re.compile(r"(?:\bmvnw?|mvnw(?:\.cmd)?)\b[^\n;&|]*\b(?:test|verify|install|package|deploy)\b|\bgradlew?\b[^\n;&|]*\b(?:test|check|build)\b"),
    "C#": re.compile(r"\bdotnet\s+test\b"),
    "Python": re.compile(r"\bpytest\b|\bpython3?\s+-m\s+unittest\b|\bmanage\.py\s+test\b|\btox\b"),
}
_SKIP_RE = re.compile(r"-DskipTests(?!=false)|-Dmaven\.test\.skip(?!=false)|-DskipITs|--filter\b|--ignore\b|--deselect\b|\s-k\s|-x\s+(?:test|check)\b|-P\s*skip", re.I)


def runs_tests(run: str, language: str) -> bool:
    joined = re.sub(r"\\\n\s*", " ", run)
    return any(_TEST_RUN_RE[language].search(line) and not _SKIP_RE.search(line) for line in joined.splitlines())


def listed(names: Sequence[str], limit: int = 3) -> str:
    unique = list(dict.fromkeys(names))
    return ", ".join(unique[:limit]) + (f" et {len(unique) - limit} autre(s)" if len(unique) > limit else "")


def sites_of(files: Iterator[SourceFile] | Sequence[SourceFile], pattern: str) -> list[Site]:
    rx = re.compile(pattern)
    return [s for f in files if (s := f.site(rx))]

