from abc import ABC, abstractmethod


class BaseSttProvider(ABC):
    @property
    @abstractmethod
    def name(self) -> str:
        """Provider name for tracing and response metadata."""

    @abstractmethod
    async def transcribe(self, audio_bytes: bytes, filename: str) -> str | None:
        """Transcribe an audio payload into plain text."""
