"""Edge TTS adapter."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import edge_tts

from ...toolkit import WorkflowUnavailableError, outbound_proxy
from .base import SpeakableChunk, SynthesisResult, TTSAdapter

logger = logging.getLogger(__name__)

# Default voice for English female
DEFAULT_VOICE = "en-US-JennyNeural"

# edge-tts reports word offsets and durations in 100ns ticks; 10,000 ticks == 1ms.
_TICKS_PER_MS = 10_000

# Where edge-tts connects. It opens the connection itself.
_SERVICE = "https://speech.platform.bing.com"


def _proxy() -> tuple[str | None, bool]:
    """The proxy in force for the service, and whether it is a SOCKS proxy.

    edge-tts connects through aiohttp, which takes an http(s) proxy by its address and reaches a SOCKS proxy only through a
    connector made for one.
    """
    proxy = outbound_proxy(_SERVICE)
    return proxy, bool(proxy) and proxy.lower().startswith("socks")


def _socks_connector(proxy: str):
    """A connector that reaches the service through the SOCKS proxy at *proxy*, which is given the service's name to resolve.

    edge-tts hands its one connector to a session per stretch of text, and each session closes the connector it was handed.
    This one stays open through those closes; ``finish`` closes it when the speech is done.
    """
    try:
        from aiohttp_socks import ProxyConnector  # noqa: PLC0415 -- needed behind a SOCKS proxy only; a venv may predate it
    except ImportError:
        raise WorkflowUnavailableError(
            "Edge TTS needs the aiohttp-socks package to use a SOCKS proxy. Install requirements.txt."
        ) from None

    class Kept(ProxyConnector):
        async def close(self, *, abort_ssl: bool = False) -> None:
            """What each session asks for on its way out."""

        async def finish(self) -> None:
            await super().close()

    # aiohttp-socks spells the scheme socks5 and has the proxy resolve names, which is what socks5h asks for.
    return Kept.from_url("socks5://" + proxy.partition("://")[2])


@asynccontextmanager
async def _route() -> AsyncIterator[tuple[Any, str | None]]:
    """The connector and the proxy address that send edge-tts through the proxy in force; at most one of the two is set."""
    proxy, socks = _proxy()
    connector = _socks_connector(proxy) if proxy and socks else None
    try:
        yield connector, None if socks else proxy
    finally:
        if connector is not None:
            await connector.finish()


def _format_rate(rate: float) -> str:
    """Convert float rate (1.0 = normal) to edge-tts rate string."""
    pct = int((rate - 1.0) * 100)
    return f"+{pct}%" if pct >= 0 else f"{pct}%"


def _format_pitch(pitch: float) -> str:
    """Convert float pitch (1.0 = normal) to edge-tts pitch string."""
    hz = int((pitch - 1.0) * 50)
    return f"+{hz}Hz" if hz >= 0 else f"{hz}Hz"


class EdgeTTSAdapter(TTSAdapter):
    """TTS adapter using Microsoft Edge's online TTS service via edge-tts."""

    _supports_streaming = True

    async def synthesize(
        self,
        chunks: list[SpeakableChunk],
        voice_id: str,
        language: str = "en-US",
        rate: float = 1.0,
        pitch: float = 1.0,
        **kwargs,
    ) -> SynthesisResult:
        """Synthesize chunks into a complete MP3 file.

        Merges chunks into plain text with punctuation-based pauses, then sends to Edge TTS and buffers the complete MP3 output.
        """
        text = self._chunks_to_text(chunks)

        if not text.strip():
            return SynthesisResult(audio_bytes=b"", content_type="audio/mpeg")

        audio_parts = []
        boundaries: list[dict] = []
        async with _route() as (connector, proxy):
            # boundary defaults to SentenceBoundary; request word-level events so the workflow can align per-word timings. Guarded
            # for an older edge-tts that lacks the kwarg -- without word events the caller estimates timing.
            try:
                communicate = edge_tts.Communicate(
                    text,
                    voice_id or DEFAULT_VOICE,
                    rate=_format_rate(rate),
                    pitch=_format_pitch(pitch),
                    boundary="WordBoundary",
                    connector=connector,
                    proxy=proxy,
                )
            except TypeError:
                communicate = edge_tts.Communicate(
                    text,
                    voice_id or DEFAULT_VOICE,
                    rate=_format_rate(rate),
                    pitch=_format_pitch(pitch),
                    connector=connector,
                    proxy=proxy,
                )
            async for chunk in communicate.stream():
                ctype = chunk.get("type")
                if ctype == "audio":
                    data = chunk.get("data")
                    if isinstance(data, bytes):
                        audio_parts.append(data)
                elif ctype == "WordBoundary":
                    offset = chunk.get("offset") or 0
                    duration = chunk.get("duration") or 0
                    boundaries.append(
                        {
                            "text": chunk.get("text") or "",
                            "start_ms": offset // _TICKS_PER_MS,
                            "end_ms": (offset + duration) // _TICKS_PER_MS,
                        }
                    )

        audio_bytes = b"".join(audio_parts)
        logger.info("Edge TTS: synthesized %d chars → %d bytes MP3 (voice=%s)", len(text), len(audio_bytes), voice_id)

        return SynthesisResult(
            audio_bytes=audio_bytes,
            content_type="audio/mpeg",
            duration_ms=max((int(boundary["end_ms"]) for boundary in boundaries), default=0),
            word_boundaries=boundaries or None,
        )

    async def list_voices(self, language: str = "", **kwargs) -> list[dict]:
        """Return available Edge TTS voices, optionally filtered by language."""
        async with _route() as (connector, proxy):
            voices = await edge_tts.list_voices(connector=connector, proxy=proxy)
        if language:
            lang_prefix = language.split("-")[0]  # "en-US" -> "en"
            voices = [v for v in voices if v["Locale"].startswith(lang_prefix)]
        return [
            {"id": v["ShortName"], "name": v["FriendlyName"], "language": v["Locale"], "gender": v["Gender"]} for v in voices
        ]

    @property
    def backend_name(self) -> str:
        return "Microsoft Edge TTS"
