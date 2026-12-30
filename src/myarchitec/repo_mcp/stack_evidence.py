"""Ce qui, dans un fichier, prouve une brique technique réellement employée par l'application."""

from __future__ import annotations

import json
import re

from .db_access import is_test_path

_OUTSIDE = re.compile(r"(?:^|/)(?:\.github|\.circleci|docs?)/|(?:^|/)(?:\.gitlab-ci\.ya?ml|azure-pipelines[^/]*\.ya?ml)$|(?:^|/)[^/]+\.tests?/", re.I)
_XML_COMMENT = re.compile(r"<!--.*?-->", re.S)
_HASH_COMMENT = re.compile(r"(?m)(?:^|(?<=\s))#.*$")
_SLASH_COMMENT = re.compile(r"/\*.*?\*/|(?m:(?:^|(?<=\s))//.*$)", re.S)
_POM_DEPENDENCY = re.compile(r"<dependency>.*?</dependency>", re.S)
_POM_TEST_SCOPE = re.compile(r"<scope>\s*test\s*</scope>")
_GRADLE_TEST = re.compile(r"(?m)^\s*[\"']?(?:test|integrationTest|androidTest)\w*(?:Implementation|Api|CompileOnly|RuntimeOnly|Compile|Runtime)\b.*$")


def stack_text(rel: str, text: str) -> str:
    """Le texte où chercher une base, un broker ou un framework. Vide si le fichier ne décrit pas l'application.

    Les tests, la CI et la documentation nomment des briques que l'application n'emploie pas. Un commentaire non
    plus ne prouve rien : « sans spring-kafka » dit même le contraire. Une dépendance de portée `test` est retirée.
    """
    if is_test_path(rel) or _OUTSIDE.search(rel):
        return ""
    name = rel.rsplit("/", 1)[-1].lower()
    if name.endswith((".xml", ".csproj", ".fsproj", ".props")):
        text = _XML_COMMENT.sub(" ", text)
        if name == "pom.xml":
            text = _POM_DEPENDENCY.sub(lambda m: " " if _POM_TEST_SCOPE.search(m.group(0)) else m.group(0), text)
    elif name == "package.json":  # le nom du projet et ses liens (`kafka-ui`) ne sont pas des dépendances
        try:
            data = json.loads(text)
        except ValueError:
            return text
        if isinstance(data, dict):
            text = json.dumps({k: v for k, v in data.items() if k.endswith("ependencies") or k in ("workspaces", "resolutions", "overrides")}, indent=1)
    elif name.endswith((".gradle", ".kts")):
        text = _GRADLE_TEST.sub("", _SLASH_COMMENT.sub(" ", text))
    elif name.endswith((".yml", ".yaml", ".properties", ".toml", ".txt")):
        text = _HASH_COMMENT.sub("", text)
    return text
