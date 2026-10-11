# Radiovær

«yr.no for radiobølger»: time-for-time prognose for HF-utbredelse per amatørbånd
(160 m–6 m) for et sted du søker opp, fordelt på tre avstander: nær (NVIS),
Europa og DX.

## Slik virker det

- **Romvær** hentes fra NOAA SWPC hvert kvarter: solfluks F10.7, observert Kp og
  Kp-prognose for tre døgn. Faller NOAA ut, brukes reserveverdier og siden sier fra.
- **Prognosen** regnes ut på serveren med en forenklet ionosfæremodell
  (`backend/radiovaer/model.py`): foF2 fra solhøyde med etterslep, solflekktall,
  årstid, geomagnetisk breddegrad og Kp time for time. MUF = foF2 × M-faktor per
  avstand, LUF fra D-lagsabsorpsjon og nordlysabsorpsjon.
- **Stedssøk** tar stedsnavn (Open-Meteo geokoding), Maidenhead-lokator (JO59jv)
  eller koordinater (59.9, 10.7).

## Kjør lokalt

```bash
cd backend
pip install -r requirements-dev.txt
pytest
uvicorn radiovaer.api:app --reload
# åpne http://localhost:8000
```

Eller med Docker:

```bash
docker build -t radiovaer .
docker run -p 8000:8000 radiovaer
```

## Publisering på egen server

Hver endring på `main` publiseres automatisk til serveren med
`.github/workflows/deploy.yml`: filene kopieres med rsync, og
`docker compose up -d --build` starter appen bak Caddy, som ordner HTTPS.

Engangsoppsett:

1. Serveren trenger Docker med compose-plugin, og port 80 og 443 åpne.
2. Lag en egen SSH-nøkkel for publisering, og legg den offentlige delen i
   `~/.ssh/authorized_keys` hos brukeren som skal publisere (brukeren må kunne
   kjøre `docker`).
3. I GitHub under Settings → Secrets and variables → Actions:
   - hemmelighet `DEPLOY_SSH_KEY`: den private nøkkelen
   - variabel `DEPLOY_HOST`: serverens adresse
   - variabel `DEPLOY_USER`: brukernavnet
   - valgfri variabel `DEPLOY_DIR` (standard `/opt/radiovaer`)
4. Pek domenet til serveren og skriv `DOMAIN=dittdomene.no` i
   `/opt/radiovaer/.env`. Uten domene svarer siden på `localhost`.
5. Kjør «deploy» fra Actions-fanen, eller flett noe inn i `main`.

Uten `DEPLOY_HOST` hoppes publiseringen over.

## API

| Endepunkt | Beskrivelse |
|---|---|
| `GET /api/indices` | SFI, solflekktall, Kp nå og Kp-serie (observert + prognose) |
| `GET /api/search?q=Bergen` | Stedsoppslag (navn, lokator eller koordinater) |
| `GET /api/forecast?lat=59.91&lon=10.75&hours=48` | Prognose per time, avstand og bånd. Valgfritt `sfi` og `kp` for «hva hvis» |

Rating per bånd: 0 stengt, 1 svakt, 2 godt, 3 meget godt. `es: true` betyr at
sporadisk E kan åpne båndet (sommer, dagtid, Europa-avstand).

## Videre

Se `docs/plan.md`: bytte til VOACAP/IRI på et forhåndsberegnet rutenett,
nåcasting mot ionosondene i Tromsø og Juliusruh, kart og varsler.
