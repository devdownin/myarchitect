"""Angular, AngularJS et Kendo UI : version installée, sources hors npm, licence commerciale."""

from __future__ import annotations

from datetime import date
import json
from pathlib import Path

import pytest

from myarchitec.common.workspace import IsolatedWorkspace, resolve_source
from myarchitec.dat.generator import generate_dat
from myarchitec.dex.facts import collect_facts
from myarchitec.repo_mcp.eol import evaluate_eol_status
from myarchitec.repo_mcp.frontend import scan_frontend
from myarchitec.repo_mcp.inventory import collect_repository_inventory
from myarchitec.repo_mcp.support_table import build_support_table, support_notes, support_rows
from myarchitec.repo_mcp.topology import discover_project_topology
from myarchitec.report_mcp.bootstrap import bootstrap_audit_workspace

TODAY = date(2026, 12, 23)


def _write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def _found(root: Path) -> dict[str, str]:
    return {h.product: h.version for h in scan_frontend(root).hits}


def _package(**sections: dict[str, str]) -> str:
    return json.dumps({"name": "ui", **sections}, indent=2)


ANGULAR = _package(dependencies={"@angular/core": "^15.2.0"})


@pytest.mark.parametrize(("lock", "content"), [
    ("package-lock.json", json.dumps({"lockfileVersion": 3, "packages": {"node_modules/@angular/core": {"version": "15.2.10"}}})),
    ("package-lock.json", json.dumps({"lockfileVersion": 1, "dependencies": {"@angular/core": {"version": "15.2.10"}}})),
    ("yarn.lock", '"@angular/core@^14.0.0":\n  version "14.3.0"\n\n"@angular/core@^15.0.0", "@angular/core@^15.2.0":\n  version "15.2.10"\n'),
    ("yarn.lock", '"@angular/core@npm:^15.2.0":\n  version: 15.2.10\n  resolution: "@angular/core@npm:15.2.10"\n'),
    ("pnpm-lock.yaml", "lockfileVersion: '9.0'\nimporters:\n  .:\n    dependencies:\n      '@angular/core':\n        specifier: ^15.2.0\n"
                       "        version: 15.2.10(rxjs@7.8.1)(zone.js@0.13.3)\npackages:\n  x: {}\n"),
    ("pnpm-lock.yaml", "lockfileVersion: 5.4\nspecifiers:\n  '@angular/core': ^15.2.0\ndependencies:\n  '@angular/core': 15.2.10_rxjs@7.8.1\npackages:\n  x: {}\n"),
    ("bun.lock", '{\n  "packages": {\n    "@angular/core": ["@angular/core@15.2.10", "", {}],\n  }\n}\n'),
])
def test_version_installee_lue_dans_le_verrou(tmp_path: Path, lock: str, content: str) -> None:
    root = _write(tmp_path, {"package.json": ANGULAR, lock: content})
    assert _found(root) == {"angular": "15.2.10"}
    row = next(r for r in build_support_table(root) if r["product"] == "angular")
    assert row["version"] == "15.2.10" and row["evidence"].startswith("package.json:") and lock in row["note"]


def test_verrou_a_la_racine_d_un_monorepo(tmp_path: Path) -> None:
    lock = {"packages": {"node_modules/@angular/core": {"version": "17.3.12"}, "apps/old/node_modules/@angular/core": {"version": "15.2.10"}}}
    root = _write(tmp_path, {"package.json": "{}", "package-lock.json": json.dumps(lock), "apps/old/package.json": ANGULAR,
                             "apps/new/package.json": _package(dependencies={"@angular/core": "^17.0.0"})})
    assert {h.path: h.version for h in scan_frontend(root).hits} == {"apps/new/package.json": "17.3.12", "apps/old/package.json": "15.2.10"}


