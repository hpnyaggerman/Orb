"""Outside media fetched for the browser and kept on disk."""

from .store import RemoteMedia, RemoteMediaError, fetch

__all__ = ["RemoteMedia", "RemoteMediaError", "fetch"]
