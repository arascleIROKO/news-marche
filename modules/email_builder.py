#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""Assemblage des emails finaux compatibles Gmail ET Outlook.

Outlook desktop utilise le moteur de rendu de Word : pas de padding/background
fiables sur les <div>, pas de max-width, pas de border-radius. Tout le layout
repose donc sur des tableaux imbriques avec styles inline, plus un wrapper
conditionnel MSO a largeur fixe.
"""

from __future__ import annotations

from datetime import datetime
from html import escape


BRAND_NAVY = "#071429"
BRAND_GREEN = "#00C982"
BRAND_BG = "#FBF8F1"
BRAND_PANEL = "#FFFFFF"
BRAND_MUTED = "#667085"

FONT = "Arial,Helvetica,sans-serif"
EMAIL_WIDTH = 680


def spacer(height: int = 28) -> str:
    return f"""
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">
        <tr><td height="{height}" style="font-size:0;line-height:0;mso-line-height-rule:exactly;">&nbsp;</td></tr>
    </table>
    """


def dark_header(title: str) -> str:
    """Bandeau sombre de titre de bloc, en tableau pour Outlook."""
    return f"""
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border-collapse:collapse;">
        <tr>
            <td bgcolor="{BRAND_NAVY}" style="background-color:{BRAND_NAVY};color:#ffffff;padding:8px 15px;font-family:{FONT};font-weight:bold;font-size:14px;">
                {escape(title)}
            </td>
        </tr>
    </table>
    """


def highlight_box(title: str, body_html: str) -> str:
    """Encadre vert "A retenir" : liseret gauche + fond clair, en tableau."""
    return f"""
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border-collapse:collapse;margin:0 0 16px 0;">
        <tr>
            <td width="4" bgcolor="{BRAND_GREEN}" style="background-color:{BRAND_GREEN};font-size:0;line-height:0;">&nbsp;</td>
            <td bgcolor="#f7fbf7" style="background-color:#f7fbf7;padding:0;">
                <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border-collapse:collapse;">
                    <tr>
                        <td style="padding:14px 16px 4px 16px;font-family:{FONT};font-size:12px;font-weight:bold;color:{BRAND_GREEN};text-transform:uppercase;">
                            {escape(title)}
                        </td>
                    </tr>
                    <tr>
                        <td style="padding:0 16px 14px 16px;font-family:{FONT};font-size:14px;line-height:21px;color:#333333;">
                            {body_html}
                        </td>
                    </tr>
                </table>
            </td>
        </tr>
    </table>
    """


def build_warning_section(warnings: list[str]) -> str:
    if not warnings:
        return ""

    items = "".join(f"<li>{escape(warning)}</li>" for warning in warnings)
    return f"""
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border-collapse:collapse;margin:0 0 20px 0;">
        <tr>
            <td bgcolor="#fff8e5" style="background-color:#fff8e5;border:1px solid #f0d98c;padding:12px;font-family:{FONT};font-size:13px;color:#6b5500;">
                <strong>Warnings de génération</strong>
                <ul style="margin:8px 0 0 18px;padding:0;">{items}</ul>
            </td>
        </tr>
    </table>
    """


def _wrap_email(title: str, kicker: str, headline: str, subtitle: str, body_html: str) -> str:
    date_fr = datetime.now().strftime("%d/%m/%Y")
    return f"""<!doctype html>
<html lang="fr" xmlns:v="urn:schemas-microsoft-com:vml" xmlns:o="urn:schemas-microsoft-com:office:office">
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <meta http-equiv="X-UA-Compatible" content="IE=edge">
    <!--[if mso]>
    <xml><o:OfficeDocumentSettings><o:PixelsPerInch>96</o:PixelsPerInch></o:OfficeDocumentSettings></xml>
    <![endif]-->
    <title>{escape(title)} - {date_fr}</title>
</head>
<body style="margin:0;padding:0;background-color:{BRAND_BG};">
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" bgcolor="{BRAND_BG}" style="background-color:{BRAND_BG};">
        <tr>
            <td align="center" style="padding:28px 12px;">
                <!--[if mso]>
                <table role="presentation" width="{EMAIL_WIDTH}" cellpadding="0" cellspacing="0" border="0" align="center"><tr><td>
                <![endif]-->
                <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" align="center" style="max-width:{EMAIL_WIDTH}px;border-collapse:collapse;">
                    <tr>
                        <td bgcolor="{BRAND_PANEL}" style="background-color:{BRAND_PANEL};border-radius:14px;padding:22px 26px;">
                            <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border-collapse:collapse;">
                                <tr>
                                    <td style="font-family:{FONT};font-size:34px;line-height:34px;font-weight:900;letter-spacing:1px;color:{BRAND_GREEN};">
                                        IROKO.
                                    </td>
                                    <td align="right" style="font-family:{FONT};font-size:13px;color:{BRAND_NAVY};font-weight:bold;">
                                        {date_fr}
                                    </td>
                                </tr>
                            </table>
                        </td>
                    </tr>
                    <tr>
                        <td style="padding:30px 6px 0 6px;font-family:{FONT};font-size:13px;color:{BRAND_GREEN};font-weight:bold;text-transform:uppercase;">
                            {escape(kicker)}
                        </td>
                    </tr>
                    <tr>
                        <td style="padding:8px 6px 0 6px;font-family:{FONT};font-size:32px;line-height:38px;color:{BRAND_NAVY};font-weight:800;">
                            {escape(headline)}
                        </td>
                    </tr>
                    <tr>
                        <td style="padding:10px 6px 22px 6px;font-family:{FONT};font-size:15px;line-height:22px;color:{BRAND_MUTED};">
                            {escape(subtitle)}
                        </td>
                    </tr>
                    <tr>
                        <td bgcolor="{BRAND_PANEL}" style="background-color:{BRAND_PANEL};border-radius:14px;padding:24px;">
                            {body_html}
                        </td>
                    </tr>
                </table>
                <!--[if mso]>
                </td></tr></table>
                <![endif]-->
            </td>
        </tr>
    </table>
