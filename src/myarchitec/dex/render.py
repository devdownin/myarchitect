"""Rendu Markdown du DEX, source commune du Word et du HTML.

Les numéros de rubrique sont ceux du standard et ne bougent pas : une rubrique sans objet manque, elle ne décale pas
les suivantes. Une valeur est soit déclarée, soit lue dans le dépôt avec sa preuve, soit ``<à renseigner>``.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
import re
from typing import Any

from myarchitec.common.application_story import Story, render_chapter, story_banner
from myarchitec.common.code_notes import CodeNote, notes_banner, notes_table
from myarchitec.common.french import count
from myarchitec.common.redaction import redact_text
from myarchitec.dat.system_graph import graph_mermaid, links_between, names_of

from .drafts import DRAFTS_FILENAME, step_parts
from .inputs import DexInput, ProcedureSheet
from .priorities import ANNEX, defer
from .quality import components, engines
from .standard import (
    ALERTS,
    APPROVAL_DOMAINS,
    COMMAND_RULES,
    INCIDENTS,
    MISSING,
    PROCEDURES,
    QUICK_DIAGNOSIS,
    RACI_DEFAULT,
    RACI_ROLES,
    REQUIRED_APPROVALS,
    STANDARD_REF,
    STANDARD_VERSION,
)

STATUS = {"brouillon": "Brouillon", "en_revue": "En revue", "valide": "Validé"}
NONE = "–"
STORE_PROTOCOLS = {**dict.fromkeys(("PostgreSQL", "MySQL", "SQL Server", "Oracle"), "SQL"), "Redis": "RESP", "MongoDB": "MongoDB", "RabbitMQ": "AMQP",
                   "Kafka": "Kafka", "Elasticsearch": "HTTP", "Azure Service Bus": "AMQP"}


def _cell(value: Any) -> str:
    return re.sub(r"(?<!\\)\|", r"\\|", re.sub(r"\s*\n\s*", " ", str(value))) if value not in (None, "", []) else MISSING


def _table(head: Sequence[str], rows: Sequence[Sequence[Any]]) -> list[str]:
    if not rows:
        return []
    return ["| " + " | ".join(head) + " |", "|" + "---|" * len(head), *("| " + " | ".join(_cell(c) for c in r) + " |" for r in rows), ""]


def _code(lang: str, *lines: str) -> list[str]:
    return [f"```{lang}", *(line.replace("```", "'''") for line in lines), "```", ""]


def _line(text: Any) -> str:
    """Texte saisi, sur une ligne, sans effet de mise en page."""
    return re.sub(r"\s+", " ", str(text)).strip()


def _note(text: str) -> list[str]:
    return [f"_Rappel du standard : {text}_", ""]


def _ev(ref: str | None) -> str:
    return f"`{ref}`" if ref else NONE


def _yes(value: bool | None) -> str:
    return "" if value is None else "Oui" if value else "Non"


def _parameter_value(p: dict[str, Any]) -> str:
    """Ce que l'exploitant trouvera s'il ne fait rien ; la provenance est déjà dans la colonne d'à côté."""
    if p["value"]:
        return f"défaut : `{p['value']}`"
    if p.get("example"):
        return f"exemple : `{p['example']}`"
    if p.get("empty"):
        return "vide par défaut"
    if p["origin"] == "manifeste" or p["origin"].startswith("ConfigMap"):
        return "dans le manifeste" if p["origin"] == "manifeste" else p["origin"]
    return "à fournir" if p.get("required") else "voir la preuve"


def _fr(day: date | None) -> str:
    return day.isoformat() if day else ""


def _md_list(values: Sequence[Any]) -> str:
    return ", ".join(f"`{v}`" for v in values)


