"""Tout ce que l'utilisateur lit dans Telegram : textes, boutons et menu. Aucun calcul ni envoi ici.

Règle : la première ligne dit l'essentiel (c'est elle qu'on voit dans la notification du téléphone)."""
from __future__ import annotations

import html
import re
from datetime import datetime
from typing import Dict, List, Optional, Sequence, Tuple

from .image import pair_name


class Html(str):
    """Texte mis en forme pour Telegram (gras, encadré dépliable)."""


def esc(value) -> str:
    return html.escape(str(value), quote=False)


def plain(text: str) -> str:
    """Version sans balises, pour la console."""
    return html.unescape(re.sub(r"</?(?:b|i|blockquote)(?: expandable)?>", "", text)) if isinstance(text, Html) else text


START, STOP, REPORT, STATUS, HELP, PAIRS = "▶️ Start", "⏸ Stop", "📊 Bilan", "📡 État", "❓ Aide", "💱 Paires"
MODES_BTN = "🎛 Modes"
# Modes de stratégie : UN SEUL actif à la fois, « normal » par défaut. Pour en ajouter un : une entrée ici,
# un texte dans MODE_INFO et une règle dans mode_ok() (live.py).
MODE_BUTTONS = {"normal": "⭐ Normal", "r26": "🔸 R26", "r10": "🧪 R10", "r3": "📈 R3 réel", "ict": "🏦 ICT-SMC", "tous": "🌐 Tous les setups"}
COMBO, R3 = MODE_BUTTONS["r10"], MODE_BUTTONS["r3"]
MAX_MARKETS = 30  # marchés en plus lus chaque minute avec « Tous les marchés » (lecture ~0,2 s chacun)
PERIOD_BTN = "⏱ Durée"
PERIODS = {60: "1 min", 180: "3 min", 300: "5 min"}  # durée des bougies analysées = durée d'expiration
KEYBOARD = {"keyboard": [[{"text": START}, {"text": STOP}],
                         [{"text": MODES_BTN}, {"text": PERIOD_BTN}, {"text": PAIRS}],
                         [{"text": REPORT}, {"text": STATUS}, {"text": HELP}]],
            "resize_keyboard": True, "is_persistent": True}
COMMANDS = [("start", "Recevoir les signaux"), ("stop", "Couper les signaux"), ("bilan", "Mes résultats"),
            ("etat", "Ce que fait le robot en ce moment"), ("paires", "Choisir les paires des signaux"),
            ("modes", "Choisir le mode : Normal, R26, R10, R3 réel, ICT-SMC, Tous"), ("aide", "Comment lire un signal")]


def action(text: str) -> Optional[str]:
    """Bouton appuyé ou commande tapée -> start, stop, bilan, etat, aide (None si autre chose)."""
    t = (text or "").lower()
    for name, words in (("modes", ("mode",)), ("duree", ("durée", "duree", "période", "periode")), ("bilan", ("bilan",)), ("etat", ("état", "etat")), ("aide", ("aide", "help")),
                        ("paires", ("paire",)),
                        ("start", ("start", "reprendre")), ("stop", ("stop", "pause"))):
        if any(w in t for w in words):
            return name
    return None


def hm(ts: float, seconds: bool = False) -> str:
    """Heure locale de la machine qui fait tourner le robot."""
    return datetime.fromtimestamp(ts).astimezone().strftime("%H:%M:%S" if seconds else "%H:%M")


def pct(x: float, digits: int = 1) -> str:
    """0.503 -> 50,3 %"""
    return f"{100 * x:.{digits}f}".replace(".", ",") + " %"


def side(direction: str) -> str:
    return "BUY ⬆️" if direction == "CALL" else "SELL ⬇️"


def _dot(direction: str) -> str:
    return "🟢" if direction == "CALL" else "🔴"


def name(asset: str) -> str:
    return pair_name(asset) + (" OTC" if asset.endswith("_otc") else "")


# --- Signal -------------------------------------------------------------------------------------------------

def timer_line(timing, now: float) -> str:
    left = int(timing.deadline - now)
    if left <= 0:
        return Html("⌛ <b>TROP TARD</b> : n'entre plus")
    return Html(f"⏱ <b>ENTRE MAINTENANT</b> : encore {left} s")


MIN_SOLID = 500  # en dessous, un bon taux peut venir du hasard


