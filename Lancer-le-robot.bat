@echo off
chcp 65001 >nul
title Robot de signaux Pocket Option
cd /d "%~dp0"

rem --- 1. Python ---
set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY (
  where python >nul 2>nul && set "PY=python"
)
if not defined PY (
  echo Python n'est pas installe.
  echo Installe-le depuis https://www.python.org/downloads/ en cochant "Add python.exe to PATH",
  echo puis relance ce fichier.
  pause
  exit /b 1
)

rem --- 2. Environnement et dependances (seulement la premiere fois) ---
if not exist ".venv\Scripts\python.exe" (
  echo Premiere installation, patiente une minute...
  %PY% -m venv .venv || (echo Impossible de creer l'environnement Python. & pause & exit /b 1)
  ".venv\Scripts\python.exe" -m pip install --upgrade pip -q
)
".venv\Scripts\python.exe" -m pip install -q -r requirements.txt || (echo Installation des dependances impossible. & pause & exit /b 1)

rem --- 3. Secrets ---
if not exist ".env" (
  copy ".env.example" ".env" >nul
  echo.
  echo Remplis le fichier .env qui va s'ouvrir ^(SSID, Telegram^), enregistre-le, ferme le Bloc-notes,
  echo puis relance ce fichier.
  notepad ".env"
  pause
  exit /b 0
)

rem --- 4. Test de connexion puis lancement ---
echo.
echo === Test de connexion a Pocket Option ===
".venv\Scripts\python.exe" -m pobot.diag
echo.
echo === Lancement du robot (ferme cette fenetre pour l'arreter) ===
".venv\Scripts\python.exe" -m pobot.live --timeframe 60
echo.
echo Le robot s'est arrete.
pause
