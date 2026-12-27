"""Raster diagram for Feishu. Only graph structure and enumerated states reach the image."""
from functools import lru_cache
from io import BytesIO
from math import atan2, cos, hypot, sin
import os
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from lark_oapi.api.im.v1 import CreateImageRequest, CreateImageRequestBody
from pipeline import NODES, STATES

S = 3
WHITE, QUIET, DIM = "#F1F6FF", "#A6BAD2", "#506482"
BLUE, MINT, GOLD, RED = "#75BDFF", "#54DEB8", "#FFC66C", "#FF8796"
COLORS = dict(run=BLUE, done=MINT, wait=GOLD, fail=RED, stop=GOLD, next=QUIET, idle=QUIET, skip=QUIET)
FONTS = Path(os.environ.get("WINDIR",r"C:\Windows"))/"Fonts"


@lru_cache(16)
def font(size, bold):
    for name in (("msyhbd.ttc" if bold else "msyh.ttc"), "simhei.ttf", "simsun.ttc"):
        if (FONTS/name).exists():
            return ImageFont.truetype(str(FONTS/name),size*S)
    raise OSError("Missing Chinese font")


def graph_key(row):
    if not row:
        return ("预览", (), (), None)
    return (row["mode"], tuple(row["states"].items()), tuple(row["edges"]), row.get("last_edge"))


