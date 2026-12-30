"""Cas d'usage remplis depuis le code : titre, droits d'accès, erreurs et appels (lot 3 de l'audit).

Avant, préconditions, étapes et erreurs étaient des phrases fixes « à compléter », et la matrice des
droits présentait une classe de configuration comme un acteur.
"""

from __future__ import annotations

import json
from pathlib import Path

from myarchitec.repo_mcp.spec_surfaces import _ant_match, extract_specification_surfaces
from myarchitec.report_mcp.spec_bootstrap import bootstrap_spec_workspace

PKG = "src/main/java/com/demo/orders"


def _java(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / "pom.xml").write_text(
        "<project><modelVersion>4.0.0</modelVersion><groupId>d</groupId><artifactId>orders</artifactId>"
        "<version>1</version></project>\n",
        encoding="utf-8",
    )
    pkg = root / PKG
    pkg.mkdir(parents=True)
    (pkg / "OrderController.java").write_text(
        "package com.demo.orders;\n"
        "@RestController\n"
        "@RequestMapping(\"/api/orders\")\n"
        "public class OrderController {\n"
        "    private final OrderService service;\n"
        "    OrderController(OrderService service) { this.service = service; }\n"
        "    @Operation(summary = \"Créer une commande\")\n"
        "    @ApiResponse(responseCode = \"409\", description = \"Commande en double\")\n"
        "    @PostMapping\n"
        "    public String create(@Valid @RequestBody OrderDto dto) {\n"
        "        if (dto == null) throw new IllegalArgumentException(\"vide\");\n"
        "        return service.create(dto);\n"
        "    }\n"
        "    @PreAuthorize(\"hasRole('ADMIN')\")\n"
        "    @DeleteMapping(\"/{id}\")\n"
        "    public void cancel(@PathVariable String id) {\n"
        "        throw new ResponseStatusException(HttpStatus.NOT_FOUND);\n"
        "    }\n"
        "    @GetMapping(\"/{id}\")\n"
        "    public String get(@PathVariable String id) { return id; }\n"
        "}\n",
        encoding="utf-8",
    )
    (pkg / "OrderService.java").write_text(
        "package com.demo.orders;\n"
        "public class OrderService {\n"
        "    private final OrderRepository repo;\n"
        "    OrderService(OrderRepository repo) { this.repo = repo; }\n"
        "    public String create(OrderDto dto) {\n"
        "        return repo.save(dto);\n"
        "    }\n"
        "}\n",
        encoding="utf-8",
    )
    (pkg / "OrderRepository.java").write_text(
        "package com.demo.orders;\npublic class OrderRepository {\n    public String save(OrderDto d) { return \"\"; }\n}\n",
        encoding="utf-8",
    )
    (pkg / "OrderDto.java").write_text("package com.demo.orders;\npublic record OrderDto(String id) {}\n", encoding="utf-8")
    (pkg / "SecurityConfig.java").write_text(
        "package com.demo.orders;\n"
        "public class SecurityConfig {\n"
        "    SecurityFilterChain chain(HttpSecurity http) {\n"
        "        http.authorizeHttpRequests(a -> a\n"
        "            .requestMatchers(HttpMethod.GET, \"/api/orders/*\").permitAll()\n"
        "            .requestMatchers(\"/api/**\").hasAnyRole(\"SELLER\", \"ADMIN\"));\n"
        "        return null;\n"
        "    }\n"
        "}\n",
        encoding="utf-8",
    )


def _dotnet(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / "Billing.csproj").write_text("<Project Sdk=\"Microsoft.NET.Sdk\"></Project>\n", encoding="utf-8")
    (root / "FacturesController.cs").write_text(
        "[Authorize(Policy = \"Lecture\")]\n"
        "[Route(\"api/factures\")]\n"
        "public class FacturesController : ControllerBase {\n"
        "    private readonly FactureService _service;\n"
        "    /// <summary>\n"
        "    /// Retourne la <see cref=\"Facture\"/> demandée. Détail.\n"
        "    /// </summary>\n"
        "    [HttpGet(\"{id}\")]\n"
        "    [ProducesResponseType(StatusCodes.Status404NotFound)]\n"
        "    public IActionResult Get(int id) {\n"
        "        var f = _service.Lire(id);\n"
        "        if (f == null) return NotFound();\n"
        "        return Ok(f);\n"
        "    }\n"
        "    [AllowAnonymous]\n"
        "    [HttpGet(\"public\")]\n"
        "    public IActionResult Public() => Ok();\n"
        "    [Authorize(Roles = \"Admin,Compta\")]\n"
        "    [HttpDelete(\"{id}\")]\n"
        "    public IActionResult Delete(int id) => StatusCode(StatusCodes.Status409Conflict);\n"
        "}\n",
        encoding="utf-8",
    )
    (root / "FactureService.cs").write_text(
        "public class FactureService {\n    public Facture Lire(int id) { return null; }\n}\n", encoding="utf-8"
    )
    (root / "IFacturation.cs").write_text(
        "[ServiceContract]\npublic interface IFacturation {\n"
        "    [OperationContract]\n    [FaultContract(typeof(FactureFault))]\n    Facture Emettre(int id);\n}\n",
        encoding="utf-8",
    )
    (root / "Facturation.cs").write_text(
        "public class Facturation : IFacturation {\n"
        "    private readonly FactureService _service;\n"
        "    public Facture Emettre(int id) { return _service.Lire(id); }\n"
        "}\n",
        encoding="utf-8",
    )


