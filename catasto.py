"""Cartografia catastale italiana: fogli di mappa e particelle per regione, con il riferimento catastale e il tipo
di particella (edificata, parziale, terreno).

Fonti:
  - Agenzia delle Entrate, download massivo della cartografia catastale (CC-BY 4.0): tutte le regioni tranne il
    Trentino-Alto Adige.
  - Province autonome di Trento e Bolzano, scarico semestrale del catasto geometrico tavolare (OPENkat, CC-BY 4.0):
    "regioni" TRENTO e BOLZANO.
  - Overture Maps, sagome degli edifici (OpenStreetMap + Microsoft ML Buildings, ODbL): servono solo a calcolare
    quanta parte di ogni particella è coperta da edifici.

Comandi:
  python catasto.py controlla            stampa (JSON) le regioni da elaborare (fonte cambiata o elaborazione vecchia)
  python catasto.py elabora REGIONE      scarica i dati della regione ed elabora fogli e particelle

Uscita di "elabora" (in lavoro/out/):
  fogli_<REGIONE>.geojson.gz          fogli di mappa (va nel repository, dati/fogli/)
  fogli_<REGIONE>.pmtiles             fogli in tessere vettoriali (allegato della release)
  particelle_<REGIONE>.pmtiles        particelle in tessere vettoriali, zoom 14-16 (allegato della release)
  indice_particelle_<REGIONE>.csv.gz  rif, comune, foglio, allegato, sviluppo, particella, tipo, copertura, lat, lon,
                                      superficie_mq

Riferimento (rif):
  Agenzia delle Entrate: <codice catastale comune>_<foglio a 4 cifre><allegato><sviluppo>.<particella>,
    es. A108_000100.1 = comune A108, foglio 1, particella 1.
  Trento e Bolzano (catasto tavolare, le particelle sono numerate per comune catastale e non per foglio):
    <TN|BZ><codice comune catastale a 3 cifre>_<particella>, es. BZ620_.77 = comune catastale 620 (Caines),
    particella edificiale .77; TN244_278/1 = comune catastale 244, particella fondiaria 278/1.

Tipo di particella:
  Trento e Bolzano: dal catasto (particella edificiale = edificata, particella fondiaria = terreno).
  Resto d'Italia: dalla copertura degli edifici (quota della particella coperta da sagome di edifici):
    edificata  copertura >= SOGLIA_EDIFICATA
    parziale   copertura minore, ma almeno MIN_PARZIALE_MQ m² di edifici sulla particella
    terreno    nessun edificio (o meno di MIN_PARZIALE_MQ m²)
"""
from __future__ import annotations

import csv
import gzip
import io
import json
import math
import os
import re
import shutil
import subprocess
import sys
import zipfile
from datetime import date
from email.utils import parsedate_to_datetime
from pathlib import Path

REGIONI_ADE = ["ABRUZZO", "BASILICATA", "CALABRIA", "CAMPANIA", "EMILIA-ROMAGNA", "FRIULI-VENEZIA-GIULIA", "LAZIO",
               "LIGURIA", "LOMBARDIA", "MARCHE", "MOLISE", "PIEMONTE", "PUGLIA", "SARDEGNA", "SICILIA", "TOSCANA",
               "UMBRIA", "VALLE-AOSTA", "VENETO"]
PROVINCE_TAVOLARI = {"TRENTO": "TN", "BOLZANO": "BZ"}  # Trentino-Alto Adige: catasto tavolare delle province
REGIONI = REGIONI_ADE + list(PROVINCE_TAVOLARI)
VERSIONE = 2  # aumentare quando cambia l'elaborazione: le regioni elaborate con una versione precedente si rifanno

SRC = "https://wfs.cartografia.agenziaentrate.gov.it/inspire/wfs/GetDataset.php?dataset="
PORTALE = "https://www.agenziaentrate.gov.it/portale/"
PAGINA = PORTALE + "download-massivo-cartografia-catastale"
OPENKAT_API = "https://catastotn.tndigit.it/api/v1/public/geom"
BLOB_BZ = ("https://sa001rg007s01ep.blob.core.windows.net/apb-land-register-land-and-building-cadastre/"
           "semestral_download/")
