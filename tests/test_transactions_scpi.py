from datetime import date, datetime, timezone

import pytest

from modules import transactions_scpi as tx

TODAY = date(2026, 12, 16)
ARTICLE = {
    "title": "CORUM XL au Danemark",
    "link": "https://example.com/a",
    "source": "Media",
    "published_at": datetime(2026, 12, 15, tzinfo=timezone.utc),
}
TEXT = (
    "La SCPI CORUM XL a acquis le 10 décembre 2026 un immeuble de 19 110 m² à Aalborg "
    "pour 27,8 millions d’euros, soit un loyer de 2,17 M€."
)


def raw(**overrides):
    item = {
        "scpi": "CORUM XL", "operation": "Acquisition", "date": "2026-12-10", "recapitulatif": False,
        "typologie": "bureaux", "adresse": None, "ville": "Aalborg", "pays": "Danemark",
        "surface_m2": 19110, "prix_eur": 27800000, "base_prix": None,
        "loyer_annuel_eur": 2170000, "rendement_pct": None,
    }
    return {**item, **overrides}


def clean(text=TEXT, **overrides):
    return tx._clean_transaction(raw(**overrides), ARTICLE, text, TODAY)


def test_published_values_are_kept():
    item = clean()
    assert (item["surface"], item["prix"], item["loyer"]) == (19110, 27800000, 2170000)
    assert item["date_label"] == "10/12/2026"


def test_invented_values_are_removed():
    item = clean(surface_m2=12345, rendement_pct=6.5, ville="Copenhague", date="2026-11-10")
    assert item["surface"] is None and item["rendement"] is None and item["ville"] == ""
    assert item["date_label"] == "Annonce 15/12/2026"
    assert clean(scpi="Immorente") is None


def test_number_units():
    numbers = tx._numbers_in("10,75 M€, 850 k€, 1.200 m², 94 244 m², 7,80 %, 1,2 milliard")
    assert {10.75e6, 850e3, 1200.0, 94244.0, 7.8, 1.2e9} <= numbers


def test_recap_and_old_operations_are_filtered():
    old = TEXT.replace("décembre", "août")
    assert clean(recapitulatif=True)
    assert clean(recapitulatif=True, date=None) is None
    assert clean(old, recapitulatif=True, date="2026-08-10") is None
    assert clean(old, date="2026-08-10") is None


def test_computed_metrics_are_marked():
    cells = tx._row_cells(clean())
    assert cells[6] == "1 455 €*"
    assert cells[8] == "7,81 %*"
    assert tx._row_cells(clean(surface_m2=None, loyer_annuel_eur=None))[6:] == ["–", "–", "–"]


def test_deduplicate_merges_and_completes():
    merged = tx.deduplicate([clean(prix_eur=None), clean(surface_m2=None)])
    assert len(merged) == 1
    assert merged[0]["surface"] == 19110 and merged[0]["prix"] == 27800000


def test_deduplicate_keeps_distinct_assets_in_same_city():
    assert len(tx.deduplicate([clean(), {**clean(), "surface": 5000.0}])) == 2


def test_invalid_json_does_not_block_other_articles(monkeypatch):
    good = {**ARTICLE, "title": "Bon"}
    monkeypatch.setattr(tx, "collect_transaction_articles", lambda: [ARTICLE, good])
    monkeypatch.setattr(tx, "_fetch_text", lambda url: TEXT)
    valid = '```json\n{"transactions": [{"scpi": "CORUM XL", "operation": "Acquisition", "ville": "Aalborg"}]}\n```'
    monkeypatch.setattr(tx, "chat_completion", lambda s, u, max_tokens: valid if "\nBon\n" in u else "{oops")
    assert len(tx.collect_scpi_transactions()) == 1


def test_llm_outage_is_not_reported_as_no_transaction(monkeypatch):
    monkeypatch.setattr(tx, "collect_transaction_articles", lambda: [ARTICLE])
    monkeypatch.setattr(tx, "_fetch_text", lambda url: TEXT)
    monkeypatch.setattr(tx, "chat_completion", lambda *a, **k: None)
    with pytest.raises(RuntimeError):
        tx.collect_scpi_transactions()


def test_html_rendering():
    html = tx.generate_transactions_html([clean()])
    assert "CORUM XL" in html and "Aalborg, Danemark" in html and "27,80 M€" in html
    assert "Aucune transaction" in tx.generate_transactions_html([])


def test_unreadable_articles_are_not_reported_as_no_transaction(monkeypatch):
    monkeypatch.setattr(tx, "collect_transaction_articles", lambda: [ARTICLE])
    monkeypatch.setattr(tx, "_fetch_text", lambda url: "")
    with pytest.raises(RuntimeError):
        tx.collect_scpi_transactions()


def test_google_decoding_stops_at_first_refusal(monkeypatch):
    calls = []
    monkeypatch.setattr(tx, "_resolve_article_url", lambda link: calls.append(link))
    assert tx._decode_google_links([ARTICLE, ARTICLE]) == []
    assert len(calls) == 1


def test_bing_redirect_is_unwrapped():
    link = "http://www.bing.com/news/apiclick.aspx?tid=1&url=https%3a%2f%2fexample.com%2fa&c=2"
    assert tx._direct_link(link) == "https://example.com/a"


def test_press_release_date_is_labelled_as_announcement():
    item = clean(TEXT.replace("10 décembre", "14 décembre"), date="2026-12-14")
    assert item["date_label"] == "Annonce 15/12/2026"
