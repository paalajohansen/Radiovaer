"""Timesjobben på serveren: henter dataene, sjekker prognosen mot WSPR og bygger lese-API-et,
rett inn i nettmappen. Erstatter timeskjøringen på GitHub (se server/timesjobb.sh for cron):

    python3 -m radiovaer.serverjobb ~/www/radiovaer

Gjør det samme som publiseringen på GitHub gjorde hver time, i samme rekkefølge:

1. `static_build` henter romvær, ionosonder, WSPR, RBN/DX-cluster, OVATION og TEC til en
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

Svarer ikke NOAA, beholdes alle forrige datafiler og lese-API-et, som før.
Miljøvariabler: RADIOVAER_WORK (arbeidsmappe, standard ~/.cache/radiovaer-timesjobb),
RADIOVAER_JOBS (prosesser til lese-API-et), RADIOVAER_GH_TOKEN_FILE (standard ~/.radiovaer-token),
RADIOVAER_GH_REPO (standard paalajohansen/Radiovaer), SITE_URL (adressen i index.json).
"""

from __future__ import annotations

import hashlib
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
              "ovation.json", "tec.json", "validation.json"]
KEEP_IF_MISSING = {"validation.json"}
# Mappene som skrives av andre (serverens kalibrering og VOACAP fra GitHub); lest, aldri skrevet her.
SHARED_DIRS = ["voacap", "calib"]
VOACAP_DISPATCH_EVERY_S = 6 * 3600
VOACAP_WORKERS = 4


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


def run(site: Path, work_root: Path) -> int:
    from . import api_build, static_build, validate

    data, api = site / "data", site / "api" / "v1"
    work = work_root / "data"
    t0 = time.time()
    prepare_work(work, data)

    rc = static_build.main(["static_build", str(work), str(data / "ionosonde_history.json")])
    if rc != 0:
        _log("NOAA svarte ikke; beholder forrige datafiler og lese-API.")
        return 1
    t1 = time.time()

    try:
        out = validate.run(work, str(data / "validation.json"))
        (work / "validation.json").write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")),
                                              encoding="utf-8")
        a, tot = out["last"]["all"], out["total"]["all"]
        _log(f"WSPR-sjekk {out['last']['hour']}: {a.get('groups', 0)} grupper, treff {a.get('hit')}; "
             f"{out['total']['hours']} timer totalt, treff {tot.get('hit')}")
    except Exception as e:  # noqa: BLE001 - forrige validation.json beholdes
        _log(f"WSPR-sjekken feilet: {_err(e)}")

    done = publish(work, data)
    _log(f"Datafiler lagt ut: {', '.join(done)} ({t1 - t0:.0f} s henting)")

    jobs = api_build.default_jobs()
    pkg = Path(os.environ.get("RADIOVAER_VOACAP", str(Path(__file__).resolve().parent.parent / "voacap")))
    local = (pkg / "voacapl").is_file() and (pkg / "itshfbc").is_dir()
    try:
        indices = json.loads((data / "indices.json").read_text(encoding="utf-8"))
        meta_file = data / "voacap" / "meta.json"
        meta = json.loads(meta_file.read_text(encoding="utf-8")) if meta_file.exists() else None
        now = datetime.now(timezone.utc)
        ssn = voacap_wanted(indices, meta, now, voacap_code() if local else None)
        if ssn is not None:
            if local:
                _log(build_voacap(pkg, data, work_root, ssn, now, jobs))
            else:
                _log(dispatch_voacap(ssn, work_root / "voacap-dispatch", time.time()))
    except Exception as e:  # noqa: BLE001 - forrige tabeller beholdes, prøver igjen neste time
        _log(f"VOACAP feilet: {_err(e)}")

    t2 = time.time()
    try:
        n = api_build.build(data, api, jobs=jobs)
        _log(f"Lese-API: {n} prognoser med {jobs} prosesser på {time.time() - t2:.0f} s")
    except Exception as e:  # noqa: BLE001 - forrige API-filer beholdes
        _log(f"Lese-API-et feilet: {_err(e)}")

    _log(f"Ferdig på {time.time() - t0:.0f} s")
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
    return run(site, work_root)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
