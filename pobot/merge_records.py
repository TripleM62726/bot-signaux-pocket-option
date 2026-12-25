"""Fusionne plusieurs dossiers d'enregistrements (bougies + journaux) sans doublon.

Usage : python -m pobot.merge_records SORTIE DOSSIER1 [DOSSIER2 ...]
- ACTIF_60s.csv : union des bougies par horodatage (la dernière version d'une bougie l'emporte), triées ;
- journal_*.csv : union des lignes, sans doublon, triées par date.
Sert sur GitHub pour que chaque exécution reparte des enregistrements des précédentes : le dossier et
l'archive envoyée sur Telegram sont ainsi cumulatifs.
"""
from __future__ import annotations

import csv
import glob
import os
import sys
from typing import Dict, List


def merge(out_dir: str, sources: List[str]) -> Dict[str, int]:
    os.makedirs(out_dir, exist_ok=True)
    candles: Dict[str, Dict[int, List[str]]] = {}
    journals: Dict[str, Dict[tuple, List[str]]] = {}
    headers: Dict[str, List[str]] = {}
    for src in [out_dir] + sources:
        for path in sorted(glob.glob(os.path.join(src, "*.csv"))):
            name = os.path.basename(path)
            with open(path, newline="", encoding="utf-8") as f:
                rows = list(csv.reader(f))
            if not rows:
                continue
            headers.setdefault(name, rows[0])
            if name.startswith("journal_"):
                book = journals.setdefault(name, {})
                for r in rows[1:]:
                    if r:
                        book[tuple(r)] = r
            else:
                book = candles.setdefault(name, {})
                for r in rows[1:]:
                    if r and r[0].isdigit():
                        book[int(r[0])] = r
    counts = {}
    for name, book in candles.items():
        with open(os.path.join(out_dir, name), "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(headers[name])
            for ts in sorted(book):
                w.writerow(book[ts])
        counts[name] = len(book)
    for name, book in journals.items():
        with open(os.path.join(out_dir, name), "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(headers[name])
            for r in sorted(book.values()):
                w.writerow(r)
        counts[name] = len(book)
    return counts


if __name__ == "__main__":
    if len(sys.argv) < 3:
        raise SystemExit(__doc__)
    for name, n in sorted(merge(sys.argv[1], sys.argv[2:]).items()):
        print(f"{name} : {n} lignes")
