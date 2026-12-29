[Harness Deck](../README.md)　/　命令行

# hd 命令行参考

[命令速查](#命令速查) · [会话状态](#会话状态) · [等待事件](#等待事件) · [核对回复](#核对回复) · [退出码](#退出码)

`hd` 和 `hdeck` 指向同一入口。运行 `hd --help` 查看命令清单，运行 `hd wait --help` 查看某个命令的参数。写脚本时建议用 `--json` 读取结果。

## 跟进两个会话

假设要检查一个项目的安装说明。把下面的命令放在同一项目目录执行，先在原生客户端完成登录和目录授权。示例会向模型发两条任务。

```sh
hd new codex install --task '只读核对 README 里的安装步骤，找出缺少的依赖。' --json
hd new codex keys --task '只读对照源码，查一下 README 里的快捷键。' --json
hd inspect --json
hd wait --any --timeout 30 --json
```

如果 `keys` 先停下来，可能看到这样的返回值。`rev` 是当时的画面版本，每次以实际输出为准。

```json
[{"id":"keys","event":"idle","rev":"28afa30e7a11","state_source":"native"}]
```

```sh
hd result keys --json
hd wait --any --timeout 30 --json
```

项目事件会自动去重，可继续 `wait --any`。只关心两个窗口用 `hd wait install keys --any` 或 `hd wait install keys --events`。条件等待 `hd wait install keys --any --until-idle` 会重复报告已经空闲的窗口。

## 命令速查

| 用途 | 命令 |
| --- | --- |
| 检查程序路径 | `hd doctor` |
| 在当前终端或新的 Ghostty 窗口打开列表 | `hd`、`hd tui`、`hd open` |
| 列出当前目录的会话 | `hd list --json` |
| 选中会话预览或直接聚焦输入区 | `hd view ID`、`hd take ID` |
| 新建会话或恢复原生历史 | [`hd new`、`hd history`](#创建和恢复) |
| 查看画面、状态和草稿 | [`hd read`](#读取终端) |
| 等待一个或多个会话 | [`hd wait`](#等待事件) |
| 读取本轮回复或回看上轮 | [`hd result`](#核对回复) |
| 发消息、按键或中断 | [`hd send`、`hd key`、`hd interrupt`](#发送和打断) |
| 项目概况、原生问答、菜单 | [`hd inspect`、`choose`、`answer`、`menu`、`back`](#主控问答) |
| 运行中补充、排队、暂存 | [`hd steer`、`queue`、`draft`](#发送和打断) |
| 失败重试、恢复已退出窗口 | [`hd retry`、`reopen`](#发送和打断) |
| 操作原生终端 | [`hd key`、`type`、`paste`、`mouse`、`resize`](#操作原生终端) |
| 结束会话并移除登记 | [`hd close ID --yes`](#结束会话) |

## 创建和恢复

```sh
hd new codex review --title '独立复核' --json
hd history codex --cwd "$PWD" -n 12 --json
```

- **客户端**可选 `claude`、`codex`、`opencode`、`agy`。默认模型和权限取自客户端。Claude Code、Codex 和 Antigravity 可传 `--model 模型ID`。OpenCode 在原生界面选模型。
- **会话 ID** 可以省略。自定义 ID 长 1 到 56 位，可含英文字母、数字、`_` 和 `-`，首位须为字母或数字。在不区分大小写的磁盘上，`Demo` 和 `demo` 不能同时登记。
- **目录**由执行 `hd` 时的实际路径决定。`--cwd ./src` 只设定子进程的工作目录。后续仍从创建时的目录操作，跨终端使用时还要保持 [`HDECK_INSTANCE`](../INSTALL.md#配置模型权限和会话) 一致。
- **原生历史**用 `hd history` 查询，默认列出 12 条，最多 100 条。这里的 `id` 是原生对话 ID。用 `hd new codex restored --resume 原生ID` 恢复，`restored` 是新建的 hd 会话 ID。原对话在其他目录时，查询和恢复都指定相同的 `--cwd`。避免在两个进程里同时恢复同一条历史。

### 首条消息有没有发出去

省略 `--task` 就开一个空会话，命令会在客户端启动完成前返回。传入 `--task` 时，hd 会等到能输入再尝试提交。看返回值中的三个字段。

| 字段 | 含义 |
| --- | --- |
| `created` | 已创建并登记终端 |
| `ready` | 观察时输入框看起来可用，已提交首条任务时为 `false` |
| `submitted` | hd 已向客户端提交首条消息 |

启动后遇到审批，`hd new` 可能以退出码 2 返回 `created=true`、`submitted=false` 和 `error`。识别到 Claude Code 或 Antigravity 的目录信任页时，返回 `view=approval`，不粘贴任务。先用 `hd inspect ID` 核对现场，请用户在原生窗口处理。确认消息还没提交后再发，避免重复新建。

```sh
printf '%s\n' '只读核对安装步骤。' | hd new codex setup --task - --json
```

`hd new … --task -` 和 `hd send ID -` 从标准输入读正文，默认去掉末尾一个 LF 或 CRLF。加 `--keep-eol` 保留全部尾换行。CRLF 和 CR 都会转成 LF。内联正文最多 100000 个 UTF-8 字节。空白消息和终端控制字符不能直接输入。

### 传文件和长任务

```sh
hd new codex check --task '按样例检查说明' --file '样例 1.json' --file ./界面.png
hd send check --via-file - < task.md
```

`new`、`send`、`steer`、`queue`、`draft` 都支持重复的 `--file`。按主控工作目录核对文件，发送绝对路径。图片也一样，是否能读由客户端、模型及目录权限决定。不会复制或上传附件。

超过两行，或连同路径超过 480 个 UTF-8 字节的正文默认写进 `/tmp/hdeck-*/task.txt`。OpenCode 的上限更短，超过 196 个 UTF-8 字节或 150 个 UTF-16 码元就会转文件。正文转成路径后还会复核总长度，过长时另写路径清单 `files.json`。`--via-file` 强制写文件，`--inline` 强制直接粘贴。原生客户端可能折叠长粘贴，无法核对时 hd 会停在草稿。

`message_file` 和 `file_list` 给出私有文件的位置。确认未开始粘贴时，hd 会清理本次刚暂存的文件。一旦开始粘贴，即使还没提交，也会保留草稿可能引用的文件。按返回的路径核对，用完后自行清理。作为附件传入的原文件不会被清理。

### 连续派活和转交答复

在同一窗口连续派活，记下每次返回的 `task`。假设 `review` 正在检查安装步骤，`check` 是准备接手的空闲窗口。

```sh
hd queue review '再核对卸载步骤' --json
hd queue review '再查示例中的路径' --json
hd wait review --any --json
hd wait review --task "$install_task" --json
hd send check '复核安装和卸载步骤是否一致' --from review "$install_task" --from review "$remove_task" --json
```

上例的两个变量取自安装、卸载任务各自的提交回执。等两项都有可核对的答复再转交。客户端可能把前两项合成一个回答，也可能在处理新输入时先给出前一项的结果。逐条看 `wait` 返回的事件。

同时向同一窗口调用多个 `queue` 时，每次粘贴和提交仍分别加锁，顺序以实际投递为准。等待原生忙碌信号时，只有同一队列里每次输入都有追加回执，另一个 `queue` 才会继续。出现人工输入、单独按键、草稿、切换目标或未确认的投递，先检查现场。有先后依赖时，等需要的结果回来后再派发。

| 字段 | 怎么用 |
| --- | --- |
| `task` | 当前事件对应的任务。查询指定编号时保留查询的编号 |
| `tasks`、`merged=true` | 同一份原生答复覆盖多个输入。按编号逐项验收，留意漏答 |
| `pending_tasks` | 尚未核对到执行记录的编号。不能据此认定还在原生队列或需要重发 |
| `waiting_for` | 指定等待的任务仍被前面的交互阻塞。按事件上的原问题作答 |
| `restored_tasks`、`paused_tasks` | 中断后已核对到的草稿和保留在原生队列中的输入 |

`new`、`send`、`queue`、`steer`、`draft` 都可重复传 `--from ID TASK`，也可同时传 `--file`。hd 会先核对所有来源，将每份答复原文写进私有的 `/tmp/hdeck-*/result.txt`，通过本机文件路径交给下一位。`sources` 给出来源及 `result_file`。同一合并答复只附一次，`positions` 按输入顺序从 1 开始计数。请在正文里说明要核对哪一项。

来源必须有可核对的 `final` 或 `observed` 正文。任一来源还在进行、被中断、编号失效或归属有歧义，整次转交都会在输入前停止。Antigravity 的 `observed` 可能只有终端保留的尾段。要求逐字完整时，让原会话写文件并直接传路径。

## 主控问答

```sh
hd inspect --json                     # 项目概况
hd wait --any --timeout 30 --json     # 已带题目和选项
hd inspect fix --json                 # 一个窗口的详细现场
hd choose fix JSON                    # 按选项名称，或按显示编号
hd choose check 北京 成都              # 多选题一次给全
hd choose rows 200                    # 选项文字为 200
hd choose rows '#2'                   # 明确选择显示编号 2
hd choose rows '=1'                   # 明确选择文字为 1 的选项
hd answer review 杭州                  # 自定义答案
```

例子中的选择针对不同问题。批量 `inspect` 会保留需要操作的题目和选项。先核对 `question`、`options`、`selected` 和 `checked`。`choose` 会按当前高亮移动，逐步核对题目和选项。`--mark` 只定位或勾选。Codex 的待答题会自动展开。普通选项如 `Other cities` 直接用 `choose`。`custom` 标出已识别的自填入口，`answer` 可填入文字，也可回复已回到空闲聊天框的问题。多页表单逐题处理，返回汇总页时核对后再 `hd key ID Enter`。题目、任务、焦点或人工输入变化时重新 `inspect`，别照抄旧编号。

`hd menu ID model` 打开模型选择，`effort` 定位推理强度，`mode` 定位计划模式或代理选择，`new` 定位本窗口新对话，`sessions` 和 `resume` 查原生历史，`commands` 查命令，`context` 和 `status` 查客户端信息。会直接切换计划模式或清空对话的命令默认只定位，显式 `--apply` 才提交。`hd back ID` 退一层。客户端没有对应项时停下。Claude 显示仅本会话快捷键时 `choose` 优先使用它。其他客户端可能保存默认值，查看时只导航、退出。

OpenCode 的 `context` 和 Antigravity 的 `status` 直接读取现有状态栏，返回 `feedback=read`，无需再 `back`。前者单独取上下文用量，忽略相邻的缓存命中率。后者不会执行会改变显示偏好的 `/statusline`。

数字既可指编号，也可指选项文字。两种解释指向不同选项时会停下，显式用 `'#2'` 或 `'=1'` 区分。`back` 的 `returned` 表示退回编辑器 `editor`、上层菜单 `parent`、保留草稿 `draft` 或未确认 `unconfirmed`。只有本观察者从空输入框打开且未经改动的斜杠预览才会自动清除。

先看 `inspect` 的 `view` 和 `next`。识别不足时用 `hd read ID --screen --json` 查看完整终端文字。登录、凭据、授权和危险操作确认交给用户。菜单识别依赖原生界面，即使没有识别出审批也要核对实际含义。

`--screen` 只读当前完整窗格，保留物理行。它不读取历史或写增量快照。每个结果包含以下信息。

| 字段 | 含义 |
| --- | --- |
| `text`、`styles` | 画面正文和每行的样式变化。`[行, 列, SGR]` 从零开始，以终端单元格计数。每行从默认样式开始，空串恢复默认样式。用颜色、反显和正文一起判断选中项 |
| `cursor`、`cols`、`rows` | 光标位置、是否可见和窗格尺寸。左上角坐标是 `(0,0)` |
| `scope` | 窗口、已关联的原生对话、任务、hd 里人的输入和已确认的 Codex 或 OpenCode 请求。用户答复后重读比对，再核对具体问题 |
| `rev` | 单次操作版本。保护目标、输入框、样式、高亮、光标、请求和状态。忽略部分已识别的计时和动画，返回的画面仍保留这些细节 |
| `request` | `form` 表示已识别的 Codex 或 OpenCode 提问。`permission` 包括 OpenCode 权限请求和已识别的 Claude、Antigravity 目录信任页。空值仅表示没有取得这个信号 |
| `bracketed`、`mouse` | 客户端当前是否启用括号粘贴、原生鼠标事件 |

## 操作原生终端

`hd key fix Down` 等单步操作自动取版本、投递、短暂等待重绘并返回新现场。`feedback=redrawn` 说明看到了变化，`unchanged` 表示没有看到变化，`switched` 表示原窗格已切换对话，`ended` 表示进程退出，`interrupted` 表示操作期间目标或输入发生变化，`unknown` 表示回读失败。都不证明模型已经完成。

通常一次只按一个键。原生前缀快捷键可以用 `hd key fix --chord C-x m` 这样的写法一次投递。仅支持 OpenCode 的 `C-x` 加小写字母和 Claude Code 的 `C-x C-s`，要求可核对的空输入框。不会把 `Down Enter` 之类的连续操作合并发出。

以下示例使用可选的严格保护。`$rev` 取自 `inspect` 或 `read --screen` 的 `screen-` 版本，一次输入后失效。省略 `--if-rev` 时，工具会在操作时复核现场，对话框先 `inspect`。

| 示例 | 动作 |
| --- | --- |
| `hd key fix '?' --if-rev "$rev"` | 真实字符键，可能触发帮助。也可用 `C-p`、`M-,`、`S-Left`、`F1` 到 `F24` 等，具体响应取决于客户端和终端键盘协议 |
| `hd type fix 'abc' --if-rev "$rev"` | 直接输入可打印字符，可触发快捷键。输入正文优先用 `paste` |
| `hd paste fix '答复内容' --if-rev "$rev"` | 需要 `bracketed=true`。默认单行，粘贴后停下，不按回车 |
| `hd paste fix - --multiline --if-rev "$rev" < draft.txt` | 输入多行草稿，允许制表符。加 `--keep-eol` 保留管道末尾换行 |
| `hd mouse fix click 12 4 --if-rev "$rev"` | 需要 `mouse=true`。按终端单元格从零数列和行。另有 `middle` 和 `right` |
| `hd mouse fix drag 3 4 --to 9 7 --if-rev "$rev"` | 交给原生界面处理拖动。与 hd 外层拖选复制的作用不同 |
| `hd mouse fix scroll-down 55 18 --count 2 --if-rev "$rev"` | 在指定位置向下滚两次，可换 `scroll-up`。不支持鼠标时用键盘或 `read --history` |
| `hd resize fix 122 38 --if-rev "$rev"` | 固定列数和行数。重新读屏后可用 `hd resize fix --auto --if-rev "$rev"` 恢复自动调整 |

## 读取终端

```sh
hd list --json
hd read review --json
hd read install keys -n 16 --json
hd read review --history 200 -n 80
hd read review --delta --reader lead --json
```

`hd list` 显示标题、ID、客户端、工作目录和状态。`hd read` 的 `text` 默认是最近 24 行，`-n 0` 取消行数限制。`--history N` 额外回看最多 30000 行，能读到的内容取决于原终端的保留量。`--raw` 保留空行和分隔线，合并终端自动折行。

传一个 ID 得到一个 JSON 对象。传多个 ID 得到数组，按参数顺序逐个读取，重复的 ID 只读一次。某项失败时会带上 `id` 和 `error`，其余项照常返回，整条命令退出码为 2。

### 会话状态

列表和分屏里的标签对应 `list`、`read`、`result` 返回的 `state`。

| 界面 | `state` | 含义 |
| --- | --- | --- |
| working | `busy` | 刚提交、正在生成或使用工具 |
| waiting | `attention` | 需要检查提问、授权、登录等交互提示 |
| idle | `idle` | 已确认空闲。新会话欢迎页和中断后回到输入框也可能是此状态 |
| starting | `starting` | 客户端还在启动，或正在等待按键对应的原生事件 |
| error | `error` | 检测到错误，查看原生界面了解原因 |
| unknown | `unknown` | 证据不足，例如还没有关联到原生对话 |
| ended | `ended` | 终端已退出或已不在运行 |

`state_source` 记录依据，取值为原生记录 `native`、提交过程 `submission`、进程或终端模式 `process`、已核对的启动界面 `interface`、证据不足 `none`。运行和完成依靠原生信号。启动时可结合隐藏光标、信任提示、选项和页脚阻止输入，也会等待 Antigravity 的自动登录画面消失。单独出现一条提示文案不能证明状态。

| 客户端 | 关联和状态依据 |
| --- | --- |
| Claude Code | 通过窗格 PID、工作目录和会话 ID 核对会话文件，读取状态和时间戳 |
| Codex | 私有窗格标题只请求 `thread-id`，用项目索引和当前轮次的原生事件追踪运行、完成、中断和错误。旧标题里的状态词会被忽略 |
| OpenCode | 新窗口启动时预分配 `--session`，从 SQLite 消息和结束记录判断状态。原生标签页切换后用窗格标题与项目中的会话记录核对身份。遇到弹窗时查询该会话的表单和权限请求 |
| Antigravity | 通过 macOS 的 `lsof` 核对当前进程打开的会话锁，再读取对应工作区的原生摘要 |

首问前会结合原生会话是否已创建、终端粘贴模式、光标可见性和备用屏幕判断是否就绪。输入草稿后，可以同时看到 `idle`、`draft=true` 和 `ready=false`。手动按 Enter 时只记录时间，等客户端发布新输入后再认定新一轮。原生记录不可用、无法唯一确认对话或旧客户端缺少元数据时，仍可能出现 `unknown`。部分原生弹窗只有终端模式变化，`attention` 表示需要查看现场，无法说明具体原因。

草稿保护、光标导航、回复文本提取和显式的 `wait --until` 仍会读取界面。这些功能独立于会话状态。详见[四种客户端的实测](会话状态验收.md)。

`list` 和 `read` 都报告终端是否存活（`alive`）。`read` 还会返回以下观察值。

| 字段 | 用法 |
| --- | --- |
| `active` | 终端最近约两秒有活动。空闲客户端刷新界面也可能为真 |
| `generation` | 生成状态，取 `busy`、`idle`、`ended` 或 `unknown` |
| `busy_seen` | 读屏时曾经观察到本轮的原生运行信号。仅有提交记录时不会置位 |
| `draft` | 检测到草稿为 `true`，无法判断时可能为 `null` |
| `ready` | 此次观察允许尝试输入。实际发送前还会重新检查 |
| `rev` | 对应当时的终端、已识别的对话切换和画面，用于保护下一次输入 |

### 只看变化

`--delta` 与上次增量读取保存的完整快照比较，再按 `-n` 限制显示行数。同一会话默认共享基线。多个观察者分别传 `--reader lead`、`--reader audit` 就能各看各的。观察者名称规则与会话 ID 相同。

- `changed` 表示画面内容有变化，`deleted` 统计删除或替换掉的旧行数。
- `text` 只含新增和替换后的行。如果只有删除，可能出现 `changed=true` 且 `text` 为空。
- `truncated=true` 表示行数超出显示限制。需要上下文时，去掉 `--delta` 和 `--reader`，用 `hd read ID -n 0` 补读。

hd 识别到原生对话切换后会清空旧基线。增量快照可能含对话正文，保存在[当前账号的本地目录](../INSTALL.md#安装脚本写到哪里)。

## 等待事件

`hd wait --any` 观察当前项目，返回首次命中的整批事件。`hd wait fix check --any` 和 `hd wait fix check --events` 都能限定窗口。首次调用可能读到已完成任务。每个观察者只收到一次同一变化，`inspect` 不消费事件。多个主控分别设置 `HDECK_READER`，默认 `lead`。`--reader` 只覆盖本次事件读取。

每个观察者从自己首次等待时所在的一批开始。即使窗口进入了下一批，继续用同一观察者等待也能补收保留范围内的未读结果。先按 `task` 或 `tasks` 销账，再处理当前问题。带 `historical=true` 的旧答复不带当前窗口的操作控件。新观察者要查更早的任务，请指定编号。

- `question`、`menu`、`attention`、`approval` 分别提示提问、菜单、其他交互和需要用户的确认。
- `final` 有本轮原生最终答复。`idle` 只确认空闲，`aborted` 是已识别的中断。`human` 表示有人通过 hd 在窗口输入。如果同一次检查也有答复，先通知人工输入，继续等待可单独收取答复。直接从外部 tmux 输入只能按实际画面变化识别。
- `error`、`issue`、`stalled` 分别表示错误、画面中的异常线索、长时间未见进展。OpenCode 或 Claude Code 出现 `retry_attempt` 表示客户端正在自动重试，保留队列继续等待。模型初始化失败时先检查配置。`--stall 120` 为默认值，0 关闭。耗时工具和动态输出都会影响判断，勿据此自动重发。
- `ended`、`removed`、`replaced`、`unavailable` 需核对目标或历史。`timeout` 退出码为 3。

一个窗口在同一批里可以有多个事件，例如前项 `final` 和后项 `question`。Antigravity 在下一项运行时可以发出上一项的 `observed` 事件，窗口空闲时则用 `idle` 搭配 `phase=observed`。已收到 `idle` 的窗口可能稍后收到补齐的 `final`，预填下一轮草稿也不妨碍收取本轮结果。

`hd wait review --task "$task"` 可以重复查询指定任务的结果，即使同一观察者已收到过。前面的交互阻塞队列时，先返回该交互和 `waiting_for`。遇到 `unconfirmed`，请核对原生记录和产物。等待期间换了对话会收到 `replaced`。找不到编号时会带 `cause=task`。某个指定窗口在开始前已被删除时，事件等待单独返回它的 `removed`，同批其他窗口继续检查。

下面是条件等待。指定窗口后直接用 `hd wait review` 仍按静默等待。带 `--any` 时要明确给出条件，例如原来依赖三秒静默的脚本应写成 `hd wait review --any --idle 3`。


```sh
hd wait install keys --any --until-idle --timeout 30 --json
hd wait review --until 'Tests passed' --timeout 60 --json
hd wait review --idle 3 --timeout 15 --json
```

`wait` 在本机轮询，不调用模型。JSON 结果总是数组，只有一个目标时也是如此。

| 条件 | 可能返回的事件 | 注意事项 |
| --- | --- | --- |
| `--until-idle` | `idle` | 等到客户端确认空闲。`unknown` 时继续等，`--idle` 不影响此模式 |
| `--until 文字` | `match` | 字面匹配可见内容，接回自动折行，保留显式换行。自己的提示词回显也能命中 |
| 不指定上面两项 | `quiet` | 客户端未显示忙碌或启动中，终端已启用粘贴且画面保持稳定。`--idle` 默认 3 秒 |
| 所有模式 | `attention`、`error`、`ended`、`timeout` | 分别检查交互提示、错误、退出或超时 |

`--until`、`--until-idle` 和 `--changed` 三选一。`--after` 可以传入 `send` 返回的 `before`，要求观察到不同的画面版本才报告满足条件。交互、报错和退出仍会提前报告。

只关心变化时，用每个窗口自己的 `rev` 等下一次操作版本变化，普通读屏和 `--screen` 都可用。`--changed` 需要每窗一个基线。单窗可以直接传 `--after "$rev"`。

```sh
hd wait fix check --any --changed --after "fix=$fix_rev" --after "check=$check_rev" --timeout 10 --json
```

命中后会返回 `changed`，或新的 `attention`、`error`、`ended`。同一版的旧空闲和旧提问不会重复唤醒。输入也会改变版本，收到事件后要读屏核对。

默认等所有指定会话。`--any` 会返回首次命中的那轮采样中**所有命中项**，同轮按参数顺序排列，无法据此判断谁实际先完成。默认超时 90 秒。`--timeout 0` 对每个目标立即检查一次。正数超时只接受期限内观测到的事件。

等待从首次观察起跟随原终端和已识别的对话。如果期间移除或更换，返回 `event=ended` 并带 `cause=removed` 或 `cause=replaced`。重新核对 `hd list`，别向同名新会话继续发旧任务。已经记录的事件会保留。开始时就找不到目标会直接报错。

## 核对回复

```sh
hd result review --json
hd result review -n 0
hd result review --previous --json
hd result review --task "$task" -n 0 --json
hd result review --task "$task" --via-file --json
```

`new --task`、`send`、`steer`、`queue` 成功提交普通消息后会给出 `task`。`answer` 在空闲聊天框追问时也返回新编号，填写当前原生表单时沿用原任务。单轮对话可直接用 `result ID`。连续派发时，保留发送返回的编号，用它核对 `wait` 或查询指定结果。`--task` 和 `--previous` 不能一起使用。

登记文件保留输入指纹、时间和可核对的原生编号等信息。开始独立任务时，按完整队列边界保留此前约 64 次输入。当前队列和紧邻的上一整批不会从中截断。旧任务只从本对话可核对的记录取回，编号随对话切换或窗口重建失效。历史缺失或匹配有歧义时，可能没有可单独取回的答复。`historical=true` 时，`state` 仍指窗口此刻的状态。

先看 `phase`。本轮可能还在等答复（`pending`）、已有进展（`progress`）、有最终答复（`final`），也可能出错（`error`）、中断（`aborted`）或暂时无法判断（`unknown`）。只有 `phase=final` 才会标记 `final=true`。交付的代码、文件和测试结果仍需核验。

再看 `source` 和 `text`。hd 按工作目录、会话、消息和提交时间核对原生输入，确认后记住输入身份。按号读取、等待和跨窗转交共用这份对应关系。原生客户端把几条消息合在一起时，各编号指向同一份合答。Codex 同一轮的多段正式答复按发布顺序保留。遇到无法区分的人工插话，hd 会提示归属不明并拒绝导出。**Antigravity 的状态可以来自原生记录，回复文本始终取自屏幕**，因此不能靠等待 `final=true` 收尾。

- 屏幕内容可能混有旧答复或输入回显。遇到 `ambiguous=true` 或 `note`，用 `hd read ID --history 200 -n 80` 补看上下文。
- 默认只取最后 3200 个字符，截断时 `truncated=true`。`-n 0` 取消字符上限，无法找回原生记录和终端都没有保留的内容。长结果可以让会话写到指定文件。
- Antigravity 的 `phase=observed` 表示用原生输入时间、会话和终端回显核对了答复，仍是 `source=screen`、`final=false`。过长时会补读终端历史。被折叠、清除或超出保留行数的文字无法保证找回。
- `--previous` 按原生执行顺序回看当前任务组之前的可核对答复。插话可能排在早先的排队项之前。命中时 `phase=previous`，原生历史或终端记录不足时可能查不到。
- `--via-file` 不按字符数裁剪，将可核对的答复写入 `/tmp/hdeck-*/result.txt`，返回 `result_file` 路径和来源信息，省略 `text`。可直接传给下一位的 `--file`。文件仅当前用户可读写，用完自行清理。文件化不会提高原始来源的可靠性。

## 发送和打断

人和脚本共享同一个输入框。`send` 在空闲时提交。`draft` 核对回显后停在输入框。`steer` 和 `queue` 要求已确认正在生成。

| 客户端 | `steer` 补充当前工作 | `queue` 原生排队 |
| --- | --- | --- |
| Codex | Enter | 有排队提示时按 Tab |
| Claude Code | Enter 后核对本条排队提示，再按 Ctrl+X Ctrl+S | Enter |
| OpenCode | Enter | Ctrl+X Enter |
| Antigravity | Enter 后核对本条排队提示，再按 Alt+M | Enter |

刚发完首条任务就使用 `queue` 或 `steer` 时，hd 会短暂等待客户端确认正在运行，再核对窗口和输入框。投递前拒发只报告 `submitted=false`，不会声称已请求投递。`delivery=queued` 表示已核对排队，`steer_pending` 表示原生界面或收件记录确认插话待处理，`accepted` 表示已见到本条的用户输入记录。`evidence` 标出依据，包括原生记录 `native`、完整队列行 `queue_line` 和结合完整粘贴核对的新队列预览 `queue_preview`。

`queue_requested` 和 `steer_requested` 仅表示发出对应按键。`queued_or_consumed` 表示已按回车但无法确认能单独提前发送。客户端可能在工具运行中吸收排队消息，甚至合并回答。严格依赖上一项时，先核实产物再发送。

连续排队时，给中断和插话指定正在执行的编号。只要该编号已离开当前任务组，或当前归属无法确认，hd 就会停下。原生合答里的任意一个编号都指向整组，中断会影响这组的全部输入。

```sh
hd steer review '也核对合答里第二项的产物' --task "$task" --json
hd interrupt review --task "$task" --json
```

`hd retry ID` 仅在已观察现场、唯一的当前任务和原生失败状态可核对时重发。合答或还有待执行输入时，先核对整组。先确认重复执行不会产生副作用。`hd reopen ID` 只恢复已经退出且能核对历史的会话，无法还原未送出的草稿。

需要严格绑定旧观察时，先运行 `hd read review --json`，核对目标、正文、`ready` 和 `draft`，把本次 `rev` 传给 `--if-rev`。例如，假设这次返回的版本是 `28afa30e7a11`。

```sh
hd send review '只复查刚才提到的第二步。' --if-rev 28afa30e7a11 --json
```

活动任务组或画面变化、原终端被替换或识别到对话切换时，旧版本会被拒绝。重新读屏判断，避免直接重发。`draft=true` 或无法确认草稿状态时先别输入。Claude Code 和 Antigravity 的纯空格草稿有时看起来和空框一样。hd 在发送前可能用 End 探测，发现空格后用 Home 还原并停止发送。

- **追问**　`hd send` 默认拒绝向正在生成、已发现草稿或需要人工确认的会话发送。已观察到本轮任务但无法确认停止时，也会暂停发送。
- **提交**　`send` 和 `new --task` 在粘贴后复查目标、状态、焦点和输入回显。遇到弹窗、长文被折叠或回显难以辨认时，可能返回 `pasted=true, submitted=false`。保留现场，重新读屏，确认无误后单独按键。不要重复粘贴。
- **兼容写法**　`send --queue` 允许在生成时追加输入。Codex 粘贴后显示 `tab to queue` 时用 Tab 排队，仍忙且无法确认快捷键时停在草稿。已空闲或其他客户端用 Enter，行为取决于原生界面。
- **斜杠命令**　`/models` 等本地命令可以打开菜单。hd 等待原生消息确认新轮次。关闭菜单后可以回到原对话。`/new` 等切换对话的命令仍按客户端规则处理。
- **按键**　`hd key ID Up` 等命令支持 `--if-rev`。可用按键见 `hd key --help`。普通 `read` 的旧式版本不适合答题，请用 `inspect` 或 `read --screen`。
- **中断**　`hd interrupt ID` 支持 `--if-rev`，使用 Escape 中断。OpenCode 同一任务仍明确提示二次中断时会再按一次。中断客户端不保证停止全部后台进程。
- **核对后续任务**　`aborted` 指执行已中断。`restored` 表示消息回到输入框，可能包含多项。先核对 `restored_tasks` 及草稿全文，确认可以继续后再 `hd key ID Enter`。完整匹配的未执行后项沿用原编号，重试已经中断的输入会产生新编号。编辑过的草稿不能保证继续追踪。
- **OpenCode 暂停的队列**　收到 `paused` 时用 `hd menu ID queue` 打开原生列表，核对选项后用 `hd choose ID '#2'` 提前执行所选消息，或用 `hd back ID` 返回。队列还有消息时，空闲窗口会拒绝直接发送新任务。

## 结束会话

`hd close ID --yes --if-rev "$rev"` 可用 `inspect`、`read --screen` 或普通 `read` 的版本核对目标，结束会话、断开所有视图并丢弃未提交的草稿。省略 `--if-rev` 时只针对执行命令时这个 ID 所指的会话。已保存的原生历史会保留。只想关掉界面时，回到左侧列表，连按两次 `Ctrl+C` 即可。

## 退出码

| 退出码 | 含义 |
| --- | --- |
| `0` | 命令执行成功。`wait` 返回交互、错误或退出事件时也可为 0，需检查 `event` |
| `2` | 参数或操作出错。批量 `read` 部分失败时仍会输出成功项 |
| `3` | `wait` 有等待超时的目标。检查数组内每项的 `event` |
| `130` | 命令被键盘中断 |

带 `--json` 的操作错误通常返回含 `error` 的对象。命令行参数解析错误会把用法写到标准错误。不要仅凭退出码判断模型是否完成任务。
