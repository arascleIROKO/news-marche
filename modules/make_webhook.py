#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""Envoi du payload email vers un webhook Make."""

from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any

import requests


class WebhookConfigurationError(RuntimeError):
    """Erreur levee quand MAKE_WEBHOOK_URL est absent."""


def build_payload(subject: str, html: str, warnings: list[str] | None = None) -> dict[str, Any]:
    warnings = warnings or []
    return {
        "subject": subject,
        "html": html,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "status": "warning" if warnings else "success",
        "warnings": warnings,
    }


def send_to_make_webhook(
    subject: str,
    html: str,
    warnings: list[str] | None = None,
    url_env: str = "MAKE_WEBHOOK_URL",
) -> dict[str, Any]:
    webhook_url = os.getenv(url_env) or os.getenv("MAKE_WEBHOOK_URL")
    if not webhook_url:
        raise WebhookConfigurationError(f"{url_env} (ou MAKE_WEBHOOK_URL) est absent.")

    payload = build_payload(subject, html, warnings)
    response = requests.post(webhook_url, json=payload, timeout=30)
    response.raise_for_status()
    return {
        "status_code": response.status_code,
        "text": response.text[:500],
    }

