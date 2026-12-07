# catasto-portale

Cartografia catastale di tutta Italia: **fogli di mappa** e **particelle** con il riferimento catastale e il **tipo di particella** (edificata, parziale, terreno), pronti per le mappe vettoriali (MapLibre).

## Fonti

| Area | Fonte | Licenza |
|---|---|---|
| Tutte le regioni tranne il Trentino-Alto Adige | Agenzia delle Entrate, download massivo della cartografia catastale (aggiornamento semestrale) | CC-BY 4.0 |
| Provincia di Trento | Provincia autonoma di Trento, Servizio Libro fondiario e Catasto: scarico semestrale del catasto geometrico (OPENkat) | CC-BY 4.0 |
| Provincia di Bolzano | Provincia autonoma di Bolzano, Catasto fondiario: scarico semestrale del catasto geometrico (OPENkat) | CC-BY 4.0 |
| Sagome degli edifici (solo per calcolare il tipo di particella) | Overture Maps, tema building (OpenStreetMap e Microsoft ML Buildings) | ODbL |

In Trentino-Alto Adige il catasto è tavolare e lo gestiscono le province autonome: nel repository le due province sono trattate come "regioni" `TRENTO` e `BOLZANO`.

## Dove sono i dati

Le particelle sono decine di milioni: non stanno nei file del repository, ma negli **allegati delle Release** (una per regione, tag `catasto-<REGIONE>`).

| File | Dove | Contenuto |
|---|---|---|
| `particelle_<REGIONE>.pmtiles` | Release | Particelle in tessere vettoriali (layer `particelle`, zoom 14-16), proprietà `rif`, `comune`, `particella`, `tipo` |
| `fogli_<REGIONE>.pmtiles` | Release | Fogli di mappa in tessere vettoriali (layer `fogli`, zoom 10-16), proprietà `rif`, `comune`, `foglio` |
| `indice_particelle_<REGIONE>.csv.gz` | Release | Una riga per particella: `rif, comune, foglio, allegato, sviluppo, particella, tipo, copertura, lat, lon, superficie_mq` (centro interno alla particella, superficie) |
| `dati/fogli/fogli_<REGIONE>.geojson.gz` | Repository | Fogli di mappa in GeoJSON (WGS84) |
| `dati/stato/<REGIONE>.json` | Repository | Data di rilascio e dimensione dei file elaborati, numero di comuni e particelle, versione dell'elaborazione |

`comune` è sempre il codice catastale (Belfiore) del comune amministrativo.

## Riferimento della particella (`rif`)

- **Agenzia delle Entrate**: `<codice catastale del comune>_<foglio a 4 cifre><allegato><sviluppo>.<particella>`. Esempio: `A108_000100.1` = comune A108 (Aymavilles), foglio 1, particella 1.
- **Trento e Bolzano**: nel catasto tavolare le particelle sono numerate per comune catastale, non per foglio: `<TN|BZ><codice del comune catastale a 3 cifre>_<particella>`. Esempi: `BZ620_.77` = comune catastale 620 (Caines), particella edificiale .77; `TN244_278/1` = comune catastale 244, particella fondiaria 278/1. Le particelle edificiali hanno il numero che inizia con il punto. I fogli di Trento e Bolzano sono i fogli di mappa 1:1000 (`foglio` = numero del foglio), che non fanno parte del riferimento della particella; in `foglio`, `allegato` e `sviluppo` dell'indice non c'è niente.

Con codice comune, foglio e particella di un immobile si trova la sua sagoma.

## Tipo di particella

| `tipo` | Trento e Bolzano | Resto d'Italia |
|---|---|---|
| `edificata` | particella edificiale | edifici su almeno il 15% della particella |
| `parziale` | — | edifici su meno del 15%, ma almeno 15 m² (es. casa con grande giardino, capannone su un terreno agricolo) |
| `terreno` | particella fondiaria | nessun edificio (o meno di 15 m²) |

`copertura` (0-1) è la quota della particella coperta da sagome di edifici Overture Maps, calcolata ovunque, Trento e Bolzano compresi.

Il file dell'Agenzia delle Entrate non distingue le particelle dei fabbricati (enti urbani) da quelle dei terreni: fuori dal Trentino-Alto Adige il tipo dice se sulla particella c'è un edificio, non com'è iscritta in catasto. La soglia del 15% è stata tarata sul catasto di Trento, dove il tipo è noto: con questa soglia viene riconosciuto come edificato circa il 74% delle particelle edificiali, e circa l'86% delle particelle classificate edificate lo sono davvero. Le edificiali non riconosciute sono soprattutto piccole (metà sotto i 35 m²: tettoie, ruderi, edifici che mancano nelle sagome). Il confronto è salvato a ogni aggiornamento in `dati/stato/TRENTO.json` e `dati/stato/BOLZANO.json` (`verifica_copertura`).

## Aggiornamento

Il workflow gira ogni mese il giorno 5. Controlla dimensione e data dei file dell'Agenzia delle Entrate e delle due province ed elabora solo le regioni cambiate, o quelle elaborate con una versione precedente dello script (una per job). Da Actions si può lanciare a mano per regioni specifiche.
