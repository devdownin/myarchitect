"""Données d'exploitation tenues par une personne (``myarchitec.dex.yml``) : ce que le dépôt ne peut pas dire.

Le fichier est versionné avec le code et relu à chaque génération. Une valeur vide compte comme absente. Une clé
inconnue ou un secret arrête la génération : une faute de frappe ne doit pas faire disparaître une procédure.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime
from pathlib import Path
import re
from typing import Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, ValidationError
import yaml

from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.redaction import contains_unredacted_secret

from .standard import ALERTS, INCIDENTS, NEVER_WAIVED, PROCEDURES, RACI_ROLES

DEX_FILENAME = "myarchitec.dex.yml"
MAX_BYTES = 2 * 1024 * 1024
_PHONE_RE = re.compile(r"(?<![\w.])(?:\+33\s?|0033\s?|0)[67](?:[\s.-]?\d{2}){4}(?!\d)")
# « renouveler le secret : voir le coffre » est une phrase (deux-points précédé d'une espace), pas une affectation.
_PROSE_RE = re.compile(r"\b(?:secret|token|mot de passe) : (?=[a-zàâéèêîôûç]+(?:\s|$))", re.I)
_KUBECONFIG_RE = re.compile(r"\b(?:client-key-data|client-certificate-data|certificate-authority-data)\s*:")


def _text(value: Any) -> Any:
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, (str, int, float)) and not isinstance(value, bool):
        return re.sub(r"\s+", " ", str(value)).strip()
    return value


Day = date  # un champ nommé ``date`` masque le type dans sa classe
Text = Annotated[str, BeforeValidator(_text)]
Command = Annotated[str, BeforeValidator(lambda v: str(v).strip() if isinstance(v, (str, int)) and not isinstance(v, bool) else v)]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Revision(_Model):
    version: Text
    date: Day
    author: Text | None = None
    change: Text | None = None
    approver: Text | None = None


class Approval(_Model):
    domain: Literal["applicatif", "exploitation", "infrastructure", "securite", "metier"]
    validator: Text | None = None
    status: Literal["a_valider", "valide", "refuse"] = "a_valider"
    date: Day | None = None


class DocumentInfo(_Model):
    version: Text | None = None
    status: Literal["brouillon", "en_revue", "valide"] = "brouillon"
    reviewed_on: Day | None = None
    history: list[Revision] = Field(default_factory=list)
    approvals: list[Approval] = Field(default_factory=list)


class Identity(_Model):
    name: Text | None = None
    cmdb_id: Text | None = None
    description: Text | None = None
    domain: Text | None = None
    business_owner: Text | None = None
    application_owner: Text | None = None
    technical_owner: Text | None = None
    dev_team: Text | None = None
    ops_team: Text | None = None
    platform_team: Text | None = None
    security_team: Text | None = None
    vendor: Text | None = None
    criticality: Text | None = None
    data_classification: Text | None = None
    service_window: Text | None = None
    sla: Text | None = None
    maintenance_window: Text | None = None
    go_live: Text | None = None
    url: Text | None = None
    outage_impact: Text | None = None
    degraded_modes: Text | None = None


class Profile(_Model):
    """Ce que la détection ne tranche pas. Une valeur donnée ici remplace la détection."""

    runtimes: list[Literal["java", "dotnet"]] | None = None
    hosting: list[Literal["vm-linux", "vm-windows", "kubernetes-onprem", "kubernetes-cloud"]] | None = None
    async_flows: bool | None = None
    iis: bool | None = None
    production: Text = "prod"


class Contact(_Model):
    role: Text
    team: Text | None = None
    availability: Text | None = None
    channel: Text | None = None


class Component(_Model):
    name: Text
    type: Text | None = None
    version: Text | None = None
    runtime: Text | None = None
    environment: Text | None = None
    hosting: Text | None = None
    location: Text | None = None
    service: Text | None = None
    owner: Text | None = None
    ports: list[Text] = Field(default_factory=list)
    health: Text | None = None


class Environment(_Model):
    name: Text
    hosting: Text | None = None
    site: Text | None = None
    version: Text | None = None
    url: Text | None = None
    criticality: Text | None = None


class Machine(_Model):
    name: Text
    environment: Text | None = None
    address: Text | None = None
    hypervisor: Text | None = None
    site: Text | None = None
    os: Text | None = None
    resources: Text | None = None
    storage: Text | None = None
    service_account: Text | None = None
    services: list[Text] = Field(default_factory=list)
    supervision: Text | None = None
    backup: Text | None = None
    owner: Text | None = None


class Cluster(_Model):
    name: Text
    environment: Text | None = None
    distribution: Text | None = None
    version: Text | None = None
    site: Text | None = None
    namespace: Text | None = None
    registry: Text | None = None
    cni: Text | None = None
    ingress: Text | None = None
    storage_class: Text | None = None
    secrets: Text | None = None
    observability: Text | None = None
    owner: Text | None = None


class Account(_Model):
    name: Text
    usage: Text | None = None
    target: Text | None = None
    rights: Text | None = None
    authentication: Text | None = None
    owner: Text | None = None


class Artifact(_Model):
    name: Text
    version: Text | None = None
    format: Text | None = None
    repository: Text | None = None
    digest: Text | None = None
    pipeline: Text | None = None
    commit: Text | None = None


class Deployment(_Model):
    strategy: Text | None = None
    impact: Text | None = None
    duration: Text | None = None
    success_criteria: Text | None = None
    rollback_criteria: Text | None = None
    rollback_decider: Text | None = None
    data_migrations: Text | None = None


class Flow(_Model):
    source: Text
    destination: Text
    protocol: Text | None = None
    port: Text | None = None
    direction: Text | None = None
    usage: Text | None = None
    criticality: Text | None = None
    firewall_ref: Text | None = None
    resilience: Text | None = None


class Parameter(_Model):
    name: Text
    description: Text | None = None
    required: bool | None = None
    value: Text | None = None
    sensitive: bool | None = None
    restart: bool | None = None


class SecretRef(_Model):
    """Référence d'un secret dans un coffre ; jamais sa valeur."""

    name: Text
    vault_ref: Text | None = None
    owner: Text | None = None
    consumers: Text | None = None
    rotation: Text | None = None