def _by_symbol(items: list[dict]) -> dict[str, dict]:
    return {e["symbol"]: e["details"] for e in items}


def test_ant_match() -> None:
    assert _ant_match("/api/orders/*", "/api/orders/{id}")
    assert not _ant_match("/api/orders/*", "/api/orders")
    assert _ant_match("/api/**", "/api/orders/{id}/lines")
    assert _ant_match("/api/**", "/api")


def test_extraction_java_titre_droits_erreurs_appels(tmp_path: Path) -> None:
    _java(tmp_path)
    eps = _by_symbol(extract_specification_surfaces(tmp_path)["surfaces"]["endpoints"])
    create = eps["OrderController.create"]
    assert create["summary"] == "Créer une commande"
    assert create["errors"] == ["409 Commande en double", "IllegalArgumentException"]
    assert [c["symbol"] for c in create["calls"]] == ["OrderService.create", "OrderRepository.save"]
    assert create["calls"][0] == {"symbol": "OrderService.create", "path": f"{PKG}/OrderService.java", "line": 5,
                                  "from": "OrderController.create"}
    # La règle de chemin s'applique quand la méthode n'en porte pas ; la première qui couvre gagne.
    assert create["access"]["rule"] == 'hasAnyRole("SELLER", "ADMIN")'
    assert create["access"]["scope"] == "config"
    assert eps["OrderController.get"]["access"]["anonymous"] is True
    cancel = eps["OrderController.cancel"]
    assert cancel["access"] == {"scope": "method", "rule": "@PreAuthorize(\"hasRole('ADMIN')\")", "roles": ["ADMIN"],
                                "anonymous": False}
    assert cancel["errors"] == ["HTTP NOT_FOUND"]


def test_extraction_csharp_summary_politiques_erreurs_wcf(tmp_path: Path) -> None:
    _dotnet(tmp_path)
    eps = _by_symbol(extract_specification_surfaces(tmp_path)["surfaces"]["endpoints"])
    get = eps["FacturesController.Get"]
    assert get["summary"] == "Retourne la Facture demandée."
    assert get["access"]["roles"] == ["Lecture"] and get["access"]["scope"] == "class"
    assert get["errors"] == ["404", "NotFound()"]
    assert [c["symbol"] for c in get["calls"]] == ["FactureService.Lire"]
    assert eps["FacturesController.Public"]["access"]["anonymous"] is True
    delete = eps["FacturesController.Delete"]
    assert delete["access"]["roles"] == ["Admin", "Compta"] and delete["access"]["scope"] == "method"
    assert delete["errors"] == ["StatusCode(409Conflict)"]
    emettre = eps["IFacturation.Emettre"]
    assert emettre["errors"] == ["FaultContract(FactureFault)"]
    # Le contrat est une interface : on suit son implémentation.
    assert [c["symbol"] for c in emettre["calls"]] == ["FactureService.Lire"]


def test_brouillon_cas_d_usage_et_matrice_remplis(tmp_path: Path) -> None:
    root = tmp_path / "app"
    _java(root)
    _dotnet(root / "billing")
    res = bootstrap_spec_workspace(source_path=root, output_dir=tmp_path / "specs", render_initial_docs=True)
    assert res["rendered"]["errors"] == []
    draft = json.loads(Path(res["files"]["draft"]).read_text(encoding="utf-8"))
    ucs = {uc["title"]: uc for uc in draft["use_cases"]}
    create = ucs["Créer une commande (POST /api/orders)"]
    assert create["actor"] == "SELLER, ADMIN"
    assert create["preconditions"].startswith('Rôle SELLER ou ADMIN requis : `hasAnyRole("SELLER", "ADMIN")`')
    assert "à détailler" not in create["main_flow"]
    assert "2. Appelle `OrderService.create`" in create["main_flow"]
    assert create["error_flows"] == "Relevés dans le code : `409 Commande en double`, `IllegalArgumentException`."
    assert f"`{PKG}/OrderService.java:5`" in create["evidence"]
    assert ucs["Consulter un élément de « orders » (GET /api/orders/{id})"]["actor"] == "Anonyme"

    actors = {a["name"] for a in draft["actors"]}
    assert {"SELLER", "ADMIN", "Lecture", "Admin", "Compta", "Anonyme"} <= actors
    assert not any("SecurityConfig" in a["name"] for a in draft["actors"])
    rows = {(p["actor"], p["rights"]) for p in draft["permissions_matrix"]}
    assert ("Anonyme", "`permitAll()`, règle par chemin") in rows
    assert ("SELLER, ADMIN", '`hasAnyRole("SELLER", "ADMIN")`, règle par chemin') in rows
    assert any(r.startswith("`[Authorize(Roles = \"Admin,Compta\")]`") for _a, r in rows)
    # L'opération WCF n'a pas de règle lue : elle est signalée, pas inventée.
    assert any(a == "Non déterminé" for a, _r in rows)
