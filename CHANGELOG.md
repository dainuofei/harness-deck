# 版本记录

## 未发布

- **脚本兼容性**　`hd wait A B --any` 现在和项目级 `wait --any` 一样，按观察者去重并返回新事件。需要原先三秒静默语义的脚本请写 `hd wait A B --any --idle 3`。显式 `--until-idle` 仍按状态等待。
- 普通任务提交后返回 `task`。同一窗口连续派发时可用 `wait ID --task "$task"` 和 `result ID --task "$task"` 核对归属。`result --via-file` 生成私有答复文件，可用 `--file` 交给另一会话。
- 修正原生提问、自定义回答、菜单退出和长文本投递。中断还原的草稿会保留，人工输入通知和最终答复分开交付。OpenCode 2.6 的公开回复可从分块记录读取。Antigravity 的终端答复标记为 `observed`。

详见[命令行参考](docs/CLI.md)和[四端编排验收](docs/四端编排验收.md)。

## [v0.1.0](https://github.com/dainuofei/harness-deck/releases/tag/v0.1.0) · 首次发布

Harness Deck 把同一个项目里的 AI 会话放在一个终端里。可以自己切换窗口，也可以让一个会话负责分工、追问和检查结果。支持 Claude Code、Codex、OpenCode 和 Antigravity CLI，装其中一个就能用。

### 这一版能做什么

- 在列表里预览、搜索、改名。按空格勾选，再按 `g` 并排看，单页最多六格。各格能单独回看和复制，换位后仍然给原来的会话打字。
- 在主控里用 `$harness-deck` 跟进多个会话。人和主控可以往同一个输入框发消息，退出列表后子进程继续运行。
- 用 `hd read` 一次读多个终端，用 `hd wait --any --until-idle` 等待先停下来的会话。`hd result` 区分本轮进展、最终答复和屏幕回显。
- 从客户端的项目历史恢复对话。遇到异常退出，先看退出前的输出，再选择恢复或新开。

### 从早期 main 分支升级

在源码根目录运行 `git pull --ff-only && ./install.sh`，退出旧列表再启动。`hdeck` 命令仍然可用。

| 以前的用法 | v0.1.0 |
| --- | --- |
| 从任意目录看所有会话 | 列表按启动目录分组。旧会话到原工作目录找。新建时的 `--cwd` 只改变子进程的工作目录 |
| 先接管，操作完交还 | 取消人工锁。按 `→` 直接输入，`Ctrl+\` 回列表。`hd take` 直接聚焦输入区 |
| `Ctrl+]` 接管，`Ctrl+[` 释放 | 在分屏里分别切到下一个和上一个。退出列表要在左侧连按两次 `Ctrl+C` |
| 用 `active`、`quiet`、`inspect` 判断会话状态 | 读取 [`state` 和 `state_source`](docs/CLI.md#会话状态)。`read.active` 只描述终端活动，`wait` 的 `quiet` 仅表示画面稳定 |
| 复用旧的画面版本发消息 | 升级或切换对话后重新读取 `rev`。`send`、`key` 和 `interrupt` 支持 `--if-rev` |
| 传空的 `--task` 创建空会话 | 省略 `--task`。管道输入默认只去掉末尾一个换行，`--keep-eol` 保留所有尾换行 |

### 验证范围

发布前在 Apple Silicon Mac 上使用 Python 3.9.6、3.12.13 和 3.15.2 分别运行仓库的 187 项离线测试，三轮全部通过。包含六个临时终端的切换、换位、跨页输入和目录隔离。

[四种客户端的状态实测](docs/会话状态验收.md)和[四个 Codex 窗口的主控实测](docs/真实会话验收.md)是开发期间的两轮独立记录。发布前没有重新调用在线模型或重跑长期容量测试。
