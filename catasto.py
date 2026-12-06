"""Cartografia catastale dell'Agenzia delle Entrate (download massivo, licenza CC-BY 4.0): fogli di mappa
e particelle per regione, con il riferimento catastale nazionale.

Comandi:
  python catasto.py controlla            stampa (JSON) le regioni il cui ZIP è cambiato rispetto a dati/stato/
  python catasto.py elabora REGIONE      scarica lo ZIP della regione ed elabora fogli e particelle

Uscita di "elabora" (in lavoro/out/):
  fogli_<REGIONE>.geojson.gz          fogli di mappa (va nel repository, dati/fogli/)
  fogli_<REGIONE>.pmtiles             fogli in tessere vettoriali (allegato della release)
  particelle_<REGIONE>.pmtiles        particelle in tessere vettoriali, zoom 14-16 (allegato della release)
  indice_particelle_<REGIONE>.csv.gz  rif, comune, foglio, allegato, sviluppo, particella, lat, lon, superficie_mq
Riferimento nazionale (rif): <codice catastale comune>_<foglio a 4 cifre><allegato><sviluppo>.<particella>,
es. A108_000100.1 = comune A108, foglio 1, particella 1.
"""
from __future__ import annotations

import csv
import gzip
import json
import math
import os
import re
import shutil
import subprocess
import sys
import zipfile
from datetime import date
from pathlib import Path

REGIONI = ["ABRUZZO", "BASILICATA", "CALABRIA", "CAMPANIA", "EMILIA-ROMAGNA", "FRIULI-VENEZIA-GIULIA", "LAZIO",
           "LIGURIA", "LOMBARDIA", "MARCHE", "MOLISE", "PIEMONTE", "PUGLIA", "SARDEGNA", "SICILIA", "TOSCANA",
           "UMBRIA", "VALLE-AOSTA", "VENETO"]  # Trentino-Alto Adige: catasto tavolare, non gestito dall'Agenzia
SRC = "https://wfs.cartografia.agenziaentrate.gov.it/inspire/wfs/GetDataset.php?dataset="
PORTALE = "https://www.agenziaentrate.gov.it/portale/"
PAGINA = PORTALE + "download-massivo-cartografia-catastale"
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"
LAVORO = Path("lavoro")
STATO = Path("dati") / "stato"


def curl(*args: str, out: str | None = None) -> str:
    cmd = ["curl", "-sS", "-L", "-4", "--retry", "5", "--retry-delay", "15", "-A", UA,
           "-H", "Sec-Fetch-Dest: document", "-H", "Sec-Fetch-Mode: navigate", "-b", str(LAVORO / "ck"), "-c", str(LAVORO / "ck")]
    if out:
        cmd += ["-o", out]
    return subprocess.run(cmd + list(args), capture_output=True, text=True, check=False).stdout


def riscalda() -> None:
    LAVORO.mkdir(exist_ok=True)
    curl("-o", "/dev/null", PORTALE)
    curl("-o", "/dev/null", "-H", f"Referer: {PORTALE}", PAGINA)


def info_remota(regione: str) -> dict:
    h = curl("-D", "-", "-o", "/dev/null", "--range", "0-127", "-H", f"Referer: {PAGINA}", SRC + regione + ".zip")
    cr = re.findall(r"(?i)content-range: bytes \S+/(\d+)", h)
    lm = re.findall(r"(?i)last-modified: (.+)", h)
    return {"dimensione": int(cr[-1]) if cr else 0, "data_rilascio": lm[-1].strip() if lm else ""}


def controlla() -> None:
    riscalda()
    cambiate = []
    for r in REGIONI:
        remoto = info_remota(r)
        locale = json.loads((STATO / f"{r}.json").read_text()) if (STATO / f"{r}.json").exists() else {}
        if remoto["dimensione"] and (remoto["dimensione"] != locale.get("dimensione") or os.environ.get("FORZA")):
            cambiate.append(r)
        print(f"{r}: remoto {remoto} | locale {locale.get('dimensione')}", file=sys.stderr)
    solo = os.environ.get("SOLO_REGIONI", "").split()
    if solo:
        cambiate = [r for r in cambiate if r in solo]
    print(json.dumps(cambiate))


def estrai_zip_annidati(z: Path, dest: Path) -> None:
    """Gli ZIP regionali contengono ZIP per provincia e per comune: si estraggono tutti i livelli."""
    coda = [z]
    while coda:
        x = coda.pop()
        d = x.with_suffix("") if x != z else dest
        d.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(x) as zz:
            zz.extractall(d)
        if x != z:
            x.unlink()
        coda += list(d.rglob("*.zip"))


