"""Accords du français dans les textes écrits par le code : « 1 route », « 3 routes », jamais « 3 route(s) »."""

from __future__ import annotations

import re

# Codes de la topologie, tels qu'un lecteur les lit.
ROLE_FR = {
    "app": "application", "application": "application", "backend": "application serveur", "frontend": "interface web", "service": "service",
    "microservice": "service", "module": "module", "component": "composant", "library": "bibliothèque", "test": "tests",
    "orchestrator": "orchestration (AppHost Aspire)",
}
TOPOLOGY_FR = {
    "monorepo": "un dépôt, plusieurs applications", "single_repo_local": "un dépôt, une application",
    "single_repo_remote": "un dépôt distant, une application", "plain_directory": "un dossier sans historique Git",
    "multi_microservices": "plusieurs dépôts ou services",
}
CI_FR = {"github_actions": "GitHub Actions", "gitlab_ci": "GitLab CI", "jenkins": "Jenkins", "azure_pipelines": "Azure Pipelines",
         "azure_devops": "Azure Pipelines"}
ECOSYSTEM_FR = {"dotnet": ".NET (dotnet)", "maven": "Maven", "gradle": "Gradle", "npm": "npm", "python": "Python (pyproject.toml)", "go": "Go",
                "docker": "Docker"}
JOB_FR = {"dotnet_hosted_service": "service de fond .NET", "quartz_job": "tâche Quartz", "java_executor": "tâche répétée Java", "spring_scheduled": "tâche planifiée Spring",
          "spring_async": "traitement asynchrone Spring", "spring_batch_job": "lot Spring Batch"}

_CODE_RE = re.compile(r"```.*?```|`[^`\n]*`", re.DOTALL)
_MARK_RE = re.compile(r"\((s|x|es|nt|aux|ux)\)")
_CLAUSE_RE = re.compile(r"[.;:!?|\n]|,(?!\d)")
_NUMBER_RE = re.compile(r"(?<![\w.,/-])\d+(?:[ \u202f]\d{3})*(?![\w%./-]|,\d)")
# « le ou les » : la forme sans nombre reste au pluriel.
_WORD_RE = re.compile(r"[\w'’àâçéèêëîïôûùüœÀÉÈ-]*\((?:s|x|es|nt|aux|ux)\)(?:/[\w'’-]*\((?:s|x|es|nt|aux|ux)\))*")


def count(n: int, singular: str, plural: str | None = None) -> str:
    """``count(3, "route HTTP", "routes HTTP")`` → « 3 routes HTTP ». Zéro et un sont au singulier."""
    return f"{n} {singular if n < 2 else plural or singular + 's'}"


def _agree(word: str, many: bool) -> str:
    def end(m: re.Match[str]) -> str:
        return m.group(1) if many else ""
    if many and "al(aux)" in word:
        word = word.replace("al(aux)", "aux")
    return _MARK_RE.sub(end, word)


def settle_plurals(text: str) -> str:
    """Accorde chaque « mot(s) » avec le nombre qui le précède dans la même proposition ; sans nombre, au pluriel.

    Le code (entre accents graves) n'est pas touché : `fact(s)` peut y être un appel.
    """
    if "(" not in text or not _MARK_RE.search(text):
        return text
    # Même longueur : les positions restent celles du texte d'origine.
    masked = _CODE_RE.sub(lambda m: re.sub(r"[^\n]", "\x00", m.group(0)), text)
    out, last = [], 0
    for m in _WORD_RE.finditer(masked):
        clause = _CLAUSE_RE.split(masked[: m.start()])[-1]
        numbers = _NUMBER_RE.findall(clause)
        many = not numbers or int(re.sub(r"\D", "", numbers[-1])) > 1
        out += [text[last: m.start()], _agree(text[m.start(): m.end()], many)]
        last = m.end()
    return "".join([*out, text[last:]])
