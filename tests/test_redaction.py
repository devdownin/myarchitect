"""Tests de détection et de masquage automatique des secrets."""

from __future__ import annotations

from myarchitec.common.redaction import (
    contains_unredacted_secret,
    mask_secret,
    redact_structure,
    redact_text,
    shannon_entropy,
)


def test_mask_secret_keeps_at_most_four_chars() -> None:
    assert mask_secret("AKIAIOSFODNN7EXAMPLE") == "AKIA****…"
    assert mask_secret("short") == "****…"
    assert mask_secret("already****…") == "already****…"


def test_redact_text_masks_common_secret_formats() -> None:
    sample = "\n".join(
        [
            "aws_key = AKIAIOSFODNN7EXAMPLE",
            "github = ghp_1234567890abcdef1234567890abcdef1234",
            "jwt = eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U",
            "db_url = postgresql://appuser:SuperSecretPass99@db.internal:5432/orders",
            'password: "S3cr3tVal!"',
            "API_KEY=abcdef1234567890",
            "-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEA\n-----END RSA PRIVATE KEY-----",
        ]
    )

    res = redact_text(sample)
    assert res.redaction_count >= 7
    assert "AKIAIOSFODNN7EXAMPLE" not in res.text
    assert "AKIA****…" in res.text
    assert "ghp_1234567890abcdef1234567890abcdef1234" not in res.text
    assert "ghp_****…" in res.text
    assert "dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U" not in res.text
    assert "SuperSecretPass99" not in res.text
    assert "S3cr3tVal!" not in res.text
    assert "abcdef1234567890" not in res.text
    assert "MIIEowIBAAKCAQEA" not in res.text
    assert "[REDACTED_PRIVATE_KEY]" in res.text
    assert contains_unredacted_secret(res.text) == []


def test_redact_text_preserves_placeholders() -> None:
    safe_config = "\n".join(
        [
            "spring.datasource.password=${DB_PASSWORD}",
            "jwt.secret={{JWT_SECRET}}",
            "api_key=<your-api-key>",
            "dev_password=changeme",
            "db_url=postgresql://user:${DB_PASS}@localhost:5432/db",
        ]
    )
    res = redact_text(safe_config)
    assert res.redaction_count == 0
    assert res.text == safe_config
    assert contains_unredacted_secret(safe_config) == []


def test_redact_structure_and_entropy() -> None:
    payload = {
        "tool": "gitleaks",
        "matches": [
            {"line": 'token = "ghp_abcdefghijklmnopqrstuvwxyz123456"'},
            {"nested": ["password=MySecretPassword42"]},
        ],
    }
    redacted, count, types = redact_structure(payload)
    assert count == 2
    assert "github_token" in types
    assert "secret_assignment" in types
    assert "ghp_abcdefghijklmnopqrstuvwxyz123456" not in str(redacted)
    assert "MySecretPassword42" not in str(redacted)
    assert shannon_entropy("aaaa") == 0.0
    assert shannon_entropy("aB3$kL9!pQ2@") > 3.0


def test_redact_text_ignores_unquoted_code_call_expressions() -> None:
    code_lines = "\n".join(
        [
            "pwd = match.group(2)",
            'token = os.getenv("API_TOKEN")',
            'password = request.getHeader("X-Auth")',
        ]
    )
    res = redact_text(code_lines)
    assert res.redaction_count == 0
    assert res.text == code_lines
    assert contains_unredacted_secret(code_lines) == []

    real_secrets = 'password = "S3cr3tVal!"\nAPI_KEY=abcdef1234567890'
    res_real = redact_text(real_secrets)
    assert res_real.redaction_count == 2
    assert "S3cr3tVal!" not in res_real.text
    assert "abcdef1234567890" not in res_real.text


def test_redact_text_ignores_multiline_yaml_keys_and_url_paths() -> None:
    openapi_yaml = "\n".join(
        [
            "paths:",
            "  /api/agent/mcp/servers/{connection}/secret:",
            "    patch:",
            "      summary: Rotate server secret",
            "  /api/v1/token:",
            "    post:",
            "      summary: Issue token",
        ]
    )
    res = redact_text(openapi_yaml)
    assert res.redaction_count == 0
    assert res.text == openapi_yaml
    assert contains_unredacted_secret(openapi_yaml) == []

    mixed = openapi_yaml + '\nsecret: S3cr3tToken99\napi_key: "abcdef123456"'
    res_mixed = redact_text(mixed)
    assert res_mixed.redaction_count == 2
    assert "S3cr3tToken99" not in res_mixed.text
    assert "abcdef123456" not in res_mixed.text
    assert contains_unredacted_secret(res_mixed.text) == []


