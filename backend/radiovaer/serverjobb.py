"""Timesjobben på serveren: henter dataene, sjekker prognosen mot WSPR og bygger lese-API-et,
rett inn i nettmappen. Erstatter timeskjøringen på GitHub (se server/timesjobb.sh for cron):

    python3 -m radiovaer.serverjobb ~/www/radiovaer

Gjør det samme som publiseringen på GitHub gjorde hver time, i samme rekkefølge:

1. `static_build` henter romvær, ionosonder, WSPR, RBN/DX-cluster, OVATION, TEC og riometeret til en
   arbeidsmappe (forrige ionosondehistorikk og stasjonsnivåene leses fra nettmappen).
2. `validate` sjekker forrige times prognose mot WSPR og legger timen til historikken.
3. Filene byttes inn i nettmappens data/ én og én (midlertidig fil + rename, så siden aldri
   leser en halvskrevet fil). En fil som ikke ble hentet denne timen, fjernes, slik
   opplastingen fra GitHub gjorde, så siden aldri justerer etter gamle spotter. Unntaket er
   validation.json, som beholdes.
4. VOACAP-tabellene (data/voacap/) regnes ut på nytt når måneden, solflekktallet (rundet
   til 5) eller VOACAP-koden ikke lenger stemmer med data/voacap/meta.json. voacapl er Fortran,
   og serveren har ingen Fortran-kompilator, så publiseringen bygger den på GitHub som et
   statisk program og legger det i _jobb/voacap/ (voacapl + itshfbc/). Det tar om lag ett
   minutt, og tabellene byttes inn som én mappe. Mangler programmet, bes GitHub om å regne
   dem ut i stedet (workflow voacap.yml), høyst hver sjette time.
5. `api_build` skriver lese-API-et (api/v1) med flere prosesser.
6. Rimelighetssjekken (api/v1/lib/sanity.php, med PHP) regner prognosen mot mange mål fra noen
   faste steder og leter etter tall som ikke henger sammen, som høy sjanse for QSO langt over MUF
   eller store sprang mellom nabomål. Funnene havner i data/sanity.json og på driftssiden.

Underveis skrives data/status.json: når jobben startet og ble ferdig, hvert steg med tid,
resultat og eventuell feilmelding, hvilke kilder som ble hentet, sist hvert steg gikk bra, og de
siste 48 kjøringene. api/v1/health.php leser den (sammen med kalibreringen og VOACAP-tabellene)
og viser helsa på treffsikkerhetssiden. Stopper jobben midt i, står den som "running".

Svarer ikke NOAA, beholdes alle forrige datafiler og lese-API-et, som før.
Miljøvariabler: RADIOVAER_WORK (arbeidsmappe, standard ~/.cache/radiovaer-timesjobb),
RADIOVAER_JOBS (prosesser til lese-API-et), RADIOVAER_GH_TOKEN_FILE (standard ~/.radiovaer-token),
RADIOVAER_GH_REPO (standard paalajohansen/Radiovaer), SITE_URL (adressen i index.json),
RADIOVAER_PHP (PHP-programmet til rimelighetssjekken, standard php).
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import shutil
import sys
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

# Filene timesjobben lager i data/. validation.json beholdes hvis WSPR-sjekken feiler.
DATA_FILES = ["indices.json", "ionosondes.json", "ionosonde_history.json", "wspr.json", "spots.json",
              "ovation.json", "tec.json", "validation.json", "riometer.json", "riometer_history.json"]
# riometer_history.json er medianene bak stille dag-kurven; static_build skriver den forrige videre
# hvis IRF ikke svarte, men den skal aldri forsvinne.
KEEP_IF_MISSING = {"validation.json", "riometer_history.json"}
# Mappene som skrives av andre (serverens kalibrering og VOACAP fra GitHub); lest, aldri skrevet her.
SHARED_DIRS = ["voacap", "calib"]
VOACAP_DISPATCH_EVERY_S = 6 * 3600
VOACAP_WORKERS = 4
SANITY_TIMEOUT_S = 600   # sanity.php stopper selv etter 5 minutter; dette er bare en nødbrems
STATUS_FILE = "status.json"
STATUS_HISTORY = 48
# Kildene static_build henter, etter fila de havner i (mangler fila, feilet kilden).
SOURCES = {"indices.json": "noaa", "ionosondes.json": "ionosondes", "wspr.json": "wspr", "spots.json": "spots",
           "ovation.json": "ovation", "tec.json": "tec", "riometer.json": "riometer"}


def _log(msg: str) -> None:
    print(f"{datetime.now(timezone.utc):%Y-%m-%d %H:%M:%S} UTC {msg}", flush=True)


def _err(e: BaseException) -> str:
    """Feilen med type, hvor den oppstod og (for programmer som feilet) slutten av utskriften."""
    msg = f"{type(e).__name__}: {e}"
    for name in ("stderr", "stdout"):
        out = getattr(e, name, None)
        if out:
            text = out.decode("latin-1", "replace") if isinstance(out, bytes) else str(out)
            msg += f" | {name}: {text.strip()[-500:]}"
    tb = traceback.extract_tb(e.__traceback__)
    if tb:
        msg += f" (i {Path(tb[-1].filename).name}:{tb[-1].lineno})"
    return msg


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _public(msg: str) -> str:
    """Feilmeldingen uten hjemmemappa (status.json er offentlig), høyst 600 tegn."""
    home = str(Path.home())
    if len(home) > 1:
        msg = msg.replace(home, "~")
    return msg[:600]


class _Tee(io.TextIOBase):
    """Skriver videre til loggen og tar vare på linjene (feilmeldingene fra static_build)."""

    def __init__(self, inner):
        self.inner, self.buf = inner, []

    def write(self, text: str) -> int:
        self.buf.append(text)
        return self.inner.write(text)

    def flush(self) -> None:
        self.inner.flush()

    def lines(self) -> list[str]:
        return [ln.strip() for ln in "".join(self.buf).splitlines() if ln.strip()]


class Status:
    """data/status.json: hvordan timesjobben gikk, steg for steg. Skrives ved start, etter hvert
    steg og til slutt, så en jobb som henger eller stopper midt i, synes."""

    def __init__(self, path: Path, now: float):
        self.path = path
        try:
            prev = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            prev = {}
        history = prev.get("history") or []
        # En kjøring som aldri ble ferdig (krasj, drept, strømbrudd), tas med i historikken.
        if prev.get("state") == "running" and prev.get("started_at"):
            history.append({"started_at": prev["started_at"], "seconds": None, "state": "aborted", "failed": []})
        self.doc = {"started_at": _iso(now), "finished_at": None, "seconds": None, "state": "running",
                    "message": None, "steps": {}, "sources": {}, "last_ok": dict(prev.get("last_ok") or {}),
                    "history": history[-STATUS_HISTORY:]}
        self.t0 = now
        self.save()

    def step(self, name: str, ok: bool | None, seconds: float | None, message: str | None = None) -> None:
        now = time.time()
        self.doc["steps"][name] = {"ok": ok, "at": _iso(now), "seconds": None if seconds is None else round(seconds, 1),
                                   "message": None if message is None else _public(message)}
        if ok:
            self.doc["last_ok"][name] = _iso(now)
        self.save()

    def finish(self, state: str, message: str | None = None) -> None:
        now = time.time()
        failed = [k for k, v in self.doc["steps"].items() if v["ok"] is False]
        self.doc.update(finished_at=_iso(now), seconds=round(now - self.t0, 1), state=state,
                        message=None if message is None else _public(message))
        if state == "ok":
            self.doc["last_ok"]["job"] = _iso(now)
        self.doc["history"] = (self.doc["history"] + [{"started_at": self.doc["started_at"],
                               "seconds": self.doc["seconds"], "state": state, "failed": failed}])[-STATUS_HISTORY:]
        self.save()

    def save(self) -> None:
        self.doc["updated_at"] = _iso(time.time())
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(f".{self.path.name}.{os.getpid()}.tmp")
            tmp.write_text(json.dumps(self.doc, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError as e:  # statusen skal aldri stoppe selve jobben
            _log(f"Kunne ikke skrive {self.path.name}: {e}")


def fetch_sources(work: Path, errors: list[str]) -> dict:
    """Hvilke kilder static_build fikk hentet, med feilmeldingen for dem som feilet."""
    keys = {"ionosondes": "ionosonde", "wspr": "WSPR", "spots": "RBN", "ovation": "OVATION", "tec": "TEC",
            "riometer": "riometer",
            "noaa": "NOAA"}
    out = {}
    for fname, src in SOURCES.items():
        ok = (work / fname).is_file()
        msg = None
        if not ok:
            hits = [e for e in errors if keys[src].lower() in e.lower()]
            msg = next((e for e in hits if e.startswith("Fikk ikke")), hits[0] if hits else None)
        elif src == "noaa":
            # NOAA svarte, men enkelte deler (røntgen, solvind, Es …) kan ha feilet.
            try:
                part = json.loads((work / fname).read_text(encoding="utf-8")).get("errors") or []
            except (OSError, ValueError, AttributeError):
                part = []
            if part:
                msg = "delvis: " + "; ".join(str(x) for x in part)
        out[src] = {"ok": ok, "message": None if msg is None else _public(msg)}
    return out


def prepare_work(work: Path, data: Path) -> None:
    """Tom arbeidsmappe, med lenker til voacap/ og calib/ i nettmappen (som static_build,
    validate og api_build leser derfra)."""
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    for name in SHARED_DIRS:
        if (data / name).is_dir():
            (work / name).symlink_to((data / name).resolve(), target_is_directory=True)


def publish(work: Path, data: Path) -> list[str]:
    """Bytter de nye filene inn i data/ og fjerner dem som ikke ble hentet denne timen."""
    data.mkdir(parents=True, exist_ok=True)
    done = []
    for name in DATA_FILES:
        src, dst = work / name, data / name
        if src.is_file():
            tmp = data / f".{name}.{os.getpid()}.tmp"
            shutil.copyfile(src, tmp)
            os.replace(tmp, dst)
            done.append(name)
        elif name not in KEEP_IF_MISSING and dst.exists():
            dst.unlink()
            done.append(f"-{name}")
    return done


def voacap_code() -> str:
    """Fingeravtrykk av VOACAP-koden, så tabellene regnes på nytt når den endres."""
    return hashlib.sha1((Path(__file__).parent / "voacap.py").read_bytes()).hexdigest()[:12]


def voacap_wanted(indices: dict, meta: dict | None, now: datetime, code: str | None = None) -> int | None:
    """Solflekktallet VOACAP-tabellene burde vært regnet med, eller None når de stemmer.
    Med `code` må også fingeravtrykket i meta.json stemme (tabeller fra GitHub har det ikke)."""
    ssn = int(5 * round(indices["ssn"] / 5))
    if (meta and meta.get("year") == now.year and meta.get("month") == now.month and meta.get("ssn") == ssn
            and (code is None or meta.get("code") == code)):
        return None
    return ssn


def build_voacap(pkg: Path, data: Path, work_root: Path, ssn: int, now: datetime, workers: int) -> str:
    """Regner ut VOACAP-tabellene med programmet i `pkg` og bytter dem inn i data/voacap/."""
    from . import voacap
    binary = pkg / "voacapl"
    if not os.access(binary, os.X_OK):
        binary.chmod(0o755)  # FTP tar ikke alltid med kjørbar-biten
    # voacapl skriver i itshfbc/, så den kjøres fra en kopi utenfor nettmappen.
    itshfbc = work_root / "itshfbc"
    if itshfbc.exists():
        shutil.rmtree(itshfbc)
    shutil.copytree(pkg / "itshfbc", itshfbc)
    new, old = data / ".voacap-ny", data / ".voacap-gammel"
    for d in (new, old):
        if d.exists():
            shutil.rmtree(d)
    t = time.time()
    # Høyst 4 samtidige kjøringer: hver bruker noen titalls MB, og serveren har minnetak.
    meta = voacap.build(itshfbc, new, ssn, now, str(binary.resolve()), min(workers, VOACAP_WORKERS))
    meta["code"] = voacap_code()
    (new / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    cur = data / "voacap"
    if cur.exists():
        os.rename(cur, old)
    os.rename(new, cur)
    if old.exists():
        shutil.rmtree(old)
    shutil.rmtree(itshfbc, ignore_errors=True)
    return f"regnet ut VOACAP-tabeller for {now:%Y-%m}, SSN {ssn} på {time.time() - t:.0f} s"


def dispatch_voacap(ssn: int, stamp: Path, now: float, client=None) -> str:
    """Ber GitHub regne ut VOACAP-tabellene (voacap.yml), høyst hver sjette time."""
    try:
        last = float(stamp.read_text().strip())
    except (OSError, ValueError):
        last = None
    if last is not None and now - last < VOACAP_DISPATCH_EVERY_S:
        return f"VOACAP ble bedt om for {int((now - last) / 60)} min siden, venter"
    token_file = Path(os.environ.get("RADIOVAER_GH_TOKEN_FILE", str(Path.home() / ".radiovaer-token")))
    try:
        token = token_file.read_text().strip()
    except OSError:
        return f"fant ikke GitHub-nøkkelen ({token_file}), kan ikke be om nye VOACAP-tabeller"
    import httpx
    repo = os.environ.get("RADIOVAER_GH_REPO", "paalajohansen/Radiovaer")
    client = client or httpx.Client(timeout=30)
    r = client.post(f"https://api.github.com/repos/{repo}/actions/workflows/voacap.yml/dispatches",
                    headers={"Accept": "application/vnd.github+json", "Authorization": f"Bearer {token}"},
                    json={"ref": "main", "inputs": {"ssn": str(ssn)}})
    if r.status_code != 204:
        return f"GitHub svarte {r.status_code} på VOACAP-forespørselen: {r.text[:200]}"
    stamp.write_text(str(now))
    return f"ba GitHub regne ut VOACAP-tabeller for SSN {ssn}"


def run_sanity(site: Path, timeout: float = SANITY_TIMEOUT_S) -> tuple[bool | None, str]:
    """Rimelighetssjekken (api/v1/lib/sanity.php) mot dataene som nettopp ble lagt ut. Gir
    (ok, melding); ok er None når PHP ikke finnes på serveren."""
    import subprocess
    php = os.environ.get("RADIOVAER_PHP", "php")
    script = site / "api" / "v1" / "lib" / "sanity.php"
    if not script.is_file():
        return None, "fant ikke api/v1/lib/sanity.php"
    try:
        r = subprocess.run([php, "-d", "memory_limit=256M", str(script), str(site / "data")],
                           capture_output=True, text=True, timeout=timeout, check=True)
    except FileNotFoundError:
        return None, f"fant ikke PHP ({php}), sett RADIOVAER_PHP"
    lines = [ln for ln in r.stdout.splitlines() if ln.strip()]
    return True, lines[-1] if lines else "ferdig"


def run(site: Path, work_root: Path, status: Status | None = None) -> int:
    from . import api_build, static_build, validate

    data, api = site / "data", site / "api" / "v1"
    work = work_root / "data"
    t0 = time.time()
    status = status or Status(data / STATUS_FILE, t0)
    prepare_work(work, data)

    tee = _Tee(sys.stderr)
    with contextlib.redirect_stderr(tee):
        rc = static_build.main(["static_build", str(work), str(data / "ionosonde_history.json")])
    t1 = time.time()
    status.doc["sources"] = fetch_sources(work, tee.lines())
    if rc != 0:
        _log("NOAA svarte ikke; beholder forrige datafiler og lese-API.")
        msg = "; ".join(tee.lines()) or f"static_build avsluttet med {rc}"
        status.step("fetch", False, t1 - t0, msg)
        status.finish("failed", "NOAA svarte ikke; forrige datafiler og lese-API beholdes.")
        return 1
    missing = [k for k, v in status.doc["sources"].items() if not v["ok"]]
    status.step("fetch", True, t1 - t0, f"mangler: {', '.join(missing)}" if missing else None)

    try:
        out = validate.run(work, str(data / "validation.json"))
        (work / "validation.json").write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")),
                                              encoding="utf-8")
        a, tot = out["last"]["all"], out["total"]["all"]
        _log(f"WSPR-sjekk {out['last']['hour']}: {a.get('groups', 0)} grupper, treff {a.get('hit')}; "
             f"{out['total']['hours']} timer totalt, treff {tot.get('hit')}")
        status.step("validate", True, time.time() - t1)
    except Exception as e:  # noqa: BLE001 - forrige validation.json beholdes
        _log(f"WSPR-sjekken feilet: {_err(e)}")
        status.step("validate", False, time.time() - t1, _err(e))

    tp = time.time()
    try:
        done = publish(work, data)
        _log(f"Datafiler lagt ut: {', '.join(done)} ({t1 - t0:.0f} s henting)")
        status.step("publish", True, time.time() - tp)
    except Exception as e:  # noqa: BLE001 - lese-API-et bygges fra de forrige filene
        _log(f"Utleggingen av datafilene feilet: {_err(e)}")
        status.step("publish", False, time.time() - tp, _err(e))

    jobs = api_build.default_jobs()
    pkg = Path(os.environ.get("RADIOVAER_VOACAP", str(Path(__file__).resolve().parent.parent / "voacap")))
    local = (pkg / "voacapl").is_file() and (pkg / "itshfbc").is_dir()
    tv = time.time()
    try:
        indices = json.loads((data / "indices.json").read_text(encoding="utf-8"))
        meta_file = data / "voacap" / "meta.json"
        meta = json.loads(meta_file.read_text(encoding="utf-8")) if meta_file.exists() else None
        now = datetime.now(timezone.utc)
        ssn = voacap_wanted(indices, meta, now, voacap_code() if local else None)
        if ssn is None:
            status.step("voacap", True, time.time() - tv, "tabellene stemmer, ikke regnet på nytt")
        elif local:
            msg = build_voacap(pkg, data, work_root, ssn, now, jobs)
            _log(msg)
            status.step("voacap", True, time.time() - tv, msg)
        else:
            msg = dispatch_voacap(ssn, work_root / "voacap-dispatch", time.time())
            _log(msg)
            status.step("voacap", None, time.time() - tv, msg)
    except Exception as e:  # noqa: BLE001 - forrige tabeller beholdes, prøver igjen neste time
        _log(f"VOACAP feilet: {_err(e)}")
        status.step("voacap", False, time.time() - tv, _err(e))

    t2 = time.time()
    try:
        n = api_build.build(data, api, jobs=jobs)
        _log(f"Lese-API: {n} prognoser med {jobs} prosesser på {time.time() - t2:.0f} s")
        status.step("api_build", True, time.time() - t2, f"{n} prognoser med {jobs} prosesser")
    except Exception as e:  # noqa: BLE001 - forrige API-filer beholdes
        _log(f"Lese-API-et feilet: {_err(e)}")
        status.step("api_build", False, time.time() - t2, _err(e))

    t3 = time.time()
    try:
        ok, msg = run_sanity(site)
        _log(msg)
        status.step("sanity", ok, time.time() - t3, msg)
    except Exception as e:  # noqa: BLE001 - forrige sanity.json beholdes
        _log(f"Rimelighetssjekken feilet: {_err(e)}")
        status.step("sanity", False, time.time() - t3, _err(e))

    _log(f"Ferdig på {time.time() - t0:.0f} s")
    failed = [k for k, v in status.doc["steps"].items() if v["ok"] is False]
    status.finish("warning" if failed else "ok", f"feilet: {', '.join(failed)}" if failed else None)
    return 0


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("Bruk: python3 -m radiovaer.serverjobb <nettmappen til radiovaer>", file=sys.stderr)
        return 2
    site = Path(argv[1]).expanduser().resolve()
    if not (site / "index.html").is_file():
        print(f"{site} ser ikke ut som nettmappen til radiovaer (mangler index.html)", file=sys.stderr)
        return 2
    work_root = Path(os.environ.get("RADIOVAER_WORK", str(Path.home() / ".cache" / "radiovaer-timesjobb")))
    work_root.mkdir(parents=True, exist_ok=True)
    _log(f"Timesjobb for {site}")
    status = Status(site / "data" / STATUS_FILE, time.time())
    try:
        return run(site, work_root, status)
    except BaseException as e:  # krasj eller avbrutt: vis det i status.json, og i loggen som før
        status.finish("failed", f"stoppet: {_err(e)}")
        raise


if __name__ == "__main__":
    sys.exit(main(sys.argv))
