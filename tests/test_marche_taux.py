"""Garde-fous du bloc "Marche des taux" : aucune valeur douteuse ne doit etre publiee."""

from datetime import datetime, timedelta

import pandas as pd
import pytest

import modules.marche_taux as mt


def daily(values, end=None):
    end = pd.Timestamp(end or datetime.now()).normalize()
    dates = pd.bdate_range(end=end, periods=len(values))
    return pd.Series([float(v) for v in values], index=dates)


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("appel reseau interdit dans les tests")

    monkeypatch.setattr(mt.requests, "get", refuse)


def test_stale_value_is_rejected():
    old = daily([2.4] * 10, end=datetime.now() - timedelta(days=20))
    with pytest.raises(mt.CheckFailed, match="plus de 7 jours"):
        mt.check_fresh(old, 7)


def test_frozen_market_rate_is_rejected():
    with pytest.raises(mt.CheckFailed, match="figee"):
        mt.check_not_frozen(daily([4.40, 4.41, 4.41, 4.41, 4.41, 4.41]))
    assert mt.check_not_frozen(daily([4.40, 4.41, 4.43, 4.41, 4.45, 4.44]))


def test_abnormal_jump_and_out_of_range_are_rejected():
    with pytest.raises(mt.CheckFailed, match="saut"):
        mt.check_no_jump(daily([3.1, 3.12, 3.11, 4.4]), 0.35)
    with pytest.raises(mt.CheckFailed, match="plage"):
        mt.check_range(44.1, -1, 10)


def test_cross_check_blocks_a_disagreement_between_sources():
    primary = daily([2.90, 2.92, 2.94])
    assert mt.cross_check(primary, daily([2.94]), 0.015, "Boursorama")
    with pytest.raises(mt.CheckFailed, match="ecart"):
        mt.cross_check(primary, daily([2.80]), 0.015, "Boursorama")


def test_weekly_change_uses_real_dates_and_is_none_without_history():
    series = daily([2.0, 2.0, 2.0, 2.0, 2.0, 2.1, 2.1, 2.1, 2.1, 2.2])
    assert mt.weekly_change(series) == pytest.approx(0.2)
    assert mt.weekly_change(daily([2.0, 2.1])) is None


def test_failed_indicator_is_not_published_and_never_replaced(monkeypatch):
    def broken():
        raise mt.CheckFailed("valeur figee a 4.41 depuis 5 seances")

    def good():
        return mt._rate(daily([2.0] * 6 + [2.05] * 4), source="BCE", checks=["fraicheur"])

    monkeypatch.setattr(mt, "CONFIG", [
        {"key": "OAT_10A", "label": "OAT 10 ANS (FR)", "kind": "taux", "decimals": 2, "build": broken},
        {"key": "ESTR", "label": "ESTER (€STR)", "kind": "taux", "decimals": 3, "build": good},
    ])
    data = mt.collect_market_rates_data()
    assert data[0]["value"] is None and "figee" in data[0]["error"]
    html = mt.generate_taux_html(data)
    assert "4,41" not in html
    assert "Non publié cette semaine faute de donnée vérifiée : OAT 10 ANS (FR)" in html
    assert "2,050 %" in html and "+5 pb" in html


def test_fed_shows_the_target_range():
    item = {"key": "TAUX_FED", "label": "TAUX FED", "kind": "taux", "decimals": 2, "value": 4.25,
            "display": "4,00–4,25", "weekly_diff": 0.25, "as_of": datetime(2026, 12, 15)}
    assert mt.format_value(item) == "4,00–4,25 %"
    assert mt.format_change(item) == "+25 pb"


def test_macro_synthesis_receives_only_verified_dated_values():
    from modules.synthese_macro import _format_taux_lines

    lines = _format_taux_lines([
        {"key": "ESTR", "label": "ESTER (€STR)", "kind": "taux", "decimals": 3, "value": 2.443,
         "weekly_diff": 0.0, "as_of": datetime(2026, 12, 16), "display": None},
        {"key": "OAT_10A", "label": "OAT 10 ANS (FR)", "kind": "taux", "decimals": 2, "value": None},
    ])
    assert lines == ["- ESTER (€STR) : 2,443 % au 16/12/2026 (variation 7 jours : 0 pb)"]
