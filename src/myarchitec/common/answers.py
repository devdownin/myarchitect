"""Réponses humaines versionnées (``myarchitec.answers.yml``) : ce que le code ne dit pas, signé et daté.

Une réponse porte l'identifiant d'une question (``donnees.sensibles``), d'une exigence d'audit (``OPS-003``) ou d'une
règle automatique (``JAVA-001``). Sans auteur ni date, elle n'est pas reprise. Elle ne remplace jamais une preuve lue
dans le code : la contradiction est signalée.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
import re
from typing import Any

import yaml

from .redaction import contains_unredacted_secret

ANSWERS_FILENAME = "myarchitec.answers.yml"
DEFAULT_VALIDITY_DAYS = 365
MAX_BYTES = 1024 * 1024

# Sujets connus. Un même sujet posé par le DAA et par le DAT n'est qu'une question.
TOPICS: dict[str, str] = {
    "application.objet": "À quoi sert l'application, et pour qui ?",
    "application.criticite": "Criticité métier",
    "application.reglementation": "Obligations réglementaires",
    "application.licences": "Licences commerciales",
    "acces.authentification": "Authentification des utilisateurs",
    "acces.controle": "Contrôle d'accès aux points d'entrée",
    "acces.interservices": "Authentification entre services",
    "acces.identites-techniques": "Identités techniques",
    "acces.roles": "Rôles et permissions",
    "architecture.decisions": "Décisions d'architecture",
    "architecture.systemes-externes": "Systèmes appelés",
    "architecture.routes-montees": "Préfixe des routes montées à l'exécution",
    "donnees.sensibles": "Données personnelles et conservation",
    "donnees.chiffrement": "Chiffrement",
    "donnees.moteur": "Moteur de base en production",
    "donnees.ecarts-schema": "Écarts entre le code et les scripts",
    "donnees.liquibase": "Schéma produit par Liquibase",
    "donnees.migrations-python": "Schéma produit par Alembic ou Django",
    "exploitation.deploiement": "Cible et outil de déploiement",
    "exploitation.versions": "Version par environnement",
    "exploitation.environnements": "Différences entre environnements",
    "exploitation.interruption": "Interruption pendant une mise à jour",
    "exploitation.metriques": "Indicateurs suivis et collecte des métriques",
    "exploitation.objectifs": "Disponibilité et temps de réponse",
    "exploitation.reprise": "Reprise et perte de données (RTO, RPO)",
    "metier.regles": "Règles de gestion",
    "securite.secrets": "Stockage et rotation des secrets",
    "securite.reseau": "Zone réseau et exposition",
    "securite.dependances": "Analyse des dépendances",
    "securite.sbom": "SBOM et signature",
    "securite.journalisation": "Journalisation des accès",
}
# Exigences du référentiel qu'éclaire la même réponse.
TOPIC_REQUIREMENTS: dict[str, tuple[str, ...]] = {
    "acces.authentification": ("STD-020",),
    "acces.controle": ("STD-020",),
    "donnees.sensibles": ("STD-030", "STD-031"),
    "donnees.chiffrement": ("STD-030",),
    "exploitation.interruption": ("OPS-001",),
    "exploitation.objectifs": ("OPS-002",),
    "exploitation.reprise": ("OPS-003", "STD-033"),
    "securite.secrets": ("STD-019",),
    "securite.dependances": ("STD-021",),
    "securite.sbom": ("SC-001",),
    "securite.journalisation": ("STD-022",),
}
# Ce qu'une lecture du code peut éclairer, et les mots qui y mènent. Les autres sujets relèvent d'une décision, pas du dépôt.
READABLE_TOPICS: dict[str, str] = {
    "acces.authentification": r"SecurityFilterChain|oauth2|openid|\bjwt\b|AddAuthentication|@login_required|formLogin|httpBasic",
    "acces.controle": r"@PreAuthorize|@RolesAllowed|\[Authorize|authorizeHttpRequests|permitAll|SecurityFilterChain",
    "acces.interservices": r"\bmtls\b|client-credentials|ClientCredentials|Bearer|RestClient\.Builder|WebClient\.Builder|FeignClient|AddHttpClient",
    "acces.identites-techniques": r"serviceAccount|runAsUser|runAsNonRoot|^\s*USER\s+\w|automountServiceAccountToken",
    "acces.roles": r"hasRole|hasAuthority|@RolesAllowed|\bRole\w*\s*\{|ROLE_",
    "architecture.systemes-externes": r"API_?KEY|\bapi-key\b|smtp|openai",
    "donnees.sensibles": r"\b(?:email|telephone|phone|birth_?date|address|last_?name|iban|ssn)\b",
    "donnees.chiffrement": r"useSSL|sslmode|\btls\b|encrypt|keystore",
    "donnees.moteur": r"jdbc:|datasource|UseNpgsql|UseSqlServer|DATABASE_URL|mysql:|postgres:",
    "exploitation.deploiement": r"^kind:\s*(?:Deployment|StatefulSet)|helm (?:upgrade|install)|kubectl apply|docker compose up|^mode:",
    "exploitation.environnements": r"on-profile|spring\.profiles|ASPNETCORE_ENVIRONMENT|environment:\s*\w",
    "exploitation.interruption": r"RollingUpdate|maxUnavailable|PodDisruptionBudget|replicas:|\bstrategy:",
    "exploitation.metriques": r"prometheus|micrometer|opentelemetry|/metrics",
    "securite.secrets": r"secretKeyRef|kind:\s*Secret|KeyVault|vault|existingSecret|API_KEY",
    "securite.reseau": r"kind:\s*(?:Ingress|NetworkPolicy)|LoadBalancer|NodePort|ingressClassName|^\s*ports:",
    "securite.dependances": r"dependabot|renovate|trivy|osv-scanner|dependency-check|snyk|codeql",
    "securite.sbom": r"cyclonedx|\bsbom\b|syft|cosign|provenance:",
    "securite.journalisation": r"AuditEvent|AuthenticationSuccess|audit[_-]?log|access-?log|logging:",
}
REQUIREMENT_STATUSES = ("compliant", "partially_compliant", "non_compliant", "not_applicable", "waived")
RULE_STATUSES = ("validated", "contested", "waived")
_FIELDS = {"id", "question", "recipient", "answer", "author", "date", "evidence", "status", "expires", "override"}
_REQ_ID_RE = re.compile(r"^[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)+$")


@dataclass(frozen=True)
class Answer:
    id: str
    answer: str
    author: str
    date: date
    ref: str  # ``fichier:ligne``
    evidence: str = ""
    status: str = ""
    expires: date | None = None
    override: bool = False
    stale: bool = False

    @property
    def signature(self) -> str:
        return f"{self.author}, {self.date.isoformat()}"

    def as_dict(self) -> dict[str, Any]:
        return {"answer": self.answer, "author": self.author, "date": self.date.isoformat(), "evidence": self.evidence,
                "source": self.ref, "stale": self.stale}


@dataclass
class AnswerBook:
    """Réponses utilisables, et ce qui a empêché d'en reprendre d'autres."""

    answers: dict[str, Answer] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)
    sources: list[str] = field(default_factory=list)

    def get(self, key: str) -> Answer | None:
        return self.answers.get(key)

    def split(self, questions: Iterable[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Questions encore ouvertes, puis questions répondues avec leur réponse."""
        still, done = [], []
        for q in questions:
            a = self.answers.get(str(q["topic"]))
            if a is None:
                still.append(q)
            else:
                done.append({**q, **a.as_dict()})
        return still, done


