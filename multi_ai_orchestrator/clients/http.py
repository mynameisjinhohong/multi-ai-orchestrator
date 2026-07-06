"""Small JSON HTTP client built on the standard library."""

from __future__ import annotations

import json
import time
from typing import Any, Dict, Optional
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from ..exceptions import IntegrationError, RetriableIntegrationError


class JsonHttpClient:
    def __init__(self, max_attempts: int = 3, backoff_seconds: float = 2.0) -> None:
        self.max_attempts = max(1, max_attempts)
        self.backoff_seconds = max(0.0, backoff_seconds)

    def request_json(
        self,
        method: str,
        url: str,
        headers: Optional[Dict[str, str]] = None,
        payload: Optional[Dict[str, Any]] = None,
        timeout: int = 60,
    ) -> Any:
        raw_body = None
        request_headers = {"Accept": "application/json"}
        if headers:
            request_headers.update(headers)
        if payload is not None:
            raw_body = json.dumps(payload).encode("utf-8")
            request_headers.setdefault("Content-Type", "application/json")
        request = Request(url, method=method.upper(), headers=request_headers, data=raw_body)
        last_error: Optional[Exception] = None
        for attempt in range(1, self.max_attempts + 1):
            try:
                with urlopen(request, timeout=timeout) as response:
                    body = response.read().decode("utf-8") or "{}"
                    try:
                        return json.loads(body)
                    except json.JSONDecodeError:
                        return {"text": body}
            except HTTPError as exc:
                error_body = exc.read().decode("utf-8", errors="replace")
                if exc.code in {429, 500, 502, 503, 504}:
                    last_error = RetriableIntegrationError(f"HTTP {exc.code} for {url}: {error_body}")
                    if attempt < self.max_attempts:
                        time.sleep(self.backoff_seconds * attempt)
                        continue
                    raise last_error from exc
                raise IntegrationError(f"HTTP {exc.code} for {url}: {error_body}") from exc
            except URLError as exc:
                last_error = RetriableIntegrationError(f"Network error for {url}: {exc}")
                if attempt < self.max_attempts:
                    time.sleep(self.backoff_seconds * attempt)
                    continue
                raise last_error from exc
        if last_error is not None:
            raise last_error
        raise IntegrationError(f"Request failed for unknown reason: {url}")