class Certificate(_Model):
    name: Text
    usage: Text | None = None
    location: Text | None = None
    issuer: Text | None = None
    expires: Day | None = None
    alert: Text | None = None
    owner: Text | None = None
    renewal: Text | None = None


class Dashboard(_Model):
    name: Text
    url: Text | None = None


class Logs(_Model):
    location: Text | None = None
    search: Text | None = None
    retention: Text | None = None
    format: Text | None = None


class AlertRule(_Model):
    id: Annotated[Text, Field(pattern=r"^MON-\d{3}$")]
    metric: Text | None = None
    warning: Text | None = None
    critical: Text | None = None
    duration: Text | None = None
    recipient: Text | None = None
    procedure: Text | None = None


class Monitoring(_Model):
    dashboards: list[Dashboard] = Field(default_factory=list)
    logs: Logs = Field(default_factory=Logs)
    traces: Text | None = None
    alerts: list[AlertRule] = Field(default_factory=list)


class BackupPolicy(_Model):
    element: Text
    scope: Text | None = None
    frequency: Text | None = None
    retention: Text | None = None
    location: Text | None = None
    owner: Text | None = None


class RecoveryTest(_Model):
    kind: Literal["restauration", "pra"] = "restauration"
    date: Day
    scope: Text | None = None
    result: Literal["reussi", "partiel", "echec"]
    duration: Text | None = None
    gaps: Text | None = None


class Continuity(_Model):
    rto: Text | None = None
    rpo: Text | None = None
    mtpd: Text | None = None
    backups: list[BackupPolicy] = Field(default_factory=list)
    tests: list[RecoveryTest] = Field(default_factory=list)


class IncidentSheet(_Model):
    id: Annotated[Text, Field(pattern=r"^INC-\d{3}$")]
    scenario: Literal["indisponibilite", "erreurs-latence", "saturation", "fuite-memoire", "oomkilled", "base", "messagerie", "certificat",
                      "authentification-dns", "stockage", "batch", "regression", "dependance-externe"] | None = None
    title: Text | None = None
    severity: Text | None = None
    impact: Text | None = None
    detection: Text | None = None
    prerequisites: Text | None = None
    diagnosis: list[Text] = Field(default_factory=list)
    causes: list[Text] = Field(default_factory=list)
    remediation: list[Text] = Field(default_factory=list)
    check: Text | None = None
    escalation: Text | None = None
    rollback: Text | None = None

    @property
    def documented(self) -> bool:
        return bool(self.diagnosis and self.remediation and self.escalation)


class Batch(_Model):
    name: Text
    type: Text | None = None
    schedule: Text | None = None
    duration: Text | None = None
    volume: Text | None = None
    dependencies: Text | None = None
    owner: Text | None = None
    replay: Text | None = None


