# Rapporter fra ringqso.no (internt skrive-API)

Internt dokument. Endepunktet står ikke på `api.html` før vi bestemmer det.

ringqso.no sender hver rapport til Radiovær straks den er skrevet inn. Rapportene lagres i
MariaDB og brukes i prognosen som en korreksjon i øyeblikket: hva deltakerne faktisk hørte akkurat nå.
De kan ikke heve forventningene framover, fordi forholdene om kvelden kan gå fra 59+20 til uleselig
på 5–10 minutter.

## Endepunkt

```
POST https://johansenutvikling.no/radiovaer/api/v1/report.php
X-Radiovaer-Token: <nøkkel>
Content-Type: application/json
```

`Authorization: Bearer <nøkkel>` virker også, men noen Apache/CGI-oppsett fjerner den headeren,
så bruk `X-Radiovaer-Token`. Nøkkelen er GitHub-secret `RADIOVAER_REPORT_TOKEN` (minst 16 tegn).
Publiseringen skriver den til `api/v1/lib/report_token.php` (stengt med `.htaccess`, som `db.php`).
Den samme nøkkelen legges inn i ringqso sitt oppsett på serveren. Flere nøkler kan skilles med komma,
så en ny kan legges inn før den gamle tas ut. Uten secret svarer endepunktet 503.

Går ikke headerne gjennom, kan nøkkelen også sendes som feltet `"token"` i kroppen.

**Feilsøking:** `GET report.php?status` (åpen, viser ingen nøkler, lokatorer eller kallesignaler) viser
om nøkkel og database er på plass, de siste 20 kallene med svarkode, feilmelding og hvor nøkkelen kom fra
(`header`, `bearer`, `body` eller `none`), og de siste 15 rapportene med `used_now` (om de teller i
prognosen akkurat nå). `rejected` viser de siste 20 avviste kallene (400) med feilmeldingen og det som ble sendt
(`sent`), der lokatorer og kallesignaler er maskert til formen (`JO59jw` → `AA99aa`, `LA1ABC` → `AA9AAA`). Innholdet
lagres bare for avviste kall (i `rqso_attempts.body`, 30 døgn), og nøkkelen aldri.

Kroppen er én rapport som JSON-objekt, en liste, eller `{"reports": [...]}` (høyst 50). Skjema
(`application/x-www-form-urlencoded`) med de samme feltene går også.

### Felt

| Felt | Påkrevd | Betydning |
|---|---|---|
| `loc` | ja | Din (den som skrev rapporten) Maidenhead-lokator, 4, 6 eller 8 tegn |
| `to_loc` | ja | Motstasjonens lokator |
| `report` | ja* | S-rapporten du leste av på motstasjonen: `S9+20`, `S7`, `9+20`, eller RS(T) som `59+20`, `57`, `579`, `5/9`. `0`, `nil` eller `uleselig` = ikke hørt / uleselig |
| `heard` | nei | `false` = ikke hørt (da trengs ikke `report`) |
| `noise` | nei, men viktig | Ditt støygulv på S-meteret: `S5`, `S9+10`. Mangler det på en hørt rapport, regnes det som `S4` (`noise_assumed` i svaret) |
| `band` eller `mhz`/`khz` | ja | `80m` (eller `80`), eller frekvens innenfor et amatørbånd 160–6 m |
| `mode` | nei | `ssb` (standard; også `lsb`, `usb`, `am`, `fm`), `cw` eller `ft8` (også `ft4`). Ukjent modus regnes som SSB |
| `bw` | nei | Båndbredden S-meteret måler i, Hz (standard ssb 2400, cw 500, ft8 2500) |
| `time` | nei | Når rapporten ble notert: unix-sekunder (eller millisekunder), ISO 8601 med sone, eller dato og klokkeslett uten sone (`2026-12-10 16:05:00`), som da er norsk tid. Standard: nå. Høyst 7 døgn gammel og høyst 5 minutter fram |
| `antenna` / `gain` | nei | Din antenne: type (`dipole`, `endfed`, `vertical`, `yagi3`, … som `antenna=` i forecast.php) eller dBi. Ukjent type lagres som tekst og regnes som 2 dBi |
| `power` | nei | Din effekt i watt (lagres, brukes ikke i omregningen, siden du var mottaker) |
| `to_antenna` / `to_gain`, `to_power` | nei | Motstasjonens antenne og effekt (standard 2 dBi, 100 W) |
| `call`, `to_call` | nei | Kallesignaler (lagres for statistikk) |
| `id` | nei | ringqso sin id for rapporten. Samme id igjen erstatter rapporten (retting). Uten id lages en nøkkel av minuttet, lokatorene, båndet, rapporten og kallesignalene |

