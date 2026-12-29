"""Explicit Feishu shortcuts. Never infer a recipient from free-form prose."""
import re

EXAMPLE = "复核：73 人参加培训，每盒 8 份茶点，每盒 56 元。9 盒够吗？最少买几盒，多少钱？"
def project_menu(suggestion=""):
    return ("① 选已有项目　发「项目列表」，再发「使用项目：P编号」。桌面项目需另绑会话。\n"
            "② 新建独立项目　把下面的名字换成机器人名称，单独发这一行\n新建项目："+(suggestion or "feishu-trial")+
            "\n③ 用默认项目　发「默认项目」回到 feishu-codex。\n"
            "不会迁移旧会话或文件。也可以在本机网页「连接与设置」中选择。")


WELCOME = ("配对成功。发「选择项目」可随时切换。直接提问沿用当前项目。\n\n"+project_menu()+"\n\n"
           "想让两个助手交叉检查？复制下面一行发给我，会使用 Codex 额度。\n"
           + EXAMPLE + "\n\n发「帮助」看当前团队，发「模板」选办公示例。")

ALIASES = {
    "项目列表": "/projects", "默认项目": "/use default",
    "团队": "/agents", "进度": "/status", "交接": "/cards",
    "协作图": "/topology", "停止任务": "/stop", "全部指令": "/help",
}
ROUTES = {"协作": "/team", "复核": "/duo", "桌面协作": "/desktop team", "桌面复核": "/desktop duo",
          "原生协作": "/native"}
# The example is shown on demand. Only the instruction and user input go to Codex.
TEMPLATES = {
    "报销核算": ("按给出的规定逐项核算可报、自付和合计，检查限额。缺少规定就列出待确认项。",
                 "住宿每晚上限450元，余额不能跨晚。两晚分别520元和380元，能报多少？"),
    "通知起草": ("起草一条同事能直接看懂的通知。核对时间、地点、行动要求，缺失信息标为待定。",
                 "周五培训从上午10点改到下午3点，地点仍是301，请大家回复能否参加。"),
    "方案对比": ("列出各方案的总成本、限制和风险，给出有依据的建议，资料不足时列出缺口。",
                 "50人培训，甲场地1800元包设备，乙场地1500元另收设备费400元，容量相同。"),
}
TEMPLATE_MENU = ("办公模板 · 主会话起草，独立复核检查\n复制任意一行，把示例换成自己的材料。\n\n"
                 + "\n\n".join(name+"："+example for name,(_,example) in TEMPLATES.items())
                 + "\n\n会使用 Codex 额度。仅生成文字建议，请自行确认后再办理。")


def guide(project, roles, current, external):
    lines = [f"当前项目 · {project}", "发「选择项目」切换或新建项目。", "直接提问 → "+roles.get(current, "尚未绑定私聊角色")]
    if external:
        lines.append("当前走桌面队列，每个任务需确认。发 /use default 可回专用项目。")
        missing = [label for key,label in (("main","主会话"),("review","独立复核")) if key not in roles]
        if missing:
            lines.append("缺少"+"、".join(missing)+"。先发 /sessions，再按编号绑定。")
    else:
        lines.append("普通提问遇到桌面已加载的空闲会话，确认后由 Windows Codex 回答。")
        lines.append("首次复核自动准备两个会话，无需另建机器人。")
        lines.append("实验功能 · 发「原生协作」看临时分工示例。")
    lines.extend(["", "复核 → 只用主会话和独立复核", EXAMPLE,
                  "", f"协作 → 全员参与（{len(roles)} 人，等同 /team 问题）",
                  "协作：给 15 分钟周会排个议程，检查总时长。",
                  "", "发「模板」看办公示例。任务会使用 Codex 额度。",
                  "团队 · 进度 · 交接 · 协作图 · 停止任务", "发「全部指令」查看进阶用法。"])
    return "\n".join(lines)


def expand(text):
    """Return a canonical task or a local response. Never parse task content twice."""
    if text in ALIASES:
        return ALIASES[text], None
    if text in ("模板", "工作流"):
        return "", TEMPLATE_MENU
    # Require an explicit delimiter. “协作有哪些好处？” remains a normal question.
    match = re.fullmatch(r"([^\s:：]+)\s*[:：]\s*(.*)", text, re.S)
    name, body = match.groups() if match else (text, "")
    if name in ("新建项目","使用项目"):
        if not body.strip():
            return "",project_menu()
        return ("/newproject " if name=="新建项目" else "/use ")+body,None
    if name not in ROUTES and name not in TEMPLATES:
        return text, None
    if not body.strip():
        sample = TEMPLATES[name][1] if name in TEMPLATES else "请核对 9 盒每盒 8 份，够 73 人吗？"
        return "", "还没发起任务。复制下面一行，换成你的问题。\n"+name+"："+sample
    if name in TEMPLATES:
        return "/duo "+TEMPLATES[name][0]+"只做文字分析，不使用工具、不对外发送或提交。\n材料如下\n"+body, None
    return ROUTES[name]+" "+body, None
