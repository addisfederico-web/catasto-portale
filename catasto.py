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
  Trento e Bolzano: dal catasto (particella edificiale = edificata, particella fondiaria = terreno). A Bolzano lo
    scarico non ha il file delle particelle uniche: si uniscono le parti di ogni particella (principale e pertinenze).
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
VERSIONE = 3  # aumentare quando cambia l'elaborazione: le regioni elaborate con una versione precedente si rifanno

SRC = "https://wfs.cartografia.agenziaentrate.gov.it/inspire/wfs/GetDataset.php?dataset="
PORTALE = "https://www.agenziaentrate.gov.it/portale/"
PAGINA = PORTALE + "download-massivo-cartografia-catastale"
OPENKAT_API = "https://catastotn.tndigit.it/api/v1/public/geom"
BLOB_BZ = ("https://sa001rg007s01ep.blob.core.windows.net/apb-land-register-land-and-building-cadastre/"
           "semestral_download/")
ISTAT_COMUNI = "https://www.istat.it/storage/codici-unita-amministrative/Elenco-comuni-italiani.csv"
ISTAT_CONFINI = "https://www.istat.it/storage/cartografia/confini_amministrativi/generalizzati/{a}/Limiti0101{a}_g.zip"
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"
LAVORO = Path("lavoro")
STATO = Path("dati") / "stato"

SOGLIA_EDIFICATA = 0.15  # tarata sul catasto di Trento: ~74% delle edificiali riconosciute, ~86% di precisione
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


def ogr_append(src: Path, dest: Path, sql: str, sqlite: bool = False) -> None:
    cmd = ["ogr2ogr", "-f", "GeoJSONSeq", "-append", "-t_srs", "EPSG:4326", "-lco", "RS=NO",
           "-lco", "COORDINATE_PRECISION=7", "-sql", sql] + (["-dialect", "SQLite"] if sqlite else [])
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


def comuni_da_confini(punti: dict, belfiore: dict[str, str]) -> dict:
    """Comune catastale con codice ISTAT non più in vigore (comuni fusi): comune attuale dal confine ISTAT che
    contiene un punto della sua prima particella. punti: chiave -> shapely Point (WGS84)."""
    import shapely
    from datetime import date as d_
    z = LAVORO / "confini.zip"
    for a in range(d_.today().year + 1, d_.today().year - 4, -1):
        curl("-f", ISTAT_CONFINI.format(a=a), out=str(z))
        if z.exists() and z.stat().st_size > 1_000_000 and zipfile.is_zipfile(z):
            break
    else:
        raise RuntimeError("confini ISTAT non trovati")
    d = LAVORO / "confini"
    with zipfile.ZipFile(z) as zz:
        zz.extractall(d)
    shp = next(p for p in d.rglob("Com*.shp"))
    gj = LAVORO / "comuni.geojson"
    subprocess.run(["ogr2ogr", "-f", "GeoJSON", "-t_srs", "EPSG:4326", str(gj), str(shp)], check=True)
    fc = json.loads(gj.read_text(encoding="utf-8"))
    codici = [f["properties"]["PRO_COM_T"] for f in fc["features"]]
    geoms = shapely.from_geojson([json.dumps(f["geometry"]) for f in fc["features"]])
    albero = shapely.STRtree(geoms)
    ris = {}
    for k, pt in punti.items():
        hit = albero.query(pt, predicate="intersects")
        ist = codici[hit[0]] if len(hit) else ""
        ris[k] = belfiore.get(ist, ist)
    shutil.rmtree(d, ignore_errors=True)
    z.unlink(missing_ok=True)
    gj.unlink(missing_ok=True)
    print(f"comuni catastali con codice ISTAT non più in vigore: {ris}", flush=True)
    return ris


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


def norm_tavolare(sigla: str, ccat_comune: dict[int, str]):
    def f(p: dict) -> dict:
        tipo = (p.get("tipo_catasto") or "").strip().upper()
        return {"rif": f"{sigla}{int(p['ccat']):03d}_{p['particella']}", "comune": ccat_comune.get(int(p["ccat"]), ""),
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
    comuni, visti = 0, set()
    for src in sorted(list(est.rglob("*.gml")) + list(est.rglob("*.shp"))):
        n = src.name.lower()
        if n in visti:  # stesso comune catastale in due ZIP (es. Bolzano: ufficio e comuni non ufficiali)
            continue
        visti.add(n)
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
        elif n.endswith("_vl_parcel_poly.shp") and not src.with_name(
                src.name[:-len("_vl_parcel_poly.shp")] + "_vl_uniqueparcel_poly.shp").exists():
            # Bolzano: senza file delle particelle uniche, si uniscono le parti (principale e pertinenze) di ogni
            # particella; le particelle edificiali hanno il numero che inizia con il punto
            sql, dest = (f'SELECT ST_Union(geometry) AS geometry, PT_CODE AS particella, PT_CCAT AS ccat, '
                         f"CASE WHEN PT_CODE LIKE '.%' THEN 'E' ELSE 'T' END AS tipo_catasto "
                         f'FROM "{src.stem}" GROUP BY PT_CCAT, PT_CODE'), seq_part
            comuni += 1
            ogr_append(src, dest, sql, sqlite=True)
            continue
        elif n.endswith("_vl_boundary.shp"):
            sql, dest = f'SELECT BD_CCAT AS ccat, BD_ISTAT AS istat FROM "{src.stem}"', LAVORO / "comuni_catastali.geojsonseq"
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
    for f in (seq_fogli, seq_part, seq_tess, LAVORO / "comuni_catastali.geojsonseq"):
        f.unlink(missing_ok=True)
    comuni = scarica(regione, est)

    sigla = PROVINCE_TAVOLARI.get(regione)
    ccat_comune: dict[int, str] = {}
    if sigla:
        # comune catastale -> comune amministrativo (codice catastale Belfiore), per particelle e fogli
        belfiore = belfiore_da_istat()
        istat_cc = {}  # dai confini dei comuni catastali (Bolzano: le particelle non hanno il codice ISTAT)
        cc = LAVORO / "comuni_catastali.geojsonseq"
        if cc.exists():
            for linea in cc.open(encoding="utf-8"):
                p = json.loads(linea)["properties"]
                if p.get("istat") is not None:
                    istat_cc.setdefault(int(p["ccat"]), int(p["istat"]))
            cc.unlink()
        punti = {}
        with seq_part.open(encoding="utf-8") as f:
            for linea in f:
                o = json.loads(linea)
                p = o["properties"]
                c = int(p["ccat"])
                if c in ccat_comune or c in punti:
                    continue
                ist = p.get("istat") if p.get("istat") is not None else istat_cc.get(c)
                ist = f"{int(ist):06d}" if ist is not None else ""
                if ist in belfiore:
                    ccat_comune[c] = belfiore[ist]
                else:
                    punti[c] = shapely.point_on_surface(shapely.from_geojson(json.dumps(o["geometry"])))
        if punti:
            ccat_comune.update(comuni_da_confini(punti, belfiore))
        normalizza = norm_tavolare(sigla, ccat_comune)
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
