"""Robot de signaux Pocket Option basé sur les setups des documents fournis."""
import os as _os

__version__ = "1.4 (25/12/2026)"


def _load_env_file(path: str = ".env") -> None:
    """Charge les secrets du fichier .env (s'il existe) sans écraser les variables déjà définies.
    Chaque ligne : NOM=valeur. La valeur est prise telle quelle (guillemets inclus), sauf si
    elle est entourée de guillemets simples."""
    if not _os.path.exists(path):
        return
    with open(path, encoding="utf-8-sig") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key, value = key.strip(), value.strip()
            if len(value) >= 2 and value[0] == value[-1] == "'":
                value = value[1:-1]
            if key and value and not _os.environ.get(key):
                _os.environ[key] = value


_load_env_file()