def _text(value: Any) -> str:
    return re.sub(r"\s*\n\s*", " ", str(value if value is not None else "")).strip()


def _day(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value or "").strip()[:10])
    except ValueError:
        return None


def parse_answers(text: str, name: str = ANSWERS_FILENAME, *, validity_days: int = DEFAULT_VALIDITY_DAYS,
                  today: date | None = None) -> AnswerBook:
    """Lit un fichier de réponses. Une entrée incomplète est écartée et signalée, jamais devinée."""
    book = AnswerBook(sources=[name])
    now = today or date.today()
    if len(text.encode("utf-8")) > MAX_BYTES:
        book.problems.append(f"`{name}` dépasse 1 Mo : il n'a pas été lu.")
        return book
    try:
        root = yaml.compose(text, Loader=yaml.SafeLoader)
        data = yaml.safe_load(text)
    except (yaml.YAMLError, RecursionError, ValueError) as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f", ligne {mark.line + 1}" if mark else ""
        book.problems.append(f"`{name}` n'est pas un YAML valide{where} : aucune réponse n'en est reprise.")
        return book
    if data is None:
        return book
    rows = data.get("answers") if isinstance(data, dict) else None
    if not isinstance(rows, list) or not isinstance(root, yaml.MappingNode):
        if not (isinstance(data, dict) and "answers" in data and rows is None):
            book.problems.append(f"`{name}` doit contenir une liste `answers`.")
        return book
    nodes = next(v.value for k, v in root.value if k.value == "answers")
    for row, node in zip(rows, nodes, strict=True):
        ref = f"{name}:{node.start_mark.line + 1}"
        if not isinstance(row, dict) or not _text(row.get("id")):
            book.problems.append(f"`{ref}` : entrée sans `id`, ignorée.")
            continue
        key, answer = _text(row["id"]), _text(row.get("answer"))
        status = _text(row.get("status"))
        if not answer and not status:
            continue  # question en attente
        if unknown := sorted(set(map(str, row)) - _FIELDS):
            book.problems.append(f"`{ref}` : champ inconnu {', '.join(f'`{u}`' for u in unknown)}, ignoré.")
        is_req = bool(_REQ_ID_RE.match(key))
        author, day = _text(row.get("author")), _day(row.get("date"))
        reason = ""
        if key not in TOPICS and not is_req:
            reason = f"`{key}` ne correspond à aucune question ni exigence"
        elif not answer:
            reason = f"`{key}` a un statut mais pas de `answer` qui le justifie"
        elif not author or day is None:
            reason = f"`{key}` doit porter un `author` et une `date` (AAAA-MM-JJ)"
        elif day > now:
            reason = f"`{key}` est datée du futur ({day.isoformat()})"
        elif status and (not is_req or status not in {*REQUIREMENT_STATUSES, *RULE_STATUSES}):
            reason = f"statut `{status}` inconnu pour `{key}`" if is_req else f"`{key}` est une question : elle n'a pas de `status`"
        elif row.get("expires") not in (None, "") and _day(row.get("expires")) is None:
            reason = f"date `expires` illisible pour `{key}`"
        elif found := contains_unredacted_secret(" ".join((answer, _text(row.get("evidence")), author))):
            reason = f"`{key}` contient un secret ({', '.join(found)})"
        elif key in book.answers:
            reason = f"`{key}` est répondue deux fois ; la première est gardée"
        if reason or day is None:
            book.problems.append(f"`{ref}` : {reason}. Réponse non reprise.")
            continue
        book.answers[key] = Answer(
            id=key, answer=answer, author=author, date=day, ref=ref, evidence=_text(row.get("evidence")), status=status,
            expires=_day(row.get("expires")), override=row.get("override") is True, stale=(now - day).days > validity_days)
    return book


