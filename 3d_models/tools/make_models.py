"""Builds the 3D models that could not be downloaded for teensy_synthesizer_v1.
Usage: python make_models.py OUTDIR      (needs: pip install cadquery)
Coordinates are footprint coordinates (x right, y down, mm); z=0 is the top of the main board."""
import cadquery as cq, math, sys, os
OUT=sys.argv[1]
C=lambda r,g,b:cq.Color(r/255,g/255,b/255)
BLACK,DARK,STEEL,GOLD,WHITE=C(28,28,30),C(45,45,48),C(150,153,158),C(212,170,70),C(240,240,240)
PURPLE,BLUE,PCBBLK=C(78,22,98),C(18,84,150),C(20,22,24)
TAN,GREEN,RESB,GLASS=C(176,130,92),C(140,205,95),C(25,25,28),C(12,14,22)
class M:
    def __init__(s,name): s.a=cq.Assembly(name=name); s.n=name; s.g={}
    def add(s,wp,col):
        s.g.setdefault(tuple(round(v,4) for v in col.toTuple()),[]).extend(wp.vals() if isinstance(wp,cq.Workplane) else [wp])
    def box(s,x,y,z,w,d,h,col,r=0):
        b=cq.Workplane().box(w,d,h,centered=(True,True,False)).translate((x,-y,z))
        if r: b=b.edges('|Z').fillet(r)
        s.add(b,col)
    def cyl(s,x,y,z,dia,h,col,hole=0,ch=0):
        w=cq.Workplane().circle(dia/2)
        if hole: w=w.circle(hole/2)
        w=w.extrude(h)
        if ch: w=w.faces('>Z').edges('%CIRCLE').chamfer(ch)
        s.add(w.translate((x,-y,z)),col)
    def text(s,t,x,y,z,size,rot=0,col=WHITE,al='center'):
        w=cq.Workplane().text(t,size,0.03,halign=al,valign='center',kind='bold').rotate((0,0,0),(0,0,1),rot).translate((x,-y,z))
        s.add(w,col)
    def save(s):
        for i,(c,sh) in enumerate(s.g.items()):
            s.a.add(cq.Compound.makeCompound(sh),name=f'{s.n}_{i}',color=cq.Color(*c))
        p=os.path.join(OUT,s.n+'.step'); s.a.export(p); print(s.n,os.path.getsize(p)//1024,'KB')
    # --- small parts; z is the module surface ---
    def chip(s,x,y,z,l=1.6,w=0.8,h=0.55,vert=False,kind='C'):
        body={'C':TAN,'R':RESB,'L':WHITE}[kind]; e=l*0.22
        f=(lambda dx,ww,dd,hh,c:s.box(x,y+dx,z,dd,ww,hh,c)) if vert else (lambda dx,ww,dd,hh,c:s.box(x+dx,y,z,ww,dd,hh,c))
        f(0,l-2*e,w,h*.96,body); f(-(l-e)/2,e,w,h,STEEL); f((l-e)/2,e,w,h,STEEL)
    def rnet(s,x,y,z,vert=False):
        a,b=(1.0,3.2) if vert else (3.2,1.0)
        s.box(x,y,z,a,b,.5,RESB)
        for i in range(4):
            o=-1.2+.8*i
            for sg in(-1,1): s.box(x+(sg*.65 if vert else o),y+(o if vert else sg*.65),z,.3 if vert else .5,.5 if vert else .3,.5,STEEL)
    def ic(s,x,y,z,n,bw,bl,span,pitch,pw,h=1.1,leads='x',mark=None,dot=(-1,-1),trot=0,ts=.9):
        w,l=(bw,bl) if leads=='x' else (bl,bw)
        s.box(x,y,z+.1,w,l,h-.1,DARK)
        for i in range(n//2):
            o=(i-(n//2-1)/2)*pitch
            for sg in(-1,1):
                foot=(span-bw)/2; c=sg*(bw/2+foot/2)
                if leads=='x': s.box(x+c,y+o,z,foot,pw,.25,STEEL); s.box(x+sg*(bw/2+.12),y+o,z,.25,pw,.6,STEEL)
                else: s.box(x+o,y+c,z,pw,foot,.25,STEEL); s.box(x+o,y+sg*(bw/2+.12),z,pw,.25,.6,STEEL)
        s.cyl(x+dot[0]*(w/2-.55),y+dot[1]*(l/2-.55),z+h,.5,.02,STEEL)
        if mark: s.text(mark,x,y,z+h,ts,trot)
def board(x0,y0,x1,y1,t,z,holes,fillet=0,chamfer=0):
    b=cq.Workplane().box(x1-x0,y1-y0,t,centered=(True,True,False))
    if fillet:b=b.edges('|Z').fillet(fillet)
    if chamfer:b=b.edges('|Z').chamfer(chamfer)
    b=b.translate(((x0+x1)/2,-(y0+y1)/2,z))
    for x,y,d in holes: b=b.cut(cq.Workplane().circle(d/2).extrude(t+2).translate((x,-y,z-1)))
    return b
ZB,T=2.54,1.6; ZT=ZB+T          # header plastic between boards, module thickness, module top
def headers(m,pads,hz=ZB,top=ZT,ring=GOLD):
    for x,y in pads:
        m.box(x,y,0,2.5,2.5,hz,BLACK,r=.35); m.box(x,y,-3,.64,.64,top+1.2+3,GOLD)
        m.cyl(x,y,top,1.8,.04,ring,hole=.9); m.cyl(x,y,top,1.5,.5,STEEL,ch=.35)
# ---------------- jacks ----------------
def jack(name,col):
    m=M(name); cy=6.48
    b=cq.Workplane().box(9,10.4,8,centered=(True,True,False)).translate((0,-7.28,0))
    b=b.union(cq.Workplane().box(8,6.6,1,centered=(True,True,False)).translate((0,-cy,8)))
    b=b.cut(cq.Workplane().circle(1.8).extrude(8).translate((0,-cy,2)))
    b=b.cut(cq.Workplane().box(2,1.4,3,centered=(True,True,False)).translate((0,-11.9,6)))
    m.add(b,col)
    m.add(cq.Workplane().rect(6,6).circle(1.8).extrude(.6).translate((0,-cy,8.9)),STEEL)
    bush=cq.Workplane().circle(2.75).circle(1.8).extrude(5).translate((0,-cy,9.5))
    for i in range(8): bush=bush.union(cq.Workplane().circle(3).circle(1.8).extrude(.3).edges().chamfer(.08).translate((0,-cy,10.2+.52*i)))
    m.add(bush,STEEL)
    m.box(0,11.4,-3.5,1.5,.5,3.6,STEEL); m.box(0,3.1,-3.5,1.5,.6,3.6,STEEL)
    s=cq.Workplane('YZ').polyline([(-2.1,7.6),(-.25,7.6),(.25,-3.5),(-.25,-3.5),(-.7,7.1),(-2.1,7.1)]).close().extrude(.65,both=True)
    m.add(s,STEEL); m.save()
jack('Jack_3.5mm_Thonkiconn_PJ398SM',BLACK); jack('Jack_3.5mm_Thonkiconn_PJ366ST_Green',GREEN)
# ---------------- Alpha RD901F-40 pot, 15 mm shaft ----------------
def pot():
    m=M('Potentiometer_Alpha_RD901F-40_L15'); x,y=7.5,2.5; cx=(1+12.35)/2
    m.box(cx,y,.8,11.35,9.5,5.2,C(40,70,55)); m.box(cx,y,6,11.35,9.5,4,STEEL,r=.8)
    for sy in(-1,1):
        m.box(x,y+sy*4.85,3,3,.5,5,STEEL); m.box(x,y+sy*4.8,-3.2,1.4,.7,6.3,STEEL)
        m.cyl(x+sy*3.9,y+sy*3.3,10,1.6,.3,STEEL)
    for i in range(3):
        m.box(0,2.5*i,1.5,.3,1.8,4,STEEL); m.box(0,2.5*i,-3.2,.3,.9,4.8,STEEL); m.box(.6,2.5*i,5.2,1.3,1.8,.3,STEEL)
    m.cyl(x,y,10,6.5,5,STEEL)
    for i in range(6): m.cyl(x,y,10.3+.75*i,7,.45,STEEL,ch=.1)
    sh=cq.Workplane().circle(3.175).extrude(15).faces('>Z').chamfer(.6)
    m.add(sh.translate((x,-y,10)).cut(cq.Workplane().box(.6,7,.5).translate((x,-y,24.9))),STEEL); m.save()
pot()
# ---------------- Bourns PEC11R-42xxF-S encoder, 20 mm shaft ----------------
def enc():
    m=M('RotaryEncoder_Bourns_PEC11R-4220F-S'); x,y=7.5,2.5
    m.box(x,y,.3,12.6,11.8,4.4,C(50,90,70)); m.box(x,y,4.7,13.4,12.5,1.8,STEEL,r=.8)
    for sy in(-1,1):
        m.box(x,y+sy*6.1,1.2,5,.35,4,STEEL); m.box(x,y+sy*5.6,-3.2,2.1,1,4.6,STEEL)
    for px,py in((0,0),(0,2.5),(0,5),(14.5,0),(14.5,5)):
        s=1 if px==0 else -1; m.box(px,py,-3.2,.3,.8,5.2,STEEL); m.box(px+s*.65,py,1.7,1.6,.8,.3,STEEL)
    m.cyl(x,y,6.5,6.5,7,STEEL)
    for i in range(8): m.cyl(x,y,6.9+.78*i,7,.45,STEEL,ch=.1)
    sh=cq.Workplane().circle(3).extrude(20).faces('>Z').chamfer(.5)
    sh=sh.cut(cq.Workplane().box(3,7,12,centered=(False,True,False)).translate((1.5,0,8)))
    m.add(sh.translate((x,-y,6.5)),STEEL); m.save()
enc()
# ---------------- PCM1808 ----------------
def pcm1808():
    m=M('PCM1808_Module'); P=2.54
    top=[(-6.35+i*P,-12.7) for i in range(6)]; bot=[(-6.35+i*P,12.7) for i in range(6)]; left=[(-16.05,v) for v in(-2.11,.43,2.97)]
    H=[(-14.9,-11.4),(14.85,-11.4),(-14.9,11.45),(14.85,11.45)]
    m.add(board(-17,-13.5,17,13.5,T,ZB,[(x,y,3.2) for x,y in H]+[(x,y,1) for x,y in top+bot+left],chamfer=1),PURPLE)
    for x,y in H: m.cyl(x,y,ZT,3.9,.04,STEEL,hole=3.2)
    headers(m,top+bot+left)
    k=lambda px,py:((px-781)/26.55,(py-600)/26.55)
    for px,py,a in((500,500,0),(500,724,0),(1130,500,180),(1130,724,180),(824,724,90)):
        x,y=k(px,py); m.box(x,y,ZT,6.6,6.6,.9,BLACK,r=.6); m.cyl(x,y,ZT+.9,6.3,4.5,STEEL,ch=.25)
        for sg in(-1,1): m.box(x+(0 if a==90 else sg*3.7),y+(sg*3.7 if a==90 else 0),ZT,.9 if a!=90 else 1,1 if a!=90 else .9,.3,STEEL)
        stripe=cq.Workplane().circle(2.85).extrude(.03).cut(cq.Workplane().box(10,10,1).translate((3.5,0,0))).rotate((0,0,0),(0,0,1),a).translate((x,-y,ZT+5.4))
        m.add(stripe,BLACK); m.text('10',x+(.7 if a==0 else -.7 if a==180 else 0),y-(.7 if a==90 else 0),ZT+5.4,1.5,0,BLACK)
    x,y=k(825,550); m.ic(x,y,ZT,14,4.4,5,6.4,.65,.25,mark='PCM1808',trot=90,dot=(1,1),ts=.9)
    m.rnet(*k(835,435),ZT)
    for px,py,t in((634,568,'R'),(634,645,'R'),(678,566,'C'),(678,645,'C'),(985,534,'C'),(985,615,'C'),(985,695,'C')): m.chip(*k(px,py),ZT,vert=True,kind=t)
    for (x,y),t in zip(top,'BCK OUT LRC SCK GND 3.3V'.split()): m.text(t,x,y+1.5,ZT,1,90,al='right')
    for (x,y),t in zip(bot,'FMY MD1 MD0 GND 3.3V +5V'.split()): m.text(t,x,y-1.5,ZT,1,90,al='left')
    m.text('LIN',-16.1,-4.6,ZT,1,90); m.text('RIN',-16.1,5.5,ZT,1,90); m.save()
pcm1808()
# ---------------- PCM5102A ----------------
def pcm5102():
    m=M('PCM5102A_Module_GY'); P=2.54
    r=[(0,i*P) for i in range(6)]; b=[(-6.35-i*P,13.2) for i in range(9)]
    m.add(board(-30.6,-1.9,1.4,14.5,T,ZB,[(x,y,1) for x,y in r+b],chamfer=.6),PURPLE); headers(m,r+b)
    k=lambda px,py:((px-1320)/39.1,(py-541)/39.1)
    jx=-25.5; y0,y1=-1.9,11.0
    body=cq.Workplane().box(6.1,y1-y0,5,centered=(True,True,False)).edges('|Y and >Z').fillet(.5).translate((jx,-(y0+y1)/2,ZT))
    nose=cq.Workplane('XZ').circle(2.5).extrude(2.1).translate((jx,1.9,ZT+2.5)).mirror('XZ',(0,1.9,0)) if False else cq.Workplane().circle(2.5).extrude(2.1).rotate((0,0,0),(1,0,0),-90).translate((jx,1.9,ZT+2.5))
    bore=cq.Workplane().circle(1.8).extrude(13).rotate((0,0,0),(1,0,0),-90).translate((jx,-8.9,ZT+2.5))
    m.add(body.union(nose).cut(bore),BLACK)
    for px,py in((168,552),(168,825),(490,522),(490,675),(490,903)): x,y=k(px,py); m.box(x,y,ZT,2,1.4,.3,GOLD)
    m.box(-25.6,8.5,ZT+5,4,2.2,.15,GOLD)
    m.ic(*k(880,738),ZT,20,4.4,6.5,6.4,.65,.25,mark='PCM5102A',trot=-90,dot=(-1,-1),ts=.95)
    for px,py in((875,532),(880,940)): m.ic(*k(px,py),ZT,6,1.6,2.9,2.8,.95,.4,h=1.1)
    for px,py,t in((607,490,'L'),(605,552,'R'),(605,617,'C'),(605,677,'C'),(607,767,'C'),(607,817,'R'),(607,868,'R'),(607,925,'C'),(1110,545,'C'),(1110,602,'C'),(1110,655,'C'),(1110,710,'C')): m.chip(*k(px,py),ZT,l=1.9,kind=t)
    for px,py in((703,525),(706,930)): m.chip(*k(px,py),ZT,l=2.6,w=1.3,h=1,vert=True)
    for px,py in((768,530),(768,930),(1000,522),(1012,937)): m.chip(*k(px,py),ZT,l=1.9,vert=True)
    for px,py in((1160,983),(1193,983)): m.chip(*k(px,py),ZT,l=1,w=.5,h=.35,vert=True)
    m.rnet(*k(1122,805),ZT,vert=True)
    for (x,y),t in zip(r,'VIN GND LCK DIN BCK SCK'.split()): m.text(t,x-2.6,y,ZT,.95,180)
    for i,t in zip((8,7,6,5),'LGRG'): m.text(t,b[i][0],11.35,ZT,.9,180)
    for i,t in zip((3,2,1,0),'4321'): m.text(t,b[i][0],11.5,ZT,.9,180)
    m.text('LINE OUT',-29.5,7.5,ZT,.95,90); m.save()
pcm5102()
# ---------------- INA226 ----------------
def ina():
    m=M('INA226_Module_GY'); pads=[(-8.5,-8.89+i*2.54) for i in range(8)]
    H=[(7.25,-7.62),(7.25,7.62)]; TT=[(7.25,-2.54),(7.25,2.54)]
    m.add(board(-10,-10.5,10,10.5,T,ZB,[(x,y,3.2) for x,y in H]+[(x,y,2.4) for x,y in TT]+[(x,y,1) for x,y in pads]),BLUE)
    for x,y in H: m.cyl(x,y,ZT,4,.04,STEEL,hole=3.2)
    for x,y in TT: m.cyl(x,y,ZT,4.2,.04,STEEL,hole=2.4)
    headers(m,pads); k=lambda px,py:((px-414.5)/20.55,(py-395)/20.55)
    m.ic(*k(363,287),ZT,10,3,3,4.9,.5,.2,leads='y',mark='226',dot=(-1,1),ts=.9)
    m.chip(*k(441,250),ZT,l=1.9,w=1,vert=True)
    x,y=k(457,397); m.chip(x,y,ZT,l=6.4,w=3.2,h=.6,vert=True,kind='R'); m.text('R100',x,y,ZT+.6,1.3,90)
    for px,py,v in((361,391,0),(361,433,0),(358,477,0),(341,532,1),(378,532,1)): m.chip(*k(px,py),ZT,l=1.9,vert=bool(v),kind='R')
    for (x,y),t in zip(pads,'IN+ IN- VBS ALE SCL SDA GND VCC'.split()): m.text(t,x+1.3,y,ZT,1,al='left')
    m.save()
ina()
# ---------------- INMP441 ----------------
def inmp():
    m=M('INMP441_Module_Round'); pads=[(x,y) for y in(3.81,-3.81) for x in(2.54,0,-2.54)]
    b=cq.Workplane().circle(7.25).extrude(T).translate((0,0,ZB))
    for x,y,d in [(x,y,1) for x,y in pads]+[(0,7.6,2.4),(0,-7.6,2.4)]: b=b.cut(cq.Workplane().circle(d/2).extrude(9).translate((x,-y,0)))
    m.add(b,PCBBLK); headers(m,pads)
    arc=cq.Workplane().circle(6.95).circle(6.35).extrude(.04).cut(cq.Workplane().box(4.4,20,1)).translate((0,0,ZT)); m.add(arc,STEEL)
    m.box(1.4,0,ZT,4.72,3.76,.2,GOLD); m.box(1.4,0,ZT+.2,4.4,3.45,.8,STEEL,r=.3)
    m.chip(-4.4,0,ZT,l=1.9,vert=True); m.chip(-2.7,0,ZT,l=1.9,vert=True,kind='R'); m.save()
inmp()
# ---------------- OLED ----------------
def oled():
    m=M('OLED_0.96in_SSD1306_I2C_4pin'); t=1.2; z=ZB+t; pads=[(-3.81+i*2.54,-12.4) for i in range(4)]
    H=[(sx*11.7,sy*11.9) for sx in(-1,1) for sy in(-1,1)]
    m.add(board(-13.65,-13.9,13.65,13.9,t,ZB,[(x,y,2) for x,y in H]+[(x,y,1) for x,y in pads]),BLUE)
    for x,y in H: m.cyl(x,y,z,2.9,.04,GOLD,hole=2)
    headers(m,pads,top=z)
    m.box(0,0,z,26.7,19.26,1.0,GLASS); m.box(0,-2.0,z+1.0,26.7,15.26,.45,BLACK)
    m.box(0,-2.1,z+1.45,21.74,10.86,.03,C(8,20,45))
    m.box(0,11.2,z,11,3.4,.25,C(150,95,35))
    for t_,y in(('Teensy Synth',-4.8),('128 x 64',-.2)): m.text(t_,0,y,z+1.48,2.3,col=C(120,210,255))
    for (x,y),s in zip(pads,('1','2','SCL','SDA')): m.text(s,x,-10.5,z,.8)
    m.save()
oled()
# ---------------- MCP4728 CV DAC (Adafruit 4470) ----------------
def mcp4728():
    m=M('MCP4728_Module_Adafruit_4470'); X=[-6.35+2.54*i for i in range(6)]; pads=[(x,y) for y in(6.35,-6.35) for x in X]
    H=[(sx*10.16,sy*6.35) for sx in(-1,1) for sy in(-1,1)]
    m.add(board(-12.7,-8.89,12.7,8.89,T,ZB,[(x,y,2.5) for x,y in H]+[(x,y,1) for x,y in pads],fillet=2.5),PCBBLK)
    headers(m,pads)
    for sx in(-1,1): m.box(sx*9.9,0,ZT,4.3,6,2.95,C(30,30,32)); m.box(sx*12.06,0,ZT+.5,.05,4.6,1.6,STEEL)
    m.ic(0,0,ZT,10,3,3,4.9,.5,.2,leads='y',mark='4728',ts=.8)
    m.chip(-4.6,1.5,ZT,vert=True); m.chip(-4.6,-1.5,ZT,vert=True,kind='R'); m.chip(4.6,1.5,ZT,vert=True,kind='R'); m.chip(4.6,-1.5,ZT,vert=True,kind='L')
    for t,x in zip(('VCC','GND','SCL','SDA','LDC','RDY'),X): m.text(t,x,4.5,ZT,.9)
    for t,x in zip(('GND','VA','VB','VC','VD','VCC'),X): m.text(t,x,-4.5,ZT,.9)
    m.save()
mcp4728()
# ---------------- header pins and colours for the Teensy 4.1 (PJRC's STEP has no pins and is all grey) ----------------
def teensy():
    m=M('Teensy_4.1_Pins_and_Colors'); e=.02
    pins=[(-29.21+2.54*i,s*7.62) for i in range(24) for s in(1,-1)]+[(-22.9108+2.54*i,4.5692) for i in range(5)]
    for x,y in pins: m.box(x,y,0,2.5,2.5,ZB-e,BLACK,r=.35); m.box(x,y,-3,.64,.64,ZB+1.6+1.2+3,GOLD)
    for z in(ZB-e,ZB+1.6):                       # green skin over both faces of the board
        b=cq.Workplane().box(60.96,17.78,e,centered=(True,True,False)).translate((0,0,z))
        for x,y in pins: b=b.cut(cq.Workplane().circle(.55).extrude(9).translate((x,-y,0)))
        m.add(b,C(20,95,60))
    # black caps on the chips: x0,x1,y0,y1 (y up), height above the board bottom 2.6
    for x0,x1,y0,y1 in((-7.04,4.96,-6,6),(9,13.07,-6.11,-2.01),(-10.29,-8.19,-5.64,-.47),(-12.63,-9.45,1.69,4.86),(-22.5,-19.39,1.7,4.86),(6.55,9.06,1.71,5.14),(5.57,7.74,-5.98,-2.94),(11.05,14.64,2.56,4.32),(-18.89,-16.62,-2.66,-.38),(-14.35,-12.73,-2.99,-.05),(-23.33,-20.3,-1.86,-.37)):
        m.box((x0+x1)/2,-(y0+y1)/2,ZB+1.62,x1-x0+2*e,y1-y0+2*e,1,DARK)
    m.text('MIMXRT1062',-1.04,0,ZB+2.62,1.3); m.save()
teensy()