def test_declarations_moins_courantes(tmp_path: Path) -> None:
    bom = _write(tmp_path / "bom", {"x.txt": ""})
    (bom / "package.json").write_bytes(b"\xef\xbb\xbf" + ANGULAR.encode())
    assert _found(bom) == {"angular": "^15.2.0"}
    assert collect_repository_inventory(bom)["modules"]["node"][0]["angular_version"] == "^15.2.0"
    catalog = _write(tmp_path / "cat", {"package.json": _package(dependencies={"@angular/core": "catalog:"}),
                                        "pnpm-workspace.yaml": "catalog:\n  '@angular/core': ^20.1.0\n"})
    assert _found(catalog) == {"angular": "^20.1.0"}
    peer = _package(peerDependencies={"@angular/core": ">=14"})
    assert _found(_write(tmp_path / "lib", {"package.json": peer})) == {"angular": ">=14"}
    assert _found(_write(tmp_path / "ws", {"package.json": ANGULAR, "libs/a/package.json": peer})) == {"angular": "^15.2.0"}


def test_un_texte_qui_cite_angular_ne_suffit_pas(tmp_path: Path) -> None:
    root = _write(tmp_path, {"renovate.json": '{"packageRules": [{"matchPackageNames": ["@angular/core"]}]}', "package.json": "{}"})
    assert [f["name"] for f in collect_repository_inventory(root)["frameworks"]] == []


@pytest.mark.parametrize(("path", "text", "version"), [
    ("bower.json", '{"dependencies": {"angular": "~1.6.4"}}', "~1.6.4"),
    ("package.json", '{"dependencies": {"angular": "1.8.3"}}', "1.8.3"),
    ("web/index.html", '<script src="https://ajax.googleapis.com/ajax/libs/angularjs/1.5.8/angular.min.js"></script>', "1.5.8"),
    ("web/lib/angular.min.js", "/*\n AngularJS v1.7.9\n (c) Google\n*/", "1.7.9"),
    ("pom.xml", "<project><dependencies><dependency><groupId>org.webjars</groupId><artifactId>angularjs</artifactId>"
                "<version>1.4.8</version></dependency></dependencies></project>", "1.4.8"),
])
def test_angularjs_hors_support(tmp_path: Path, path: str, text: str, version: str) -> None:
    root = _write(tmp_path, {path: text})
    assert _found(root) == {"angularjs": version}
    items = collect_repository_inventory(root)["eol_assessment"]["items"]
    assert [(i["technology"], i["status"], i["eol_date"]) for i in items] == [("AngularJS", "eol", "2021-12-31")]


def test_anciennes_versions_d_angular_hors_support() -> None:
    inv = {"modules": {"node": [{"path": "package.json", "angular_version": "~8.2.14"}]}}
    assert evaluate_eol_status(inv, reference_date=TODAY)["items"][0]["status"] == "eol"


@pytest.mark.parametrize(("path", "text", "product", "version"), [
    ("package.json", _package(dependencies={"@progress/kendo-angular-grid": "16.1.0", "@progress/kendo-angular-inputs": "16.1.0",
                                            "@progress/kendo-drawing": "1.20.0"}), "kendo-angular", "16.1.0"),
    ("package.json", _package(dependencies={"@progress/kendo-react-grid": "9.0.0"}), "kendo-react", "9.0.0"),
    ("package.json", _package(dependencies={"@progress/kendo-ui": "2024.1.130"}), "kendo-jquery", "2024.1.130"),
    ("Web.csproj", '<Project><ItemGroup><PackageReference Include="Telerik.UI.for.AspNet.Core" Version="2025.1.227" /></ItemGroup></Project>',
     "telerik-aspnet-core", "2025.1.227"),
    ("Web.csproj", '<Project><ItemGroup><Reference Include="Kendo.Mvc, Version=2019.1.220.545, Culture=neutral"><Private>True</Private></Reference>'
                   "</ItemGroup></Project>", "telerik-aspnet-mvc", "2019.1.220.545"),
    ("packages.config", '<packages><package id="KendoUIProfessional" version="2018.3.911" /></packages>', "kendo-jquery", "2018.3.911"),
    ("src/main/webapp/index.jsp", '<script src="https://kendo.cdn.telerik.com/2023.1.117/js/kendo.all.min.js"></script>', "kendo-jquery", "2023.1.117"),
    ("wwwroot/lib/kendo.all.min.js", "/*!\n * Kendo UI v2021.2.616 (http://www.telerik.com/kendo-ui)\n */", "kendo-jquery", "2021.2.616"),
])
def test_kendo_commercial(tmp_path: Path, path: str, text: str, product: str, version: str) -> None:
    root = _write(tmp_path, {path: text})
    assert _found(root) == {product: version}
    inv = collect_repository_inventory(root)
    [paid] = inv["commercial_components"]
    assert paid["version"] == version and paid["license"].startswith("commerciale") and paid["evidence_files"] == [path]
    assert {"name": paid["name"], "version": version}.items() <= inv["frameworks"][0].items()