def merge_books(books: Sequence[AnswerBook]) -> AnswerBook:
    """Le premier fichier l'emporte ; une réponse différente ailleurs est signalée."""
    out = AnswerBook()
    for book in books:
        out.problems += book.problems
        out.sources += book.sources
        for key, a in book.answers.items():
            kept = out.answers.setdefault(key, a)
            if (kept.answer, kept.status) != (a.answer, a.status):
                out.problems.append(f"`{key}` a deux réponses différentes : `{kept.ref}` est gardée, `{a.ref}` est ignorée.")
    return out


_HEADER = """# Réponses aux questions que le code laisse ouvertes. Relu à chaque analyse.
#
# 1. Complétez `answer`, `author` et `date` (AAAA-MM-JJ). Sans auteur ni date, la réponse n'est pas reprise.
# 2. Placez ce fichier à la racine du dépôt analysé pour le versionner.
#
# Pour une exigence d'audit (OPS-003…), ajoutez `status` :
#   compliant | partially_compliant | non_compliant | not_applicable | waived (avec `expires`)
# Un constat lu dans le code n'est remplacé que si vous ajoutez `override: true`.
# Pour une règle automatique (JAVA-001…) : validated | contested | waived
version: 1
answers:
"""


def _entry(q: dict[str, Any]) -> str:
    lines = [f"  - id: {q['topic']}", f"    question: {_quoted(str(q['question']))}", f"    recipient: {_quoted(str(q['recipient']))}",
             # En commentaire : une proposition n'est une réponse que recopiée, relue et signée par une personne.
             *([f"    # Proposition d'un LLM, à vérifier : {_text(q['suggestion'])}"] if q.get("suggestion") else []), '    answer: ""']
    if _REQ_ID_RE.match(str(q["topic"])):
        lines.append('    status: ""')
    return "\n".join([*lines, '    author: ""', '    date: ""', '    evidence: ""']) + "\n"


