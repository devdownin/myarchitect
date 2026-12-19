"""Vraies règles métier : C#, valeurs d'états, transitions lues, réglages techniques à part (lot 4 de l'audit).

Avant : aucune règle cherchée en C#, `DEFAULT_TOP_P` présenté comme règle métier « fait », une
énumération d'états réduite à son nom.
"""

from __future__ import annotations

import json
from pathlib import Path

from myarchitec.repo_mcp.spec_surfaces import extract_specification_surfaces
from myarchitec.report_mcp.spec_bootstrap import bootstrap_spec_workspace, is_technical_setting

PKG = "src/main/java/com/demo/orders"


def _java(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / "pom.xml").write_text(
        "<project><modelVersion>4.0.0</modelVersion><groupId>d</groupId><artifactId>orders</artifactId>"
        "<version>1</version></project>\n",
        encoding="utf-8",
    )
    (root / "src/main/resources").mkdir(parents=True)
    (root / "src/main/resources/application.yml").write_text(
        "orders:\n  seuil-alerte: 100\n  retention-days: 30\n", encoding="utf-8"
    )
    pkg = root / PKG
    pkg.mkdir(parents=True)
    (pkg / "OrderStatus.java").write_text(
        "package com.demo.orders;\npublic enum OrderStatus { NEW, PAID, CANCELLED }\n", encoding="utf-8"
    )
    (pkg / "Order.java").write_text(
        "package com.demo.orders;\n"
        "public class Order {\n"
        "    private OrderStatus status;\n"
        "    public Order() { this.status = OrderStatus.NEW; }\n"
        "    public void pay() {\n"
        "        if (status != OrderStatus.NEW) throw new IllegalStateException();\n"
        "        setStatus(OrderStatus.PAID);\n"
        "    }\n"
        "    public void cancel() {\n"
        "        if (status == OrderStatus.NEW || status == OrderStatus.PAID) { this.status = OrderStatus.CANCELLED; }\n"
        "    }\n"
        "    public String label(OrderStatus s) {\n"
        "        switch (s) { case PAID: return \"p\"; default: return \"x\"; }\n"
        "    }\n"
        "    static OrderStatus parse(String v) { OrderStatus result = OrderStatus.PAID; return result; }\n"
        "    void setStatus(OrderStatus s) { this.status = s; }\n"
        "}\n",
        encoding="utf-8",
    )
    (pkg / "OrderController.java").write_text(
        "package com.demo.orders;\n@RestController\n@RequestMapping(\"/api/orders\")\npublic class OrderController {\n"
        "    @PostMapping(\"/{id}/pay\")\n    public void pay(@PathVariable String id) {}\n}\n",
        encoding="utf-8",
    )
    (pkg / "OrderLimits.java").write_text(
        "package com.demo.orders;\n"
        "public class OrderLimits {\n"
        "    /** Voir MAX_ITEMS = 30} dans la doc. */\n"
        "    public static final int MAX_ITEMS = 50;\n"
        "    public static final double DEFAULT_TOP_P = 0.9;\n"
        "    public static final String DEFAULT_STORE_PATH = \"data/x.json\";\n"
        "}\n",
        encoding="utf-8",
    )
    (pkg / "OrderLine.java").write_text(
        "package com.demo.orders;\n"
        "public record OrderLine(\n"
        "    @NotBlank String sku,\n"
        "    @Min(1) @Max(99) int quantity) {}\n",
        encoding="utf-8",
    )


def _dotnet(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / "Dossiers.csproj").write_text("<Project Sdk=\"Microsoft.NET.Sdk\"></Project>\n", encoding="utf-8")
    (root / "Dossier.cs").write_text(
        "public enum EtatDossier { Ouvert = 1, Instruit, Clos }\n"
        "public class Dossier {\n"
        "    public const int MaxRelances = 3;\n"
        "    private const int DefaultTimeoutSeconds = 30;\n"
        "    [Range(1, 10)]\n"
        "    public int NbPieces { get; set; }\n"
        "    [Required]\n    [StringLength(50)]\n"
        "    public string Titre { get; set; }\n"
        "    public EtatDossier Etat { get; set; }\n"
        "    public void Instruire() {\n"
        "        if (Etat == EtatDossier.Ouvert) Etat = EtatDossier.Instruit;\n"
        "    }\n"
        "}\n"
        "public class DossierValidator : AbstractValidator<Dossier> {\n"
        "    public DossierValidator() {\n"
        "        RuleFor(x => x.NbPieces).GreaterThan(0).LessThanOrEqualTo(10).WithMessage(\"trop\");\n"
        "    }\n"
        "}\n",
        encoding="utf-8",
    )


def _hints(root: Path) -> list[dict]:
    return extract_specification_surfaces(root)["surfaces"]["business_rules_hints"]


