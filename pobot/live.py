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
from .image import render_signal
from .notify import Notifier
from .recorder import Recorder
from .stats import SetupScore, StatsBook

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


def score_lines(scores: List[Optional[SetupScore]], sig: Signal) -> List[str]:
    out = []
    for sid, sc in zip(sig.setups, scores):
        if sc:
            where = "sur ce marché" if sc.scope == "marché" else "tous marchés"
            out.append(f"• {sid} : {sc.winrate:.0%} sur {sc.trades} trades jamais vus ({where})")
        else:
            out.append(f"• {sid} : pas encore de statistiques")
    return out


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


def hm(ts: int, seconds: bool = False) -> str:
    """Heure locale de la machine qui fait tourner le robot."""
    return datetime.fromtimestamp(ts).astimezone().strftime("%H:%M:%S" if seconds else "%H:%M")


def timer_line(t: Timing, now: float) -> str:
    left = int(t.deadline - now)
    if left <= 0:
        return f"⌛ TROP TARD : n'entre plus sur ce signal (limite {hm(t.deadline, True)})."
    return (f"⏱ ENTRE MAINTENANT sur la bougie de {hm(t.entry_start)} : il reste {left} s "
            f"(avant {hm(t.deadline, True)}). Fin du trade à {hm(t.expiry)}.")


def caption(asset: str, sig: Signal, tf: int, risk: DayRisk, scores: List[Optional[SetupScore]],
            timing: Timing, now: float, payout: Optional[int] = None) -> str:
    arrow = "🟢 BUY / CALL ⬆️" if sig.direction == "CALL" else "🔴 SELL / PUT ⬇️"
    best = best_score(scores)
    head = (f"Réussite sur périodes jamais vues : {best.winrate:.0%}" if best else
            "⚠️ Réussite inconnue : signal NON validé par un backtest (reste sur le démo)")
    return "\n".join([arrow, timer_line(timing, now), f"Actif : {asset.replace('_otc', ' OTC')}", head,
                      f"Expiration : {tf // 60} min"
                      + (f" · Payout actuel : {payout} % (à vérifier sur Pocket Option)" if payout else ""),
                      "Setups :", *score_lines(scores, sig),
                      f"Mise : {risk.stake_pct:g} % du capital · Bilan du jour : {risk.pnl_pct:+.1f} %"])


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


def hourly_report(hour: dict, risk: "DayRisk") -> str:
    def best(book: dict, k: int = 3) -> str:
        rows = sorted(book.items(), key=lambda kv: (-kv[1][0] / kv[1][1], -kv[1][1]))
        rows = [f"{n.replace('_otc', '')} {w}/{t}" for n, (w, t) in rows if t >= 3][:k]
        return ", ".join(rows) or "pas assez de trades"
    n, w, l = hour["n"], hour["w"], hour["l"]
    start = hour["key"][-2:]
    return "\n".join([
        f"📊 Bilan de {start} h à {(int(start) + 1) % 24} h (tous les signaux analysés, envoyés ou non)",
        f"Signaux : {n} · Gagnés {w} · Perdus {l} · Égalités {n - w - l}",
        f"Réussite : {f'{100 * w / n:.1f}'.replace('.', ',')} % (il faut plus de 54 % pour gagner avec un gain de 85 %)",
        f"Meilleures paires : {best(hour['assets'])}",
        f"Meilleurs setups : {best(hour['setups'])}",
        f"Bilan du jour (mise virtuelle 1 %) : {risk.pnl_pct:+.1f} % ({risk.wins} G / {risk.losses} P)",
    ])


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


async def send_signal(notifier: Notifier, make_text, img_job, label: str, timing: "Timing") -> None:
    """Un seul message par signal : l'image avec le texte en légende (minuterie dans la légende).
    Si l'envoi de la photo échoue, le texte part seul pour ne pas perdre le signal."""
    try:
        img = await asyncio.to_thread(img_job)
    except Exception as e:
        print(f"Image impossible pour {label} : {e}", flush=True)
        img = None
    if not notifier.enabled:  # console seulement
        notifier.send(make_text(time.time()), img)
        return
    mid = await asyncio.to_thread(notifier.send, make_text(time.time()), img) if img else None
    photo = mid is not None
    if not photo:
        mid = await asyncio.to_thread(notifier.send, make_text(time.time()))
    await countdown(notifier, mid, make_text, timing, photo=photo)


