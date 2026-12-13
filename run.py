"""Extract line candidates, with top-left coordinates in points. No OCR guesses."""
import json, sys, subprocess, shutil
from itertools import groupby
from pathlib import Path
from xml.etree import ElementTree as ET

def poppler(path):
    xml = subprocess.check_output(['pdftotext','-bbox-layout',str(path.resolve()),'-'], timeout=150)
    for p in ET.fromstring(xml).iterfind('.//{*}page'):
        words = [dict(text=w.text or '', **{k:float(w.get(v)) for k,v in
                 zip(('x0','top','x1','bottom'),('xMin','yMin','xMax','yMax'))})
                 for w in p.iterfind('.//{*}word')]
        yield float(p.get('width')), float(p.get('height')), words, [], [], []

def pages(path):
    try:
        import pdfplumber
    except ImportError:
        if not shutil.which('pdftotext'):
            raise SystemExit('Need pdfplumber or pdftotext. Inspect rendered pages separately.')
        yield from poppler(path)
        return
    with pdfplumber.open(path) as doc:
        for p in doc.pages:
            p = p.dedupe_chars()
            notes, tables = [], []
            try:
                for t in p.find_tables():
                    tables.append(dict(box=t.bbox, rows=t.extract(), cells=t.cells))
            except Exception as exc:
                notes.append('table detection: '+type(exc).__name__)
            yield p.width, p.height, p.extract_words(x_tolerance=2), tables, [
                [im[k] for k in ('x0','top','x1','bottom')] for im in p.images], notes
            p.close()

def lines(words, width, gap):
    bands = []
    for w in sorted(words, key=lambda t:t['top']):
        if not bands or w['top']-bands[-1][0]['top']>3:
            bands.append([])
        bands[-1].append(w)
    out = []
    for band in bands:
        parts = []
        for w in sorted(band, key=lambda t:t['x0']):
            if not parts or w['x0']-parts[-1][-1]['x1']>gap:
                parts.append([])
            parts[-1].append(w)
        for part in parts:
            x,y = part[0]['x0'], min(w['top'] for w in part)
            right = max(w['x1'] for w in part)
            out.append(dict(box=[x,y,right,max(w['bottom'] for w in part)],
                       text=' '.join(w['text'] for w in part)))
    return out

def reorder(rows, cuts):
    run, result = [], []
    for r in rows+[None]:
        if r is None or any(r['box'][0]<x<r['box'][2] for x in cuts):
            result.extend(sorted(run,key=lambda t:(t['col'],t['box'][1],t['box'][0])))
            run = []
            if r:
                result.append(dict(r,col='span'))
        else:
            run.append(dict(r,col=sum(x<=r['box'][0] for x in cuts)+1))
    return result

if __name__ == '__main__':
    config = json.loads(sys.argv[2]) if len(sys.argv)>2 else {}
    for i,(w,h,words,tables,images,notes) in enumerate(pages(Path(sys.argv[1])),1):
        opts = config.get(str(i),config.get('*',{}))
        cuts = sorted(float(x)*w for x in opts.get('cuts',[]))
        rows = reorder(lines(words,w,opts.get('gap',16)),cuts)
        for j,r in enumerate(rows,1):
            r['id'] = f'p{i}-l{j}'
        if not rows:
            notes.append('no text: render and inspect for OCR')
        print(json.dumps(dict(page=i,size=[w,h],cuts=cuts,lines=rows,tables=tables,
                              images=images,notes=notes),ensure_ascii=False),flush=True)
