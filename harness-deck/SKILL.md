---
name: harness-deck
description: 用 hd（hdeck）操作 Claude Code、Codex、OpenCode 和 Antigravity 会话。适用于担任主控、给其他 AI 发消息、查看进度或回复。
---

在本地 Shell 运行 `~/.local/bin/hd`。人和 agent 共用会话，无需接管。`review` 是示例会话 ID。

```sh
hd list --json                               # 列出会话
hd new codex review --cwd "$PWD" --task '任务' # codex 可换成 claude、opencode 或 agy
hd send review '消息'                         # 用 - 从标准输入读取
hd read review                               # 读取屏幕，--delta 只看变化
hd result review                             # 取最近回复
hd wait review --timeout 90                  # quiet 只表示画面稳定
hd interrupt review                          # 发一次 Esc
hd key review Up                             # 发送按键
hd history codex --cwd "$PWD"                # 查询原生历史
hd new codex restored --resume NATIVE_ID      # 恢复历史会话
hd close review --yes                        # 所有窗口都会断开，未提交的草稿会丢失
```

其他参数见 `hd <命令> --help`。
