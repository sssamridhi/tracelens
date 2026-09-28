"""ASGI entry point: ``uvicorn tracelens.main:app``."""

from tracelens.app import create_app

app = create_app()
