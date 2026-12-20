#!/bin/bash
# Lanceur Mac (double-clic) et Linux (./Lancer-le-robot.command)
cd "$(dirname "$0")" || exit 1
PY=$(command -v python3 || command -v python)
if [ -z "$PY" ]; then
  echo "Python n'est pas installé : https://www.python.org/downloads/"; read -r -p "Entrée pour fermer"; exit 1
fi
if [ ! -x .venv/bin/python ]; then
  echo "Première installation, patiente une minute..."
  "$PY" -m venv .venv || { read -r -p "Erreur. Entrée pour fermer"; exit 1; }
fi
.venv/bin/python -m pip install -q -r requirements.txt || { read -r -p "Erreur. Entrée pour fermer"; exit 1; }
if [ ! -f .env ]; then
  cp .env.example .env
  echo "Remplis le fichier .env (SSID, Telegram), enregistre-le, puis relance ce fichier."
  open -e .env 2>/dev/null || ${EDITOR:-nano} .env
  exit 0
fi
echo "=== Test de connexion à Pocket Option ==="
.venv/bin/python -m pobot.diag
echo "=== Lancement du robot (Ctrl+C ou ferme la fenêtre pour l'arrêter) ==="
.venv/bin/python -m pobot.live --timeframe 60
read -r -p "Le robot s'est arrêté. Entrée pour fermer"
