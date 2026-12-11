"""Minimal injectable HTTP transport (stdlib only).

Tests replace ``UrllibTransport`` with a fake so provider behaviour (timeouts,
429s, 5xx, malformed JSON) can be exercised deterministically without network.
"""

from __future__ import annotations

import json
import socket
from dataclasses import dataclass, field
from typing import Mapping
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

MAX_BODY_BYTES = 2_000_000


class TransportError(Exception):
    """Network-level failure (timeout, DNS, connection reset)."""


@dataclass(frozen=True)
class HttpResponse:
    status: int
    body: bytes
    headers: Mapping[str, str] = field(default_factory=dict)

    def json(self) -> object:
        return json.loads(self.body.decode("utf-8"))


class UrllibTransport:
    def request(self, url: str, *, method: str = "GET",
                headers: Mapping[str, str] | None = None,
                timeout: float = 8.0) -> HttpResponse:
        request = Request(url, method=method, headers=dict(headers or {}))
        try:
            with urlopen(request, timeout=timeout) as response:  # noqa: S310 - allowlisted provider URL
                return HttpResponse(
                    status=int(getattr(response, "status", 200)),
                    body=response.read(MAX_BODY_BYTES),
                    headers={key.lower(): value for key, value in response.headers.items()},
                )
        except HTTPError as error:  # 4xx/5xx still carry a body we may inspect
            try:
                body = error.read(MAX_BODY_BYTES)
            except Exception:  # pragma: no cover - defensive
                body = b""
            return HttpResponse(
                status=int(error.code),
                body=body,
                headers={key.lower(): value for key, value in (error.headers or {}).items()},
            )
        except (socket.timeout, TimeoutError) as error:
            raise TransportError("timeout") from error
        except (URLError, OSError) as error:
            raise TransportError(str(getattr(error, "reason", error))) from error
