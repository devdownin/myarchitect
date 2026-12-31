"""Preuves de conformité en C#, en Python et avec GitLab CI : dépôts exemplaires, puis un défaut à la fois."""

from __future__ import annotations

from pathlib import Path

import pytest
from test_conformity import GOOD, _compliant, _write

from myarchitec.repo_mcp.conformity import RULES, assess
from myarchitec.repo_mcp.conformity_gitlab import read_pipeline

K8S = GOOD["k8s/orders.yml"].replace("/actuator/health/liveness", "/live").replace("/actuator/health/readiness", "/ready")
CI, REL = ".github/workflows/ci.yml", ".github/workflows/release.yml"

DOTNET: dict[str, str] = {
    "src/Acme.Domain/Acme.Domain.csproj": '<Project Sdk="Microsoft.NET.Sdk"></Project>\n',
    "src/Acme.Domain/Order.cs": """using System;
namespace Acme.Domain;
public class Order
{
    public Order(Guid id, int quantity)
    {
        if (quantity < 1) throw new ArgumentException("quantité");
        Id = id; Quantity = quantity;
    }
    public Guid Id { get; }
    public int Quantity { get; }
    public int Price(int unit) => Quantity > 10 ? unit * Quantity * 9 / 10 : unit * Quantity;
}
""",
    "src/Acme.Api/Acme.Api.csproj": """<Project Sdk="Microsoft.NET.Sdk.Web">
  <ItemGroup>
    <PackageReference Include="Npgsql.EntityFrameworkCore.PostgreSQL" Version="9.0.0" />
    <ProjectReference Include="..\\Acme.Domain\\Acme.Domain.csproj" />
  </ItemGroup>
</Project>
""",
    "src/Acme.Api/Program.cs": """var builder = WebApplication.CreateBuilder(args);
builder.Services.AddProblemDetails();
builder.Services.AddControllers();
builder.Services.AddScoped<IOrderService, OrderService>();
var app = builder.Build();
app.UseExceptionHandler();
app.MapControllers();
app.Run();
""",
    "src/Acme.Api/OrderService.cs": """using Acme.Domain;
namespace Acme.Api;
public class OrderService : IOrderService
{
    private readonly OrdersDbContext _db;
    private readonly ILogger<OrderService> _logger;
    public OrderService(OrdersDbContext db, ILogger<OrderService> logger) { _db = db; _logger = logger; }
    public int Price(Order order)
    {
        try { return order.Price(_db.Units.Find(order.Id).Value); }
        catch (DbException e) { _logger.LogError(e, "prix illisible"); throw; }
    }
}
""",
    "src/Acme.Api/OrdersDbContext.cs": """namespace Acme.Api;
public class OrdersDbContext : DbContext
{
    public OrdersDbContext(DbContextOptions<OrdersDbContext> options) : base(options) { }
    public DbSet<Unit> Units => Set<Unit>();
}
public class Unit { public Guid Id { get; set; } public int Value { get; set; } }
""",
    "src/Acme.Api/Migrations/OrdersDbContextModelSnapshot.cs": "[DbContext(typeof(OrdersDbContext))]\npartial class OrdersDbContextModelSnapshot : ModelSnapshot { }\n",
    "src/Acme.Api/OrdersController.cs": """namespace Acme.Api;
public record OrderRequest([Required] Guid? Product, [Range(1, 100)] int Quantity);
public record OrderResponse(Guid Id, int Price);
[ApiController]
[Route("orders")]
public class OrdersController : ControllerBase
{
    private readonly IOrderService _service;
    public OrdersController(IOrderService service) { _service = service; }
    [HttpPost]
    public ActionResult<OrderResponse> Create([FromBody] OrderRequest request, CancellationToken stop) => _service.Create(request);
    [HttpGet("{id}")]
    public async Task<ActionResult<OrderResponse>> Get(Guid id) => await _service.Get(id);
    [HttpDelete("{id}")]
    public IActionResult Delete(Guid id) { return NoContent(); }
}
""",
    "tests/Acme.Tests/Acme.Tests.csproj": '<Project Sdk="Microsoft.NET.Sdk"><ItemGroup><PackageReference Include="xunit" Version="2.9.0" /></ItemGroup></Project>\n',
    "tests/Acme.Tests/OrderServiceTests.cs": """namespace Acme.Tests;
public class OrderServiceTests
{
    private readonly PostgreSqlContainer _db = new PostgreSqlBuilder().WithImage("postgres:17").Build();
    [Fact]
    public void Price() { Assert.Equal(3, new OrderService(Context(), log).Price(order)); }
    [Fact]
    public void Layers() { Assert.True(NetArchTest.Rules.Types.InAssembly(api).GetResult().IsSuccessful); }
}
""",
    "Dockerfile": 'FROM mcr.microsoft.com/dotnet/aspnet:9.0\nUSER 1000\nENTRYPOINT ["dotnet", "Acme.Api.dll"]\n',
    "k8s/orders.yml": K8S,
    CI: GOOD[CI].replace("./mvnw verify", "dotnet test").replace("./mvnw checkstyle:check", "dotnet format --verify-no-changes"),
    REL: GOOD[REL],
}

