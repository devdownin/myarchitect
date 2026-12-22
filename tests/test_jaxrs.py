"""Routes JAX-RS : classe annotée, interface implémentée, sous-ressource, constantes et droits."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from myarchitec.daa import build_daa_knowledge
from myarchitec.repo_mcp.jaxrs import clean_route
from myarchitec.repo_mcp.spec_surfaces import extract_specification_surfaces

IMPORTS = "import jakarta.ws.rs.*;\nimport jakarta.annotation.security.*;\n"


def _routes(root: Path, files: dict[str, str]) -> dict[str, dict[str, Any]]:
    for rel, text in files.items():
        p = root / "src/main/java/a" / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"package a;\n{text}", encoding="utf-8")
    eps = extract_specification_surfaces(root)["surfaces"]["endpoints"]
    return {f"{e['details']['method']} {e['details']['route']}": e for e in eps if e["kind"] == "jaxrs_http"}


def test_classe_annotee_prefixe_d_application_et_constantes(tmp_path: Path) -> None:
    routes = _routes(tmp_path, {
        "App.java": IMPORTS + '@ApplicationPath("/api") public class App {}',
        "Paths.java": 'public final class Paths { public static final String ROOT = "/orders"; }',
        "OrderResource.java": IMPORTS + """@Path(Paths.ROOT)
public class OrderResource {
  private final OrderService service = null;
  @GET public String list() { return service.all(); }
  @GET @Path("{id: [0-9]{1,9}}") public String get(@PathParam("id") Long id) { return ""; }
  @POST @RolesAllowed({Roles.WRITER, "admin"}) public void create(String body) { }
  @POST @Path("import") public void create(Integer other) { }
  public void notARoute() { }
}""",
        "Roles.java": 'class Roles { static final String WRITER = "order:write"; }',
        "OrderService.java": 'public class OrderService { public String all() { return ""; } }',
    })
    assert set(routes) == {"GET /api/orders", "GET /api/orders/{id}", "POST /api/orders", "POST /api/orders/import"}
    assert routes["POST /api/orders"]["details"]["access"]["roles"] == ["order:write", "admin"]
    assert routes["GET /api/orders"]["details"]["calls"][0]["symbol"] == "OrderService.all"


def test_interface_annotee_la_classe_porte_le_traitement(tmp_path: Path) -> None:
    routes = _routes(tmp_path, {
        "Api.java": IMPORTS + '@Path("things") public interface Api { @GET @Path("{id}") @RolesAllowed("reader") String one(String id); }',
        "ApiImpl.java": 'public class ApiImpl implements Api {\n  @Override\n  public String one(String id) { return ""; } }',
        "Remote.java": IMPORTS + '@Path("remote") public interface Remote { @GET String ping(); }',
    })
    assert list(routes) == ["GET /things/{id}"]  # Remote n'a pas d'implémentation : c'est un service appelé
    ep = routes["GET /things/{id}"]
    assert ep["symbol"] == "ApiImpl.one" and ep["path"].endswith("ApiImpl.java")
    assert ep["details"]["access"]["roles"] == ["reader"]


def test_sous_ressources_imbriquees_et_recursives(tmp_path: Path) -> None:
    routes = _routes(tmp_path, {
        "Users.java": IMPORTS + '@Path("users") public class Users { @Path("{id}") public User user(String id) { return null; } '
                                '@Path("x") public Object any() { return new Extra(); } }',
        "User.java": IMPORTS + 'public class User { @GET public String get() { return ""; } @Path("parent") public User parent() '
                               '{ return this; } @DELETE @Path("tokens/{t}") public void drop(String t) { } }',
        "Extra.java": IMPORTS + "public class Extra { @GET public String get() { return null; } }",
    })
    assert set(routes) == {"GET /users/{id}", "DELETE /users/{id}/tokens/{t}", "GET /users/x"}


def test_montage_inconnu_signale(tmp_path: Path) -> None:
    routes = _routes(tmp_path, {
        "Plugin.java": IMPORTS + 'public class Plugin { @GET @Path("status") public String status() { return ""; } }'})
    assert list(routes) == ["GET /{?}/status"]
    assert routes["GET /{?}/status"]["details"]["route_unresolved"] is True


def test_routes_jaxrs_dans_le_daa(tmp_path: Path) -> None:
    _routes(tmp_path, {"Hello.java": IMPORTS + '@Path("hello") public class Hello { @GET public String hi() { return ""; } }'})
    k = build_daa_knowledge(tmp_path)
    assert [e["route"] for e in k["interfaces"]["endpoints"]] == ["/hello"]


def test_clean_route() -> None:
    assert clean_route("a//{ id : \\d{2} }/b/") == "/a/{id}/b"
    assert clean_route("/") == "/"
