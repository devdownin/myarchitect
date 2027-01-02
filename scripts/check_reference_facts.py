#!/usr/bin/env python3
"""Vérifie, sur trois dépôts publics figés, que les documents disent toujours ce que dit le code.

L'audit de décembre 2026 a relevé dix erreurs de fond dans les documents (une base partagée qui ne l'est pas, des liens
manquants, un ordre d'étapes inversé). Chacune a été lue dans le code, puis corrigée. Ce contrôle les relit à chaque version,
avec les risques et les points de structure du même audit, que tous les schémas montrent les mêmes blocs et que chaque
citation mène à une ligne qui existe.

    python scripts/check_reference_facts.py                  # clone, analyse et vérifie les trois dépôts
    python scripts/check_reference_facts.py --repos DOSSIER  # clones déjà faits, rangés par nom
    python scripts/check_reference_facts.py --out DOSSIER --keep  # documents déjà produits, sans nouvelle analyse
"""
from __future__ import annotations

import argparse
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import cached_property
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from typing import Any

REPOS = {
    "eShop": ("https://github.com/dotnet/eShop", "f75cb1d7f56b6a65dbe0eb578a3e8317a542d6bd"),
    "petclinic": ("https://github.com/spring-petclinic/spring-petclinic-microservices", "0c39b29a45925503fabdffa810e25ca330b21f17"),
    "KafkaExplorer": ("https://github.com/devdownin/kafkaexplorer", "6b082930f98db42b86f753f337f150429de0ebe3"),
}
CITATION = re.compile(r"`([\w./@-]+\.\w+):(\d+)(?:-(\d+))?`")
Links = set[tuple[str, str]]


def drawn(mermaid: str) -> tuple[set[str], Links]:
    """Noms et liens d'un schéma Mermaid. Le nom s'arrête à la technologie et à la provenance."""
    names = {i: re.split(r" / | \[[A-Z_]+\]$|<br", re.sub(r" \([^)]*\)$", "", text))[0].strip()
             for i, text in re.findall(r'^\s*(\w+)(?:\[\[|\[\(|\(\[|\{\{|\[)"([^"]*)"', mermaid, re.M)}
    links = {(names[a], names[b]) for a, b in re.findall(r"^\s*(\w+) (?:-->|-\.->)(?:\|[^|]*\|)? (\w+)\s*$", mermaid, re.M) if a in names and b in names}
    return set(names.values()), links


@dataclass
class Dossier:
    """Les documents produits pour un dépôt."""

    out: Path
    source: Path

    def text(self, name: str) -> str:
        return (self.out / name).read_text(encoding="utf-8")

    def json(self, name: str) -> dict[str, Any]:
        return json.loads(self.text(name))

    dat = cached_property(lambda self: self.text("dat/dat.md"))
    daa = cached_property(lambda self: self.text("daa/daa.md"))
    dex = cached_property(lambda self: self.text("dex/dex.md"))
    synthesis = cached_property(lambda self: self.text("synthese.md"))
    audit = cached_property(lambda self: self.json("audit-results.json"))
    knowledge = cached_property(lambda self: self.json("daa/daa-knowledge.json"))

    @cached_property
    def specs(self) -> str:
        return "\n".join(p.read_text(encoding="utf-8") for p in sorted((self.out / "specs").glob("0*.md")))

    @cached_property
    def views(self) -> dict[str, tuple[set[str], Links]]:
        """Le schéma des blocs livrés de chaque document."""
        wanted = {"audit": (self.text("architecture-overview.md"), r"^#+ .*C4.*$"), "DAT": (self.dat, r"^#+ C4 Niveau 2.*$"),
                  "DEX": (self.dex, r"^#+ 4\.2 .*$"), "spécifications": (self.specs, r"^#+ Systèmes externes$"), "DAA": (self.daa, r"^\W*Appels entre services.*$")}
        found = {}
        for name, (text, heading) in wanted.items():
            best: tuple[set[str], Links] = (set(), set())
            for m in re.finditer(heading, text, re.M):
                if block := re.compile(r"```mermaid\n(.*?)```", re.S).search(text, m.end()):
                    best = max(best, drawn(block[1]), key=lambda v: len(v[1]))
            found[name] = best
        return found

    def links(self) -> Links:
        return {(x["source"], x["target"]) for x in self.knowledge["system_graph"]["links"]}

    def finding(self, words: str) -> dict[str, Any] | None:
        return next((f for f in self.audit["findings"] if words in f["title"]), None)

    def status(self, req_id: str) -> str:
        return next(str(c["status"]) for c in self.audit["compliance_matrix"] if c["req_id"] == req_id)