PYTHON: dict[str, str] = {
    "pyproject.toml": '[project]\nname = "orders"\ndependencies = [\n  "fastapi==0.115.0",\n  "asyncpg==0.30.0",\n]\n',
    "uv.lock": "version = 1\n",
    "orders/domain/order.py": """from dataclasses import dataclass


@dataclass(frozen=True)
class Order:
    quantity: int

    def price(self, unit: int) -> int:
        if self.quantity < 1:
            raise ValueError("quantité")
        return unit * self.quantity * 9 // 10 if self.quantity > 10 else unit * self.quantity
""",
    "orders/service.py": """import logging

from orders.domain.order import Order
from orders.repository import unit_price

logger = logging.getLogger(__name__)


def price_of(order: Order, session) -> int:
    try:
        return order.price(unit_price(session))
    except OSError:
        logger.exception("prix illisible")
        raise
""",
    "orders/repository.py": """from sqlalchemy import create_engine, select
from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    pass


class Unit(Base):
    __tablename__ = "unit"


def unit_price(session) -> int:
    return session.scalar(select(Unit.value))
""",
    "orders/main.py": """from fastapi import FastAPI

app = FastAPI()


@app.exception_handler(Exception)
async def unexpected(request, exc):
    return problem(500)
""",
    "alembic/versions/0001_init.py": 'revision = "0001"\ndown_revision = None\n\n\ndef upgrade():\n    op.create_table("unit")\n',
    "tests/test_orders.py": """import pytest
from testcontainers.postgres import PostgresContainer

from orders.domain.order import Order
from orders.repository import unit_price
from orders.service import price_of


@pytest.fixture
def session():
    with PostgresContainer("postgres:17") as db:
        yield connect(db)


def test_price(session):
    assert unit_price(session) == 2
    assert price_of(Order(3), session) == 6
""",
    "Dockerfile": 'FROM python:3.13-slim\nUSER 1000\nCMD ["uvicorn", "orders.main:app"]\n',
    "k8s/orders.yml": K8S,
    CI: GOOD[CI].replace("./mvnw verify", "uv run pytest").replace("./mvnw checkstyle:check", "lint-imports && ruff check ."),
    REL: GOOD[REL],
}

GITLAB_CI = """include:
  - local: /ci/release.yml
default:
  image: maven:3.9
verify:
  script:
    - ./mvnw verify
  rules:
    - if: $CI_PIPELINE_SOURCE == "merge_request_event"
    - if: $CI_COMMIT_BRANCH == $CI_DEFAULT_BRANCH
quality:
  script: ./mvnw checkstyle:check
scan:
  script:
    - trivy fs --exit-code 1 .
"""
GITLAB_RELEASE = """.release:
  rules:
    - if: $CI_COMMIT_TAG
publish:
  extends: .release
  script:
    - docker build -t "$IMAGE" .
    - docker push "$IMAGE"
    - syft "$IMAGE" -o cyclonedx-json > sbom.json
    - cosign sign --yes "$IMAGE"
  artifacts:
    paths: [sbom.json]
    expire_in: never
"""
GITLAB = {k: v for k, v in GOOD.items() if not k.startswith(".github/")} | {".gitlab-ci.yml": GITLAB_CI, "ci/release.yml": GITLAB_RELEASE}

# Ce que la lecture de Python ou de GitLab ne sait pas établir reste à vérifier.
_NOT_PYTHON = {"STD-005", "STD-008", "STD-009", "STD-024"}


