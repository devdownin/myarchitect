"""Impact d'un commit par composant : graphe d'appels Java/C# et verdicts qui ne prouvent pas une absence."""

from __future__ import annotations

from pathlib import Path
import subprocess
import textwrap

import pytest

from myarchitec.common.errors import AuditError
from myarchitec.repo_mcp.call_graph import build_call_graph
from myarchitec.repo_mcp.commit_impact import analyze_commit_impact, parse_unified_diff


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.email=t@example.org", "-c", "user.name=t", *args],
        cwd=root, check=True, capture_output=True, text=True,
    ).stdout


def _write(root: Path, files: dict[str, str]) -> None:
    for rel, content in files.items():
        path = root / rel
        if content is None:
            path.unlink()
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(content).lstrip("\n"), encoding="utf-8")


def _commit(root: Path, files: dict[str, str], message: str = "c") -> None:
    _write(root, files)
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", message)


def _catalog(name: str) -> str:
    return f"""
    apiVersion: backstage.io/v1alpha1
    kind: Component
    metadata:
      name: {name}
    spec:
      type: service
      lifecycle: production
      owner: team-x
      system: shop
    """


def _pom(artifact: str) -> str:
    return f"<project><modelVersion>4.0.0</modelVersion><artifactId>{artifact}</artifactId></project>\n"


MONEY = """
package acme.common;
public class Money {
  public static long toCents(double v) { return Math.round(v * 100); }
  public static String format(long cents) { return String.format("%d", cents); }
}
"""

BASE_FILES = {
    "pom.xml": """
    <project><modelVersion>4.0.0</modelVersion><artifactId>parent</artifactId><packaging>pom</packaging>
    <modules><module>domains/a/api</module><module>domains/b/api</module><module>shared/common</module></modules>
    </project>
    """,
    "domains/a/api/pom.xml": _pom("orders"),
    "domains/a/api/catalog-info.yaml": _catalog("orders-api"),
    "domains/a/api/src/main/java/acme/orders/OrderController.java": """
    package acme.orders;
    import acme.common.Money;
    import acme.common.PaymentPort;
    public class OrderController {
      private final PaymentPort port;
      public OrderController(PaymentPort port) { this.port = port; }
      public long create(double amount) {
        long c = Money.toCents(amount);
        port.pay(c);
        return c;
      }
    }
    """,
    "domains/b/api/pom.xml": _pom("shipping"),
    "domains/b/api/catalog-info.yaml": _catalog("shipping-api"),
    "domains/b/api/src/main/java/acme/shipping/ShippingListener.java": """
    package acme.shipping;
    public class ShippingListener {
      public void on(String payload) { var service = new ShippingService(); service.ship(payload); }
    }
    """,
    "domains/b/api/src/main/java/acme/shipping/ShippingService.java": """
    package acme.shipping;
    import acme.common.Money;
    public class ShippingService {
      public void ship(String p) { System.out.println(Money.toCents(1.0)); }
    }
    """,
    # Composant déclaré à trois niveaux, hors des modules Maven : c'est son catalog-info qui le délimite.
    "domains/x/y/billing/catalog-info.yaml": _catalog("billing"),
    "domains/x/y/billing/src/main/java/acme/billing/InvoiceJob.java": """
    package acme.billing;
    import acme.common.Money;
    public class InvoiceJob { public String run() { return Money.format(42); } }
    """,
    "shared/common/pom.xml": _pom("common"),
    "shared/common/catalog-info.yaml": _catalog("common"),
    "shared/common/src/main/java/acme/common/Money.java": MONEY,
    "shared/common/src/main/java/acme/common/PaymentPort.java": """
    package acme.common;
    public interface PaymentPort { void pay(long cents); }
    """,
    "shared/common/src/main/java/acme/common/StripePort.java": """
    package acme.common;
    public class StripePort implements PaymentPort {
      public void pay(long cents) { audit(cents); }
      private void audit(long cents) { }
    }
    """,
}


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "mono"
    root.mkdir()
    _git(root, "init", "-q")
    _commit(root, BASE_FILES, "init")
    return root


def _by_path(result: dict) -> dict[str, dict]:
    return {c["path"]: c for c in result["components"]}


def test_un_appel_statique_inter_modules_rend_les_composants_appelants_impactes(repo: Path) -> None:
    _commit(repo, {"shared/common/src/main/java/acme/common/Money.java": MONEY.replace("* 100", "* 1000")})
    result = analyze_commit_impact(repo)
    comps = _by_path(result)

    assert [s["symbol"] for s in result["changed_symbols"]] == ["acme.common.Money#toCents"]
    assert comps["shared/common"]["verdict"] == "modified"
    assert comps["domains/a/api"]["verdict"] == "impacted"
    assert [i["symbol"] for i in comps["domains/a/api"]["impacted"]] == ["acme.orders.OrderController#create"]
    # Deux niveaux : le service appelle toCents, l'écouteur appelle le service (receveur en var).
    b = {i["symbol"]: i["depth"] for i in comps["domains/b/api"]["impacted"]}
    assert b == {"acme.shipping.ShippingService#ship": 1, "acme.shipping.ShippingListener#on": 2}
    assert comps["domains/a/api"]["identity"]["component_id"] == "orders-api"