def signal(asset: str, sig, tf: int, stake_pct: float, scores: Sequence, timing, now: float,
           payout: Optional[int] = None) -> str:
    rates = [f"{esc(sid)} {pct(sc.winrate)}" if sc else esc(sid) for sid, sc in zip(sig.setups, scores)]
    known = any(scores)
    lines = [f"{_dot(sig.direction)} <b>{side(sig.direction)}  {esc(name(asset))}</b>",
             timer_line(timing, now), "",
             f"🕐 {hm(timing.entry_start)} → {hm(timing.expiry)} ({tf // 60} min)"
             + (f"  ·  💰 Gain {payout} %" if payout else ""),
             f"🎯 {'Réussite passée' if known else 'Setup'} : {', '.join(rates)}",
             f"💵 Mise : {stake_pct:g} % du capital"] + [f"🏦 {esc(n)}" for n in sig.notes]
    if not known:
        lines.append("⚠️ Réussite non validée : reste sur le démo")
    else:
        need = 1 / (1 + (payout or 85) / 100)  # taux à partir duquel on gagne de l'argent avec ce gain
        solid = [sc.winrate for sc in scores if sc and sc.trades >= MIN_SOLID]
        if not solid:
            lines.append("⚠️ Trop peu de trades pour juger ce taux : reste sur le démo")
        elif max(solid) <= need:
            lines.append(f"⚠️ Il faut plus de {pct(need)} pour gagner : reste sur le démo")
    return Html("\n".join(lines))


def prealert(asset: str, direction: str, entry_ts: int, state: str = "") -> str:
    """state : "" (en attente), ok (confirmé), ko (annulé), autre (confirmé mais un meilleur signal est parti)."""
    head = f"{side(direction)}  {esc(name(asset))}"
    if state == "ok":
        return Html(f"✅ <b>CONFIRMÉ</b> : {head}")
    if state == "ko":
        return Html(f"✖️ <b>ANNULÉ</b> : {head}. N'entre pas.")
    if state == "autre":
        return Html(f"➖ <b>LAISSE PASSER</b> : {head}. Ce signal n'est pas retenu.")
    return Html(f"⏳ <b>PRÉPARE-TOI : {head}</b>\n"
                f"Entrée possible à {hm(entry_ts)}. Attends « ENTRE MAINTENANT ».")


# --- Résultats et bilans ------------------------------------------------------------------------------------

def new_tally(now: float) -> dict:
    """Compteur des signaux envoyés dans Telegram (et eux seulement)."""
    return {"since": now, "w": 0, "l": 0, "e": 0}


def tally_add(tally: dict, r: int) -> None:
    tally["w" if r > 0 else "l" if r < 0 else "e"] += 1


def _score(tally: dict) -> str:
    equal = f" · {tally['e']} égalité{'s' if tally['e'] > 1 else ''}" if tally["e"] else ""
    return f"{tally['w']} ✅ · {tally['l']} ❌{equal}"


def results(rows: Sequence[Tuple[str, str, int]], tally: dict, stop_line: str = "") -> str:
    lines = []
    for asset, direction, r in rows:
        label = "✅ <b>GAGNÉ</b>" if r > 0 else "❌ <b>PERDU</b>" if r < 0 else "➖ <b>ÉGALITÉ</b>"
        lines.append(f"{label}  {side(direction)}  {esc(name(asset))}")
    lines.append(f"Depuis {hm(tally['since'])} : {_score(tally)}")
    return Html("\n".join(lines + ([esc(stop_line)] if stop_line else [])))


def hourly(hour: dict, risk) -> str:
    def best(book: Dict[str, list], label, k: int = 3) -> str:
        rows = sorted(book.items(), key=lambda kv: (-kv[1][0] / kv[1][1], -kv[1][1]))
        rows = [f"{esc(label(n))} {w}/{t}" for n, (w, t) in rows if t >= 3][:k]
        return ", ".join(rows) or "pas assez de trades"
    n, w, l = hour["n"], hour["w"], hour["l"]
    start = int(hour["key"][-2:])
    rate = w / n if n else 0
    filled = round(rate * 10)
    return Html("\n".join([
        f"📊 <b>Bilan de {start} h à {(start + 1) % 24} h : {pct(rate)}</b>",
        f"{'🟩' * filled}{'🟥' * (10 - filled)}",
        f"{w} gagnés · {l} perdus · {n - w - l} égalités", "",
        f"💱 Paires : {best(hour['assets'], pair_name)}",
        f"🎯 Setups : {best(hour['setups'], str)}",
        f"📅 Total du jour : {risk.wins} gagnés, {risk.losses} perdus ({risk.pnl_pct:+.1f} %)".replace(".", ","), "",
        "<i>Tous les signaux analysés, envoyés ou non. Il faut plus de 54 % pour gagner (gain de 85 %).</i>"]))


