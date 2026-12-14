"""Extract line candidates, with top-left coordinates in points. No OCR guesses."""
import json, sys, subprocess, shutil
from collections import Counter
import re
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
            if hasattr(p,'close'):
                p.close()

def infer(bands,w):
    # Require several independent paired rows, a wide word gap and few crossings.
    scores=[]
    for j in range(30,71):
        x=w*j/100
        hits=crossings=0
        for band in bands:
            left=[a['x1'] for a in band if a['x1']<=x]
            right=[a['x0'] for a in band if a['x0']>=x]
            if len(left)+len(right)<len(band):
                crossings+=1
            elif left and right and min(right)-max(left)>=10:
                hits+=1
        if hits>=max(4,len(bands)*0.3) and crossings<=hits/3:
            scores.append((hits-crossings, -abs(j-50),x))
    return [max(scores)[2]] if scores else []

def layout(words,width,height,tables,opts,i):
    bands=[]
    for j,w in enumerate(words):
        w['id']=f'p{i}-w{j+1}'
        for k,t in enumerate(tables):
            a,b,c,d=t['box']
            if a<=(w['x0']+w['x1'])/2<=c and b<=(w['top']+w['bottom'])/2<=d:
                w['table']=k+1
                break
    for w in sorted(words,key=lambda t:t['top']):
        if not bands or w['top']-bands[-1][0]['top']>3:
            bands.append([])
        bands[-1].append(w)
    body=[[w for w in b if 'table' not in w] for b in bands]
    if 'cuts' in opts:
        cuts=sorted(float(x)*width for x in opts['cuts'])
    else:
        cuts=infer([b for b in body if b],width)
    if any(x<=0 or x>=width for x in cuts):
        raise ValueError('cuts must be fractions between 0 and 1')
    rows=[]
    for band in bands:
        parts=[]
        forced=any(a<=band[0]['top']<=b for a,b in opts.get('spans',[]))
        for w in sorted(band,key=lambda t:t['x0']):
            if parts:
                last=parts[-1][-1]
                gap=w['x0']-last['x1']
                gutter=gap>=opts.get('gutter',8) and any(last['x1']<=x<=w['x0'] for x in cuts)
                split=last.get('table')!=w.get('table') or (not forced and (gap>opts.get('gap',16) or gutter))
            if not parts or split:
                parts.append([])
            parts[-1].append(w)
        for part in parts:
            box=[part[0]['x0'],min(w['top'] for w in part),max(w['x1'] for w in part),max(w['bottom'] for w in part)]
            text=' '.join(w['text'] for w in part)
            role='text'
            if 'table' in part[0]:
                role='table'
            elif re.match(r'^(fig(?:ure)?\.?|table|图|表)\s*[A-Z]?\d',text,re.I):
                role='caption'
            elif re.match(r'^(abstract|references|introduction|methods|results|discussion|conclusions?|摘要|参考文献)$|^\d+(?:\.\d+)*\.?\s+[^\d]',text,re.I):
                role='heading_candidate'
            rows.append(dict(id=f'p{i}-l{len(rows)+1}',word_ids=[w['id'] for w in part],
                             box=box,text=text,role=role,table=part[0].get('table'),span=forced))
    return rows,cuts

def reorder(rows, cuts):
    run, result = [], []
    for r in rows+[None]:
        if r is None or r['span'] or any(r['box'][0]<x<r['box'][2] for x in cuts):
            result.extend(sorted(run,key=lambda t:(t['col'],t['box'][1],t['box'][0])))
            run = []
            if r:
                result.append(dict(r,col='span'))
        else:
            run.append(dict(r,col=sum(x<=r['box'][0] for x in cuts)+1))
    return result

def margin(r,h):
    if r['role']!='text' or (r['box'][1]>.07*h and r['box'][3]<.93*h):
        return ''
    return re.sub(r'\d+', '#', r['text'].strip().casefold())

def blocks(rows):
    out=[]
    prev=None
    for r in rows:
        if r['role'] in ('margin','table'):
            prev=None
            continue
        a,b,c,d=r['box']
        if (prev and r['role']==prev['role']=='text' and r['col']==prev['col']
                and -2<=b-prev['box'][3]<0.8*(d-b) and abs(a-prev['box'][0])<8):
            prev['lines'].append(r['id'])
            prev['text']+='\n'+r['text']
            prev['box'][2]=max(prev['box'][2],c)
            prev['box'][3]=d
        else:
            out.append(dict(role=r['role'],col=r['col'],box=r['box'][:],lines=[r['id']],text=r['text']))
        prev=out[-1]
    return out

if __name__ == '__main__':
    config = json.loads(sys.argv[2]) if len(sys.argv)>2 else {}
    items=[]
    counts=Counter()
    for i,(w,h,words,tables,images,notes) in enumerate(pages(Path(sys.argv[1])),1):
        opts=config.get(str(i),config.get('*',{}))
        rows,cuts=layout(words,w,h,tables,opts,i)
        counts.update(set(margin(r,h) for r in rows))
        if not rows:
            notes.append('no text: render and inspect for OCR')
        if cuts and 'cuts' not in opts:
            notes.append('inferred gutter: verify with render')
        for j,t in enumerate(tables,1):
            t['id']=f'p{i}-t{j}'
            t['lines']=[r['id'] for r in rows if r['table']==j]
        items.append(dict(page=i,size=[w,h],cuts=cuts,lines=rows,tables=tables,
                          images=images,notes=notes,word_count=len(words)))
    for item in items:
        for r in item['lines']:
            m=margin(r,item['size'][1])
            if m and counts[m]>=max(2,len(items)*0.5):
                r['role']='margin'
        # Order a table by its complete footprint, then expand it in row order.
        units=[r for r in item['lines'] if not r['table']]
        members={}
        for j,t in enumerate(item['tables'],1):
            members[j]=[r for r in item['lines'] if r['table']==j]
            units.append(dict(box=t['box'],span=False,group=j))
        rows=[]
        for r in reorder(sorted(units,key=lambda u:u['box'][1]),item['cuts']):
            if 'group' in r:
                rows.extend(dict(m,col=r['col']) for m in members[r['group']])
            else:
                rows.append(r)
        item['lines']=rows
        item['blocks']=blocks(rows)
        ids=[w for r in rows for w in r['word_ids']]
        if len(set(ids))!=item['word_count'] or len(ids)!=item['word_count']:
            item['notes'].append('word coverage mismatch')
        print(json.dumps(item,ensure_ascii=False),flush=True)
