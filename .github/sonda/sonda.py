import re, subprocess
def sh(c):
    r = subprocess.run(c, shell=True, capture_output=True, text=True); return (r.stdout + r.stderr)[-6000:]
UA = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36'
H = f'-A "{UA}" -H "Sec-Fetch-Dest: document" -H "Sec-Fetch-Mode: navigate"'
PAG = "https://www.agenziaentrate.gov.it/portale/download-massivo-cartografia-catastale"
SRC = "https://wfs.cartografia.agenziaentrate.gov.it/inspire/wfs/GetDataset.php?dataset="
print("######## CATASTO")
print(sh(f'curl -s -o /dev/null -w "%{{http_code}}\\n" {H} -c ck https://www.agenziaentrate.gov.it/portale/; sleep 2; curl -s -o pag.html -w "%{{http_code}}\\n" {H} -b ck -c ck -H "Referer: https://www.agenziaentrate.gov.it/portale/" {PAG}'))
print(sh('grep -oE "href=\\"[^\\"]*(GetDataset|\\.zip)[^\\"]*\\"" pag.html | sort -u | head -40'))
for R in ["VALLE-AOSTA", "SARDEGNA", "LOMBARDIA", "SICILIA", "TRENTINO-ALTO-ADIGE"]:
    out = sh(f'curl -s -L -D - -o /dev/null --max-time 60 {H} -H "Referer: {PAG}" --range 0-127 -b ck "{SRC}{R}.zip"')
    print(R, re.findall(r'HTTP/\S+ (\d+)', out), re.findall(r'(?i)content-range: (.*)', out)[-1:], re.findall(r'(?i)last-modified: (.*)', out)[-1:])
print(sh(f'curl -s -L --max-time 1200 {H} -b ck -H "Referer: {PAG}" -o va.zip "{SRC}VALLE-AOSTA.zip"; ls -la va.zip; unzip -l va.zip | head -6; unzip -l va.zip | tail -2'))
print(sh('mkdir -p x && cd x && unzip -q -o ../va.zip; for i in 1 2 3; do for z in $(find . -name "*.zip"); do d="${z%.zip}"; mkdir -p "$d"; unzip -q -o "$z" -d "$d" && rm "$z"; done; done; find . -type f | head -8; find . -type f | wc -l; find . -name "*.gml" | head -3'))
gml = sh('find x -name "*.gml" | head -2').split()
for g in gml:
    print("== GML", g, sh(f'ls -la "{g}"'))
    print(sh(f'ogrinfo -so -al "{g}" | head -40'))
    print(sh(f'ogrinfo -al "{g}" | grep -m2 -B2 -A30 "OGRFeature" | head -70'))
print("######## ASTE")
for nome, url in [("bd", "https://bancadatiastegiudiziarie.giustizia.it/"), ("pvp", "https://pvp.giustizia.it/pvp/")]:
    print(sh(f'curl -s -L -o {nome}.html -w "{nome}: %{{http_code}} %{{url_effective}} %{{size_download}}\\n" -A "{UA}" {url}'))
    t = open(f"{nome}.html", errors="replace").read()
    print("  title:", re.findall(r"<title>(.*?)</title>", t, re.S)[:1])
    js = re.findall(r'(?:src|href)="([^"]+\.js[^"]*)"', t)
    print("  js:", js[:12])
    base = re.match(r"https://[^/]+", url).group(0)
    for j in js[:10]:
        u = j if j.startswith("http") else (base + j if j.startswith("/") else url + j)
        c = sh(f'curl -s -L --max-time 60 -A "{UA}" "{u}"')
        paths = sorted(set(re.findall(r'["\'`]((?:https?://[a-z0-9.\-]+)?/[a-zA-Z0-9/_\-.]*(?:api|ricerca|search|export|annunc|vendit|inserz|asta|aste)[a-zA-Z0-9/_\-.]*)["\'`]', c)))[:50]
        if paths:
            print("  JS", u); print("    ", paths)