ISTAT_COMUNI = "https://www.istat.it/storage/codici-unita-amministrative/Elenco-comuni-italiani.csv"
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"
LAVORO = Path("lavoro")
STATO = Path("dati") / "stato"

SOGLIA_EDIFICATA = 0.30
MIN_PARZIALE_MQ = 15.0
K = 111320.0  # metri per grado di latitudine


def curl(*args: str, out: str | None = None) -> str:
    LAVORO.mkdir(exist_ok=True)
    cmd = ["curl", "-sS", "-L", "-4", "--retry", "5", "--retry-delay", "15", "--retry-all-errors", "-A", UA,
           "-H", "Sec-Fetch-Dest: document", "-H", "Sec-Fetch-Mode: navigate", "-b", str(LAVORO / "ck"), "-c", str(LAVORO / "ck")]
    if out:
        cmd += ["-o", out]
    return subprocess.run(cmd + list(args), capture_output=True, text=True, check=False, errors="replace").stdout


# ---------------------------------------------------------------- fonti: Agenzia delle Entrate

def riscalda() -> None:
    curl("-o", "/dev/null", PORTALE)
    curl("-o", "/dev/null", "-H", f"Referer: {PORTALE}", PAGINA)


def info_ade(regione: str) -> dict:
    h = curl("-D", "-", "-o", "/dev/null", "--range", "0-127", "-H", f"Referer: {PAGINA}", SRC + regione + ".zip")
    cr = re.findall(r"(?i)content-range: bytes \S+/(\d+)", h)
    lm = re.findall(r"(?i)last-modified: (.+)", h)
    return {"dimensione": int(cr[-1]) if cr else 0, "data_rilascio": lm[-1].strip() if lm else ""}


# ---------------------------------------------------------------- fonti: province autonome (OPENkat)

def zip_tavolari(sigla: str) -> list[str]:
    """Indirizzi degli ZIP shapefile del catasto geometrico della provincia (scarico semestrale OPENkat)."""
    if sigla == "TN":
        j = json.loads(curl(f"{OPENKAT_API}/forniturebyprovince/TN?lang=it"))
        return ["https:" + j["FILE_SHP_LINK"] if j["FILE_SHP_LINK"].startswith("//") else j["FILE_SHP_LINK"]]
    urls = []
    for uff in json.loads(curl(f"{OPENKAT_API}/uffbyprovince?lang=it&prov=BZ")):
        link = json.loads(curl(f"{OPENKAT_API}/filelinkbyuff/{uff['UFF_CODE']}"))["FILE_SHP_LINK"]
        urls.append(BLOB_BZ + link.split("/export_semestrale_VL_PUBB/", 1)[1])
    urls.append(BLOB_BZ + "shp/CC_Non_Ufficiali_shp.zip")  # comuni catastali con mappa digitalizzata non ufficiale
    return urls


def info_tavolare(sigla: str) -> dict:
    dim, date_ = 0, []
    for u in zip_tavolari(sigla):
        h = curl("-I", u)
        cl = re.findall(r"(?i)content-length: (\d+)", h)
        lm = re.findall(r"(?i)last-modified: (.+)", h)
        if not cl:
            return {"dimensione": 0, "data_rilascio": ""}  # fonte non raggiungibile: non si elabora
        dim += int(cl[-1])
        if lm:
            date_.append(lm[-1].strip())
    return {"dimensione": dim, "data_rilascio": max(date_, key=parsedate_to_datetime) if date_ else ""}


def info_remota(regione: str) -> dict:
    return info_tavolare(PROVINCE_TAVOLARI[regione]) if regione in PROVINCE_TAVOLARI else info_ade(regione)


def controlla() -> None:
    riscalda()
    cambiate = []
    for r in REGIONI:
        remoto = info_remota(r)
        locale = json.loads((STATO / f"{r}.json").read_text()) if (STATO / f"{r}.json").exists() else {}
        if remoto["dimensione"] and (remoto["dimensione"] != locale.get("dimensione")
                                     or locale.get("versione") != VERSIONE or os.environ.get("FORZA")):
            cambiate.append(r)
        print(f"{r}: remoto {remoto} | locale {locale.get('dimensione')} v{locale.get('versione')}", file=sys.stderr)
    solo = os.environ.get("SOLO_REGIONI", "").split()
    if solo:
        cambiate = [r for r in cambiate if r in solo]
    print(json.dumps(cambiate))