@pytest.mark.parametrize(("files", "expected"), [
    (DOTNET, set(RULES)), (PYTHON, set(RULES) - _NOT_PYTHON), (GITLAB, set(RULES) - {"SC-002"}),
], ids=["dotnet", "python", "gitlab"])
def test_exemplary_repositories(tmp_path: Path, files: dict[str, str], expected: set[str]) -> None:
    found = assess(_write(tmp_path, files))
    assert {k: found[k]["missing"] for k in expected if found[k]["missing"]} == {}
    assert {k for k, v in found.items() if v["compliant"]} == expected


CTRL, SVC, DOM = "src/Acme.Api/OrdersController.cs", "src/Acme.Api/OrderService.cs", "src/Acme.Domain/Order.cs"
API, PROG, TESTS = "src/Acme.Api/Acme.Api.csproj", "src/Acme.Api/Program.cs", "tests/Acme.Tests/OrderServiceTests.cs"
P_SVC, P_TEST, P_MAIN, P_DOM = "orders/service.py", "tests/test_orders.py", "orders/main.py", "orders/domain/order.py"
GL, GLR = ".gitlab-ci.yml", "ci/release.yml"
MR = '    - if: $CI_PIPELINE_SOURCE == "merge_request_event"\n'

DEFECTS = [
    # C# : domaine
    (DOTNET, "STD-003", DOM, "using System;", "using System;\nusing Microsoft.EntityFrameworkCore;"),
    (DOTNET, "STD-003", DOM, "using System;", "using System;\nusing System.Data;"),
    (DOTNET, "STD-003", DOM, "public class Order", "[Microsoft.EntityFrameworkCore.Index] public class Order"),
    (DOTNET, "STD-003", "src/Acme.Domain/Acme.Domain.csproj", "></Project>", '><ItemGroup><PackageReference Include="Dapper" /></ItemGroup></Project>'),
    (DOTNET, "STD-003", API, '    <ProjectReference Include="..\\Acme.Domain\\Acme.Domain.csproj" />\n', ""),
    (DOTNET, "STD-003", DOM, "        if (quantity < 1) throw new ArgumentException(\"quantité\");\n", ""),
    # C# : API
    (DOTNET, "STD-008", CTRL, "[ApiController]\n", ""),
    (DOTNET, "STD-008", CTRL, "[Required] Guid? Product, [Range(1, 100)] int Quantity", "Guid? Product, int Quantity"),
    (DOTNET, "STD-008", CTRL, "int Price)", "List<Unit> Units)"),
    (DOTNET, "STD-008", CTRL, "Task<ActionResult<OrderResponse>>", "Task<IActionResult>"),
    (DOTNET, "STD-008", CTRL, "Task<ActionResult<OrderResponse>>", "Task<ActionResult<Unit>>"),
    (DOTNET, "STD-008", CTRL, "Get(Guid id)", "Get(string id)"),
    (DOTNET, "STD-008", CTRL, "return NoContent();", "return Ok(unit);"),
    (DOTNET, "STD-008", CTRL, '    [HttpDelete("{id}")]\n', ""),
    (DOTNET, "STD-008", PROG, "app.MapControllers();", 'app.MapControllers(); app.MapGet("/x", () => 1);'),
    (DOTNET, "STD-008", PROG, "AddControllers();", "AddControllers().ConfigureApiBehaviorOptions(o => o.SuppressModelStateInvalidFilter = true);"),
    # C# : tests
    (DOTNET, "STD-025", TESTS, "Assert.Equal(3, new OrderService(Context(), log).Price(order));", "new OrderService(Context(), log).Price(order);"),
    (DOTNET, "STD-025", TESTS, "new OrderService(Context(), log)", "Mock.Of<OrderService>()"),
    (DOTNET, "STD-025", TESTS, "    [Fact]\n    public void Price", '    [Fact(Skip = "lent")]\n    public void Price'),
    (DOTNET, "STD-026", TESTS, "new PostgreSqlBuilder()", "null"),
    (DOTNET, "STD-026", TESTS, "Context(), log", "new C(o.UseInMemoryDatabase(\"x\")), log"),
    (DOTNET, "STD-026", API, "  <ItemGroup>\n", '  <ItemGroup>\n    <PackageReference Include="RabbitMQ.Client" Version="7.0.0" />\n'),
    (DOTNET, "STD-026", API, "  <ItemGroup>\n", '  <ItemGroup>\n    <PackageReference Include="Microsoft.Azure.Cosmos" Version="3.0.0" />\n'),
    (DOTNET, "STD-026", CI, "dotnet test", "dotnet build"),
    (DOTNET, "STD-026", CI, "dotnet test", "dotnet test --filter Category=Unit"),
    (DOTNET, "STD-027", CI, "dotnet test", "dotnet build"),
    # Python
    (PYTHON, "STD-003", P_DOM, "from dataclasses import dataclass", "from dataclasses import dataclass\nfrom sqlalchemy import Column"),
    (PYTHON, "STD-003", P_DOM, "from dataclasses import dataclass", "from dataclasses import dataclass\nimport sqlite3"),
    (PYTHON, "STD-003", P_DOM, "from dataclasses import dataclass", "from dataclasses import dataclass\nfrom ..repository import Unit"),
    (PYTHON, "STD-006", P_SVC, '        logger.exception("prix illisible")\n        raise', "        return 0"),
    (PYTHON, "STD-006", P_SVC, '        logger.exception("prix illisible")\n        raise', '        logger.error("prix illisible")\n        return 0'),
    (PYTHON, "STD-006", P_SVC, "        raise", "        raise\n    with contextlib.suppress(OSError):\n        pass"),
    (PYTHON, "STD-006", P_MAIN, "@app.exception_handler(Exception)", "@app.exception_handler(KeyError)"),
    (PYTHON, "STD-006", "admin/main.py", "", "app = FastAPI()\n"),
    (PYTHON, "STD-010", "alembic/versions/0001_init.py", 'revision = "0001"\n', ""),
    (PYTHON, "STD-010", P_MAIN, "app = FastAPI()", "app = FastAPI()\nBase.metadata.create_all(engine)"),
    (PYTHON, "STD-010", P_MAIN, "app = FastAPI()", 'app = FastAPI()\nsession.execute("CREATE TABLE x (id int)")'),
    (PYTHON, "STD-010", "shop/models.py", "", "from django.db import models\nclass Cart(models.Model):\n    pass\n"),
    (PYTHON, "STD-025", P_TEST, "    assert price_of(Order(3), session) == 6\n", ""),
    (PYTHON, "STD-025", P_TEST, "def test_price", "def test_nothing():\n    price_of(1, 2)\n\n\ndef test_price"),
    (PYTHON, "STD-025", P_TEST, "def test_price", "@pytest.mark.skip\ndef test_price"),
    (PYTHON, "STD-026", P_TEST, 'PostgresContainer("postgres:17")', 'create_engine("sqlite://")'),
    (PYTHON, "STD-026", "pyproject.toml", '  "asyncpg==0.30.0",\n', '  "asyncpg==0.30.0",\n  "redis==5.0.0",\n'),
    (PYTHON, "STD-026", CI, "uv run pytest", "uv run pytest -k unit"),
    (PYTHON, "ECO-001", "admin/main.py", "", "app = FastAPI()\n"),
    # Un second langage doit lui aussi satisfaire le critère.
    (GOOD, "STD-003", "tools/api/main.py", "", "from fastapi import FastAPI\napp = FastAPI()\n"),
    (GOOD, "STD-026", "tools/api/main.py", "", "from fastapi import FastAPI\napp = FastAPI()\n"),
    (DOTNET, "STD-008", "pay/main.py", "", "from fastapi import FastAPI\napp = FastAPI()\n"),
    # GitLab
    (GITLAB, "STD-026", GL, "./mvnw verify\n  rules:\n" + MR, "./mvnw verify\n  rules:\n"),
    (GITLAB, "STD-026", GL, "verify:\n", "verify:\n  allow_failure: true\n"),
    (GITLAB, "STD-026", GL, "merge_request_event\"\n", "merge_request_event\"\n      when: manual\n"),
    (GITLAB, "STD-026", GL, "merge_request_event\"\n", "merge_request_event\"\n      changes: [src/**]\n"),
    (GITLAB, "STD-027", GL, "quality:\n", "quality:\n  only: [main]\n"),
    (GITLAB, "STD-027", GL, "quality:\n", ".quality:\n"),
    (GITLAB, "STD-021", GL, "trivy fs --exit-code 1 .", "trivy fs . || true"),
    (GITLAB, "STD-021", GL, "scan:\n", "scan:\n  extends: .inconnu\n"),
    (GITLAB, "SC-001", GLR, "    expire_in: never\n", ""),
    (GITLAB, "SC-001", GLR, '    - cosign sign --yes "$IMAGE"\n', ""),
    (GITLAB, "SC-001", GL, "include:\n", "include:\n  - project: acme/ci\n    file: /release.yml\n"),
    (GITLAB, "SC-001", GL, "scan:\n", "snapshot:\n  script: docker push acme/dev:1\nscan:\n"),
]


