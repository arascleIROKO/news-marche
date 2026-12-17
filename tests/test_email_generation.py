from pathlib import Path

import pytest

from main import main
from modules.email_builder import generate_final_email_html
from modules.make_webhook import WebhookConfigurationError, build_payload, send_to_make_webhook
from modules.marche_taux import generate_taux_html
from modules.marches_financiers import generate_financial_markets_html
from modules.weekly_scpi import generate_weekly_scpi_html


def test_final_email_contains_three_sections():
    html = generate_final_email_html(
        generate_financial_markets_html([]),
        generate_taux_html([]),
        generate_weekly_scpi_html([]),
    )

    assert "1. Synthèse des marchés financiers" in html
    assert "2. Marché des taux" in html
    assert "3. Synthese hebdomadaire SCPI" in html


def test_payload_status_warning_when_warnings_present():
    payload = build_payload("Sujet", "<html></html>", ["section indisponible"])

    assert payload["subject"] == "Sujet"
    assert payload["html"] == "<html></html>"
    assert payload["status"] == "warning"
    assert payload["warnings"] == ["section indisponible"]


def test_send_webhook_can_require_specific_url_env(monkeypatch):
    monkeypatch.delenv("MAKE_WEBHOOK_URL_SCPI_DAILY", raising=False)
    monkeypatch.setenv("MAKE_WEBHOOK_URL", "https://example.com/generic")

    with pytest.raises(WebhookConfigurationError):
        send_to_make_webhook(
            "Sujet",
            "<html></html>",
            url_env="MAKE_WEBHOOK_URL_SCPI_DAILY",
            fallback_to_default=False,
        )


def test_main_offline_dry_run(monkeypatch):
    output = Path("email_preview_test.html")
    if output.exists():
        output.unlink()
    monkeypatch.setattr("sys.argv", ["main.py", "--dry-run", "--offline", "--output", str(output)])

    try:
        assert main() == 0
        assert output.exists()
        assert "Synthèse des marchés financiers" in output.read_text(encoding="utf-8")
    finally:
        if output.exists():
            output.unlink()


def test_transactions_sit_between_scpi_article_and_sources(monkeypatch):
    monkeypatch.setattr("modules.weekly_scpi.chat_completion", lambda *a, **k: None)
    from datetime import datetime, timezone

    news = [{
        "title": "Titre source", "link": "https://example.com/a", "source": "Media",
        "published_at": datetime.now(timezone.utc), "category_key": "acquisitions_cessions",
        "category_label": "Acquisitions & cessions immobilières",
    }]
    html = generate_weekly_scpi_html(news, "<p>TABLEAU-TRANSACTIONS</p>")
    assert html.index("RETENIR") < html.index("TABLEAU-TRANSACTIONS") < html.rindex("Titre source")