def render_png(key):
    mode, state_items, edges, last = key
    states = dict(state_items) or dict.fromkeys(NODES,"idle")
    rehearsal = mode=="审批演练"
    single = mode=="单会话" and states["gate"]=="idle"
    extra=[k for k in states if k not in NODES]
    direct=mode=="单会话" and states["main"]=="idle"
    if direct:
        who=next(k for k in states if k not in NODES or k=="review" and states[k]!="idle")
        states["main"]=states[who]
        def remap(pair):
            return tuple("main" if k==who else k for k in pair)
        edges=tuple(map(remap,edges))
        last=remap(last) if last else None
    w,h = 436, 142 if rehearsal else 236 if single else 342
    chain=["main",*extra,"main"] if extra and not direct else []
    if chain:
        h+=35+((len(chain)+1)//2)*92
    img = Image.new("RGB",(w*S,h*S),"#0C1525")
    d = ImageDraw.Draw(img)

    def xy(*args):
        return tuple(round(i*S) for i in args)

    def box(x,y,a,b,r,fill,stroke=None,line=1):
        d.rounded_rectangle(xy(x,y,a,b),r*S,fill,stroke,width=round(line*S))

    def dot(x,y,r,color):
        d.ellipse(xy(x-r,y-r,x+r,y+r),fill=color)

    def text(x,y,value,size,color,bold=False,anchor="mm"):
        f=font(size,bold)
        x,y=xy(x,y)
        l,t,r,b=d.textbbox((0,0),value,font=f)
        d.text((x-((l+r)//2 if anchor=="mm" else l),y-(t+b)//2),value,font=f,fill=color)

    def line(points,color,width=1.7):
        d.line([xy(x,y) for x,y in points],fill=color,width=round(width*S),joint="curve")

    for x in range(9,w,14):
        for y in range(10,h,14):
            dot(x,y,.58,"#263854")

    def arrow(a,b,x1,y1,x2,y2,label="",offset=0):
        seen=(a,b) in edges
        now=(a,b)==last and states[b] in ("run","wait","fail","stop")
        color=COLORS[states[b]] if now else MINT if seen else DIM
        length=hypot(x2-x1,y2-y1)
        theta=atan2(y2-y1,x2-x1)
        def point(distance,angle=0):
            return (x1+distance*cos(theta)+angle*sin(theta), y1+distance*sin(theta)-angle*cos(theta))
        if seen:
            line([point(0),point(length-5)],color,2.6 if now else 1.8)
        else:
            for i in range(0,int(length)-7,8):
                line([point(i),point(min(length-6,i+4))],color,1.5)
        d.polygon([xy(*point(length)),xy(*point(length-8,4.3)),xy(*point(length-8,-4.3))],fill=color)
        if label:
            text((x1+x2)/2,(y1+y2)/2+offset,label,12,color if seen else QUIET,True)
        if now and length>36:
            x,y=point(length*.55)
            dot(x,y,4.5,color)
            dot(x,y,2,WHITE)

    def icon(k,x,y,c):
        def path(*pts):
            line([(x+dx,y+dy) for dx,dy in pts],c,1.8)
        if k=="in":
            path((-10,-6),(10,-10),(4,10),(-1,4),(-10,-6),(10,-10),(-1,4))
        elif k=="server":
            for v in (-8,2):
                box(x-10,y+v,x+10,y+v+6,1.8,None,c,1.6)
                dot(x-6,y+v+3,1,c)
        elif k=="main":
            path((-5,-6),(-11,0),(-5,6))
            path((5,-6),(11,0),(5,6))
            path((2,-9),(-2,9))
        elif k=="review":
            d.ellipse(xy(x-10,y-10,x+6,y+6),outline=c,width=5)
            path((4,4),(11,11))
            path((-6,-2),(-3,1),(2,-5))
        elif k=="gate":
            path((0,-11),(-9,-7),(-8,2),(-6,6),(0,11),(6,6),(8,2),(9,-7),(0,-11))
            path((-4,0),(-1,3),(5,-4))
        else:
            d.ellipse(xy(x-10,y-10,x+10,y+10),outline=c,width=5)
            path((-5,0),(-1,4),(6,-4))

    def node(k,x,y,rw=75):
        state=states[k]
        hot=state in ("run","wait","fail","stop")
        c=COLORS[state]
        fill={"run":"#153664","done":"#103335","wait":"#413018","fail":"#432631"}.get(state,"#152439")
        if hot:
            box(x-rw-4,y-37,x+rw+4,y+37,16,
                {"run":"#183F6C","fail":"#652B3F"}.get(state,"#674723"))
        box(x-rw,y-33,x+rw,y+33,12,fill,c if hot else "#24665D" if state=="done" else "#354A63",1.8 if hot else 1)
        left=x-rw+12
        name=who if direct and k=="main" else k
        title=NODES[name][0] if name in NODES else name
        if rw>=70 and len(title)<=5:
            box(left,y-17,left+34,y+17,10,"#0C1A2D")
            icon(k,left+17,y,c)
            left+=44
        text(left,y-10,title,15 if len(title)>4 else 16,WHITE,True,"lm")
        label=STATES[state]
        if state=="idle" and k=="gate":
            label="按需确认"
        elif mode=="预览":
            label="待命"
        dot(left+3,y+13,3,c)
        text(left+12,y+13,label,12,c,False,"lm")

    if rehearsal:
        arrow("in","gate",132,55,158,55)
        arrow("gate","out",278,55,304,55)
        for k,x in zip(("in","gate","out"),(72,218,364)):
            node(k,x,55,57)
    else:
        arrow("in","server",176,53,260,53,"接入",-13)
        if single:
            arrow("server","main",338,88,338,130)
            arrow("main","out",260,165,176,165,"回传",-13)
            positions={"in":(98,53),"server":(338,53),"main":(338,165),"out":(98,165)}
        else:
            arrow("server","main",338,88,338,124)
            arrow("main","out",338,196,338,235)
            positions={"in":(98,53),"server":(338,53),"main":(338,160),"out":(338,270)}
            if mode=="单会话":
                positions["gate"]=(98,160)
                arrow("main","gate",260,147,176,147,"申请",-13)
                arrow("gate","main",176,173,260,173,"决定",13)
            else:
                positions.update(review=(98,160),gate=(98,270))
                arrow("main","review",260,147,176,147,"送审",-14)
                arrow("review","main",176,173,260,173,"反馈",14)
                arrow("review","gate",86,196,86,235)
                arrow("gate","review",110,235,110,196)
                if ("main","gate") in edges or ("gate","main") in edges:
                    arrow("main","gate",273,195,180,242)
                    arrow("gate","main",185,255,286,204)
        for k,(x,y) in positions.items():
            node(k,x,y)

    if not rehearsal and not single:
        for x,c,s in [(29,MINT,"已完成"),(135,BLUE,"进行中"),(239,GOLD,"待确认"),(344,QUIET,"未执行")]:
            dot(x,322,3.2,c)
            text(x+11,322,s,12,QUIET,False,"lm")
    else:
        text(w/2,h-19,"审批演练 · 不执行命令" if rehearsal else "单会话 · 跳过独立复核",12,QUIET)
    if chain:
        text(22,362,"主会话分工与汇总",14,WHITE,True,"lm")
        line([(161,362),(412,362)],DIM,1)
        pts=[(100 if i%4 in (0,3) else 336,418+(i//2)*92) for i in range(len(chain))]
        for i,(a,b) in enumerate(zip(chain,chain[1:])):
            x,y=pts[i]
            X,Y=pts[i+1]
            if x==X:
                arrow(a,b,x,y+34,X,Y-34)
            else:
                sign=1 if X>x else -1
                arrow(a,b,x+sign*83,y,X-sign*83,Y)
        for k,(x,y) in zip(chain,pts):
            node(k,x,y,80)
    output=BytesIO()
    img.save(output,format="PNG")
    return output.getvalue()


def upload(client,key):
    stream=BytesIO(render_png(key))
    stream.name="topology.png"
    body=CreateImageRequestBody.builder().image_type("message").image(stream).build()
    response=client.im.v1.image.create(CreateImageRequest.builder().request_body(body).build())
    if not response.success() or not getattr(response.data,"image_key",None):
        raise RuntimeError(response.code)
    return response.data.image_key
