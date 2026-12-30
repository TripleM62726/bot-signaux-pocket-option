"""Envoi des signaux sur Telegram (photo + légende), ou dans la console si Telegram n'est pas configuré."""
from __future__ import annotations

import json
from collections import deque
import re
import time
import os
import urllib.error
import urllib.request
import uuid
from typing import Optional

from .ui import COMMANDS, KEYBOARD, Html, plain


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


def _fmt(text: str) -> dict:
    """Les textes de ui.py (type Html) sont mis en forme par Telegram ; les autres partent tels quels."""
    return {"parse_mode": "HTML"} if isinstance(text, Html) else {}


class Notifier:
    def __init__(self) -> None:
        self.token = os.environ.get("TELEGRAM_BOT_TOKEN")
        self.chat_id = os.environ.get("TELEGRAM_CHAT_ID")
        # Limite de Telegram (HTTP 429) : on n'envoie plus rien jusqu'à cette heure, puis on dit ce qui a été perdu
        self.blocked_until = 0.0
        self.blocked_since = 0.0
        self.dropped = 0
        self._last_edit = 0.0
        self._sent: deque = deque()
        self.skipped = 0
        self._skip_since = time.time()

    @property
    def enabled(self) -> bool:
        return bool(self.token and self.chat_id)

    # Limite volontaire, sous celle de Telegram (environ 20 messages par minute vers une même discussion ;
    # au-delà Telegram bloque le robot, parfois pendant des heures). Les modifications comptent aussi.
    MAX_PER_MIN = 15
    MAX_DELETES_WHEN = 12  # ranger une pré-alerte passe avant les minuteries, jamais avant un nouveau message
    MAX_EDITS_WHEN = 8  # une minuterie n'est mise à jour que s'il reste beaucoup de marge

    @staticmethod
    def _minor(method: str) -> bool:
        """Modifications et effacements : jamais prioritaires sur un nouveau message."""
        return method.startswith(("edit", "delete"))

    def _budget_ok(self, method: str) -> bool:
        now = time.time()
        while self._sent and now - self._sent[0] > 60:
            self._sent.popleft()
        limit = (self.MAX_DELETES_WHEN if method.startswith("delete") else
                 self.MAX_EDITS_WHEN if self._minor(method) else self.MAX_PER_MIN)
        return len(self._sent) < limit

    def _notes(self) -> None:
        """Messages de rattrapage : après un blocage de Telegram, et une fois par heure pour les messages sautés."""
        if self.dropped:
            n, since = self.dropped, self.blocked_since
            self.dropped = 0
            self._raw_send(f"⚠️ Telegram a bloqué le robot (trop de messages) de "
                           f"{time.strftime('%H:%M', time.localtime(since))} à {time.strftime('%H:%M')} : {n} messages "
                           f"n'ont pas pu partir. Les bougies et les signaux ont continué d'être enregistrés.")
        if self.skipped and time.time() - self._skip_since > 3600:
            n = self.skipped
            self.skipped, self._skip_since = 0, time.time()
            self._raw_send(f"ℹ️ Dernière heure : {n} messages non envoyés pour rester sous la limite de Telegram "
                           f"({self.MAX_PER_MIN} par minute). Tous les signaux sont enregistrés pour le backtest.")

    def _raw_send(self, text: str) -> None:
        try:
            self._sent.append(time.time())
            self._http("sendMessage", json.dumps({"chat_id": self.chat_id, "text": text}).encode(), "application/json")
        except Exception:
            pass

    def _call(self, method: str, req_body: bytes, ctype: str) -> Optional[dict]:
        if time.time() < self.blocked_until:
            self.dropped += 1
            raise RuntimeError(f"Telegram en pause (limite d'envoi) encore {int(self.blocked_until - time.time())} s")
        if not self._minor(method):
            self._notes()
        if not self._budget_ok(method):
            if not self._minor(method):
                self.skipped += 1
            raise RuntimeError("message sauté (limite de 15 messages par minute)")
        self._sent.append(time.time())
        return self._http(method, req_body, ctype)

    def _http(self, method: str, req_body: bytes, ctype: str) -> Optional[dict]:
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
        """Vérifie Telegram sans rien écrire dans la discussion (« en train d'écrire »). None si tout marche,
        sinon l'explication du problème."""
        if not self.enabled:
            return "TELEGRAM_BOT_TOKEN ou TELEGRAM_CHAT_ID manquant dans .env"
        try:
            self._call("sendChatAction", json.dumps({"chat_id": self.chat_id, "action": "typing"}).encode(),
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

    def set_menu(self) -> None:
        """Remplit le bouton « Menu » de Telegram avec les commandes du robot."""
        if not self.enabled:
            return
        try:
            body = {"commands": [{"command": c, "description": d} for c, d in COMMANDS]}
            self._http("setMyCommands", json.dumps(body).encode(), "application/json")
        except Exception:
            pass  # les boutons du bas suffisent

    def send_keyboard(self, text: str, silent: bool = False) -> None:
        """Message avec les boutons affichés en bas de la discussion. silent : sans sonnerie (relances du robot)."""
        if not self.enabled:
            print(plain(text), flush=True)
            return
        try:
            self._call("sendMessage", json.dumps({"chat_id": self.chat_id, "text": text, "reply_markup": KEYBOARD,
                                                  "disable_notification": silent, **_fmt(text)}).encode(),
                       "application/json")
        except Exception as e:
            print(f"Envoi Telegram échoué : {str(e).replace(self.token or chr(0), '***')}", flush=True)

    def get_updates(self, offset: Optional[int], wait: int = 25) -> list:
        """Messages reçus par le bot (boutons appuyés). Attente longue : ne compte pas dans la limite d'envoi."""
        if not self.enabled:
            return []
        body = {"timeout": wait, "allowed_updates": ["message", "callback_query"]}
        if offset is not None:
            body["offset"] = offset
        req = urllib.request.Request(f"https://api.telegram.org/bot{self.token}/getUpdates",
                                     data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
        try:
            return json.loads(urllib.request.urlopen(req, timeout=wait + 10).read()).get("result", [])
        except Exception:
            time.sleep(5)
            return []

    def send(self, text: str, image_path: Optional[str] = None) -> Optional[int]:
        """Envoie le message (avec image si fournie). Renvoie l'identifiant Telegram du message."""
        if not self.enabled:
            print(plain(text) + (f"\n[image : {image_path}]" if image_path else ""), flush=True)
            return None
        try:
            if image_path:
                body, ctype = _multipart({"chat_id": self.chat_id, "caption": text, **_fmt(text)}, "photo", image_path)
                res = self._call("sendPhoto", body, ctype)
            else:
                res = self._call("sendMessage", json.dumps({"chat_id": self.chat_id, "text": text, **_fmt(text)}).encode(),
                                 "application/json")
            return (res or {}).get("result", {}).get("message_id")
        except Exception as e:  # on ne bloque jamais le robot pour une alerte ratée
            msg = str(e).replace(self.token or chr(0), '***')
            if "sauté" in msg or "en pause" in msg:
                return None  # compté et signalé plus tard dans un message de rattrapage
            print(f"Envoi Telegram échoué : {msg}\n{plain(text)}", flush=True)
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

    def delete(self, message_id: Optional[int]) -> None:
        """Efface un message du robot (pré-alerte remplacée par le signal). Compte comme une modification."""
        if not self.enabled or message_id is None:
            return
        try:
            self._call("deleteMessage", json.dumps({"chat_id": self.chat_id, "message_id": message_id}).encode(),
                       "application/json")
        except Exception:
            pass

    def send_inline(self, text: str, markup: dict) -> None:
        """Message avec des boutons dans le message (liste des paires)."""
        if not self.enabled:
            print(plain(text), flush=True)
            return
        try:
            self._call("sendMessage", json.dumps({"chat_id": self.chat_id, "text": text, "reply_markup": markup,
                                                  **_fmt(text)}).encode(), "application/json")
        except Exception as e:
            print(f"Envoi Telegram échoué : {str(e).replace(self.token or chr(0), '***')}", flush=True)

    def answer_button(self, callback_id: str, text: str, message_id: Optional[int] = None,
                      markup: Optional[dict] = None) -> None:
        """Réponse à un bouton du message : petite bulle + mise à jour des cases cochées (hors limite d'envoi)."""
        for method, body in (("answerCallbackQuery", {"callback_query_id": callback_id, "text": text}),
                             ("editMessageReplyMarkup", {"chat_id": self.chat_id, "message_id": message_id,
                                                         "reply_markup": markup})):
            if method == "editMessageReplyMarkup" and (message_id is None or markup is None):
                continue
            try:
                self._http(method, json.dumps(body).encode(), "application/json")
            except Exception:
                pass

    def edit_text(self, message_id: Optional[int], text: str) -> None:
        """Modifie le texte d'un message déjà envoyé (minuterie, pré-alerte confirmée ou annulée)."""
        if not self.enabled or message_id is None:
            return
        try:
            body = json.dumps({"chat_id": self.chat_id, "message_id": message_id, "text": text, **_fmt(text)}).encode()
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
            body = json.dumps({"chat_id": self.chat_id, "message_id": message_id, "caption": text, **_fmt(text)}).encode()
            self._call("editMessageCaption", body, "application/json")
        except Exception:
            pass  # une minuterie ratée n'est pas grave
