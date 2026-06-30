#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""Point d'entree de la newsletter quotidienne dediee au marche SCPI."""

from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path

from main import load_local_env, safe_section, safe_section_data
from modules.email_builder import generate_scpi_daily_email_html
from modules.make_webhook import WebhookConfigurationError, build_payload, send_to_make_webhook
from modules.scpi_daily import collect_scpi_daily_news, enrich_news_with_extracts, generate_scpi_daily_html

WEBHOOK_ENV = "MAKE_WEBHOOK_URL_SCPI_DAILY"
NEWSLETTER_TYPE = "daily_scpi"
NO_DAILY_NEWS_ERROR = (
    "Aucune source SCPI n'a ete collectee pour le Daily SCPI. "
    "Envoi Make annule pour eviter une newsletter vide."
)


def build_subject() -> str:
    return f"Daily SCPI - {datetime.now().strftime('%d/%m/%Y')}"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Genere et envoie la newsletter quotidienne SCPI.")
    parser.add_argument("--dry-run", action="store_true", help="Genere le payload sans appeler le webhook Make.")
    parser.add_argument("--offline", action="store_true", help="Desactive les collectes reseau pour tester l'assemblage.")
    parser.add_argument("--output", type=Path, help="Ecrit le HTML genere dans ce fichier.")
    return parser.parse_args()


def main() -> int:
    load_local_env()
    args = parse_args()
    warnings: list[str] = []

    if args.offline:
        html_scpi = generate_scpi_daily_html([])
    else:
        news = safe_section_data("actualites SCPI quotidiennes", collect_scpi_daily_news, warnings)
        if not news:
            print(f"[ERROR] {NO_DAILY_NEWS_ERROR}", file=sys.stderr)
            return 3

        try:
            news = enrich_news_with_extracts(news)
        except Exception as exc:
            msg = f"enrichissement articles SCPI quotidiens: {exc}"
            warnings.append(msg)
            print(f"[WARN] {msg}", file=sys.stderr)

        html_scpi = safe_section(
            "Synthese quotidienne du marche SCPI",
            lambda: generate_scpi_daily_html(news, use_llm=True),
            warnings,
        )

    if warnings:
        for w in warnings:
            print(f"[WARN] {w}")

    final_html = generate_scpi_daily_email_html(html_scpi, warnings)
    subject = build_subject()

    if args.output:
        args.output.write_text(final_html, encoding="utf-8")
        print(f"HTML ecrit dans {args.output} ({len(final_html)} car.)")

    if args.dry_run or args.offline:
        payload = build_payload(subject, final_html, warnings, newsletter_type=NEWSLETTER_TYPE)
        print(f"DRY_RUN status={payload['status']} warnings={len(warnings)}")
        return 0

    try:
        result = send_to_make_webhook(
            subject,
            final_html,
            warnings,
            url_env=WEBHOOK_ENV,
            newsletter_type=NEWSLETTER_TYPE,
            fallback_to_default=False,
        )
    except WebhookConfigurationError as exc:
        print(f"Configuration incomplete: {exc}", file=sys.stderr)
        print("Relancez avec --dry-run pour tester sans webhook.", file=sys.stderr)
        return 2

    if warnings:
        print(f"[WARN] {len(warnings)} avertissement(s) inclus dans le payload")
    print(f"Webhook Make appele avec succes: HTTP {result['status_code']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
