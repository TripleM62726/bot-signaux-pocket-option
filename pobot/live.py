"""Boucle live : à chaque clôture de bougie, scanne les actifs et envoie les signaux.

Usage : python -m pobot.live --assets EURUSD_otc GBPUSD_otc --timeframe 60
"""
from __future__ import annotations

import argparse
import asyncio
import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Dict, List, Optional

from .backtest import outcome
from .candles import Candle
from .context import Settings, build_context
from .engine import Signal, scan
from .feed import PocketOptionFeed
from .ict import SETUP_ID as ICT, ict_signal
from .sniper import SETUP_IDS as SNIPER_IDS, sniper_signal
from .schemas import SCHEMAS, best_match

# Mode 🏦 ICT-SMC : « OTC Reaction Sniper » (pobot/sniper.py) depuis le 31/12 ; False = ancienne stratégie (pobot/ict.py)
USE_SNIPER = True
# Mode Normal = schémas gagnants de tous les setups (demande de Mike, 01/01/2027) ; False = ancien tableau horaire
NORMAL_SCHEMAS = True
from .image import render_signal
from .notify import Notifier
from .recorder import Recorder
from .stats import SetupScore, StatsBook
from . import ui
from .combos import MIN_CLARITY, R3_ASSETS, R3_MIN_PAYOUT, clarity, r26_filter, r10_combo, r3_real
from .ui import hm, timer_line

# Paires OTC uniquement (demande de l'utilisateur, 2026-12-25)
DEFAULT_ASSETS = ["EURUSD_otc", "GBPUSD_otc", "USDJPY_otc", "AUDUSD_otc", "EURJPY_otc",
                  "USDCAD_otc", "USDCHF_otc", "NZDUSD_otc",
                  # Ajoutées en v1.11 (paires de devises OTC à 86-92 % de gain sur Pocket Option le 25/12/2026)
                  "EURGBP_otc", "EURCHF_otc", "GBPJPY_otc", "AUDCAD_otc", "AUDCHF_otc", "USDCNH_otc",
                  "NZDJPY_otc"]


@dataclass
class DayRisk:
    """Suivi virtuel des résultats (mise fixe en % du capital) pour appliquer le stop journalier."""
    stake_pct: float
    payout: float
    stop_pct: float
    day: str = ""
    pnl_pct: float = 0.0
    wins: int = 0
    losses: int = 0

    def roll(self) -> None:
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if today != self.day:
            self.day, self.pnl_pct, self.wins, self.losses = today, 0.0, 0, 0

    @property
    def stopped(self) -> bool:
        return self.stop_pct > 0 and self.pnl_pct <= -self.stop_pct

    def record(self, r: int) -> None:
        if r > 0:
            self.wins += 1
            self.pnl_pct += self.stake_pct * self.payout
        elif r < 0:
            self.losses += 1
            self.pnl_pct -= self.stake_pct


@dataclass
class Pending:
    asset: str
    signal: Signal
    entry: float
    expiry_ts: int  # début de la bougie qui doit être clôturée pour connaître le résultat


def best_score(scores: List[Optional[SetupScore]]) -> Optional[SetupScore]:
    known = [s for s in scores if s]
    return max(known, key=lambda s: s.winrate) if known else None


@dataclass
class Timing:
    """Bougie sur laquelle entrer : celle qui s'ouvre juste après la bougie signal."""
    entry_start: int  # ouverture de la bougie d'entrée
    deadline: int  # au-delà, le prix d'entrée est trop éloigné : on n'entre plus
    expiry: int  # fin du trade (expiration 1 bougie)

    @classmethod
    def of(cls, sig: Signal, tf: int, window: int) -> "Timing":
        start = sig.ts + tf
        return cls(start, start + window, start + tf)


async def countdown(notifier: Notifier, message_id: Optional[int], make_text, timing: Timing, step: int = 4,
                    photo: bool = False) -> None:
    """Met à jour la minuterie du message Telegram jusqu'à la limite d'entrée, puis affiche « trop tard »."""
    if message_id is None:
        return
    while True:
        now = time.time()
        await asyncio.sleep(min(step, max(0.0, timing.deadline - now)) or step)
        final = time.time() >= timing.deadline
        if photo:
            await asyncio.to_thread(notifier.edit_caption, message_id, make_text(time.time()), final)
        elif final:
            await asyncio.to_thread(notifier.edit_text, message_id, make_text(time.time()))
        if final:
            return


def hour_add(hour: dict, asset: str, setups, r: int) -> None:
    hour["n"] += 1
    hour["w"] += r > 0
    hour["l"] += r < 0
    for key, name in [("assets", asset)] + [("setups", s) for s in setups]:
        st = hour[key].setdefault(name, [0, 0])
        st[0] += r > 0
        st[1] += 1


ALERT_MARKER = ".alerte_envoyee"


def alert(notifier: Notifier, text: str) -> None:
    """Alerte de panne (envoi direct) + marqueur pour que le workflow GitHub n'envoie pas la même."""
    notifier.send(text)
    try:
        with open(ALERT_MARKER, "w", encoding="utf-8") as f:
            f.write(text)
    except OSError:
        pass


_BG_TASKS: set = set()


def keep(task: asyncio.Task) -> asyncio.Task:
    _BG_TASKS.add(task)
    task.add_done_callback(_BG_TASKS.discard)
    return task


def bg_send(notifier: Notifier, text: str) -> None:
    """Envoi Telegram en arrière-plan : un Telegram lent ne retarde jamais l'analyse des paires."""
    asyncio.get_running_loop().run_in_executor(None, notifier.send, text)