def section(text: str, heading: str) -> str:
    """Le texte d'une rubrique, jusqu'au prochain titre du même niveau ou plus haut."""
    m = re.search(rf"^(#+) .*{heading}.*$", text, re.M)
    if not m:
        return ""
    end = re.compile(rf"^#{{1,{len(m[1])}}} ", re.M).search(text, m.end())
    return text[m.end():end.start() if end else None]


def _ordered(text: str, *words: str) -> bool:
    at = -1
    for w in words:
        at = text.find(w, at + 1)
        if at < 0:
            return False
    return True


def same_blocks(d: Dossier) -> str | None:
    """Chaque schéma dessine le graphe commun, dans son étendue ; il n'ajoute que des appelants, des accès et des topics."""
    graph = d.knowledge["system_graph"]
    kind = {n["name"]: n["kind"] for n in graph["nodes"]}
    gaps = []
    for name, (nodes, links) in d.views.items():
        apart = set()
        if name == "DAA":
            apart = {n for n, k in kind.items() if k != "container"}
        elif any(n.startswith("topic ") for n in nodes):  # le DEX détaille la messagerie par topic
            apart = {n for n, k in kind.items() if k == "broker"}
        wanted = {x for x in d.links() if not apart & set(x)}
        got = {x for x in links if set(x) <= set(kind)}
        gaps += [f"{name} : lien {a} vers {b} {'manquant' if (a, b) in wanted else 'en trop'}" for a, b in sorted(wanted ^ got)]
        gaps += [f"{name} : bloc {n} manquant" for n in sorted({n for n in kind if n not in apart} - nodes) if name != "DAA"]
    return " ; ".join(gaps[:6]) or None


def citations(d: Dossier) -> str | None:
    """Chaque ``fichier:ligne`` cité existe."""
    seen = {(m[1], int(m[3] or m[2])) for p in sorted(d.out.rglob("*.md")) for m in CITATION.finditer(p.read_text(encoding="utf-8"))}
    size: dict[str, int] = {}
    for path, _ in seen:
        file = d.source / path
        size.setdefault(path, len(file.read_bytes().splitlines()) if file.is_file() else 0)
    bad = sorted(f"{p}:{n}" for p, n in seen if n > size[p])
    if not seen:
        return "aucune citation trouvée"
    return f"{len(bad)} citation(s) sur {len(seen)} sans ligne : {', '.join(bad[:5])}" if bad else None


def one_supervision_page(d: Dossier) -> str | None:
    words = len(re.sub(r"[|\-`*_#]", " ", section(d.daa, r"\d+\. Supervision applicative")).split())
    return None if 0 < words <= 500 and "Annexe : supervision en détail" in d.daa else f"{words} mots dans le chapitre Supervision du DAA (500 au plus)"


def one_style(d: Dossier) -> str | None:
    style = d.knowledge["system_graph"]["style"]
    missing = [n for n, t in (("DAA", d.daa), ("DAT", d.dat)) if style not in t]
    return f"style « {style} » absent de : {', '.join(missing)}" if missing else None