@pytest.mark.parametrize(("files", "req", "path", "old", "new"), DEFECTS)
def test_one_defect_is_enough_to_lose_the_conclusion(tmp_path: Path, files: dict[str, str], req: str, path: str, old: str, new: str) -> None:
    files = dict(files)
    if old:
        assert old in files[path]
        files[path] = files[path].replace(old, new)
    else:
        files[path] = new
    found = assess(_write(tmp_path, files))[req]
    assert not found["compliant"]
    assert found["missing"] and all(m["why"] for m in found["missing"])


def test_two_proved_languages_conclude_together(tmp_path: Path) -> None:
    """Java à la racine, .NET à côté : chacun prouve les mêmes exigences, la CI lance les deux."""
    dotnet = {k: v for k, v in DOTNET.items() if k.endswith((".cs", ".csproj"))}
    both = {**GOOD, **dotnet, CI: GOOD[CI].replace("      - run: ./mvnw verify\n", "      - run: ./mvnw verify\n      - run: dotnet test\n")}
    assert {"STD-003", "STD-005", "STD-006", "STD-008", "STD-009", "STD-010", "STD-025", "STD-026", "STD-027"} <= _compliant(_write(tmp_path / "a", both))
    assert "STD-026" not in _compliant(_write(tmp_path / "b", {**both, CI: GOOD[CI]}))