def elabora(regione: str) -> None:
    riscalda()
    remoto = info_remota(regione)
    zipf = LAVORO / f"{regione}.zip"
    curl("--max-time", "3600", "-H", f"Referer: {PAGINA}", SRC + regione + ".zip", out=str(zipf))
    print(f"scaricato {zipf} {zipf.stat().st_size / 1e6:.0f} MB", flush=True)
    est = LAVORO / "estratto"
    estrai_zip_annidati(zipf, est)
    zipf.unlink()
    out = LAVORO / "out"
    out.mkdir(exist_ok=True)
    seq_fogli, seq_part = LAVORO / "fogli.geojsonseq", LAVORO / "particelle.geojsonseq"
    for f in (seq_fogli, seq_part):
        f.unlink(missing_ok=True)
    comuni = 0
    for gml in sorted(est.rglob("*.gml")):
        if gml.name.endswith("_map.gml"):
            sql, dest = ("SELECT NATIONALCADASTRALZONINGREFERENCE AS rif, LABEL AS foglio, ADMINISTRATIVEUNIT AS comune "
                         "FROM CadastralZoning"), seq_fogli
        elif gml.name.endswith("_ple.gml"):
            sql, dest = ("SELECT NATIONALCADASTRALREFERENCE AS rif, LABEL AS particella, ADMINISTRATIVEUNIT AS comune "
                         "FROM CadastralParcel"), seq_part
            comuni += 1
        else:
            continue
        subprocess.run(["ogr2ogr", "-f", "GeoJSONSeq", "-append", "-t_srs", "EPSG:4326", "-lco", "RS=NO",
                        "-lco", "COORDINATE_PRECISION=7", "-sql", sql, str(dest), str(gml)], check=False,
                       capture_output=True)
        gml.unlink()
    shutil.rmtree(est, ignore_errors=True)
    print(f"comuni: {comuni}", flush=True)
    # indice delle particelle (centro e superficie) e fogli GeoJSON compresso
    from shapely.geometry import shape
    n = 0
    with gzip.open(out / f"indice_particelle_{regione}.csv.gz", "wt", encoding="utf-8", newline="") as gz, \
            seq_part.open(encoding="utf-8") as f:
        w = csv.writer(gz)
        w.writerow(["rif", "comune", "foglio", "allegato", "sviluppo", "particella", "lat", "lon", "superficie_mq"])
        for linea in f:
            o = json.loads(linea)
            p = o["properties"]
            try:
                g = shape(o["geometry"])
            except Exception:
                continue
            c = g.representative_point()
            # superficie approssimata in m² (proiezione locale equirettangolare)
            k = 111320.0
            area = g.area * k * k * math.cos(math.radians(c.y))
            m = re.match(r"(\w{4})_(\d{4})(\w)(\w)\.(.+)", p.get("rif") or "")
            w.writerow([p.get("rif"), p.get("comune"), int(m.group(2)) if m else "", m.group(3) if m else "",
                        m.group(4) if m else "", p.get("particella"), round(c.y, 6), round(c.x, 6), round(area)])
            n += 1
    print(f"particelle: {n}", flush=True)
    with gzip.open(out / f"fogli_{regione}.geojson.gz", "wt", encoding="utf-8") as gz, seq_fogli.open(encoding="utf-8") as f:
        gz.write('{"type":"FeatureCollection","features":[')
        for i, linea in enumerate(f):
            gz.write(("," if i else "") + linea.strip())
        gz.write("]}")
    # tessere vettoriali per MapLibre
    subprocess.run(["tippecanoe", "-o", str(out / f"particelle_{regione}.pmtiles"), "-l", "particelle", "-Z14", "-z16",
                    "--no-tile-size-limit", "--no-feature-limit", "--force", "-P", str(seq_part)], check=True)
    subprocess.run(["tippecanoe", "-o", str(out / f"fogli_{regione}.pmtiles"), "-l", "fogli", "-Z10", "-z16",
                    "--no-tile-size-limit", "--force", "-P", str(seq_fogli)], check=True)
    seq_part.unlink()
    seq_fogli.unlink()
    STATO.mkdir(parents=True, exist_ok=True)
    (STATO / f"{regione}.json").write_text(json.dumps({**remoto, "comuni": comuni, "particelle": n,
                                                       "elaborato": str(date.today())}, indent=1), encoding="utf-8")
    for f in sorted(out.iterdir()):
        print(f"  {f.name}: {f.stat().st_size / 1e6:.1f} MB")


if __name__ == "__main__":
    if sys.argv[1:2] == ["controlla"]:
        controlla()
    elif sys.argv[1:2] == ["elabora"] and len(sys.argv) == 3:
        elabora(sys.argv[2])
    else:
        print(__doc__)
        sys.exit(2)