def estrai_zip_annidati(z: Path, dest: Path) -> None:
    """Gli ZIP contengono altri ZIP (per provincia, comune o comune catastale): si estraggono tutti i livelli."""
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


def ogr_append(src: Path, dest: Path, sql: str) -> None:
    cmd = ["ogr2ogr", "-f", "GeoJSONSeq", "-append", "-t_srs", "EPSG:4326", "-lco", "RS=NO",
           "-lco", "COORDINATE_PRECISION=7", "-sql", sql]
    if src.suffix.lower() == ".shp" and not src.with_suffix(".prj").exists():
        cmd += ["-s_srs", "EPSG:25832"]  # catasto tavolare: UTM 32N ETRF2000
    r = subprocess.run(cmd + [str(dest), str(src)], check=False, capture_output=True, text=True)
    if r.returncode:
        print(f"  ogr2ogr {src.name}: {r.stderr.strip()[:300]}", flush=True)


def belfiore_da_istat() -> dict[str, str]:
    """Codice ISTAT del comune (6 cifre) -> codice catastale (Belfiore), dall'elenco comuni ISTAT."""
    f = LAVORO / "comuni_istat.csv"
    curl(ISTAT_COMUNI, out=str(f))
    testo = f.read_bytes().decode("cp1252", errors="replace")
    righe = list(csv.reader(io.StringIO(testo), delimiter=";"))
    h = [c.lower() for c in righe[0]]
    i_ist = next(i for i, c in enumerate(h) if "alfanumerico" in c)
    i_bel = next(i for i, c in enumerate(h) if "catastale" in c)
    m = {r[i_ist].strip(): r[i_bel].strip() for r in righe[1:] if len(r) > max(i_ist, i_bel)}
    print(f"comuni ISTAT: {len(m)}", flush=True)
    return m


# ---------------------------------------------------------------- edifici e tipo di particella

def bbox_fogli(seq_fogli: Path) -> tuple[float, float, float, float]:
    import shapely
    b = [math.inf, math.inf, -math.inf, -math.inf]
    with seq_fogli.open(encoding="utf-8") as f:
        while True:
            righe = f.readlines(50_000_000)
            if not righe:
                break
            g = shapely.from_geojson(righe, on_invalid="ignore")
            x0, y0, x1, y1 = shapely.total_bounds(g[~shapely.is_missing(g)])
            b = [min(b[0], x0), min(b[1], y0), max(b[2], x1), max(b[3], y1)]
    return tuple(b)


def carica_edifici(bbox: tuple[float, float, float, float]):
    """Sagome degli edifici Overture Maps nel riquadro, con indice spaziale."""
    import numpy as np
    import shapely
    from overturemaps import core
    parti, n = [], 0
    lettore = core.record_batch_reader("building", bbox=bbox)
    if lettore is None:
        raise RuntimeError("Overture Maps: nessun dato sugli edifici per il riquadro")
    for batch in lettore:
        g = shapely.from_wkb(batch.column("geometry").to_numpy(zero_copy_only=False), on_invalid="ignore")
        g = g[~shapely.is_missing(g) & ~shapely.is_empty(g)]
        parti.append(g)
        n += len(g)
        if len(parti) % 200 == 0:
            print(f"  edifici: {n}", flush=True)
    g = np.concatenate(parti) if parti else np.array([], dtype=object)
    bad = ~shapely.is_valid(g)
    if bad.any():
        g[bad] = shapely.make_valid(g[bad])
    print(f"edifici Overture: {len(g)} ({int(bad.sum())} corretti)", flush=True)
    return g, shapely.STRtree(g)


