[Harness Deck](../README.md)　/　命令行

# hd 命令行参考

[命令速查](#命令速查) · [会话状态](#会话状态) · [等待事件](#等待事件) · [核对回复](#核对回复) · [退出码](#退出码)

`hd` 和 `hdeck` 指向同一入口。运行 `hd --help` 查看命令清单，运行 `hd wait --help` 查看某个命令的参数。写脚本时建议用 `--json` 读取结果。

## 跟进两个会话

假设要检查一个项目的安装说明。把下面的命令放在同一项目目录执行，先在原生客户端完成登录和目录授权。示例会向模型发两条任务。

```sh
hd new codex install --task '只读核对 README 里的安装步骤，找出缺少的依赖。' --json
hd new codex keys --task '只读对照源码，查一下 README 里的快捷键。' --json
hd read install keys -n 16 --json
hd wait install keys --any --until-idle --timeout 30 --json
```

如果 `keys` 先停下来，可能看到这样的返回值。`rev` 是当时的画面版本，每次以实际输出为准。

```json
[{"id":"keys","event":"idle","rev":"28afa30e7a11","state_source":"native"}]
```

```sh
hd result keys --json
hd wait install --until-idle --timeout 30 --json
```

**下次只等还没处理的会话。** 如果继续把已经空闲的 `keys` 传给 `--any`，它可能立刻再次返回。遇到 `attention`、`error` 或 `timeout`，先用 `hd read ID` 看画面，再决定该等、该处理提示，还是该检查输出文件。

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
| 主控收集问题、转交用户和分发答复 | [`hd questions`、`hd defer`、`hd answer`](#主控问答) |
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

启动后遇到审批，`hd new` 可能以退出码 2 返回 `created=true`、`submitted=false` 和 `error`。先用 `hd read ID` 核对现场，再用 `hd take ID` 处理。确认消息还没提交后再发，避免重复新建。

```sh
printf '%s\n' '只读核对安装步骤。' | hd new codex setup --task - --json
```

`hd new … --task -` 和 `hd send ID -` 从标准输入读正文，默认去掉末尾一个 LF 或 CRLF。加 `--keep-eol` 保留全部尾换行。CRLF 和 CR 都会转成 LF。最终正文最多 100000 个 UTF-8 字节。显式空任务、全空白或含不允许的终端控制字符会被拒绝。

## 主控问答

让主控使用 `$harness-deck` 派任务即可。主控在当前对话中判断哪些问题已有依据、哪些需要问你。独立使用命令行时，给要跟进的任务加 `--managed`。

```sh
hd new codex fix --managed --task '修复搜索框失焦。' --json
hd new agy check --managed --task '只读复核搜索框行为。' --json
hd wait fix check --any --until-idle --timeout 10 --json
hd questions fix check --json
```

`hd questions` 不传 ID 时读取当前目录的所有存活会话。每个 `questions` 分组包含 `fields`、`context`、`user_only` 和 `requests`。字段、上下文和决策人相同才合并。每个来源保留会话 `id` 和问题 `qid`，回复只送给明确指定的来源。

- 主控能确定的，直接运行 `hd answer fix "$qid" '使用现有搜索栏的键盘规则'`。答案也可以从 stdin 传入。
- 需要用户决定的，运行 `hd defer fix "$qid"`。主控调用 `hd questions fix check --user --json` 汇总后一次询问用户。子会话可以在提问时加 `--user` 直接标记。
- 收到用户答复后，主控重新查询编号，运行 `hd answer --from-user fix "$qid" '保持当前焦点'`。未明确回答的题目继续等待。`--from-user` 是来源声明，主控应先取得用户答复。

批量处理时把 JSON 数组交给 `hd answer --batch --from-user --json`。用实际返回的 `requests` 替换示例。只回答其中一个来源时只保留该目标。每个问题也可单独用 `id` 和 `qid` 指定。批量转交用 `hd defer --batch --json`，省略 `answer`。

```json
[
  {"requests":[{"id":"fix","qid":"问题编号一"},{"id":"check","qid":"问题编号二"}],"answer":"保持当前焦点"},
  {"id":"check","qid":"另一张表单编号","answer":{"format":"pdf","pages":["list","grid"]}}
]
```

多字段表单用字段的 `key` 组织对象，多选用数组。OpenCode 选项传 `value`。批量命令退出码 2 时仍要逐项检查，过期的目标不会自动重试。`queued` 表示答案还在等子会话取走，`submitted` 表示已提交原生表单。`hd questions` 的 `queued`、`manual`、`errors` 分别列出未取走的答复、仍需核对的原生交互和查询失败项。

如果子会话已停止等待，主控重新用 `hd read fix --json` 确认空闲、没草稿且原任务仍需继续，再用 `hd wake fix "$qid" --if-rev "$rev"` 提醒取答。有多条时列出这个会话的全部待取编号。提醒只发送取答命令，画面变化或已有答复被取走时会拒绝发送。仍有问题或答复未处理时，普通 `hd send` 也会拒绝覆盖。

### 提问从哪里来

| 客户端 | 新建主控任务的提问路径 |
| --- | --- |
| Codex | 本次进程的 MCP 工具 `ask_controller` |
| Claude Code | 本次进程的 `PreToolUse` 钩子只处理 `AskUserQuestion`，把主控答复返回给模型并阻止重复弹窗 |
| OpenCode 2 | 主控查询原生 `session.form.list`，用 `session.form.reply` 回答普通文本和多选表单 |
| Antigravity CLI | 通过客户端的命令工具调用 `hd ask` |

四端都可以使用 `hd ask`。每次 `--managed` 发送会在正文末尾附上本轮专用命令。已有会话可以用 `hd send ID '任务' --managed --if-rev "$rev"`，无法在旧进程中补装启动时的工具。普通发送保持原样。`--managed` 和 `--queue` 不能同时用。

子会话在命令后带上问题，可加 `--context`、多个 `--option`、`--user`。默认等 25 秒，返回 `pending` 后按 `resume` 继续取答。提问和未取走的答复暂存在本机的会话登记文件，取走后移除。切换对话、提交下一轮或关闭会话会使旧问题失效。客户端也可能把提问和答复记入原生历史，不要用来传密码或验证码。

原生登录、权限审批、特殊表单和未接入的内置弹窗需要在原窗口处理。主控应在每次等待后查询问题，尤其是直接通过 OpenCode 表单提问时。普通正文中的问题仍由主控阅读回复来判断。主控结束后没有常驻进程替它做决定。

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
| waiting | `attention` | 需要检查授权、登录等交互提示 |
| question | `attention` | 本轮有待主控处理的提问，`state_source=question` |
| idle | `idle` | 已确认空闲。新会话欢迎页和中断后回到输入框也可能是此状态 |
| starting | `starting` | 客户端还在启动，或正在等待按键对应的原生事件 |
| error | `error` | 检测到错误，查看原生界面了解原因 |
| unknown | `unknown` | 证据不足，例如还没有关联到原生对话 |
| ended | `ended` | 终端已退出或已不在运行 |

`state_source` 记录依据，取值为主控提问 `question`、原生记录 `native`、提交过程 `submission`、进程或终端模式 `process`、证据不足 `none`。状态判断不读取终端正文。草稿和答复里出现授权问题、报错文案或停止快捷键，都不会改变运行状态。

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
| 所有模式 | `question` | 有主控问答请求。用 `hd questions` 核对来源和内容 |

`--until` 和 `--until-idle` 不能同时使用。`--after` 可以传入 `send` 返回的 `before`，要求观察到不同的画面版本才报告满足条件。交互、报错和退出仍会提前报告。旧版 `before` 仍可用于 `wait --after`，发消息时请重新取 `rev`。

默认等所有指定会话。`--any` 会返回首次命中的那轮采样中**所有命中项**，同轮按参数顺序排列，无法据此判断谁实际先完成。默认超时 90 秒。`--timeout 0` 对每个目标立即检查一次。正数超时只接受期限内观测到的事件。

等待从首次观察起跟随原终端和已识别的对话。如果期间移除或更换，返回 `event=ended` 并带 `cause=removed` 或 `cause=replaced`。重新核对 `hd list`，别向同名新会话继续发旧任务。已经记录的事件会保留。开始时就找不到目标会直接报错。

## 核对回复

```sh
hd result review --json
hd result review -n 0
hd result review --previous --json
```

先看 `phase`。本轮可能还在等答复（`pending`）、已有进展（`progress`）、有最终答复（`final`），也可能出错（`error`）、中断（`aborted`）或暂时无法判断（`unknown`）。只有 `phase=final` 才会标记 `final=true`。交付的代码、文件和测试结果仍需核验。

再看 `source` 和 `text`。hd 会用工作目录、消息和提交时间核对原生对话。多个窗口同时发相同问题、刚刚切换对话或没有明确记录时，可能退回 `source=screen`。**Antigravity 的状态可以来自原生记录，回复文本始终取自屏幕**，因此不能靠等待 `final=true` 收尾。

- 屏幕内容可能混有旧答复或输入回显。遇到 `ambiguous=true` 或 `note`，用 `hd read ID --history 200 -n 80` 补看上下文。
- 默认只取最后 3200 个字符，截断时 `truncated=true`。`-n 0` 取消字符上限，无法找回原生记录和终端都没有保留的内容。长结果可以让会话写到指定文件。
- `--previous` 只回看可核对的上轮原生答复，命中时 `phase=previous`。查不到时 `source=none`，不从屏幕猜测。

## 发送和打断

人和脚本共享同一个输入框。发送前先运行 `hd read review --json`，核对目标、正文、`ready` 和 `draft`，把这次读到的 `rev` 传给 `--if-rev`。例如，假设这次返回的版本是 `28afa30e7a11`。

```sh
hd send review '只复查刚才提到的第二步。' --if-rev 28afa30e7a11 --json
```

画面变化、原终端被替换或识别到对话切换时，旧版本会被拒绝。重新读屏判断，避免直接重发。`draft=true` 或无法确认草稿状态时先别输入。Claude Code 的纯空格草稿有时看起来和空框一样，遇到这种情况，发送前可能用 End 探测，发现空格后用 Home 还原并停止发送。

- **追问**　`hd send` 默认拒绝向正在生成、已发现草稿或需要人工确认的会话发送。已观察到本轮任务但无法确认停止时，也会暂停发送。
- **排队**　`--queue` 允许在生成时追加输入，仍检查草稿和确认提示。Codex 粘贴后显示 `tab to queue` 时会用 Tab 排到下一轮。其他情况用 Enter，具体行为取决于客户端。
- **按键**　`hd key ID Up` 等命令支持 `--if-rev`。可用按键见 `hd key --help`。已识别到确认界面时只允许 `Escape` 和 `C-c`，需要授权的操作留给用户。
- **中断**　`hd interrupt ID` 支持 `--if-rev`，只发一次 Escape。部分客户端需要再次确认，先看界面再决定下一步。

## 结束会话

`hd close ID --yes` 会结束当前目录中这个 ID 所指的会话，断开所有视图并丢弃未提交的草稿。它保留已保存的原生历史。只想关掉界面时，回到左侧列表，连按两次 `Ctrl+C` 即可。

## 退出码

| 退出码 | 含义 |
| --- | --- |
| `0` | 命令执行成功。`wait` 返回交互、错误或退出事件时也可为 0，需检查 `event` |
| `2` | 参数或操作出错。批量 `read` 部分失败时仍会输出成功项 |
| `3` | `wait` 有等待超时的目标。检查数组内每项的 `event` |
| `130` | 命令被键盘中断 |

带 `--json` 的操作错误通常返回含 `error` 的对象。命令行参数解析错误会把用法写到标准错误。不要仅凭退出码判断模型是否完成任务。
