"""Map request paths to route templates for low-cardinality metric labels.

The table is built from the application's own OpenAPI paths (which are the
fully prefixed templates) plus the plain documentation routes, using
Starlette's public ``compile_path``. Matching against this table avoids
depending on how FastAPI represents included routers internally.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from fastapi import FastAPI
from starlette.routing import Route, compile_path

UNMATCHED = "unmatched"


class RouteTemplates:
    def __init__(self, templates: Iterable[str]) -> None:
        self._entries: list[tuple[re.Pattern[str], str]] = []
        for template in dict.fromkeys(templates):  # de-duplicate, keep order
            regex, _format, _convertors = compile_path(template)
            self._entries.append((regex, template))

    @classmethod
    def from_app(cls, app: FastAPI) -> RouteTemplates:
        templates: list[str] = list(app.openapi().get("paths", {}))
        for route in app.routes:
            if isinstance(route, Route) and route.path not in templates:
                templates.append(route.path)  # /docs, /openapi.json, ...
        return cls(templates)

    @property
    def templates(self) -> list[str]:
        return [template for _regex, template in self._entries]

    def match(self, path: str) -> str:
        for regex, template in self._entries:
            if regex.match(path):
                return template
        return UNMATCHED
