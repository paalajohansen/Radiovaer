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
# åpne http://localhost:8000 (serverer også frontend og data/indices.json)
```

Eller med Docker:

```bash
docker build -t radiovaer .
docker run -p 8000:8000 radiovaer
```

## Publisering

Nettsiden er statisk: `frontend/` inneholder siden, og prognosen regnes ut i
nettleseren med `frontend/model.js` (samme modell som `backend/radiovaer/model.py`,
testene sjekker at de gir samme svar). Romværet ligger i `data/indices.json`,
som `.github/workflows/deploy.yml` henter fra NOAA og publiserer hver time og
hver gang `main` endres. Serveren trenger bare å kunne servere filer og ta imot
rsync over SSH, så Docker eller Python er ikke nødvendig der.

Engangsoppsett:

1. Lag en egen SSH-nøkkel for publisering og legg den offentlige delen i
   `~/.ssh/authorized_keys` på serveren.
2. I GitHub under Settings → Secrets and variables → Actions:
   - hemmelighet `DEPLOY_SSH_KEY`: den private nøkkelen
   - variabel `DEPLOY_HOST`: serverens adresse
   - variabel `DEPLOY_USER`: brukernavnet
   - variabel `DEPLOY_DIR`: undermappen siden skal ligge i, for eksempel
     `/home/bruker/public_html/radiovaer`. Den må slutte på `radiovaer`, fordi
     publiseringen sletter filer i mappen som ikke finnes i repoet.
   - valgfri variabel `DEPLOY_PORT` hvis SSH ikke går på port 22
3. Kjør «deploy» fra Actions-fanen, eller flett noe inn i `main`.

FastAPI-backenden i `backend/` brukes til utvikling lokalt og kan senere
kjøre tyngre modeller (VOACAP) på en server som støtter det.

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
