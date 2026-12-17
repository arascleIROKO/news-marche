#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""Point d'entree de l'automatisation email Marches / Taux / SCPI."""

from __future__ import annotations

import argparse
import os
import sys
import traceback
from datetime import datetime
from pathlib import Path
from typing import Callable

from modules.email_builder import generate_final_email_html
from modules.make_webhook import WebhookConfigurationError, build_payload, send_to_make_webhook
from modules.marche_taux import collect_market_rates_data, generate_taux_html
from modules.marches_financiers import collect_financial_markets_data, generate_financial_markets_html
from modules.synthese_macro import generate_macro_synthesis_html
from modules.transactions_scpi import collect_scpi_transactions, generate_transactions_html
from modules.weekly_scpi import collect_weekly_scpi_news, generate_weekly_scpi_html

NEWSLETTER_TYPE = "weekly_markets_scpi"


def load_local_env(path: Path = Path(".env")) -> None:
    """Charge un .env simple sans dependency obligatoire."""
    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def safe_section(name: str, generator: Callable[[], str], warnings: list[str]) -> str:
    try:
        return generator()
    except Exception as exc:
        msg = f"{name}: {exc}"
        warnings.append(msg)
        print(f"[ERROR] {msg}", flush=True)
        traceback.print_exc()
        return f"""
        <section>
            <h2>{name}</h2>
            <p>Données temporairement indisponibles.</p>
        </section>
        """


def safe_section_data(name: str, collector: Callable[[], list], warnings: list[str]) -> list:
    try:
        return collector()
    except Exception as exc:
        msg = f"{name}: {exc}"
        warnings.append(msg)
        print(f"[ERROR] {msg}", flush=True)
        traceback.print_exc()
        return []


def build_subject() -> str:
    return f"Synthèse marchés, taux & SCPI - {datetime.now().strftime('%d/%m/%Y')}"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Genere et envoie l'email Marches / Taux / SCPI.")
    parser.add_argument("--dry-run", action="store_true", help="Genere le payload sans appeler le webhook Make.")
    parser.add_argument("--offline", action="store_true", help="Desactive les collectes reseau pour tester l'assemblage.")
    parser.add_argument("--output", type=Path, help="Ecrit le HTML genere dans ce fichier.")
    return parser.parse_args()


def main() -> int:
    load_local_env()
    args = parse_args()
    warnings: list[str] = []

    if args.offline:
        html_macro = ""
        html_marches = generate_financial_markets_html([])
        html_taux = generate_taux_html([])
        html_scpi = generate_weekly_scpi_html([], generate_transactions_html([]))
    else:
        markets_data = safe_section_data("donnees marches financiers", collect_financial_markets_data, warnings)
        taux_data = safe_section_data("donnees taux", collect_market_rates_data, warnings)
        scpi_news = safe_section_data("actualites SCPI hebdomadaires", collect_weekly_scpi_news, warnings)

        html_macro = safe_section(
            "Synthese macro hebdomadaire",
            lambda: generate_macro_synthesis_html(markets_data, taux_data, scpi_news),
            warnings,
        )
        html_marches = safe_section(
            "1. Synthese des marches financiers",
            lambda: generate_financial_markets_html(markets_data),
            warnings,
        )
        html_taux = safe_section("2. Marche des taux", lambda: generate_taux_html(taux_data), warnings)
        # Le tableau des transactions s'insere dans la section SCPI, entre l'article et les sources.
        html_transactions = safe_section(
            "Transactions SCPI des 30 derniers jours",
            lambda: generate_transactions_html(collect_scpi_transactions()),
            warnings,
        )
        html_scpi = safe_section(
            "3. Synthese hebdomadaire SCPI",
            lambda: generate_weekly_scpi_html(scpi_news, html_transactions),
            warnings,
        )

    final_html = generate_final_email_html(html_marches, html_taux, html_scpi, warnings, html_macro)
    subject = build_subject()

    if args.output:
        args.output.write_text(final_html, encoding="utf-8")

    if args.dry_run:
        payload = build_payload(subject, final_html, warnings, newsletter_type=NEWSLETTER_TYPE)
        print(f"DRY_RUN status={payload['status']} warnings={len(warnings)}")
        return 0

    try:
        result = send_to_make_webhook(subject, final_html, warnings, newsletter_type=NEWSLETTER_TYPE)
    except WebhookConfigurationError as exc:
        print(f"Configuration incomplete: {exc}", file=sys.stderr)
        print("Relancez avec --dry-run pour tester sans webhook.", file=sys.stderr)
        return 2

    print(f"Webhook Make appele avec succes: HTTP {result['status_code']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