def test_kendo_libre_et_themes_ne_sont_pas_commerciaux(tmp_path: Path) -> None:
    root = _write(tmp_path, {"package.json": _package(dependencies={"kendo-ui-core": "2024.1.130", "@progress/kendo-theme-default": "8.0.0",
                                                                    "@progress/kendo-svg-icons": "3.0.0"}),
                             "index.html": '<!-- <script src="https://kendo.cdn.telerik.com/2023.1.117/js/kendo.all.min.js"></script> -->'})
    inv = collect_repository_inventory(root)
    assert inv["commercial_components"] == [] and [f["name"] for f in inv["frameworks"]] == ["Kendo UI Core"]


def test_licence_restituee_dans_les_livrables(tmp_path: Path) -> None:
    root = _write(tmp_path / "shop", {
        "package.json": _package(dependencies={"@angular/core": "^12.0.0", "@progress/kendo-angular-grid": "^7.0.0"}),
        "package-lock.json": json.dumps({"packages": {"node_modules/@angular/core": {"version": "12.2.17"},
                                                      "node_modules/@progress/kendo-angular-grid": {"version": "7.4.2"}}}),
        "telerik-license.txt": "cle-personnelle-a-ne-pas-citer", ".github/workflows/ci.yml": "env:\n  TELERIK_LICENSE: ${{ secrets.TELERIK_LICENSE }}\n",
        "src/main.ts": "export const a = 1;\n"})
    table = build_support_table(root)
    rows = {r[0].strip("*"): r[1:] for r in support_rows(table, TODAY)}
    assert rows["Angular"][:3] == ["12.2.17", "–", "2022-11-12 (dépassée)"]
    assert rows["Kendo UI for Angular"][:3] == ["7.4.2", "–", "selon le contrat"]
    note = next(n for n in support_notes(table, TODAY) if n.startswith("Kendo UI for Angular 7.4.2"))
    assert "licence commerciale" in note and "`telerik-license.txt`" in note and "`.github/workflows/ci.yml:2`" in note

    apps = discover_project_topology(root)["applications"]
    assert {"Angular", "Kendo UI for Angular"} <= set(apps[0]["frameworks"])
    dat = Path(generate_dat(root, tmp_path / "dat")["generated_files"]["md"]).read_text(encoding="utf-8")
    assert "La licence de Kendo UI for Angular couvre-t-elle" in dat and "cle-personnelle" not in dat
    assert ("Kendo UI for Angular", "commercial") in {(v["technology"], v["status"]) for v in collect_facts(root)["versions"]}

    out = bootstrap_audit_workspace(str(root), str(tmp_path / "audit"))
    results = json.loads(Path(out["files"]["audit_results"]).read_text(encoding="utf-8"))
    assert results["inventory"]["commercial_components"][0]["version"] == "7.4.2"
    finding = next(f for f in results["findings"] if "Angular 12.2.17" in f["title"])
    assert '"@angular/core": "^12.0.0"' in finding["proofs"][0]["excerpt"]


def test_la_copie_isolee_garde_les_versions(tmp_path: Path) -> None:
    source = _write(tmp_path / "src", {"package.json": ANGULAR, "yarn.lock": '"@angular/core@^15.2.0":\n  version "15.2.10"\n', "lib/angular.min.js": "/* AngularJS v1.8.3 */",
                                       "dist/yarn.lock": "", "lib/other.min.js": ""})
    with IsolatedWorkspace(resolve_source(source)) as root:
        assert {p.relative_to(root).as_posix() for p in Path(root).rglob("*") if p.is_file()} == {"package.json", "yarn.lock", "lib/angular.min.js"}
    with IsolatedWorkspace(resolve_source(source), extra_excludes=["lib/"]) as root:
        assert not (Path(root) / "lib/angular.min.js").exists()