def test_un_composant_sans_dependance_trouvee_n_est_pas_dit_non_impacte(repo: Path) -> None:
    _commit(repo, {"shared/common/src/main/java/acme/common/Money.java": MONEY.replace("* 100", "* 1000")})
    billing = _by_path(analyze_commit_impact(repo))["domains/x/y/billing"]

    assert billing["verdict"] == "no_dependency_found"
    assert billing["identity"]["component_id"] == "billing"
    assert "pas une preuve d'absence" in billing["note"]


def test_un_appel_par_l_interface_atteint_l_implementation_modifiee(repo: Path) -> None:
    path = "shared/common/src/main/java/acme/common/StripePort.java"
    _commit(repo, {path: BASE_FILES[path].replace("audit(cents);", "audit(cents); audit(cents);")})
    comps = _by_path(analyze_commit_impact(repo))

    assert comps["domains/a/api"]["verdict"] == "impacted"
    impacted = comps["domains/a/api"]["impacted"][0]
    assert impacted["symbol"] == "acme.orders.OrderController#create"
    assert impacted["via"] == "acme.common.PaymentPort#pay"


def test_un_appel_non_resolu_au_nom_d_une_methode_modifiee_est_un_impact_possible(repo: Path) -> None:
    _commit(repo, {"domains/x/y/billing/src/main/java/acme/billing/Batch.java": """
    package acme.billing;
    import java.util.List;
    public class Batch {
      public void run(List<Object> items) { items.forEach(x -> x.toCents(1.0)); }
    }
    """})
    _commit(repo, {"shared/common/src/main/java/acme/common/Money.java": MONEY.replace("* 100", "* 1000")})
    result = analyze_commit_impact(repo)
    billing = _by_path(result)["domains/x/y/billing"]

    assert billing["verdict"] == "possibly_impacted"
    possible = billing["possible"][0]
    assert possible["symbol"] == "acme.billing.Batch#run"
    assert possible["matches"] == ["acme.common.Money#toCents"]
    assert "lambda" in possible["reason"]
    assert result["coverage"]["call_graph_complete"] is False


def test_une_methode_supprimee_rend_ses_anciens_appelants_possiblement_impactes(repo: Path) -> None:
    without_format = MONEY.replace('  public static String format(long cents) { return String.format("%d", cents); }\n', "")
    _commit(repo, {"shared/common/src/main/java/acme/common/Money.java": without_format})
    result = analyze_commit_impact(repo)

    deleted = {s["symbol"]: s["state"] for s in result["changed_symbols"]}
    assert deleted == {"acme.common.Money#format": "deleted"}
    billing = _by_path(result)["domains/x/y/billing"]
    assert billing["verdict"] == "possibly_impacted"
    assert "absente" in billing["possible"][0]["reason"]


def test_un_fichier_hors_java_csharp_est_liste_et_non_analyse(repo: Path) -> None:
    _commit(repo, {"domains/a/api/src/main/resources/application.yml": "server:\n  port: 8080\n"})
    result = analyze_commit_impact(repo)

    entry = result["changed_files"][0]
    assert entry["analyzed"] is False and "non analysé" in entry["reason"]
    assert entry["component"] == "domains/a/api"
    assert _by_path(result)["domains/a/api"]["verdict"] == "modified"
    assert any("non analysé" in r for r in result["coverage"]["reasons"])


def test_la_profondeur_maximale_atteinte_est_signalee(repo: Path) -> None:
    _commit(repo, {"shared/common/src/main/java/acme/common/Money.java": MONEY.replace("* 100", "* 1000")})
    result = analyze_commit_impact(repo, max_depth=1)

    assert result["coverage"]["depth_limit_reached"] is True
    assert "acme.shipping.ShippingListener#on" not in {
        i["symbol"] for c in result["components"] for i in c["impacted"]
    }


def test_le_depot_analyse_n_est_pas_modifie(repo: Path) -> None:
    _commit(repo, {"shared/common/src/main/java/acme/common/Money.java": MONEY.replace("* 100", "* 1000")})
    before = _git(repo, "status", "--porcelain"), _git(repo, "worktree", "list")
    analyze_commit_impact(repo)
    assert (_git(repo, "status", "--porcelain"), _git(repo, "worktree", "list")) == before


def test_un_commit_racine_est_compare_a_l_arbre_vide(tmp_path: Path) -> None:
    root = tmp_path / "solo"
    root.mkdir()
    _git(root, "init", "-q")
    _commit(root, {"src/A.java": "package p;\npublic class A { void m() { } }\n"})
    result = analyze_commit_impact(root)

    assert result["base_rule"] == "commit racine : arbre vide"
    assert {s["symbol"]: s["state"] for s in result["changed_symbols"]} == {"p.A": "added", "p.A#m": "added"}


