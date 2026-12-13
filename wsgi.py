"""WSGI entry point used by Gunicorn and Flask CLI."""

from Backend.app import app

__all__ = ["app"]
