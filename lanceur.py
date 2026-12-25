"""Point d'entrée du programme Windows autonome (RobotSignaux.exe).

Le .exe lit le fichier .env placé à côté de lui. La première fois, il le crée et l'ouvre
dans le Bloc-notes. Ensuite : test de connexion, puis robot en direct.
"""
import os
import subprocess
import sys
import traceback

TEMPLATE = """# Remplis ce fichier, enregistre-le (Ctrl+S), ferme le Bloc-notes, puis relance RobotSignaux.exe.
# Ne le partage jamais.
# PO_SSID : la ligne 42["auth",...] (F12 > Réseau > WS) ou la valeur du cookie ci_session de pocketoption.com.
# Colle la valeur directement après le signe =, sans espace ni guillemets autour.
PO_SSID=
# Ton numéro d'ID Pocket Option (affiché dans ton profil)
PO_UID=
# Bot Telegram (créé avec @BotFather) et identifiant du chat qui reçoit les signaux
TELEGRAM_BOT_TOKEN=
TELEGRAM_CHAT_ID=
# Réglages : rapide (démarre tout de suite, EMA 50/80) ou complet (EMA 50/200, environ 2 h d'attente)
PROFIL=rapide
"""


def pause(msg: str = "Appuie sur Entrée pour fermer...") -> None:
    try:
        input(msg)
    except EOFError:
        pass


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    base = os.path.dirname(sys.executable if getattr(sys, "frozen", False) else os.path.abspath(__file__))
    os.chdir(base)
    if not os.path.exists(".env"):
        with open(".env", "w", encoding="utf-8") as f:
            f.write(TEMPLATE)
        print("Fichier .env créé à côté du programme. Remplis-le dans le Bloc-notes, enregistre, puis relance.")
        try:
            subprocess.Popen(["notepad.exe", ".env"])
        except OSError:
            pass
        pause()
        return

    import asyncio
    import pobot  # charge le .env
    from pobot import diag, live

    print(f"RobotSignaux version {pobot.__version__}\n")
    try:
        import ctypes
        ctypes.windll.kernel32.SetConsoleTitleW(f"RobotSignaux version {pobot.__version__}")
    except Exception:
        pass
    print("=== Test de connexion à Pocket Option ===")
    try:
        asyncio.run(diag.main())
    except BaseException as e:
        print(f"Test interrompu : {e}")
    print(f"\n=== Lancement du robot version {pobot.__version__} (ferme cette fenêtre pour l'arrêter) ===")
    sys.argv = [sys.argv[0], "--timeframe", "60"] + sys.argv[1:]
    live.main()


if __name__ == "__main__":
    try:
        main()
    except SystemExit as e:
        if e.code not in (0, None):
            print(e.code if isinstance(e.code, str) else f"Arrêt (code {e.code})")
        pause()
    except KeyboardInterrupt:
        pass
    except BaseException:
        traceback.print_exc()
        pause()
    else:
        pause("Le robot s'est arrêté. Appuie sur Entrée pour fermer...")