def _quoted(value: str) -> str:
    return str(yaml.safe_dump(value, allow_unicode=True, width=10**6, default_style='"')).strip()


def set_answer(text: str, question: dict[str, Any], values: dict[str, Any], *, today: date | None = None) -> str:
    """Le texte du fichier avec cette réponse saisie ou remplacée ; le reste, commentaires compris, ne bouge pas.

    ``values`` porte ``answer``, ``author``, ``date``, ``evidence``, ``status``, ``expires`` et ``override`` ; un champ vide
    efface la valeur. Une réponse que l'analyse ne reprendrait pas est refusée avec sa raison (``ValueError``).
    """
    key = str(question["topic"])
    fields: dict[str, Any] = {k: _text(values.get(k)) for k in ("answer", "author", "date", "evidence", "status", "expires")}
    fields["override"] = values.get("override") is True
    erase = not fields["answer"] and not fields["status"]
    if erase:
        fields = dict.fromkeys(fields, "") | {"override": False}
    if fields["status"] == "waived" and not fields["expires"]:
        raise ValueError("Une dérogation doit porter une date de fin.")
    base = text if text.strip() else _HEADER
    if re.search(r"^answers: *\[ *\] *$", base, re.M):
        base = re.sub(r"^answers: *\[ *\] *$", "answers:", base, count=1, flags=re.M)

    def entries(content: str) -> tuple[list[Any], list[Any]]:
        try:
            root, data = yaml.compose(content, Loader=yaml.SafeLoader), yaml.safe_load(content)
        except (yaml.YAMLError, RecursionError, ValueError) as exc:
            raise ValueError("Le fichier de réponses n'est pas un YAML valide : corrigez-le d'abord.") from exc
        if not isinstance(root, yaml.MappingNode) or not isinstance(data, dict) or "answers" not in data:
            raise ValueError("Le fichier de réponses doit contenir une liste `answers`.")
        rows = data["answers"] or []
        if not isinstance(rows, list):
            raise ValueError("Le fichier de réponses doit contenir une liste `answers`.")
        return rows, next(v.value for k, v in root.value if k.value == "answers") if rows else []

    rows, nodes = entries(base)
    at = next((i for i, r in enumerate(rows) if isinstance(r, dict) and _text(r.get("id")) == key), None)
    if at is None:
        base += ("" if base.endswith("\n") else "\n") + _entry(question)
        rows, nodes = [*rows, None], entries(base)[1]
        at = len(rows) - 1
    if len(nodes) != len(rows) or not isinstance(nodes[at], yaml.MappingNode) or nodes[at].flow_style:
        raise ValueError(f"La mise en forme du fichier ne permet pas d'y inscrire `{key}` sans risque : complétez-le à la main.")
    node = nodes[at]
    present = {k.value: v for k, v in node.value}
    edits: list[tuple[int, int, str]] = []
    missing = []
    for name, value in fields.items():
        # ``override`` et ``expires`` ne sont écrits que s'ils servent.
        new = ("true" if value else "false") if name == "override" else _quoted(str(value))
        if name in present:
            v = present[name]
            old = base[v.start_mark.index:v.end_mark.index]
            edits.append((v.start_mark.index, v.end_mark.index, (" " if not old and base[v.start_mark.index - 1] == ":" else "") + new + ("\n" if old.endswith("\n") else "")))
        elif value:
            missing.append(f"{name}: {new}")
    if missing:
        first = node.value[min(1, len(node.value) - 1)][0].start_mark  # après ``id``, s'il n'est pas seul
        line = base.rfind("\n", 0, first.index) + 1
        lead = base[line:first.index]  # « - » compris : on insère avant la première clé, à son retrait
        pad = "\n" + " " * len(lead)
        edits.append((first.index, first.index, pad.join(missing) + pad))
    for start, end, new in sorted(edits, reverse=True):
        base = base[:start] + new + base[end:]

    after, _nodes = entries(base)
    want = {k: v for k, v in fields.items() if v}
    got = {k: (v if k == "override" else _text(v)) for k, v in after[at].items() if k in fields and v} if len(after) == len(rows) and isinstance(after[at], dict) else None
    if got != want or [r for i, r in enumerate(after) if i != at] != [r for i, r in enumerate(rows) if i != at]:
        raise ValueError(f"La mise en forme du fichier ne permet pas d'y inscrire `{key}` sans risque : complétez-le à la main.")
    if not erase:
        book = parse_answers(base, today=today)
        if key not in book.answers or book.answers[key].answer != fields["answer"]:
            ref = f"`{ANSWERS_FILENAME}:{_nodes[at].start_mark.line + 1}` : "
            reason = next((p.removeprefix(ref) for p in book.problems if p.startswith(ref)), f"`{key}` ne peut pas être reprise.")
            raise ValueError(reason[0].upper() + reason[1:].replace(" Réponse non reprise.", ""))
    return base


