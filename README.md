# Harness Deck · Ghostty

在 Ghostty 里进入项目目录，运行 `hdeck`。已有会话跨目录共享，新建和历史记录默认使用启动列表的目录。可以从多个 Ghostty 标签页分别查看会话。

## 日常使用

**↑ ↓ 选中即显示，→ 全屏，← 返回。** 列表和只读全屏都可以用上下键连续切换会话。列表里的预览实时更新，保留颜色和换行，不向会话发送输入，也不改变它的终端尺寸。窗口很窄时长行会折行。用鼠标滚轮或 Page Up / Page Down 回看预览。

| 操作 | 按键 |
|---|---|
| 接管选中或正在查看的会话 | `Ctrl+]` |
| 释放人工锁，全屏时留在当前会话只读查看 | `Ctrl+[` |
| 接管时返回列表，保留草稿和人工锁 | `Ctrl+\` |
| 搜索、更多操作 | / 和 ? |
| 新建、恢复历史 | n 和 h |
| 离开列表，保留会话 | q 或 Esc |

没有会话时，用 ↑ ↓ 选择 Harness，按 → 创建并接管。接管后方向键由原生编辑器处理。新建会话跟随所选 Harness 的权限、认证和模型配置。

Ghostty 中接管后，Esc 仍交给原生编辑器。若终端无法区分 Ctrl+[ 和 Esc，可用 F2 在全屏里切换接管和只读，或在列表用 t 接管、r 释放。要结束会话，先释放并退出全屏，再在列表按 d 确认。原生聊天历史会保留。

人工锁会阻止 hdeck 自动输入、打断和结束会话。已经开始的工作会继续运行。切换标签或关闭窗口不会自动交还，交还前先处理未提交的草稿。主控只需能在本机执行 hdeck，不必从列表里启动。

## 安装

在 Apple Silicon Mac 上需要 Ghostty、Python 3.9+、Homebrew tmux 和 fzf，以及想使用的原生 CLI。当前版本验证过 tmux 3.8a 和 fzf 0.73.1。把 ~/.local/bin 加入 PATH，在仓库根目录运行下面的命令。

~~~sh
./install.sh
hdeck doctor
hdeck
~~~

## 发给主控的话

> 用 Harness Deck 做主控。在当前项目各开一个 Codex 和 Agy 会话。让它们分别只读检查 README 和实际代码，独立找出最重要的不一致。等两个会话都回复，交叉核实，再给我文件位置和结论。保留会话供我接管。

如果四个 CLI 已经在运行，可能要重新启动才能发现刚安装的 harness-deck 技能。也可以直接告诉主控使用 ~/.local/bin/hdeck，并让它阅读 ~/.local/share/harness-deck/harness-deck/SKILL.md。创建子会话不会替它们选模型、改变全局权限或者注入角色提示。注意各个 Harness 继承自己的配置，包括可能已启用的免确认模式。不同会话可能改到同一工作目录，需要并行改代码时分配不同文件或 worktree。

## 自动化命令

~~~sh
hdeck list --json
hdeck new agy ideas --cwd "$PWD" --title '方案' --task '只读查看 README，列出两处需要补充的说明。'
hdeck new codex review --cwd "$PWD" --title '独立审阅'
hdeck send review '核对 README 与实现，给出文件位置。只读。'
hdeck wait ideas review --timeout 120
hdeck result ideas
hdeck read review --delta
hdeck interrupt review
hdeck send review '继续聚焦第一条，解释判断依据。'
hdeck history codex --cwd "$PWD"
hdeck view ideas
hdeck take review
~~~

- 先在选定目录完成必要的信任或登录步骤。自动输入遇到已识别的审批提示会停止。收到“已创建，未发送”后，检查会话，人工处理，再交还并用 send 发送。界面检测是启发式的，无法识别所有弹窗。
- wait 在本机等待，不调用模型。quiet 只说明画面暂时稳定。--after 接收 send 返回的 before 值，--any 返回最先满足条件的会话。--until 匹配屏幕字面文字，回显的提示本身也可能命中。超时退出码为 3。
- result 优先按原生记录读取最近答复。找不到明确匹配时退回屏幕，Agy 始终读取屏幕。屏幕可能包含输入回显或截短的输出。长结果优先让会话写到指定文件。read --delta 的对比基线在同一会话的读取者间共享。
- interrupt 发送一次 Escape。根据实际画面确认是否打断，再决定是否补充操作。可用 --if-rev 配合 read 返回的版本防止操作过期画面。
- hdeck history 只读查询指定项目的本地记录。历史恢复使用原生 CLI 的 resume 机制。不要在两个独立进程同时恢复同一条仍在运行的历史。无法无损接入此前在其他终端独立启动的进程。退出登录、重启或进程终止后只能恢复已保存的历史，不能恢复在途操作。
- 控制通道使用独立的本地 tmux 服务。未改 Ghostty 和默认 tmux 配置，不监听网络端口。人工锁属于协作机制，同一系统账号下运行的程序仍有该账号的本地访问权限。

## 维护

程序安装在 ~/.local/share/harness-deck，入口是 ~/.local/bin/hdeck。会话注册信息及可选的增量屏幕缓存保存在 ~/Library/Application Support/Harness Deck/main。原生记录由各个 CLI 自己管理。此目录的 install.sh 可以重新安装程序和技能。运行 hdeck doctor 检查路径。离线集成测试可运行 python3 -B -m unittest discover -s tests -v，只使用临时终端，不调用模型。
