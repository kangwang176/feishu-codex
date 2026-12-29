"""Windows workflow inspector. Canvas coordinates are scaled for the current display."""
import tkinter as tk
from tkinter import ttk
from time import monotonic
from feishu_codex.pipeline import NODES, STATES, node_info

BG, PANEL, LINE, INK, MUTED = "#F0F4FA","#FFFFFF","#DCE4F0","#142744","#61738F"
MINT, SKY, GOLD, RED = "#078366","#285BDF","#AC600D","#CA3D51"
COLOR = dict(idle=MUTED, next=MUTED, run=SKY, wait=GOLD, busy=GOLD, done=MINT, fail=RED, stop=GOLD, skip=MUTED)
VIEWS = ("任务交付","审批链路","平台支持","实时任务")
ROUTES = (
    (("in","server"),("server","main"),("main","review"),("review","main"),("main","out"),
     ("main","gate"),("review","gate"),("gate","out")),
    (("main","gate"),("review","gate"),("in","gate"),("gate","out")),
    (("in","server"),("server","main"),("server","review"),("main","out"),("review","out")),
)
POS = (
    {"in":(.155,.285),"server":(.155,.715),"review":(.50,.285),"main":(.50,.715),
     "gate":(.845,.285),"out":(.845,.715)},
    {"in":(.155,.5),"main":(.35,.19),"review":(.35,.81),"gate":(.54,.5),"out":(.845,.5)},
    {"in":(.13,.5),"server":(.38,.5),"main":(.635,.25),"review":(.635,.75),"out":(.87,.5)},
)
HELP = ("实线显示执行记录，虚线表示可走的路径。","审批只对当前请求有效，等待上限 120 秒。",
        "两条会话共用本机服务和项目目录。","仅显示当前所选任务经过的节点和连线。")
STYLE = {
    "in":("#2473D9","#E3F0FF","01"), "server":("#476583","#E9EFF7","02"),
    "main":("#4156DD","#E9EBFF","03"), "review":("#8751D2","#F2E9FF","04"),
    "gate":("#B16B0A","#FFF0D6","05"), "out":("#04836F","#D9F7EE","06"),
}


def rounded(c, x1,y1,x2,y2,r,fill,**kwargs):
    return c.create_polygon(x1+r,y1,x2-r,y1,x2,y1,x2,y1+r,x2,y2-r,x2,y2,x2-r,y2,
        x1+r,y2,x1,y2,x1,y2-r,x1,y1+r,x1,y1,smooth=True,splinesteps=18,fill=fill,**kwargs)


def icon(c,k,x,y,s,tag=""):
    """Draw small, consistent line icons without relying on installed icon fonts."""
    color,tint,_ = STYLE[k]
    def line(*points):
        coords = [v*s+(x if i%2==0 else y) for i,v in enumerate(points)]
        c.create_line(*coords,fill=color,width=max(1,round(1.8*s)),joinstyle="round",
                      capstyle="round",tags=tag)
    def ring(dx,dy,r):
        c.create_oval(x+(dx-r)*s,y+(dy-r)*s,x+(dx+r)*s,y+(dy+r)*s,
                      outline=color,width=max(1,round(1.7*s)),tags=tag)
    rounded(c,x-17*s,y-17*s,x+17*s,y+17*s,10*s,tint,tags=tag)
    if k=="in":
        line(-9,-7,9,-7,9,5,-2,5,-7,9,-7,5,-9,5,-9,-7)
        line(-5,-2,5,-2)
    elif k=="server":
        for dy in (-8,2):
            line(-9,dy,9,dy,9,dy+6,-9,dy+6,-9,dy)
            line(-6,dy+3,-4,dy+3)
    elif k=="main":
        line(-9,-5,-4,0,-9,5)
        line(4,-5,9,0,4,5)
        line(2,-8,-2,8)
    elif k=="review":
        ring(-2,-2,7)
        line(3,3,9,9)
        line(-5,-2,-3,0,1,-4)
    elif k=="gate":
        line(0,-10,8,-7,8,0,6,5,0,10,-6,5,-8,0,-8,-7,0,-10)
        line(-4,0,-1,3,4,-3)
    else:
        line(-10,-1,9,-9,4,9,-1,3,-10,-1)
        line(-1,3,9,-9)


