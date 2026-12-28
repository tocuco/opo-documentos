# -*- coding: utf-8 -*-
"""Descarga los textos oficiales, detecta circulares nuevas, traduce lo que solo existe en un idioma y genera
docs-data/*.json y docs-data/manifest.json (lo que la app consulta para actualizarse).
Uso: python tools/descargar-docs.py     Requiere pymupdf y lxml (y tesseract fuera de Windows).
Fuentes: BOE (datos abiertos), Portal Jurídic de Catalunya y justicia.gencat.cat. Qué se descarga: tools/catalogo.json."""
import json, re, os, html, subprocess, datetime, pathlib, urllib.request, urllib.parse, sys, hashlib, shutil
from concurrent.futures import ThreadPoolExecutor
from lxml import etree, html as LH
import fitz
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
OUT = ROOT / 'docs-data'
OUT.mkdir(exist_ok=True)
HOY = datetime.date.today().isoformat()

def get(url, data=None, accept=None):
    if 'portaldogc' in url:  # su servidor rechaza el TLS de Python y a veces se queda colgado a medias: curl y reintentos
        cmd = ['curl', '-sf', '--compressed', '--max-time', '60', url]
        for k, v in (data or {}).items(): cmd += ['--data-urlencode', '%s=%s' % (k, v)]
        for intento in range(8):
            r = subprocess.run(cmd, stdout=subprocess.PIPE)
            if r.returncode == 0: return r.stdout
        raise OSError('el servidor no responde')
    h = {'User-Agent': 'Mozilla/5.0'}
    if accept: h['Accept'] = accept
    body = urllib.parse.urlencode(data).encode() if data else None
    return urllib.request.urlopen(urllib.request.Request(url, data=body, headers=h), timeout=90).read()

def clean(t):
    t = html.unescape(t or '').replace('\xa0', ' ')
    t = re.sub(r'[ \t\r]+', ' ', t)
    t = re.sub(r' ?\n ?', '\n', t)
    return re.sub(r'\n{2,}', '\n', t).strip()

def html_text(s):
    if not s or not s.strip(): return ''
    s = re.sub(r'(?i)<(br|/p|/div|/li|/tr|/h\d)[^>]*>', lambda m: m.group(0) + '\n', s)
    return clean(LH.fromstring('<div>' + s + '</div>').text_content())

# ---------- estructura: libro › título › capítulo › sección
NIVEL = [(r'libro|llibre', 1), (r't[íi]tulo|t[íi]tol', 2), (r'cap[íi]tulo|cap[íi]tol', 3), (r'subsecci', 5), (r'secci', 4)]
APARTE = re.compile(r'^(Disposici|Anexo|Annex|ANEXO|ANNEX)', re.I)

def level(t):
    for rx, n in NIVEL:
        if re.match(r'(?i)\s*(%s)' % rx, t): return n
    return None

def push(stack, n, name):
    while stack and stack[-1][0] >= n: stack.pop()
    stack.append((n, name.replace(' › ', ' - ').strip(' .')))

def where(stack, head):
    if APARTE.match(head or ''): return 'Anexos' if head[:1].lower() == 'a' else 'Disposiciones'
    return ' › '.join(x[1] for x in stack)

# ---------- BOE (castellano, texto consolidado vigente)
def boe(bid):
    x = etree.fromstring(get('https://www.boe.es/datosabiertos/api/legislacion-consolidada/id/%s/texto' % bid, accept='application/xml'))
    out, stack = [], []
    for b in x.iter('bloque'):
        vs = b.findall('version')
        if not vs: continue
        ps = [clean(''.join(p.itertext())) for p in vs[-1].findall('.//p') if not (p.get('class') or '').startswith('nota')]
        ps = [p for p in ps if p]
        if b.get('tipo') == 'encabezado':
            name = '. '.join(p.strip(' .') for p in ps)
            if level(name): push(stack, level(name), name)
            else: stack[:] = []
            continue
        if not ps or b.get('tipo') in ('firma', 'nota_inicial'): continue
        head = b.get('titulo') or ps[0]
        body = ps[1:] if ps[0].lower().startswith(head.lower()[:8]) else ps
        if ps[0].lower().startswith(head.lower()[:8]): head = ps[0]
        out.append([head.strip(), '\n'.join(body), where(stack, head)])
    return out

