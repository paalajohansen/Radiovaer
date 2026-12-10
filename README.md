# Radiovær

«yr.no for radiobølger»: time-for-time prognose for HF-utbredelse per amatørbånd
(160 m–6 m) for et sted du søker opp, fordelt på tre avstander: nær (NVIS),
Europa og DX.

## Slik virker det

- **Romvær** hentes fra NOAA SWPC hvert kvarter: solfluks F10.7, observert Kp og
  Kp-prognose for tre døgn. Faller NOAA ut, brukes reserveverdier og siden sier fra.
- **Prognosen** for 80–10 m bygger på VOACAP. `backend/radiovaer/voacap.py`
  kjører [voacapl](https://github.com/jawatson/voacapl) for et rutenett over hele
  kloden (5° bredde × 10° lengde) med kretser i flere retninger per avstand, og
  lagrer median SNR per bånd og MUF time for time i `data/voacap/`. Nettleseren
  interpolerer til stedet og flytter MUF-siden etter Kp og målt foF2.
- **Den enkle modellen** (`backend/radiovaer/model.py`): foF2 fra solhøyde med
  etterslep, solflekktall, årstid, geomagnetisk breddegrad og Kp. Den brukes for
  justeringene, for 160 m og 6 m, og som reserve hvis VOACAP-tabellene mangler.
- **Solutbrudd og protonhendelser**: røntgen- og protonfluks fra GOES (NOAA SWPC)
  gir ekstra D-lagsdempning på dagsiden og over polkalotten (`backend/radiovaer/events.py`
  og `dlayer_k` i modellen). Kp for inneværende time er estimert fra minuttdata.
- **Ionosonder**: målt foF2 og MUF(3000) (GIRO/INGV via prop.kc2g.com) der signalet
  reflekteres, midt på hvert hopp for hver avstand (`nowcast_paths`), justerer
  prognosen nå: foF2 på kort hold, MUF(3000) for DX og snittet for Europa. De neste
  timene går justeringen over mot en døgnprofil: hvor mye modellen har bommet til samme
  UTC-halvtime de siste fem døgnene (`correction_at`, historikken i
  `ionosondes.py`). Serveren (`api/v1/lib/ionosonde.php`) henter ferske målinger hvert
  5. minutt. Tilbakeprøving 10.11.–8.12.2026 (6 europeiske ionosonder, hver spådd fra
  de andre): feilen i foF2 falt fra 36 % (ren modell) til 24 % nå og 26–28 % 3–24 timer
  fram (før: 32–36 %).
- **Sporadisk E nå** (`backend/radiovaer/es.py`): WSPR-spotter på 12–6 m mellom
  700 og 2300 km siste time (wspr.live), samlet etter midtpunkt. Der et midtpunkt
  ligger nær et refleksjonspunkt for Europa-avstanden, åpner modellen båndet i et
  par timer (`es_observed`).
- **Sjekk mot WSPR** (`backend/radiovaer/validate.py`): hver time hentes forrige
  times WSPR-spotter fra [wspr.live](https://wspr.live/), gruppert etter senderens
  lokator, bånd og avstand. Målt SNR omregnes til dB-Hz ved 100 W og sammenlignes
  med modellens rating. Historikken for siste 7 døgn ligger i `data/validation.json`
  (hentes fra siden selv, adresse i repo-variabelen `SITE_URL`) og vises under
  «Treffsikkerhet».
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
hver gang `main` endres. VOACAP-tabellene regnes ut i samme jobb når måned eller
solflekktall (rundet til nærmeste 5) endres, og hentes ellers fra GitHubs cache.
voacapl bygges fra kildekode med `scripts/build-voacapl.sh`. Serveren trenger bare å kunne servere filer og ta imot
opplasting med FTP eller SSH, men kan også overta timesjobben (se under).

Engangsoppsett i GitHub under Settings → Secrets and variables → Actions. Alle
verdiene kan legges inn som secrets, eller som variabler for det som ikke er hemmelig:

| Navn | Type | Innhold |
|---|---|---|
| `DEPLOY_HOST` | secret eller variabel | serverens adresse, f.eks. `ftp.lb7pj.no` |
| `DEPLOY_USER` | secret eller variabel | brukernavn for FTP/SSH |
| `DEPLOY_DIR` | secret eller variabel | undermappen siden skal ligge i, f.eks. `/www/radiovaer`. Må slutte på `radiovaer`, fordi opplastingen sletter filer i mappen som ikke finnes i repoet |
| `DEPLOY_PASSWORD` | hemmelighet | FTP-passordet (ved FTP) |
| `DEPLOY_METHOD` | variabel, valgfri | `ftp` (standard) eller `ssh` |
| `DEPLOY_SSH_KEY` | hemmelighet | privat SSH-nøkkel (bare ved `ssh`) |
| `DEPLOY_PORT` | variabel, valgfri | hvis serveren ikke bruker port 21 (FTP) eller 22 (SSH) |
| `DEPLOY_FTP_VERIFY_CERT` | variabel, valgfri | sett til `no` hvis FTPS-sertifikatet ikke godtas |

FTP bruker kryptert forbindelse (FTPS) når serveren støtter det. Kjør
«deploy» fra Actions-fanen, eller flett noe inn i `main`.

### Timesjobben på serveren

Dataene kan hentes av serveren selv i stedet for av GitHub hver time
(`backend/radiovaer/serverjobb.py`, startet av `server/timesjobb.sh`). Den gjør det
samme som datastegene i `deploy.yml`: henter romvær, ionosonder og spotter, sjekker
forrige time mot WSPR og bygger lese-API-et med flere prosesser, rett inn i nettmappen.
VOACAP-tabellene regner timesjobben også ut selv, når måned, solflekktall eller
`voacap.py` ikke stemmer med `data/voacap/meta.json` (om lag ett minutt). Serveren har ikke
Fortran, så publiseringen bygger voacapl som et statisk lenket program med ferdig
itshfbc-mappe (`scripts/package-voacapl.sh`) og legger det i `_jobb/voacap/`. Mangler
pakken, ber timesjobben GitHub om tabellene i stedet (`voacap.yml`, med nøkkelen i
`~/.radiovaer-token`, fine-grained, Actions: read and write).

Publiseringen legger koden i `<nettmappe>/_jobb/` (stengt med `.htaccess`). Oppsett én gang
i skallet på serveren (Python 3.8 eller nyere):

```bash
python3 -m pip install --user httpx
sh ~/www/radiovaer/_jobb/timesjobb.sh          # prøvekjøring, tar et par minutter
crontab -e                                      # legg inn linjen under, og fjern den gamle
                                                # som startet deploy.yml hver time
7 * * * * sh $HOME/www/radiovaer/_jobb/timesjobb.sh >> $HOME/radiovaer-timesjobb.log 2>&1
```

Sett så repo-variabelen `DATA_ON_SERVER` til `true`. Da legger `deploy.yml` bare ut koden
når `main` endres, og rører ikke `data/` eller lese-API-filene. Fjernes variabelen, gjør
GitHub alt som før.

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

Se `docs/plan.md`: kart, valg av målområde og varsler.
