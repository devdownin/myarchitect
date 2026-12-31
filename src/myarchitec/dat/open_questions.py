"""Questions que le dépôt laisse ouvertes, chacune adressée à la personne qui peut répondre."""

from __future__ import annotations

from myarchitec.common.answers import AnswerBook
from myarchitec.repo_mcp.frontend import COMMERCIAL
from myarchitec.repo_mcp.support_table import support_name

from .code_reading import proof
from .runtime_topology import DEV_PLATFORMS
from .models import (
    AnsweredQuestion,
    ArchitectureKnowledgeModel,
    ConfidenceLevel,
    FactQualification,
    OpenQuestion,
    Provenance,
    QualifiedFact,
    QualityDexItem,
)

# Axe de sécurité non établi -> (sujet, question, destinataire).
_SECURITY = {
    "Authentification & autorisation": ("acces.authentification", "Comment les utilisateurs s'authentifient-ils, et qui gère leurs droits ?", "Sécurité"),
    "Authentification interservices": ("acces.interservices", "Comment les services s'authentifient-ils entre eux (mTLS, jeton, clé) ?", "Sécurité"),
    "Identités techniques & comptes de service": ("acces.identites-techniques", "Sous quelles identités techniques l'application tourne-t-elle, avec quels droits ?",
                                                  "Exploitation"),
    "Gestion, stockage & rotation des secrets": ("securite.secrets", "Où sont stockés les secrets, et à quel rythme sont-ils renouvelés ?", "Sécurité"),
    "Classification & sensibilité des données": ("donnees.sensibles", "Quelles données sont personnelles ou confidentielles, et combien de temps sont-elles "
                                                 "conservées ?", "Responsable des données"),
    "Chiffrement au repos et en transit": ("donnees.chiffrement", "Les données sont-elles chiffrées en transit et au repos ?", "Exploitation"),
    "Exposition réseau & segmentation": ("securite.reseau", "Dans quelle zone réseau l'application est-elle exposée, et par quel point d'entrée ?",
                                         "Exploitation"),
    "RBAC & permissions": ("acces.roles", "Quels rôles existent, et que permet chacun ?", "Sécurité"),
    "Vulnérabilités & dépendances logicielles": ("securite.dependances", "Les dépendances sont-elles analysées à chaque version ?", "Équipe de développement"),
    "SBOM & chaîne d'approvisionnement": ("securite.sbom", "Un SBOM est-il produit, et les images sont-elles signées ?", "Équipe de développement"),
    "Journalisation & audit de sécurité": ("securite.journalisation", "Quels accès sont journalisés, où, et pendant combien de temps ?", "Sécurité"),
}