# ---------- Portal Jurídic (catalán y normas catalanas)
KW = r'(?:Art[íi]culos?|Articles?|T[íi]tulo|T[íi]tol|Cap[íi]tulo|Cap[íi]tol|Secci[óo]n?)'
RANGO = re.compile(r'(?:\s*\b%s\s+\w+\s*-\s*%s\s+\w+|\s*\b(?:Art[íi]culo|Article)\s+\d+)\s*$' % (KW, KW))

def pjc(eli, lang):
    page = get('https://portaljuridic.gencat.cat/eli/' + eli).decode('utf-8', 'replace')
    m = re.search(r'documentId=(\d+)&(?:amp;)?idVersion=(\d+)', page)
    did, ver = (m.group(1), m.group(2)) if m else (re.search(r'documentIdRequest" value="(\d+)', page).group(1), None)
    data = {'documentId': did, 'language': 'ca_ES' if lang == 'ca' else 'es_ES'}
    if ver: data['idVersion'] = ver
    d = json.loads(get('https://portaldogc.gencat.cat/eadop-rest/api/pjc/documentPJC', data))
    out = []
    def walk(n, path):
        title = clean(n.get('title')); desc = clean(n.get('description'))
        desc = re.sub(r'\s*(?:Art[íi]culo|Article)s? \d+[\w. ]*(?:-|a)\s*(?:Art[íi]culo|Article)?\s*\d+[\w. ]*$', '', desc).strip(' .')
        txt = html_text(n.get('text'))
        kids = n.get('children') or []
        desc = RANGO.sub('', desc).strip(' .')  # el índice del portal pega detrás qué capítulos abarca
        name = title + ('. ' + desc if desc and desc != title else '')
        if txt: out.append([name or (path[-1] if path else ''), txt, ' › '.join(path) if not APARTE.match(title) else where([], title)])
        for k in kids: walk(k, path + [name] if level(title) else path)
    for n in d.get('bodyDocument') or []: walk(n, [])
    if len(out) < 3:
        out = split_text(html_text(d.get('textDocument')), rx=HEAD_LEY)
    return out

HEAD = re.compile(r'^\s*((?:Art[íi]culo|Article)\s+\d+[\w.]*(?:\s*(?:bis|ter|quater))?\b.*|(?:Disposici[óo]n?|Disposició)\s+\w+.*|(?:ANEXO|ANNEX|Anexo|Annex)\b.*|\d{1,2}(?:\.\d{1,2}){0,2}\.?\s+[A-ZÀ-Ú].{3,90}|[IVX]{1,4}\.\s+[A-ZÀ-Ú].{3,90})$')

# En una norma en texto corrido solo abren apartado los artículos y las disposiciones.
HEAD_LEY = re.compile(r'^\s*((?:Art[íi]culo|Article)\s+\d+[\w.]*(?:\s*(?:bis|ter|quater))?\b.*|(?:Disposici[óo]n?|Disposició)\s+\w+.*|(?:ANEXO|ANNEX|Anexo|Annex)\b.*)$')

def split_text(t, maxlen=3500, rx=None):
    out, head, buf, stack = [], '', [], []
    def flush():
        body = '\n'.join(buf).strip()
        if not body: return
        path, part = where(stack, head), 1
        while len(body) > maxlen:
            cut = body.rfind('\n', 0, maxlen)
            if cut < maxlen // 3: cut = body.rfind('. ', 0, maxlen) + 1
            if cut < maxlen // 3: cut = maxlen
            out.append([head + (' (%d)' % part), body[:cut].strip(), path]); body = body[cut:].strip(); part += 1
        out.append([head + (' (%d)' % part if part > 1 else ''), body, path])
    lines = t.split('\n'); i = 0
    while i < len(lines):
        line = lines[i]; i += 1
        # En las normas en texto corrido, «TÍTULO II» abre un nivel y la línea siguiente es su nombre.
        if rx is HEAD_LEY and level(line) and len(line) < 140 and not re.search(r'\.{4,}', line) and re.match(r'(?i)\s*\S+\s+([IVXL]+\b|\d|pr[eo]limina|primer|segund|[úu]ni)', line):
            flush(); head, buf = '', []
            name = line.strip()
            if i < len(lines) and len(lines[i]) < 140 and not (rx.match(lines[i]) or level(lines[i])) and not lines[i].rstrip().endswith('.'):
                name += '. ' + lines[i].strip(); i += 1
            push(stack, level(line), name)
        elif len(line) < 140 and (rx or HEAD).match(line) and not re.search(r'\.{4,}', line):
            flush(); head, buf = line.strip(), []
        else: buf.append(line)
    flush()
    return out

