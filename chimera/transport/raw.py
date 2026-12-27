"""Raw byte transport.

No HTTP client library appears anywhere in this file, and that is the whole
point. ``requests``, ``httpx`` and friends normalise what we are trying to
measure: they fix up Content-Length, reject a header with a NUL in it, reorder
or re-case field names, and refuse to send a malformed request line at all. A
differential fuzzer that lets a client library pre-clean its inputs is measuring
the client library.

So: open a socket, write the exact bytes, read until the peer stops talking.
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass
from enum import Enum


class Delivery(str, Enum):
    """What happened at the wire level, before any parsing judgement."""

    JSON = "json"
    """Witness answered and its body parsed as the contract JSON."""

    NON_JSON = "non_json"
    """Witness answered, but not with a contract report (its HTTP layer, a 400
    page, a stack trace). Means: rejected before the app handler ran."""

    EMPTY = "empty"
    """Connection accepted, closed with no bytes written."""

    TIMEOUT = "timeout"
    """Peer never finished responding. Often a parser waiting for more body
    than Content-Length promised -- itself a finding."""

    REFUSED = "refused"
    """Nothing listening. A witness that died, which the campaign must notice
    rather than silently score as a rejection."""

    RESET = "reset"
    """Peer tore the connection down mid-exchange."""


@dataclass
class Response:
    witness: str
    delivery: Delivery
    edge: str = "direct"
    status_code: int | None = None
    raw: bytes = b""
    report: dict | None = None
    error: str | None = None
    elapsed_ms: float = 0.0

    @property
    def body(self) -> bytes:
        idx = self.raw.find(b"\r\n\r\n")
        return self.raw[idx + 4 :] if idx != -1 else b""


@dataclass
class WitnessEndpoint:
    """One observation point: a witness reached through one edge.

    ``name`` is the witness; ``edge`` is what fronts it. Neither alone
    identifies the observation -- see ``pair_id``.
    """

    name: str
    host: str
    port: int
    edge: str = "direct"
    """The edge this endpoint is reached through. 'direct' means no
    intermediary, which is the control."""

    lang: str = ""
    framework: str = ""
    parser: str = ""
    """The body parser this witness actually exercises.

    This, not ``framework``, is the unit of independent evidence. Several
    frameworks share one parser -- go-gin and go-nethttp are both
    mime/multipart, node-express and node-fastify are both busboy -- so a
    15-against-5 witness split can be a 3-against-2 parser split. Reporting the
    first without the second overstates every finding."""

    @property
    def pair_id(self) -> str:
        """``edge/witness`` -- the identity of one observation point.

        Everything downstream keys on this rather than on the witness name,
        because the same parser behind two edges can answer differently and
        collapsing them would hide exactly the effect the edge layer exists to
        measure.
        """
        return f"{self.edge}/{self.name}"


@dataclass
class TransportConfig:
    connect_timeout: float = 3.0
    read_timeout: float = 5.0
    read_chunk: int = 65536
    max_response: int = 1 << 20
    settle_ms: int = 0
    """Pause after writing, before reading. Non-zero forces the request to
    arrive as a complete unit; zero lets the kernel coalesce naturally."""


async def send_once(
    endpoint: WitnessEndpoint,
    payload: bytes,
    config: TransportConfig | None = None,
) -> Response:
    """Deliver ``payload`` byte-for-byte to one endpoint and read the reply."""
    config = config or TransportConfig()
    started = time.perf_counter()

    def finish(delivery: Delivery, **kw) -> Response:
        return Response(
            witness=endpoint.name,
            edge=endpoint.edge,
            delivery=delivery,
            elapsed_ms=(time.perf_counter() - started) * 1000,
            **kw,
        )

    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(endpoint.host, endpoint.port),
            timeout=config.connect_timeout,
        )
    except (ConnectionRefusedError, OSError) as exc:
        return finish(Delivery.REFUSED, error=f"{type(exc).__name__}: {exc}")
    except TimeoutError:
        return finish(Delivery.TIMEOUT, error="connect timeout")

    try:
        writer.write(payload)
        await writer.drain()
        if config.settle_ms:
            await asyncio.sleep(config.settle_ms / 1000)

        chunks: list[bytes] = []
        total = 0
        try:
            while total < config.max_response:
                chunk = await asyncio.wait_for(
                    reader.read(config.read_chunk), timeout=config.read_timeout
                )
                if not chunk:
                    break
                chunks.append(chunk)
                total += len(chunk)
        except TimeoutError:
            raw = b"".join(chunks)
            if not raw:
                return finish(Delivery.TIMEOUT, error="read timeout, no bytes")
            return finish(
                Delivery.TIMEOUT, raw=raw, status_code=_status(raw), error="read timeout, partial"
            )

        raw = b"".join(chunks)
        if not raw:
            return finish(Delivery.EMPTY)

        status = _status(raw)
        report = _extract_report(raw)
        if report is None:
            return finish(Delivery.NON_JSON, raw=raw, status_code=status)
        return finish(Delivery.JSON, raw=raw, status_code=status, report=report)

    except (ConnectionResetError, BrokenPipeError) as exc:
        return finish(Delivery.RESET, error=f"{type(exc).__name__}: {exc}")
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except (ConnectionResetError, BrokenPipeError, OSError):
            pass


async def broadcast(
    endpoints: list[WitnessEndpoint],
    payload: bytes,
    config: TransportConfig | None = None,
) -> dict[str, Response]:
    """Send the same bytes to every endpoint concurrently.

    Keyed on ``pair_id`` (``edge/witness``), because the same witness reached
    through two edges is two observations and must not collapse into one.

    Concurrency is safe because each endpoint is a separate socket with no
    shared state, and it keeps a whole round within one read timeout instead of
    one timeout per endpoint. With several edges configured the round is the
    cross product, so a 20-witness fleet behind 3 edges is 60 sockets.
    """
    results = await asyncio.gather(
        *(send_once(ep, payload, config) for ep in endpoints),
        return_exceptions=True,
    )
    out: dict[str, Response] = {}
    for ep, res in zip(endpoints, results, strict=True):
        if isinstance(res, BaseException):
            out[ep.pair_id] = Response(
                witness=ep.name,
                edge=ep.edge,
                delivery=Delivery.RESET,
                error=f"{type(res).__name__}: {res}",
            )
        else:
            out[ep.pair_id] = res
    return out


def _status(raw: bytes) -> int | None:
    if not raw.startswith(b"HTTP/"):
        return None
    try:
        return int(raw.split(b" ", 2)[1])
    except (IndexError, ValueError):
        return None


def _extract_report(raw: bytes) -> dict | None:
    """Pull the contract JSON out of a response.

    Tolerant on purpose: some frameworks emit a chunked body, some add a
    trailing newline, some answer 400 with the report attached anyway. The
    contract only requires that a JSON object with a ``witness`` key appears in
    the body.
    """
    idx = raw.find(b"\r\n\r\n")
    body = raw[idx + 4 :] if idx != -1 else raw

    for candidate in (body, _dechunk(body)):
        if not candidate:
            continue
        start = candidate.find(b"{")
        end = candidate.rfind(b"}")
        if start == -1 or end <= start:
            continue
        try:
            doc = json.loads(candidate[start : end + 1])
        except (json.JSONDecodeError, UnicodeDecodeError):
            continue
        if isinstance(doc, dict) and "witness" in doc:
            return doc
    return None


def _dechunk(body: bytes) -> bytes:
    """Best-effort chunked-transfer decode."""
    out = bytearray()
    pos = 0
    while pos < len(body):
        eol = body.find(b"\r\n", pos)
        if eol == -1:
            break
        try:
            size = int(body[pos:eol].split(b";")[0], 16)
        except ValueError:
            return bytes(out)
        if size == 0:
            break
        out += body[eol + 2 : eol + 2 + size]
        pos = eol + 2 + size + 2
    return bytes(out)
