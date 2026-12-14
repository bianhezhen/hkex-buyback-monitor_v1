"""Allow uvicorn app:app from the project root or pwa/backend."""

from pwa.backend.app import app

__all__ = ["app"]
