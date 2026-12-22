"""Questions que le dépôt laisse ouvertes, chacune adressée à la personne qui peut répondre."""

from __future__ import annotations

from .models import ArchitectureKnowledgeModel, FactQualification, OpenQuestion

# Axe de sécurité non établi -> (question, destinataire).
_SECURITY = {
    "Authentification & autorisation": ("Comment les utilisateurs s'authentifient-ils, et qui gère leurs droits ?", "Sécurité"),
    "Authentification interservices": ("Comment les services s'authentifient-ils entre eux (mTLS, jeton, clé) ?", "Sécurité"),
    "Identités techniques & comptes de service": ("Sous quelles identités techniques l'application tourne-t-elle, avec quels droits ?",
                                                  "Exploitation"),
    "Gestion, stockage & rotation des secrets": ("Où sont stockés les secrets, et à quel rythme sont-ils renouvelés ?", "Sécurité"),
    "Classification & sensibilité des données": ("Quelles données sont personnelles ou confidentielles, et combien de temps sont-elles "
                                                 "conservées ?", "Responsable des données"),
    "Chiffrement au repos et en transit": ("Les données sont-elles chiffrées en transit et au repos ?", "Exploitation"),
    "Exposition réseau & segmentation": ("Dans quelle zone réseau l'application est-elle exposée, et par quel point d'entrée ?",
                                         "Exploitation"),
    "RBAC & permissions": ("Quels rôles existent, et que permet chacun ?", "Sécurité"),
    "Vulnérabilités & dépendances logicielles": ("Les dépendances sont-elles analysées à chaque version ?", "Équipe de développement"),
    "SBOM & chaîne d'approvisionnement": ("Un SBOM est-il produit, et les images sont-elles signées ?", "Équipe de développement"),
    "Journalisation & audit de sécurité": ("Quels accès sont journalisés, où, et pendant combien de temps ?", "Sécurité"),
}


def build_open_questions(model: ArchitectureKnowledgeModel) -> list[OpenQuestion]:
    q: list[tuple[str, str, str]] = []
    runtime = model.runtime
    clustered = [w for w in runtime.workloads if w.platform != "compose"] if runtime else []
    if model.deployment is None:
        if not clustered:
            q.append(("Où l'application est-elle déployée, et par quel outil ?", "Exploitation",
                      "Le dépôt ne contient aucun manifeste." if runtime is None else "Le dépôt ne décrit qu'un environnement Docker Compose."
                      if runtime.workloads else "La charte Helm du dépôt ne se lit pas sans la rendre."))
        else:
            q.append(("Quelle version tourne dans chaque environnement ?", "Exploitation",
                      "Un manifeste dit ce qui est voulu, pas ce qui tourne."))
            if not any(w.environment for w in clustered):
                q.append(("Qu'est-ce qui change d'un environnement à l'autre ?", "Exploitation",
                          "Les manifestes ne distinguent aucun environnement."))
    engines = [e.name for d in model.c4_diagrams if d.level == "container" for e in d.elements if e.kind == "database"]
    if len(engines) > 1 and "H2" in engines or len(set(engines) & {"PostgreSQL", "MySQL", "SQL Server", "Oracle DB"}) > 1:
        q.append((f"Quel moteur de base sert en production, parmi {', '.join(engines)} ?", "Exploitation",
                  "Le code sait en utiliser plusieurs."))
    if runtime and any(f.title == "Une seule instance déclarée" for f in runtime.findings):
        q.append(("Une interruption pendant une mise à jour est-elle acceptable ?", "Responsable applicatif",
                  "Au moins une application n'a qu'une instance."))
    for ax in model.security.axes:
        if ax.qualification == FactQualification.UNKNOWN and ax.axis in _SECURITY:
            question, who = _SECURITY[ax.axis]
            q.append((question, who, "Le dépôt n'en dit rien."))
    if not model.quality_dex.declared_objectives:
        q.append(("Quels objectifs de disponibilité et de temps de réponse sont attendus ?", "Responsable applicatif",
                  "Aucun objectif n'est déclaré ; un réglage technique n'en est pas un."))
    q.append(("En cas de perte, quel délai de reprise (RTO) et quelle perte de données (RPO) sont acceptés, et la restauration "
              "est-elle testée ?", "Exploitation", "Ni sauvegarde ni reprise ne se prouvent par le code."))
    if model.business_criticality is None or model.business_criticality.qualification == FactQualification.UNKNOWN:
        q.append(("Quelle est la criticité métier de l'application ?", "Responsable applicatif", "Elle n'est pas déclarée."))
    if any(c.fact_id == "CONST-REG" and c.qualification == FactQualification.UNKNOWN for c in model.constraints):
        q.append(("Quelles obligations réglementaires s'appliquent (RGPD, NIS2, DORA) ?", "Conformité",
                  "Elles dépendent de l'usage, pas du code."))
    if not model.adrs_validated:
        q.append(("Quelles décisions d'architecture ont été prises, et pourquoi ?", "Architecte", "Aucune ADR validée dans le dépôt."))
    return [OpenQuestion(question_id=f"Q-{i:02d}", question=a, recipient=b, why=c) for i, (a, b, c) in enumerate(q, 1)]