def area_edificata(geoms, edifici, albero):
    """Per ogni particella, area (in gradi², come le particelle) coperta da edifici."""
    import numpy as np
    import shapely
    i, j = albero.query(geoms, predicate="intersects")
    if not len(i):
        return np.zeros(len(geoms))
    try:
        inter = shapely.area(shapely.intersection(geoms[i], edifici[j]))
    except shapely.errors.GEOSException:
        inter = np.empty(len(i))
        for k, (a, b) in enumerate(zip(i, j)):
            try:
                inter[k] = shapely.area(shapely.intersection(geoms[a], edifici[b]))
            except shapely.errors.GEOSException:
                inter[k] = shapely.area(shapely.intersection(geoms[a].buffer(0), edifici[b].buffer(0)))
    return np.bincount(i, weights=inter, minlength=len(geoms))


def elabora_particelle(regione: str, seq_in: Path, seq_out: Path, out: Path, edifici, albero,
                       normalizza) -> tuple[int, dict]:
    """Calcola copertura e tipo, scrive l'indice CSV e le particelle per le tessere. Restituisce il conteggio e,
    per il catasto tavolare, le statistiche di copertura per tipo catastale (verifica delle soglie)."""
    import numpy as np
    import shapely
    n, verifica = 0, {}
    with gzip.open(out / f"indice_particelle_{regione}.csv.gz", "wt", encoding="utf-8", newline="") as gz, \
            seq_in.open(encoding="utf-8") as f, seq_out.open("w", encoding="utf-8") as fo:
        w = csv.writer(gz)
        w.writerow(["rif", "comune", "foglio", "allegato", "sviluppo", "particella", "tipo", "copertura", "lat", "lon",
                     "superficie_mq"])
        while True:
            righe = f.readlines(200_000_000)
            if not righe:
                break
            geoms = shapely.from_geojson(righe, on_invalid="ignore")
            ok = ~shapely.is_missing(geoms) & ~shapely.is_empty(geoms)
            righe = [r for r, k in zip(righe, ok) if k]
            geoms = geoms[ok]
            bad = ~shapely.is_valid(geoms)
            if bad.any():
                geoms[bad] = shapely.make_valid(geoms[bad])
            centri = shapely.point_on_surface(geoms)
            lon, lat = shapely.get_x(centri), shapely.get_y(centri)
            scala = K * K * np.cos(np.radians(lat))  # gradi² -> m² (proiezione locale equirettangolare)
            area_mq = shapely.area(geoms) * scala
            edif_mq = area_edificata(geoms, edifici, albero) * scala
            cop = np.clip(np.divide(edif_mq, area_mq, out=np.zeros_like(edif_mq), where=area_mq > 0), 0, 1)
            for r, la, lo, a, e, c in zip(righe, lat, lon, area_mq, edif_mq, cop):
                o = json.loads(r)
                p = normalizza(o["properties"])
                if p.get("tipo") is None:
                    p["tipo"] = "edificata" if c >= SOGLIA_EDIFICATA else "parziale" if e >= MIN_PARZIALE_MQ else "terreno"
                elif "tipo_catasto" in p:
                    v = verifica.setdefault(p["tipo_catasto"], [])
                    v.append(round(float(c), 3))
                sup = p.pop("superficie_mq", None) or round(a)
                p.pop("tipo_catasto", None)
                w.writerow([p["rif"], p["comune"], p.get("foglio", ""), p.get("allegato", ""), p.get("sviluppo", ""),
                            p["particella"], p["tipo"], round(float(c), 3), round(float(la), 6), round(float(lo), 6),
                            round(sup)])
                fo.write(json.dumps({"type": "Feature", "geometry": o["geometry"],
                                     "properties": {"rif": p["rif"], "comune": p["comune"],
                                                    "particella": p["particella"], "tipo": p["tipo"]}},
                                    ensure_ascii=False, separators=(",", ":")) + "\n")
                n += 1
            print(f"  particelle: {n}", flush=True)
    stat = {}
    for t, v in verifica.items():
        a = np.array(v)
        stat[t] = {"n": len(a), "quantili_copertura": {q: round(float(np.quantile(a, q / 100)), 3)
                                                        for q in (5, 10, 25, 50, 75, 90)},
                   "quota_edificata_con_soglia": round(float((a >= SOGLIA_EDIFICATA).mean()), 3),
                   "quota_con_edifici": round(float((a > 0).mean()), 3)}
    return n, stat