class RaciRow(_Model):
    activity: Text
    roles: dict[str, Annotated[Text, Field(pattern=r"^[RACI](?:/[RACI])*$")]] = Field(default_factory=dict)

    @property
    def accountable(self) -> int:
        return sum("A" in letters.split("/") for letters in self.roles.values())


class Step(_Model):
    action: Text | None = None
    command: Command | None = None
    expected: Text | None = None


class ProcedureSheet(_Model):
    id: Annotated[Text, Field(pattern=r"^OPS-\d{3}$")]
    title: Text | None = None
    version: Text | None = None
    environment: Text | None = None
    role: Text | None = None
    objective: Text | None = None
    preconditions: list[Text] = Field(default_factory=list)
    risks: list[Text] = Field(default_factory=list)
    steps: list[Step] = Field(default_factory=list)
    success: Text | None = None
    on_failure: Text | None = None
    reference: Text | None = None
    tested_on: Day | None = None

    @property
    def gaps(self) -> list[str]:
        """Ce qui manque pour que la procédure soit exécutable par quelqu'un d'autre que son auteur."""
        if self.reference:
            return [] if self.role else ["rôle autorisé"]
        return [label for label, ok in (("rôle autorisé", self.role), ("étapes", any(s.action or s.command for s in self.steps)),
                                        ("contrôle de réussite", self.success), ("conduite en cas d'échec", self.on_failure)) if not ok]


class Waiver(_Model):
    id: Text
    reason: Text
    approved_by: Text
    date: Day


class DexInput(_Model):
    """Contenu de ``myarchitec.dex.yml``. La note et le verdict n'y figurent pas : ils sont calculés."""

    version: Literal[1] = 1
    document: DocumentInfo = Field(default_factory=DocumentInfo)
    identity: Identity = Field(default_factory=Identity)
    profile: Profile = Field(default_factory=Profile)
    contacts: list[Contact] = Field(default_factory=list)
    components: list[Component] = Field(default_factory=list)
    environments: list[Environment] = Field(default_factory=list)
    machines: list[Machine] = Field(default_factory=list)
    clusters: list[Cluster] = Field(default_factory=list)
    accounts: list[Account] = Field(default_factory=list)
    artifacts: list[Artifact] = Field(default_factory=list)
    deployment: Deployment = Field(default_factory=Deployment)
    flows: list[Flow] = Field(default_factory=list)
    parameters: list[Parameter] = Field(default_factory=list)
    secrets: list[SecretRef] = Field(default_factory=list)
    certificates: list[Certificate] = Field(default_factory=list)
    monitoring: Monitoring = Field(default_factory=Monitoring)
    continuity: Continuity = Field(default_factory=Continuity)
    incidents: list[IncidentSheet] = Field(default_factory=list)
    batches: list[Batch] = Field(default_factory=list)
    raci: list[RaciRow] = Field(default_factory=list)
    procedures: list[ProcedureSheet] = Field(default_factory=list)
    not_applicable: list[Waiver] = Field(default_factory=list)


def _prune(value: Any) -> Any:
    """Retire les valeurs vides : un champ du modèle laissé à ``""`` n'est pas une réponse."""
    if isinstance(value, dict):
        out = {k: _prune(v) for k, v in value.items()}
        return {k: v for k, v in out.items() if v not in (None, "", [], {})}
    if isinstance(value, list):
        return [v for v in map(_prune, value) if v not in (None, "", [], {})]
    return value.strip() if isinstance(value, str) else value


def _drop_stubs(data: dict[str, Any]) -> dict[str, Any]:
    """Une ligne du modèle dont seul l'identifiant est rempli n'a pas été renseignée."""
    for key, ids in (("contacts", {"role"}), ("environments", {"name"}), ("procedures", {"id", "title"}), ("incidents", {"id", "scenario"})):
        if isinstance(data.get(key), list):
            data[key] = [r for r in data[key] if not (isinstance(r, dict) and set(r) <= ids)]
    mon = data.get("monitoring")
    if isinstance(mon, dict) and isinstance(mon.get("alerts"), list):
        mon["alerts"] = [r for r in mon["alerts"] if not (isinstance(r, dict) and set(r) <= {"id", "metric"})]
    doc = data.get("document")
    if isinstance(doc, dict) and isinstance(doc.get("approvals"), list):
        doc["approvals"] = [r for r in doc["approvals"] if not (isinstance(r, dict) and set(r) <= {"domain"})]
    return data