\* `report` kan sløyfes når `heard` er `false`. R1–R2 i RS(T) regnes som uleselig.

### Eksempel

```bash
curl -X POST https://johansenutvikling.no/radiovaer/api/v1/report.php \
  -H "X-Radiovaer-Token: $TOKEN" -H "Content-Type: application/json" \
  -d '{"id":"8812","loc":"JO59jw","noise":"S5","to_loc":"JP31ab","report":"59+20","band":"80m",
       "mode":"ssb","antenna":"dipole","to_antenna":"endfed","to_power":100,"time":"2026-12-09T19:05:00Z"}'
```

Svar `201`:

```json
{"ok": true, "stored": 1, "reports": [{"id": "rq:8812", "time": "2026-12-09T19:05:00Z", "band": "80m",
  "km": 288.5, "path": "nvis", "heard": true, "signal_dbm": -53.0, "noise_dbm": -97.0, "snr_db": 44.0,
  "snr_ref": 64.0, "bound": false, "live_until": "2026-12-09T19:35:00Z"}]}
```

Feil gir `400` med `error` (og `errors` med `index` for lister; da lagres ingenting), `401` for feil
nøkkel, `405` for annet enn POST og `503` når nøkkel eller database mangler.

Fra PHP på ringqso (straks rapporten er lagret der; kort timeout så ringqso aldri venter på oss):

```php
$ch = curl_init('https://johansenutvikling.no/radiovaer/api/v1/report.php');
curl_setopt_array($ch, [CURLOPT_POST => true, CURLOPT_RETURNTRANSFER => true, CURLOPT_TIMEOUT => 3,
    CURLOPT_HTTPHEADER => ['Content-Type: application/json', 'X-Radiovaer-Token: ' . RADIOVAER_TOKEN],
    CURLOPT_POSTFIELDS => json_encode($rapport)]);
curl_exec($ch);
```

## Omregning

S-meter etter IARU: S9 = −73 dBm, 6 dB per S-enhet (som `smeter=` i forecast.php).

1. Med støygulv trekkes støyen fra avlesningen (S-meteret viser signal + støy). Leses signalet mindre
   enn 1 dB over støygulvet, regnes SNR som 0 dB. `snr_db` = signal − støy i båndbredden.
2. Til modellen regnes signalet om til standardstasjonen (100 W og 2 dBi i begge ender, støy som i
   boligstrøk med atmosfærisk og galaktisk støy, ITU-R P.372, på stedet og tidspunktet):
   `snr_ref [dB-Hz] = signal [dBm] + 174 − Fa_ref − (rx-gevinst − 2) − (10·log10(tx-effekt/100) + tx-gevinst − 2)`.
   Det er samme skala som spottene (WSPR, PSKReporter, RBN) i `wspr_nowcast`, så ratingen blir regnet for
   stasjonen til den som spør (modus, effekt, antenne, støy).
   Med støygulv brukes målt SNR, flyttet fra støyen hos den som lyttet til støyen i boligstrøk:
   `snr_ref = snr_db + 10·log10(bw) + Fa_eff − Fa_ref − tx-tillegg`, der `Fa_eff` er støygulvet som
   støyfaktor, men aldri under den naturlige støyen (atmosfærisk + galaktisk, `fa_nat`). S-metre viser ofte
   for lite; S4 på 80 m om kvelden er under den naturlige støyen, og da er det S-meteret som viser lavt.
   Mangler støygulvet på en hørt rapport, går vi ut fra S4 (`RQSO_DEFAULT_NOISE`) og regner som over.
   Før (til 2026-12-27) ble S-meterets signal målt mot hele støyen i boligstrøk, og 59 på 160/80 m om
   kvelden ble «stengt». Lagrede rapporter uten støygulv ble regnet om én gang (`rqso_rederive_no_noise`).