def test_redact_text_detects_lone_pem_header_line() -> None:
    # Analyse ligne à ligne d'un fichier `.key` : seul l'en-tête est visible.
    res = redact_text("-----BEGIN RSA PRIVATE KEY-----")
    assert res.secret_types == ["private_key_pem"]
    assert res.text == "[REDACTED_PRIVATE_KEY]"


def test_redact_text_ignores_pem_header_used_as_code_string() -> None:
    line = 'key = key.replace("-----BEGIN PRIVATE KEY-----", "")'
    assert redact_text(line).redaction_count == 0


def test_redact_text_ignores_ci_variable_references() -> None:
    for line in (
        "-Dsonar.token=$Token",
        "octo create-release --apiKey=$OCTO_API_KEY --server=$SERVER",
        "password: $(DB_PASSWORD)",
        "$headers.Token = $env:NEXUS_TOKEN",
        "set PWD=%BUILD_PWD%",
    ):
        assert redact_text(line).redaction_count == 0, line


def test_redact_text_ignores_type_annotations_and_angular_template_refs() -> None:
    for line in (
        "sendLogin(login: string, pwd: string): Observable<any[]> {",
        "public password :string;",
        "checkPasswordComplexity(password : string) : boolean {",
        '<input type="password" name="pwd" #pwd="ngModel">',
    ):
        assert redact_text(line).redaction_count == 0, line


def test_redact_text_code_context_ignores_identifier_assignments() -> None:
    for line in (
        "listSelected[i].password = capteurPassword;",
        "acceptedCapteur.password = capteur.password;",
        "token = tokens[ 0 ];",
    ):
        assert redact_text(line, code_context=True).redaction_count == 0, line
    # Hors code (fichier de configuration), la même forme reste un secret.
    assert redact_text("password=capteurPassword").redaction_count == 1
    # Un littéral quoté reste un secret, même dans du code.
    assert redact_text('password = "Sup3rS3cret!"', code_context=True).redaction_count == 1


def test_redact_text_ignores_workflow_permission_levels() -> None:
    # `id-token: write` est la permission qui autorise la signature Sigstore, pas un jeton.
    for line in ("    id-token: write", "(`id-token: write`)", "permissions: { contents: read, id-token: write }", "id-token: none"):
        assert redact_text(line).redaction_count == 0, line
    # Une vraie valeur sous la même clé reste un secret.
    assert redact_text("id-token: eyQ9k2LmZp7vX").redaction_count == 1


def test_html_secret_check_reads_displayed_text() -> None:
    import html

    from myarchitec.common.redaction import contains_unredacted_secret_in_html, html_secret_error

    for safe in ('password: "${DB_PWD}"', 'password: ""', "token='$TOKEN'", 'password="changeme"', 'password: "****…"'):
        assert contains_unredacted_secret_in_html(html.escape(safe)) == [], safe
    assert contains_unredacted_secret_in_html('{"d": "password:\\n  valeur"}') == []

    page = "<h2>Sain</h2><p>x</p><h2>Fuite</h2><p>" + html.escape('password: "Sup3rS3cret!"') + "</p>"
    message = html_secret_error(page, "dat.html") or ""
    assert "secret_assignment" in message and "Fuite" in message
    assert "Sain" not in message and "Sup3" not in message
    assert contains_unredacted_secret_in_html(r'{"d": "ligne\npassword=Sup3rS3cret!"}')


def test_redact_text_masks_secret_after_escaped_newline() -> None:
    from myarchitec.common.redaction import contains_unredacted_secret_in_html

    line = r"""mixed = 'x: 1\nsecret: S3cr3tToken99\napi_key: "abcdef123456"'"""
    masked = redact_text(line).text
    assert "S3cr3tToken99" not in masked and "abcdef123456" not in masked
    assert contains_unredacted_secret_in_html(masked) == []
    # Un `\n` au milieu d'une valeur, sans clé derrière, reste dans la valeur masquée
    assert "suite99" not in redact_text(r"password=Abcdef12\nsuite99").text