async def send_signal(notifier: Notifier, make_text, img_job, label: str, timing: "Timing",
                      after_sent=None) -> None:
    """Un seul message par signal : l'image avec le texte en légende (minuterie dans la légende).
    Si l'envoi de la photo échoue, le texte part seul pour ne pas perdre le signal.
    after_sent(ok) est lancé une fois le signal parti (range la pré-alerte), sans retarder la minuterie."""
    try:
        img = await asyncio.to_thread(img_job)
    except Exception as e:
        print(f"Image impossible pour {label} : {e}", flush=True)
        img = None
    if not notifier.enabled:  # console seulement
        notifier.send(make_text(time.time()), img)
        if after_sent:
            await after_sent(True)
        return
    mid = await asyncio.to_thread(notifier.send, make_text(time.time()), img) if img else None
    photo = mid is not None
    if not photo:
        mid = await asyncio.to_thread(notifier.send, make_text(time.time()))
    if after_sent:
        keep(asyncio.create_task(after_sent(mid is not None)))
    await countdown(notifier, mid, make_text, timing, photo=photo)


async def run(args) -> None:
    from . import __version__
    settings = Settings.profile(args.profile)
    book = StatsBook(args.stats)
    notifier = Notifier()
    risk = DayRisk(args.stake, args.payout, args.daily_stop)
    others = [a for a in args.assets if not a.endswith("_otc")]
    if others:
        print(f"Paires non OTC ignorées : {', '.join(others)}", flush=True)
    args.assets = [a for a in args.assets if a.endswith("_otc")]
    feed = PocketOptionFeed(demo=not args.real)
    try:
        await feed.connect()
    except SystemExit as e:
        alert(notifier, f"⛔ Robot arrêté au démarrage : {e}")
        raise
    tf = args.timeframe
    failures: Dict[str, int] = {}
    retry_at: Dict[str, float] = {}
    stop_announced = False
    sent_ids: set = set()
    pause = {"until": 0.0}
    health = {"last_ok": time.time(), "alerted": False}
    payout_missing = {"n": 0, "alerted": False}
    control = {"on": True, "modes": ["normal"], "all": False, "tf": args.timeframe, "assets": list(args.send_assets or args.assets)}
    tally = ui.new_tally(time.time())  # résultats des signaux envoyés (et eux seuls)

    async def commands() -> None:
        """Boutons Start / Stop dans Telegram (seulement depuis TA discussion) : n'agissent que sur l'envoi des
        signaux de test. La collecte des bougies et l'enregistrement de tous les signaux continuent toujours."""
        last = await asyncio.to_thread(notifier.get_updates, -1, 0)  # ignorer les appuis faits pendant une relance
        offset = last[-1]["update_id"] + 1 if last else None
        while True:
            for up in await asyncio.to_thread(notifier.get_updates, offset):
                offset = up["update_id"] + 1
                cb = up.get("callback_query")
                if cb:
                    if str(cb.get("data", "")).startswith("mode:"):
                        await on_mode_button(cb)
                    elif str(cb.get("data", "")).startswith("tf:"):
                        await on_period_button(cb)
                    else:
                        await on_pair_button(cb)
                    continue
                msg = up.get("message") or {}
                if str(msg.get("chat", {}).get("id")) != str(notifier.chat_id):
                    continue
                act = ui.action(msg.get("text"))
                if act is None:
                    continue
                if act == "duree":
                    text, markup = ui.periods_menu(control["tf"])
                    await asyncio.to_thread(notifier.send_inline, text, markup)
                    continue
                if act == "modes":
                    text, markup = ui.modes_menu(control["modes"])
                    await asyncio.to_thread(notifier.send_inline, text, markup)
                    continue
                if act == "paires":
                    text, markup = pairs_menu()
                    await asyncio.to_thread(notifier.send_inline, text, markup)
                    continue
                if act not in ("start", "stop"):
                    await asyncio.to_thread(notifier.send_keyboard, answer(act))
                    continue
                on = act == "start"
                control["on"] = on
                try:
                    recorder.add_state(on)
                except OSError:
                    pass
                print(f"Bouton {'Start' if on else 'Stop'} : envoi des signaux {'activé' if on else 'coupé'}", flush=True)
                await asyncio.to_thread(notifier.send_keyboard, ui.switched(on))

    def pairs_menu():
        return ui.pairs_menu(control["assets"], [(a, feed.payout(a)) for a in args.assets], args.min_payout,
                             control["all"], len(all_markets()))

    def all_markets() -> List[str]:
        """« Tous les marchés » : les marchés de Pocket Option (hors 15 paires) dont le gain passe le filtre,
        les mieux payés d'abord, ui.MAX_MARKETS au plus (sinon le cycle serait trop long pour entrer à temps)."""
        if not control["all"]:
            return []
        floor = args.min_payout or 0
        pays = [(a, p) for a, p in dict(feed.client.payouts).items()
                if a not in args.assets and p and p > floor and time.time() >= retry_at.get(a, 0)]
        return [a for a, _ in sorted(pays, key=lambda x: -x[1])[:ui.MAX_MARKETS]]

    def chosen(asset: str) -> bool:
        return asset in control["assets"] or (control["all"] and asset not in args.assets
                                              and asset in feed.client.payouts)

    async def on_mode_button(cb: dict) -> None:
        """Menu 🎛 Modes : un appui ajoute ou retire un mode (2 au plus ; un 3e remplace le plus ancien).
        Seulement depuis TA discussion."""
        msg = cb.get("message") or {}
        name = str(cb.get("data", ""))[5:]
        if str(msg.get("chat", {}).get("id")) != str(notifier.chat_id) or name not in ui.MODE_BUTTONS:
            return
        modes = control["modes"]
        if name in modes:
            if len(modes) == 1:
                await asyncio.to_thread(notifier.answer_button, cb["id"], "Garde au moins un mode.")
                return
            modes.remove(name)
            note, added = f"{ui.MODE_BUTTONS[name]} retiré", False
        else:
            modes.append(name)
            del modes[:-ui.MAX_MODES]
            note, added = f"{ui.MODE_BUTTONS[name]} activé", True
        try:
            recorder.add_mode(modes)
        except OSError:
            pass
        print(f"Modes choisis : {'+'.join(modes)}", flush=True)
        _, markup = ui.modes_menu(modes)
        await asyncio.to_thread(notifier.answer_button, cb["id"], note, msg.get("message_id"), markup)
        if added:
            await asyncio.to_thread(notifier.send_keyboard, ui.mode_switched(name, modes))

    async def on_period_button(cb: dict) -> None:
        """Choix de la durée 1, 3 ou 5 min (seulement depuis TA discussion) ; appliquée à la bougie suivante."""
        msg = cb.get("message") or {}
        value = str(cb.get("data", ""))[3:]
        if str(msg.get("chat", {}).get("id")) != str(notifier.chat_id) or not value.isdigit() \
                or int(value) not in ui.PERIODS:
            return
        control["tf"] = int(value)
        try:
            recorder.add_period(control["tf"])
        except OSError:
            pass
        print(f"Durée choisie : {control['tf']} s", flush=True)
        _, markup = ui.periods_menu(control["tf"])
        await asyncio.to_thread(notifier.answer_button, cb["id"], f"Durée {ui.PERIODS[control['tf']]}",
                                msg.get("message_id"), markup)
        await asyncio.to_thread(notifier.send_keyboard, ui.period_switched(control["tf"]))

    async def on_pair_button(cb: dict) -> None:
        """Bouton d'une paire dans la liste : l'ajoute ou la retire (seulement depuis TA discussion)."""
        msg = cb.get("message") or {}
        if str(msg.get("chat", {}).get("id")) != str(notifier.chat_id) or not str(cb.get("data", "")).startswith("pair:"):
            return
        asset = cb["data"][5:]
        if asset == "ALL":
            control["all"] = not control["all"]
            note = "Tous les marchés " + ("ajoutés" if control["all"] else "retirés")
            try:
                recorder.add_pairs(control["assets"] + (["ALL"] if control["all"] else []))
            except OSError:
                pass
            print(f"Tous les marchés : {'oui' if control['all'] else 'non'} ({len(all_markets())} lus)", flush=True)
            _, markup = pairs_menu()
            await asyncio.to_thread(notifier.answer_button, cb["id"], note, msg.get("message_id"), markup)
            return
        if asset not in args.assets:
            return
        chosen = control["assets"]
        if asset in chosen:
            if len(chosen) == 1:
                await asyncio.to_thread(notifier.answer_button, cb["id"], "Garde au moins une paire (ou appuie sur Stop).")
                return
            chosen.remove(asset)
            note = f"{ui.name(asset)} retirée"
        else:
            chosen.append(asset)
            note = f"{ui.name(asset)} ajoutée"
        try:
            recorder.add_pairs(chosen + (["ALL"] if control["all"] else []))
        except OSError:
            pass
        print(f"Paires choisies : {' '.join(chosen)}", flush=True)
        _, markup = pairs_menu()
        await asyncio.to_thread(notifier.answer_button, cb["id"], note, msg.get("message_id"), markup)

    def answer(act: str) -> str:
        """Réponse aux boutons Bilan, État et Aide."""
        if act == "bilan":
            return ui.report(tally, risk, args.hourly)
        if act == "etat":
            return ui.status(control["on"], shown_setups(), [(a, feed.payout(a)) for a in control["assets"]],
                             args.schedule, time.time() - health["last_ok"], __version__, args.min_payout, control["tf"])
        return ui.help_text(args.entry_window)


    def normal_shown() -> List[str]:
        return [f"Schémas gagnants ({len(SCHEMAS)})"] if NORMAL_SCHEMAS else setups_now()

    def shown_setups() -> List[str]:
        if control["modes"] == ["normal"]:
            return normal_shown()
        return [x for m in control["modes"] for x in (normal_shown() if m == "normal" else [ui.MODE_BUTTONS[m]])]

    def rank(asset: str, sig, cs=None) -> tuple:
        """Classement des signaux de test : d'abord le meilleur setup (ordre de --send-setups, du meilleur
        au moins bon d'après l'analyse), puis la meilleure paire (ordre de --send-assets), puis le plus de setups."""
        allowed = setups_now()
        setup_rank = min((allowed.index(s) for s in sig.setups if s in allowed), default=99)
        if NORMAL_SCHEMAS and cs is not None and "normal" in control["modes"]:
            m = best_match(sig.setups, sig.direction, cs)
            if m:
                setup_rank = -m[2]  # le schéma le plus réussi sur le mois passe d'abord
        order = control["assets"]
        return (setup_rank, order.index(asset) if asset in order else 99, -len(sig.setups))

    def selected(asset: str, sig, cs=None) -> bool:
        """Mode collecte : seuls les signaux des setups ET paires choisis partent sur Telegram."""
        if not args.hourly:
            return True
        if not control["on"]:
            return False
        return any(normal_ok(asset, sig, cs) if m == "normal" else mode_ok(m, asset, sig, cs) for m in control["modes"])

    def normal_ok(asset: str, sig, cs=None) -> bool:
        """Mode Normal : un schéma gagnant (setup + sens + couleurs des 5 dernières bougies) sur les paires choisies,
        au-dessus du filtre de gain. Avec NORMAL_SCHEMAS = False : les setups de l'heure (ancien tableau)."""
        if NORMAL_SCHEMAS:
            if not (control["on"] and chosen(asset) and cs is not None and best_match(sig.setups, sig.direction, cs)):
                return False
        else:
            allowed = setups_now()
            if not (allowed and control["on"] and chosen(asset)
                    and any(sid in allowed for sid in sig.setups)):
                return False
        if args.min_payout:
            # Seulement si le payout de la paire est connu et STRICTEMENT au-dessus du minimum (demande de Mike, 28/12)
            p = feed.payout(asset)
            if p is None:
                payout_missing["n"] += 1
                return False
            if p <= args.min_payout:
                return False
        return True

    def payout_ok(asset: str, minimum: int, strict: bool) -> bool:
        p = feed.payout(asset)
        if p is None:
            payout_missing["n"] += 1
            return False
        return p > minimum if strict else p >= minimum

    def mode_ok(name: str, asset: str, sig, cs) -> bool:
        """Règle du mode choisi (hors Normal). Pour ajouter un mode : une entrée ici, un bouton dans
        ui.MODE_BUTTONS et un texte dans ui.MODE_INFO."""
        if cs is None:
            return False
        if name == "r26":  # R26 seul (remplace le mode Q3, demande de Mike, 30/12), paires OTC cochées, filtre de gain
            return chosen(asset) and "R26" in sig.setups and r26_filter(cs) \
                and (not args.min_payout or payout_ok(asset, args.min_payout, strict=True))
        if name == "r10":  # R10 seul, sans filtre RSI/Momentum/DI (demande de Mike, 30/12), paires OTC cochées, filtre de gain
            return chosen(asset) and "R10" in sig.setups \
                and (not args.min_payout or payout_ok(asset, args.min_payout, strict=True))
        if name == "r3":  # R3 sur le forex réel, gain de 90 % ou plus
            return r3_real(asset, sig.setups, sig.direction, cs, tf) and payout_ok(asset, R3_MIN_PAYOUT, strict=False)
        if name == "tous":  # tous les setups sans exception, sur les paires OTC cochées, filtre de gain habituel
            return chosen(asset) \
                and (not args.min_payout or payout_ok(asset, args.min_payout, strict=True))
        if name == "ict":  # ICT-SMC (pobot/ict.py), sur les paires OTC cochées, filtre de gain habituel
            ids = SNIPER_IDS if USE_SNIPER else (ICT,)
            return chosen(asset) and any(s in ids for s in sig.setups) \
                and (not args.min_payout or payout_ok(asset, args.min_payout, strict=True))
        return False

    def detect(asset: str, cs, ctx) -> Optional[Signal]:
        """Signal de la bougie : celui d'ICT-SMC d'abord quand ce mode est actif, sinon celui des setups."""
        if ("ict" in control["modes"] or "tous" in control["modes"]) and chosen(asset):
            sig = sniper_signal(cs, tf) if USE_SNIPER else ict_signal(cs)
            if sig:
                return sig
        # R3 sur le forex réel garde les règles du test qui a justifié ce mode (sans le filtre de zone SNR)
        real = "r3" in control["modes"] and asset in R3_ASSETS and asset not in args.assets
        return scan(cs, settings, enabled_for(asset), ctx=ctx, market=not real)

    def scan_assets() -> List[str]:
        """Paires lues à chaque minute : les 15 OTC, plus le forex réel quand le mode R3 est actif."""
        # Une paire réelle n'est lue que si son gain atteint déjà 90 % : sinon aucun signal ne pourrait partir, et
        # une paire fermée (week-end) ferait perdre plusieurs secondes aux paires OTC.
        extra = [a for a in R3_ASSETS if a not in args.assets and (feed.payout(a) or 0) >= R3_MIN_PAYOUT] \
            if "r3" in control["modes"] else []
        return list(args.assets) + extra + [a for a in all_markets() if a not in extra]

    def enabled_for(asset: str):
        if "r3" in control["modes"] and asset in R3_ASSETS and asset not in args.assets:
            return ["R3"]  # R3 jugé seul, comme dans le test (un setup opposé ne doit pas l'annuler)
        return None if args.all_setups or "tous" in control["modes"] else book.enabled(asset)

    def setups_now() -> List[str]:
        """Setups envoyés à l'heure actuelle (heure locale du robot = Haïti) : --schedule s'il couvre l'heure,
        sinon --send-setups. Format de --schedule : « 0-5=R10,R25 12-17=R6 » (heures de début et de fin incluses)."""
        hour_now = datetime.now().astimezone().hour
        for item in args.schedule:
            hours, _, ids = item.partition("=")
            start, _, end = hours.partition("-")
            if int(start) <= hour_now <= int(end or start):
                return [x for x in ids.split(",") if x]
        return args.send_setups
    hour = {"key": datetime.now().astimezone().strftime("%Y-%m-%d %H"), "n": 0, "w": 0, "l": 0, "assets": {}, "setups": {}}
    warned_history: Dict[str, int] = {}
    last_seen: Dict[str, int] = {}
    prealerts: Dict[str, tuple] = {}  # actif -> (direction, ts de la bougie, tâche d'envoi → id du message)
    pending: List[Pending] = []
    os.makedirs("signals", exist_ok=True)
    recorder = Recorder(args.record_dir, tf)
    if args.no_record:
        # Collecte arrêtée (demande de Mike, 28/12) : plus de bougies ni pré-alertes ; restent l état des boutons, les paires choisies et les résultats (bilan du soir).
        # Les signaux et le bilan horaire n'en ont pas besoin (bougies gardées en mémoire).
        recorder.add_candles = lambda *a, **k: 0
        # add_result reste actif : le bilan du soir lit les résultats du jour (petit fichier)
        recorder.add_prealert = lambda *a, **k: None
        args.no_export = True
    control["on"] = recorder.last_state(default=True)
    control["modes"] = [m for m in recorder.last_mode() if m in ui.MODE_BUTTONS][-ui.MAX_MODES:] or ["normal"]
    saved_tf = recorder.last_period(args.timeframe)
    control["tf"] = saved_tf if saved_tf in ui.PERIODS or saved_tf == args.timeframe else args.timeframe
    tf = control["tf"]
    control["all"] = "ALL" in (recorder.last_pairs() or [])
    saved_pairs = [a for a in (recorder.last_pairs() or []) if a in args.assets]
    if saved_pairs:
        control["assets"] = saved_pairs
    # Choix imposés au lancement manuel (entrées de bot.yml), puis gardés comme s'ils venaient des boutons
    forced_mode = os.environ.get("CHOIX_MODE", "").strip().lower()
    forced_modes = [m for m in forced_mode.split("+") if m in ui.MODE_BUTTONS][-ui.MAX_MODES:]
    if forced_modes:
        control["modes"] = forced_modes
        recorder.add_mode(forced_modes)
        print(f"Mode imposé au lancement : {forced_mode}", flush=True)
    forced_all = os.environ.get("CHOIX_TOUS_MARCHES", "").strip().lower()
    if forced_all in ("oui", "non"):
        control["all"] = forced_all == "oui"
        recorder.add_pairs(control["assets"] + (["ALL"] if control["all"] else []))
        print(f"Tous les marchés imposé au lancement : {forced_all}", flush=True)
    if args.hourly and args.send_setups:
        keep(asyncio.create_task(commands()))

    def export(reason: str) -> None:
        if args.no_export:
            return
        path = recorder.archive()
        if path:
            notifier.send_file(path, f"📦 Enregistrements pour le backtest ({reason}) : bougies + résultats des signaux")
    tg_problem = notifier.check()
    if tg_problem:
        print(f"⚠️ Telegram NE FONCTIONNE PAS : {tg_problem}\n   Les signaux s'afficheront seulement ici.", flush=True)
    print("Chargement de l'historique de chaque paire...", flush=True)
    for asset in args.assets:
        try:
            cs = await feed.candles(asset, tf, count=args.history)
            print(f"  {asset} : {len(cs)} bougies", flush=True)
        except SystemExit:
            raise
        except Exception as e:
            print(f"  {asset} : pas de réponse ({e})", flush=True)
    if args.hourly and args.send_setups:
        loop = asyncio.get_running_loop()
        loop.run_in_executor(None, notifier.set_menu)
        # Sans sonnerie : le robot se relance tout seul plusieurs fois par jour
        loop.run_in_executor(None, notifier.send_keyboard, ui.started(control["on"], shown_setups(), __version__, tf), True)
    elif args.hourly:
        bg_send(notifier, f"🤖 Robot démarré (version {__version__}, collecte) : pas de signaux, un bilan chaque heure.")
    elif not book.loaded:
        bg_send(notifier, f"🤖 Robot démarré (version {__version__}, compte démo).\n⚠️ Aucun backtest sur les données Pocket Option pour "
                          "l'instant : les signaux ne sont PAS filtrés par leur taux de réussite. Reste sur le démo.")
    chosen_now = control["assets"]
    print(f"Robot démarré · version {__version__} · profil {args.profile} (EMA {settings.ema_small}/{settings.ema_big}, "
          f"{settings.min_history} bougies) · {len(args.assets)} actifs · bougies {tf}s · statistiques {'chargées' if book.loaded else 'absentes (tous les setups)'} · "
          f"Telegram {'en échec (console)' if tg_problem else 'actif'} · payouts connus : "
          f"{', '.join(f'{x.replace(chr(95) + 'otc', '')} {feed.payout(x)} %' for x in chosen_now if feed.payout(x)) or 'aucun'}",
          flush=True)
    async def prealert_scan(close_ts: int) -> None:
        """Quelques secondes avant la clôture : analyse la bougie en cours comme si elle était finie."""
        found = []
        for asset in scan_assets():
            if time.time() < retry_at.get(asset, 0) or time.time() > close_ts - 2:
                continue
            try:
                cs = await feed.candles(asset, tf, count=args.history)
            except SystemExit:
                raise
            except Exception:
                continue
            upto = [c for c in cs if c.ts < close_ts]  # bougies finies + bougie en cours
            if len(upto) < settings.min_history + 1 or upto[-1].ts != close_ts - tf:
                continue
            sig = detect(asset, upto, build_context(upto, settings))
            if not sig or not selected(asset, sig, upto) or (args.hourly and close_ts < pause["until"]):
                continue
            found.append((asset, sig, upto))
        # Un seul signal part par bougie : 2 pré-alertes au plus (les mieux classées), pour ne pas inonder Telegram
        for asset, sig, _ in sorted(found, key=lambda x: rank(*x))[:2 if args.hourly else len(found)]:
            task = keep(asyncio.create_task(asyncio.to_thread(
                notifier.send, ui.prealert(asset, sig.direction, close_ts))))
            prealerts[asset] = (sig.direction, sig.ts, task)
            print(f"{asset} : pré-alerte {sig.direction} (clôture à {hm(close_ts, True)})", flush=True)

    awaiting: Dict[str, tuple] = {}  # pré-alertes confirmées dont le signal n'est pas encore parti

    async def close_prealert(asset: str, pre: tuple, state: str) -> None:
        """state : ko (annulé), autre (confirmé mais pas envoyé), ok (envoyé : la pré-alerte est effacée)."""
        direction, ts, task = pre
        confirmed = state != "ko"
        try:
            mid = await task
        except Exception:
            mid = None
        if state == "ok":
            await asyncio.to_thread(notifier.delete, mid)
        else:
            await asyncio.to_thread(notifier.edit_text, mid, ui.prealert(asset, direction, ts + tf, state))
        try:
            recorder.add_prealert(asset, direction, ts, confirmed)
        except OSError:
            pass
        if not confirmed:
            print(f"{asset} : pré-alerte {direction} annulée", flush=True)

    def tidy(asset: str):
        """À lancer une fois le signal envoyé : range sa pré-alerte (rien à faire s'il n'y en a pas eu)."""
        pre = awaiting.pop(asset, None)
        if pre is None:
            return None

        async def done(sent: bool) -> None:
            await close_prealert(asset, pre, "ok" if sent else "autre")
        return done

    async def watchdog() -> None:
        """Prévient si plus aucune bougie n'arrive depuis 5 min (connexion bloquée), puis quand ça repart."""
        while True:
            await asyncio.sleep(30)
            silent = time.time() - health["last_ok"]
            if silent > max(300, 2 * tf + 60) and not health["alerted"]:
                health["alerted"] = True
                bg_send(notifier, f"⚠️ PANNE : plus aucune bougie reçue depuis {int(silent // 60)} min. "
                                  f"Le robot essaie de se reconnecter.")
            if args.min_payout and payout_missing["n"] >= 5 and not payout_missing["alerted"] \
                    and not any(feed.payout(a) for a in (control["assets"])):
                payout_missing["alerted"] = True
                bg_send(notifier, "⚠️ Le robot n'arrive pas à lire les payouts de Pocket Option : les signaux "
                                  f"ne sont pas envoyés (filtre à plus de {args.min_payout} %). Le bilan de chaque heure continue.")
            if silent < tf + 60 and health["alerted"]:
                health["alerted"] = False
                bg_send(notifier, "✅ Rétabli : les bougies arrivent de nouveau.")

    keep(asyncio.create_task(watchdog()))
    try:
        while True:
            if control["tf"] != tf:
                # Nouvelle durée : les signaux en cours (ancienne durée) ne sont plus suivis
                tf = control["tf"]
                pending.clear()
                prealerts.clear()
                pause["until"] = 0.0
                print(f"Durée appliquée : bougies et expiration de {tf // 60} min", flush=True)
            now = time.time()
            next_close = (int(now) // tf + 1) * tf
            if args.prealert and (not args.hourly or args.send_setups) and next_close - now > args.prealert + 3 and not risk.stopped:
                await asyncio.sleep(next_close - args.prealert - time.time())
                await prealert_scan(next_close)
            # Attendre la clôture de la bougie (+1 s pour recevoir le premier prix de la suivante)
            await asyncio.sleep(max(0.0, next_close + 1 - time.time()))
            previous_day = risk.day
            risk.roll()
            if args.hourly:
                hour_now = datetime.now().astimezone().strftime("%Y-%m-%d %H")
                if hour_now != hour["key"]:
                    if hour["n"]:
                        bg_send(notifier, ui.hourly(hour, risk))
                    if args.evening_hour is not None and int(hour_now[-2:]) == args.evening_hour and hour["key"]:
                        today = hour_now[:10]
                        rows = recorder.results_of_day(today)
                        if rows:
                            bg_send(notifier, ui.evening(rows, datetime.strptime(today, "%Y-%m-%d").strftime("%d/%m")))
                    hour.update(key=hour_now, n=0, w=0, l=0, assets={}, setups={})
            if not risk.stopped:
                stop_announced = False
            if previous_day and risk.day != previous_day:
                await asyncio.to_thread(export, f"journée du {previous_day}")
            cycle_start, ok_count, tried = time.time(), 0, 0
            # Les paires pré-alertées d'abord : leur confirmation part le plus vite possible
            assets_now = scan_assets()
            order = [a for a in assets_now if a in prealerts] + [a for a in assets_now if a not in prealerts]
            results, stop_line, candidates = [], "", []
            cycles = health.get("cycles", 0) + 1
            health["cycles"] = cycles
            for asset in order:
                if time.time() < retry_at.get(asset, 0):
                    continue
                tried += 1
                try:
                    cs = await feed.candles(asset, tf, count=args.history)
                    failures[asset] = 0
                    health["last_ok"] = time.time()
                    ok_count += 1
                except SystemExit as e:
                    alert(notifier, f"⛔ Robot arrêté : {e}")
                    raise
                except Exception as e:
                    failures[asset] = failures.get(asset, 0) + 1
                    if failures[asset] <= 3:
                        print(f"{asset} : lecture impossible ({e})", flush=True)
                    if failures[asset] >= (3 if asset in args.assets else 1) and ok_count > 0:
                        retry_at[asset] = time.time() + 600
                        print(f"{asset} : mis de côté 10 min après 3 échecs", flush=True)
                    continue
                closed = [c for c in cs if c.ts + tf <= time.time()]
                try:
                    recorder.add_candles(asset, closed)
                except OSError as e:
                    print(f"{asset} : enregistrement impossible ({e})", flush=True)
                if len(closed) < settings.min_history:
                    if warned_history.get(asset) != len(closed) // 30:
                        warned_history[asset] = len(closed) // 30
                        print(f"{asset} : historique {len(closed)}/{settings.min_history} bougies, "
                              f"signaux dès qu'il est complet (il s'allonge chaque minute)", flush=True)
                    continue
                last = closed[-1]
                # Résultats des signaux précédents
                for p in [p for p in pending if p.asset == asset]:
                    done = next((c for c in closed if c.ts == p.expiry_ts), None)
                    if done:
                        r = outcome(p.signal.direction, p.entry, done.close)
                        risk.record(r)
                        try:
                            recorder.add_result(asset, p.signal.direction, p.signal.setups, p.signal.ts,
                                                p.entry, done.close, r)
                        except OSError:
                            pass
                        pending.remove(p)
                        if not args.hourly or (asset, p.signal.ts) in sent_ids:
                            results.append((asset, p.signal.direction, r))
                            ui.tally_add(tally, r)
                        hour_add(hour, asset, p.signal.setups, r)
                        if risk.stopped and not stop_announced:
                            stop_announced = True
                            stop_line = f"⛔ Stop journalier atteint ({risk.pnl_pct:+.1f} %). Plus de signaux aujourd'hui."
                if last_seen.get(asset) == last.ts:
                    continue
                last_seen[asset] = last.ts
                if risk.stopped:
                    continue
                ctx = build_context(closed, settings)
                sig = detect(asset, closed, ctx)
                pre = prealerts.pop(asset, None)
                if pre:
                    confirmed = bool(sig) and sig.direction == pre[0] and sig.ts == pre[1]
                    if confirmed:
                        awaiting[asset] = pre
                    else:
                        keep(asyncio.create_task(close_prealert(asset, pre, "ko")))
                if not sig:
                    continue
                level = ctx.nearest_level(last.close) if any(s in ("R1", "R2", "R5", "R6", "R7", "R8", "R13", "R14", "UG8", "UG9", "SR1", "SR2") for s in sig.setups) else None
                timing = Timing.of(sig, tf, args.entry_window)
                if time.time() >= timing.deadline:
                    print(f"{asset} : signal {sig.direction} détecté trop tard, ignoré (bougie signal de {hm(sig.ts)}, "
                          f"calculé à {hm(int(time.time()), True)}, limite {hm(timing.deadline, True)})", flush=True)
                    continue
                if args.hourly and not selected(asset, sig, closed):
                    # Période de collecte : pas de message par signal, il compte seulement dans le bilan horaire
                    pending.append(Pending(asset, sig, last.close, last.ts + tf))
                    continue
                scores = [book.score(asset, sid) for sid in sig.setups]
                best = best_score(scores)
                def img_job(cl=closed, sg=sig, a=asset, lv=level, b=best, tm=timing, ts=last.ts):
                    return render_signal(cl, sg.direction, a, tf, sg.setups, lv,
                                         winrate=b.winrate if b else None, trades=b.trades if b else None,
                                         timing=(tm.entry_start, tm.deadline, tm.expiry), payout=feed.payout(a), zone=sg.zone,
                                         path=os.path.join("signals", f"{a}_{ts}.png"))

                def make_text(now, a=asset, sg=sig, sc=scores, tm=timing):
                    return ui.signal(a, sg, tf, risk.stake_pct, sc, tm, now, payout=feed.payout(a))

                pending.append(Pending(asset, sig, last.close, last.ts + tf))
                if args.hourly:
                    # Mode test : on garde le candidat, le meilleur de la minute part après la lecture des paires
                    q = clarity(closed, sig.setups, tf)
                    if any(s in SNIPER_IDS for s in sig.setups):
                        q = max(q, MIN_CLARITY)  # Reaction Sniper a ses propres conditions de validation
                    match = best_match(sig.setups, sig.direction, closed) if NORMAL_SCHEMAS and "normal" in control["modes"] else None
                    if match:
                        q = max(q, MIN_CLARITY)  # le schéma gagnant est la règle du test, sans note de netteté
                        print(f"{asset} {sig.direction} : schéma gagnant {match[0]} {match[1]} ({match[2]:.0%} sur le mois)", flush=True)
                    if q < MIN_CLARITY:
                        print(f"{asset} {sig.direction} écarté : figure pas assez nette ({q:.2f} < {MIN_CLARITY})", flush=True)
                        continue
                    # Le marché où la figure est la plus nette passe d'abord, puis le classement habituel
                    candidates.append(((-q,) + rank(asset, sig, closed), asset, sig, make_text, img_job, timing))
                    continue
                keep(asyncio.create_task(send_signal(notifier, make_text, img_job,
                                                     f"{asset.replace('_otc', ' OTC')} {sig.direction}", timing, tidy(asset))))
                sent_ids.add((asset, sig.ts))
            if candidates:
                candidates.sort(key=lambda c: c[0])
                _, asset, sig, make_text, img_job, timing = candidates[0]
                if time.time() < pause["until"]:
                    print(f"{len(candidates)} signal(s) non envoyé(s) : pause après le signal précédent", flush=True)
                elif time.time() < timing.deadline:
                    keep(asyncio.create_task(send_signal(notifier, make_text, img_job,
                                                         f"{asset.replace('_otc', ' OTC')} {sig.direction}", timing, tidy(asset))))
                    sent_ids.add((asset, sig.ts))
                    print(f"Signal envoyé : {asset} {sig.direction} · setups {', '.join(sig.setups)}", flush=True)
                    # Pause : la bougie suivante est sautée, il y a au moins 1 minute libre avant le prochain signal
                    pause["until"] = sig.ts + tf * (2 + args.pause_candles) - 5
                    if len(candidates) > 1:
                        print(f"{asset} {sig.direction} envoyé (le mieux classé de {len(candidates)})", flush=True)
            for asset in list(awaiting):  # confirmées mais pas envoyées (un meilleur signal est parti, ou trop tard)
                keep(asyncio.create_task(close_prealert(asset, awaiting.pop(asset), "autre")))
            if results and (not args.hourly or args.send_setups):
                # Un seul message pour tous les résultats de la minute (moins d'envois vers Telegram)
                bg_send(notifier, ui.results(results, tally, stop_line))
            if tried and ok_count == 0:
                # Aucune paire ne répond : la connexion est sans doute morte, on la refait
                retry_at.clear()
                try:
                    await feed.reconnect()
                except SystemExit as e:
                    alert(notifier, f"⛔ Robot arrêté : {e}")
                    raise
            elif time.time() - cycle_start > 8:
                print(f"(lecture des paires lente : {time.time() - cycle_start:.0f} s ; les derniers signaux "
                      f"risquent d'arriver trop tard)", flush=True)
            if cycles % 60 == 1:
                print(f"Cycle {cycles} : {ok_count}/{tried} paires lues en {time.time() - cycle_start:.1f} s", flush=True)
    finally:
        await feed.close()


def main() -> None:
    ap = argparse.ArgumentParser(description="Signaux Pocket Option en direct (lecture seule)")
    ap.add_argument("--assets", nargs="+", default=DEFAULT_ASSETS)
    ap.add_argument("--timeframe", type=int, default=60, help="Durée d'une bougie en secondes (60 = 1 min)")
    ap.add_argument("--history", type=int, default=300)
    ap.add_argument("--entry-window", type=int, default=10,
                    help="Secondes après l'ouverture de la bougie d'entrée pendant lesquelles on peut encore entrer")
    ap.add_argument("--stats", default="setup_stats.json", help="Statistiques produites par le backtest")
    ap.add_argument("--all-setups", action="store_true", help="Envoyer aussi les setups non gardés par le backtest (démo)")
    ap.add_argument("--stake", type=float, default=1.0, help="Mise conseillée en %% du capital")
    ap.add_argument("--payout", type=float, default=0.85)
    ap.add_argument("--hourly", action="store_true",
                    help="Période de collecte : aucun signal envoyé, un bilan sur Telegram chaque heure")
    ap.add_argument("--send-setups", nargs="*", default=[],
                    help="Avec --hourly : setups dont les signaux partent quand même sur Telegram")
    ap.add_argument("--send-assets", nargs="*", default=[],
                    help="Avec --send-setups : paires concernées (toutes si vide)")
    ap.add_argument("--schedule", nargs="*", default=[],
                    help="Setups envoyés selon l'heure locale, ex. 0-5=R10,R25 12-17=R6 (sinon --send-setups)")
    ap.add_argument("--evening-hour", type=int, default=None,
                    help="Heure locale du bilan du soir (par setup, paire et heure), ex. 21")
    ap.add_argument("--min-payout", type=int, default=0,
                    help="Mode test : n'envoyer que si le payout de la paire est STRICTEMENT au-dessus (ex. 90)")
    ap.add_argument("--pause-candles", type=int, default=1,
                    help="Mode test : bougies libres après chaque signal envoyé (1 = 1 minute)")
    ap.add_argument("--daily-stop", type=float, default=10.0, help="Stop journalier en %% du capital (0 = désactivé)")
    ap.add_argument("--real", action="store_true", help="Se connecter au compte réel (par défaut : démo)")
    ap.add_argument("--profile", choices=["rapide", "complet"], default=os.environ.get("PROFIL", "rapide"),
                    help="rapide : EMA 50/80, démarre avec ~95 bougies · complet : EMA 50/200, 220 bougies")
    ap.add_argument("--prealert", type=int, default=20,
                    help="Secondes avant la clôture pour la pré-alerte « Prépare-toi » (0 = désactivée)")
    ap.add_argument("--record-dir", default="enregistrements", help="Dossier des bougies et résultats enregistrés")
    ap.add_argument("--no-record", action="store_true",
                    help="Ne plus enregistrer bougies et signaux (ni archive quotidienne)")
    ap.add_argument("--no-export", action="store_true", help="Ne pas envoyer l'archive quotidienne sur Telegram")
    args = ap.parse_args()
    try:
        asyncio.run(run(args))
    except (KeyboardInterrupt, SystemExit):
        raise  # arrêt normal (fin de tâche, fenêtre fermée) ou déjà signalé
    except BaseException as e:
        alert(Notifier(), f"⛔ Robot planté : {type(e).__name__}: {str(e)[:300]}")
        raise


if __name__ == "__main__":
    main()