def report(tally: dict, risk, hourly_mode: bool) -> str:
    done = tally["w"] + tally["l"] + tally["e"]
    lines = [f"📊 <b>Signaux reçus depuis {hm(tally['since'])}</b>"]
    if done:
        lines += [_score(tally), f"Réussite : <b>{pct(tally['w'] / done)}</b>"]
    else:
        lines.append("Aucun signal terminé pour l'instant.")
    if hourly_mode and risk.wins + risk.losses:
        n = risk.wins + risk.losses
        lines += ["", f"Tous les signaux analysés, envoyés ou non : {risk.wins} gagnés sur {n} ({pct(risk.wins / n)})"]
    return Html("\n".join(lines))


# --- Démarrage, état, aide ----------------------------------------------------------------------------------

def _state(on: bool) -> str:
    return "🟢 <b>Signaux activés</b>" if on else "⏸ <b>Signaux coupés</b>"


def switched(on: bool) -> str:
    if on:
        return Html(f"{_state(True)}\nTu recevras les prochains signaux.")
    return Html(f"{_state(False)}\nLe bilan de chaque heure continue. Appuie sur Start pour reprendre.")


def periods_menu(current: int):
    """Message + boutons pour choisir la durée (bougies et expiration)."""
    rows = [[{"text": ("● " if tf == current else "○ ") + label, "callback_data": f"tf:{tf}"} for tf, label in PERIODS.items()]]
    return Html(f"⏱ <b>Durée actuelle : {PERIODS.get(current, f'{current // 60} min')}</b>\n"
                "Bougies analysées et expiration du trade. Appuie pour changer."), {"inline_keyboard": rows}


def period_switched(tf: int) -> str:
    label = PERIODS.get(tf, f"{tf // 60} min")
    text = f"⏱ <b>Durée : {label}</b>\nLe robot lit des bougies de {label} et chaque signal expire après {label}."
    if tf != 60:
        text += ("\n⚠️ Les taux affichés et les setups de chaque heure ont été calculés en 1 min. "
                 "Sur 3 mois OTC, les setups font 49,9 à 50,1 % quelle que soit la durée. Reste sur le démo."
                 "\n<i>Le 1er signal peut attendre quelques minutes, le temps de charger l'historique.</i>")
    return Html(text)


def started(on: bool, setups: Sequence[str], version: str, tf: int = 60) -> str:
    return Html(f"🤖 <b>Robot en ligne</b>\n{_state(on)}\n⏱ Durée : {PERIODS.get(tf, f'{tf // 60} min')}\n"
                f"🎯 Setups de cette heure : {esc(', '.join(setups))}\n"
                f"⚠️ Rien n'est encore validé : reste sur le démo.\n<i>Version {esc(version)}</i>")


def _hours(item: str) -> str:
    hours, _, ids = item.partition("=")
    start, _, end = hours.partition("-")
    return f"{start} h à {(int(end or start) + 1) % 24} h : {esc(ids.replace(',', ', '))}"


def status(on: bool, setups: Sequence[str], payouts: Sequence[Tuple[str, Optional[int]]], schedule: Sequence[str],
           last_ok_s: float, version: str, min_payout: int = 0, tf: int = 60) -> str:
    link = "✅ Pocket Option répond" if last_ok_s < 120 else f"⚠️ Aucune bougie reçue depuis {int(last_ok_s // 60)} min"
    lines = [_state(on), link, f"⏱ Durée : {PERIODS.get(tf, f'{tf // 60} min')}", f"🎯 Setups de cette heure : {esc(', '.join(setups))}", "", "💱 <b>Paires et gain actuel</b>"]
    for a, p in payouts:
        blocked = min_payout and (p or 0) <= min_payout
        lines.append(f"{'⏸' if blocked else '✅'} {esc(name(a))} : {f'{p} %' if p else 'inconnu'}")
    if min_payout:
        lines.append(f"<i>Signaux envoyés seulement au-dessus de {min_payout} %.</i>")
    if schedule:
        lines += ["", "<blockquote expandable>🗓 <b>Setups selon l'heure</b>\n" + "\n".join(map(_hours, schedule))
                  + "</blockquote>"]
    return Html("\n".join(lines + ["", f"<i>Version {esc(version)}</i>"]))


