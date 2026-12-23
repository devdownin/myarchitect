"""Tableau des composants principaux : version lue, LTS, fin de support et support étendu."""

from __future__ import annotations

from datetime import date
import json
from pathlib import Path

from docx import Document
import pytest

from myarchitec.daa import generate_daa
from myarchitec.dat import generate_dat
from myarchitec.repo_mcp.eol import PRODUCTS, evaluate_eol_status, find_cycle, support_of
from myarchitec.repo_mcp.eol_sync import dump_catalog, load_eol_catalog
from myarchitec.repo_mcp.support_table import build_support_table, image_product, support_markdown, support_notes, support_rows

TODAY = date(2026, 12, 23)


def _write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def _rows(root: Path) -> dict[str, list[str]]:
    return {r[0].strip("*"): r[1:] for r in support_rows(build_support_table(root), TODAY)}


POM = """<project>
  <parent><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-parent</artifactId><version>3.5.4</version></parent>
  <!-- <java.version>11</java.version> -->
  <properties><jdk>21</jdk><java.version>${jdk}</java.version></properties>
  <dependencies>
    <dependency><groupId>org.postgresql</groupId><artifactId>postgresql</artifactId></dependency>
    <dependency><groupId>com.h2database</groupId><artifactId>h2</artifactId></dependency>
    <dependency><groupId>com.mysql</groupId><artifactId>mysql-connector-j</artifactId><scope>test</scope></dependency>
    <dependency><groupId>ch.qos.logback</groupId><artifactId>logback-classic</artifactId><version>1.5.0</version></dependency>
  </dependencies>
</project>"""


def test_maven_versions_dates_et_composants_principaux_seulement(tmp_path: Path) -> None:
    rows = _rows(_write(tmp_path, {"pom.xml": POM}))
    assert list(rows) == ["Java", "Spring Boot", "PostgreSQL"]
    assert rows["Java"] == ["21", "oui", "2031-09-30", "–", "`pom.xml:4`"]
    assert rows["Spring Boot"] == ["3.5.4", "–", "2026-06-30 (dépassée)", "2032-06-30, contrat commercial", "`pom.xml:2`"]
    assert rows["PostgreSQL"] == ["non précisée", "–", "–", "–", "`pom.xml:6`"]


def test_java_execute_prime_sur_java_compile(tmp_path: Path) -> None:
    root = _write(tmp_path, {
        "pom.xml": POM,
        "Dockerfile": "ARG JAVA=25\nFROM maven:3-eclipse-temurin-21 AS build\nFROM amazoncorretto:${JAVA}-alpine AS base\nFROM base\nCOPY . .\n",
        ".devcontainer/Dockerfile": "FROM mcr.microsoft.com/vscode/devcontainers/java:0-17\n"})
    table = build_support_table(root)
    assert support_rows(table, TODAY)[0][:2] == ["**Java (Amazon Corretto)**", "25"]
    notes = support_notes(table, TODAY)
    assert "Java (Amazon Corretto) 25 : code compilé pour Java 21 (`pom.xml:4`)." in notes
    assert not any("n'est pas identifiée" in n for n in notes)


def test_modules_sur_une_autre_version_en_note(tmp_path: Path) -> None:
    child = "<project><properties><maven.compiler.release>{}</maven.compiler.release></properties></project>"
    root = _write(tmp_path, {"pom.xml": child.format(21), "client/pom.xml": child.format(11), "sdk/pom.xml": child.format(11),
                             "samples/x/pom.xml": child.format(8)})
    table = build_support_table(root)
    assert [r["version"] for r in table] == ["21"]
    assert table[0]["note"] == "des modules visent aussi 11 (2, `client/pom.xml:1`)"


def test_gradle_catalogue_et_variables(tmp_path: Path) -> None:
    root = _write(tmp_path, {
        "gradle/libs.versions.toml": '[versions]\nspringBoot = "4.1.2"\n[plugins]\nboot = { id = "org.springframework.boot", version.ref = "springBoot" }\n',
        "build.gradle.kts": "java { toolchain { languageVersion = JavaLanguageVersion.of(25) } }\n",
        "packaging/build.gradle": "ospackage { release = 1 }\n"})
    rows = _rows(root)
    assert rows["Java"][0] == "25" and rows["Spring Boot"][:3] == ["4.1.2", "–", "2027-07-31"]
    assert rows["Spring Boot"][4] == "`gradle/libs.versions.toml:4`"


