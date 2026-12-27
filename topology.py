"""Local desktop topology. All Tk work happens on the GUI thread."""
import math
import tkinter as tk
from tkinter import ttk
from time import monotonic
from pipeline import NODES, STATES

BG, PANEL, LINE, INK, MUTED = "#0C1625","#132237","#2A3C54","#ECF4FE","#A0B5CC"
MINT, SKY, GOLD, RED = "#62E4C3","#7DBEFF","#F9C573","#FF908E"
COLOR = dict(idle="#8498B3", next=MUTED, run=SKY, wait=GOLD, done=MINT, fail=RED, stop=GOLD, skip="#8498B3")
VIEWS = ("任务交付","审批链路","平台支持","实时任务")
ROUTES = (
    (("in","server"),("server","main"),("main","review"),("review","main"),("review","out"),("main","out")),
    (("main","gate"),("review","gate"),("in","gate"),("gate","out")),
    (("in","server"),("server","main"),("server","review"),("main","out"),("review","out")),
)
POS = (
    dict(server=(.14,.28),main=(.46,.28),review=(.84,.28),out=(.84,.74),gate=(.46,.74),**{"in":(.14,.74)}),
    dict(main=(.18,.21),review=(.82,.21),gate=(.5,.52),out=(.82,.81),**{"in":(.18,.81)}),
    dict(server=(.36,.5),main=(.63,.24),review=(.63,.76),out=(.88,.5),**{"in":(.12,.5)}),
)
HELP = ("双向箭头表示发出草稿、返回意见。虚线代表可选路径。",
        "主会话和复核均可请求审批。/card 单独演练，不执行命令。",
        "两条会话共用本机服务和项目目录。此图表示依赖关系。",
        "只展示本次任务实际经过的节点和连线。选择节点可查看交接记录。")


