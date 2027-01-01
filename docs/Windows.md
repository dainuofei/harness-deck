[Harness Deck](../README.md)　/　Windows

# Windows 原生运行（实验性）

在 Windows Terminal 中用 PowerShell 打开项目目录。会话直接运行在 Windows 的 ConPTY 上，无需 WSL、Git Bash、tmux 或 Ghostty。

## 安装

以下步骤使用 Windows 11 x64、Python 3.12 和 PowerShell。先准备 Git、能在命令行运行的 `python.exe` 和至少一个 AI 客户端。先单独启动客户端，完成登录和目录授权。菜单、重命名、历史选择和关闭确认还需要 [fzf](https://github.com/junegunn/fzf#windows-packages)，可用 `winget install fzf` 安装后重开终端。

在可信的源码目录运行下面的命令。已下载源码时跳过前两行。

```powershell
git clone https://github.com/dainuofei/harness-deck.git
Set-Location harness-deck
.\install.ps1
$env:Path = "$PWD\windows;$env:Path"
hd doctor --json
hd list --json
```

安装脚本在仓库内的 `.venv` 安装 [pywinpty](https://github.com/andfoy/pywinpty) 和 [pyte](https://pyte.readthedocs.io/)，不会更改系统配置。检查 `doctor` 输出中的 `winpty`、`pyte`、`fzf` 和所用客户端是否都有路径。未安装的其他客户端可以是 `null`。

上面的 PATH 只对当前窗口生效。长期使用可把仓库下的 `windows` 目录加到用户 PATH。两个入口是 `hd.ps1` 和 `hdeck.ps1`。如果终端不允许运行脚本，可在仓库根目录直接使用 Python，保留现有执行策略。

```powershell
python.exe -I -m venv .venv
.\.venv\Scripts\python.exe -I -m pip install --only-binary=:all: 'pywinpty>=3.1.2,<4' 'pyte==0.8.2'
.\.venv\Scripts\python.exe -B -E -X utf8 .\core\deck.py doctor --json
```

可选的主控技能在 [harness-deck](../harness-deck/) 目录中。按客户端的技能安装方式添加该目录，确保主控启动的 PowerShell 也能找到 `hd.ps1`。安装脚本不会修改现有技能。

## 在项目目录试用

进入需要工作的目录，运行 `hd`。按方向键选择客户端，按 → 打开。按 Ctrl+\ 回到列表，按 n 再开一个会话，再按 g 分屏。F1、F2 切换输入目标，当前目标带有 INPUT 标记。回到列表后连按两次 Ctrl+C 退出界面。子会话继续运行，回到同一目录可重新连接。

也可以在项目目录用命令行操作。以下示例会启动本机 Codex 并读取屏幕，不会提交任务。

```powershell
hd new codex demo --json
hd read demo --screen --json
hd take demo
```

用完后执行 `hd close demo --yes` 关闭该会话。更新源码前先结束需要关闭的会话，再在仓库运行 `git pull` 和 `.\install.ps1`。卸载时从用户 PATH 移除手动添加的目录。会话登记、增量读屏缓存和转交用的临时文件在 `%LOCALAPPDATA%\Harness Deck\instances`，请勿公开分享。

## 范围与验证

- 每个会话有独立的后台进程。主控和界面通过带认证的 Windows 命名管道请求画面或发送输入。客户端退出后保留最后画面约五分钟，随后只保留登记信息。重启电脑后的恢复依赖客户端原生历史。
- 客户端从 PATH 查找，支持 `.exe` 和 npm 常用的 `.cmd`、`.bat` 入口。批处理入口的进程号可能属于启动脚本，Claude 的对话切换检测会受影响。Antigravity 依赖 macOS `lsof` 的对话锁识别在 Windows 不可用。若主控无法核对状态，请在原生窗口操作。
- 目前用离线回显客户端验证了 ConPTY 输入输出、中文、受保护的粘贴、版本校验、分屏切换和缩放。四种真实 AI 客户端的登录、历史恢复和多轮编排仍需逐一验证。
- 在仓库根目录运行 `.\.venv\Scripts\python.exe -B -X utf8 -m unittest discover -s tests -v`。Windows 集成测试使用临时目录和模拟客户端，不需要账号。依赖 macOS 安装器或 tmux 的用例仅在对应平台执行。