def norm_ade(p: dict) -> dict:
    m = re.match(r"(\w{4})_(\d{4})(\w)(\w)\.(.+)", p.get("rif") or "")
    return {"rif": p.get("rif"), "comune": p.get("comune"), "particella": p.get("particella"),
            "foglio": int(m.group(2)) if m else "", "allegato": m.group(3) if m else "",
            "sviluppo": m.group(4) if m else ""}


def norm_tavolare(sigla: str, belfiore: dict[str, str]):
    def f(p: dict) -> dict:
        ist = f"{int(p['istat']):06d}" if p.get("istat") is not None else ""
        tipo = (p.get("tipo_catasto") or "").strip().upper()
        return {"rif": f"{sigla}{int(p['ccat']):03d}_{p['particella']}", "comune": belfiore.get(ist, ist),
                "particella": p["particella"], "tipo": "edificata" if tipo == "E" else "terreno",
                "tipo_catasto": tipo, "superficie_mq": p.get("area")}
    return f


# ---------------------------------------------------------------- elaborazione

def scarica(regione: str, est: Path) -> int:
    """Scarica ed estrae i dati della regione in est/, poi li converte in GeoJSONSeq. Restituisce i comuni
    (comuni catastali per Trento e Bolzano)."""
    seq_fogli, seq_part = LAVORO / "fogli.geojsonseq", LAVORO / "particelle.geojsonseq"
    if regione in PROVINCE_TAVOLARI:
        for i, u in enumerate(zip_tavolari(PROVINCE_TAVOLARI[regione])):
            z = LAVORO / f"t{i}.zip"
            curl("--max-time", "3600", u, out=str(z))
            print(f"scaricato {u} {z.stat().st_size / 1e6:.0f} MB", flush=True)
            estrai_zip_annidati(z, est / f"t{i}")
            z.unlink()
    else:
        zipf = LAVORO / f"{regione}.zip"
        curl("--max-time", "3600", "-H", f"Referer: {PAGINA}", SRC + regione + ".zip", out=str(zipf))
        print(f"scaricato {zipf} {zipf.stat().st_size / 1e6:.0f} MB", flush=True)
        estrai_zip_annidati(zipf, est)
        zipf.unlink()
    comuni = 0
    for src in sorted(list(est.rglob("*.gml")) + list(est.rglob("*.shp"))):
        n = src.name.lower()
        if n.endswith("_map.gml"):
            sql, dest = ("SELECT NATIONALCADASTRALZONINGREFERENCE AS rif, LABEL AS foglio, ADMINISTRATIVEUNIT AS comune "
                         "FROM CadastralZoning"), seq_fogli
        elif n.endswith("_ple.gml"):
            sql, dest = ("SELECT NATIONALCADASTRALREFERENCE AS rif, LABEL AS particella, ADMINISTRATIVEUNIT AS comune "
                         "FROM CadastralParcel"), seq_part
            comuni += 1
        elif n.endswith("_vl_uniqueparcel_poly.shp"):
            sql, dest = (f'SELECT PU_CODE AS particella, PU_CCAT AS ccat, PU_ISTAT AS istat, PU_TYPE AS tipo_catasto, '
                         f'PU_AREA AS area FROM "{src.stem}"'), seq_part
            comuni += 1
        elif n.endswith("_grid.shp"):
            sql, dest = f'SELECT FM_NUMFOG AS foglio, FM_CCAT AS ccat FROM "{src.stem}"', seq_fogli
        else:
            continue
        ogr_append(src, dest, sql)
    shutil.rmtree(est, ignore_errors=True)
    print(f"comuni: {comuni}", flush=True)
    return comuni


