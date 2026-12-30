"""Détection et masquage automatique des secrets dans les preuves, sorties d'outils et rapports."""

from __future__ import annotations

from dataclasses import dataclass
import html
import math
import re
from typing import Any

PLACEHOLDER_VALUES = frozenset(
    {
        "changeme",
        "change_me",
        "change-me",
        "example",
        "dummy",
        "test",
        "placeholder",
        "your_secret_here",
        "your-api-key",
        "your_api_key_here",
        "changethis",
        "not-set",
        "unused",
        "null",
        "none",
        "true",
        "false",
        "redacted",
        # Variables de référence de template Angular (`#pwd="ngModel"`).
        "ngmodel",
        "ngform",
    }
)

PLACEHOLDER_PREFIXES = ("${", "{{", "<", "ENC(", "vault:")
# Consigne laissée au lecteur d'une documentation : `votre-jeton`, `remplacez-moi`, `your_token`. Un séparateur est
# exigé, et aucun chiffre : `Votre2024!` reste un secret.
PLACEHOLDER_PHRASE_RE = re.compile(r"(?i)^(?:votre|remplace[rz]?|your|replace)(?:[-_][^\W\d_]+)+$")

PEM_PRIVATE_KEY_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
    re.DOTALL,
)
# En-tête PEM seul sur sa ligne : l'analyse ligne à ligne ne voit jamais le bloc complet
# d'un fichier `.key`/`.pem`. Ancré en début de ligne pour ignorer le code qui manipule
# l'en-tête comme une chaîne (`key.replace("-----BEGIN PRIVATE KEY-----", "")`).
PEM_PRIVATE_KEY_HEADER_RE = re.compile(
    r"^[ \t]*-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[ \t]*$",
    re.MULTILINE,
)
AWS_ACCESS_KEY_RE = re.compile(r"\b(AKIA[0-9A-Z]{16})\b")
GITHUB_TOKEN_RE = re.compile(
    r"\b((?:gh[pousr]|github_pat)_[A-Za-z0-9_]{20,})\b"
)
JWT_RE = re.compile(
    r"\b(eyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,})\b"
)
CONNECTION_URI_SECRET_RE = re.compile(
    r"((?:postgres(?:ql)?|mysql|mongodb(?:\+srv)?|amqp|amqps|redis|rediss|sqlserver|https?)://[^:\s/@]+:)([^@\s/]+)(@)"
)
SECRET_ASSIGNMENT_RE = re.compile(
    r"(?i)"
    # `\n`, `\r` ou `\t` écrit dans une chaîne de code colle sa lettre au mot-clé : `"\nsecret: …"`.
    # Un préfixe est admis : `DB_PASSWORD`, `dbPassword`. La clé peut être entre guillemets (JSON).
    r"((?<!/)(?:\b|(?<=\\[nrt])|(?<=[a-z0-9]_)|(?-i:(?<=[a-z0-9])(?=[A-Z])))"
    r"(?:password|passwd|pwd|(?:secret|signing|encryption)[-_]?key|secret|token|api[-_]?key|client[-_]?secret|access[-_]?key|private[-_]?key)\b"
    # Type écrit entre la clé et la valeur : `password: str = "…"` (Python), `token: string = '…'`, `KEY: &str = "…"`.
    r"""(?:[ \t]*:[ \t]*(?:&(?:'static[ \t]+)?)?(?:str|string)(?=[ \t]*=[ \t]*["']))?"""
    r"""(?:["'](?=[ \t]*:))?[ \t]*[:=][ \t]*["']?)"""
    # La valeur s'arrête à un `\n` écrit que suit une autre clé, pour que cette clé soit examinée à son tour.
    # Une valeur déjà masquée s'arrête à la balise HTML qui la suit : la cellule d'après est examinée à son tour.
    r"""([^\s"',;}{)\]<]*(?:\*{4}…?|•{3,})(?=<)|(?:(?!\\[nrt][\w.-]+[ \t]*[:=])[^\s"',;}{)\]])+)"""
    r"""(["']?)"""
)
# Élément XML : `<password>…</password>` (settings.xml, web.config…).
XML_SECRET_RE = re.compile(r"(?i)(<(?:[\w.-]*(?:password|passwd|secret|api[-_]?key|token))>)([^<>\s]{4,})(</)")
# Jetons reconnaissables à leur forme, quel que soit le nom de la variable.
VENDOR_TOKEN_RE = re.compile(
    r"\b(sk_live_[A-Za-z0-9]{16,}|rk_live_[A-Za-z0-9]{16,}|xox[abprs]-[A-Za-z0-9-]{20,}|glpat-[A-Za-z0-9_-]{20,}|AIza[A-Za-z0-9_-]{35})(?![A-Za-z0-9_-])"
)
# Type rendu pour une valeur de repli, écrite après `:` dans une variable ou en second argument de `getenv`.
FALLBACK_KIND = "default_password"
_SENSITIVE_NAME = (r"(?i:(?:[\w.-]*[_.-])?(?:password|passwd|secret|token|api[-_]?key|access[-_]?key|private[-_]?key|secret[-_]?key)"
                   r"|[\w.-]*[_.-]pwd|[\w.]*[a-z0-9](?-i:Password|Secret|Token|ApiKey|SecretKey|Pwd))")
