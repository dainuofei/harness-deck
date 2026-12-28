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
| 在原生界面答疑 | [`hd read --screen`、`hd key`、`hd paste`](#主控问答) |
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

用 `$harness-deck` 派任务，四种客户端都照常使用自己的提问界面。主控在原窗口读题、作答、检查结果。与其余任务无关的问题可以留在原窗口等你决定。一次询问合并多个窗口的共同决定，收到答复后按各自界面里的选项含义分别操作。

```sh
hd wait fix check --any --until-idle --timeout 10 --json
hd read fix check --screen --json
```

`attention` 提醒主控查看现场。Codex 在原生记录中发布 `request_user_input` 调用时，hd 按调用 ID 跟踪它是否已返回。Claude Code 提供会话等待状态，OpenCode 可以查询当前会话的待处理表单和权限请求，Antigravity 提供等待步骤标记。部分弹窗只有终端模式或光标发生变化。遇到超时、状态不明、普通回复里有提问时也要核对现场。hd 不根据屏幕文案猜选项或自动按键。

`--screen` 只读当前完整窗格，保留物理行。它不读取历史或写增量快照。每个结果包含以下信息。

| 字段 | 含义 |
| --- | --- |
| `text`、`styles` | 画面正文和每行的样式变化。`[行, 列, SGR]` 从零开始，以终端单元格计数。每行从默认样式开始，空串恢复默认样式。用颜色、反显和正文一起判断选中项 |
| `cursor`、`cols`、`rows` | 光标位置、是否可见和窗格尺寸。左上角坐标是 `(0,0)` |
| `scope` | 窗口、已关联的原生对话、任务和已确认的 OpenCode 请求。用户答复后重读比对，再核对具体问题 |
| `rev` | 这次完整画面的操作版本。文本、样式、光标、任务、请求或状态变动都能使其失效 |
| `request` | OpenCode 能确认的 `form` 或 `permission`。空值仅表示没有取得这个信号 |

例如，确认需要下移一项时，把刚读到的版本代入 `rev`，执行以下命令。

```sh
hd key fix Down --if-rev "$rev"
hd read fix --screen --json
```

每次只发一个键，再读屏检查焦点、选项或下一题。多选可用 `Space`，界面支持数字快捷键时可传 `0` 到 `9`。明确是空白文本框时，可用 `hd paste fix '答复内容' --if-rev "$rev"` 粘贴一行文字。它要求终端已开启括号粘贴，拒绝换行和制表符，不自动提交。重读并确认无误后，才用新版本单独按 `Enter`。操作成功仅说明已经投递，仍要核对界面是否继续。

`--screen` 的版本仅用于 `key` 和 `paste`，每个版本最多用一次。画面变化、用户接手、原任务更换、交互含义不清时停下核对。登录、密码和授权留给用户。hd 会拦截已识别的 OpenCode 权限请求，其他界面的含义由主控判断。主控停止后 hd 不会自己作答。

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

`state_source` 记录依据，取值为原生记录 `native`、提交过程 `submission`、进程或终端模式 `process`、证据不足 `none`。状态判断不读取终端正文。草稿和答复里出现授权问题、报错文案或停止快捷键，都不会改变运行状态。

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
- **按键**　`hd key ID Up` 等命令支持 `--if-rev`。可用按键见 `hd key --help`。等待交互时普通按键只允许 `Escape` 和 `C-c`。原生答疑要用[完整画面版本](#主控问答)逐键操作。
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
