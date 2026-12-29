"""Raster diagram for Feishu. Only graph structure and enumerated states reach the image."""
from functools import lru_cache
from io import BytesIO
import os
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from lark_oapi.api.im.v1 import CreateImageRequest, CreateImageRequestBody
from feishu_codex.pipeline import NODES, STATES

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


def idle_states(members):
    return dict.fromkeys(("main",*members,"review"),"idle")


def graph_key(row, members=()):
    if not row:
        return ("预览", tuple(idle_states(members).items()), (), None)
    return (row["mode"], tuple(row["states"].items()), tuple(row["edges"]), row.get("last_edge"))


def render_png(key):
    mode, state_items, _, _ = key
    states = dict(state_items) or dict.fromkeys(NODES,"idle")
    # The strip shows participants in workflow order. Actual edges, including
    # retries and returns to the main session, are available under 交接.
    if mode=="原生协作":
        roles=["in","原生调度","out"]
    elif mode=="审批演练":
        roles=["in","gate","out"]
    elif mode=="单会话":
        roles=["in",*(k for k in states if k not in ("in","server","gate","out")
                      and states[k]!="idle"),"out"]
    else:
        roles=["main",*(k for k in states if k not in NODES),"review"]
    names=[NODES[k][0] if k in NODES else k for k in roles]
    w=436
    pitch=(w-12)/len(roles)
    width=min(154,pitch-14)
    wrap=4 if len(roles)>=5 else 5
    tall=any(len(n)>wrap for n in names)
    h=108 if tall else 86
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

    for i,(k,name) in enumerate(zip(roles,names)):
        x=6+(i+.5)*pitch
        state=states[k]
        color=COLORS[state]
        active=state in ("run","wait","fail","stop")
        fill={"run":"#153664","done":"#103335","wait":"#413018",
              "stop":"#413018","fail":"#432631"}.get(state,"#152439")
        if i:
            mid=x-pitch/2
            tint=color if active else MINT if state=="done" else DIM
            d.line([xy(mid-4,h/2-5),xy(mid+1,h/2),xy(mid-4,h/2+5)],
                   fill=tint,width=2*S)
        box(x-width/2,9,x+width/2,h-9,10,fill,
            color if active else "#24665D" if state=="done" else "#354A63",
            2 if active else 1)
        lines=[name] if len(name)<=wrap else [name[:(len(name)+1)//2],name[(len(name)+1)//2:]]
        size=min(18,int((width-6)/max(map(len,lines))))
        for j,label in enumerate(lines):
            text(x,(h-24)/2+(j-(len(lines)-1)/2)*21,label,size,WHITE,True)
        label="待命" if mode=="预览" else STATES[state]
        size=min(15,int((width-14)/len(label)))
        if width>=70:
            dot(x-len(label)*size/2-3,h-27,3,color)
        text(x+5 if width>=70 else x,h-27,label,size,color)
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