def purpose_everywhere(d: Dossier) -> str | None:
    said = (d.knowledge.get("purpose") or {}).get("text")
    return "la finalité lue par le DAA manque dans les spécifications" if said and said not in d.specs else None


def graph_hygiene_and_ontology(d: Dossier) -> str | None:
    """Vérifie l'absence d'auto-boucles/cycles CONTAINS dans le graphe AKM v2 et l'absence de boilerplate en ontologie."""
    graph_path = d.out / "myarchitec-graph.json"
    sl_path = d.out / "system-landscape.json"
    if not graph_path.is_file() and not sl_path.is_file() and not (d.out / "audit-results.json").is_file():
        return "aucun document d'architecture trouvé"
    if graph_path.is_file():
        graph = json.loads(graph_path.read_text(encoding="utf-8"))
        edges = graph.get("edges") or []
        self_loops = [e for e in edges if e.get("source_id") and e.get("source_id") == e.get("target_id")]
        if self_loops:
            return f"{len(self_loops)} auto-boucle(s) dans myarchitec-graph.json"
        adj: dict[str, list[str]] = {}
        for e in edges:
            if str(e.get("kind") or "").lower() == "contains":
                adj.setdefault(str(e["source_id"]), []).append(str(e["target_id"]))
        for start in adj:
            seen: set[str] = set()
            stack = list(adj[start])
            while stack:
                cur = stack.pop()
                if cur == start:
                    return f"cycle taxonomique CONTAINS sur '{start}' dans myarchitec-graph.json"
                if cur not in seen:
                    seen.add(cur)
                    stack.extend(adj.get(cur, ()))

    if sl_path.is_file():
        sl = json.loads(sl_path.read_text(encoding="utf-8"))
        bad_names = {"program", "startup", "globalusings", "appdbcontext"}
        for c in ((sl.get("domain_ontology") or {}).get("canonical_concepts")) or []:
            if str(c.get("canonical_name") or "").strip().lower() in bad_names:
                return f"symbole boilerplate '{c.get('canonical_name')}' présent dans domain_ontology"
    return None


def arch_diff_self_idempotent(d: Dossier) -> str | None:
    """Comparer un dossier avec lui-même via ARCH-DIFF ne doit jamais signaler de changement."""
    from myarchitec.report_mcp.arch_diff import compare_architecture_runs, has_comparable_artifacts

    if not has_comparable_artifacts(d.out):
        return "aucun artefact comparable trouvé"
    res = compare_architecture_runs(d.out, d.out)
    if (res.get("summary") or {}).get("has_changes"):
        return "compare_architecture_runs(d, d) a signalé un changement sur un dossier identique"
    return None