class Topology:
    def __init__(self, parent, bridge, back):
        self.bridge = bridge
        self.win = w = tk.Frame(parent,bg=BG)
        self.showing_cards=False
        self.scale = min(w.winfo_fpixels("1i")/96, w.winfo_screenwidth()/1140, w.winfo_screenheight()/810)
        u = self.u

        self.view, self.key, self.number = 0,None,None
        self.trace = bridge.flow
        self.cache = self.last = self.animation = None
        top=tk.Frame(w,bg=INK,padx=u(24),pady=u(17))
        top.pack(fill="x")
        tk.Button(top,text="←  返回助手",command=back,bd=0,relief="flat",
                  bg="#294263",fg=PANEL,activebackground=SKY,activeforeground=PANEL,
                  padx=u(11),pady=u(6),font=self.font(13,True),cursor="hand2").pack(side="left",padx=(0,u(15)))
        self.label(top,"流水线拓扑",20,PANEL,True).pack(side="left")
        self.title=self.label(top,"",13,"#BACBE7")
        self.title.pack(side="left",padx=u(16))
        self.stop=tk.Button(top,text="停止任务",command=self.stop_task,bg="#502E44",fg="#FFB7B8",
            activebackground=RED,activeforeground=PANEL,disabledforeground="#97AAC6",relief="flat",
            font=self.font(13),bd=0,padx=u(13),pady=u(6),cursor="hand2")
        self.stop.pack(side="right")
        self.pick=ttk.Combobox(top,state="readonly",width=23,font=self.font(13))
        self.pick.pack(side="right",padx=u(12))
        self.pick.bind("<<ComboboxSelected>>",self.choose)
        bar=tk.Frame(w,bg=PANEL,padx=u(22),pady=u(10))
        bar.pack(fill="x")
        self.buttons=[]
        for i,name in enumerate(VIEWS):
            b=tk.Button(bar,text=name,command=lambda i=i:self.switch(i),font=self.font(14,True),
                        bd=0,relief="flat",padx=u(17),pady=u(7),cursor="hand2",
                        activebackground="#EAF0FF",activeforeground=SKY)
            b.pack(side="left",padx=(0,u(6)))
            self.buttons.append(b)
        self.status=self.label(bar,"",14,MINT,True)
        self.status.pack(side="right")
        foot=tk.Frame(w,bg=BG,padx=u(24),pady=u(14))
        foot.pack(side="bottom",fill="x")
        for name,color in [("处理中",SKY),("待批准",GOLD),("已完成",MINT),("失败",RED)]:
            self.label(foot,"●  "+name,12,color).pack(side="left",padx=(0,u(15)))
        self.hint=self.label(foot,"",12,MUTED)
        self.hint.pack(side="right")
        main=tk.Frame(w,bg=BG)
        main.pack(fill="both",expand=True,padx=u(20),pady=(u(18),0))
        side=tk.Frame(main,bg=PANEL,width=u(286),padx=u(18),pady=u(17),
                      highlightthickness=1,highlightbackground=LINE)
        side.pack(side="right",fill="y",padx=(u(14),0))
        side.pack_propagate(False)
        self.caption=self.label(side,"节点详情",12,MUTED,True)
        self.caption.pack(fill="x")
        band=tk.Frame(side,bg=PANEL)
        band.pack(fill="x",pady=u(13))
        self.symbol=tk.Canvas(band,bg=PANEL,width=u(38),height=u(38),highlightthickness=0)
        self.symbol.pack(side="left",padx=(0,u(9)))
        self.name=self.label(band,"",18,INK,True)
        self.name.pack(side="left")
        self.badge=self.label(band,"",12,MUTED,True)
        self.badge.pack(side="right")
        self.cards=tk.Button(side,text="查看协作卡片",command=self.show_cards,relief="flat",
                    bg="#EBF1FF",fg=SKY,activebackground="#DEE7FF",activeforeground=SKY,bd=0,
                    font=self.font(13,True),cursor="hand2",pady=u(9))
        self.cards.pack(side="bottom",fill="x",pady=(u(10),0))
        self.info=tk.Text(side,bg=PANEL,fg=INK,bd=0,highlightthickness=0,wrap="char",
                          font=self.font(13),spacing2=u(3),spacing3=u(6),cursor="arrow")
        self.info.pack(fill="both",expand=True)
        self.info.tag_configure("sub",foreground=MUTED,font=self.font(12,True),spacing1=u(8))
        self.info.tag_configure("time",foreground=SKY,font=("Consolas",-u(13)))
        self.map = tk.Canvas(main,bg="#F9FBFF",highlightthickness=1,highlightbackground=LINE,width=1,height=1)
        self.map.pack(fill="both",expand=True)
        self.map.bind("<Configure>",lambda e:self.draw())
        self.switch(0)
        self.tick()
        self.animate()

    def u(self,x):
        return round(x*self.scale)

    def font(self,n,bold=False):
        return ("Microsoft YaHei UI",-self.u(n),"bold" if bold else "normal")

    def label(self,parent,title,size,color,bold=False):
        return tk.Label(parent,text=title,bg=parent["bg"],fg=color,font=self.font(size,bold),
                        anchor="w",padx=0,pady=0)

    def switch(self,i):
        self.view=i
        self.key=None
        self.hint.configure(text=HELP[i])
        for n,b in enumerate(self.buttons):
            b.configure(bg="#EAF0FF" if i==n else PANEL,fg=SKY if i==n else MUTED)
        self.draw()

    def choose(self,event):
        i=self.pick.current()
        self.number=self.ids[i] if i>=0 else None
        self.key=None
        self.draw()

    def stop_task(self):
        with self.bridge.lock:
            row=self.trace.read(self.number)
            if self.trace is self.bridge.flow and row and row["end"] is None and row["number"]==self.shown:
                self.bridge.stop()

    def show_cards(self):
        self.showing_cards = not self.showing_cards
        self.draw()

    def card_details(self,row):
        self.caption.configure(text="协作卡片   /   "+(f'任务 #{row["number"]}' if row else "等待任务"))
        self.symbol.delete("all")
        icon(self.symbol,"in",self.u(19),self.u(19),self.scale)
        self.name.configure(text="交接记录")
        self.badge.configure(text="")
        box=self.info
        box.configure(state="normal")
        box.delete("1.0","end")
        if not row or not row["cards"]:
            box.insert("end","暂无交接记录。\n在飞书发送 /team 加问题，开始双会话协作。")
        else:
            for stamp,route,label in reversed(row["cards"]):
                box.insert("end",stamp+"  ","time")
                box.insert("end",label+"\n","sub")
                box.insert("end",route+"\n")
        box.configure(state="disabled")

    def tick(self):
        if self.cache is not None and not self.win.winfo_ismapped():
            self.win.after(600,self.tick)
            return
        if self.trace is not self.bridge.flow:
            self.trace=self.bridge.flow
            self.number=self.key=self.cache=None
        menu=self.trace.menu()
        if self.cache!=menu:
            self.cache=menu
            self.ids=[None]+[r[0] for r in menu]
            if self.number not in self.ids:
                self.number=self.key=None
            self.pick.configure(values=["跟随最新任务"]+[f"#{n}   {t}   {m}" for n,t,m in menu])
            self.pick.current(self.ids.index(self.number))
        row=self.trace.read(self.number)
        if row!=self.last:
            self.draw()
        elif row and row["end"] is None:
            self.timer(row)
            if self.bridge.stopped.is_set():
                self.stop.configure(state="disabled")
        self.win.after(600,self.tick)

    def select(self,k):
        self.showing_cards=False
        self.key=None if self.key==k else k
        self.draw()

    def timer(self,row):
        seconds=int((row["end"] or monotonic())-row["start"])
        state=row["states"][row["current"]]
        self.status.configure(text=f'#{self.shown}    {STATES[state]}    {seconds//60:02}:{seconds%60:02}',fg=COLOR[state])

    def draw(self, viewport=None):
        c,u=self.map,self.u
        w,h=viewport or (c.winfo_width(),c.winfo_height())
        row=self.last=self.trace.read(self.number)
        self.shown=row["number"] if row else None
        active=row and row["end"] is None
        self.stop.configure(bg="#6D3046" if active else "#233B5C",state="normal" if active and not self.bridge.stopped.is_set() else "disabled")
        self.title.configure(text=self.bridge.folder.name[:20]+"   /   "+(row["mode"] if row else "等待任务"))
        states=row["states"] if row else dict.fromkeys(NODES,"idle")
        current=row["current"] if row else None
        if row:
            self.timer(row)
        else:
            self.status.configure(text="空闲",fg=MUTED)
        if w<10 or h<10:
            return
        c.delete("all")
        live=row["edges"] if row else []
        last=row.get("last_edge") if row else None
        self.animation=None
        self.cards.configure(text="返回节点详情" if self.showing_cards else "查看协作卡片"+(f'   ·   {len(row["cards"])}' if row and row["cards"] else ""))
        pos=POS[self.view] if self.view!=3 else {k:v for k,v in POS[0].items() if states[k] not in ("idle","next","skip")}
        edges=live if self.view==3 else list(ROUTES[self.view])
        if self.view in (0,1):
            edges += [(a,b) for a,b in live if a in pos and b in pos and (a,b) not in edges
                      and (self.view==0 or "gate" in (a,b))]
        extra=[k for k in states if k not in NODES]
        dynamic=row and (extra or row["mode"]=="单会话" and states["main"]=="idle")
        if dynamic and self.view!=2:
            if row["mode"]=="单会话":
                role=row["route"][2]
                pos={"in":(.15,.24),"server":(.5,.24),role:(.5,.72),"out":(.85,.72),"gate":(.15,.72)}
                edges=[("in","server"),("server",role),(role,"out"),(role,"gate")]
            else:
                pos={"in":(.13,.16),"server":(.38,.16),"main":(.62,.16),"review":(.87,.16),
                     "gate":(.87,.84),"out":(.62,.84)}
                pos.update({k:(.13+i*.235,.50) for i,k in enumerate(extra)})
                chain=["main",*extra,"main"]
                edges=list(ROUTES[0])+list(zip(chain,chain[1:]))
            if self.view==1:
                pos={k:v for k,v in pos.items() if k in ("in","main","review","gate","out") or k==row["route"][2]}
                edges=[e for e in edges if "gate" in e]
            if self.view==3:
                pos={k:v for k,v in pos.items() if states[k] not in ("idle","next","skip")}
                edges=[]
            edges=list(dict.fromkeys((a,b) for a,b in edges+live if a in pos and b in pos))
        if self.view==3 and row and row["mode"]=="审批演练":
            pos={k:v for k,v in {"in":(.155,.5),"gate":(.5,.5),"out":(.845,.5)}.items() if k in pos}
        if not pos:
            c.create_text(w/2,h/2,text="等待第一条任务\n在飞书私聊中发送消息或 /team 问题",justify="center",
                          font=self.font(15),fill=MUTED)
            self.details(None,[],row)
            return
        focus=self.key if self.key in pos else current if current in pos else ("main" if "main" in pos else next(iter(pos)))
        for x in range(u(16),w,u(22)):
            for y in range(u(14),h,u(22)):
                c.create_line(x,y,x+1,y,fill="#DBE5F3")
        pts={k:(x*w,y*h) for k,(x,y) in pos.items()}
        rw,rh=min(u(82),w*(.103 if self.view==2 or dynamic else .116)),min(u(49),h*(.105 if dynamic else .116))
        for a,b in edges:
            x,y=pts[a]
            X,Y=pts[b]
            dx,dy=X-x,Y-y
            actual=(a,b) in live
            moving=active and (a,b)==last and actual
            color=COLOR[states[b]] if moving else MINT if actual else ("#93A7CA" if focus in (a,b) else "#B7C6DD")
            off=u(9) if (b,a) in edges else 0
            # Anchor diagonals to the facing sides rather than clipping the corner of a tile.
            if abs(dx)>rw*1.9 and not (self.view==1 and ("review" in (a,b) or "main" in (a,b))):
                sign=1 if dx>0 else -1
                x1,y1,x2,y2=x+sign*(rw+u(3)),y+off*sign,X-sign*(rw+u(4)),Y+off*sign
                if self.view in (0,3) and {a,b}=={"in","gate"}:
                    lane=h*.085
                    points=[(x,y-rh-u(2)),(x,lane),(X,lane),(X,Y-rh-u(4))]
                else:
                    points=[(x1,y1),((x1+x2)/2,y1),((x1+x2)/2,y2),(x2,y2)]
            else:
                sign=1 if dy>0 else -1
                x1,y1,x2,y2=x-off*sign,y+sign*(rh+u(3)),X-off*sign,Y-sign*(rh+u(4))
                points=[(x1,y1),(x1,(y1+y2)/2),(x2,(y1+y2)/2),(x2,y2)]
            c.create_line(*[v for p in points for v in p],fill=color,smooth="raw",splinesteps=32,
                          width=u(3 if moving else 2),dash=() if actual else (4,4),arrow="last",
                          arrowshape=(u(8),u(10),u(4)))
            if moving:
                self.animation=(c.create_oval(0,0,0,0,fill=color,outline=PANEL,width=u(2)),points)
        for k,(x,y) in pts.items():
            tag="node_"+k
            state=states[k]
            selected=k==focus
            l,t,r,b=x-rw,y-rh,x+rw,y+rh
            hot=state in ("run","wait","busy","fail","stop")
            accent=COLOR[state] if hot else SKY if selected else "#A2DBCE" if state=="done" else "#D2DEEF"
            radius=u(14)
            if hot or selected:
                rounded(c,l-u(4),t-u(4),r+u(4),b+u(4),radius+u(4),
                        "#FFEDCF" if state=="wait" else "#FFE7EB" if state=="fail" else "#DFE9FF",tags=tag)
            else:
                rounded(c,l,t+u(4),r,b+u(4),radius,"#E9EFF8",tags=tag)
            rounded(c,l,t,r,b,radius,PANEL,outline=accent,width=u(2) if selected or hot else 1,tags=tag)
            compact=rw<u(74) or rh<u(42)
            margin=u(9 if compact else 14)
            icon(c,k if k in STYLE else "main",l+margin+u(15),y-rh*.29,self.scale*(.82 if compact else 1),tag)
            c.create_text(l+margin+u(36 if compact else 42),y-rh*.29,text=node_info(k)[0] if len(node_info(k)[0])<=4 else k[:3]+"…",anchor="w",
                          fill=INK,font=self.font(13 if compact else 15,True),tags=tag)
            label="可选审批" if state=="idle" and k=="gate" and not row else "待命" if not row else STATES[state]
            color=COLOR[state]
            cy=y+rh*.48
            c.create_oval(l+margin,cy-u(3),l+margin+u(6),cy+u(3),fill=color,outline="",tags=tag)
            c.create_text(l+margin+u(12),cy,text=label,fill=color,anchor="w",font=self.font(12),tags=tag)
            c.create_text(r-margin,cy,text=STYLE.get(k,STYLE["main"])[2] if k in STYLE else "AG",anchor="e",fill="#8496AF",font=("Consolas",-u(12)),tags=tag)
            c.tag_bind(tag,"<Button-1>",lambda e,k=k:self.select(k))
            c.tag_bind(tag,"<Enter>",lambda e:c.configure(cursor="hand2"))
            c.tag_bind(tag,"<Leave>",lambda e:c.configure(cursor=""))
        self.details(focus,edges,row)

    def animate(self):
        if self.animation and self.win.winfo_ismapped():
            dot,points=self.animation
            t=(monotonic()*.70)%1
            weights=((1-t)**3,3*(1-t)**2*t,3*(1-t)*t*t,t**3)
            x,y=(sum(a*b for a,b in zip(axis,weights)) for axis in zip(*points))
            r=self.u(5)
            self.map.coords(dot,x-r,y-r,x+r,y+r)
        self.win.after(40 if self.animation and self.win.winfo_ismapped() else 240,self.animate)

    def details(self,k,edges,row):
        if self.showing_cards:
            return self.card_details(row)
        self.symbol.delete("all")
        if k:
            icon(self.symbol,k if k in STYLE else "main",self.u(19),self.u(19),self.scale)
        self.caption.configure(text=("节点详情   /   "+STYLE.get(k,STYLE["main"])[2] if k in STYLE else "AG") if k else "节点详情")
        state=row["states"][k] if row and k else "idle"
        self.badge.configure(text=STATES[state] if row and k else "待命",fg=COLOR[state])
        self.name.configure(text=node_info(k)[0] if k else "等待任务")
        box=self.info
        box.configure(state="normal")
        box.delete("1.0","end")
        if k:
            box.insert("end",node_info(k)[1]+"\n")
            for title,items in [("接收自",[a for a,b in edges if b==k]),("交给",[b for a,b in edges if a==k])]:
                if items:
                    box.insert("end",title+"\n","sub")
                    box.insert("end"," · ".join(node_info(i)[0] for i in items)+"\n")
            box.insert("end","最近动态\n","sub")
            events=[e for e in row["events"] if e[1]==k] if row else []
            for stamp,_,note in reversed(events[-5:]):
                box.insert("end",stamp+"  ","time")
                box.insert("end",note+"\n")
            if not events:
                box.insert("end","尚无执行记录" if row else "在飞书发送 /team 加问题，查看两个会话如何交接。")
        else:
            box.insert("end","有任务后，点击节点查看分工、交接关系和进度。")
        box.configure(state="disabled")
