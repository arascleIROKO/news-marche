from datetime import date, datetime, timezone

import pytest

from modules import transactions_scpi as tx

TODAY = date(2026, 12, 16)


@pytest.fixture(autouse=True)
def no_real_api_calls(monkeypatch):
    """Aucun appel reel a OpenAI pendant les tests (cout et duree), y compris sur GitHub."""
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    def refuse(*args, **kwargs):
        raise AssertionError("appel reseau OpenAI interdit dans les tests")

    monkeypatch.setattr(tx, "_responses", refuse)
ARTICLE = {
    "title": "CORUM XL au Danemark",
    "link": "https://www.pierrepapier.fr/a",
    "source": "Media",
    "published_at": datetime(2026, 12, 15, tzinfo=timezone.utc),
}
TEXT = (
    "La SCPI CORUM XL a acquis le 10 décembre 2026 un immeuble de 19 110 m² à Aalborg "
    "pour 27,8 millions d’euros, soit un loyer de 2,17 M€. Locataire : Wrist Ship Supply, bail de 6,7 ans."
)


def raw(**overrides):
    item = {
        "scpi": "CORUM XL", "operation": "Acquisition", "date": "2026-12-10", "recapitulatif": False,
        "typologie": "bureaux", "adresse": None, "ville": "Aalborg", "pays": "Danemark",
        "surface_m2": 19110, "prix_eur": 27800000, "base_prix": None,
        "loyer_annuel_eur": 2170000, "rendement_pct": None,
        "locataire": "Wrist Ship Supply, Inconnu", "duree_bail_ans": 6.7,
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
    valid = '```json\n{"transactions": [{"scpi": "CORUM XL", "operation": "Acquisition", "ville": "Aalborg", "surface_m2": 19110, "prix_eur": 27800000, "loyer_annuel_eur": 2170000}]}\n```'
    monkeypatch.setattr(tx, "_llm_text", lambda s, u: valid if "\nBon\n" in u else "{oops")
    assert len(tx.collect_scpi_transactions()) == 1


def test_llm_outage_is_not_reported_as_no_transaction(monkeypatch):
    monkeypatch.setattr(tx, "collect_transaction_articles", lambda: [ARTICLE])
    monkeypatch.setattr(tx, "_fetch_text", lambda url: TEXT)
    monkeypatch.setattr(tx, "_llm_text", lambda *a, **k: None)
    with pytest.raises(RuntimeError):
        tx.collect_scpi_transactions()


def test_html_rendering():
    html = tx.generate_transactions_html([clean()])
    assert "CORUM XL" in html and "Aalborg, Danemark" in html and "27,80 M€" in html
    assert "Wrist Ship Supply · bail 6,7\u00a0ans" in html and "1 acquisition(s)" in html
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


def test_tenant_and_lease_are_checked():
    item = clean()
    assert item["locataire"] == "Wrist Ship Supply" and item["bail"] == 6.7
    assert clean(duree_bail_ans=12)["bail"] is None


def test_missing_rent_or_price_is_derived_and_marked():
    cells = tx._row_cells({**clean(), "loyer": None, "rendement": 7.8})
    assert cells[7] == "2,17\u00a0M€*"
    cells = tx._row_cells({**clean(), "prix": None, "rendement": 7.8})
    assert cells[5] == "27,82\u00a0M€*"


def test_same_surface_merges_despite_city_spelling():
    other = {**clean(), "ville": "Ålborg", "links": ["https://example.com/b"], "prix": None}
    merged = tx.deduplicate([clean(), other])
    assert len(merged) == 1 and merged[0]["links"] == ["https://www.pierrepapier.fr/a", "https://example.com/b"]


def test_discovery_keeps_only_urls_in_period(monkeypatch):
    answer = """Voici : {"operations": [
      {"scpi": "X", "operation": "Acquisition", "ville": "Lyon", "date_annonce": "2026-12-10",
       "urls": ["https://a.fr/x?utm_source=openai", "https://b.fr/y", "https://c.fr", "https://d.fr"]},
      {"scpi": "Y", "operation": "Acquisition", "ville": "Nice", "date_annonce": "2026-09-01", "urls": ["https://e.fr"]}]}"""
    monkeypatch.setattr(tx, "_responses", lambda *a, **k: answer)
    found = tx.discover_articles("France", date(2026, 11, 16), TODAY)
    assert [a["link"] for a in found] == ["https://a.fr/x", "https://b.fr/y", "https://c.fr"]
    assert all(a["title"] == "" for a in found)


def test_enrichment_keeps_only_matching_operation(monkeypatch):
    base = {**clean(), "loyer": None}
    monkeypatch.setattr(tx, "_responses", lambda *a, **k: '{"urls": ["https://x.fr/p"]}')
    monkeypatch.setattr(tx, "_extract_from_article", lambda art, today: [
        {**clean(), "link": art["link"], "links": [art["link"]]},
        {**clean(), "scpi": "Autre SCPI", "link": art["link"], "links": [art["link"]]},
    ])
    enriched = tx.enrich_transaction(base, TODAY)
    assert enriched["loyer"] == 2170000 and "https://x.fr/p" in enriched["links"]


def test_name_and_city_variants_are_merged():
    a = {**clean(), "scpi": "EdR Europa", "ville": "Dresde", "surface": None, "prix": None}
    b = {**clean(), "scpi": "Edmond de Rothschild Europa", "ville": "Dresden", "surface": None, "prix": None,
         "links": ["https://example.com/b"]}
    merged = tx.deduplicate([a, b])
    assert len(merged) == 1 and merged[0]["scpi"] == "Edmond de Rothschild Europa"


def test_majority_wins_when_sources_disagree():
    good = [{**clean(), "links": [f"https://s{i}.fr"]} for i in range(3)]
    wrong = {**clean(), "prix": 205000000.0, "links": ["https://bad.fr"]}
    merged = tx.deduplicate(good + [wrong])
    assert len(merged) == 1 and merged[0]["prix"] == 27800000 and len(merged[0]["links"]) == 4


def test_generic_tenant_descriptions_are_dropped():
    text = TEXT + " Le locataire est un opérateur allemand reconnu du secteur."
    assert clean(text, locataire="un opérateur allemand reconnu du secteur")["locataire"] == ""


def test_plural_and_tenant_variants_are_merged():
    a = {**clean(), "scpi": "Atlantique Murs Régions", "ville": "Wolverhampton", "surface": None, "prix": None,
         "locataire": "Cadent Gas Limited"}
    b = {**clean(), "scpi": "Atlantique Mur Régions", "ville": "Wednesfield", "surface": None, "prix": None,
         "locataire": "Cadent Gas", "links": ["https://example.com/b"]}
    assert len(tx.deduplicate([a, b])) == 1


def test_lot_price_shared_by_several_assets_is_dropped(monkeypatch):
    text = TEXT + " Cession de trois actifs : Aalborg, Odense, Vejle, pour 27,8 millions d’euros au total."
    monkeypatch.setattr(tx, "_fetch_text", lambda url: text)
    rows = [raw(), raw(ville="Odense", surface_m2=None), raw(ville="Vejle", surface_m2=None)]
    monkeypatch.setattr(tx, "_llm_text", lambda s, u: __import__("json").dumps({"transactions": rows}))
    found = tx._extract_from_article({**ARTICLE, "title": ""}, TODAY)
    assert len(found) == 3 and all(t["prix"] is None for t in found)


def test_only_trusted_sources_are_read(monkeypatch):
    calls = []
    monkeypatch.setattr(tx, "_fetch_text", lambda url: calls.append(url) or TEXT)
    assert tx._extract_from_article({**ARTICLE, "link": "https://www.loopnet.com/x"}, TODAY) == []
    assert calls == []
    assert tx.source_name("https://www.corum.fr/actus/x") == "Corum (communiqué)"
    assert tx.source_name("https://www.lesechos.fr/x") == "Les Echos"
    assert tx.source_name("https://pracuj.pl/x") == ""


def test_page_without_scpi_mention_is_ignored(monkeypatch):
    monkeypatch.setattr(tx, "_fetch_text", lambda url: "La foncière Casanova cède un immeuble à Rouen.")
    monkeypatch.setattr(tx, "_llm_text", lambda *a: (_ for _ in ()).throw(AssertionError("LLM appele")))
    assert tx._extract_from_article(ARTICLE, TODAY) == []


def test_rows_with_few_facts_are_hidden(monkeypatch):
    sparse = {**clean(), "prix": None, "loyer": None, "rendement": None, "locataire": "", "bail": None}
    assert not tx._informative(sparse)
    assert tx._informative(clean())


def test_address_does_not_repeat_city():
    cells = tx._row_cells({**clean(), "adresse": "Aalborg"})
    assert cells[3] == "Aalborg, Danemark"


def test_management_company_release_wins_over_other_sources():
    press = [{**clean(), "prix": 28000000.0, "links": [f"https://www.meilleurescpi.com/{i}"]} for i in range(3)]
    official = {**clean(), "links": ["https://www.corum.fr/actus/a"]}
    merged = tx.deduplicate(press + [official])
    assert len(merged) == 1 and merged[0]["prix"] == 27800000
    assert merged[0]["link"] == "https://www.corum.fr/actus/a"
    assert "✓" in tx.generate_transactions_html(merged)
