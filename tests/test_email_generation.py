from modules.email_builder import generate_final_email_html
from modules.make_webhook import build_payload
from modules.marche_taux import generate_taux_html
from modules.marches_financiers import generate_financial_markets_html
from modules.weekly_scpi import generate_weekly_scpi_html
from main import main
from pathlib import Path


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

