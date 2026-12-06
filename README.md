# catasto-portale-immobiliare

Cartografia catastale italiana dell'Agenzia delle Entrate (download massivo, aggiornamento semestrale, licenza CC-BY 4.0): **fogli di mappa** e **particelle** con il riferimento catastale nazionale, pronti per le mappe vettoriali (MapLibre).

## Dove sono i dati

Le particelle sono decine di milioni: non stanno nei file del repository, ma negli **allegati delle Release** (una per regione, tag `catasto-<REGIONE>`).

| File | Dove | Contenuto |
|---|---|---|
| `particelle_<REGIONE>.pmtiles` | Release | Particelle in tessere vettoriali (layer `particelle`, zoom 14-16), proprietà `rif`, `comune`, `particella` |
| `fogli_<REGIONE>.pmtiles` | Release | Fogli di mappa in tessere vettoriali (layer `fogli`, zoom 10-16), proprietà `rif`, `comune`, `foglio` |
| `indice_particelle_<REGIONE>.csv.gz` | Release | Una riga per particella: `rif, comune, foglio, allegato, sviluppo, particella, lat, lon, superficie_mq` (centro interno alla particella e superficie approssimata) |
| `dati/fogli/fogli_<REGIONE>.geojson.gz` | Repository | Fogli di mappa in GeoJSON (WGS84) |
| `dati/stato/<REGIONE>.json` | Repository | Data di rilascio e dimensione dello ZIP elaborato, numero di comuni e particelle |

Riferimento nazionale `rif`: `<codice catastale del comune>_<foglio a 4 cifre><allegato><sviluppo>.<particella>`. Esempio: `A108_000100.1` = comune A108 (Aymavilles), foglio 1, particella 1. Con codice comune, foglio e particella di un immobile si trova la sua sagoma.

Non è coperto il Trentino-Alto Adige, dove il catasto è tavolare e gestito dalle province autonome. Il file dell'Agenzia non distingue le particelle dei fabbricati da quelle dei terreni.

## Aggiornamento

Il workflow gira ogni mese il giorno 5, confronta dimensione e data degli ZIP regionali con quelli già elaborati ed elabora solo le regioni cambiate (una per job). Da Actions si può lanciare a mano per regioni specifiche. Fonte: Agenzia delle Entrate - cartografia catastale, CC-BY 4.0.