class _Doc:
    def __init__(self, k: dict[str, Any], d: DexInput, f: dict[str, Any], today: date) -> None:
        self.k, self.d, self.f, self.today = k, d, f, today
        self.p, self.q = k["profile"], k["quality"]
        self.comps = components(d, f)
        self.apps = [w for w in f["workloads"] if w["role"] == "application"]
        self.sheets = {s.id: s for s in d.procedures}
        self.waived = {w.id: w for w in d.not_applicable}
        self.drafts = {part: {key: CodeNote.model_validate(n) for key, n in rows.items()} for part, rows in (k.get("drafts") or {}).items()}

    def said(self, topic: str) -> str:
        a = self.f["answers"].get(topic)
        return f"{a['answer']} ({a['author']}, {a['date']})" if a else ""

    def ops(self, ident: str) -> str:
        """Renvoi vers une procédure, avec son état réel."""
        title = next(p.title for p in PROCEDURES if p.id == ident)
        if ident in self.waived:
            return f"{ident}, sans objet"
        s = self.sheets.get(ident)
        return f"{ident} « {title} »" + (" (brouillon à tester, rubrique 21)" if s is None and ident in self.drafts.get("procedures", {}) else " (à rédiger)" if s is None else " (incomplète)" if s.gaps else "")

    def first(self) -> list[str]:
        """Les points sans lesquels l'application ne passe pas en production, avant tout le reste."""
        items = self.q["priorities"]
        if not items:
            return ["Aucun point en attente : le dossier porte tout ce que la mise en production demande.", ""]
        n = sum(x["blocking"] for x in items)
        out = [f"**{len(items)} points à traiter**" + (f", dont {n} qui regroupent les {len(self.q['blocking'])} non-conformités bloquantes" if n else "") + ". Les autres champs vides sont en annexe D.", ""]
        out += _table(["N°", "À faire", "Détail", "Effet", "Clé du fichier", "Rubrique"], [
            (str(i), f"**{x['what']}**", _line(x["detail"]), "**Bloque**" if x["blocking"] else "Exigé" if x["required"] else "Compte dans la note", x["key"] or NONE, x["section"])
            for i, x in enumerate(items, 1)])
        return [*out, f"Les clés se remplissent dans `{self.k['input_file'] or 'myarchitec.dex.yml'}`, puis `myarchitec dex` régénère le dossier.", ""]

    # --- Fiche d'astreinte ------------------------------------------------------------------------
    def on_call(self) -> list[str]:
        d, prod = self.d, next((e for e in self.d.environments if e.name.lower() == self.p["production"].lower()), None)
        health = [c["health"] for c in self.comps if c["health"]]
        health = health or [w["probes"].get("disponibilité") or w["probes"].get("vivacité") for w in self.apps] or [h["path"] for h in self.f["health"] if not h.get("development_only")]
        health = [h for h in dict.fromkeys(health) if h]
        names = list(dict.fromkeys(c["name"] for c in self.comps))
        support = "; ".join(f"{c.role} : {c.team}" + (f", {c.channel}" if c.channel else "") for c in d.contacts if c.team)
        where = [f"{c.name}" + (f" / {c.namespace}" if c.namespace else "") for c in d.clusters] + [m.name for m in d.machines]
        rows = [
            ("Application / identifiant", f"{self.k['project_name']} / {d.identity.cmdb_id or MISSING}"),
            ("Environnement", prod.name if prod else self.p["production"]),
            ("URL principale", (prod.url if prod else None) or d.identity.url), ("Version en production", prod.version if prod else None),
            ("Hébergement", ", ".join(self.p["hosting_labels"])), ("Hôte / cluster / namespace", ", ".join(where)),
            ("Composants", ", ".join(names[:12]) + (f" et {count(len(names) - 12, 'autre')}" if len(names) > 12 else "")),
            ("Health check", _md_list(health[:4]) + (f" et {count(len(health) - 4, 'autre')}" if len(health) > 4 else "")),
            ("Dashboard", ", ".join(f"{x.name} : {x.url}" for x in d.monitoring.dashboards if x.url)),
            ("Recherche logs", d.monitoring.logs.search), ("Démarrage", self.ops("OPS-001")), ("Arrêt", self.ops("OPS-002")),
            ("Retour arrière", self.ops("OPS-006")), ("Support N1/N2/N3", support),
            ("RTO / RPO", f"{d.continuity.rto or MISSING} / {d.continuity.rpo or MISSING}"),
        ]
        return _table(["Information", "Valeur"], rows)

    # --- Tronc commun -----------------------------------------------------------------------------
    def purpose(self) -> list[str]:
        return ["Ce dossier permet aux équipes d'exploitation, de support et d'astreinte d'exploiter l'application sans dépendre de "
                "connaissances détenues par la seule équipe de développement.", "",
                "**Règle de mise en production :** pas de mise en production sans DEX validé, supervision, retour arrière, procédures de "
                "diagnostic et responsables identifiés.", ""]

    def scope(self) -> list[str]:
        p, o = self.p, self.p["origin"]
        out = _table(["Élément", "Valeur", "Origine"], [
            ("Runtimes", ", ".join(p["runtime_labels"]), o["runtimes"]), ("Hébergement", ", ".join(p["hosting_labels"]), o["hosting"]),
            ("Flux asynchrones ou traitements différés", "Oui" if p["async"] else "Non trouvés", o["async"])])
        out += ["### Rubriques conditionnelles", ""]
        out += _table(["Rubrique", "Condition", "État"], [
            (f"{s['number']}. {s['title']}", s["rule"], "Présente" if s["active"] else "Hébergement inconnu, à préciser"
             if not p["hosting_labels"] and s["number"] != 17 else "Sans objet") for s in p["sections"]])
        out += ["Lecture du dossier : une valeur suivie d'une preuve `fichier:ligne` est lue dans le dépôt. Une valeur sans preuve est déclarée "
                f"par une personne. {MISSING} signale une information attendue avant la production ; « {NONE} » et l'annexe D, les autres informations absentes.", ""]
        out += ["Niveaux d'exigence : **[OBLIGATOIRE]** pour la mise en production, **[RECOMMANDÉ]** sauf justification, **[CONDITIONNEL]** "
                "selon l'architecture.", ""]
        return out

    def identity(self) -> list[str]:
        i, cat, doc = self.d.identity, self.f["identity"], self.d.document
        purpose = self.f["purpose"]
        about = i.description or self.said("application.objet") or (f"« {purpose['text']} » (`{purpose['evidence']}`)" if purpose else "")
        owner = i.dev_team or (f"{cat['owner']} (`{cat['source_file']}`)" if cat.get("owner") else "")
        out = ["### 3.1 Fiche d'identité", ""]
        out += _table(["Champ", "Valeur"], [
            ("Nom de l'application", self.k["project_name"]), ("Identifiant CMDB", i.cmdb_id), ("Description et finalité", about),
            ("Domaine métier", i.domain), ("Responsable métier", i.business_owner), ("Responsable applicatif", i.application_owner),
            ("Responsable technique", i.technical_owner), ("Équipe de développement", owner), ("Équipe d'exploitation", i.ops_team),
            ("Équipe plateforme", i.platform_team), ("Équipe sécurité", i.security_team), *([("Éditeur", i.vendor)] if i.vendor else []),
            ("Criticité", i.criticality or self.said("application.criticite")), ("Classification des données", i.data_classification),
            ("Plage de service", i.service_window), ("SLA / SLO", i.sla or self.said("exploitation.objectifs")),
            ("Fenêtre de maintenance", i.maintenance_window), ("Date de mise en production", i.go_live)])
        contacts = [(c.role, c.team, c.availability, c.channel) for c in self.d.contacts]
        known = " ".join(c.role for c in self.d.contacts)
        contacts += [(f"Support {n}", "", "", "") for n in ("N1", "N2", "N3") if n not in known]
        out += ["### 3.2 Contacts et escalade", "", *_table(["Rôle", "Équipe", "Disponibilité", "Canal d'escalade"], contacts)]
        out += ["### 3.3 Historique documentaire", ""]
        out += _table(["Version", "Date", "Auteur", "Modification", "Approbateur"],
                      [(r.version, _fr(r.date), r.author, r.change, r.approver) for r in doc.history]
                      or [(doc.version, self.k["generated_at"], "", "Génération depuis le dépôt", "")])
        signed = {a.domain: a for a in doc.approvals}
        labels = {"a_valider": "À valider", "valide": "Validé", "refuse": "Refusé"}
        out += ["### 3.4 Validation", "", *_table(["Domaine", "Validateur", "Statut", "Date"], [
            (APPROVAL_DOMAINS[x], a.validator if (a := signed.get(x)) else "", labels[a.status] if a else "À valider", _fr(a.date) if a and a.date else NONE)
            for x in (*REQUIRED_APPROVALS, *(["metier"] if "metier" in signed else []))])]
        return out

    def flowchart(self) -> str:
        """Composants, bases et brokers reliés sur preuve ; rien si le dépôt ne montre aucun lien."""
        graph = self.f["system_graph"]
        known = {n["name"].casefold(): n["name"] for n in graph["nodes"]}
        entries: list[tuple[str, str]] = []
        edges: list[tuple[str, str]] = []

        for w in self.f["workloads"]:
            edges += [(known.get(w["name"].casefold(), w["name"]), known.get(x["target"].casefold(), x["target"])) for x in w["depends_on"]]
        for e in self.f["exposures"]:
            if e["external"] and e["targets"]:
                entries += [(f"Accès externe {e['hosts'][0] if e['hosts'] and e['hosts'][0] != '*' else e['name']}", known.get(t.casefold(), t)) for t in e["targets"]]
        for t in self.f["topics"]:
            edges.append((t["service"], f"topic {t['topic']}") if t["kind"] == "produces" else (f"topic {t['topic']}", t["service"]))
        edges += [(known.get(x.source.casefold(), x.source), known.get(x.destination.casefold(), x.destination)) for x in self.d.flows]
        # Les topics nommés remplacent le courtier qui les porte.
        hide = [n for n in names_of(graph, "broker") if "kafka" in n.lower()] if self.f["topics"] else []
        if not edges and not entries and not graph["links"]:
            return ""
        return graph_mermaid(graph, hide=hide, entries=entries, more=edges)

    def architecture(self) -> list[str]:
        i, f = self.d.identity, self.f
        out = [*self.told("Ce que fait l'application", "essentiel"), "### 4.1 Description fonctionnelle", "", *_table(["Sujet", "Contenu"], [
            ("Conséquences d'une indisponibilité", i.outage_impact), ("Fonctions dégradées", i.degraded_modes)])]
        out += ["### 4.2 Schéma des composants et des flux", ""]
        if chart := self.flowchart():
            out += [f"Schéma établi le {self.k['generated_at']} depuis les manifestes, le code et les flux déclarés. Les zones réseau n'y figurent pas.", "",
                    *_code("mermaid", chart)]
        else:
            out += [f"Schéma : {MISSING}. Le dépôt ne montre aucun lien entre composants ; déclarez-les dans `flows`.", ""]
        out += ["### 4.3 Inventaire des composants", ""]
        out += _table(["Composant", "Type", "Version", "Environnement", "Hébergement", "Namespace / hôte", "Responsable", "Preuve"], [
            (f"**{c['name']}**", c["type"], c["version"] and f"`{c['version']}`", c["environment"] or "non précisé", c["hosting"], c["location"],
             c["owner"], _ev(c["evidence"])) for c in self.comps]) or [f"Composants : {MISSING}", ""]
        rows = [(x.source, x.destination, x.protocol, x.port, x.direction, x.usage, x.criticality, x.firewall_ref, NONE) for x in self.d.flows]
        said = {(x.source.casefold(), x.destination.casefold()) for x in self.d.flows}
        for w in f["workloads"]:
            for x in w["depends_on"]:
                if (w["name"].casefold(), x["target"].casefold()) not in said:
                    target = next((t for t in f["workloads"] if t["name"] == x["target"]), None)
                    rows.append((w["name"], x["target"], "", ", ".join(target["ports"]) if target else "", "Sortant",
                                 f"{x['reason']} (déduit)", "", "", _ev(w["evidence"])))
        rows += [(x["source"], x["target"], x["protocol"], "", "Sortant", "appel entre services", "", "", _ev(f"{x['path']}:{x['line']}"))
                 for x in f["service_links"] if (x["source"].casefold(), x["target"].casefold()) not in said]
        proven = {(x["source"], x["target"]) for x in f["service_links"]}
        outside = names_of(f["system_graph"], "external_system")
        rows += [(x["source"], x["target"], x["protocol"], "", "Sortant", "système externe" if x["target"] in outside else "appel entre services", "", "", NONE)
                 for x in links_between(f["system_graph"], "container", "external_system")
                 if (x["source"], x["target"]) not in proven and (x["source"].casefold(), x["target"].casefold()) not in said]
        rows += [("Extérieur", ", ".join(e["targets"]) or e["name"], "HTTPS" if e["tls"] else e["kind"], ", ".join(e["ports"]), "Entrant",
                  ", ".join(e["hosts"]) or "accès", "", "", _ev(e["evidence"])) for e in f["exposures"] if e["external"]]
        rows += [(t["service"], t["topic"], "Kafka", "", "Sortant" if t["kind"] == "produces" else "Entrant",
                  "publie" if t["kind"] == "produces" else "consomme" + (f" (groupe {', '.join(t['groups'])})" if t["groups"] else ""), "", "",
                  _ev(t["evidence"])) for t in f["topics"]]
        seen = {(r[0].casefold(), r[1].casefold()) for r in rows}
        for usage, own, every in (("base de données ou cache", f["service_stores"], engines(f)), ("messagerie", f["service_brokers"], [] if f["topics"] else f["brokers"])):
            wanted = [x for x in every if not any(x["name"].casefold() in b for _a, b in seen)]
            for x in wanted:
                users = [u for u in own if u.get("engine", u["name"]) == x["name"]] or [{"service": self.k["project_name"], **x}]
                rows += [(u["service"], u["name"], STORE_PROTOCOLS.get(x["name"], ""), "", "Sortant", usage, "", "", _ev(u["evidence"])) for u in users]
        out += ["### 4.4 Dépendances et flux", ""]
        out += _table(["Source", "Destination", "Protocole", "Port", "Sens", "Usage", "Criticité", "Règle firewall", "Preuve"], rows) \
            or [f"Flux : {MISSING}", ""]
        if kept := [(f"{x.source} vers {x.destination}", x.resilience) for x in self.d.flows if x.resilience]:
            out += _table(["Flux", "Timeout, retry et comportement en cas d'indisponibilité"], kept)
        return out

    def environments(self) -> list[str]:
        out = ["### 5.1 Matrice des environnements", ""]
        rows = [(e.name, e.hosting, e.site, e.version, e.url, e.criticality, NONE) for e in self.d.environments]
        known = {e.name.casefold() for e in self.d.environments}
        for env in dict.fromkeys(w["environment"] for w in self.f["workloads"] if w["environment"]):
            if env.casefold() not in known:
                rows.append((env, "Kubernetes", "", "", "", "", _ev(next(w["evidence"] for w in self.f["workloads"] if w["environment"] == env))))
        if not any(r[0].casefold() == self.p["production"].casefold() for r in rows):
            rows.append((self.p["production"], "", "", "", "", "", NONE))
        out += _table(["Environnement", "Hébergement", "Site / région", "Version déployée", "URL / DNS", "Criticité", "Preuve"], rows)
        if self.p["linux"] or self.p["windows"]:
            out += ["### 5.2 Fiches VM", ""]
            for m in self.d.machines:
                out += [f"**{m.name}**", "", *_table(["Champ", "Valeur"], [
                    ("Environnement", m.environment), ("Adresse IP / DNS", m.address), ("Hyperviseur / cluster", m.hypervisor), ("Site / zone", m.site),
                    ("OS et version", m.os), ("CPU / RAM", m.resources), ("Disques et montages", m.storage), ("Compte de service", m.service_account),
                    ("Services hébergés", _md_list(m.services)), ("Supervision", m.supervision), ("Sauvegarde", m.backup), ("Responsable", m.owner)])]
            if not self.d.machines:
                out += [f"Machines virtuelles : {MISSING}", ""]
        if self.p["kubernetes"]:
            out += ["### 5.3 Fiches Kubernetes", ""]
            for c in self.d.clusters:
                out += [f"**{c.name}**", "", *_table(["Champ", "Valeur"], [
                    ("Environnement", c.environment), ("Distribution", c.distribution), ("Version", c.version), ("Site / région", c.site),
                    ("Namespace", c.namespace), ("Registry", c.registry), ("CNI", c.cni), ("Ingress / Gateway", c.ingress),
                    ("StorageClass", c.storage_class), ("Gestion des secrets", c.secrets), ("Observabilité", c.observability), ("Équipe plateforme", c.owner)])]
            if not self.d.clusters:
                out += [f"Clusters : {MISSING}", ""]
        return out

    def prerequisites(self) -> list[str]:
        state = {"supported": "supportée", "eol": "**fin de support dépassée**", "approaching_eol": "fin de support proche",
                 "legacy_risk": "technologie ancienne", "unknown": "support à vérifier", "commercial": "licence commerciale, à vérifier"}
        commands = {"Java": "`java -version`", ".NET": "`dotnet --list-runtimes`", "Node.js": "`node --version`"}
        rows = [(v["technology"], f"`{v['version']}`" + (f" (aussi {', '.join(dict.fromkeys(v['targets']))})" if v.get("targets") else ""), state.get(v["status"], v["status"]) + (f" ({v['eol_date']})" if v["eol_date"] else ""),
                 commands.get(v["technology"], NONE), _ev(v["evidence_path"])) for v in self.f["versions"] if "$" not in str(v["version"])]
        out = ["### 6.1 Prérequis logiciels", "", *(_table(["Élément", "Version", "Support", "Contrôle", "Preuve"], rows) or [f"Versions : {MISSING}", ""])]
        res = [(w["name"], w["environment"] or "non précisé", w["resources"], w["replicas"] or w["autoscaling"] or "non précisé", ", ".join(w["volumes"]) or NONE,
                _ev(w["evidence"])) for w in self.apps]
        if res:
            out += ["### 6.2 Ressources déclarées", "", *_table(["Composant", "Environnement", "CPU / mémoire", "Réplicas", "Volumes", "Preuve"], res)]
        out += ["### 6.3 Comptes, droits et identités", ""]
        rows2 = [(a.name, a.usage, a.target, a.rights, a.authentication, a.owner, NONE) for a in self.d.accounts]
        known = {a.name for a in self.d.accounts}
        rows2 += [(w["service_account"], f"ServiceAccount de {w['name']}", "Kubernetes", "", "", "", _ev(w["evidence"])) for w in self.apps
                  if w["service_account"] and w["service_account"] not in known]
        out += _table(["Identité", "Usage", "Cible", "Droits", "Authentification", "Propriétaire", "Preuve"], rows2) or [f"Comptes techniques : {MISSING}", ""]
        return out

    def deployment(self) -> list[str]:
        dep, f = self.d.deployment, self.f
        out = ["### 7.1 Artefacts", ""]
        rows = [(a.name, a.version, a.format, a.repository, a.digest, a.pipeline, a.commit, NONE) for a in self.d.artifacts]
        for image, w in {i: w for w in reversed(self.apps) for i in w["images"]}.items():
            repo, _, digest = image.partition("@")
            base, sep, tag = repo.rpartition(":")
            named = bool(sep) and "/" not in tag
            name = base if named else repo
            rows.append((f"`{name}`", tag if named else NONE if digest else "**sans version**", "Image OCI", name.rpartition("/")[0], digest, "", "", _ev(w["evidence"])))
        if not rows:
            commit = (f["source"]["commit"] or "")[:8]
            rows = [(m["name"], m["version"], m.get("format") or {"java": "JAR / WAR", "dotnet": "Assemblage .NET"}.get(m["runtime"], ""), "", "", "", commit, _ev(m["evidence"])) for m in f["modules"]]
        out += _table(["Artefact", "Version", "Format", "Dépôt", "Empreinte", "Pipeline", "Commit / tag", "Preuve"], rows) or [f"Artefacts : {MISSING}", ""]
        if f["pipelines"]:
            out += [f"Chaînes de livraison du dépôt : {_md_list([p['path'] for p in f['pipelines']])}.", ""]
        out += _note("versions immuables, empreinte vérifiée, jamais `latest` en production.")
        out += ["### 7.2 Procédure de déploiement", "", f"La procédure à suivre est {self.ops('OPS-005')}. Elle couvre au moins ces points :", "",
                "- autorisation de changement, fenêtre, version cible et intégrité des artefacts ;",
                "- sauvegarde faite et retour arrière possible ;", "- configuration et schéma de données vérifiés ;",
                "- déploiement par le pipeline approuvé ;", "- contrôles de santé, tests de fumée, métriques, logs et alertes ;",
                "- version réellement en service consignée.", ""]
        strategies = ", ".join(dict.fromkeys(f"{w['name']} : {w['strategy']}" for w in self.apps if w["strategy"]))
        out += ["### 7.3 Stratégie et retour arrière", "", *_table(["Sujet", "Contenu"], [
            ("Stratégie", dep.strategy or strategies or self.said("exploitation.deploiement")), ("Impact", dep.impact or self.said("exploitation.interruption")),
            ("Durée", dep.duration), ("Critères de succès", dep.success_criteria), ("Critères de retour arrière", dep.rollback_criteria),
            ("Décideur du retour arrière", dep.rollback_decider), ("Procédure", self.ops("OPS-006"))])]
        out += ["### 7.4 Migrations de données", ""]
        for m in f["migrations"]:
            out.append(f"- {m['tool']} : {count(m['files'], 'fichier', 'fichiers')} dans `{m['folder']}`" if m["tool"] != "Entity Framework Core" else f"- {m['tool']} : migrations dans `{m['folder']}`")
        if f["startup_migrations"]:
            out.append(f"- Jouées par l'application à son démarrage ({_md_list(f['startup_migrations'][:3])}) : son compte peut modifier le schéma, et une migration en échec l'empêche de démarrer.")
        out += [""] if f["migrations"] or f["startup_migrations"] else []
        out += [f"{_line(dep.data_migrations)}" if dep.data_migrations else f"{'Moment, ordre et retour arrière des migrations' if f['migrations'] else 'Migrations'} : {MISSING}" if engines(f) else "Aucune base détectée.", ""]
        out += _note("revenir à la version applicative précédente n'annule pas une migration de données. Les deux retours arrière se préparent séparément.")
        return out

    def configuration(self) -> list[str]:
        out = ["### 8.1 Inventaire des paramètres", ""]
        said = {p.name: p for p in self.d.parameters}
        vault = {s.name: s for s in self.d.secrets}
        rows = []
        for p in self.f["parameters"]:
            x = said.pop(p["name"], None)
            secret = p["sensitive"] or bool(x and x.sensitive)
            ref = vault.get(p["name"])
            value = ((ref.vault_ref if ref else None) or p["origin"] if secret and (ref or p["origin"].startswith("Secret")) else "" if secret
                     else (x and x.value) or _parameter_value(p))
            rows.append((f"`{p['name']}`", (x.description if x else None) or p["origin"], _yes(x.required if x and x.required is not None else p.get("required")) or NONE,
                         value, "Oui" if secret else "Non", _yes(x.restart if x else None) or NONE, _ev(p["evidence"])))
        rows += [(f"`{x.name}`", x.description, _yes(x.required) or NONE, x.value, _yes(x.sensitive) or "Non", _yes(x.restart) or NONE, NONE) for x in said.values()]
        out += _table(["Paramètre", "Description ou origine", "Obligatoire", "Valeur ou référence", "Sensible", "Redémarrage requis", "Preuve"], rows) \
            or [f"Paramètres : {MISSING}", ""]
        out += ["### 8.2 Gestion des secrets", ""]
        out += _table(["Secret", "Référence dans le coffre", "Propriétaire", "Consommateurs", "Rotation"],
                      [(s.name, s.vault_ref, s.owner, s.consumers, s.rotation) for s in self.d.secrets])
        if not self.d.secrets:
            out += [self.said("securite.secrets") or f"Coffre, propriétaires et rotation : {MISSING}", ""]
        out += [f"Rotation : {self.ops('OPS-019')}.", "", *_note("aucun secret dans Git, les images, les logs, les tickets ni ce dossier.")]
        out += ["### 8.3 Certificats", ""]
        out += _table(["Certificat", "Usage", "Emplacement", "Émetteur", "Échéance", "Alerte", "Responsable", "Renouvellement"],
                      [(c.name, c.usage, c.location, c.issuer, _fr(c.expires), c.alert, c.owner, c.renewal or self.ops("OPS-012")) for c in self.d.certificates]) \
            or [f"Certificats et échéances : {MISSING}", ""]
        return out

    def lifecycle(self) -> list[str]:
        rows = [(w["name"], w["environment"] or "non précisé", *(w["probes"].get(x) or "**absente**" for x in ("démarrage", "disponibilité", "vivacité")),
                 f"{w['grace']} s" if w["grace"] is not None else "30 s (défaut Kubernetes)", "Oui" if w["pre_stop"] else "Non", _ev(w["evidence"]))
                for w in self.apps if w["kind"] not in ("Job", "CronJob")]
        out = [f"- Démarrage : {self.ops('OPS-001')}", f"- Arrêt : {self.ops('OPS-002')}", f"- Redémarrage : {self.ops('OPS-003')}",
               f"- Contrôle de disponibilité : {self.ops('OPS-004')}", ""]
        order = [w["name"] for w in self.f["workloads"] if w["role"] in ("database", "broker")]
        if order:
            out += [f"À vérifier avant de démarrer l'application : {_md_list(list(dict.fromkeys(order)))}.", ""]
        if rows:
            out += ["### Contrôles de santé et arrêt gracieux déclarés", ""]
            out += _table(["Composant", "Environnement", "Sonde de démarrage", "Sonde de disponibilité", "Sonde de vivacité", "Délai d'arrêt", "preStop", "Preuve"], rows)
        elif self.f["health"]:
            out += _table(["Point de contrôle", "Servi", "Preuve"], [
                (f"`{h['path']}`", "**en développement seulement**" if h.get("development_only") else "Oui", _ev(h["evidence"])) for h in self.f["health"]])
        out += _note("un redémarrage ne remplace pas un diagnostic ; pas d'arrêt forcé hors procédure d'urgence.")
        return out + self.reading("Comportement au démarrage, à l'arrêt et en surveillance, lu dans le code", self.notes("operation"))

    # --- Rubriques par plateforme -----------------------------------------------------------------
    def _service(self, runtime: str) -> str:
        names = [c["service"] for c in self.comps if c["service"] and (not c["runtime"] or runtime.lower() in str(c["runtime"]).lower())]
        return names[0] if len(names) == 1 else "<service>"

    def java_linux(self) -> list[str]:
        s = self._service("Java")
        return ["### 10.1 Service systemd", "", *_code("bash", "# État et journaux (lecture seule)", f"systemctl status {s}", f"journalctl -u {s} --since \"1 hour ago\"",
                "ss -lntp", "", "# Action soumise à autorisation", f"sudo systemctl restart {s}"),
                "### 10.2 Diagnostic JVM", "", *_code("bash", "# Même utilisateur que la JVM : jcmd refuse tout autre compte", "sudo -u <compte> jcmd -l",
                "sudo -u <compte> jcmd <pid> VM.flags", "sudo -u <compte> jcmd <pid> GC.heap_info", "sudo -u <compte> jcmd <pid> Thread.print",
                "sudo -u <compte> jcmd <pid> JFR.start name=incident settings=profile duration=5m filename=/var/lib/<application>/diagnostics/incident.jfr"),
                "- Avec `PrivateTmp=true`, `/tmp` et `/var/tmp` sont propres au service et effacés à son arrêt : écrivez les enregistrements ailleurs, "
                "dans un répertoire autorisé à l'écriture.", "- Selon la version du JDK, `PrivateTmp` peut aussi empêcher `jcmd` de joindre la JVM : testez-le avant un incident.",
                "- Un dump mémoire peut contenir des données personnelles : vérifiez l'espace disque et suivez la procédure de transfert.", ""]

    def dotnet_linux(self) -> list[str]:
        s = self._service(".NET")
        return ["### 11.1 Publication", "", f"Mode de publication (framework-dependent, self-contained ou Native AOT) : {MISSING}", "",
                "### 11.2 Service systemd", "", *_code("bash", "# Lecture seule", "dotnet --list-runtimes", f"systemctl status {s}", f"journalctl -u {s} --since \"1 hour ago\"",
                "ss -lntp", "", "# Action soumise à autorisation", f"sudo systemctl restart {s}"),
                "### 11.3 Diagnostic .NET", "", *_code("bash", "# Même utilisateur que le processus", "sudo -u <compte> dotnet-counters monitor --process-id <pid>",
                "sudo -u <compte> dotnet-trace collect --process-id <pid> --duration 00:00:30", "sudo -u <compte> dotnet-dump collect --process-id <pid>"),
                "- Ces outils passent par un socket placé dans `/tmp`. Avec `PrivateTmp=true` dans l'unité systemd, ils ne le voient pas depuis une session ordinaire : "
                "prévoyez un accès testé, par exemple `DOTNET_DiagnosticPorts`.", "- Un dump suspend le processus et peut contenir des données personnelles.", ""]

    def windows(self) -> list[str]:
        out = ["### 12.1 Informations communes", "", *_code("powershell", "Get-NetTCPConnection -State Listen", "Get-WinEvent -LogName Application -MaxEvents 100")]
        if "java" in self.p["runtimes"]:
            s = self._service("Java")
            out += ["### 12.2 Java sous Windows", "", *_code("powershell", f'Get-Service -Name "{s}"', "", "# Action soumise à autorisation", f'Restart-Service -Name "{s}"')]
        if "dotnet" in self.p["runtimes"]:
            s = self._service(".NET")
            out += ["### 12.3 .NET sous Windows", ""]
            out += _code("powershell", "Import-Module WebAdministration", "Get-Website", 'Get-WebAppPoolState -Name "<pool>"', "", "# Action soumise à autorisation",
                         'Restart-WebAppPool -Name "<pool>"') if self.p["iis"] else _code(
                "powershell", f'Get-Service -Name "{s}"', "", "# Action soumise à autorisation", f'Restart-Service -Name "{s}"')
        return out + _note("évaluer les sessions et traitements en cours avant de recycler un pool ou de redémarrer un service.")

    def kubernetes(self) -> list[str]:
        out = [f"Cluster on-premise ou managé dans le cloud : {MISSING}", ""] if self.p["hosting"] == ["kubernetes"] else []
        if self.f["workloads"]:
            out += ["### 13.1 Ressources", "", *_table(["Ressource", "Composant", "Environnement", "Namespace", "Image", "Réplicas", "Secrets et ConfigMaps", "Preuve"], [
                (w["kind"], w["name"], w["environment"] or "non précisé", w["namespace"], ", ".join(f"`{i}`" for i in w["images"]),
                 w["autoscaling"] or w["replicas"] or "non précisé", _md_list([*w["secrets"], *w["configs"]]) or NONE, _ev(w["evidence"])) for w in self.f["workloads"]])]
            out += [f"NetworkPolicy : {count(len(self.f['network_policies']), 'trouvée', 'trouvées')} dans le dépôt." if self.f["network_policies"]
                    else "NetworkPolicy : aucune dans le dépôt.", ""]
        apps = list({w["name"]: w for w in self.apps if w["kind"] in ("Deployment", "Rollout")}.values())
        app = apps[0]["name"] if len(apps) == 1 else "<composant>"
        spaces = {c.namespace for c in self.d.clusters if c.namespace} or {w["namespace"] for w in self.apps if w["namespace"]}
        ns = next(iter(spaces)) if len(spaces) == 1 else "<namespace>"
        out += ["### 13.2 Commandes de diagnostic", "", *_code("bash", "# Vérifier la cible avant toute action", "kubectl config current-context",
                f"kubectl get pods -n {ns} -o wide", f"kubectl get deploy,sts,svc,ingress -n {ns}", f"kubectl describe pod <pod> -n {ns}",
                f"kubectl get events -n {ns} --sort-by=.metadata.creationTimestamp", f"kubectl logs <pod> -n {ns} --since=30m",
                f"kubectl logs <pod> -n {ns} --previous", f"kubectl top pods -n {ns}"),
                "### 13.3 Déploiement et retour arrière", "", *_code("bash", f"kubectl rollout status deployment/{app} -n {ns}", f"kubectl rollout history deployment/{app} -n {ns}",
                "", "# Action soumise à autorisation, voir OPS-006", f"kubectl rollout undo deployment/{app} -n {ns}")]
        tools = [x for x in self.f["deployment_files"] if x["kind"] == "helm_chart"]
        if tools:
            out += [f"Chartes Helm du dépôt : {_md_list([x['path'] for x in tools])}. Le retour arrière passe alors par `helm rollback`, pas par `kubectl rollout undo`.", ""]
        out += ["Si un contrôleur GitOps pilote le cluster, il annule toute modification manuelle : le retour arrière se fait dans le dépôt déclaratif.", ""]
        if "java" in self.p["runtimes"]:
            out += ["### 13.6 Java en conteneur", "", "- La limite mémoire doit couvrir le heap, le metaspace, les piles de threads, les buffers directs et les agents.",
                    "- `OOMKilled` vient du conteneur, `OutOfMemoryError` de la JVM : le diagnostic diffère.", f"- Réglages retenus : {MISSING}", ""]
        if "dotnet" in self.p["runtimes"]:
            out += ["### 13.7 .NET en conteneur", "", "- Vérifiez le mode GC et sa limite de heap au regard de la limite mémoire du conteneur.",
                    "- Les images officielles écoutent sur le port 8080 depuis .NET 8, et non plus 80.", f"- Réglages retenus : {MISSING}", ""]
        if self.p["cloud"]:
            out += ["### 13.8 Cloud managé", "", *_table(["Sujet", "Contenu"], [(x, "") for x in (
                "Compte, abonnement ou projet", "Région et zones", "Répartition des responsabilités", "IAM et identités managées", "Réseau et points de sortie",
                "Quotas et alertes budgétaires", "Escalade fournisseur")])]
        return out

    # --- Exploitation et résilience ---------------------------------------------------------------
    def monitoring(self) -> list[str]:
        m = self.d.monitoring
        out = ["### 14.1 Niveaux de supervision", "", *_table(["Niveau", "Indicateurs attendus"], [
            ("Infrastructure", "CPU, mémoire, disque, réseau, disponibilité des hôtes"), ("Runtime", "Heap, GC, threads, exceptions, pools"),
            ("Applicatif", "Disponibilité, latence, taux d'erreurs, saturation"), ("Métier", "Volumes, rejets, retards, files d'attente")])]
        rules = {a.id: a for a in m.alerts}
        rows = []
        for a in ALERTS:
            x = rules.pop(a.id, None)
            if a.id in self.q["applicable"]["alerts"] or x:
                rows.append((a.id, (x.metric if x else None) or a.metric, *((x.warning, x.critical, x.duration, x.recipient, x.procedure) if x else [""] * 5)))
        rows += [(x.id, x.metric, x.warning, x.critical, x.duration, x.recipient, x.procedure) for x in rules.values()]
        out += ["### 14.2 Catalogue des alertes", "", *_table(["ID", "Indicateur", "Seuil warning", "Seuil critique", "Durée", "Destinataire", "Procédure"], rows)]
        out += _note("un seuil vient des tests de charge et des SLO de l'application, jamais d'un exemple recopié.")
        out += ["### 14.3 Tableaux de bord", "", *(_table(["Vue", "Lien"], [(x.name, x.url) for x in m.dashboards]) or [f"Tableaux de bord : {MISSING}", ""])]
        out += ["### 14.4 Logs et traces", "", *_table(["Sujet", "Contenu"], [
            ("Emplacement", m.logs.location), ("Recherche", m.logs.search), ("Rétention", m.logs.retention), ("Format", m.logs.format), ("Traces distribuées", m.traces)])]
        seen = []
        for key, label in (("logs", "Journaux structurés"), ("traces", "Traces distribuées")):
            by: dict[str, list[str]] = {}
            for a in self.f["observed"]:
                if a.get(key):
                    by.setdefault(a[key], []).append(a["service"])
            if by:
                refs = list(by)
                seen.append((label, ", ".join(n for names in by.values() for n in names),
                             ", ".join(map(_ev, refs[:2])) + (f" et {count(len(refs) - 2, 'autre')}" if len(refs) > 2 else "")))
        ways: dict[tuple[str, str], list[str]] = {}
        for a in self.f["observed"]:
            if a["exposure"].get("ways"):
                ways.setdefault((", ".join(a["exposure"]["ways"]), next(iter(a["exposure"]["evidence"]), "")), []).append(a["service"])
        seen += [(f"Métriques, {how}", ", ".join(names), _ev(ref)) for (how, ref), names in ways.items()]
        if seen:
            out += ["Ce que le code émet déjà. Où cela arrive, et combien de temps c'est gardé, reste à dire.", "", *_table(["Signal", "Applications", "Preuve"], seen)]
        return out

    def continuity(self) -> list[str]:
        c = self.d.continuity
        reply = self.said("exploitation.reprise")
        out = ["### 15.1 Périmètre des sauvegardes", ""]
        rows = [(b.element, b.scope, b.frequency, b.retention, b.location, b.owner) for b in c.backups]
        if not rows:
            rows = [(x["name"], "", "", "", "", "") for x in engines(self.f)]
        out += _table(["Élément", "Périmètre", "Fréquence", "Rétention", "Emplacement", "Responsable"], rows) or [f"Sauvegardes : {MISSING}", ""]
        out += ["### 15.2 Objectifs de reprise", "", *_table(["Indicateur", "Définition", "Objectif approuvé"], [
            ("RTO", "Durée maximale de rétablissement", c.rto), ("RPO", "Perte maximale de données", c.rpo), ("MTPD", "Durée d'interruption inacceptable", c.mtpd)])]
        if reply:
            out += [f"Réponse déjà donnée sur la reprise : {reply}.", ""]
        out += ["### 15.3 Restauration", "", f"Procédures : {self.ops('OPS-013')} ; {self.ops('OPS-014')} ; {self.ops('OPS-020')}.", "", "### 15.4 Tests", ""]
        result = {"reussi": "Réussi", "partiel": "Partiel", "echec": "Échec"}
        out += _table(["Type", "Date", "Périmètre", "Résultat", "Durée réelle", "Écarts et actions"], [
            ("Restauration" if t.kind == "restauration" else "PRA", _fr(t.date), t.scope, result[t.result], t.duration, t.gaps or NONE)
            for t in sorted(c.tests, key=lambda t: t.date, reverse=True)]) or [f"Tests de restauration : {MISSING}", ""]
        return out

    def incidents(self) -> list[str]:
        covered = {s.scenario: s for s in self.d.incidents if s.scenario}
        out = ["### 16.1 Couverture des scénarios", "", *_table(["Scénario", "Fiche"], [
            (i.title, s.id + ("" if s.documented else " (incomplète)") if (s := covered.get(i.key))
             else "brouillon à relire et tester (16.5)" if i.key in self.drafts.get("incidents", {}) else "")
            for i in INCIDENTS if i.key in self.q["applicable"]["incidents"]])]
        titles = {i.key: i.title for i in INCIDENTS}
        if self.d.incidents:
            out += ["### 16.2 Fiches", ""]
        for s in self.d.incidents:
            out += [f"**{s.id} : {_line(s.title or titles.get(s.scenario or '', 'incident'))}**", "", *_table(["Rubrique", "Contenu"], [
                ("Gravité", s.severity), ("Impact", s.impact), ("Détection", s.detection), *([("Prérequis", s.prerequisites)] if s.prerequisites else []),
                ("Diagnostic", " ; ".join(f"{n}. {x}" for n, x in enumerate(s.diagnosis, 1))), ("Causes probables", " ; ".join(s.causes)),
                ("Remédiation", " ; ".join(f"{n}. {x}" for n, x in enumerate(s.remediation, 1))), ("Vérification", s.check), ("Escalade", s.escalation),
                *([("Retour arrière", s.rollback)] if s.rollback else [])])]
        out += ["### 16.3 À collecter avant l'escalade", "", "- horodatage avec fuseau, environnement, composant et version ;", "- symptômes, impact et périmètre ;",
                "- logs, métriques et traces de la période, identifiant de corrélation ;", "- changements récents, commandes exécutées et résultats.", "",
                *_note("ni dump, ni configuration sensible, ni donnée personnelle dans un ticket.")]
        # Un flux n'intéresse l'astreinte que par ce qui arrive quand il échoue.
        flows = [n.model_copy(update={"statement": n.errors}) for n in self.notes("flow") if n.errors and not n.errors.casefold().startswith("aucune erreur")]
        return self.told("Ce qui peut casser", "fragilites") + out + self.reading("16.4 Comportement en erreur, lu dans le code", [*self.notes("error"), *flows]) + self.draft_incidents(titles)

    def _draft_intro(self, notes: list[CodeNote]) -> list[str]:
        return [notes_banner(notes), "", "Un brouillon n'a été ni relu ni joué. Il ne compte pas dans la note et ne lève aucun point bloquant. "
                f"Pour l'adopter, une personne le recopie de `{DRAFTS_FILENAME}` dans `myarchitec.dex.yml`, le corrige et le teste.", ""]

    def _draft_steps(self, note: CodeNote) -> list[str]:
        shell = "powershell" if self.p["windows"] and not self.p["linux"] else "bash"
        out: list[str] = []
        for n, (action, command) in enumerate(map(step_parts, note.steps), 1):
            out += [f"**Étape {n}.** {_line(action)}", "", *(_code(shell, command) if command else [])]
        return out

    def draft_incidents(self, titles: dict[str, str]) -> list[str]:
        found = self.drafts.get("incidents") or {}
        if not found:
            return []
        out = ["### 16.5 Brouillons de fiches", "", *self._draft_intro(list(found.values()))]
        for key, note in found.items():
            out += [f"**Brouillon : {titles[key]}**", "", _line(note.statement), "", *self._draft_steps(note), f"**Retour à la normale :** {_line(note.postconditions)}", "",
                    f"Lu dans {', '.join(f'`{e}`' for e in note.evidence)}.", ""]
        return out

    def draft_procedures(self, titles: dict[str, str]) -> list[str]:
        found = self.drafts.get("procedures") or {}
        if not found:
            return []
        out = ["### Brouillons de procédures", "", *self._draft_intro(list(found.values()))]
        for ident, note in sorted(found.items()):
            out += [f"**{ident} : {titles[ident]} (brouillon)**", "", _line(note.statement), ""]
            out += [f"**Avant de commencer :** {_line(note.preconditions)}", ""] if note.preconditions else []
            out += [*self._draft_steps(note), f"**Contrôle de réussite :** {_line(note.postconditions)}", "", f"**En cas d'échec :** {_line(note.errors)}", "",
                    f"Lu dans {', '.join(f'`{e}`' for e in note.evidence)}.", ""]
        return out

    def told(self, title: str, chapter: str) -> list[str]:
        """Chapitre du récit utile à l'exploitation ; sans récit, rien."""
        raw = self.k.get("story")
        story = Story.model_validate(raw) if raw else None
        body = render_chapter(story, chapter, stale=set(self.k.get("outdated_evidence") or []), diagrams=False) if story else []
        return [f"### {title}", "", story_banner(story), "", *body] if story and body else []

    def notes(self, kind: str) -> list[CodeNote]:
        return [n for x in self.k.get("code_notes") or [] if (n := CodeNote.model_validate(x)).kind == kind]

    def reading(self, title: str, notes: list[CodeNote]) -> list[str]:
        """Lectures du code par un LLM. Elles aident au diagnostic, mais ne remplissent aucun champ et ne changent pas la note."""
        return [f"### {title}", "", notes_banner(notes), "", *notes_table(notes)] if notes else []

    def asynchronous(self) -> list[str]:
        rows = [(b.name, b.type, b.schedule, b.duration, b.volume, b.dependencies, b.owner, b.replay, NONE) for b in self.d.batches]
        known = {b.name.casefold() for b in self.d.batches}
        rows += [(j["name"], j["kind"].replace("_", " "), j["schedule"], "", "", "", "", "", _ev(j["evidence"])) for j in self.f["jobs"] if str(j["name"]).casefold() not in known]
        out = ["### 17.1 Catalogue des traitements", "", *(_table(["Traitement", "Type", "Planification", "Durée nominale", "Volumétrie", "Dépendances", "Propriétaire",
               "Rejeu", "Preuve"], rows) or ["Aucun traitement planifié trouvé dans le code.", ""])]
        if self.f["topics"]:
            merged: dict[str, dict[str, list[str]]] = {}
            for t in self.f["topics"]:
                row = merged.setdefault(t["topic"], {"produces": [], "consumes": [], "groups": [], "evidence": []})
                row[t["kind"]].append(t["service"])
                row["groups"] += t["groups"]
                row["evidence"].append(t["evidence"])
            out += ["### 17.2 Topics Kafka", "", *_table(["Topic", "Producteurs", "Consommateurs", "Groupes", "Lag nominal", "DLQ et rejeu", "Preuve"], [
                (f"`{n}`", ", ".join(dict.fromkeys(r["produces"])) or "hors dépôt", ", ".join(dict.fromkeys(r["consumes"])) or "hors dépôt",
                 ", ".join(dict.fromkeys(r["groups"])) or NONE, "", "", _ev(r["evidence"][0])) for n, r in sorted(merged.items())])]
        elif self.f["brokers"]:
            out += [f"Messagerie détectée : {', '.join(b['name'] for b in self.f['brokers'])}. Files, reprise et rejeu : {MISSING}", ""]
        out += [f"Procédures : {self.ops('OPS-011')} ; {self.ops('OPS-016')} ; {self.ops('OPS-017')}.", "",
                *_note("un reset d'offset, une purge ou un rejeu s'autorise explicitement, après analyse des effets métier.")]
        return out

    def security(self) -> list[str]:
        out = ["Le dossier renvoie aux procédures de sécurité, il ne les recopie pas.", "", f"- Rotation des secrets : {self.ops('OPS-019')}",
               f"- Renouvellement des certificats : {self.ops('OPS-012')}", f"- Équipe sécurité : {_line(self.d.identity.security_team or MISSING)}"]
        for topic, label in (("securite.dependances", "Vulnérabilités des dépendances"), ("securite.journalisation", "Journalisation des accès"), ("securite.reseau", "Exposition réseau")):
            out.append(f"- {label} : {self.said(topic) or MISSING}")
        old = [v for v in self.f["versions"] if v["status"] in ("eol", "approaching_eol")]
        out += [f"- {v['technology']} `{v['version']}` : fin de support le {v['eol_date']} (`{v['evidence_path']}`)" for v in old]
        return [*out, "", *self.reading("Contrôles d'accès, lus dans le code", self.notes("security"))]

    def changes(self) -> list[str]:
        return ["Chaque changement a une fiche : référence, versions source et cible, fenêtre, risque, sauvegarde, contrôles de succès et retour arrière.", "",
                f"- Critères de retour arrière : {_line(self.d.deployment.rollback_criteria or MISSING)}", f"- Décideur : {_line(self.d.deployment.rollback_decider or MISSING)}",
                f"- Procédure : {self.ops('OPS-006')}", ""]

    def raci(self) -> list[str]:
        if self.d.raci:
            return _table(["Activité", *RACI_ROLES], [(r.activity, *(r.roles.get(x) or NONE for x in RACI_ROLES)) for r in self.d.raci])
        return ["Répartition proposée, à confirmer dans `raci`. Chaque activité a un seul responsable final (A).", "",
                *_table(["Activité", *RACI_ROLES], [(a, *(x or NONE for x in letters)) for a, letters in RACI_DEFAULT])]

    def _sheet(self, s: ProcedureSheet, title: str, priority: str) -> list[str]:
        out = [f"### {s.id} : {_line(s.title or title)}", ""]
        out += _table(["Champ", "Valeur"], [("Criticité", priority), ("Rôle autorisé", s.role), ("Environnement", s.environment or self.p["production"]),
                      *([("Version", s.version)] if s.version else []), ("Dernier test", _fr(s.tested_on)),
                      *([("Objectif", s.objective)] if s.objective else []), *([("Mode opératoire", s.reference)] if s.reference else [])])
        for label, values in (("Préconditions", s.preconditions), ("Risques et précautions", s.risks)):
            if values:
                out += [f"**{label}**", "", *(f"- {_line(v)}" for v in values), ""]
        for n, step in enumerate(s.steps, 1):
            out += [f"**Étape {n}.** {_line(step.action or 'Exécuter la commande')}", ""]
            if step.command:
                out += _code("powershell" if self.p["windows"] and not self.p["linux"] else "bash", *step.command.splitlines())
            if step.expected:
                out += [f"Résultat attendu : {_line(step.expected)}", ""]
        if s.success or not s.reference:
            out += [f"**Contrôle de réussite :** {_line(s.success or MISSING)}", "", f"**En cas d'échec :** {_line(s.on_failure or MISSING)}", ""]
        return out

    def procedures(self) -> list[str]:
        rows = []
        for p in PROCEDURES:
            s = self.sheets.get(p.id)
            if p.id in self.waived:
                state = f"Sans objet : {self.waived[p.id].reason}"
            elif s:
                state = f"Incomplète : {', '.join(s.gaps)}" if s.gaps else f"Testée le {_fr(s.tested_on)}" if s.tested_on else "Rédigée, non testée"
            elif p.id not in self.q["applicable"]["procedures"]:
                state = "Sans objet : aucun flux asynchrone trouvé"
            else:
                state = "Brouillon à relire et tester" if p.id in self.drafts.get("procedures", {}) else "**À rédiger**"
            rows.append((p.id, p.title, p.priority, state))
        out = _table(["ID", "Procédure", "Priorité", "État"], rows)
        out += ["Une procédure absente est signalée, jamais inventée : le dépôt ne dit pas comment l'exploitation doit agir.", ""]
        info = {p.id: p for p in PROCEDURES}
        for s in sorted(self.d.procedures, key=lambda s: s.id):
            out += self._sheet(s, info[s.id].title if s.id in info else "Procédure", info[s.id].priority if s.id in info else "Propre à l'application")
        return out + self.draft_procedures({p.id: p.title for p in PROCEDURES})

    def quality(self) -> list[str]:
        q = self.q
        out = ["### 22.1 Note de conformité", "", f"**{q['score']:.1f} %".replace(".", ",") + f", {q['level'].lower()}.** Verdict : **{q['verdict']}**.", "",
               "La note compte les informations propres à l'application. Les rappels du standard ne rapportent aucun point.", ""]
        out += _table(["Critère", "Pondération", "Éléments présents", "Points", "Manquants"], [
            (g["label"], f"{g['weight']} %", f"{g['done']} sur {g['expected']}", f"{g['points']:.1f}".replace(".", ","),
             (", ".join(g["missing"][:4]) + (f" et {count(len(g['missing']) - 4, 'autre')}" if len(g["missing"]) > 4 else "")) or NONE) for g in q["grid"]])
        out += ["### 22.2 Non-conformités bloquantes", "", *([f"- {_line(x)}" for x in q["blocking"]] or ["Aucune."]), ""]
        if q["reserves"]:
            out += ["### 22.3 Réserves et dérogations", "", *(f"- {_line(x)}" for x in q["reserves"]), ""]
        done = {c["key"]: not c["missing"] for c in q["grid"]}
        gone = {x for g in q["grid"] for x in g["missing"]}
        boxes = [("Identité, criticité, responsables et contacts", done["architecture"]), ("Composants, environnements et prérequis", done["inventaire"]),
                 ("Déploiement et retour arrière", done["deploiement"]), ("Démarrage, arrêt et redémarrage", done["demarrage"]),
                 ("Configuration, secrets et certificats", done["configuration"]), ("Supervision, logs et alertes", done["supervision"]),
                 ("Procédures et fiches d'incident", done["incidents"]), ("Sauvegarde et restauration testées", done["sauvegarde"]),
                 ("RTO, RPO et MTPD approuvés", not {"RTO", "RPO", "MTPD"} & gone), ("Sécurité et habilitations", done["securite"]),
                 ("Document relu et validé", done["gouvernance"]), ("Aucune non-conformité bloquante", not q["blocking"])]
        out += ["### 22.4 Liste de contrôle de mise en production", "", *(f"- {'☑' if ok else '☐'} {label}" for label, ok in boxes), "",
                f"Prêt pour la mise en production : **{'oui' if q['ready'] else 'non'}**. Il faut au moins 80 %, aucun point bloquant et les quatre validations signées.", ""]
        return out

    def lifecycle_doc(self) -> list[str]:
        out = [f"Les données déclarées sont dans `{self.k['input_file'] or 'myarchitec.dex.yml'}`, à versionner à la racine du dépôt. Régénérez le dossier avec `myarchitec dex` ; "
               "`--fail-on-blocking` arrête une chaîne CI s'il reste un point bloquant.", "",
               "À mettre à jour à chaque version, changement d'infrastructure, nouveau flux, incident majeur ou exercice PRA, et au moins une fois par an.", ""]
        if self.f["limits"]:
            out += ["### Limites de lecture", "", *(f"- {_line(x)}" for x in self.f["limits"]), ""]
        return out

    def references(self) -> list[str]:
        links = [("Standard", f"{STANDARD_REF} v{STANDARD_VERSION}")]
        if self.p["kubernetes"]:
            links += [("Kubernetes, sondes", "https://kubernetes.io/docs/concepts/configuration/liveness-readiness-startup-probes/"),
                      ("Kubernetes, ressources", "https://kubernetes.io/docs/concepts/configuration/manage-resources-containers/")]
        links += [("Java", "https://docs.oracle.com/en/java/")] if "java" in self.p["runtimes"] else []
        links += [(".NET, diagnostic", "https://learn.microsoft.com/dotnet/core/diagnostics/")] if "dotnet" in self.p["runtimes"] else []
        return _table(["Sujet", "Référence"], [*links, ("OpenTelemetry", "https://opentelemetry.io/docs/"), ("ANSSI", "https://cyber.gouv.fr/")])


