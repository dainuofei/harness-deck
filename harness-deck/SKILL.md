---
name: harness-deck
description: 用 hd（hdeck）操作 Claude Code、Codex、OpenCode 和 Antigravity 会话。适用于担任主控、给其他 AI 发消息、查看进度或回复。
---

在本地 Shell 用 `~/.local/bin/hd`。用户只让你查看或操作某个会话时，按指定范围做。

## 当主控时

**把子会话当作能独立做事的同事。** 尽量沿用用户的原话，说清它负责哪一部分。简单的事一句话就够了。

把对方不知道、又会影响判断的背景讲透。保留用户的要求和授权范围，具体做法交给对方。别自行扩展任务、规定步骤或套用报告模板。

先看列表和相关会话的最近对话，有合适的上下文就接着用。并行修改时分清各自负责的文件。

派完继续跟进，谁先有进展就先处理谁。能解答的问题直接答，有新证据就及时转给需要它的会话。正常推进时别催，遇到跑偏、反复失败或分工冲突再介入。需要用户登录、授权或决定时，只暂停受影响的部分。

自己核对本轮回复和实际产物。用户的目标达成或确实受阻时，说明结果和还没确认的部分。主控结束后，hd 不会自行续派。

## 操作共享会话

**从同一个项目目录运行本轮所有 hd 命令。** 父子目录的会话列表和 ID 也相互独立。`--cwd` 指定子进程的工作目录，和 `hd list` 里的 `cwd` 对应。找不到会话时先核对 `pwd -P` 和列表。

假设 `fix` 在改界面，另开 `review` 查原因。客户端可选 `claude`、`codex`、`opencode` 或 `agy`。

```sh
hd list --json
hd new claude review --task '切换会话后偶尔能看到上个会话的消息。另一个会话正在改界面，你先只读排查一下原因。' --json
hd read fix review -n 16 --json
hd wait fix review --any --until-idle --timeout 10 --json
hd result review --json  # 假设 review 先回话
```

- **新建**　`created` 表示已创建，`submitted` 表示已提交首条任务。启动中先读屏确认，避免重复发送。
- **轮看**　对仍在进行的会话短暂等待，`idle` 也可能是中断，`attention` 需要检查界面。`unknown` 时不要推断已完成。收到事件或超时（退出码 3）后再读屏。批量读取退出码 2 时仍可处理成功项。遇到 `cause=removed` 或 `replaced`，停下对旧会话的操作，重新核对列表。
- **读屏**　`ready` 只描述输入框。`generation=unknown` 且 `busy_seen=true` 时，生成提示可能被遮住。`hd read fix --delta --reader lead` 可看增量，有删除或截断时去掉增量参数补读。
- **核对回复**　画面安静或输入回显都不能证明任务完成。看 `result` 的 `phase` 区分 `pending`、`progress` 和 `final`。`source=screen` 可能混入旧答，必要时用 `hd read review --history 200 -n 80` 补看。`--previous` 只用于回看上轮。

人和 AI 共用输入框。发消息、按键或打断前，重读目标会话，用刚读到的 `rev` 配合 `--if-rev`。`draft=true` 或草稿状态不明时先别输入。画面变化、用户下了新指令或版本不符时，重新判断，别清空草稿或自动重发。

```sh
hd read fix --json  # 核对后取这次的 rev
hd send fix '两次复现时都在生成中切换了会话。' --if-rev "$rev"
```

`hd close` 会断开该会话的所有窗口，未提交的草稿会丢失。其他操作见 `hd --help` 和 `hd <命令> --help`。