</body>
</html>"""


def _wrap_daily_email(title: str, kicker: str, headline: str, subtitle: str, body_html: str) -> str:
    date_fr = datetime.now().strftime("%d/%m/%Y")
    return f"""<!doctype html>
<html lang="fr" xmlns:v="urn:schemas-microsoft-com:vml" xmlns:o="urn:schemas-microsoft-com:office:office">
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <meta http-equiv="X-UA-Compatible" content="IE=edge">
    <!--[if mso]>
    <xml><o:OfficeDocumentSettings><o:PixelsPerInch>96</o:PixelsPerInch></o:OfficeDocumentSettings></xml>
    <![endif]-->
    <title>{escape(title)} - {date_fr}</title>
</head>
<body style="margin:0;padding:0;background-color:{BRAND_BG};">
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" bgcolor="{BRAND_BG}" style="background-color:{BRAND_BG};border-collapse:collapse;mso-table-lspace:0pt;mso-table-rspace:0pt;">
        <tr>
            <td align="center" style="padding:20px 12px;">
                <!--[if mso]>
                <table role="presentation" width="{EMAIL_WIDTH}" cellpadding="0" cellspacing="0" border="0" align="center"><tr><td>
                <![endif]-->
                <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" align="center" style="max-width:{EMAIL_WIDTH}px;border-collapse:collapse;mso-table-lspace:0pt;mso-table-rspace:0pt;">
                    <tr>
                        <td bgcolor="{BRAND_PANEL}" style="background-color:{BRAND_PANEL};padding:0;border:1px solid #ece8de;">
                            <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border-collapse:collapse;mso-table-lspace:0pt;mso-table-rspace:0pt;">
                                <tr>
                                    <td style="padding:16px 24px 14px 24px;border-bottom:1px solid #ece8de;font-family:{FONT};">
                                        <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border-collapse:collapse;">
                                            <tr>
                                                <td style="font-family:{FONT};font-size:30px;line-height:30px;font-weight:900;color:{BRAND_GREEN};">
                                                    IROKO.
                                                </td>
                                                <td align="right" style="font-family:{FONT};font-size:13px;color:{BRAND_NAVY};font-weight:bold;">
                                                    {date_fr}
                                                </td>
                                            </tr>
                                        </table>
                                    </td>
                                </tr>
                                <tr>
                                    <td style="padding:18px 24px 8px 24px;font-family:{FONT};">
                                        <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border-collapse:collapse;">
                                            <tr>
                                                <td style="font-family:{FONT};font-size:12px;line-height:18px;color:{BRAND_GREEN};font-weight:bold;text-transform:uppercase;">
                                                    {escape(kicker)}
                                                </td>
                                            </tr>
                                            <tr>
                                                <td style="padding-top:8px;font-family:{FONT};font-size:28px;line-height:34px;color:{BRAND_NAVY};font-weight:800;">
                                                    {escape(headline)}
                                                </td>
                                            </tr>
                                            <tr>
                                                <td style="padding-top:8px;font-family:{FONT};font-size:15px;line-height:22px;color:{BRAND_MUTED};">
                                                    {escape(subtitle)}
                                                </td>
                                            </tr>
                                        </table>
                                    </td>
                                </tr>
                                <tr>
                                    <td style="padding:18px 24px 24px 24px;font-family:{FONT};">
                                        {body_html}
                                    </td>
                                </tr>
                            </table>
                        </td>
                    </tr>
                </table>
                <!--[if mso]>
                </td></tr></table>
                <![endif]-->
            </td>
        </tr>
    </table>
</body>
</html>"""


def generate_scpi_daily_email_html(html_scpi_daily: str, warnings: list[str] | None = None) -> str:
    warning_section = build_warning_section(warnings or [])
    return _wrap_daily_email(
        title="Daily SCPI",
        kicker="Daily SCPI",
        headline="Le marché SCPI au jour le jour",
        subtitle="La synthèse quotidienne du marché SCPI : annonces, collecte, acquisitions, réglementation et mouvements des sociétés de gestion.",
        body_html=f"{warning_section}{html_scpi_daily}",
    )


def generate_final_email_html(
    html_marches: str,
    html_taux: str,
    html_scpi: str,
    warnings: list[str] | None = None,
    html_macro: str = "",
) -> str:
    warning_section = build_warning_section(warnings or [])
    body_parts = [part for part in [warning_section, html_macro, html_marches, html_taux, html_scpi] if part]
    body = spacer().join(body_parts)
    return _wrap_email(
        title="News marchés, taux & SCPI",
        kicker="News marché",
        headline="Ce qu'il faut retenir sur les marchés, les taux et les SCPI",
        subtitle="La synthèse hebdomadaire des signaux macro, des taux et de l'actualité SCPI à suivre.",
        body_html=body,
    )