Check = Callable[[Dossier], "str | bool | None"]
# Un contrôle rend None ou True quand le fait est dit, sinon False ou ce qui manque.
EVERYWHERE: list[tuple[str, Check]] = [
    ("Tous les schémas montrent les mêmes blocs et liens", same_blocks),
    ("Chaque citation mène à une ligne qui existe", citations),
    ("La supervision tient en une page du DAA, le détail est en annexe", one_supervision_page),
    ("Le DAA et le DAT donnent le même style d'architecture", one_style),
    ("Les spécifications et le DAA donnent la même finalité", purpose_everywhere),
    ("Aucune passerelle ni fournisseur d'identité inventé dans le contexte", lambda d: "Passerelle Ingress / IdP" not in d.dat),
    ("Graphe AKM v2 sans auto-boucle ni cycle CONTAINS et ontologie sans boilerplate", graph_hygiene_and_ontology),
    ("ARCH-DIFF idempotent sur un dossier comparé à lui-même", arch_diff_self_idempotent),
]
FACTS: dict[str, list[tuple[str, Check]]] = {
    "eShop": [
        ("1. L'AppHost Aspire est lu : Azure Container Apps, image pgvector, passerelle mobile-bff", lambda d:
            all(x in d.dat for x in ("Azure Container Apps", "ankane/pgvector:latest", "mobile-bff")) and "Azure Container Apps" in d.dex and "Hébergement inconnu" not in d.dex),
        ("2. Quatre bases séparées ; seuls Ordering.API et OrderProcessor partagent orderingdb", lambda d:
            {(a, b) for a, b in d.links() if b.endswith("db")} == {("Identity.API", "identitydb"), ("Catalog.API", "catalogdb"), ("Webhooks.API", "webhooksdb"),
                                                                   ("Ordering.API", "orderingdb"), ("OrderProcessor", "orderingdb")}),
        ("3. Identity.API est le fournisseur d'identité, dans le système", lambda d: "L'identité est gérée dans le périmètre, par `Identity.API`" in d.dat),
        ("4. Cinq services et la passerelle dépendent d'Identity.API ; WebApp appelle Basket.API en gRPC", lambda d:
            {a for a, b in d.links() if b == "Identity.API"} >= {"Basket.API", "Webhooks.API", "Ordering.API", "WebApp", "WebhookClient", "mobile-bff"}
            and bool(re.search(r"\| `WebApp` \| `Basket\.API` \| gRPC", d.daa))),
        ("6. /health et /alive ne répondent qu'en développement", lambda d:
            all(re.search(rf"`{r}` \| \*\*en développement seulement", d.dex) for r in ("/health", "/alive")) and "**en développement seulement**" in d.daa),
        ("8. Le doublon est vérifié avant le traitement de la commande", lambda d:
            _ordered(d.daa, "IdentifiedCommandHandler: Handle()", "ExistAsync()", "CreateRequestForCommandAsync()", "CreateOrderCommandHandler: Handle()")
            and _ordered(section(d.specs, r"\(POST /api/orders\)"), "Appelle `IdentifiedCommandHandler.Handle`", "Appelle `IRequestManager.ExistAsync`")),
        ("Risque : écritures du catalogue sans contrôle d'accès, dans l'audit et la synthèse", lambda d:
            bool(d.finding("Écritures sans contrôle d'accès")) and "Écritures sans contrôle d'accès" in d.synthesis),
        ("Risque : base partagée par deux applications", lambda d: bool(d.finding("Base partagée")) and "Base partagée" in d.dat),
        ("Risque : migrations jouées au démarrage, dites par l'audit et le DEX", lambda d:
            bool(d.finding("Migration de schéma jouée au démarrage")) and "Jouées par l'application à son démarrage" in d.dex),
        ("Le cycle de la commande est suivi d'un service à l'autre", lambda d:
            any({"Ordering.API", "Catalog.API", "PaymentProcessor"} <= set(f["services"]) for f in d.knowledge["service_flows"]["flows"])),
        ("Créer une commande figure parmi les premiers cas d'usage", lambda d: bool(re.search(r"### UC-00\d — .*POST /api/orders\)", d.specs))),
    ],
    "petclinic": [
        ("5. Le DAT dit que la charte Helm ne lance ni config-server, ni Eureka, ni MySQL", lambda d:
            all(re.search(p, d.dat) for p in (r"ne lance pas [^\n]*config-server[^\n]*discovery-server", r"La charte Helm coupe MySQL par défaut"))),
        ("7. STD-034 n'est pas conforme : la version de MySQL n'est pas fixée", lambda d: d.status("STD-034") != "compliant"),
        ("genai-service n'est relié à MySQL nulle part", lambda d:
            all(not (a.endswith("genai-service") and b == "MySQL") for _, links in d.views.values() for a, b in links)),
        ("Risque : la passerelle rejoue les écritures", lambda d: bool(d.finding("Écritures rejouées par la passerelle")) and "rejouées par la passerelle" in d.synthesis),
        ("Risque : écritures sans contrôle d'accès", lambda d: bool(d.finding("Écritures sans contrôle d'accès"))),
    ],
    "KafkaExplorer": [
        ("9. L'absence d'authentification est un risque élevé du DAT, de l'audit et de la synthèse", lambda d:
            (d.finding("Application sans authentification") or {}).get("severity") in ("high", "critical")
            and "Application sans authentification" in d.synthesis and bool(re.search(r"\| élevée \|[^\n]*Application sans authentification", d.dat))),
        ("10. webapp-ui, timesfm et llama-cpp sont reliés à l'application", lambda d:
            # L'application porte le nom du dossier cloné : elle est celle que l'écran appelle.
            any({(app, "timesfm"), (app, "llama-cpp")} <= d.links() for screen, app in d.links() if screen == "webapp-ui")),
    ],
}


