"""Envoi des signaux sur Telegram (photo + légende), ou dans la console si Telegram n'est pas configuré."""
from __future__ import annotations

import json
import re
import time
import os
import urllib.error
import urllib.request
import uuid
from typing import Optional


def _multipart(fields: dict, file_field: str, file_path: str, filename: str = "signal.png",
               content_type: str = "image/png"):
    boundary = uuid.uuid4().hex
    parts = []
    for k, v in fields.items():
        parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode())
    with open(file_path, "rb") as f:
        data = f.read()
    parts.append(
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"{file_field}\"; filename=\"{filename}\"\r\n"
        f"Content-Type: {content_type}\r\n\r\n".encode() + data + b"\r\n"
    )
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


class Notifier:
    def __init__(self) -> None:
        self.token = os.environ.get("TELEGRAM_BOT_TOKEN")
        self.chat_id = os.environ.get("TELEGRAM_CHAT_ID")
        # Limite de Telegram (HTTP 429) : on n'envoie plus rien jusqu'à cette heure, puis on dit ce qui a été perdu
        self.blocked_until = 0.0
        self.blocked_since = 0.0
        self.dropped = 0
        self._last_edit = 0.0

    @property
    def enabled(self) -> bool:
        return bool(self.token and self.chat_id)

    def _call(self, method: str, req_body: bytes, ctype: str) -> Optional[dict]:
        if time.time() < self.blocked_until:
            self.dropped += 1
            raise RuntimeError(f"Telegram en pause (limite d'envoi) encore {int(self.blocked_until - time.time())} s")
        if self.dropped and method != "editMessageText" and method != "editMessageCaption":
            n, since = self.dropped, self.blocked_since
            self.dropped = 0
            note = (f"⚠️ Telegram a bloqué le robot (trop de messages) de {time.strftime('%H:%M', time.localtime(since))} "
                    f"à {time.strftime('%H:%M')} : {n} messages n'ont pas pu partir. Les bougies ont continué "
                    f"d'être enregistrées.")
            try:
                self._call("sendMessage", json.dumps({"chat_id": self.chat_id, "text": note}).encode(), "application/json")
            except Exception:
                pass
        req = urllib.request.Request(f"https://api.telegram.org/bot{self.token}/{method}", data=req_body,
                                     headers={"Content-Type": ctype})
        try:
            try:
                return json.loads(urllib.request.urlopen(req, timeout=10).read())
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                if isinstance(e, urllib.error.HTTPError):
                    raise
                time.sleep(3)  # réseau lent : un deuxième essai
                return json.loads(urllib.request.urlopen(req, timeout=20).read())
        except urllib.error.HTTPError as e:
            # Telegram explique l'erreur dans le corps de la réponse (sans jamais renvoyer le token)
            try:
                desc = json.loads(e.read()).get("description", "")
            except Exception:
                desc = ""
            if e.code == 429:
                m = re.search(r"retry after (\d+)", desc)
                wait = int(m.group(1)) if m else 30
                if time.time() >= self.blocked_until:
                    self.blocked_since = self.blocked_since if self.dropped else time.time()
                self.blocked_until = time.time() + wait + 1
                self.dropped += 1
            raise RuntimeError(f"HTTP {e.code} {desc}".strip()) from None

    def check(self) -> Optional[str]:
        """Envoie un message de test. Renvoie None si Telegram marche, sinon l'explication du problème."""
        if not self.enabled:
            return "TELEGRAM_BOT_TOKEN ou TELEGRAM_CHAT_ID manquant dans .env"
        try:
            self._call("sendMessage", json.dumps({"chat_id": self.chat_id, "text": "✅ Robot connecté à Telegram"}).encode(),
                       "application/json")
            return None
        except Exception as e:
            msg = str(e).replace(self.token or "\0", "***")
            if "403" in msg or "chat not found" in msg or "400" in msg:
                msg += (" → ouvre ton bot dans Telegram et appuie sur « Démarrer » (/start), puis vérifie "
                        "TELEGRAM_CHAT_ID : c'est TON identifiant (donné par @userinfobot), pas celui du bot.")
            elif "401" in msg or "404" in msg:
                msg += " → TELEGRAM_BOT_TOKEN incorrect : recopie le token donné par @BotFather."
            return msg

    def send(self, text: str, image_path: Optional[str] = None) -> Optional[int]:
        """Envoie le message (avec image si fournie). Renvoie l'identifiant Telegram du message."""
        if not self.enabled:
            print(text + (f"\n[image : {image_path}]" if image_path else ""), flush=True)
            return None
        try:
            if image_path:
                body, ctype = _multipart({"chat_id": self.chat_id, "caption": text}, "photo", image_path)
                res = self._call("sendPhoto", body, ctype)
            else:
                res = self._call("sendMessage", json.dumps({"chat_id": self.chat_id, "text": text}).encode(),
                                 "application/json")
            return (res or {}).get("result", {}).get("message_id")
        except Exception as e:  # on ne bloque jamais le robot pour une alerte ratée
            print(f"Envoi Telegram échoué : {str(e).replace(self.token or chr(0), '***')}\n{text}", flush=True)
            return None

    def send_file(self, path: str, caption: str = "") -> bool:
        """Envoie un fichier (archive des enregistrements) en document Telegram."""
        if not self.enabled:
            print(f"{caption} [fichier : {path}]", flush=True)
            return False
        try:
            body, ctype = _multipart({"chat_id": self.chat_id, "caption": caption}, "document", path,
                                     filename=os.path.basename(path), content_type="application/zip")
            req = urllib.request.Request(f"https://api.telegram.org/bot{self.token}/sendDocument", data=body,
                                         headers={"Content-Type": ctype})
            urllib.request.urlopen(req, timeout=120).read()
            return True
        except Exception as e:
            print(f"Envoi du fichier sur Telegram échoué : {e}", flush=True)
            return False

    def edit_text(self, message_id: Optional[int], text: str) -> None:
        """Modifie le texte d'un message déjà envoyé (minuterie, pré-alerte confirmée ou annulée)."""
        if not self.enabled or message_id is None:
            return
        try:
            body = json.dumps({"chat_id": self.chat_id, "message_id": message_id, "text": text}).encode()
            self._call("editMessageText", body, "application/json")
        except Exception:
            pass

    def edit_caption(self, message_id: Optional[int], text: str, final: bool = False) -> None:
        """Met à jour la légende d'une photo déjà envoyée (minuterie). Hors message final (« trop tard »),
        au plus une modification toutes les 4 s pour tout le robot, afin de rester sous la limite de Telegram."""
        if not self.enabled or message_id is None:
            return
        if not final and time.time() - self._last_edit < 4:
            return
        self._last_edit = time.time()
        try:
            body = json.dumps({"chat_id": self.chat_id, "message_id": message_id, "caption": text}).encode()
            self._call("editMessageCaption", body, "application/json")
        except Exception:
            pass  # une minuterie ratée n'est pas grave