def test_un_dossier_sans_git_est_refuse(tmp_path: Path) -> None:
    (tmp_path / "A.java").write_text("class A {}", encoding="utf-8")
    with pytest.raises(AuditError) as exc:
        analyze_commit_impact(tmp_path)
    assert exc.value.code == "VALIDATION_FAILED"


def test_csharp_using_et_namespace_entre_deux_composants(tmp_path: Path) -> None:
    root = tmp_path / "net"
    root.mkdir()
    _git(root, "init", "-q")
    service = """
    namespace Shop.Payments {
      public class PaymentService {
        public string Charge(string id) { return Audit(id); }
        private string Audit(string id) { return id; }
      }
    }
    """
    _commit(root, {
        "dotnet/Payments/Payments.csproj": "<Project Sdk=\"Microsoft.NET.Sdk\"></Project>\n",
        "dotnet/Payments/catalog-info.yaml": _catalog("payments"),
        "dotnet/Payments/PaymentService.cs": service,
        "dotnet/Orders/Orders.csproj": "<Project Sdk=\"Microsoft.NET.Sdk\"></Project>\n",
        "dotnet/Orders/catalog-info.yaml": _catalog("orders"),
        "dotnet/Orders/OrderHandler.cs": """
        using Shop.Payments;
        namespace Shop.Orders;
        public class OrderHandler {
          private readonly PaymentService _payments = new PaymentService();
          public string Handle(string id) => _payments.Charge(id);
        }
        """,
    })
    _commit(root, {"dotnet/Payments/PaymentService.cs": service.replace("return id;", "return id.Trim();")})
    comps = _by_path(analyze_commit_impact(root))

    assert comps["dotnet/Orders"]["verdict"] == "impacted"
    assert [i["symbol"] for i in comps["dotnet/Orders"]["impacted"]] == ["Shop.Orders.OrderHandler#Handle"]
    assert comps["dotnet/Orders"]["identity"]["component_id"] == "orders"


def test_le_diff_garde_les_lignes_des_deux_cotes_et_les_renommages() -> None:
    diff = textwrap.dedent("""\
        diff --git a/src/A.java b/src/B.java
        similarity index 90%
        rename from src/A.java
        rename to src/B.java
        --- a/src/A.java
        +++ b/src/B.java
        @@ -3,2 +3,0 @@ class A {
        diff --git a/old/C.cs b/old/C.cs
        deleted file mode 100644
        --- a/old/C.cs
        +++ /dev/null
        @@ -1,4 +0,0 @@
        """)
    renamed, deleted = parse_unified_diff(diff)
    assert (renamed.status, renamed.old_path, renamed.path) == ("renamed", "src/A.java", "src/B.java")
    assert renamed.old_lines == {3, 4} and renamed.new_lines == set()
    assert (deleted.status, deleted.path, deleted.old_lines) == ("deleted", "old/C.cs", {1, 2, 3, 4})


def test_le_graphe_lit_accesseurs_de_record_lombok_et_var() -> None:
    graph = build_call_graph([
        ("p/Order.java", b"package p;\npublic record Order(long total) {}\n"),
        ("p/Dto.java", b"package p;\n@lombok.Data\npublic class Dto { private String name; }\n"),
        ("p/Use.java", b"package p;\npublic class Use {\n"
                       b"  long a(Order o) { return o.total(); }\n"
                       b"  String b(Dto d) { return d.getName(); }\n"
                       b"  long c() { var o = new Order(1); return o.total(); }\n}\n"),
    ])
    callers = {e.source for e in graph.reverse["p.Order#total"]}
    assert callers == {"p.Use#a", "p.Use#c"}
    lombok = graph.non_resolved_calls["getName"][0]
    assert lombok.category == "external_chain" and "Lombok" in lombok.reason
    assert graph.calls["unresolved"] == 0


def test_csharp_chained_conditional_access_does_not_recurse() -> None:
    cs = (
        b"namespace Demo {\n"
        b"  public class Leaf { public string Trim() => \"ok\"; }\n"
        b"  public class Mid { public Leaf? GetLeaf() => new Leaf(); }\n"
        b"  public class Root { public Mid? GetMid() => new Mid(); }\n"
        b"  public class Caller {\n"
        b"    public string? Run(Root? r, Mid? m) {\n"
        b"      var x = r?.GetMid()?.GetLeaf()?.Trim();\n"
        b"      var y = r?.GetMid()?.GetLeaf();\n"
        b"      var z = m?.GetLeaf()?.Trim();\n"
        b"      return x ?? z;\n"
        b"    }\n"
        b"  }\n"
        b"}\n"
    )
    graph = build_call_graph([("Demo/Caller.cs", cs)])
    assert "Demo.Caller#Run" in {e.source for e in graph.reverse["Demo.Root#GetMid"]}
    assert "Demo.Caller#Run" in {e.source for e in graph.reverse["Demo.Mid#GetLeaf"]}
    assert "Demo.Caller#Run" in {e.source for e in graph.reverse["Demo.Leaf#Trim"]}