def build_open_questions(model: ArchitectureKnowledgeModel) -> list[OpenQuestion]:
    q: list[tuple[str, str, str, str]] = []
    runtime = model.runtime
    clustered = [w for w in runtime.workloads if w.platform not in DEV_PLATFORMS] if runtime else []
    if model.deployment is None:
        if not clustered:
            q.append(("exploitation.deploiement", "Où l'application est-elle déployée, et par quel outil ?", "Exploitation",
                      "Le dépôt ne contient aucun manifeste." if runtime is None else "La charte Helm du dépôt n'a pas pu être rendue."
                      if runtime.unrendered_charts else "Le dépôt ne décrit qu'un environnement Docker Compose."))
        else:
            q.append(("exploitation.versions", "Quelle version tourne dans chaque environnement ?", "Exploitation",
                      "Un manifeste dit ce qui est voulu, pas ce qui tourne."))
            if not any(w.environment for w in clustered):
                q.append(("exploitation.environnements", "Qu'est-ce qui change d'un environnement à l'autre ?", "Exploitation",
                          "Les manifestes ne distinguent aucun environnement."))
    # Une base nommée dit son moteur dans sa technologie.
    engines = list(dict.fromkeys(e.name if e.technology == "Stockage" else str(e.technology) for d in model.c4_diagrams if d.level == "container" for e in d.elements if e.kind == "database"))
    if len(engines) > 1 and "H2" in engines or len(set(engines) & {"PostgreSQL", "MySQL", "SQL Server", "Oracle DB"}) > 1:
        q.append(("donnees.moteur", f"Quel moteur de base sert en production, parmi {', '.join(engines)} ?", "Exploitation",
                  "Le code sait en utiliser plusieurs."))
    if runtime and any(f.title == "Une seule instance déclarée" for f in runtime.findings):
        q.append(("exploitation.interruption", "Une interruption pendant une mise à jour est-elle acceptable ?", "Responsable applicatif",
                  "Au moins une application n'a qu'une instance."))
    for ax in model.security.axes:
        if ax.qualification == FactQualification.UNKNOWN and ax.axis in _SECURITY:
            topic, question, who = _SECURITY[ax.axis]
            read = topic == "acces.roles" and any(a.axis == "Authentification & autorisation" and a.qualification == FactQualification.INFERRED for a in model.security.axes)
            q.append((topic, question, who, "Une authentification est lue dans le code, mais aucun rôle." if read else "Le dépôt n'en dit rien."))
    if not model.quality_dex.declared_objectives:
        q.append(("exploitation.objectifs", "Quels objectifs de disponibilité et de temps de réponse sont attendus ?", "Responsable applicatif",
                  "Aucun objectif n'est déclaré ; un réglage technique n'en est pas un."))
    q.append(("exploitation.reprise", "En cas de perte, quel délai de reprise (RTO) et quelle perte de données (RPO) sont acceptés, et la restauration "
              "est-elle testée ?", "Exploitation", "Ni sauvegarde ni reprise ne se prouvent par le code."))
    if model.business_criticality is None or model.business_criticality.qualification == FactQualification.UNKNOWN:
        q.append(("application.criticite", "Quelle est la criticité métier de l'application ?", "Responsable applicatif", "Elle n'est pas déclarée."))
    if any(c.fact_id == "CONST-REG" and c.qualification == FactQualification.UNKNOWN for c in model.constraints):
        q.append(("application.reglementation", "Quelles obligations réglementaires s'appliquent (RGPD, NIS2, DORA) ?", "Conformité",
                  "Elles dépendent de l'usage, pas du code."))
    paid = [support_name(r.model_dump()) for r in model.support if r.product in COMMERCIAL]
    if paid:
        q.append(("application.licences", f"La licence de {', '.join(dict.fromkeys(paid))} couvre-t-elle tous les développeurs, et jusqu'à quand ?",
                  "Responsable applicatif", "Ce composant commercial se licencie par développeur ; le contrat n'est pas dans le dépôt."))
    if not model.adrs_validated:
        q.append(("architecture.decisions", "Quelles décisions d'architecture ont été prises, et pourquoi ?", "Architecte", "Aucune ADR validée dans le dépôt."))
    answered = {a.topic for a in model.answered_questions}
    left = [row for row in q if row[0] not in answered]
    hints = {s.topic: {"suggestion": s.answer, "to_confirm": s.to_confirm, "suggestion_proof": proof(s.trust, s.evidence_refs)} for s in model.suggested_answers}
    return [OpenQuestion(question_id=f"Q-{i:02d}", topic=t, question=a, recipient=b, why="Le dépôt ne donne que des indices." if t in hints and c == "Le dépôt n'en dit rien." else c, **hints.get(t, {})) for i, (t, a, b, c) in enumerate(left, 1)]


def apply_answers(model: ArchitectureKnowledgeModel, book: AnswerBook) -> None:
    """Reporte les réponses humaines sur les faits que le dépôt laissait inconnus. Un fait établi n'est jamais modifié."""
    for q in build_open_questions(model):
        if a := book.get(q.topic):
            model.answered_questions.append(AnsweredQuestion(topic=q.topic, question=q.question, recipient=q.recipient, **a.as_dict()))
    said = {a.topic: a for a in model.answered_questions}

    def level(a: AnsweredQuestion) -> FactQualification:
        return FactQualification.STALE if a.stale else FactQualification.DECLARED

    def fill(fact: QualifiedFact, a: AnsweredQuestion) -> None:
        fact.value, fact.qualification, fact.confidence = a.answer, level(a), ConfidenceLevel.MEDIUM
        fact.provenance = Provenance(source=f"{a.author} ({a.date})", source_type="human", observed_at=a.date, evidence_refs=[a.source])

    for ax in model.security.axes:
        if ax.qualification == FactQualification.UNKNOWN and (a := said.get(_SECURITY.get(ax.axis, ("",))[0])):
            ax.summary, ax.qualification, ax.confidence = f"{a.answer} ({a.author}, {a.date})", level(a), ConfidenceLevel.MEDIUM
            ax.evidence_refs, ax.gaps = [a.source], []
    if (a := said.get("application.criticite")) and model.business_criticality:
        fill(model.business_criticality, a)
    if a := said.get("application.reglementation"):
        for c in model.constraints:
            if c.fact_id == "CONST-REG" and c.qualification == FactQualification.UNKNOWN:
                fill(c, a)
    dex = model.quality_dex
    for topic, metric, missing in (("exploitation.objectifs", "Disponibilité et temps de réponse", "SLI/SLO"),
                                   ("exploitation.reprise", "Reprise et perte de données (RTO, RPO)", "RTO / RPO")):
        if a := said.get(topic):
            dex.declared_objectives.append(QualityDexItem(
                metric=metric, category="objective", value=a.answer, qualification=level(a), evidence_refs=[a.source],
                notes=f"Déclaré par {a.author} le {a.date}."))
            dex.missing_items = [m for m in dex.missing_items if not m.startswith(missing)]