def outline(s):
    """Circulares e instrucciones: deduce la jerarquía de la numeración de sus apartados (I. › 1. › 1.1.)."""
    stack = []
    for a in s:
        h = re.sub(r' \(\d+\)$', '', a[0]).strip()
        m = re.match(r'(?:([IVX]{1,4})\.|(\d{1,2}(?:\.\d{1,2}){0,2})\.?)\s+\S', h)
        if m: push(stack, 1 if m.group(1) else 2 + m.group(2).count('.'), h)
        elif APARTE.match(h): push(stack, 1, h)
        a[2] = ' › '.join(x[1] for x in stack)
    return s

def ocr(doc):
    with tempfile.TemporaryDirectory() as d:
        for i, p in enumerate(doc): p.get_pixmap(dpi=200).save(os.path.join(d, '%04d.png' % i))
        if os.name == 'nt':
            subprocess.check_call(['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(ROOT / 'tools' / 'ocr.ps1'), d])
            return [open(os.path.join(d, '%04d.png.txt' % i), encoding='utf-8-sig').read() for i in range(len(doc))]
        return [subprocess.check_output(['tesseract', os.path.join(d, '%04d.png' % i), 'stdout', '-l', 'cat+spa']).decode('utf-8', 'replace') for i in range(len(doc))]

def pdf_text(raw, info=None):
    doc = fitz.open(stream=raw, filetype='pdf')
    pages = []
    texts = [p.get_text('text') for p in doc]
    if sum(len(t.strip()) for t in texts) < 120 * len(doc):
        texts = ocr(doc)
        if info is not None: info['ocr'] = True
    for t in texts:
        lines = [l.strip() for l in t.split('\n')]
        pages.append([l for l in lines if l and not re.fullmatch(r'\d{1,3}(/\d{1,3})?', l)])
    # fuera cabeceras y pies repetidos
    from collections import Counter
    c = Counter(l for pg in pages for l in set(pg))
    rep = {l for l, n in c.items() if len(pages) > 3 and n > len(pages) * 0.6}
    text = '\n'.join(l for pg in pages for l in pg if l not in rep)
    # une líneas cortadas
    text = re.sub(r'-\n(?=[a-zà-ú])', '', text)
    text = re.sub(r'(?<![.:;\n])\n(?=[a-zà-ú(])', ' ', text)
    return clean(text)

CAT = ROOT / 'tools' / 'catalogo.json'
FALLOS = []

def read(key):
    f = OUT / (key + '.json')
    return json.loads(f.read_text(encoding='utf-8')) if f.exists() else None

def size(s): return sum(len(a[0]) + len(a[1]) for a in s)

def save(key, obj):
    """Solo reescribe si el texto cambia. Una descarga mucho más corta que la anterior se da por mala."""
    old = read(key)
    if old:
        if size(obj['s']) < 0.6 * size(old['s']): raise ValueError('texto mucho más corto que el guardado; se conserva el anterior')
        if old['s'] == obj['s']: obj['date'] = old['date']
    (OUT / (key + '.json')).write_bytes(json.dumps(obj, ensure_ascii=False, separators=(',', ':')).encode('utf-8'))

def sha(b): return hashlib.sha1(b).hexdigest()[:12]

# ---------- traducción automática (Softcatalà) para lo que solo se publica en un idioma
def translate_text(t, pair):
    chunks, cur = [], ''
    for line in t.split('\n'):
        while len(line) > 3500:
            cut = line.rfind('. ', 0, 3500) + 1 or 3500
            if cur: chunks.append(cur); cur = ''
            chunks.append(line[:cut]); line = line[cut:]
        if cur and len(cur) + len(line) > 3500: chunks.append(cur); cur = ''
        cur += ('\n' if cur else '') + line
    if cur: chunks.append(cur)
    out = []
    for c in chunks:
        if not c.strip(): out.append(c); continue
        body = urllib.parse.urlencode({'langpair': pair, 'markUnknown': 'no', 'q': c}).encode()
        for intento in range(5):
            try:
                r = json.loads(urllib.request.urlopen('https://api.softcatala.org/traductor/v1/translate', body, timeout=60).read())
                out.append(r['responseData']['translatedText']); break
            except Exception:
                if intento == 4: raise
    return '\n'.join(out)

def language(s):
    t = ' ' + ' '.join(a[1] for a in s).lower() + ' '
    return 'ca' if len(re.findall(r'\b(amb|els|dels|aquest|aquesta)\b', t)) >= len(re.findall(r'\b(con|los|este|esta|y)\b', t)) else 'es'

def both(key, obj):
    """Guarda el original en su idioma y la traducción automática en el otro."""
    lang = language(obj['s']); other = 'es' if lang == 'ca' else 'ca'
    pair = 'cat|spa' if lang == 'ca' else 'spa|cat'
    save(key + '_' + lang, obj)
    origin = sha(json.dumps([[a[0], a[1], ''] for a in obj['s']], ensure_ascii=False).encode('utf-8'))
    porigin = sha(json.dumps([a[2] for a in obj['s']], ensure_ascii=False).encode('utf-8'))
    old = read(key + '_' + other)
    fresh = old and old.get('from') == origin
    if not fresh or old.get('pfrom') != porigin:
        with ThreadPoolExecutor(4) as pool:
            names = sorted({a[2] for a in obj['s'] if a[2]})
            paths = dict(zip(names, pool.map(lambda x: ' › '.join(translate_text(p, pair) for p in x.split(' › ')), names)))
            if fresh: s = [[a[0], a[1], paths.get(o[2], '')] for a, o in zip(old['s'], obj['s'])]
            else: s = list(pool.map(lambda a: [translate_text(a[0], pair), translate_text(a[1], pair), paths.get(a[2], '')], obj['s']))
        t = dict(obj, s=s, mt=True, **{'from': origin, 'pfrom': porigin, 'date': HOY})
        if 't' in t: t['t'] = translate_text(t['t'], pair)
        save(key + '_' + other, t)
    plain = OUT / (key + '.json')
    if plain.exists(): plain.unlink()

# ---------- circulares e instrucciones nuevas en los listados oficiales
MESES = 'enero febrero marzo abril mayo junio julio agosto septiembre octubre noviembre diciembre'.split()
MESOS = 'gener febrer març abril maig juny juliol agost setembre octubre novembre desembre'.split()

def discover(cat):
    known = {c['id'] for c in cat['circulares']}
    paths = {c['path'].split('?')[0] for c in cat['circulares']}
    for url in cat['listados']:
        try:
            page = LH.fromstring(get(url))
            for a in page.iter('a'):
                href = (a.get('href') or '').split('?')[0]
                if '.pdf' not in href.lower(): continue
                href = urllib.parse.urlparse(href).path
                t = clean(a.text_content()).split('(Obre')[0].strip()
                m = re.match(r"(Circular|Instrucci[óo])\s+(\d+)\s*/\s*(\d{4})(?:\s*,\s*(?:de\s+|d['’])?(\d+)\s+d(?:e\s+|['’])(\w+))?", t)
                if not m or href in paths: continue
                kind, num, year, day, month = m.groups()
                key = '%s%s_%s' % ('c' if kind == 'Circular' else 'i', num, year)
                if key in known: continue
                fecha = 'de %s de %s' % (day, MESES[MESOS.index(month)]) if day and month in MESOS else ''
                title = t[m.end():].strip(' ,.:-')
                ca = title[:1].upper() + title[1:] if title else 'Publicada en la web de Justícia.'
                es = translate_text(ca, 'cat|spa')
                cat['circulares'].append({'id': key, 'path': href, 'ficha': {
                    'id': key, 'tipo': 'Circular' if kind == 'Circular' else 'Instrucción', 'num': num + '/' + year, 'fecha': fecha,
                    'cat': 'Nuevas', 'temas': [], 'path': href, 'd': es, 'd_ca': ca, 'nuevo': True}})
                known.add(key); paths.add(href)
                print('NUEVA', key, t)
        except Exception as e:
            FALLOS.append('listado %s: %s' % (url, e)); print('FALLO listado', e)

def manifest(cat):
    files = {}
    for f in sorted(OUT.glob('*.json')):
        if f.stem == 'manifest': continue
        b = f.read_bytes()
        files[f.stem] = {'h': sha(b), 'date': json.loads(b.decode('utf-8'))['date']}
    m = {'files': files,
         'circs': [c['ficha'] for c in cat['circulares'] if 'ficha' in c and c['id'] + '_es' in files],
         'normas': [l['ficha'] for k, l in cat['leyes'].items() if 'ficha' in l and k + '_es' in files]}
    (OUT / 'manifest.json').write_bytes(json.dumps(m, ensure_ascii=False, separators=(',', ':')).encode('utf-8'))
    print('manifest:', len(files), 'textos')

def fail(key, e): FALLOS.append('%s: %s' % (key, e)); print('FALLO', key, e)

def main():
    cat = json.loads(CAT.read_text(encoding='utf-8'))
    for k, l in cat['leyes'].items():
        for lang in ('es', 'ca'):
            try:
                if lang == 'es' and l.get('boe'): s, src = boe(l['boe']), 'BOE (texto consolidado)'
                else: s, src = pjc(l['eli'], lang), 'Portal Jurídic de Catalunya'
                if len(s) < 3: raise ValueError('solo %d apartados' % len(s))
                save(k + '_' + lang, {'src': src, 'date': HOY, 's': s}); print(k, lang, len(s))
            except Exception as e: fail(k + ' ' + lang, e)
    discover(cat)
    for c in cat['circulares']:
        k = c['id']
        try:
            raw = get('https://justicia.gencat.cat' + c['path'])
            old = read(k + '_ca') or read(k + '_es') or read(k)
            if old and old.get('pdf') == sha(raw) and not old.get('mt'): obj = old  # el PDF no ha cambiado: sin releerlo
            else:
                info = {}
                s = split_text(pdf_text(raw, info), 2500)
                if not s: raise ValueError('sin texto')
                obj = dict({'src': 'justicia.gencat.cat', 'date': HOY, 'pdf': sha(raw), 's': s}, **info)
            obj = dict(obj, s=outline([list(a) for a in obj['s']]))
            both(k, obj); print(k, len(obj['s']))
        except Exception as e: fail(k, e)
    for k, title, url in cat['examen']:
        try:
            raw = get(url)
            t = pdf_text(raw) if raw[:4] == b'%PDF' else html_text(raw.decode('utf-8', 'replace'))
            both(k, {'t': title, 'src': url.split('/')[2], 'date': HOY, 's': split_text(t, 3000) or [[title, t, '']]}); print(k)
        except Exception as e: fail(k, e)
    for k, title, did in cat['dogc']:
        for lang in ('es', 'ca'):
            try:
                d = json.loads(get('https://portaldogc.gencat.cat/eadop-rest/api/dogc/documentDOGC', {'documentId': did, 'language': 'ca_ES' if lang == 'ca' else 'es_ES'}))
                save(k + '_' + lang, {'t': title, 'src': 'DOGC', 'date': HOY, 's': split_text(html_text(d['textDocument']), 3000)}); print(k, lang)
            except Exception as e: fail(k + ' ' + lang, e)
    # Resúmenes extensos redactados a mano (tools/resumenes/<norma>.md): «## apartado» y debajo su texto.
    for f in sorted((ROOT / 'tools' / 'resumenes').glob('*.md')):
        try:
            s = [[h.strip(), b.strip(), ''] for h, b in re.findall(r'^## (.+)\n((?:(?!## ).*\n?)*)', f.read_text(encoding='utf-8'), re.M)]
            both('resum_' + f.stem, {'src': 'Resumen de la app sobre el texto oficial', 'date': HOY, 's': s})
        except Exception as e: fail('resumen ' + f.stem, e)
    CAT.write_bytes(json.dumps(cat, ensure_ascii=False, indent=1).encode('utf-8'))
    manifest(cat)
    # Informe público de la última ejecución. Además deja actividad en el repositorio: sin ella GitHub para las tareas programadas a los 60 días.
    (OUT / 'estado.txt').write_text('Última ejecución: %s\nFallos: %d\n%s' % (datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%d %H:%M UTC'), len(FALLOS), ''.join(f + '\n' for f in FALLOS)), encoding='utf-8')
    print('FALLOS:', FALLOS)
    if len(FALLOS) > 20: sys.exit(1)  # casi nada se ha podido descargar: que GitHub avise por correo

main()