def pairs_menu(chosen: Sequence[str], payouts: Sequence[Tuple[str, Optional[int]]], min_payout: int = 0,
               all_markets: bool = False, n_markets: int = 0):
    """Message + boutons pour cocher / décocher les paires dont on reçoit les signaux."""
    rows = [[{"text": f"{'✅' if all_markets else '⬜'} 🌍 Tous les marchés Pocket Option"
                      + (f" ({n_markets} au-dessus de {min_payout} %)" if all_markets and min_payout else ""),
              "callback_data": "pair:ALL"}]]
    line = []
    for a, p in payouts:
        mark = "✅" if a in chosen else "⬜"
        line.append({"text": f"{mark} {name(a).replace(' OTC', '')}{f' {p}%' if p else ''}", "callback_data": f"pair:{a}"})
        if len(line) == 3:
            rows.append(line)
            line = []
    if line:
        rows.append(line)
    text = Html("💱 <b>Paires des signaux</b>\nAppuie sur une paire pour l'ajouter ✅ ou la retirer ⬜."
                + (f"\n<i>Le chiffre est le gain actuel ; un signal ne part qu'au-dessus de {min_payout} %.</i>"
                   if min_payout else "")
                + ("\n🌍 <b>Tous les marchés</b> : en plus de tes paires cochées, tous les marchés de Pocket Option "
                   "(OTC, forex, actions, crypto...) dont le gain dépasse le filtre, les mieux payés d'abord "
                   f"({MAX_MARKETS} au plus, pour que les signaux arrivent à temps)." if all_markets else ""))
    return text, {"inline_keyboard": rows}


def evening(rows: Sequence[dict], day: str) -> str:
    """Bilan du soir : tous les signaux analysés du jour, par setup, par paire et par heure."""
    def rate(w, n):
        return pct(w / n) if n else "-"

    def table(key, label, k=3):
        book: Dict[str, list] = {}
        for r in rows:
            for x in key(r):
                st = book.setdefault(x, [0, 0])
                st[0] += r["win"]
                st[1] += 1
        ok = [(n, w, t) for n, (w, t) in book.items() if t >= 5]
        ok.sort(key=lambda x: (-x[1] / x[2], -x[2]))
        fmt = lambda xs: ", ".join(f"{esc(label(n))} {rate(w, t)} ({t})" for n, w, t in xs) or "pas assez de trades"
        return fmt(ok[:k]), fmt(ok[::-1][:k])

    n = len(rows)
    w = sum(r["win"] for r in rows)
    lines = [f"🌙 <b>Bilan du {esc(day)} : {rate(w, n)}</b>", f"{w} gagnés sur {n} signaux analysés (envoyés ou non)", ""]
    for title, key, label in (("🎯 Setups", lambda r: r["setups"], str), ("💱 Paires", lambda r: [r["asset"]], pair_name),
                              ("🕐 Heures", lambda r: [r["hour"]], lambda h: f"{h} h")):
        best, worst = table(key, label)
        lines += [f"<b>{title}</b>", f"⬆️ Meilleurs : {best}", f"⬇️ Moins bons : {worst}", ""]
    lines.append("<i>Entre parenthèses : nombre de trades (5 au moins). Il faut plus de 54 % pour gagner.</i>")
    return Html("\n".join(lines))


MODE_INFO = {
    "tous": ("🌐 <b>Mode Tous les setups</b>",
             "Tous les setups du robot (ICT-SMC compris), à toute heure, sur tes paires OTC cochées. "
             "Le filtre de gain et la règle d'un seul signal par bougie (le mieux classé) restent.\n"
             "⚠️ Non validé : environ 50 % sur 3 mois OTC. Beaucoup plus de signaux. Reste sur le démo."),
    "normal": ("⭐ <b>Mode Normal</b>",
               "Un signal part seulement quand le setup, son sens et les couleurs des 5 dernières bougies "
               "forment l'un des 103 schémas gagnants (appris en bougies de 1 min), sur tes paires cochées.\n"
               "⚠️ Non validé : 52,2 % sur la semaine de test, 50,2 % sur les mois anciens. Reste sur le démo."),
    "r26": ("🔸 <b>Mode R26</b>",
            "Seuls les signaux R26 partent, avec ton filtre : la verte après la grande rouge reste sous la moitié "
            "de son corps et ses mèches font au plus la moitié de la bougie.\n"
            "📊 Avec le filtre : environ 54 % sur juillet-décembre 2026 (820 trades), mais 49,7 à 50,4 % sur l'année "
            "d'avant (1 600 trades) : non validé. Reste sur le démo."),
    "r10": ("🧪 <b>Mode R10</b>",
            "Tous les signaux R10, sans filtre RSI, Momentum ni DI, sur tes paires OTC cochées.\n"
            "⚠️ <b>Non validé</b> : 50,0 % sur 7 209 trades en 6 mois OTC. Reste sur le démo."),
    "r3": ("📈 <b>Mode R3 réel</b>",
           "Signaux R3 (des BUY seulement) sur 21 paires du forex <b>réel</b> (pas OTC), seulement si le gain est "
           "de 90 % ou plus.\n"
           "📊 53,5 % et 53,6 % sur deux périodes de contrôle (10 000 trades) ; il faut 52,6 % à 90 % de gain : "
           "marge d'environ 1 point, pas une certitude. Reste sur le démo.\n"
           "<i>Le forex réel est fermé le week-end, et les gains y sont souvent sous 90 % : ce mode peut rester "
           "muet longtemps.</i>"),
    "ict": ("🏦 <b>Mode ICT-SMC (OTC Reaction Sniper)</b>",
            "Setup A : rejet de liquidité sous un support ou au-dessus d'une résistance, en range, RSI qui reprend. "
            "Setup B : retest d'un niveau cassé, en tendance (EMA 20/50), RSI du bon côté de 50. "
            "Toutes les conditions du document sont obligatoires ; l'expiration suit le bouton Durée.\n"
            "⚠️ <b>Non validé</b> : 49 à 51 % sur environ 4 700 trades en 3 mois OTC. Il faut plus de 52,1 % avec un gain "
            "de 92 %. Reste sur le démo."),
}


