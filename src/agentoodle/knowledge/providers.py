"""Provider contracts for future knowledge integrations such as OpenCortyx and AutoOntology."""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class KnowledgeProvider(ABC):
    name: str

    @abstractmethod
    async def ingest(self, source: dict[str, Any]) -> dict[str, Any]:
        """Ingest source material and return provider metadata."""

    @abstractmethod
    async def search(self, query: str, scope: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        """Search indexed knowledge."""


class OpenCortyxProvider(KnowledgeProvider):
    """Integration placeholder; wire this to OpenCortyx when its API is ready."""

    name = "opencortyx"

    async def ingest(self, source: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError("OpenCortyx integration is intentionally deferred in this MVP")

    async def search(self, query: str, scope: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        raise NotImplementedError("OpenCortyx integration is intentionally deferred in this MVP")


class NVIDIAAutoOntologyProvider(KnowledgeProvider):
    """Integration placeholder for an NVIDIA AutoOntology service or workflow."""

    name = "nvidia_auto_ontology"

    async def ingest(self, source: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError("NVIDIA AutoOntology integration is a future adapter")

    async def search(self, query: str, scope: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        raise NotImplementedError("NVIDIA AutoOntology integration is a future adapter")
