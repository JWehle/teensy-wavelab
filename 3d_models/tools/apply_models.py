"""Point footprints at 3D models that exist. Only (model ...) blocks change; safe to run again.
Board:    python apply_models.py teensy_synthesizer_v1.kicad_pcb [--check]      (close KiCad first)
Library:  python apply_models.py --library jannett_footprints.pretty MODEL_DIR  (MODEL_DIR: absolute folder holding the models)"""
import json,os,re,sys
MAP=json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)),'model_map.json')))
def block(ms,nl,ind):
    s=''
    for f,o,r in ms:
        s+=f'{ind}(model "{f}"{nl}'
        for k,v in(('offset',o),('scale',(1,1,1)),('rotate',r)): s+=f'{ind}\t({k}{nl}{ind}\t\t(xyz {v[0]:g} {v[1]:g} {v[2]:g}){nl}{ind}\t){nl}'
        s+=f'{ind}){nl}'
    return s
def main(p):
    raw=open(p,'rb').read().decode(); nl='\r\n' if '\r\n' in raw else '\n'
    out=[];n=0
    for part in re.split(r'(?=^\t\(footprint ")',raw,flags=re.M):
        m=re.match(r'\t\(footprint "([^"]+)"',part)
        if m and m[1] in MAP:
            end=part.index(nl+'\t)'+nl)+len(nl); fp,rest=part[:end],part[end:]
            fp=re.sub(r'^\t\t\(model .*?^\t\t\)\r?\n','',fp,flags=re.M|re.S)
            part=fp+block(MAP[m[1]],nl,'\t\t')+rest; n+=1
        out.append(part)
    new=''.join(out); print(n,'footprints set;','changed' if new!=raw else 'no change')
    strip=lambda t:re.sub(r'^\t\t\(model .*?^\t\t\)\r?\n','',t,flags=re.M|re.S)
    assert strip(new)==strip(raw),'something other than model lines would change'
    if '--check' not in sys.argv: open(p,'wb').write(new.encode())
def library(pretty,models):
    for name,ms in MAP.items():
        if not name.startswith('jannett_footprints:'): continue
        p=os.path.join(pretty,name.split(':')[1]+'.kicad_mod'); raw=open(p,'rb').read().decode(); nl='\r\n' if '\r\n' in raw else '\n'
        t=raw
        while (i:=t.find('(model "'))>=0:          # drop old model blocks by matching brackets
            d,j,q=0,i,False
            while True:
                c=t[j]
                if c=='"': q=not q
                elif not q: d+=(c=='(')-(c==')')
                j+=1
                if d==0: break
            t=t[:i].rstrip()+nl+t[j:].lstrip()
        k=t.rstrip().rindex(')')
        ms=[(f.replace('${KIPRJMOD}/3d_models',models.replace('\\','/').rstrip('/')),o,r) for f,o,r in ms]
        new=t[:k].rstrip()+nl+block(ms,nl,'  ')+')'+nl
        open(p,'wb').write(new.encode()); print('updated' if new!=raw else 'same',os.path.basename(p))
if sys.argv[1]=='--library': library(*sys.argv[2:4])
else: main(sys.argv[1])
