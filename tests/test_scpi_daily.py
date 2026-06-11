from datetime import datetime, timezone
from pathlib import Path

from main_scpi_daily import main
from modules.email_builder import generate_scpi_daily_email_html
from modules.scpi_daily import daily_lookback_hours, generate_scpi_daily_html


def test_daily_email_offline_contains_sections():
    html = generate_scpi_daily_email_html(generate_scpi_daily_html([]))

    assert "Daily SCPI" in html
    assert "Synthese quotidienne du marche SCPI" in html
    assert "Synthese par categorie" in html
    assert "Sources du jour" in html


def test_daily_lookback_covers_weekend():
    monday = datetime(2026, 6, 8)
    tuesday = datetime(2026, 6, 9)

    assert daily_lookback_hours(monday) == 72
    assert daily_lookback_hours(tuesday) == 24


def test_daily_html_groups_news_as_category_bullets_and_sources():
    news = [
        {
            "title": "Iroko Zen annonce une acquisition logistique",
            "link": "https://example.com/iroko",
            "source": "Exemple Media",
            "published_at": datetime.now(timezone.utc),
            "category_key": "acquisitions_cessions",
            "category_label": "Acquisitions & cessions immobiliÃ¨res",
        }
    ]
    html = generate_scpi_daily_html(news)

    assert "Iroko Zen annonce une acquisition logistique" in html
    assert "Acquisitions &amp; cessions immobiliÃ¨res" in html
    assert "Sources du jour" in html


def test_main_scpi_daily_offline_dry_run(monkeypatch):
    output = Path("daily_scpi_preview_test.html")
    if output.exists():
        output.unlink()
    monkeypatch.setattr(
        "sys.argv", ["main_scpi_daily.py", "--dry-run", "--offline", "--output", str(output)]
    )

    try:
        assert main() == 0
        assert output.exists()
        assert "Daily SCPI" in output.read_text(encoding="utf-8")
    finally:
        if output.exists():
            output.unlink()