def render_dex_markdown(k: dict[str, Any], d: DexInput, f: dict[str, Any], today: date, *, on_call_first: bool = False) -> str:
    """Le dossier complet ; ``on_call_first`` place la fiche d'astreinte en tête, pour l'écran.

    Écrit dans ``k["quality"]`` le nombre de champs vides : ``missing_fields`` en tout, ``deferred_fields`` reportés en annexe D.
    """
    doc = _Doc(k, d, f, today)
    on = {s["number"]: s["active"] for s in k["profile"]["sections"]}
    q = k["quality"]
    sections: list[tuple[str, list[str]]] = [
        ("1. Objet", doc.purpose()), ("2. Périmètre", doc.scope()), ("3. Identification, gouvernance et contacts", doc.identity()),
        ("4. Présentation fonctionnelle et architecture", doc.architecture()), ("5. Environnements et infrastructures", doc.environments()),
        ("6. Prérequis d'exploitation", doc.prerequisites()), ("7. Installation et déploiement", doc.deployment()),
        ("8. Configuration applicative", doc.configuration()), ("9. Démarrage, arrêt et redémarrage", doc.lifecycle()),
        *([("10. Exploitation Java sur Linux", doc.java_linux())] if on[10] else []), *([("11. Exploitation .NET sur Linux", doc.dotnet_linux())] if on[11] else []),
        *([("12. Exploitation sur Windows Server", doc.windows())] if on[12] else []), *([("13. Exploitation Kubernetes", doc.kubernetes())] if on[13] else []),
        ("14. Supervision et observabilité", doc.monitoring()), ("15. Sauvegarde, restauration et continuité", doc.continuity()),
        ("16. Gestion des incidents et diagnostic", doc.incidents()), *([("17. Traitements batch, Kafka et flux asynchrones", doc.asynchronous())] if on[17] else []),
        ("18. Sécurité opérationnelle", doc.security()), ("19. Gestion des changements", doc.changes()), ("20. Matrice de responsabilités (RACI)", doc.raci()),
        ("21. Procédures opérationnelles", doc.procedures()), ("22. Conformité et qualité du dossier", doc.quality()),
        ("23. Cycle de vie du dossier", doc.lifecycle_doc()), ("24. Références techniques", doc.references()),
    ]
    deferred: list[tuple[str, list[str], int]] = []
    lightened = []
    for title, body in sections:
        if title.startswith(("2.", "21.", "22.")):  # légende, états des procédures et note : rien à reporter
            lightened.append((title, body))
            continue
        text, found = defer(title, body)
        lightened.append((title, text))
        deferred += found
    later = sum(n for _w, _f, n in deferred)
    q["deferred_fields"] = later
    q["missing_fields"] = later + sum(x.count(MISSING) for title, body in lightened if not title.startswith("2.") for x in body)
    sections = [("À compléter avant la production", doc.first()), *lightened]
    sheet = ("Annexe A. Fiche d'astreinte", doc.on_call())
    sections = [sections[0], sheet, *sections[1:]] if on_call_first else [*sections, sheet]
    sections += [("Annexe B. Diagnostic rapide", _table(["Symptôme", "Premier contrôle", "Source d'information", "Escalade"], [
        r[:4] for r in QUICK_DIAGNOSIS if not r[4] or k["profile"][r[4]]])),
        ("Annexe C. Règles pour les commandes en production", [*(f"- {x}" for x in COMMAND_RULES), ""])]
    if deferred:
        sections.append((ANNEX, ["Champs vides retirés du texte. Ils complètent les points de la liste placée en tête du dossier, ou améliorent le dossier sans bloquer la production.", "",
                                 *_table(["Rubrique", "Champs", "Nombre"], [(w, " ; ".join(f), str(n)) for w, f, n in deferred])]))
    commit = k["source"]["commit"]
    lines = [f"# Dossier d'exploitation : {k['project_name']}", "",
             f"_{STANDARD_REF} v{STANDARD_VERSION}, statut {STATUS[q['status']].lower()}, généré le {k['generated_at']}"
             + (f" au commit {commit[:8]}" if commit else "") + "._", ""]
    for title, body in sections:
        lines += [f"## {title}", "", *body]
    return redact_text("\n".join(lines).rstrip() + "\n", code_context=True).text