3. Ikke hørt / uleselig gir en **øvre grense** (`bound`): signalet var under det modusen trenger for
   «svakt» (`MODE_LEVELS`) over støygulvet ditt (eller over støyen i boligstrøk når støygulvet mangler).
   En øvre grense kan bare senke prognosen. Et høyt støygulv gir derfor en svak grense: den som har S9
   støy og ikke hører noe, sier lite om båndet.

Avstand under 50 km brukes ikke (bakkebølge). Avstandsklassen er nvis under 450 km, eu under 2750 km, ellers dx.

## Bruk i prognosen

`lib/ringqso.php`, kalt fra `forecast_run` (forecast.php, angle.php og nettsiden, som henter forecast.php):

- Rapporter fra de siste 30 minuttene der én ende er innen 500 km fra stedet, vektet
  `exp(−alder / 10 min) / (1 + (avstand / 250 km)²)`. Mot et valgt mål (`to=`): rapporter med én ende
  nær stedet og den andre nær målet (samme radius som spotparene).
- Per avstand og bånd: vektet snitt av `snr_ref` (øvre grenser teller 6 dB under grensen). Flytter
  ratingen bare når samlet vekt er minst 0,25.
- **Heve**: bare steget som gjelder nå. **Senke**: også stegene etter, med vekten
  `exp(−(steg − nå) / 10 min)`, så i praksis bare neste halvtime når rapporten er helt fersk.
  Flyttet er `round(Δ · vekt)` ratingtrinn, så en rapport som er 10 minutter gammel og ett trinn unna,
  flytter ingenting.
- Båndet får `"rqso"` (flyttet i trinn) og svaret får `reports` med `time` (nyeste rapport) og
  `obs[sti][bånd]` = `n`, `w`, `snr`, `bound`, `obs` (ratingen rapportene viser), `time`. Ingen
  lokatorer eller kallesignaler i svaret.
- Nettsiden (prognosetabellen) merker ruter som er flyttet med **Q↑** / **Q↓**, med tidspunktet for
  siste rapport i verktøytipset. Merket står i stedet for Es og spot-pilene i den ruta.

## Database

Tabell `rqso_reports` (samme database som kalibreringen, eget prefiks; lages automatisk ved første
rapport). Én rad per rapport med rå felt og det utregnede (`sig_dbm`, `noise_dbm`, `snr_db`, `snr_ref`,
`bound`, `fa_ref`, `km`, `path`), indeks på `ts`. Rapportene slettes ikke; de kan senere brukes til å
måle modellen mot (som `calib_obs`), men gjør det ikke ennå.

## Flere avlesninger per QSO og mottatte rapporter

- **Flere avlesninger** (pil opp/ned i ringqso): send hver ny avlesning som en egen rapport med egen `id`
  (for eksempel `<qso-id>-s-<nr>`) og `time` = når den ble lest av. Ikke gjenbruk id-en, da overskrives den
  forrige. I øyeblikket brukes bare den nyeste avlesningen per forbindelse (bånd + lytter + hørt stasjon;
  kallesignal når det er med, ellers lokator), og i kalibreringen blir avlesningene i samme time slått sammen
  til én (medianen av de hørte). Flere avlesninger teller altså ikke som flere stasjoner.
- **Mottatte rapporter** (rapporten motstasjonen ga deg): da er det motstasjonen som lyttet, så feltene byttes:
  `loc`/`call` = motstasjonen, `to_loc`/`to_call` = deg, `report` = rapporten du fikk, `noise` = motstasjonens
  støygulv hvis det er kjent (ellers utelates det), `antenna`/`gain` = motstasjonens antenne og
  `to_antenna`/`to_power` = dine.
- **Eksport av ringen**: den beste rapporten skal ikke sendes på nytt. Den er allerede sendt som en avlesning,
  og «beste» er ikke en måling fra ett tidspunkt.