def test_dotnet_reglage_commun_projet_web_et_tests_ecartes(tmp_path: Path) -> None:
    lib = '<Project Sdk="{}"><PropertyGroup><TargetFramework>{}</TargetFramework></PropertyGroup>{}</Project>'
    root = _write(tmp_path, {
        "Directory.Build.props": "<Project><PropertyGroup><Tfm>net10.0</Tfm></PropertyGroup></Project>",
        "src/A.Tools/A.Tools.csproj": lib.format("Microsoft.NET.Sdk", "$(Tfm)", ""),
        "src/Web/Web.csproj": lib.format("Microsoft.NET.Sdk.Web", "$(Tfm)", '<ItemGroup><PackageReference Include="Npgsql" /></ItemGroup>'),
        "src/Abstractions/Abstractions.csproj": lib.format("Microsoft.NET.Sdk", "netstandard2.0", ""),
        "src/Old/Old.csproj": lib.format("Microsoft.NET.Sdk", "net472", ""),
        "test/T.csproj": lib.format("Microsoft.NET.Sdk", "net6.0", '<PackageReference Include="Microsoft.NET.Test.Sdk" />')})
    rows = _rows(root)
    assert rows[".NET"] == ["10", "oui", "2028-11-14", "–", "`src/Web/Web.csproj:1`"]
    assert rows[".NET Framework"][:3] == ["4.7.2", "–", "aucune date annoncée"]
    assert rows["PostgreSQL"][0] == "non précisée"


def test_node_seulement_s_il_execute_l_application(tmp_path: Path) -> None:
    front = '{"engines": {"node": ">=22"}, "devDependencies": {"@angular/core": "^21.0.1"}}'
    a = _rows(_write(tmp_path / "a", {"pom.xml": POM, "ui/package.json": front, "ui/Dockerfile": "FROM node:22\n"}))
    assert "Node.js" not in a and a["Angular"][:4] == ["^21.0.1", "–", "2027-06-30", "sans date annoncée, offre tierce"]
    b = _rows(_write(tmp_path / "b", {"package.json": '{"engines": {"node": ">=22"}, "dependencies": {"express": "5", "pg": "8"}}'}))
    assert b["Node.js"][:3] == [">=22 (minimum déclaré)", "oui", "2027-04-30 (dans 128 jours)"]


def test_production_avant_compose_et_mineure_inconnue(tmp_path: Path) -> None:
    root = _write(tmp_path, {
        "docker-compose.yml": "services:\n  db:\n    image: postgres:13\n  cache:\n    image: redis:7-alpine\n  bus:\n    image: confluentinc/cp-kafka:7.6.0\n"
                              "  ui:\n    image: provectuslabs/kafka-ui:0.7\n  proxy:\n    image: nginx:1.27\n",
        "k8s/db.yaml": "apiVersion: apps/v1\nkind: StatefulSet\nmetadata: {name: db}\nspec:\n  template:\n    spec:\n      containers:\n"
                       "        - {name: db, image: 'postgres:17.2'}\n"})
    table = build_support_table(root)
    rows = {r[0].strip("*"): r[1:] for r in support_rows(table, TODAY)}
    assert list(rows) == ["PostgreSQL", "Redis", "Apache Kafka"]
    assert rows["PostgreSQL"][0] == "17.2" and rows["PostgreSQL"][4].startswith("`k8s/db.yaml")
    assert rows["Redis"][2] == "selon la version mineure"
    assert rows["Apache Kafka"][0] == "3.6 (Confluent Platform 7.6.0)" and "2026-02-09 (dépassée), contrat Confluent" == rows["Apache Kafka"][3]
    assert any(n.startswith("Redis, Apache Kafka : version lue dans Docker Compose") for n in support_notes(table, TODAY))


@pytest.mark.parametrize(("image", "expected"), [
    ("docker.io/bitnami/postgresql:16.4.0-debian-12-r3", ("postgresql", "16.4.0")), ("pgvector/pgvector:0.8.0-pg17", ("postgresql", "17")),
    ("mcr.microsoft.com/mssql/server:2022-latest", ("mssqlserver", "2022")), ("gvenzl/oracle-free:23-slim", ("oracle-database", "23")),
    ("registry.access.redhat.com/ubi10/openjdk-21-runtime:1.24-25", ("java", "21")), ("gcr.io/distroless/java21-debian12", ("java", "21")),
    ("localhost:5000/redis", ("redis", "non figée")), ("mysql:latest", ("mysql", "non figée")), ("mongo:8.0@sha256:" + "a" * 64, ("mongodb", "8.0")),
    ("prometheuscommunity/postgres-exporter:v0.15", None), ("acme/orders:16", None), ("mongo-express:1", None),
])
def test_produit_et_version_d_une_image(image: str, expected: tuple[str, str] | None) -> None:
    assert image_product(image) == expected