def test_reglage_technique_ou_regle_metier() -> None:
    assert is_technical_setting("DEFAULT_TOP_P")
    assert is_technical_setting("DefaultTimeoutSeconds")
    assert is_technical_setting("MIN_WORD_LENGTH")
    assert not is_technical_setting("MAX_ITEMS")
    assert not is_technical_setting("MaxRelances")
    assert not is_technical_setting("MAX_LINE_ITEMS")


def test_java_valeurs_contraintes_et_transitions(tmp_path: Path) -> None:
    _java(tmp_path)
    hints = _hints(tmp_path)
    status = next(h for h in hints if h["symbol"] == "OrderStatus")
    assert status["details"]["values"] == ["NEW", "PAID", "CANCELLED"]
    pairs = {(t["from"], t["to"], t["by"]) for t in status["details"]["transitions"]}
    assert pairs == {
        ("[*]", "NEW", "Order.<init>"),
        ("NEW", "PAID", "Order.pay"),
        ("NEW", "CANCELLED", "Order.cancel"),
        ("PAID", "CANCELLED", "Order.cancel"),
    }  # ni `label` (correspondance) ni `parse` (variable locale) ne sont des transitions
    constraints = {h["symbol"]: h["details"]["value"] for h in hints if h["kind"] == "validation_constraint"}
    assert constraints == {"OrderLine.sku": "@NotBlank", "OrderLine.quantity": "@Min(1) @Max(99)"}
    consts = {h["symbol"]: h["details"]["value"] for h in hints if h["kind"] == "threshold_constant"}
    assert consts["MAX_ITEMS"] == "50"  # la Javadoc « MAX_ITEMS = 30} » n'est pas lue


def test_csharp_enum_contraintes_fluent_constantes_validateur(tmp_path: Path) -> None:
    _dotnet(tmp_path)
    hints = _hints(tmp_path)
    etat = next(h for h in hints if h["symbol"] == "EtatDossier")
    assert etat["details"]["values"] == ["Ouvert", "Instruit", "Clos"]
    assert [(t["from"], t["to"]) for t in etat["details"]["transitions"]] == [("Ouvert", "Instruit")]
    constraints = sorted((h["symbol"], h["details"]["value"]) for h in hints if h["kind"] == "validation_constraint")
    assert constraints == [
        ("Dossier.NbPieces", "GreaterThan(0) LessThanOrEqualTo(10)"),  # FluentValidation, sans WithMessage
        ("Dossier.NbPieces", "[Range(1, 10)]"),
        ("Dossier.Titre", "[Required] [StringLength(50)]"),
    ]
    consts = {h["symbol"]: h["details"]["value"] for h in hints if h["kind"] == "threshold_constant"}
    assert consts == {"MaxRelances": "3", "DefaultTimeoutSeconds": "30"}
    assert any(h["kind"] == "rule_component" and h["symbol"] == "DossierValidator" for h in hints)


def test_brouillon_regles_etats_reglages_et_enf(tmp_path: Path) -> None:
    root = tmp_path / "app"
    _java(root)
    _dotnet(root / "dossiers")
    res = bootstrap_spec_workspace(source_path=root, output_dir=tmp_path / "specs", render_initial_docs=True)
    assert res["rendered"]["errors"] == []
    draft = json.loads(Path(res["files"]["draft"]).read_text(encoding="utf-8"))

    rules = {r["rule"]: r for r in draft["business_rules"]}
    assert rules["États de `OrderStatus`"]["values"] == "NEW · PAID · CANCELLED"
    assert rules["États de `OrderStatus`"]["info_level"] == "fact"
    assert rules["Seuil `MAX_ITEMS`"]["info_level"] == "deduction"
    assert "Seuil `MaxRelances`" in rules
    assert any(r.startswith("Seuil de configuration `orders.seuil-alerte`") for r in rules)
    assert not any("TOP_P" in r or "Timeout" in r or "STORE_PATH" in r for r in rules)
    technical = {t["name"] for t in draft["technical_settings"]}
    assert {"DEFAULT_TOP_P", "DefaultTimeoutSeconds", "DEFAULT_STORE_PATH"} <= technical
    assert any(c["key"] == "orders.retention-days" for c in draft["nfr_candidates"])

    machines = {m["name"]: m for m in draft["state_machines"]}
    assert set(machines) == {"OrderStatus", "EtatDossier"}

    doc02 = (tmp_path / "specs" / "02-functional-specifications.md").read_text(encoding="utf-8")
    assert "```mermaid\nstateDiagram-v2\n    [*] --> NEW : <init>\n    NEW --> PAID : pay" in doc02
    assert f"- `NEW` → `PAID` par `Order.pay` (`{PKG}/Order.java:7`)" in doc02
    doc03 = (tmp_path / "specs" / "03-technical-specifications.md").read_text(encoding="utf-8")
    assert "### Réglages techniques relevés" in doc03 and "`DEFAULT_TOP_P`" in doc03
    assert "### ENF candidates (seuils de configuration)" in doc03