class Topology:
    def __init__(self, parent, bridge):
        self.bridge = bridge
        self.win = w = tk.Toplevel(parent)
        w.title("流水线拓扑  ·  Feishu Codex")
        w.configure(bg=BG)
        self.scale = min(w.winfo_fpixels("1i")/96, w.winfo_screenwidth()/1040, w.winfo_screenheight()/720)
        u = self.u
        w.minsize(u(924),u(540))
        w.geometry(f"{u(1020)}x{u(616)}")
        self.view, self.key, self.number = 0,None,None
        self.trace = bridge.flow
        self.cache = None
        top = tk.Frame(w,bg=BG,padx=u(22),pady=u(16))
        top.pack(fill="x")
        self.label(top,"◈   流水线拓扑",20,INK,True).pack(side="left")
        self.title=self.label(top,"",13,MUTED)
        self.title.pack(side="left",padx=u(18))
        self.stop=tk.Button(top,text="停止任务",command=self.stop_task,bg=PANEL,fg=RED,
            activebackground=LINE,activeforeground=INK,disabledforeground="#7589A3",relief="flat",
            font=self.font(13),bd=0,padx=u(12),pady=u(6),cursor="hand2")
        self.stop.pack(side="right")
        self.pick=ttk.Combobox(top,state="readonly",width=23,font=self.font(13))
        self.pick.pack(side="right",padx=u(10))
        self.pick.bind("<<ComboboxSelected>>",self.choose)
        bar=tk.Frame(w,bg=BG,padx=u(22))
        bar.pack(fill="x")
        self.buttons=[]
        for i,name in enumerate(VIEWS):
            b=tk.Button(bar,text=name,command=lambda i=i:self.switch(i),font=self.font(14,True),
                        bd=0,relief="flat",padx=u(17),pady=u(8),cursor="hand2",
                        activebackground=LINE,activeforeground=INK)
            b.pack(side="left",padx=(0,u(6)))
            self.buttons.append(b)
        self.status=self.label(bar,"",14,MINT,True)
        self.status.pack(side="right")
        self.hint=self.label(w,"",13,MUTED)
        self.hint.pack(fill="x",padx=u(22),pady=u(12))
        foot=tk.Frame(w,bg=BG,padx=u(22),pady=u(12))
        foot.pack(side="bottom",fill="x")
        for name,color in [("进行中",SKY),("待批准",GOLD),("完成",MINT),("失败",RED)]:
            self.label(foot,"●  "+name,12,color).pack(side="left",padx=(0,u(16)))
        tk.Button(foot,text="查看协作卡片",command=self.show_cards,relief="flat",bg=PANEL,
                  fg=MINT,bd=0,font=self.font(13,True),cursor="hand2",padx=u(12),pady=u(5)).pack(side="right")
        main=tk.Frame(w,bg=BG,padx=u(22))
        main.pack(fill="both",expand=True)
        side=tk.Frame(main,bg=PANEL,width=u(276),padx=u(17),pady=u(17))
        side.pack(side="right",fill="y",padx=(u(12),0))
        side.pack_propagate(False)
        self.name=self.label(side,"",18,INK,True)
        self.name.pack(fill="x")
        self.info=tk.Text(side,bg=PANEL,fg=INK,bd=0,highlightthickness=0,wrap="char",
                          font=self.font(13),spacing2=u(3),spacing3=u(5),cursor="arrow")
        self.info.pack(fill="both",expand=True,pady=(u(10),0))
        self.info.tag_configure("sub",foreground=MUTED,font=self.font(12,True),spacing1=u(7))
        self.info.tag_configure("time",foreground=MINT)
        self.map = tk.Canvas(main,bg="#0F1D30",highlightthickness=1,highlightbackground=LINE,width=1,height=1)
        self.map.pack(fill="both",expand=True)
        self.map.bind("<Configure>",lambda e:self.draw())
        self.switch(0)
        self.tick()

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
            b.configure(bg="#163E43" if i==n else PANEL,fg=MINT if i==n else MUTED)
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
        row=self.trace.read(self.number)
        if not row or not row["cards"]:
            from tkinter import messagebox
            messagebox.showinfo("协作卡片","这条任务还没有卡片交接。请在飞书发送 /team 问题。",parent=self.win)
            return
        window=tk.Toplevel(self.win)
        window.configure(bg=BG,padx=self.u(20),pady=self.u(16))
        window.title(f'协作卡片 · 任务 #{row["number"]}')
        self.label(window,f'任务 #{row["number"]}  ·  交接记录',17,INK,True).pack(anchor="w")
        for stamp,route,label in row["cards"]:
            band=tk.Frame(window,bg=PANEL,padx=self.u(15),pady=self.u(12))
            band.pack(fill="x",pady=(self.u(10),0))
            self.label(band,stamp,12,MUTED).pack(side="left")
            self.label(band,route,14,INK).pack(side="left",padx=self.u(20))
            self.label(band,label,14,GOLD if label in ("退回修改","请本人决定") else MINT,True).pack(side="right")
        self.label(window,"当前快照 · 完整内容请在助手的聊天记录中查看",12,MUTED).pack(anchor="w",pady=(self.u(12),0))

    def tick(self):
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
        if row!=self.last or (row and row["end"] is None):
            self.draw()
        self.win.after(600,self.tick)

    def select(self,k):
        self.key=None if self.key==k else k
        self.draw()

    def draw(self, viewport=None):
        c,u=self.map,self.u
        w,h=viewport or (c.winfo_width(),c.winfo_height())
        row=self.last=self.trace.read(self.number)
        self.shown=row["number"] if row else None
        active=row and row["end"] is None
        self.stop.configure(state="normal" if active and not self.bridge.stopped.is_set() else "disabled")
        self.title.configure(text=self.bridge.folder.name[:20]+"   /   "+(row["mode"] if row else "等待任务"))
        states=row["states"] if row else dict.fromkeys(NODES,"idle")
        current=row["current"] if row else None
        if row:
            seconds=int((row["end"] or monotonic())-row["start"])
            state=states[current]
            self.status.configure(text=f'#{self.shown}    {STATES[state]}    {seconds//60:02}:{seconds%60:02}',fg=COLOR[state])
        else:
            self.status.configure(text="空闲",fg=MUTED)
        if w<10 or h<10:
            return
        c.delete("all")
        live=row["edges"] if row else []
        if self.view==3:
            pos={k:v for k,v in POS[0].items() if states[k] not in ("idle","next","skip")}
            edges=live
        else:
            pos=POS[self.view]
            edges=ROUTES[self.view]
        if not pos:
            c.create_text(w/2,h/2,text="暂无任务\n在飞书私聊中发送消息或 /team 问题",justify="center",
                          font=self.font(15),fill=MUTED)
            self.details(None,[],row)
            return
        focus=self.key if self.key in pos else current if current in pos else next(iter(pos))
        pts={k:(x*w,y*h) for k,(x,y) in pos.items()}
        for x in range(u(15),w,u(24)):
            for y in range(u(15),h,u(24)):
                c.create_line(x,y,x+1,y,fill="#28394D")
        rw,rh=min(u(68),w*.103),u(39)
        for a,b in edges:
            x,y=pts[a]; X,Y=pts[b]
            dx,dy=X-x,Y-y
            f=1/max(abs(dx)/(rw+u(5)),abs(dy)/(rh+u(5)))
            actual=(a,b) in live
            color=(SKY if active and b==current else MINT) if actual else ("#627D9E" if focus in (a,b) else "#39516D")
            # Separate outbound and returning approvals on the same edge.
            off=u(7) if (b,a) in edges else 0
            ox,oy=-off*dy/math.hypot(dx,dy),off*dx/math.hypot(dx,dy)
            c.create_line(x+dx*f+ox,y+dy*f+oy,X-dx*f+ox,Y-dy*f+oy,fill=color,
                          width=u(2) if actual else 1,dash=() if actual else (5,4),arrow="last",
                          arrowshape=(u(9),u(11),u(4)))
        for k,(x,y) in pts.items():
            tag="node_"+k
            state=states[k]
            color=COLOR[state]
            selected=k==focus
            l,t,r,b=x-rw,y-rh,x+rw,y+rh
            d=u(12)
            edge=MINT if selected else color if state in ("run","wait","fail") else LINE
            c.create_polygon(l+d,t,r-d,t,r,t,r,t+d,r,b-d,r,b,r-d,b,l+d,b,l,b,l,b-d,l,t+d,l,t,
                             smooth=True,fill="#173540" if selected else PANEL,outline=edge,
                             width=u(2) if selected else 1,tags=tag)
            c.create_text(x,y-u(12),text=NODES[k][0],fill=INK,font=self.font(15,True),tags=tag)
            c.create_text(x,y+u(14),text="●  "+STATES[state],fill=color,font=self.font(12),tags=tag)
            c.tag_bind(tag,"<Button-1>",lambda e,k=k:self.select(k))
            c.tag_bind(tag,"<Enter>",lambda e:c.configure(cursor="hand2"))
            c.tag_bind(tag,"<Leave>",lambda e:c.configure(cursor=""))
        self.details(focus,edges,row)

    def details(self,k,edges,row):
        self.name.configure(text=NODES[k][0] if k else "节点详情")
        box=self.info
        box.configure(state="normal")
        box.delete("1.0","end")
        if k:
            box.insert("end",NODES[k][1]+"\n")
            for title,items in [("接收自",[a for a,b in edges if b==k]),("交给",[b for a,b in edges if a==k])]:
                if items:
                    box.insert("end",title+"\n","sub")
                    box.insert("end"," · ".join(NODES[i][0] for i in items)+"\n")
            box.insert("end","最近动态\n","sub")
            events=[e for e in row["events"] if e[1]==k] if row else []
            for stamp,_,note in reversed(events[-5:]):
                box.insert("end",stamp+"  ","time")
                box.insert("end",note+"\n")
            if not events:
                box.insert("end","尚无执行记录")
        else:
            box.insert("end","有任务后，点击节点查看分工、交接关系和进度。")
        box.configure(state="disabled")
