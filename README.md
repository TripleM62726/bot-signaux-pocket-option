# Robot de signaux Pocket Option

Robot de **signaux** (il ne place aucun ordre) basé uniquement sur les setups de
`Ultimate_Guide.pdf`, `Roodensly 3.pdf` (même contenu que `Opsyon_Bine_30.pdf`) et `QUOTEX.pdf`. Il lit les bougies de Pocket Option en lecture seule,
détecte les setups, et envoie sur Telegram une **image BUY/SELL** avec le **taux de réussite
historique du setup sur ce marché**.

## 0. Le plus simple : double-clic

1. Installe Python 3.10 ou plus (https://www.python.org/downloads/, coche « Add python.exe to PATH »).
2. Double-clique sur **`Lancer-le-robot.bat`** (Windows) ou **`Lancer-le-robot.command`** (Mac).
3. La première fois, le fichier `.env` s'ouvre : remplis `PO_SSID`, `PO_UID`, `TELEGRAM_BOT_TOKEN`,
   `TELEGRAM_CHAT_ID`, enregistre, puis relance le lanceur.
4. Le lanceur teste la connexion (sans afficher ton SSID) puis démarre le robot. Ferme la fenêtre pour l'arrêter.

Le bot lit le fichier `.env` tout seul : pas besoin de le charger à la main.

## 1. Installation manuelle (Python 3.10 ou plus)

```bash
python -m venv .venv
# Windows : .venv\Scripts\activate    ·    Mac/Linux : source .venv/bin/activate
pip install -r requirements.txt
```

## 2. Secrets (jamais dans le code, jamais dans un message)

Copie `.env.example` en `.env` et remplis-le. Le robot le lit tout seul au démarrage.

`PO_SSID` : sur Pocket Option ouvre les outils développeur (F12) → Réseau → WS → copie le message
complet qui commence par `42["auth",`. Il expire quand tu te déconnectes ; recopie-le alors.

Sans `TELEGRAM_BOT_TOKEN`, les signaux s'affichent dans la console et les images sont dans `signals/`.

## 3. Télécharger l'historique

```bash
python -m pobot.fetch_history --timeframe 60 --candles 20000
```

Crée `data/ACTIF_60s.csv` pour 10 paires (5 OTC + 5 réelles). Choisis d'autres actifs avec
`--assets EURUSD_otc AUDCAD_otc ...` (noms Pocket Option, suffixe `_otc` pour l'OTC).

## 4. Backtest sur des périodes jamais vues

```bash
python -m pobot.backtest data/*.csv --payout 0.85                          # walk-forward en 5 tranches
python -m pobot.backtest data/*.csv --payout 0.85 --split-date 2026-06-01  # choix avant, test après
```

**Walk-forward** : l'historique est coupé en 5 tranches dans l'ordre du temps. Pour chaque tranche, les
setups sont choisis **uniquement avec les données d'avant**, puis joués sur la tranche. On n'utilise
jamais une période pour choisir ET pour mesurer.

Colonnes, pour chaque actif puis tous marchés réunis :
- **Réussite** : sur tout l'historique (optimiste, sert seulement d'indication).
- **Test brut** : tous les trades des périodes de test.
- **Jamais vu** : trades pris seulement quand le setup avait été choisi avant la période. C'est le
  chiffre honnête, et c'est lui qui est affiché dans les signaux.

Un setup est **GARDÉ** sur un marché s'il est choisi sur tout l'historique (au moins 200 trades,
réussite minimale probable au-dessus de l'équilibre, 54,1 % à 85 % de payout) **et** rentable sur au
moins 50 trades jamais vus. Le résultat va dans `setup_stats.json`, que le robot live utilise.

Mets `--payout` au payout réel que tu vois sur Pocket Option pour ces actifs.

## 5. Lancer les signaux en direct

```bash
python -m pobot.live --timeframe 60
```

- À chaque clôture de bougie, chaque actif est scanné.
- **Minuterie** : chaque signal indique la bougie sur laquelle entrer (celle qui vient de s'ouvrir), l'heure
  limite d'entrée et l'heure de fin du trade, à l'heure de ton ordinateur. Sur Telegram, la légende se met à
  jour (« encore 7 s ») puis passe à « TROP TARD » après la limite. La limite est de
  10 s après l'ouverture de la bougie (`--entry-window 10`). Un signal calculé après la limite n'est pas envoyé.
- Seuls les setups **gardés pour cet actif** déclenchent un signal (`--all-setups` pour tout voir, en démo).
- Le message indique la réussite **sur périodes jamais vues** de chaque setup détecté, sur ce marché
  si assez de trades, sinon sur tous les marchés.
- Après la bougie d'expiration, le robot annonce Gagné/Perdu et tient un bilan du jour virtuel
  (mise `--stake 1` % du capital). À **−10 %** (`--daily-stop`), il s'arrête pour la journée.
- Si deux setups donnent des directions opposées, aucun signal.
- Filtres des documents appliqués : pas de marché plat, pas de bougie énorme (marché qui fluctue trop),
  pas de doji dans le pattern, pas de marteau en bougie signal quand Roodensly le demande, et le marché
  exigé par chaque setup (range, zone de support ou résistance, tendance « grande et petite dans le même
  sens »). Ce marché est noté dans `market`, à la fin de `pobot/patterns.py`.
- Une simple suite de couleurs (SEQ_BULL/SEQ_BEAR) s'efface devant un setup plus précis de sens opposé.
- Les news ne sont pas filtrées automatiquement : évite de trader autour des annonces.

## Boutons Telegram

En bas de la discussion (et dans le bouton Menu) : **Start** et **Stop** pour recevoir ou couper les signaux,
**Bilan** pour les résultats des signaux reçus depuis le démarrage du robot, **État** pour les paires, leur gain
et les setups du moment, **Aide** pour lire un signal. Actifs avec `--hourly --send-setups`.
Les textes et les boutons sont dans `pobot/ui.py`, l'image dans `pobot/image.py`.

## Pré-alerte

20 s avant la clôture de chaque bougie, le robot analyse la bougie en cours comme si elle était finie. S'il
voit un signal probable, il envoie « ⏳ PRÉPARE-TOI » sur Telegram (ce n'est pas un signal d'entrée). À la
clôture, le vrai signal « ENTRE MAINTENANT » part dans un nouveau message (donc avec notification) et la
pré-alerte est effacée. Sinon elle devient « ✖️ ANNULÉ » (signal disparu à la clôture) ou « ➖ LAISSE PASSER »
(un signal mieux classé est parti à la même minute). Réglage : `--prealert 20` (0 pour désactiver).
Les pré-alertes et leur confirmation sont notées dans `enregistrements/journal_prealertes.csv` ; le
journal des signaux et le backtest ne comptent que les signaux confirmés. La limite d'entrée reste 10 s.

## Profils de réglages

- **rapide** (par défaut) : petite tendance EMA 50, grande tendance EMA 80, 90 bougies suffisent. Le robot
  démarre avec la centaine de bougies que Pocket Option envoie tout de suite.
- **complet** : EMA 50 / EMA 200, 220 bougies (environ 2 h d'accumulation au départ si l'historique long
  n'est pas disponible). Grande tendance plus stable.

Choix : `PROFIL=complet` dans `.env`, ou `--profile complet`. Le backtest accepte la même option.

## Enregistrements pour le backtest

Pendant qu'il tourne, le robot enregistre dans `enregistrements/` :
- `ACTIF_60s.csv` : toutes les bougies clôturées de chaque actif (format lu par `pobot.backtest`) ;
- `journal_signaux.csv` : chaque signal avec son prix d'entrée, de sortie et son résultat.

Chaque jour à minuit (UTC), il envoie une archive `.zip` de ce dossier sur Telegram (`--no-export` pour
désactiver). Envoie ce fichier dans le projet pour faire le backtest sur les vraies données Pocket Option.

## Setups codés

`pobot/patterns.py` contient un détecteur par setup, avec sa description. UG = Ultimate Guide,
R = Roodensly, Q = QUOTEX, SR = rebond sur support ou résistance déjà testé, EMA_BUY/EMA_SELL =
croisement EMA 3 / EMA 10 filtré par le stochastique (14, 3, 3 ; seuils 80/20), SEQ_BULL/SEQ_BEAR = séquences de couleurs. Non codés : QUOTEX 11 (bougies de 30 s) et QUOTEX 24 (marché réel). QUOTEX 14,
20 et 21 sont déjà couverts par UG1, R20 et R19 ; Q15 couvre aussi QUOTEX 13. Les interprétations des
passages ambigus sont notées dans le code. Aucun setup QUOTEX n'est encore validé par un backtest, et
certains contredisent les autres : dans ce cas, le robot n'envoie rien.

`setup_stats.json` (taux affichés dans les signaux) se recalcule avec `python -m pobot.stats_documents`, lancé par
le workflow « Taux par setup » à la main, ou quand ce script change sur une branche : à relancer après toute modification des détecteurs.

## Tests

```bash
python -m pytest -q
```

## Avertissements

- Accès Pocket Option **non officiel** (client WebSocket maison, `pobot/poclient.py`) : peut casser à tout
  moment et peut aller contre les conditions de Pocket Option. Le robot ne passe jamais d'ordre.
- Les taux affichés sont **historiques** : ils ne garantissent rien pour le trade suivant.
- Commence sur le compte démo, comme le recommandent les deux documents.