def parse_dex_input(text: str, name: str = DEX_FILENAME, *, today: date | None = None) -> tuple[DexInput, list[str]]:
    """Lit et contrôle le fichier ; rend les données et les remarques non bloquantes."""

    def fail(message: str, code: ErrorCode = ErrorCode.INVALID_INPUT) -> AuditError:
        return AuditError(code, f"`{name}` : {message}")

    if len(text.encode("utf-8")) > MAX_BYTES:
        raise fail("le fichier dépasse 2 Mo.")
    for n, line in enumerate(text.splitlines(), 1):
        found = contains_unredacted_secret(_PROSE_RE.sub("", line)) or (["kubeconfig"] if _KUBECONFIG_RE.search(line) else [])
        if found:  # la valeur n'est jamais répétée dans le message
            raise fail(f"un secret semble écrit ligne {n} ({', '.join(found)}). Remplacez-le par sa référence dans le coffre.",
                       ErrorCode.SECRET_EXPOSURE_BLOCKED)
    notes: list[str] = []
    if _PHONE_RE.search(text):
        text = _PHONE_RE.sub("numéro retiré, voir l’annuaire d’astreinte", text)
        notes.append("Un numéro de mobile a été retiré : le standard (§3.2) demande de citer l'outil d'astreinte.")
    try:
        data = yaml.safe_load(text)
    except (yaml.YAMLError, RecursionError, ValueError) as exc:
        mark = getattr(exc, "problem_mark", None)
        raise fail("YAML invalide" + (f" ligne {mark.line + 1}." if mark else ".")) from exc
    if data is None:
        return DexInput(), notes
    if not isinstance(data, dict):
        raise fail("une liste de clés est attendue.")
    try:
        out = DexInput.model_validate(_drop_stubs(_prune(data)))
    except ValidationError as exc:
        # ``msg`` seul : la valeur saisie n'est pas répétée.
        rows = [f"`{'.'.join(str(p) for p in e['loc'])}` ({'clé inconnue' if e['type'] == 'extra_forbidden' else e['msg']})" for e in exc.errors()]
        raise fail("; ".join(rows[:8]) + ("…" if len(rows) > 8 else "") + ".") from None

    now = today or date.today()
    for label, ids in (("procedures", [p.id for p in out.procedures]), ("incidents", [i.id for i in out.incidents]),
                       ("monitoring.alerts", [a.id for a in out.monitoring.alerts]), ("not_applicable", [w.id for w in out.not_applicable])):
        if twice := sorted({i for i in ids if ids.count(i) > 1}):
            raise fail(f"`{label}` contient deux fois {', '.join(twice)}.")
    known = {p.id for p in PROCEDURES} | {a.id for a in ALERTS} | {i.key for i in INCIDENTS}
    for w in out.not_applicable:
        if w.id not in known:
            raise fail(f"`not_applicable` : `{w.id}` n'est ni une procédure, ni une alerte, ni un scénario d'incident du standard.")
        if w.id in NEVER_WAIVED:
            raise fail(f"`{w.id}` s'applique à toute application et ne peut pas être déclarée sans objet.")
    past = [*(w.date for w in out.not_applicable), *(t.date for t in out.continuity.tests), *(p.tested_on for p in out.procedures),
            *(a.date for a in out.document.approvals), out.document.reviewed_on, *(r.date for r in out.document.history)]
    if late := [d for d in past if d and d > now]:
        raise fail(f"date dans le futur ({late[0].isoformat()}) pour un fait passé.")
    for row in out.raci:
        if bad := sorted(set(row.roles) - set(RACI_ROLES)):
            raise fail(f"`raci` : rôle inconnu {', '.join(bad)}. Attendu : {', '.join(RACI_ROLES)}.")
    return out, notes


