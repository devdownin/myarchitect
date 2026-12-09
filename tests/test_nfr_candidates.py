"""ENF candidates tirées des seuils de configuration (ARGOS A0.2)."""

from __future__ import annotations

from pathlib import Path

from myarchitec.repo_mcp.nfr_candidates import config_entries, propose_nfr_candidates
from myarchitec.repo_mcp.server import IMPLEMENTED_TOOLS


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _by_key(result: dict) -> dict[str, dict]:
    return {c["key"]: c for c in result["candidates"]}


def test_seuils_dotnet_et_valeurs_posees_au_deploiement(tmp_path: Path) -> None:
    repo = tmp_path / "passages"
    _write(repo, "Passages.csproj", "<Project Sdk=\"Microsoft.NET.Sdk\"></Project>\n")
    _write(
        repo,
        "App.config",
        "<configuration><appSettings>\n"
        '  <add key="DelaiNormalMaxSeconds" value="2" />\n'
        '  <add key="ToleranceHorodatePassageMinutes" value="15" />\n'
        '  <add key="DureeDeRetentionEnHeurePhoto" value="72" />\n'
        '  <add key="VolumetrieCampagneMax" value="2000" />\n'
        '  <add key="NombreTentativesTechniqueMax" value="3" />\n'
        '  <add key="ServeurFtp" value="ftp.example" />\n'
        "</appSettings>\n"
        '<binding maxReceivedMessageSize="2147483647" />\n'
        "</configuration>\n",
    )
    # Transformation XDT d'Octopus : attributs dans un autre ordre, valeur posée au déploiement.
    _write(
        repo,
        "octopus.transforms.config",
        '<add xdt:Transform="SetAttributes" key="DelaiNormalMaxSeconds" value="#{DelaiNormalMaxSeconds}" />\n',
    )
    _write(repo, "tests/App.config", '<add key="SeuilDeTest" value="1" />\n')

    result = propose_nfr_candidates(repo)
    found = _by_key(result)
    assert set(found) == {
        "DelaiNormalMaxSeconds",
        "ToleranceHorodatePassageMinutes",
        "DureeDeRetentionEnHeurePhoto",
        "VolumetrieCampagneMax",
        "NombreTentativesTechniqueMax",
    }
    delai = found["DelaiNormalMaxSeconds"]
    assert (delai["type"], delai["metric"], delai["unit"]) == ("application", "latency", "s")
    assert delai["threshold"] == {"comparator": "<=", "value": 2}
    assert delai["value_from_deployment"] is True
    assert delai["source"] == "App.config:2"
    assert delai["also_in"] == ["octopus.transforms.config:1"]
    assert delai["to_validate"][0] == "seuil réel en production"
    assert (found["ToleranceHorodatePassageMinutes"]["type"], found["ToleranceHorodatePassageMinutes"]["unit"]) == (
        "business",
        "min",
    )
    assert found["DureeDeRetentionEnHeurePhoto"]["type"] == "architecture"
    assert found["DureeDeRetentionEnHeurePhoto"]["unit"] == "h"
    assert found["NombreTentativesTechniqueMax"]["type"] == "resilience"
    assert result["from_deployment"] == 1
    assert all("data_source" in c["to_validate"] for c in result["candidates"])
    assert "pas des ENF" in result["note"]


def test_spring_kafka_disjoncteur_et_defaut_de_placeholder(tmp_path: Path) -> None:
    repo = tmp_path / "orders"
    _write(repo, "pom.xml", "<project></project>\n")
    _write(
        repo,
        "src/main/resources/application.yml",
        "spring:\n"
        "  kafka:\n"
        "    consumer:\n"
        "      properties:\n"
        "        max.poll.interval.ms: 300000\n"
        "resilience4j:\n"
        "  circuitbreaker:\n"
        "    instances:\n"
        "      payments:\n"
        "        failure-rate-threshold: 50\n"
        "        sliding-window-size: 10\n"
        "orders:\n"
        "  retention-days: ${ORDERS_RETENTION_DAYS:30}\n",
    )
    _write(repo, ".github/workflows/ci.yml", "jobs:\n  build:\n    retention-days: 5\n")

    found = _by_key(propose_nfr_candidates(repo))
    assert set(found) == {
        "spring.kafka.consumer.properties.max.poll.interval.ms",
        "resilience4j.circuitbreaker.instances.payments.failure-rate-threshold",
        "orders.retention-days",
    }
    poll = found["spring.kafka.consumer.properties.max.poll.interval.ms"]
    assert (poll["type"], poll["unit"], poll["threshold"]) == ("kafka", "ms", {"comparator": "<", "value": 300000})
    breaker = found["resilience4j.circuitbreaker.instances.payments.failure-rate-threshold"]
    assert (breaker["type"], breaker["metric"], breaker["unit"]) == ("resilience", "error_rate", "%")
    retention = found["orders.retention-days"]
    assert retention["threshold"]["value"] == 30 and retention["unit"] == "d"
    assert retention["value_from_deployment"] is True


def test_lecture_json_avec_bom(tmp_path: Path) -> None:
    path = tmp_path / "appsettings.json"
    path.write_bytes("\ufeff{\"Kafka\": {\"SeuilAlerte\": 20}}\n".encode("utf-8"))
    assert list(config_entries(path)) == [("Kafka.SeuilAlerte", "20", 1)]


def test_outil_mcp_declare() -> None:
    assert "propose_nfr_candidates" in IMPLEMENTED_TOOLS