FALLBACK_RE = re.compile(
    rf"(\$\{{{_SENSITIVE_NAME}(?::[-=]?|-))([^\s?+}}\"'$=-][^\s}}\"'$]*)(\}})"
)
# Même repli écrit en C#, Python ou JavaScript.
_FALLBACK_IN_CODE_RE = re.compile(
    rf"""((?:GetEnvironmentVariable|[Cc]onfiguration\s*\[|getenv|environ\.get|getProperty)\s*\(?\s*["'][\w.:-]*?{_SENSITIVE_NAME}["']\s*"""
    rf"""(?:,\s*|[)\]]\s*\?\?\s*)["'])([^"'\s]+)(["'])"""
    rf"""|(process\.env\.{_SENSITIVE_NAME}\s*(?:\|\||\?\?)\s*["'`])([^"'`\s]+)(["'`])"""
)
CODE_CALL_EXPR_RE = re.compile(r"^!?[A-Za-z_$][A-Za-z0-9_$.?!]*(?:<[\w.<>\[\]?]*>)?\(")
# Référence à une variable de CI ou de shell : `$Token`, `$(OCTO_KEY)`, `$env:PAT`, `%PWD_VAR%`.
VARIABLE_REFERENCE_RE = re.compile(
    r"^(?:\$\$?\(?[A-Za-z_][A-Za-z0-9_]*\)?|\$env:[A-Za-z_][A-Za-z0-9_]*|%[A-Za-z_][A-Za-z0-9_]*%)$"
)
# Masque posé par l'outil (`•••`). Une balise peut suivre dans un document HTML, jamais un autre caractère de la valeur.
MASK_RE = re.compile(r"•{3,}(?=$|[<`&|.\\])")
# Emplacement d'un `printf` : `KEY=%s\n`.
_FORMAT_RE = re.compile(r"%[sdqv](?:\\[nrt])*")
# La valeur dit elle-même qu'il n'y a pas de clé : `local-llm-no-key`, `not-needed`.
_ABSENT_KEY_RE = re.compile(r"(?i)(?:^|[-_])(?:no[-_](?:key|token|password|secret|auth)|not[-_](?:needed|used|required)|no[-_]authentication)$")
# Case à remplir écrite en capitales : `__REPLACE_ME__`, `dtn_REPLACE_ME`, `SET_A_PASSWORD_HERE_123`.
_FILL_IN_RE = re.compile(r"REPLACE_?ME|CHANGE_ME|(?:^|_)(?:YOUR|SET|INSERT|PUT)_[A-Z_]+_HERE(?:_\d+)?$|^<?YOUR_[A-Z_]+>?$")
# Référence à une clé rangée ailleurs : `$dex.github.clientSecret`, `$slack-token`. Un chiffre en ferait un mot de passe possible.
_DOTTED_REFERENCE_RE = re.compile(r"^\$[A-Za-z]+(?:[.-][A-Za-z]+)+$")
# Variable de style (`--bui-gray-9`, `var(--shadow--xs)`) ou fichier désigné par son chemin (`/jmx/jmxremote.password`).
_NOT_A_VALUE_RE = re.compile(r"^(?:var\()?--[a-z][\w-]*\)?$|^/[a-z]+(?:[/.-][a-z]+)*/[a-z]+(?:[.-][a-z]+)*$|^[\w./-]+\.(?:md|json|ya?ml|txt|pem|crt|jks|p12)$")
# Compte d'exemple d'une adresse : `postgres://user:password@host`. Les deux moitiés doivent être génériques.
_SAMPLE_USER_RE = re.compile(r"(?i)//(?:(?:db|my)?[-_]?user(?:[-_]?name)?|login|utilisateur|foo)?:$")
_SAMPLE_PASSWORD_RE = re.compile(r"(?i)(?:(?:db|my)?[-_]?(?:pass(?:word|wd)?|pwd|secret)|mot[-_]?de[-_]?passe|bar)$")
# Adresse complète servant de repli : `${DB_URL:-postgres://…`.
_FALLBACK_HEAD_RE = re.compile(r"\$\{[\w.-]+:-?(?:jdbc:)?$")
# La valeur dit elle-même qu'elle ne sert qu'au développement ou aux tests : `dev-only-mcp-token`, `probe-test-token`.
_DEV_VALUE_RE = re.compile(r"(?:[a-z]+[-_])*(?:dev|test|demo|dummy|fake|example|sample|stub|mock)[-_](?:[a-z]+[-_])*(?:key|token|password|passwd|secret)")
_KEYWORD_VALUES = frozenset({"password", "passwd", "secret", "token", "apikey", "api_key"})
# Annotations de type (TypeScript, Kotlin…) : un champ `pwd` ou `password` typé `string`, `any`…
TYPE_ANNOTATION_VALUES = frozenset({"string", "number", "boolean", "any", "unknown", "object"})
# Niveaux de permission d'un workflow GitHub (`id-token: write`) : un mot du vocabulaire, pas un secret.
PERMISSION_VALUES = frozenset({"read", "write", "none"})
# Lecture indexée dans du code, y compris embarqué dans un YAML de CI : `os.environ["CI_VAR"]`.
INDEXED_READ_RE = re.compile(r"^[A-Za-z_][\w.]*\[$")
# Valeur non quotée qui est un identifiant de code : `capteur.password`, `tokens[0`.
CODE_IDENTIFIER_RE = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$.?!]*(?:\[[A-Za-z0-9_$.]*)?$")


@dataclass(frozen=True)
class RedactionResult:
    """Résultat d'une passe de masquage de secrets."""

    text: str
    redaction_count: int
    secret_types: list[str]


def shannon_entropy(value: str) -> float:
    """Calcule l'entropie de Shannon (en bits par caractère) d'une chaîne."""
    if not value:
        return 0.0
    length = len(value)
    counts: dict[str, int] = {}
    for ch in value:
        counts[ch] = counts.get(ch, 0) + 1
    return -sum((c / length) * math.log2(c / length) for c in counts.values())


def mask_secret(value: str, prefix_len: int = 4) -> str:
    """Masque un secret en conservant au maximum `prefix_len` caractères initiaux."""
    if "****" in value or MASK_RE.match(value):
        return value
    if len(value) <= 8:
        return "****…"
    keep = min(prefix_len, max(0, len(value) - 5))
    return f"{value[:keep]}****…"


# Remplace, dans une preuve, une valeur qu'un scanner a reconnue et que `redact_text` ne reconnaît pas toujours.
# Un masque reconnu par `MASK_RE` : un document qui le montre n'est pas bloqué.
HIDDEN_VALUE = "•••••"


def hide_secret(excerpt: str) -> str:
    """Garde le début d'un extrait déjà masqué par un scanner (`GH = "****"`, `REDACTED`), jamais ce qui suit la valeur."""
    head = re.split(r"\*{3,}|\[?REDACTED", excerpt.splitlines()[0] if excerpt else "", maxsplit=1)
    return redact_text(head[0]).text.lstrip() + HIDDEN_VALUE if len(head) == 2 else HIDDEN_VALUE


def _is_placeholder(candidate: str) -> bool:
    stripped = candidate.strip()
    if not stripped or "****" in stripped or MASK_RE.match(stripped):
        return True
    # Valeur citée entre accents graves dans une documentation (`KEY=sk-…`.) ; fin de ligne écrite en PowerShell (`n).
    stripped = re.sub(r"`(?:[nrt]|[.:!?/*-]*)$", "", stripped) or stripped
    if _FORMAT_RE.fullmatch(stripped) or _ABSENT_KEY_RE.search(stripped):
        return True
    if stripped.startswith(PLACEHOLDER_PREFIXES):
        return True
    lowered = stripped.lower()
    if lowered in PLACEHOLDER_VALUES:
        return True
    if re.fullmatch(r"([xX*#.0-])\1{2,}", stripped):  # `XXXXXXX`, `***` : case à remplir
        return True
    if stripped.startswith("REDACTED") or stripped.endswith(("...", "…")):
        return True
    if _FILL_IN_RE.search(stripped) or _DOTTED_REFERENCE_RE.match(stripped):
        return True
    if VARIABLE_REFERENCE_RE.match(stripped) or PLACEHOLDER_PHRASE_RE.match(stripped):
        return True
    return False


def _is_label_or_setting(match: re.Match[str], value: str) -> bool:
    """Vrai pour une clé composée ou entre guillemets dont la valeur est un libellé ou un réglage, pas un secret.

    Libellé d'interface (« Confirmer » sous une clé `confirmPassword`) ou réglage (4096 sous `max_token`) : écarté.
    Une valeur sous `POSTGRES_PASSWORD`, ou avec un chiffre sous une clé JSON `Password`, reste un secret.
    """
    prefix, line = match.group(1), match.string[match.string.rfind("\n", 0, match.start()) + 1 : match.start()]
    if re.search(r"\$\{?[\w.-]*$", line):  # nom d'une variable : `${DB_PASSWORD:?absent}`, `"$PWD":/app`
        return True
    before = line[-1:]
    json_key = bool(re.search(r"""["'][ \t]*:""", prefix))
    camel = before.isalnum()
    if not (json_key or camel or before == "_"):
        return False
    if value.isdigit() and re.match(r"(?i)token", prefix):
        return True
    quoted = prefix.endswith(('"', "'"))
    value = value.rstrip("`")  # `gitlab:projectAccessToken:create`, cité dans une documentation
    if not quoted:
        if value.startswith("(") or camel and "." in value and CODE_IDENTIFIER_RE.match(value):  # `makeToken = (id) =>`
            return True
        if value.isalpha() and re.match(r"[ \t]+[A-Za-z]", match.string[match.end() :]):  # une phrase, pas une valeur
            return True
    # Un nom sans chiffre ni signe : celui d'un Secret Kubernetes sous `existingSecret`, celui d'un cookie.
    return (json_key or camel) and re.sub(r"[-_]", "", value).isalpha()


def _names_itself(match: re.Match[str], value: str) -> bool:
    """Constante de code dont la valeur reprend le nom : ``RESET_PASSWORD = "reset-password"``.

    Le nom doit compter deux mots et la valeur aussi : un mot de passe égal au seul mot « password » reste vu.
    """
    line = match.string[match.string.rfind("\n", 0, match.start()) + 1 : match.end(1)]
    name = re.search(r"([\w$]+)[\"']?[ \t]*[:=][ \t]*[\"']?$", line)
    if name is None or not re.fullmatch(r"[A-Za-z_-]+", value) or not re.search(r"[a-z][A-Z]|[a-zA-Z][-_][a-zA-Z]", value):
        return False
    said, called = (re.sub(r"[^a-z]", "", x.lower()) for x in (value, name[1]))
    return bool(re.search(r"[a-z][A-Z]|[a-zA-Z]_[a-zA-Z]", name[1])) and said.startswith(called)


def _is_sentence(match: re.Match[str], value: str) -> bool:
    """Texte entre guillemets qui parle d'un secret : ``"Invalid or expired token."``, ``'CelerData password'``."""
    quote = match.group(1)[-1]
    if quote not in "\"'":
        return False
    line_end = match.string.find("\n", match.end())
    rest = match.string[match.start(2) : line_end if line_end >= 0 else len(match.string)].split(quote, 1)
    words = rest[0].split()
    return (len(rest) == 2 and len(words) > 1 and not re.search(r"\d", rest[0]) and all(re.fullmatch(r"[^\W_]+(?:['’-][^\W_]+)*[.,:!?]?", w) for w in words)
            and any(re.fullmatch(r"(?i)(?:password|token|secret|key)s?[.,:!?]?", w) for w in words))


def redact_text(text: str, *, code_context: bool = False) -> RedactionResult:
    """Masque tous les secrets reconnus dans un texte et retourne le détail des détections.

    `code_context=True` signale un fichier source (TypeScript, Java, C#…) : une valeur
    non quotée qui est un identifiant (`capteurPassword` affecté à `x.password`) y est une
    affectation de variable, pas un secret littéral. Ne pas l'activer sur les fichiers
    de configuration, où un littéral comme `Secret123` affecté à `password` est bien un secret.
    """
    if not text:
        return RedactionResult(text=text, redaction_count=0, secret_types=[])

    count = 0
    found_types: list[str] = []

    def _record(secret_type: str) -> None:
        nonlocal count
        count += 1
        if secret_type not in found_types:
            found_types.append(secret_type)

    def _replace_pem(match: re.Match[str]) -> str:
        _record("private_key_pem")
        return "[REDACTED_PRIVATE_KEY]"

    def _replace_pem_header(match: re.Match[str]) -> str:
        _record("private_key_pem")
        return "[REDACTED_PRIVATE_KEY]"

    def _replace_aws(match: re.Match[str]) -> str:
        _record("aws_access_key")
        return mask_secret(match.group(1), prefix_len=4)

    def _replace_github(match: re.Match[str]) -> str:
        _record("github_token")
        return mask_secret(match.group(1), prefix_len=4)

    def _replace_jwt(match: re.Match[str]) -> str:
        _record("jwt_token")
        return mask_secret(match.group(1), prefix_len=4)

    def _replace_uri(match: re.Match[str]) -> str:
        pwd = match.group(2)
        # `{password}` ou `{postgres-password.value}` : un gabarit, que le code ou l'outil remplit.
        if _is_placeholder(pwd) or re.fullmatch(r"\{[\w.-]*\}|%\w|%\(\w+\)s", pwd):
            return match.group(0)
        if _SAMPLE_USER_RE.search(match.group(1)) and _SAMPLE_PASSWORD_RE.match(pwd):
            return match.group(0)
        _record(FALLBACK_KIND if _FALLBACK_HEAD_RE.search(match.string[: match.start()]) else "connection_string_password")
        return f"{match.group(1)}{mask_secret(pwd, prefix_len=0)}{match.group(3)}"

    def _replace_vendor(match: re.Match[str]) -> str:
        _record("vendor_token")
        return mask_secret(match.group(1), prefix_len=4)

    def _replace_xml(match: re.Match[str]) -> str:
        value = match.group(2)
        # `<Token>{item.skill}</Token>`, `<Token>skill://</Token>` : un composant d'interface, son contenu n'est pas un jeton.
        if _is_placeholder(value) or value.startswith("{") or value.endswith("://"):
            return match.group(0)
        _record("secret_assignment")
        return f"{match.group(1)}{mask_secret(match.group(2), prefix_len=4)}{match.group(3)}"

    def _replace_assignment(match: re.Match[str]) -> str:
        prefix, value, suffix = match.group(1), match.group(2), match.group(3)
        quoted = prefix.endswith(('"', "'"))
        if _is_label_or_setting(match, value) or _is_sentence(match, value) or _NOT_A_VALUE_RE.match(value.rstrip("`")):
            return match.group(0)
        # `PublicKeyToken=b77a5c561934e089` : identité publique d'une bibliothèque .NET.
        if re.search(r"(?i)public_?key_?$", match.string[: match.start()][-12:]):
            return match.group(0)
        # `badge.svg?token=…` : le jeton d'une image publique.
        if re.search(r"badge[\w./-]*\?(?:[\w=&-]*&)?$", match.string[: match.start()][-200:]):
            return match.group(0)
        if not quoted and CODE_CALL_EXPR_RE.match(value):
            return match.group(0)
        if not quoted and suffix and INDEXED_READ_RE.match(value):
            return match.group(0)
        line_start = match.string[match.string.rfind("\n", 0, match.start()) + 1 : match.start()]
        if not quoted and value.lower() in TYPE_ANNOTATION_VALUES:
            return match.group(0)
        if not quoted and value.rstrip("`.").lower() in PERMISSION_VALUES:
            return match.group(0)
        if code_context and not quoted and (CODE_IDENTIFIER_RE.match(value) or re.match(r"[!+\[(&/:-]|[\w.]+(?:<|\[)", value)):
            return match.group(0)
        # `Arc::from(…)`, `Token::Eof` : du Rust ; un attribut Vue lié (`:token`) : une expression ; `cle-${nom}` : une valeur assemblée.
        if code_context and (not quoted and re.match(r"\w+::", value) or quoted and re.search(r"(?:^|\s):[\w-]*$", line_start) and prefix.endswith('="')
                             or value.startswith("`") and value.endswith("$") and match.string[match.end(2) :].startswith("{")):
            return match.group(0)
        if value.startswith("-----"):  # en-tête d'un fichier de clé cité seul : la clé elle-même est vue par sa forme
            return match.group(0)
        if code_context and quoted and (value.lower() in TYPE_ANNOTATION_VALUES or _names_itself(match, value)):
            return match.group(0)
        # Des mots liés par `_` ou `.` : un nom technique (code d'erreur, clé). Avec des tirets, cela peut être une phrase secrète.
        if code_context and quoted and re.fullmatch(r"[A-Za-z]+(?:[_.][A-Za-z]+)+", value):
            return match.group(0)
        if not quoted and re.fullmatch(r"await|new|![A-Za-z_][\w.]*", value):  # code cité dans une page ou un gabarit
            return match.group(0)
        # « … the token: .npmrc is written by … » : une phrase, pas une valeur.
        if (not quoted and re.search(r":[ \t]+$", prefix) and re.fullmatch(r"[A-Za-z._-]+", value)
                and re.match(r"[ \t]+[a-z]{2,}[ \t]+[a-z]", match.string[match.end():])):
            return match.group(0)
        # Dans du code, une constante dont la valeur est son propre mot-clé nomme un champ ; dans une configuration, c'est un mot de passe faible.
        if code_context and quoted and value.lower() in _KEYWORD_VALUES:
            return match.group(0)
        # En commentaire, un réglage dont la valeur répète le mot-clé est un exemple, que rien ne lit.
        if re.match(r"\s*(?:#|//)", line_start) and value.lower() in _KEYWORD_VALUES:
            return match.group(0)
        # `ok ? 'no token' : `held…`` : les deux branches d'une condition, pas une clé et sa valeur.
        if code_context and re.search(r"\?\s*[\"'][^\"']*$", line_start) and re.search(r"[\"'][ \t]*:", prefix):
            return match.group(0)
        if _is_placeholder(value) or len(value) < 4:
            return match.group(0)
        _record(FALLBACK_KIND if _DEV_VALUE_RE.fullmatch(value.rstrip("`")) else "secret_assignment")
        return f"{prefix}{mask_secret(value, prefix_len=4)}{suffix}"

    def _replace_default(match: re.Match[str]) -> str:
        head, value, tail = (g for g in match.groups() if g is not None)
        # `changeme` compte ici : sans variable, l'application l'accepte. Un nombre ou un booléen est un réglage.
        # `${secret:nom}` désigne un secret rangé ailleurs ; un nom de fichier désigne la clé, il ne la contient pas.
        if head.lower() in ("${secret:", "${token:") or re.search(r"\.(?:pem|key|jks|p12|pfx|crt|cer)$", value, re.I):
            return match.group(0)
        if "****" in value or value.isdigit() and re.search(r"(?i)token|key", head) or value.startswith(("<", "{", "#{")) or value.lower() in ("true", "false", "null", "none", "not-set", "unset"):
            return match.group(0)
        _record(FALLBACK_KIND)
        return f"{head}{mask_secret(value, prefix_len=0)}{tail}"

    result = PEM_PRIVATE_KEY_RE.sub(_replace_pem, text)
    result = PEM_PRIVATE_KEY_HEADER_RE.sub(_replace_pem_header, result)
    result = AWS_ACCESS_KEY_RE.sub(_replace_aws, result)
    result = GITHUB_TOKEN_RE.sub(_replace_github, result)
    result = JWT_RE.sub(_replace_jwt, result)
    result = CONNECTION_URI_SECRET_RE.sub(_replace_uri, result)
    result = VENDOR_TOKEN_RE.sub(_replace_vendor, result)
    result = XML_SECRET_RE.sub(_replace_xml, result)
    result = FALLBACK_RE.sub(_replace_default, result)
    result = _FALLBACK_IN_CODE_RE.sub(_replace_default, result)
    result = SECRET_ASSIGNMENT_RE.sub(_replace_assignment, result)

    return RedactionResult(text=result, redaction_count=count, secret_types=found_types)


def redact_structure(data: Any) -> tuple[Any, int, list[str]]:
    """Applique `redact_text` récursivement sur toute structure JSON-compatible."""
    total_count = 0
    all_types: list[str] = []

    def _merge(types: list[str]) -> None:
        for t in types:
            if t not in all_types:
                all_types.append(t)

    def _walk(node: Any) -> Any:
        nonlocal total_count
        if isinstance(node, str):
            res = redact_text(node)
            total_count += res.redaction_count
            _merge(res.secret_types)
            return res.text
        if isinstance(node, list):
            return [_walk(item) for item in node]
        if isinstance(node, tuple):
            return [_walk(item) for item in node]
        if isinstance(node, dict):
            return {k: _walk(v) for k, v in node.items()}
        return node

    return _walk(data), total_count, all_types


def contains_unredacted_secret(text: str) -> list[str]:
    """Retourne les types de secrets non masqués détectés dans `text` (vide si sain).

    Une valeur de repli est masquée partout où un texte passe par `redact_text`, mais ne bloque pas un document : c'est
    un constat à part (`SEC-002`), pas une fuite.
    """
    return [t for t in redact_text(text).secret_types if t != FALLBACK_KIND]


def contains_unredacted_secret_in_html(page: str) -> list[str]:
    """Comme ``contains_unredacted_secret``, sur le texte que la page affiche et non sur son encodage.

    Un guillemet encodé (``&quot;``) qui ouvre la valeur d'une clé sensible passerait sinon pour un mot de passe, même
    quand la valeur est une variable.
    Les sauts de ligne des données JSON embarquées (``\\n``) sont rétablis pour la même raison.
    """
    return contains_unredacted_secret(html.unescape(page).replace("\\n", "\n"))


def html_secret_error(page: str, name: str) -> str | None:
    """Message d'erreur si ``page`` montre un secret : type et sections, jamais la valeur."""
    types = contains_unredacted_secret_in_html(page)
    if not types:
        return None
    head, *sections = re.split(r"(?=<h2\b)", page)
    places = []
    for section in sections:
        if contains_unredacted_secret_in_html(section):
            title = re.match(r"<h2\b[^>]*>(.*?)</h2>", section, re.DOTALL)
            text = html.unescape(re.sub(r"<[^>]+>", "", title.group(1))).strip() if title else ""
            places.append(redact_text(text).text[:80] or "sans titre")
    if contains_unredacted_secret_in_html(head):
        places.insert(0, "en-tête")
    where = f", section(s) : {' ; '.join(places[:5])}" if places else ""
    return f"Secret détecté dans {name} ({', '.join(types)}{where})."
