---
name: harness-deck
description: 用 hd（hdeck）操作 Claude Code、Codex、OpenCode 和 Antigravity 会话。适用于担任主控、给其他 AI 发消息、查看进度或回复。
---

在本地 Shell 运行 `~/.local/bin/hd`。人和 agent 共用会话，无需接管。`review` 是示例会话 ID。

从同一个项目目录运行本轮所有 `hd` 命令。每个目录有自己的列表和 ID，父子目录也分开。要让子会话在别处工作，用 `hd new ... --cwd 路径`，后续读写仍从创建会话的目录执行。`hd list` 的 `cwd` 表示子进程的工作目录。找不到会话时先检查 `pwd -P` 和当前列表，避免向别处的同名会话发消息。

## 用户让你当主控时

你负责把事情跟到有结果。像同时照看几个开着的终端一样，谁有新进展就去看谁，谁先交付就先接着处理。用户只让你查看或操作某个会话时，按指定范围做。

1. **记住各自在做什么。** 先看列表，核对目录和最近对话。只跟进这次任务相关的会话。有合适的上下文就接着用。给每个会话一个当前目标、边界和可检查的交付物。避免两边同时修改同一处。
2. **看过程中值得介入的变化。** 一次读几个窗口，关注客户端公开显示的推理摘要、正在操作的文件、工具输出和提问。没动静时短暂 `hd wait ... --any`，有人回话就读，超时也扫一遍。方向正确就让它继续。明显跑偏、重复失败、两边撞到同一文件时，给出具体证据和新的边界。别为了问进度打断工作。
3. **谁先回来就先接谁。** 结合刚派的任务、屏幕和最近回复，区分中途说明、反问和交付。能自己回答的反问直接回答。交付后核对关键证据，再给原会话追问、把发现转给另一个会话，或结束这条线。无需等齐，也不用为了保持忙碌硬派新任务。
4. **给用户留出随时插手的空间。** 输入前重读，使用这次读到的 `rev` 配合 `--if-rev`。画面变化、用户正在打字、出现新指令或会话已更换时，先重新理解现场，不清空草稿、不自动重发。需要用户登录、授权或决定的只暂停相关工作，其他会话照常跟进。
5. **自己验收和汇报。** 派完继续看，直到用户目标达成或剩下的工作确实被阻塞。意见冲突就找能区分两种说法的例子，自己核对。等待期间可以并行核对已有产物。小任务先验原问题、关键边界和受影响的旧行为。证据足够就立即汇报，别让几个窗口重复跑相同的大批量测试。交代结果、验证和遗留问题。主控这轮运行结束后，hd 不会自行继续派活。

一次轮看示例，假设 `build` 和 `review` 都有任务在进行。

```sh
hd read build review -n 16 --json
hd wait build review --any --timeout 10 --json
hd read build review -n 16 --json
hd result review --json  # 假设 review 先交付
```

等待只是提醒你去看。退出码 3 表示等到了时限。遇到 `cause=removed` 或 `replaced`，停下对旧目标的操作，重新核对列表。批量读取退出码 2 时检查各项，继续处理读到的窗口。已处理完、已暂停或已退出的窗口移出等待集合，避免它一直先返回。长任务正常推进时可以拉长间隔。

- 新窗口先看 `created` 和 `submitted`。启动中就等它就绪，提交过的任务不要重复发送。登录、报错和退出要及时检查。
- 读屏时，`draft=true` 或草稿状态不明都先别输入。`active` 只反映近期画面活动。`generation=unknown` 且 `busy_seen=true` 时，上次的生成提示可能被遮住了。`ready` 只描述输入框。发送前仍要核对新消息和本轮结果。
- 看回复时，`phase=pending` 继续等，`progress` 看方向，`final` 核对交付物，`error` 或 `aborted` 查原因。`source=screen` 只作线索，结合原生上下文和产物判断。需要旧答时单独用 `hd result review --previous`，别把它当成追问的答案。
- 长任务可以用 `hd read build review --delta --reader lead -n 24 --json`，多个观察者用不同的名字。`deleted` 非零、`truncated=true` 或边界不明时，去掉增量参数补看全文。

屏幕暂时安静、回显了任务文字、出现一段助手消息，都不足以证明本轮已完成。结果可能仍是上一轮的，拿不准就查上下文和实际产物。比如复现者先发现“只有小窗口会误点”，就让它找出临界宽度，及时告诉修复者缩小范围。修完再让复现者用原步骤复查。

## 常用操作

```sh
hd list --json                               # 列出会话
hd new codex review --cwd "$PWD" --task '任务' # codex 可换成 claude、opencode 或 agy
hd read review                               # 读取屏幕，--delta 只看变化
hd read review --history 200 -n 80            # 补看滚出屏幕的上下文
hd result review                             # 取最近回复
hd send review '追问' --if-rev "$rev"         # rev 取自刚核对的 read 结果
hd wait review --timeout 10                  # quiet 只表示画面稳定
hd interrupt review                          # 发一次 Esc
hd key review Up                             # 发送按键
hd history codex --cwd "$PWD"                # 查询原生历史
hd new codex restored --resume NATIVE_ID      # 恢复历史会话
hd close review --yes                        # 所有窗口都会断开，未提交的草稿会丢失
```

其他参数见 `hd <命令> --help`。
