# Harness Deck · Ghostty

在 Ghostty 里进入项目目录，运行 `hdeck`。已有会话跨目录共享，新建和历史记录默认使用启动列表的目录。可以从多个 Ghostty 标签页分别查看会话。

## 日常使用

| 目标 | 操作 |
|---|---|
| 查看 | 上下键或鼠标选中会话，右侧显示实时预览。Enter 或双击全屏只读查看 |
| 接管 | 在列表按 t，或在全屏按 F2。部分 Mac 键盘需按 fn + F2 |
| 返回列表 | 按 Ctrl+]。直接用 hdeck view 或 take 打开时会回到 shell |
| 交还 | 清空未提交的草稿后，在全屏按 F2，或回列表按 r |
| 新建 | 选择下方任一 Harness 的「＋」条目后按 Enter，或按 n。新会话直接由你接管 |
| 恢复 | 按 h，选择启动目录里的原生历史。也可在对应「＋」条目上按 h |
| 搜索或改名 | 按 / 搜索，按 e 修改显示名称。会话 ID 保持不变 |
| 离开 | q 或 Esc 退出列表，仍保留进程。d 经过确认后终止并移除会话 |

按 Ctrl+]、切换标签或关闭窗口都会保留人工锁。再次接管时仍可编辑草稿。人工锁阻止 hdeck 自动发送、按键、打断和结束，不会暂停已经开始的生成或工具操作。主控只需能在本机执行 hdeck，不必从列表里启动。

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

程序安装在 ~/.local/share/harness-deck，入口是 ~/.local/bin/hdeck。会话注册信息及可选的增量屏幕缓存保存在 ~/Library/Application Support/Harness Deck/main。原生记录由各个 CLI 自己管理。此目录的 install.sh 可以重新安装程序和技能。运行 hdeck doctor 检查路径。离线集成测试可运行 /opt/homebrew/bin/python3.12 -B tests/test_engine.py，只使用临时终端，不调用模型。