def test_an_inherited_api_controller_counts(tmp_path: Path) -> None:
    text = DOTNET[CTRL].replace("[ApiController]\n", "").replace(": ControllerBase", ": ApiBase")
    files = {**DOTNET, CTRL: text, "src/Acme.Api/ApiBase.cs": "[ApiController]\npublic abstract class ApiBase : ControllerBase { }\n"}
    assert "STD-008" in _compliant(_write(tmp_path, files))


@pytest.mark.parametrize(("text", "events", "optional"), [
    ("t:\n  script: x\n", {"pull_request", "push", "tag"}, False),
    ("t:\n  script: x\n  only: [merge_requests]\n", {"pull_request"}, False),
    ("t:\n  script: x\n  except: [tags]\n", {"pull_request", "push"}, False),
    ("t:\n  script: x\n  rules:\n    - if: $CI_COMMIT_TAG\n      when: never\n    - when: always\n", {"pull_request", "push", "schedule"}, False),
    ("t:\n  script: x\n  rules:\n    - if: $DEPLOY == 'yes'\n", set(), False),
    ("t:\n  script: x\n  rules:\n    - if: $SKIP\n      when: never\n    - when: on_success\n", {"pull_request", "push", "tag", "schedule"}, True),
    ("t:\n  script: x\n  rules:\n    - !reference [.r, rules]\n", set(), True),
    ("workflow:\n  rules:\n    - if: $CI_COMMIT_TAG\nt:\n  script: x\n", {"tag"}, False),
    (".b:\n  allow_failure: true\n  script: x\nt:\n  extends: .b\n", {"pull_request", "push", "tag"}, True),
])
def test_gitlab_events(text: str, events: set[str], optional: bool) -> None:
    pipeline = read_pipeline({".gitlab-ci.yml": text}.get)
    assert pipeline is not None
    job, = pipeline.jobs
    assert (set(job.events), job.optional) == (events, optional)


def test_gitlab_says_what_it_could_not_read() -> None:
    pipeline = read_pipeline({".gitlab-ci.yml": "include:\n  - remote: https://x.io/a.yml\n  - template: Security/SAST.gitlab-ci.yml\n  - local: /absent.yml\n"}.get)
    assert pipeline is not None
    assert pipeline.unread == ["https://x.io/a.yml", "absent.yml"]
    assert pipeline.templates == ["Security/SAST.gitlab-ci.yml"]
    assert read_pipeline({}.get) is None