def write_answers_template(path: Path, questions: Sequence[dict[str, Any]]) -> int:
    """Crée ``path`` ou y ajoute les questions absentes. Ce qui est déjà écrit n'est jamais modifié."""
    old = path.read_text(encoding="utf-8") if path.is_file() else ""
    present: set[str] = set()
    if old.strip():
        try:
            data = yaml.safe_load(old)
        except yaml.YAMLError:
            return 0
        rows = data.get("answers") if isinstance(data, dict) else None
        if rows is not None and not isinstance(rows, list):
            return 0
        present = {str(r.get("id")) for r in rows or [] if isinstance(r, dict)}
        if not isinstance(data, dict) or "answers" not in data:
            return 0
    new = [q for q in questions if q["topic"] not in present]
    if not new and old:
        return 0
    base = old if old.strip() else _HEADER
    text = base + ("" if base.endswith("\n") else "\n") + "".join(_entry(q) for q in new)
    if not new:
        text = _HEADER.replace("answers:\n", "answers: []\n")
    # Une mise en page inattendue (liste non finale, autre retrait) ferait changer de sens : on n'écrit pas.
    try:
        parsed = yaml.safe_load(text)
    except yaml.YAMLError:
        return 0
    before = (yaml.safe_load(old) or {}).get("answers") or [] if old.strip() else []
    after = parsed.get("answers") if isinstance(parsed, dict) else None
    if not isinstance(after, list) or after[: len(before)] != before or len(after) != len(before) + len(new):
        return 0
    path.write_text(text, encoding="utf-8")
    return len(new)