def verdicts(name: str, dossier: Dossier) -> Iterable[tuple[str, str | None]]:
    """Chaque fait, et ce qui ne va pas s'il n'est plus vrai."""
    for label, check in [*FACTS[name], *EVERYWHERE]:
        try:
            result = check(dossier)
        except (OSError, KeyError, StopIteration, ValueError) as error:
            result = f"document illisible ({type(error).__name__}: {error})"
        yield label, None if result is None or result is True else result or "le document ne le dit plus"


def _run(*command: str, cwd: Path | None = None) -> None:
    done = subprocess.run(command, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
    if done.returncode:
        raise SystemExit(f"Échec de {' '.join(command[:4])} :\n{(done.stdout + done.stderr)[-3000:]}")


def fetch(name: str, folder: Path) -> Path:
    """Le dépôt à son commit figé. Un clone fourni doit être à ce commit."""
    url, commit = REPOS[name]
    target = folder / name
    if not target.exists():
        target.mkdir(parents=True)
        for step in (("init", "-q"), ("remote", "add", "origin", url), ("fetch", "-q", "--depth", "1", "origin", commit), ("checkout", "-q", "FETCH_HEAD")):
            _run("git", *step, cwd=target)
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=target, capture_output=True, text=True, check=True).stdout.strip()
    if head != commit:
        raise SystemExit(f"{target} est au commit {head[:7]}, le contrôle porte sur {commit[:7]}.")
    return target


def main() -> int:
    parser = argparse.ArgumentParser(description="Vérifie les faits de référence sur trois dépôts figés.")
    parser.add_argument("--repos", type=Path, help="dossier des clones, un sous-dossier par nom ; créés s'ils manquent")
    parser.add_argument("--out", type=Path, help="dossier des documents produits")
    parser.add_argument("--keep", action="store_true", help="relire les documents déjà dans --out, sans nouvelle analyse")
    parser.add_argument("--only", choices=sorted(REPOS), action="append", help="ne vérifier que ce dépôt")
    args = parser.parse_args()
    if args.keep and not args.out:
        parser.error("--keep demande --out.")
    names = args.only or list(REPOS)
    failed = 0
    with tempfile.TemporaryDirectory(prefix="faits-") as scratch:
        repos, out = args.repos or Path(scratch) / "depots", args.out or Path(scratch) / "documents"

        def build(name: str) -> Dossier:
            source = fetch(name, repos)
            if not args.keep:
                _run(sys.executable, "-m", "myarchitec.cli", "analyze", str(source.resolve()), "--with-specs", "--out", str((out / name).resolve()))
            return Dossier(out / name, source)

        with ThreadPoolExecutor(min(len(names), os.cpu_count() or 1)) as pool:
            built = dict(zip(names, pool.map(build, names), strict=True))
        for name in names:
            print(f"\n{name} ({REPOS[name][1][:7]})")
            for label, problem in verdicts(name, built[name]):
                failed += problem is not None
                print(f"  {'ÉCHEC' if problem else 'ok   '} {label}" + (f"\n        {problem}" if problem else ""))
    print(f"\n{failed} fait(s) à corriger." if failed else "\nTous les faits de référence tiennent.")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