def test_support_etendu_et_lts_selon_l_editeur() -> None:
    def read(product: str, version: str) -> dict:
        found = find_cycle(product, version)
        assert found is not None
        return support_of(product, found[1], TODAY)

    assert read("mysql", "8.4.3") == {"end": "2029-04-30", "extended": "2032-04-30", "lts": True, "lts_from": None}
    assert read("mssqlserver", "2019") == {"end": "2025-02-28", "extended": "2030-01-08", "lts": None, "lts_from": None}
    assert read("mssqlserver", "2016")["extended"] == "2029-07-17"  # mises à jour de sécurité étendues
    assert read("oracle-jdk", "17")["extended"] == "2029-09-30"
    assert support_of("nodejs", PRODUCTS["nodejs"]["cycles"]["26"], date(2026, 6, 1))["lts_from"] == "2026-10-28"
    assert read("tomcat", "11")["end"] == "none"
    assert find_cycle("mysql", "8") is None and find_cycle("postgresql", "99") is None


def test_catalogue_relu_a_l_identique_et_sans_date_douteuse() -> None:
    catalog = load_eol_catalog()
    assert json.loads(dump_catalog(catalog)) == catalog
    for slug, info in catalog["products"].items():
        assert info["name"] and info["cycles"], slug
        for cycle, entry in info["cycles"].items():
            for key in ("eol", "support", "extended"):
                if isinstance(entry.get(key), str):
                    date.fromisoformat(entry[key])
            assert "eol" in entry, (slug, cycle)


def test_audit_et_tableau_sur_les_memes_dates() -> None:
    inv = {"modules": {"maven": [{"path": "pom.xml", "java_version": "11", "parent": {"artifact_id": "spring-boot-starter-parent", "version": "4.0.1"}}],
                       "dotnet_projects": [{"path": "a.csproj", "target_frameworks": ["net472"]}]}}
    items = {i["technology"]: i for i in evaluate_eol_status(inv, reference_date=TODAY)["items"]}
    assert (items["Java"]["status"], items["Java"]["eol_date"]) == ("supported", "2032-01-31")
    assert (items["Spring Boot"]["status"], items["Spring Boot"]["eol_date"]) == ("approaching_eol", "2026-12-31")
    assert items[".NET"]["status"] == "supported"


def test_tableau_dans_le_daa_et_le_dat(tmp_path: Path) -> None:
    root = _write(tmp_path / "shop", {"pom.xml": POM, "src/main/java/A.java": "class A {}\n"})
    daa = generate_daa(root, tmp_path / "daa")["generated_files"]
    dat = generate_dat(root, tmp_path / "dat")["generated_files"]
    head = "| Composant | Version | LTS | Fin de support | Support étendu | Source |"
    for md, title in ((daa["md"], "Versions et fin de support"), (dat["md"], "### 2.1 Versions et fin de support")):
        text = Path(md).read_text(encoding="utf-8")
        assert title in text and head in text and "| **Java** | 21 | oui | 2031-09-30 | – | `pom.xml:4` |" in text
    for html in (daa["html"], dat["html"]):
        page = Path(html).read_text(encoding="utf-8")
        assert "Fin de support" in page and "2032-06-30, contrat commercial" in page
    for docx in (daa["docx"], dat["docx"]):
        tables = [[c.text.replace("\u200b", "") for c in t.rows[0].cells] for t in Document(docx).tables]
        assert ["Composant", "Version", "LTS", "Fin de support", "Support étendu", "Source"] in tables


def test_pas_de_section_sans_composant(tmp_path: Path) -> None:
    root = _write(tmp_path / "vide", {"src/A.java": "class A {}\n"})
    assert build_support_table(root) == [] and support_markdown([]) == []
    assert "fin de support" not in Path(generate_dat(root, tmp_path / "dat")["generated_files"]["md"]).read_text(encoding="utf-8")
