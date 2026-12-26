# feishu-codex

在 Windows 上用飞书私聊本机 Codex。每次收到消息时启动 CLI，用同一个会话 ID 续聊。电脑需保持联网，启动窗口需保持打开。使用自己的 ChatGPT 登录和 Codex 额度，无需 Sub2API、独立 API Key 或公网服务器。

## 首次使用

1. 安装 [uv](https://docs.astral.sh/uv/getting-started/installation/) 和 [Codex CLI](https://developers.openai.com/codex/cli/)。在 PowerShell 运行 `codex login`，选择 ChatGPT，随后用 `codex login status` 检查登录状态。确保终端能运行 `uv` 和 `codex`。
2. 登录[飞书开发者后台](https://open.feishu.cn/app)，创建自己的自建应用，添加机器人能力。开通读取单聊消息 `im:message.p2p_msg:readonly` 和以应用身份发送消息 `im:message:send_as_bot`。可用范围仅选自己。
3. 在本地双击 `start.cmd`。首次运行会通过 uv 安装 Python 3.12 和飞书 SDK。按提示输入应用的 App ID 和 App Secret，密钥输入时不显示。不要将密钥发给他人。
4. 保持窗口运行，在飞书后台「事件与回调」选择长连接接收事件，添加「接收消息」`im.message.receive_v1`，保存并发布版本。若后台提示未连接，检查窗口日志、应用凭据和网络。
5. 私聊机器人，先单独发送终端显示的一次性配对码。看到配对成功后发送“记住暗号青山”，再问“暗号是什么？”。重启后需重新配对，同一应用下同一用户会恢复原会话。

## 使用边界

- 仅支持一对一文本，按顺序处理，忽略群聊。每次启动仅首位正确配对者能使用。不要公开配对码或共享机器人。
- 消息会交由本机登录的 Codex 处理。使用只读沙箱，提示模型只做文字问答。只读仍可能允许读取文件，请使用自己的可信账号，避免发送敏感信息。
- 关闭窗口停止服务。关闭后移走本地 `.session-*` 文件可开始新会话，旧对话仍保留在 Codex 历史中。
- 分享仓库时，每位使用者需自行登录并创建自己的机器人。无需复制你的配置或会话。