_HEAD = """# Données d'exploitation que le dépôt ne contient pas. Relu à chaque génération du DEX.
#
# - Placez ce fichier à la racine du dépôt pour le versionner et le faire relire.
# - Une valeur vide compte comme absente ; ajoutez les rubriques utiles, le schéma est dans schemas/dex-input.schema.json.
# - N'écrivez aucun secret : citez sa référence dans le coffre. Pas de numéro personnel : citez l'outil d'astreinte.
# - La note et le verdict sont calculés, ils ne se saisissent pas.
version: 1

document:
  version:
  status: brouillon            # brouillon | en_revue | valide
  reviewed_on: ""              # AAAA-MM-JJ
  approvals:                   # status : a_valider | valide | refuse
"""
_BODY = """
identity:
  cmdb_id: ""
  description: ""
  criticality: ""
  business_owner: ""
  application_owner: ""
  technical_owner: ""
  ops_team: ""
  platform_team: ""
  security_team: ""
  data_classification: ""
  service_window: ""
  sla: ""
  url: ""
  outage_impact: ""

# Décommentez ce que la détection n'a pas trouvé ou a mal lu.
# profile:
#   runtimes: [java]                     # java, dotnet
#   hosting: [kubernetes-onprem]         # vm-linux, vm-windows, kubernetes-onprem, kubernetes-cloud
#   async_flows: true
#   iis: false
#   production: prod                     # nom de l'environnement de production dans les manifestes

contacts:
"""
_TAIL = """
environments:
  - name: prod
    hosting: ""
    site: ""
    version: ""
    url: ""

deployment:
  strategy: ""                 # rolling update, blue/green, canary, arrêt puis démarrage
  success_criteria: ""
  rollback_criteria: ""
  rollback_decider: ""

continuity:
  rto: ""
  rpo: ""
  mtpd: ""
  backups: []                  # - {element: Base, scope: , frequency: , retention: , location: , owner: }
  tests: []                    # - {kind: restauration, date: AAAA-MM-JJ, scope: , result: reussi, duration: , gaps: }

# Une procédure, une alerte ou un scénario sans objet se justifie :
#   - {id: OPS-010, reason: "Aucune base de données", approved_by: "…", date: AAAA-MM-JJ}
not_applicable: []

monitoring:
  dashboards: []               # - {name: , url: }
  logs: {location: "", search: "", retention: ""}
  alerts:
"""


def template(procedures: Sequence[str], alerts: Sequence[str], incidents: Sequence[str]) -> str:
    """Fichier à compléter, limité à ce qui s'applique à l'application analysée."""
    titles = {p.id: p.title for p in PROCEDURES}
    metrics = {a.id: a.metric for a in ALERTS}
    names = {i.key: i.title for i in INCIDENTS}
    out = [_HEAD]
    out += [f'    - {{domain: {d}, validator: "", date: ""}}\n' for d in ("applicatif", "exploitation", "infrastructure", "securite")]
    out.append(_BODY)
    out += [f'  - {{role: "{r}", team: "", availability: "", channel: ""}}\n' for r in ("Support N1", "Support N2", "Support N3")]
    out.append(_TAIL)
    out += [f'    - {{id: {a}, warning: "", critical: "", duration: "", recipient: "", procedure: ""}}  # {metrics[a]}\n' for a in alerts]
    out.append("\n# Une fiche compte quand elle a un diagnostic, une remédiation et une escalade.\nincidents:\n")
    for n, key in enumerate(incidents, 1):
        out.append(f"  - id: INC-{n:03d}                # {names[key]}\n    scenario: {key}\n    diagnosis: []\n    remediation: []\n    escalation: \"\"\n")
    out.append("\n# Une procédure compte quand elle a un rôle, des étapes, un contrôle de réussite et une conduite en cas d'échec,\n"
               "# ou un rôle et une `reference` vers un mode opératoire existant. `steps` : - {action: , command: , expected: }\nprocedures:\n")
    for p in procedures:
        out.append(f"  - id: {p}                # {titles[p]}\n    role: \"\"\n    steps: []\n    success: \"\"\n    on_failure: \"\"\n"
                   "    reference: \"\"\n    tested_on: \"\"\n")
    return "".join(out)


def load_dex_input(root: Path | None, output_dir: Path, explicit: str | Path | None = None) -> tuple[DexInput, str | None, list[str]]:
    """Premier fichier trouvé : ``explicit``, la racine du dépôt, puis le dossier de sortie."""
    if explicit is not None:
        path = Path(explicit).expanduser()
        if not path.is_file():
            raise AuditError(ErrorCode.INVALID_INPUT, f"Fichier de données du DEX introuvable : `{path}`.")
        candidates = [(path, path.name)]
    else:
        candidates = [(output_dir / DEX_FILENAME, f"{output_dir.name}/{DEX_FILENAME}")]
        if root is not None and (root / DEX_FILENAME).resolve().is_relative_to(root.resolve()):
            candidates.insert(0, (root / DEX_FILENAME, DEX_FILENAME))
    for path, name in candidates:
        if path.is_file():
            data, notes = parse_dex_input(path.read_text(encoding="utf-8-sig", errors="replace"), name)
            return data, name, notes
    return DexInput(), None, []
