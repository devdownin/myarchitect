"""Catalogues du standard DEX-STD-001 : procédures, alertes, incidents, RACI et grille de notation.

Les écarts avec le texte du standard sont voulus et décrits dans ``docs/dossier-exploitation.md``.
"""

from __future__ import annotations

from typing import NamedTuple

STANDARD_REF = "DEX-STD-001"
STANDARD_VERSION = "1.0"
MISSING = "<à renseigner>"
REVIEW_DAYS = 365  # revue du dossier et tests de restauration : une fois par an au moins (§15.4, §23.3)


class Procedure(NamedTuple):
    id: str
    title: str
    priority: str
    condition: str = ""  # ``async`` : seulement si l'application a des flux asynchrones


PROCEDURES = (
    Procedure("OPS-001", "Démarrage complet", "Critique"),
    Procedure("OPS-002", "Arrêt normal", "Critique"),
    Procedure("OPS-003", "Redémarrage d'un composant", "Critique"),
    Procedure("OPS-004", "Contrôle de disponibilité", "Critique"),
    Procedure("OPS-005", "Déploiement d'une version", "Critique"),
    Procedure("OPS-006", "Retour arrière", "Critique"),
    Procedure("OPS-007", "Consultation et analyse des logs", "Haute"),
    Procedure("OPS-008", "Diagnostic saturation mémoire", "Haute"),
    Procedure("OPS-009", "Diagnostic saturation CPU", "Haute"),
    Procedure("OPS-010", "Diagnostic indisponibilité base", "Critique"),
    Procedure("OPS-011", "Diagnostic indisponibilité Kafka ou broker", "Haute", "async"),
    Procedure("OPS-012", "Renouvellement certificat", "Haute"),
    Procedure("OPS-013", "Restauration des données", "Critique"),
    Procedure("OPS-014", "Reprise après incident majeur", "Critique"),
    Procedure("OPS-015", "Collecte des éléments de diagnostic", "Haute"),
    Procedure("OPS-016", "Gestion d'une DLQ ou file bloquée", "Haute", "async"),
    Procedure("OPS-017", "Rejeu d'un traitement", "Selon risque", "async"),
    Procedure("OPS-018", "Extension de capacité", "Haute"),
    Procedure("OPS-019", "Rotation d'un secret", "Haute"),
    Procedure("OPS-020", "Bascule vers environnement de secours", "Critique"),
)
# Toute application se démarre, s'arrête, se déploie et revient en arrière : aucune dérogation possible.
NEVER_WAIVED = frozenset({"OPS-001", "OPS-002", "OPS-003", "OPS-004", "OPS-005", "OPS-006"})


class Alert(NamedTuple):
    id: str
    metric: str
    condition: str = ""


ALERTS = (
    Alert("MON-001", "CPU"), Alert("MON-002", "Mémoire"), Alert("MON-003", "Disque"), Alert("MON-004", "Erreurs HTTP 5xx"),
    Alert("MON-005", "Latence P95"), Alert("MON-006", "Échec health check"),
    Alert("MON-007", "Retard de traitement / lag", "async"),
)


class Incident(NamedTuple):
    key: str
    title: str
    condition: str = ""  # ``async`` ou ``kubernetes``


INCIDENTS = (
    Incident("indisponibilite", "Application indisponible ou démarrage impossible"),
    Incident("erreurs-latence", "Erreurs HTTP 5xx ou latence anormale"),
    Incident("saturation", "Saturation CPU, mémoire ou disque"),
    Incident("fuite-memoire", "Fuite mémoire ou redémarrages répétés"),
    Incident("oomkilled", "OOMKilled dans Kubernetes", "kubernetes"),
    Incident("base", "Base de données inaccessible ou pool saturé"),
    Incident("messagerie", "Kafka ou broker indisponible, consumer lag ou DLQ en croissance", "async"),
    Incident("certificat", "Certificat expiré ou chaîne TLS invalide"),
    Incident("authentification-dns", "Échec d'authentification ou de résolution DNS"),
    Incident("stockage", "Stockage indisponible ou plein"),
    Incident("batch", "Traitement batch bloqué ou en échec", "async"),
    Incident("regression", "Régression après déploiement"),
    Incident("dependance-externe", "Indisponibilité d'une dépendance externe"),
)

