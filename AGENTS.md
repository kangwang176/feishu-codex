# Windows 安装与验收

用户要求安装本项目时，先读 README.md。只在此仓库内建立 .venv。已有可用环境时复用。无需 SSH、云服务器、代理配置或 OpenAI API Key。

所有安装和本机运行必须使用专用 Codex 项目 feishu-codex。固定目录为 %USERPROFILE%\Documents\Codex\feishu-codex，父目录有联接时使用解析后的实际路径。使用项目接口按目录复用或登记，禁止以下载目录、源码仓库或其他项目作为飞书工作目录。用 codex app 打开该路径，核对 project/list 和按 projectId 查询的 thread/list。后台登记和用户侧栏可见性分别验证，禁止直接改写 Codex 内部数据库。

1. 优先使用已核验 SHA-256 的 Windows 发布版 EXE，安装包自带 Python 和 SDK。需要从源码构建时，在 Windows 仓库根目录执行 `.\install.cmd`，核对退出码。脚本安装 uv、Python 和飞书 SDK，检查本地 Codex CLI 和登录。缺少 Codex CLI 时优先查找桌面版自带的 codex.exe，已有 npm 时可用 `npm install -g @openai/codex`。需要登录时由用户在自己的终端运行 `codex login`。修复后重跑自检，运行 build.cmd 打包。
2. 用户同意使用订阅额度测试时运行 `.\.venv\Scripts\python.exe -X utf8 bot.py --smoke`。这只验证 Codex，不能证明飞书已经连通。
3. 在用户指定的飞书身份下，按照 README.md 为其自己的应用配置机器人和两项消息权限。启用图形拓扑时一并开通应用身份 im:resource。先核对是否已有同名应用。不要改动其他机器人、扩大到全员或用仓库作者的应用。
4. 打开 FeishuCodex.exe，让用户在图形窗口自行输入应用凭据，配对成功后应用使用 Windows DPAPI 保存。不要同时运行 start.cmd。不要在聊天、命令参数、录屏、日志、提交或配置文件中收集 App Secret 和配对码。不要在已有实例运行时重复启动。
5. 长连接建立后保存消息事件和 card.action.trigger 回调，再发布。按 README 验收配对、重启续聊、/card 拒绝与允许、/team 双会话、/status、停止和历史查看。已有绑定直接复用。分别报告实测结果，标明未验证项。
6. 在「流水线拓扑」打开「实时任务」，核对 /team 依次经过主会话和独立复核、普通消息跳过复核、/card 只经过演练和回传。确认 /status 显示同一任务进度。
7. 核对 /cards 有初稿与反向复核记录。用 /team! 验收拒绝与确认，确保方案卡不会授权命令。线上点击和模拟回调分开报告。已有会话时先查所属项目，避免因同目录重复登记而跨项目。
8. 固定主会话和独立复核的编号。占用时仅等待重试，缺失时停止，不自动分支或重建。归档前以当前绑定的两个编号为准，不按名称批量处理。
9. /model 只修改绑定用户选择的角色。用 /status 核对下一项任务的配置，不擅自更换用户模型。设置卡实测与离线模拟分开报告。
10. 在主窗口进入「流水线拓扑」，点节点并切换交接记录，按 Esc 返回。私聊发送 /topology，再用 /card 验证原卡图片和状态刷新和一次性审批，核对旧任务的停止按钮不能影响新任务。