def scrivi_fogli(regione: str, seq_fogli: Path, out: Path, sigla: str | None, ccat_comune: dict) -> Path:
    """Fogli GeoJSON compresso (repository) e GeoJSONSeq per le tessere, con rif e comune per il catasto tavolare."""
    seq = LAVORO / "fogli_t.geojsonseq"
    with gzip.open(out / f"fogli_{regione}.geojson.gz", "wt", encoding="utf-8") as gz, \
            seq_fogli.open(encoding="utf-8") as f, seq.open("w", encoding="utf-8") as fo:
        gz.write('{"type":"FeatureCollection","features":[')
        for i, linea in enumerate(f):
            if sigla:
                o = json.loads(linea)
                p = o["properties"]
                c = int(p["ccat"])
                o["properties"] = {"rif": f"{sigla}{c:03d}_{p['foglio']}", "foglio": str(p["foglio"]),
                                   "comune": ccat_comune.get(c, "")}
                linea = json.dumps(o, ensure_ascii=False, separators=(",", ":"))
            linea = linea.strip()
            gz.write(("," if i else "") + linea)
            fo.write(linea + "\n")
        gz.write("]}")
    return seq


def elabora(regione: str) -> None:
    import shapely
    if regione not in PROVINCE_TAVOLARI:
        riscalda()
    remoto = info_remota(regione)
    est, out = LAVORO / "estratto", LAVORO / "out"
    out.mkdir(parents=True, exist_ok=True)
    seq_fogli, seq_part, seq_tess = (LAVORO / "fogli.geojsonseq", LAVORO / "particelle.geojsonseq",
                                     LAVORO / "particelle_t.geojsonseq")
    for f in (seq_fogli, seq_part, seq_tess):
        f.unlink(missing_ok=True)
    comuni = scarica(regione, est)

    sigla = PROVINCE_TAVOLARI.get(regione)
    ccat_comune: dict[int, str] = {}
    if sigla:
        belfiore = belfiore_da_istat()
        normalizza = norm_tavolare(sigla, belfiore)
        with seq_part.open(encoding="utf-8") as f:  # comune catastale -> comune amministrativo (per i fogli)
            for linea in f:
                p = json.loads(linea)["properties"]
                if p.get("istat") is not None:
                    ist = f"{int(p['istat']):06d}"
                    ccat_comune.setdefault(int(p["ccat"]), belfiore.get(ist, ist))
    else:
        normalizza = norm_ade
    seq_fogli_t = scrivi_fogli(regione, seq_fogli, out, sigla, ccat_comune)

    bbox = bbox_fogli(seq_fogli)
    print(f"riquadro: {bbox}", flush=True)
    edifici, albero = carica_edifici(bbox)
    n, verifica = elabora_particelle(regione, seq_part, seq_tess, out, edifici, albero, normalizza)
    del edifici, albero
    print(f"particelle: {n}", flush=True)
    if verifica:
        print("copertura edifici per tipo catastale:", json.dumps(verifica, indent=1), flush=True)

    # tessere vettoriali per MapLibre
    subprocess.run(["tippecanoe", "-o", str(out / f"particelle_{regione}.pmtiles"), "-l", "particelle", "-Z14", "-z16",
                    "--no-tile-size-limit", "--no-feature-limit", "--force", "-P", str(seq_tess)], check=True)
    subprocess.run(["tippecanoe", "-o", str(out / f"fogli_{regione}.pmtiles"), "-l", "fogli", "-Z10", "-z16",
                    "--no-tile-size-limit", "--force", "-P", str(seq_fogli_t)], check=True)
    for f in (seq_part, seq_tess, seq_fogli, seq_fogli_t):
        f.unlink(missing_ok=True)
    STATO.mkdir(parents=True, exist_ok=True)
    stato = {**remoto, "comuni": comuni, "particelle": n, "versione": VERSIONE, "elaborato": str(date.today())}
    if verifica:
        stato["verifica_copertura"] = verifica
    (STATO / f"{regione}.json").write_text(json.dumps(stato, indent=1), encoding="utf-8")
    for f in sorted(out.iterdir()):
        print(f"  {f.name}: {f.stat().st_size / 1e6:.1f} MB")


if __name__ == "__main__":
    if sys.argv[1:2] == ["controlla"]:
        controlla()
    elif sys.argv[1:2] == ["elabora"] and len(sys.argv) == 3 and sys.argv[2] in REGIONI:
        elabora(sys.argv[2])
    else:
        print(__doc__)
        sys.exit(2)