MAX_MODES = 2  # modes actifs en même temps (demande de Mike, 31/12)


def modes_menu(current):
    """Message + boutons pour choisir les modes (2 au plus en même temps)."""
    current = [current] if isinstance(current, str) else list(current)
    rows = [[{"text": ("✅ " if m in current else "⬜ ") + label, "callback_data": f"mode:{m}"}]
            for m, label in MODE_BUTTONS.items()]
    names = " + ".join(esc(MODE_BUTTONS[m]) for m in current)
    return Html(f"🎛 <b>Mode{'s' if len(current) > 1 else ''} actif{'s' if len(current) > 1 else ''} : {names}</b>\n"
                f"Appuie sur un mode pour l'ajouter ou le retirer ({MAX_MODES} au plus ; un 3e remplace le plus ancien). "
                "Un signal part si l'un des modes actifs le retient."), {"inline_keyboard": rows}


def mode_switched(name: str, active=None) -> str:
    title, info = MODE_INFO[name]
    text = f"{title} activé\n{info}\n<i>Les paires cochées et le filtre de gain restent valables.</i>"
    if active and len(active) > 1:
        text += "\n\n🎛 <b>Modes actifs</b> : " + " + ".join(esc(MODE_BUTTONS[m]) for m in active)
    return Html(text)


def combo_switched(on: bool) -> str:
    if on:
        return Html("🧪 <b>Mode R10 activé</b>\n"
                    "Seuls les signaux R10 + RSI 21 + Momentum 20 + DI+/DI- 14 partent (des SELL seulement).\n"
                    "⚠️ <b>Non validé</b> : 60 % sur les 3 mois qui ont servi à le choisir, mais <b>45,3 %</b> sur les "
                    "3 mois d'avant (298 trades). Reste sur le démo.\n"
                    "<i>Rare : environ 1 signal par jour sur 5 paires, moins avec le filtre de gain. "
                    f"Appuie de nouveau sur {COMBO} pour revenir aux setups de chaque heure.</i>")
    return Html("🧪 <b>Mode R10 coupé</b>\nRetour aux setups de chaque heure.")


def help_text(entry_window: int) -> str:
    steps: List[str] = [
        "❓ <b>Comment utiliser le robot</b>", "",
        "1. ⏳ <b>PRÉPARE-TOI</b> : ouvre la paire sur Pocket Option, n'entre pas encore.",
        f"2. ⏱ <b>ENTRE MAINTENANT</b> : tu as {entry_window} s pour entrer, expiration 1 min.",
        "3. ✖️ <b>ANNULÉ</b> ou ⌛ <b>TROP TARD</b> : laisse passer.",
        "4. ✅ ou ❌ : le résultat arrive à la fin du trade.", "",
        "<b>BUY ⬆️</b> : le prix doit monter. <b>SELL ⬇️</b> : le prix doit descendre.", "",
        "<b>Les boutons</b>",
        f"{START} : recevoir les signaux", f"{STOP} : les couper", f"{REPORT} : tes résultats",
        f"{STATUS} : paires, gains et setups du moment", f"{PAIRS} : choisir les paires des signaux",
        f"{MODES_BTN} : choisir 1 ou 2 modes : Normal (setups de chaque heure), R26, "
        "R10, R3 sur le forex réel, ou ICT-SMC", "",
        "⚠️ La réussite n'est pas encore validée : reste sur le compte démo."]
    return Html("\n".join(steps))
