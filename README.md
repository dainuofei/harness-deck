<h1 align="center">
  <img src="docs/images/mark.svg" width="40" height="40" align="top" alt=""> Harness Deck
</h1>

<p align="center">
  在一个终端里并排用 Claude Code、Codex、OpenCode 和 Antigravity。<br>
  你可以挨个聊，也可以让其中一个负责分工和跟进。
</p>

<p align="center">
  <a href="INSTALL.md">安装</a> ·
  <a href="docs/终端操作.md">快捷键</a> ·
  <a href="docs/主控设计.md">主控</a> ·
  <a href="docs/CLI.md">命令行</a> ·
  <a href="https://github.com/dainuofei/harness-deck/releases/tag/v0.1.0">v0.1.0</a>
</p>

![四个会话分别修复搜索、复核改动、编写测试和核对文档。左上角的 Codex 带有双线框和 INPUT 标记，正在接收键盘输入。](docs/images/grid.png)

<p align="center"><sub>分屏示例。按 F2 切到复核窗口，按 Shift+F2 交换两个窗口的位置。</sub></p>

## 安装

**Apple Silicon Mac** 用 Ghostty 打开交互界面。**Windows 11** 可试用 [原生 ConPTY 版](docs/Windows.md)，在 Windows Terminal 里运行，无需 WSL。四个 AI 工具装一个就够了，同一个工具可以开多次。

已有 Homebrew、Git 和一个能用的 AI 客户端时，运行下面几行即可。新 Mac 的依赖、登录和发行包安装见[安装指南](INSTALL.md)。

```sh
brew install tmux fzf python@3.12
git clone https://github.com/dainuofei/harness-deck.git
cd harness-deck
./install.sh
export PATH="$HOME/.local/bin:$PATH"
hd list --json
```

`export` 只在当前窗口生效。要让新窗口也能用 `hd`，把这行加到 [`~/.zshrc`](INSTALL.md#安装到当前账号)。已经装过的用户见[升级说明](CHANGELOG.md#从早期-main-分支升级)。

## 先开两个会话

在 Ghostty 或 Windows Terminal 里进入你的项目目录，运行 `hd`。

1. 用 <kbd>↑</kbd> <kbd>↓</kbd> 选一个工具，按 <kbd>→</kbd> 启动。看到熟悉的输入框，就可以发第一条消息了。
2. 按 <kbd>Ctrl</kbd> + <kbd>&#92;</kbd> 回到列表，再按 <kbd>n</kbd> 开第二个。第一个还在跑。
3. 回到列表，按 <kbd>g</kbd> 分屏。看哪一格有 **INPUT**，打的字就去哪一格。用 <kbd>Ctrl</kbd> + <kbd>[</kbd> 和 <kbd>Ctrl</kbd> + <kbd>]</kbd> 来回切换。

退出时回到左侧，在两秒内连按两次 <kbd>Ctrl</kbd> + <kbd>C</kbd>。下次在**同一个目录**运行 `hd`，就能接着用。父目录和子目录各有自己的会话。

[挑选分屏、拖动换位、复制输出和恢复历史 →](docs/终端操作.md)

## 只跟一个 AI 说话

比如你在改一个搜索框，切到别的窗口再回来，刚打的字就没了。想让一个会话改代码，另一个按原来的步骤复查，可以直接在项目目录打开 Codex，把下面这段话发给它。

> 用 `$harness-deck` 帮我修一下搜索框。输入中文，切到另一个窗口再切回来，搜索词就没了。开两个 Codex 会话，一个改代码，一个先复现，等改好了再试一遍。顺便看看光标位置有没有变。

另开一个 Ghostty 标签页，进入同一个项目目录，运行 `hd` 就能看到这两个会话。你可以直接进其中一个窗口补充细节，也可以回到主控问「如果一个结果都没搜到呢？」

主控负责追问和验收。关掉列表不影响它。主控停下来后，子会话可以继续手头的任务，`hd` 不会自行派下一项。

子会话用自己的原生界面提问。主控读屏后能查清的直接答，需要你决定的汇总到主控对话里。你答一次，主控回到各个窗口选择或填写，再确认任务继续。登录和授权留在原生窗口处理。详见[主控问答](docs/CLI.md#主控问答)。

主控用 `hd wait --any` 收取项目里的新事件。收到问题后，可以直接 `hd choose check JSON` 或 `hd answer check 杭州`。底层仍然在原 tmux 窗口按键，逐步核对高亮。遇到新界面也能单独按键、输入、点击或滚动。[原生操作示例](docs/CLI.md#操作原生终端)

[主控怎么跟进任务](docs/主控设计.md) · [四端编排验收](docs/四端编排验收.md) · [四款客户端的原生操作实测](docs/原生操作验收.md) · [四个 Codex 窗口的实测](docs/真实会话验收.md)

## 在脚本里用

例如，让一个 Codex 会话检查当前项目的安装说明。先在项目目录里完成客户端登录和目录授权。

```sh
hd new codex review --task '只读检查 README 里的安装步骤，找出第一处可能卡住的地方。' --json
hd wait review --any --timeout 90 --json
hd result review --json
```

`wait` 可能先返回提问、授权提示或中断。核对 `event`、`phase` 和答复正文，`idle` 只说明会话已空闲。用 `hd queue review '下一项'` 连续派活时，保留每次返回的 `task`。客户端合并答复时，按 `tasks` 逐项核对。将结果交给已打开的另一个窗口，可以直接用 `hd send check '复核安装步骤' --from review "$task"`。详见[连续派活和转交答复](docs/CLI.md#连续派活和转交答复)。

[命令行参考](docs/CLI.md)里有批量等待、增量读屏、保护草稿和退出码的例子。

## 会话、权限和历史

- **人和主控共用一个输入框。** `hd` 会检查草稿和确认提示，客户端改版后也可能认不出来。并行改代码时，给各会话分好文件或 worktree。
- **模型和权限沿用原生设置。** 如果某个客户端已设为免确认，通过 `hd` 启动时也会生效。Mac 上用独立的 tmux 服务，不改默认 tmux 和 Ghostty 配置。Windows 上每个会话使用独立的 ConPTY 进程。
- **历史由各个客户端保存。** `hd` 可以恢复已保存的项目对话，无法直接接入另一个终端里独立启动的进程。

## 开发与反馈

在仓库根目录运行 `python3 -B -m unittest discover -s tests -v`。测试使用临时终端，不调用模型。

如果碰到按键、状态或历史识别问题，欢迎[提 issue](https://github.com/dainuofei/harness-deck/issues/new)。写上客户端和终端版本、操作步骤、预期和实际结果。贴图或日志前记得遮掉私人对话和凭据。

[版本记录](CHANGELOG.md) · [四种客户端的状态实测](docs/会话状态验收.md) · [历次验收矩阵](docs/验收矩阵-2026-12-28.html)
