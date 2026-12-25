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
                  "USDCAD_otc", "USDCHF_otc", "NZDUSD_otc"]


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
        return self.pnl_pct <= -self.stop_pct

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
            timing: Timing, now: float) -> str:
    arrow = "🟢 BUY / CALL ⬆️" if sig.direction == "CALL" else "🔴 SELL / PUT ⬇️"
    best = best_score(scores)
    head = (f"Réussite sur périodes jamais vues : {best.winrate:.0%}" if best else
            "⚠️ Réussite inconnue : signal NON validé par un backtest (reste sur le démo)")
    return "\n".join([arrow, timer_line(timing, now), f"Actif : {asset.replace('_otc', ' OTC')}", head,
                      f"Expiration : {tf // 60} min",
                      "Setups :", *score_lines(scores, sig),
                      f"Mise : {risk.stake_pct:g} % du capital · Bilan du jour : {risk.pnl_pct:+.1f} %"])


async def countdown(notifier: Notifier, message_id: Optional[int], make_text, timing: Timing, step: int = 2) -> None:
    """Met à jour la minuterie du message Telegram jusqu'à la limite d'entrée, puis affiche « trop tard »."""
    if message_id is None:
        return
    while True:
        now = time.time()
        await asyncio.sleep(min(step, max(0.0, timing.deadline - now)) or step)
        await asyncio.to_thread(notifier.edit_caption, message_id, make_text(time.time()))
        if time.time() >= timing.deadline:
            return


_BG_TASKS: set = set()


def keep(task: asyncio.Task) -> asyncio.Task:
    _BG_TASKS.add(task)
    task.add_done_callback(_BG_TASKS.discard)
    return task


def bg_send(notifier: Notifier, text: str) -> None:
    """Envoi Telegram en arrière-plan : un Telegram lent ne retarde jamais l'analyse des paires."""
    asyncio.get_running_loop().run_in_executor(None, notifier.send, text)


async def send_signal(notifier: Notifier, make_text, img: str, timing: "Timing") -> None:
    mid = await asyncio.to_thread(notifier.send, make_text(time.time()), img)
    await countdown(notifier, mid, make_text, timing)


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
    await feed.connect()
    tf = args.timeframe
    failures: Dict[str, int] = {}
    retry_at: Dict[str, float] = {}
    warned_history: Dict[str, int] = {}
    last_seen: Dict[str, int] = {}
    pending: List[Pending] = []
    os.makedirs("signals", exist_ok=True)
    recorder = Recorder(args.record_dir, tf)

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
    if not book.loaded:
        bg_send(notifier, f"🤖 Robot démarré (version {__version__}, compte démo).\n⚠️ Aucun backtest sur les données Pocket Option pour "
                      "l'instant : les signaux ne sont PAS filtrés par leur taux de réussite. Reste sur le démo.")
    print(f"Robot démarré · version {__version__} · profil {args.profile} (EMA {settings.ema_small}/{settings.ema_big}, "
          f"{settings.min_history} bougies) · {len(args.assets)} actifs · bougies {tf}s · statistiques {'chargées' if book.loaded else 'absentes (tous les setups)'} · "
          f"Telegram {'en échec (console)' if tg_problem else 'actif'}", flush=True)
    try:
        while True:
            now = time.time()
            # Attendre la clôture de la prochaine bougie (+2 s de marge)
            await asyncio.sleep(tf - (now % tf) + 2)
            previous_day = risk.day
            risk.roll()
            if previous_day and risk.day != previous_day:
                await asyncio.to_thread(export, f"journée du {previous_day}")
            cycle_start, ok_count, tried = time.time(), 0, 0
            for asset in args.assets:
                if time.time() < retry_at.get(asset, 0):
                    continue
                tried += 1
                try:
                    cs = await feed.candles(asset, tf, count=args.history)
                    failures[asset] = 0
                    ok_count += 1
                except SystemExit as e:
                    notifier.send(f"⛔ Robot arrêté : {e}")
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
                        bg_send(notifier, f"{label} · {asset} {p.signal.direction} · Bilan du jour {risk.pnl_pct:+.1f} % "
                                      f"({risk.wins} G / {risk.losses} P)")
                        if risk.stopped:
                            bg_send(notifier, f"⛔ Stop journalier atteint ({risk.pnl_pct:+.1f} %). Plus de signaux aujourd'hui.")
                if last_seen.get(asset) == last.ts:
                    continue
                last_seen[asset] = last.ts
                if risk.stopped:
                    continue
                ctx = build_context(closed, settings)
                enabled = None if args.all_setups else book.enabled(asset)
                sig = scan(closed, settings, enabled, ctx=ctx)
                if not sig:
                    continue
                level = ctx.nearest_level(last.close) if any(s in ("R1", "R2", "R5", "R6", "R7", "R8", "R13", "R14", "UG8", "UG9") for s in sig.setups) else None
                timing = Timing.of(sig, tf, args.entry_window)
                if time.time() >= timing.deadline:
                    print(f"{asset} : signal {sig.direction} détecté trop tard, ignoré (bougie signal de {hm(sig.ts)}, "
                          f"calculé à {hm(int(time.time()), True)}, limite {hm(timing.deadline, True)})", flush=True)
                    continue
                scores = [book.score(asset, sid) for sid in sig.setups]
                best = best_score(scores)
                img = render_signal(closed, sig.direction, asset, tf, sig.setups, level,
                                    winrate=best.winrate if best else None,
                                    trades=best.trades if best else None, timing=(timing.entry_start, timing.deadline, timing.expiry),
                                    path=os.path.join("signals", f"{asset}_{last.ts}.png"))
                def make_text(now, a=asset, sg=sig, sc=scores, tm=timing):
                    return caption(a, sg, tf, risk, sc, tm, now)

                keep(asyncio.create_task(send_signal(notifier, make_text, img, timing)))
                pending.append(Pending(asset, sig, last.close, last.ts + tf))
            if tried and ok_count == 0:
                # Aucune paire ne répond : la connexion est sans doute morte, on la refait
                retry_at.clear()
                try:
                    await feed.reconnect()
                except SystemExit as e:
                    notifier.send(f"⛔ Robot arrêté : {e}")
                    raise
            elif time.time() - cycle_start > 8:
                print(f"(lecture des paires lente : {time.time() - cycle_start:.0f} s ; les derniers signaux "
                      f"risquent d'arriver trop tard)", flush=True)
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
    ap.add_argument("--daily-stop", type=float, default=10.0, help="Stop journalier en %% du capital")
    ap.add_argument("--real", action="store_true", help="Se connecter au compte réel (par défaut : démo)")
    ap.add_argument("--profile", choices=["rapide", "complet"], default=os.environ.get("PROFIL", "rapide"),
                    help="rapide : EMA 50/80, démarre avec ~95 bougies · complet : EMA 50/200, 220 bougies")
    ap.add_argument("--record-dir", default="enregistrements", help="Dossier des bougies et résultats enregistrés")
    ap.add_argument("--no-export", action="store_true", help="Ne pas envoyer l'archive quotidienne sur Telegram")
    asyncio.run(run(ap.parse_args()))


if __name__ == "__main__":
    main()