def prealert_text(asset: str, direction: str, entry_ts: int, state: str = "") -> str:
    arrow = "BUY / CALL ⬆️" if direction == "CALL" else "SELL / PUT ⬇️"
    name = asset.replace("_otc", " OTC")
    if state == "ok":
        return f"✅ CONFIRMÉ : {name} {arrow} (voir le signal juste en dessous)"
    if state == "ko":
        return f"❌ ANNULÉ : {name} {arrow}, pas de signal à la clôture. N'entre pas."
    return (f"⏳ PRÉPARE-TOI : {name}, {arrow} probable\n"
            f"Entrée possible sur la bougie de {hm(entry_ts)} si le signal est confirmé à la clôture.\n"
            f"Ce n'est PAS encore un signal d'entrée : attends « ENTRE MAINTENANT ».")


async def run(args) -> None:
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
    payout_missing = {"n": 0, "alerted": False}
    control = {"on": True}

    async def commands() -> None:
        """Boutons Start / Stop dans Telegram (seulement depuis TA discussion) : n'agissent que sur l'envoi des
        signaux de test. La collecte des bougies et l'enregistrement de tous les signaux continuent toujours."""
        last = await asyncio.to_thread(notifier.get_updates, -1, 0)  # ignorer les appuis faits pendant une relance
        offset = last[-1]["update_id"] + 1 if last else None
        while True:
            for up in await asyncio.to_thread(notifier.get_updates, offset):
                offset = up["update_id"] + 1
                msg = up.get("message") or {}
                if str(msg.get("chat", {}).get("id")) != str(notifier.chat_id):
                    continue
                text = (msg.get("text") or "").lower()
                if "start" in text or "reprendre" in text:
                    on = True
                elif "stop" in text or "pause" in text:
                    on = False
                else:
                    continue
                control["on"] = on
                try:
                    recorder.add_state(on)
                except OSError:
                    pass
                print(f"Bouton {'Start' if on else 'Stop'} : envoi des signaux {'activé' if on else 'coupé'}", flush=True)
                await asyncio.to_thread(notifier.send_keyboard,
                                        "▶️ Signaux activés : tu recevras les prochains signaux de test." if on else
                                        "⏸ Signaux coupés. Le bilan de chaque heure continue, et toutes les données "
                                        "sont toujours enregistrées. Appuie sur Start pour reprendre.")


    def rank(asset: str, sig) -> tuple:
        """Classement des signaux de test : d'abord le meilleur setup (ordre de --send-setups, du meilleur
        au moins bon d'après l'analyse), puis la meilleure paire (ordre de --send-assets), puis le plus de setups."""
        allowed = setups_now()
        setup_rank = min((allowed.index(s) for s in sig.setups if s in allowed), default=99)
        order = args.send_assets or args.assets
        return (setup_rank, order.index(asset) if asset in order else 99, -len(sig.setups))

    def selected(asset: str, sig) -> bool:
        """Mode collecte : seuls les signaux des setups ET paires choisis partent sur Telegram."""
        if not args.hourly:
            return True
        allowed = setups_now()
        if not (allowed and control["on"] and asset in (args.send_assets or args.assets)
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
        # Collecte arrêtée (demande de Mike, 28/12) : plus rien n'est écrit, sauf l'état des boutons Start / Stop.
        # Les signaux et le bilan horaire n'en ont pas besoin (bougies gardées en mémoire).
        recorder.add_candles = lambda *a, **k: 0
        recorder.add_result = lambda *a, **k: None
        recorder.add_prealert = lambda *a, **k: None
        args.no_export = True
    control["on"] = recorder.last_state(default=True)
    if args.hourly and args.send_setups:
        keep(asyncio.create_task(commands()))

    def export(reason: str) -> None:
        if args.no_export:
            return
        path = recorder.archive()
        if path:
            notifier.send_file(path, f"📦 Enregistrements pour le backtest ({reason}) : bougies + résultats des signaux")
    from . import __version__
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
    if not book.loaded or args.all_setups:
        if args.hourly:
            if args.send_setups:
                asyncio.get_running_loop().run_in_executor(None, notifier.send_keyboard, f"🤖 Robot démarré (version {__version__}, test sur démo) : signaux envoyés seulement pour "
                                  f"les setups {', '.join(args.send_setups)} sur "
                                  f"{', '.join(x.replace('_otc', '') for x in (args.send_assets or args.assets))}. "
                                  f"Bilan de tous les signaux chaque heure. ⚠️ Rien n'est encore validé : reste sur le démo.\n"
                                  + (f"Seulement si le payout de la paire dépasse {args.min_payout} %.\n" if args.min_payout else "")
                                  + (f"Setups selon l'heure : {' · '.join(args.schedule)} (sinon {', '.join(args.send_setups)})\n" if args.schedule else "") +
                                  f"Envoi des signaux : {'ACTIVÉ (⏸ Stop pour couper)' if control['on'] else 'COUPÉ (▶️ Start pour lancer)'}")
            else:
                bg_send(notifier, f"🤖 Robot démarré (version {__version__}, collecte) : pas de signaux, un bilan chaque heure.")
        else:
            bg_send(notifier, f"🤖 Robot démarré (version {__version__}, compte démo).\n⚠️ Aucun backtest sur les données Pocket Option pour "
                          "l'instant : les signaux ne sont PAS filtrés par leur taux de réussite. Reste sur le démo.")
    print(f"Robot démarré · version {__version__} · profil {args.profile} (EMA {settings.ema_small}/{settings.ema_big}, "
          f"{settings.min_history} bougies) · {len(args.assets)} actifs · bougies {tf}s · statistiques {'chargées' if book.loaded else 'absentes (tous les setups)'} · "
          f"Telegram {'en échec (console)' if tg_problem else 'actif'} · payouts connus : "
          f"{', '.join(f'{x.replace(chr(95) + 'otc', '')} {feed.payout(x)} %' for x in (args.send_assets or args.assets) if feed.payout(x)) or 'aucun'}",
          flush=True)
    async def prealert_scan(close_ts: int) -> None:
        """Quelques secondes avant la clôture : analyse la bougie en cours comme si elle était finie."""
        for asset in args.assets:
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
            enabled = None if args.all_setups else book.enabled(asset)
            sig = scan(upto, settings, enabled, ctx=build_context(upto, settings))
            if not sig or not selected(asset, sig) or (args.hourly and close_ts < pause["until"]):
                continue
            task = keep(asyncio.create_task(asyncio.to_thread(
                notifier.send, prealert_text(asset, sig.direction, close_ts))))
            prealerts[asset] = (sig.direction, sig.ts, task)
            print(f"{asset} : pré-alerte {sig.direction} (clôture à {hm(close_ts, True)})", flush=True)

    async def close_prealert(asset: str, pre: tuple, confirmed: bool) -> None:
        direction, ts, task = pre
        try:
            mid = await task
        except Exception:
            mid = None
        await asyncio.to_thread(notifier.edit_text, mid, prealert_text(asset, direction, ts + tf, "ok" if confirmed else "ko"))
        try:
            recorder.add_prealert(asset, direction, ts, confirmed)
        except OSError:
            pass
        if not confirmed:
            print(f"{asset} : pré-alerte {direction} annulée", flush=True)

    health = {"last_ok": time.time(), "alerted": False}

    async def watchdog() -> None:
        """Prévient si plus aucune bougie n'arrive depuis 5 min (connexion bloquée), puis quand ça repart."""
        while True:
            await asyncio.sleep(30)
            silent = time.time() - health["last_ok"]
            if silent > 300 and not health["alerted"]:
                health["alerted"] = True
                bg_send(notifier, f"⚠️ PANNE : plus aucune bougie reçue depuis {int(silent // 60)} min. "
                                  f"Le robot essaie de se reconnecter.")
            if args.min_payout and payout_missing["n"] >= 5 and not payout_missing["alerted"] \
                    and not any(feed.payout(a) for a in (args.send_assets or args.assets)):
                payout_missing["alerted"] = True
                bg_send(notifier, "⚠️ Le robot n'arrive pas à lire les payouts de Pocket Option : les signaux "
                                  f"ne sont pas envoyés (filtre à plus de {args.min_payout} %). Le bilan de chaque heure continue.")
            if silent < 120 and health["alerted"]:
                health["alerted"] = False
                bg_send(notifier, "✅ Rétabli : les bougies arrivent de nouveau.")

    keep(asyncio.create_task(watchdog()))
    try:
        while True:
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
                        bg_send(notifier, hourly_report(hour, risk))
                    hour.update(key=hour_now, n=0, w=0, l=0, assets={}, setups={})
            if not risk.stopped:
                stop_announced = False
            if previous_day and risk.day != previous_day:
                await asyncio.to_thread(export, f"journée du {previous_day}")
            cycle_start, ok_count, tried = time.time(), 0, 0
            # Les paires pré-alertées d'abord : leur confirmation part le plus vite possible
            order = [a for a in args.assets if a in prealerts] + [a for a in args.assets if a not in prealerts]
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
                    if failures[asset] >= 3 and ok_count > 0:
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
                        label = "✅ Gagné" if r > 0 else "❌ Perdu" if r < 0 else "➖ Égalité"
                        if not args.hourly or (asset, p.signal.ts) in sent_ids:
                            results.append(f"{label} · {asset.replace('_otc', ' OTC')} {p.signal.direction}")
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
                enabled = None if args.all_setups else book.enabled(asset)
                sig = scan(closed, settings, enabled, ctx=ctx)
                pre = prealerts.pop(asset, None)
                if pre:
                    confirmed = bool(sig) and sig.direction == pre[0] and sig.ts == pre[1]
                    keep(asyncio.create_task(close_prealert(asset, pre, confirmed)))
                if not sig:
                    continue
                level = ctx.nearest_level(last.close) if any(s in ("R1", "R2", "R5", "R6", "R7", "R8", "R13", "R14", "UG8", "UG9", "SR1", "SR2") for s in sig.setups) else None
                timing = Timing.of(sig, tf, args.entry_window)
                if time.time() >= timing.deadline:
                    print(f"{asset} : signal {sig.direction} détecté trop tard, ignoré (bougie signal de {hm(sig.ts)}, "
                          f"calculé à {hm(int(time.time()), True)}, limite {hm(timing.deadline, True)})", flush=True)
                    continue
                if args.hourly and not selected(asset, sig):
                    # Période de collecte : pas de message par signal, il compte seulement dans le bilan horaire
                    pending.append(Pending(asset, sig, last.close, last.ts + tf))
                    continue
                scores = [book.score(asset, sid) for sid in sig.setups]
                best = best_score(scores)
                def img_job(cl=closed, sg=sig, a=asset, lv=level, b=best, tm=timing, ts=last.ts):
                    return render_signal(cl, sg.direction, a, tf, sg.setups, lv,
                                         winrate=b.winrate if b else None, trades=b.trades if b else None,
                                         timing=(tm.entry_start, tm.deadline, tm.expiry),
                                         path=os.path.join("signals", f"{a}_{ts}.png"))

                def make_text(now, a=asset, sg=sig, sc=scores, tm=timing):
                    return caption(a, sg, tf, risk, sc, tm, now, payout=feed.payout(a))

                pending.append(Pending(asset, sig, last.close, last.ts + tf))
                if args.hourly:
                    # Mode test : on garde le candidat, le meilleur de la minute part après la lecture des paires
                    candidates.append((rank(asset, sig), asset, sig, make_text, img_job, timing))
                    continue
                keep(asyncio.create_task(send_signal(notifier, make_text, img_job,
                                                     f"{asset.replace('_otc', ' OTC')} {sig.direction}", timing)))
                sent_ids.add((asset, sig.ts))
            if candidates:
                candidates.sort(key=lambda c: c[0])
                _, asset, sig, make_text, img_job, timing = candidates[0]
                if time.time() < pause["until"]:
                    print(f"{len(candidates)} signal(s) non envoyé(s) : pause après le signal précédent", flush=True)
                elif time.time() < timing.deadline:
                    keep(asyncio.create_task(send_signal(notifier, make_text, img_job,
                                                         f"{asset.replace('_otc', ' OTC')} {sig.direction}", timing)))
                    sent_ids.add((asset, sig.ts))
                    print(f"Signal envoyé : {asset} {sig.direction} · setups {', '.join(sig.setups)}", flush=True)
                    # Pause : la bougie suivante est sautée, il y a au moins 1 minute libre avant le prochain signal
                    pause["until"] = sig.ts + tf * (2 + args.pause_candles) - 5
                    if len(candidates) > 1:
                        print(f"{asset} {sig.direction} envoyé (le mieux classé de {len(candidates)})", flush=True)
            if results and (not args.hourly or args.send_setups):
                # Un seul message pour tous les résultats de la minute (moins d'envois vers Telegram)
                bg_send(notifier, "\n".join(results + [f"Bilan du jour {risk.pnl_pct:+.1f} % ({risk.wins} G / {risk.losses} P)"]
                                             + ([stop_line] if stop_line else [])))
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
