#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""Compatibilite: imprime uniquement le bloc HTML "Marche des taux"."""

from modules.marche_taux import generate_taux_html


def main() -> None:
    print(generate_taux_html())


if __name__ == "__main__":
    main()