RACI_ROLES = ("Développement", "Exploitation", "Infrastructure", "Sécurité", "Métier")
# Le standard n'a pas de A pour l'architecture et en laisse d'autres au choix : chaque ligne en porte ici exactement un.
RACI_DEFAULT = (
    ("Architecture applicative", ("A/R", "C", "C", "C", "C")),
    ("Configuration applicative", ("R", "A", "C", "C", "")),
    ("Déploiement", ("R", "A", "C", "", "")),
    ("Supervision applicative", ("R", "A", "C", "", "C")),
    ("Supervision infrastructure", ("C", "C", "A/R", "C", "")),
    ("Gestion incident applicatif", ("R", "A/R", "C", "C", "I")),
    ("Gestion vulnérabilités", ("R", "C", "R", "A", "")),
    ("Sauvegarde / restauration", ("C", "A", "R", "C", "I")),
    ("Validation métier", ("C", "I", "", "", "A/R")),
    ("Validation du DEX", ("R", "A", "C", "C", "C")),
)

# (clé, libellé, pondération §22.1). Le total fait 100.
CRITERIA = (
    ("architecture", "Identification et architecture", 10),
    ("inventaire", "Inventaire technique", 10),
    ("deploiement", "Installation et déploiement", 10),
    ("demarrage", "Démarrage et arrêt", 10),
    ("configuration", "Configuration", 5),
    ("supervision", "Supervision et logs", 15),
    ("incidents", "Gestion des incidents", 15),
    ("sauvegarde", "Sauvegarde et restauration", 10),
    ("securite", "Sécurité", 5),
    ("reprise", "PRA et résilience", 5),
    ("gouvernance", "Gouvernance et actualisation", 5),
)
# Bornes basses, comparées à la note non arrondie : 79,6 % est « partiellement exploitable ».
LEVELS = ((90.0, "Industrialisé"), (80.0, "Conforme"), (60.0, "Partiellement exploitable"), (0.0, "Insuffisant"))
APPROVAL_DOMAINS = {"applicatif": "Applicatif", "exploitation": "Exploitation", "infrastructure": "Infrastructure / plateforme",
                    "securite": "Sécurité", "metier": "Métier"}
REQUIRED_APPROVALS = ("applicatif", "exploitation", "infrastructure", "securite")
HOSTING = {"vm-linux": "VM Linux", "vm-windows": "VM Windows Server", "kubernetes": "Kubernetes (on-premise ou cloud à préciser)",
           "kubernetes-onprem": "Kubernetes on-premise", "kubernetes-cloud": "Kubernetes managé (cloud)"}
RUNTIMES = {"java": "Java", "dotnet": ".NET"}
# Sans rubrique d'exploitation propre dans le standard : nommés, pas détaillés.
LANGUAGES = {"python": "Python", "node": "Node.js", "go": "Go", "autre": ""}

QUICK_DIAGNOSIS = (
    ("Service indisponible", "Processus, Pod, health check", "OS, Kubernetes, tableau de bord", "Exploitation", ""),
    ("Erreurs 5xx", "Logs, traces, dépendances", "Plateforme de logs, APM", "Applicatif", ""),
    ("CPU élevé", "Processus, threads, charge", "OS, métriques", "Applicatif, infrastructure", ""),
    ("Mémoire élevée", "Heap, GC, dump si autorisé", "JFR, dotnet-dump, métriques", "Applicatif", ""),
    ("Disque plein", "Volumes, logs, fichiers temporaires", "OS, plateforme", "Infrastructure", ""),
    ("DB inaccessible", "DNS, réseau, pool, statut DB", "Logs, métriques DB", "DBA, réseau", ""),
    ("Kafka ou broker en retard", "Consumer lag, erreurs consommateurs", "Supervision du broker", "Équipe messaging, applicatif", "async"),
    ("Pod redémarre", "Events, reason, logs `--previous`", "Kubernetes", "Plateforme, applicatif", "kubernetes"),
    ("TLS en erreur", "Validité, chaîne, nom DNS", "Certificats, logs", "PKI, sécurité", ""),
)
COMMAND_RULES = (
    "Vérifier l'environnement, le contexte et la cible.",
    "Utiliser un compte nominatif ou une identité approuvée, avec le moindre privilège.",
    "Commencer par des commandes en lecture seule.",
    "Évaluer l'impact d'une commande modificatrice et respecter le processus de changement.",
    "Ne jamais afficher ni copier un secret dans un ticket ou un terminal partagé.",
    "Consigner l'action, vérifier son résultat et savoir revenir à l'état antérieur.",
)
