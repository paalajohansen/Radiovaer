# Radiovær – arkitektur og MVP-plan

Mål: «yr.no for radiobølger». Søk opp et sted og få time-for-time forventet HF-utbredelse per amatørbånd, for ulike avstander (nær/NVIS, Europa, DX).

## 1. Datakilder

| Kilde | Hva | Format / tilgang | Bruk |
|---|---|---|---|
| NOAA SWPC – `services.swpc.noaa.gov` | Solfluks F10.7 (`/json/f107_cm_flux.json`), planetær Kp (`/products/noaa-planetary-k-index.json`), Kp-prognose 3 døgn (`/products/noaa-planetary-k-index-forecast.json`), 27-dagers utsikter (`/text/27-day-outlook.txt`), solsyklusprognose (`/json/solar-cycle/predicted-solar-cycle.json`) | Åpen JSON/tekst, ingen nøkkel | Hoveddriver for prognosen: SFI/SSN og Kp time for time framover |
| GIRO / DIDBase (lgdc.uml.edu) | Målt foF2, hmF2, MUF(3000) fra ionosonder (bl.a. Tromsø, Juliusruh, Chilton, Pruhonice) | Åpent, men eget format; må hentes og caches | «Nåcasting»: justere modellen mot faktisk målt ionosfære |
| prop.kc2g.com (KC2G, Andrew Rodland) | Ferdig assimilerte globale kart for foF2/MUF(3000) basert på GIRO + IRI | JSON/GeoJSON, open source-prosjekt. Lisens og bruksvilkår må avklares før vi bruker API-et i produksjon | Snarvei til gode nåverdier i stedet for å bygge egen assimilering |
| IRI-2020 (International Reference Ionosphere) | Klimatologisk ionosfæremodell | Fortran, fri bruk | Erstatte forenklet foF2-modell i prototypen |
| VOACAP (voacapl, Linux-port) | Klassisk punkt-til-punkt HF-prognose (MUF, LUF, pålitelighet per bånd og time) | Fri programvare, kjøres på server | Beste kandidat for «Europa»/«DX»-fanene med ekte stier |
| ITU-R P.533 (ITURHFProp) | ITUs offisielle HF-metode | Open source fra ITU | Alternativ/validering for VOACAP |
| Geokoding: Kartverket stedsnavn-API, Open-Meteo geocoding | Stedsnavn → koordinater | Åpne API-er | Søkefeltet (+ Maidenhead-lokator, som prototypen allerede tolker) |
| Senere: PSKReporter, WSPRnet, Reverse Beacon Network | Faktisk observert trafikk | Åpne/halvåpne API-er | «Observert nå» ved siden av prognosen, og til å kalibrere modellen |

## 2. Arkitektur

```
[Cron hvert 15. min] → henter SWPC + GIRO/KC2G → lagrer indekser i database
[Prognosejobb hver time] → for et rutenett (f.eks. 2°×2° globalt, tettere over Norden)
     kjører VOACAP/IRI for 48 t × 11 bånd × 3 avstandsklasser → ferdige ratinger
[API] GET /prognose?lat=..&lon=.. → interpolerer fra nærmeste rutepunkt (rask, cachebar)
[Nettside] yr-aktig visning: timetabell per bånd, MUF/LUF-graf, «beste bånd nå»
```

- Forhåndsberegnet rutenett gjør oppslag lynraske og lar oss cache i CDN, slik yr gjør.
- Teknologi-forslag: Python (FastAPI) for henting og beregning, Postgres eller bare filer på objektlager for rutenettet, statisk frontend (Svelte/React) på Vercel/Netlify/Cloudflare.
- VOACAP kjøres i en container på serveren; ett rutenett med 48 t er noen tusen kjøringer i timen, som er overkommelig.

## 3. MVP (fase 1) – det prototypen viser

1. Søk: by, Maidenhead-lokator eller koordinater.
2. Romvær-stripe: SFI, Kp, beregnet solflekktall (i prototypen satt manuelt; i MVP hentet fra SWPC).
3. Tre faner: Nær (NVIS 0–400 km), Europa (500–2500 km), DX (3000+ km).
4. Timetabell for 48 timer: hvert bånd får stengt / svakt / godt / meget godt, som yr sine værsymboler.
5. «Meteogram»: MUF og LUF over tid, med båndene tegnet inn og natt skyggelagt.
6. Kort oppsummering: «beste bånd akkurat nå».

## 4. Videre faser

- Fase 2: Bytt ut den forenklede modellen med VOACAP/IRI på server, bruk Kp-prognosen time for time, nåcasting mot ionosondene i Tromsø og Juliusruh.
- Fase 3: Mål-retning («fra Bergen til Nord-Amerika»), kart med MUF-farger, sporadisk-E-varsling fra sanntidsdata, nordlys-/absorpsjonsvarsel for Nord-Norge.
- Fase 4: Brukerkontoer, varsler («si fra når 10 m åpner mot Japan»), sammenligning mot PSKReporter/WSPR for å vise hvor treffsikker prognosen var.

## 5. Kjente forenklinger i prototypen

- foF2 beregnes med en enkel formel (solhøyde med etterslep, solflekktall, årstid, geomagnetisk bredde, Kp), ikke IRI.
- MUF for hver avstandsklasse = foF2 × fast M-faktor (1,05 / 2,7 / 3,2), og ionosfæren antas lik den over stedet selv (ikke midtpunktet på stien).
- LUF er en grov D-lagsabsorpsjon etter solhøyde, med tillegg for nordlysabsorpsjon ved høy Kp og høy breddegrad.
- Sporadisk E er bare et sesong-/tidsflagg.
- Kp og SFI er konstante over hele 48-timersperioden.
- Nettleseren i prototypen kan ikke hente data fra NOAA direkte (sikkerhetsbegrensning i publiseringen), derfor er indeksene justerbare eksempelverdier.
