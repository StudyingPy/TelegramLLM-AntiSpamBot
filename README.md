# Telegram LLM Anti-Spam Bot

一个面向 Telegram 群组的反广告机器人。当前已落地 Phase 0-5 的核心链路：

- Bot API 接入与消息监听
- SQLite 持久层和基础 migration
- 三处链接载体解析：正文 URL、`text_link`、`link_preview_options.url`
- 正文归一化、内容 hash、句式骨架 hash、SimHash
- 本地硬规则：纯标点正文 + 预览卡、命中指纹、明显广告 bio、联系方式叠加加群/收钱/色情等硬信号
- 广告 bot 调用追责：用户仅发送一个或多个 `@...bot`，被调用 bot 随后判为广告后，用户再次发送任意纯 `@bot` 消息会被直接封禁，并清理其全部已记录的纯 `@bot` 消息
- 按钮投票处置链路，含最低票数、投票改票、超时默认放行（默认 24 小时）；确认广告后会清理关联广告消息和投票消息。投票超时后消息上会挂出“前往私聊补审”按钮，管理员点击即可进入私聊复审，补充封禁或维持放行
- NewAPI/LLM 判定层：OpenAI-compatible chat completions，结构化 JSON，支持多 API/key fallback，85% 自动封禁阈值，超时降级
- 指纹/信用闭环：LLM 判广告沉淀中权重指纹，投票确认升权，投票放行降权
- OG 抓取：短正文 + `link_preview_options.url` 时安全抓取 OG 标题/描述补给 LLM
- 用户资料上下文：读取 username/昵称，best-effort 读取并缓存 bio，作为 LLM 弱信号
- 个人频道交叉验证：群消息出现招募、按日高额收益、码商等引流话术时，实时读取资料页个人频道最近消息并交给 LLM 综合判断
- 重复招揽检测：同群 6 小时内同账号 3 次、或 3 个不同账号发布相同短招揽文案，结合当前账号自己的资料引流证据处置；支持已验证抽奖通知的口令保护，详见 [规则设计](docs/repeated-recruitment.md)
- 可选视觉审核：还原自定义emoji拼图排版、提取TGS/WebM/GIF/MP4动画帧，分别标注头像、状态图标和正文；支持影子模式与直接按现有封禁/投票门槛处置，代码默认关闭。安装与配置见 [视觉模块](docs/visual-moderation.md#已实现的模块与启用方式)

## 快速开始

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
Copy-Item .env.example .env
```

编辑 `.env`：

```env
TELEGRAM_BOT_TOKEN=123456:your-token
DATABASE_PATH=data/bot.db
WHITELIST_DOMAINS=github.com,python.org
NEWAPI_BASE_URL=https://your-newapi-host
NEWAPI_API_KEY=your-api-key
NEWAPI_MODEL=gpt-5.4
```

`NEWAPI_BASE_URL` 和 `NEWAPI_API_KEY` 留空时，机器人会自动降级成纯本地规则模式。
如果要配置多个 fallback，可以使用逗号分隔的复数变量：

```env
NEWAPI_BASE_URLS=https://api-a.example,https://api-b.example
NEWAPI_API_KEYS=key-a,key-b
NEWAPI_MODELS=gpt-5.4,gpt-4.1-mini
```

URL、key、model 会按位置配对；只有一个 key 或 model 时会复用于所有 URL。旧的
`NEWAPI_BASE_URL`、`NEWAPI_API_KEY`、`NEWAPI_MODEL` 仍然兼容，也可以直接写逗号分隔值。

对“正文只有标点但挂广告预览卡”的样本，机器人会独立读取
`message.link_preview_options.url`，并在 SSRF 护栏下抓取 OG 文案作为规则和 LLM
上下文。若 OG 或正文里出现联系方式叠加拿码、收钱、色情、博彩等硬信号，观察期用户
可由本地规则处置；获得老用户保护后必须先交给 LLM。

`几百`、`几千` 不作为广告硬关键词。正文达到 `LONG_MESSAGE_LLM_MIN_CHARS`
（默认 500 个非空白、非零宽字符）且命中本地封禁或投票规则时，必须先交给 LLM，
包括正文/OG 硬规则、资料广告、指纹及重复消息规则。模型判正常则放行，判广告则按
现有阈值封禁或投票；LLM 未配置或调用失败时保留消息并记录待审。观察期用户的短消息
沿用本地规则。

用户信誉按群记录，初始 50 分，范围 0–100。模型判正常且最终放行的新消息 +2，人工
放行 +8，人工确认广告通常 -35。观察满 72 小时、积累 30 条模型确认正常的新消息、
信誉达到 80 分后，用户获得保护：指纹及正文/OG/资料硬规则均先交给 LLM，正常直接放行，
广告达到 70% 时进入投票，模型失败只待审。正常消息计数与 +2 奖励分开、按消息 ID 去重；
编辑及入群服务消息不计。重新入群重置观察期；历史用户使用首次见到时间和可核实的正常
奖励记录回填，保留原有信誉。相关配置为 `NEW_USER_OBSERVATION_HOURS` 和
`TRUSTED_NORMAL_MESSAGE_MIN_COUNT`。人工封禁和已确认广告 Bot 的重复调用处置保留。

为防“简介引流 + 水聊”账号刷信誉，模型判正常的消息还须同时满足以下条件才计入正常消息并 +2：
至少 5 个字母/数字/汉字（`REPUTATION_CREDIT_MIN_CHARS`）、与本人最近消息去掉数字后的文本不重复、
本人没有进行中的投票、24 小时内计入不超过 10 条（`REPUTATION_CREDIT_DAILY_LIMIT`）。
不满足时照常放行，只是不加分，日志记 `reputation_credit_skipped`。
资料广告词匹配前先还原常见形近字/繁体字（如“玳筏”→代发）。同一用户已有进行中的资料广告投票时，
后续“仅资料广告”命中记为 `profile_ad_vote_pending`，不再新开投票，也不重复通知管理员。

全局管理员、群主、群管理员及本群匿名管理员的发言免审。管理员邀请新成员仍审核被邀请者。
身份缓存 5 分钟，角色更新后失效；查询失败不执行可能误伤管理员的处罚。

指纹质量扫描默认每 24 小时运行一次，上线首次启动即运行，每轮最多 1000 条、每批 10 条，
优先新增和人工误判，再轮查旧库。复用现有 LLM 网关，停用建议置信度达到 90% 后交给人工。
每日新增建议汇总只发送给 `FINGERPRINT_REVIEW_USER_ID`（默认且本部署指定为 `5439265612`）。
该用户在私聊发送 `/fingerprints` 或点击汇总入口，可查看原文、模型理由和至多 3 条受限样本，
选择“停用”“保留”，以及恢复已停用指纹。其他用户不能操作；停用不会丢失记录，也不会被
模型重新学习自动恢复。扫描和通知失败可重试，进度持久化；同一未决或已人工保留的相同证据
不重复催审。可通过 `.env.example` 中的 `FINGERPRINT_AUDIT_*` 配置调整扫描预算或停用后台任务。
私聊发送 `/fingerprint_library` 可直接分页浏览指纹，进入详情后确认删除；`/fingerprints` 页面
也提供相同入口。模型返回的 `signal_phrases` 只有在原始群消息或 OG 预览中确实出现时才会
沉淀为短语指纹，历史迁移会清理无法找到原文锚点的旧短语。

指纹匹配本身只计命中次数；模型确认广告后才加权。人工放行会对实际命中的短语指纹进行
幂等降权，历史遗漏一次性补记；投票超时不作为人工正常证据。

用户资料会进入 LLM 上下文。群消息自带的 `username`、`first_name`、`last_name`
会稳定读取；`bio` 只有 Bot API 对该用户可见时才会读取成功，失败会静默跳过并
继续按消息内容判断。可疑 bio 单独交给模型；Bio 与广告化昵称/用户名相互印证时，
可触发资料硬规则，但老用户保护仍优先要求模型复核。

账号可能先用正常资料进群、之后再挂广告频道。为避免 7 天 bio 缓存形成绕过，个人频道
不会随入群资料缓存；只有群消息本身出现引流迹象时，机器人实时调用
`getUserPersonalChatMessages` 读取最近 3 条文字/说明。普通消息不会触发这次查询，仅有个人
频道也不会处罚；群消息与频道内容同时呈现招募、结算、按日高收益、码商等广告语境时，
会由 LLM 综合判定。达到现有 85% 广告阈值时自动清理并封禁，70%–85% 时进入撤回投票；
LLM 判定正常则放行。

全局白名单里的用户完全跳过审核，适合放行 nmBot / 客服酱这类友好机器人。除了
`WHITELISTED_USER_IDS` 环境变量和 `antispam-admin whitelist-user` CLI，**全局管理员**
（`ADMIN_USER_IDS`）还可以直接在与 bot 的对话或群里用命令管理，群管理员无权使用：

- `/whitelist <user_id> [备注]`：加入全局白名单；也可以直接回复某人的消息 `/whitelist [备注]`，
  自动取被回复者的 ID（省去手动查 user_id）。
- `/unwhitelist <user_id>`：从白名单表移出（环境变量配置的 ID 不受影响）。
- `/list_whitelist`：查看当前白名单（环境变量 + 数据库表）。

初始化数据库：

```powershell
antispam-admin init-db
```

启动机器人：

```powershell
antispam-bot
```

机器人需要在目标群组拥有删除消息权限；如果要自动封禁，还需要封禁/限制成员权限。

## 指纹复核台（Telegram Mini App）

复核台把 `/fingerprints` 与 `/fingerprint_library` 的功能搬进一个网页：待复核 / 已保留 /
已停用 / 指纹库四个视图，支持搜索和筛选、查看证据样本、逐条或勾选批量停用 / 保留 / 恢复，
以及二次确认后删除指纹。原有私聊按钮流程保持不变，可以并行使用。

默认关闭。启用方式：

```env
WEBUI_ENABLED=true
WEBUI_HOST=127.0.0.1
WEBUI_PORT=8088
WEBUI_PUBLIC_URL=https://review.example.com/
```

机器人进程内会监听 `WEBUI_HOST:WEBUI_PORT`（纯 HTTP），需要由 Caddy / nginx 等反向代理提供
HTTPS 并转发到该端口；Telegram 只会打开 `https://` 地址。配置 `WEBUI_PUBLIC_URL` 后，复核人
私聊的菜单按钮、`/fingerprints`、`/fingerprint_library` 和每日摘要都会出现“打开复核台”按钮。
只有 `FINGERPRINT_REVIEW_USER_ID` 能登录，服务端校验 Telegram 签名的 `initData`。
部署、接口和安全说明见 [WEBUI_IMPLEMENTATION_NOTE.md](WEBUI_IMPLEMENTATION_NOTE.md)。

## Linux 一键部署

在 VPS 上可以用 GitHub 仓库部署 systemd 服务。仓库是私有仓库时，推荐先把
`deploy/install.sh` 上传到服务器，然后执行：

```bash
sudo bash install.sh
```

脚本会交互式生成 `.env`、创建应用用户、安装虚拟环境、初始化 SQLite，并启用
`telegram-llm-antispam-bot.service`。默认会创建专用系统用户 `antispambot`，
并在 `/var/lib/telegram-llm-antispam-bot/.ssh/deploy_key` 生成 SSH deploy key；
脚本会打印公钥并暂停，等你把它添加到 GitHub 仓库的只读 Deploy key 后再继续拉取。

如果你用 GitHub token 下载私有仓库里的安装脚本，也可以这样启动：

```bash
curl -fsSL \
  -H "Authorization: Bearer $GITHUB_TOKEN" \
  https://raw.githubusercontent.com/StudyingPy/TelegramLLM-AntiSpamBot/main/deploy/install.sh \
  | sudo bash
```

可用环境变量覆盖默认值：

```bash
APP_DIR=/opt/telegram-llm-antispam-bot \
APP_USER=antispambot \
BRANCH=main \
REPO_URL=git@github.com:StudyingPy/TelegramLLM-AntiSpamBot.git \
SERVICE_NAME=telegram-llm-antispam-bot \
sudo -E bash deploy/install.sh
```

已有部署可以使用更新模式：

```bash
sudo bash /opt/telegram-llm-antispam-bot/deploy/install.sh update
```

更新模式会拉取最新代码、保留现有 `.env`、重写 systemd service、运行数据库迁移并
重启服务；如果 `pyproject.toml` 依赖指纹没有变化，会跳过虚拟环境和 Python 包重装。
也可以用 `DEPLOY_MODE=update sudo -E bash deploy/install.sh` 指定同样行为。

## 当前阶段边界

Telegram Bot API 删除消息后不能原样恢复到原消息位。当前投票阶段默认保留原消息供
管理员判断；投票确认广告、管理员跳过投票或本地强信号封禁时，会删除该用户仍在打开
投票中的广告消息、bot 投票消息和当前命中消息，并发送一条 2 分钟后自动删除的群内
处理总结。投票“放行”会记录为假阳性并恢复用户信用。

投票默认存活 24 小时（`VOTE_TIMEOUT_SECONDS`），给管理员充足的处置窗口。超时后消息
默认放行，但 bot 会把群内投票消息改写为超时提示，并挂出“前往私聊补审”按钮。管理员
点击后会通过 `t.me/<bot>?start=review_<会话ID>` 深链接进入私聊，bot 校验点击者确实
是该群管理员后，展示复审卡片和“确认封禁 / 维持放行”按钮：确认封禁会补删原消息与投票
消息并封禁用户，维持放行则记录管理员决定并撤下补审按钮。

复审卡片会带上与全局管理通知一致的完整详情（原文、用户资料、bio、OG、LLM 判定、
链接），这份详情在投票创建时就缓存在会话上，因此不依赖是否配置了管理通知；升级前
创建的旧会话没有缓存时，会退回到 action_log 里的正文快照。

这条超时提示消息（含补审按钮）会在 `VOTE_EXPIRED_MESSAGE_TTL_SECONDS`（默认 21600 秒 /
6 小时）后自动从群里删除。删除后补审的群内入口也随之消失，即补审窗口 = 该时长。
（best-effort 定时删除，bot 在此期间重启会丢失未触发的删除任务，消息残留。）

如果嫌疑人在投票期间被其他管理员或其他机器人封禁（收到 `chat_member` 的 `kicked`
更新，且执行者不是本 bot），bot 会把该用户所有进行中的投票关为 `external_banned`，
删除原消息与投票消息，不发处理摘要、不写学习反馈。另有每 10 分钟一次的成员状态巡检兜底
漏掉的更新。Bot API 不推送“消息被删除”事件，因此别的机器人只删消息、不封人时无法感知。
