"""Slack webhook notifier."""

from __future__ import annotations

from typing import Any, Dict, Optional

from ..config import AppConfig
from ..exceptions import IntegrationError
from .http import JsonHttpClient


class SlackNotifier:
    def __init__(self, config: AppConfig, http_client: Optional[JsonHttpClient] = None) -> None:
        self.config = config
        self.http = http_client or JsonHttpClient(
            max_attempts=config.http_retry_attempts,
            backoff_seconds=config.http_retry_backoff_seconds,
        )

    def send_text(self, text: str) -> Dict[str, Any]:
        if not self.config.slack_webhook_url:
            raise IntegrationError("SLACK_WEBHOOK_URL is not configured")
        return self.http.request_json(
            "POST",
            self.config.slack_webhook_url,
            payload={"text": text},
        )
