"""Bendras HTTP helperis surinkėjams.

`fetch_json()` – GET (arba POST, jei paduotas `data`) su:
  * aiškiu `User-Agent` (be el. pašto),
  * ribotu pakartojimu su eksponentiniu backoff (2, 4, 8 s + jitter)
    TIK esant timeout / ryšio klaidoms / 429 / 5xx,
  * `Retry-After` gerbimu: pauzė = max(backoff, Retry-After); jei serveris
    prašo laukti ilgiau nei MAX_RETRY_AFTER s – iškart `HttpError` (nekartojama),
  * 4xx (išskyrus 429), išpakavimo klaidos ir per daug peradresavimų –
    nekartojama, iškart `HttpError`.
"""
from __future__ import annotations

import email.utils
import json
import logging
import random
import time
from datetime import datetime, timezone
from typing import Any, Callable, Mapping, Optional

import httpx

log = logging.getLogger(__name__)

USER_AGENT = "KuroSargas/0.1 (fuel price app for Lithuania; contact via project README)"
DEFAULT_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "application/json",
    # Be zstd/br – httpx be papildomų paketų jų neišpakuotų.
    "Accept-Encoding": "gzip, deflate",
}
BACKOFF_BASE = 2.0
MAX_RETRY_AFTER = 60.0
MAX_RESPONSE_BYTES = 50 * 1024 * 1024

# Testuose galima pakeisti (monkeypatch), kad nebūtų tikrų pauzių.
_sleep = time.sleep


class HttpError(Exception):
    """HTTP / tinklo / JSON klaida. `status` – HTTP kodas arba None."""

    def __init__(self, message: str, status: Optional[int] = None, url: str = "",
                 retryable: Optional[bool] = None):
        super().__init__(message)
        self.status = status
        self.url = url
        self._retryable = retryable

    @property
    def retryable(self) -> bool:
        if self._retryable is not None:
            return self._retryable
        return self.status is None or self.status == 429 or self.status >= 500


def _parse_retry_after(value: Optional[str]) -> Optional[float]:
    if not value:
        return None
    value = value.strip()
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        dt = email.utils.parsedate_to_datetime(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return max(0.0, (dt - datetime.now(timezone.utc)).total_seconds())
    except (TypeError, ValueError):
        return None


def backoff_delay(attempt: int, retry_after: Optional[float] = None) -> float:
    """attempt=0 -> ~2 s, 1 -> ~4 s, 2 -> ~8 s (+0–1 s jitter).

    Jei yra Retry-After – max(backoff, retry_after), bet ne daugiau MAX_RETRY_AFTER.
    """
    delay = BACKOFF_BASE * (2 ** attempt)
    if retry_after is not None:
        delay = max(delay, min(retry_after, MAX_RETRY_AFTER))
    return delay + random.uniform(0, 1)


def _read_limited(resp: httpx.Response, limit: int, url: str) -> bytes:
    too_big = HttpError(f"Per didelis atsakymas (> {limit} B)", resp.status_code, url,
                        retryable=False)
    cl = resp.headers.get("Content-Length", "").strip()
    if cl.isdigit() and int(cl) > limit:
        raise too_big
    buf = bytearray()
    for chunk in resp.iter_bytes():
        buf += chunk
        if len(buf) > limit:
            raise too_big
    return bytes(buf)


def fetch_json(url: str, *args, **kwargs) -> Any:
    """Parsiunčia ir išparsina JSON (žr. `fetch_json_ex`; grąžina tik JSON)."""
    return fetch_json_ex(url, *args, **kwargs)[0]


def fetch_json_ex(
    url: str,
    params: Optional[Mapping[str, Any]] = None,
    data: Optional[Mapping[str, Any]] = None,
    headers: Optional[Mapping[str, str]] = None,
    timeout: float = 30.0,
    retries: int = 3,
    client: Optional[httpx.Client] = None,
    max_bytes: Optional[int] = None,
    url_check: Optional[Callable[[str], bool]] = None,
) -> Any:
    """Parsiunčia ir išparsina JSON; grąžina `(json, atsakymo_antraštės)`.
    Nepavykus – `HttpError`.

    `max_bytes` – dydžio riba (numatyta MAX_RESPONSE_BYTES) tikrinama PRIEŠ
    skaitant: pagal Content-Length ir srautu (iter_bytes skaitiklis, išpakuoti
    baitai – apsauga ir nuo gzip „bombų“). Viršijus – nekartojama `HttpError`.
    `url_check(final_url)` – galutinis URL po peradresavimų; False -> nekartojama
    `HttpError` (pvz. https -> http peradresavimas).
    """
    hdrs = dict(DEFAULT_HEADERS)
    if headers:
        hdrs.update(headers)
    method = "POST" if data is not None else "GET"
    limit = max_bytes or MAX_RESPONSE_BYTES
    own_client = client is None
    if own_client:
        client = httpx.Client(timeout=timeout, follow_redirects=True)
    try:
        attempt = 0
        while True:
            retry_after = None
            body = b""
            resp_headers: Any = {}
            try:
                with client.stream(method, url, params=params, data=data,
                                   headers=hdrs, timeout=timeout) as resp:
                    status = resp.status_code
                    if status < 400:
                        if url_check is not None and not url_check(str(resp.url)):
                            raise HttpError(f"Neleistinas galutinis URL: {resp.url}",
                                            status, url, retryable=False)
                        body = _read_limited(resp, limit, url)
                        resp_headers = resp.headers
                    else:
                        retry_after = _parse_retry_after(resp.headers.get("Retry-After"))
            except (httpx.DecodingError, httpx.TooManyRedirects) as exc:
                # Ne laikina klaida – kartoti beprasmiška.
                raise HttpError(f"{type(exc).__name__}: {exc}", None, url,
                                retryable=False) from None
            except httpx.RequestError as exc:  # timeout, ryšio, protokolo klaidos
                err = HttpError(f"{type(exc).__name__}: {exc}", None, url)
            else:
                if status < 400:
                    try:
                        return json.loads(body), resp_headers
                    except (ValueError, RecursionError) as exc:  # įsk. per gilų JSON
                        raise HttpError(f"Netinkamas JSON: {type(exc).__name__}: "
                                        f"{str(exc)[:200]}", status, url,
                                        retryable=False) from None
                err = HttpError(f"HTTP {status}", status, url)
            if not err.retryable or attempt >= retries:
                raise err
            if retry_after is not None and retry_after > MAX_RETRY_AFTER:
                raise HttpError(f"{err} (Retry-After {retry_after:.0f} s > "
                                f"{MAX_RETRY_AFTER:.0f} s – nekartojama)",
                                err.status, url, retryable=False)
            delay = backoff_delay(attempt, retry_after)
            log.warning("%s %s: %s – kartojama po %.1f s (%d/%d)",
                        method, url, err, delay, attempt + 1, retries)
            _sleep(delay)
            attempt += 1
    finally:
        if own_client:
            client.close()


def polite_pause(min_s: float = 3.0, max_s: float = 5.0) -> None:
    """Atsitiktinė pauzė tarp užklausų į tą patį serverį."""
    _sleep(random.uniform(min_s, max_s))


def exit_code(statuses) -> int:
    """CLI išėjimo kodas: visi 'ok' -> 0, bent vienas 'error' ir nė vieno ok -> 1, kitaip 2."""
    statuses = [s for s in statuses if s]
    if not statuses or all(s == "error" for s in statuses):
        return 1
    if all(s == "ok" for s in statuses):
        return 0
    return 2
