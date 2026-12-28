# 在新 Mac 上安装和配置 Harness Deck

`hd` 和 `hdeck` 是同一个命令。**只需选一个 AI 命令行工具。** 下文用 Codex 举例，换用其他工具时，把示例里的 `codex` 换成第 2 步对应的启动命令即可。

这份指南适用于 **Apple Silicon Mac、默认路径的 Homebrew 和 zsh**。安装脚本和运行时都直接调用 `/opt/homebrew/bin/tmux` 和 `/opt/homebrew/bin/fzf`。Intel Mac、其他 Homebrew 路径、Linux 和 Windows 暂无可直接照抄的安装流程。

## 1. 准备终端和依赖

读取 Codex 的压缩历史（`.jsonl.zst`）可选用 `brew install zstd`。没有 zstd 时，普通历史照常使用，遇到无法解压的记录会提示改读屏幕。

在 macOS「终端」里运行 `uname -m`，应显示 `arm64`。如果还没有 [Homebrew](https://brew.sh/)，运行官网提供的安装命令，然后按安装器末尾的 **Next steps** 配置新窗口。

```sh
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
```

在当前窗口加载 Homebrew，确认输出是 `/opt/homebrew`。

```sh
eval "$(/opt/homebrew/bin/brew shellenv)"
brew --prefix
```

安装 [tmux](https://formulae.brew.sh/formula/tmux)、[fzf](https://formulae.brew.sh/formula/fzf) 和 [Python](https://formulae.brew.sh/formula/python@3.12)。本指南用 [Ghostty](https://formulae.brew.sh/cask/ghostty) 打开交互界面，已安装可跳过最后一行。只用 `hd list`、`hd new` 等命令时无需打开图形窗口。

```sh
brew install tmux fzf python@3.12
brew install --cask ghostty
```

hd 只用 Python 3.9+ 标准库，无需 `pip install`。启动器依次尝试 `/opt/homebrew/bin/python3.12`、`/opt/homebrew/bin/python3`、`/usr/bin/python3`。已验证的组合为 Python 3.12、tmux 3.8a 和 fzf 0.73.1。

## 2. 选一个 AI 工具

只运行所选工具的安装命令。已有可用的原生 CLI 就跳过安装。

| 工具 | 安装命令 | 终端启动命令 |
| --- | --- | --- |
| [Codex](https://formulae.brew.sh/cask/codex) | `brew install --cask codex` | `codex` |
| [Claude Code](https://formulae.brew.sh/cask/claude-code) | `brew install --cask claude-code` | `claude` |
| [OpenCode](https://formulae.brew.sh/formula/opencode) | `brew install opencode` | `opencode` |
| [Antigravity CLI](https://antigravity.google/download/#antigravity-cli) | 按左侧官网的 macOS 步骤安装 CLI | `agy` |

## 3. 获取源码并安装

**以下两种获取方式任选其一。** 已有源码时，直接进入含 `install.sh` 的目录，跳到[安装到当前账号](#安装到当前账号)。

### 方式 A · 从 GitHub 下载

克隆会得到远端默认分支。缺少 Git 时可先运行 `brew install git`。要使用另一台 Mac 上尚未推送的提交，请选方式 B。

```sh
mkdir -p "$HOME/Code"
git clone https://github.com/dainuofei/harness-deck.git "$HOME/Code/harness-deck"
cd "$HOME/Code/harness-deck"
```

### 方式 B · 使用源码包

将另一台 Mac [导出的源码包](#更新与换机) `harness-deck.tar.gz` 放到「下载」。以下命令适用于还没有 `~/Code/harness-deck` 的新机器。

```sh
mkdir -p "$HOME/Code"
tar -xzf "$HOME/Downloads/harness-deck.tar.gz" -C "$HOME/Code"
cd "$HOME/Code/harness-deck"
```

### 安装到当前账号

在源码根目录运行，无需 `sudo`。前两行会检查 `~/.zshrc`，缺少这条 PATH 设置时才追加。第三行让当前窗口立即生效。

```sh
hd_path='export PATH="$HOME/.local/bin:$PATH"'
grep -Fqx "$hd_path" "$HOME/.zshrc" 2>/dev/null || printf '\n%s\n' "$hd_path" >> "$HOME/.zshrc"
export PATH="$HOME/.local/bin:$PATH"
./install.sh
```

脚本最后会自动运行 `hd doctor`。再检查两个入口和会话列表，这一步不会向模型发消息。

```sh
command -v hd hdeck
hd doctor --json
hd list --json
```

- 两个入口应分别指向当前用户的 `~/.local/bin/hd` 和 `~/.local/bin/hdeck`。
- `tmux` 和 `fzf` 应有路径。按上表安装的工具也应有路径。没装的工具显示 `null`（普通输出为 `None`），不影响其他工具。`doctor` 只查路径，不检查登录、额度或 Ghostty。
- 新账号第一次应返回 `[]`，表示还没有会话。

## 4. 在项目里跑通第一个会话

在 Ghostty 新开一个没有运行 tmux 的标签页，进入想让 AI 工作的项目。没有现成项目时，运行 `cd "$HOME/Code/harness-deck"` 试用。

1. 单独运行 `codex`，按提示登录或配置服务商。确认目录可信后完成项目授权，看到输入框后退出原生工具。Codex 用户也可用 `codex login` 登录，用 `codex login status` 检查。
2. 运行 `hd`。首次会看到 **New session**。用 ↑ ↓ 选 **Codex**，按 → 启动。已有会话时按 `n` 新建。菜单会列出全部四种工具，只选已安装的。
3. 看到右侧原生输入框就说明启动成功。按 `Ctrl+\` 回到列表，再在两秒内连按两次 `Ctrl+C` 退出 hd。运行 `hd list` 应能看到刚才的会话，重新运行 `hd` 可以继续输入。

**可选，验证主控能发消息并收到回复。** 在同一项目重新打开 Codex 作为主控。将下面的 `SESSION_ID` 替换为刚才 `hd list` 第一列的会话 ID，再发给主控。这一步会调用模型，可能消耗额度。

> 用 $harness-deck 给会话 SESSION_ID 发「不要操作文件，只回复 HDECK_OK」。等待后用 hd result 核对它的答复，并告诉我会话 ID 和答复内容。遇到授权提示先停下来告诉我。

确认 `HDECK_OK` 来自助手的回复。`quiet` 只表示画面稳定，屏幕上也可能有原消息的回显。试用完可在列表选中测试会话，按 `d` 并确认 **End session**。这会关闭该会话的所有窗口并丢弃未提交的草稿。

接下来可看 [README 的主控示例、快捷键和自动化命令](README.md)。

## 配置模型、权限和会话

- **账号和权限**由各个原生 CLI 管理。hd 沿用其默认模型、登录信息和审批设置，包括已开启的免确认模式。换机后在新机器登录，先检查各工具的权限。hd 没有需要填写密钥的配置文件。
- **会话归属**取决于启动 hd 时所在的实际目录。同一目录共用列表和 ID，其他目录可以重名。子目录单独分组，软链接指向同一目录时共用列表。路径变更后，新路径有自己的列表。
- **工作目录**默认是启动 hd 的目录。`hd new codex review --cwd ./src` 会让 Codex 在 `src` 中工作。后续仍从创建它的目录运行 `hd read review`。这不会改变原生工具的文件权限。
- **单次指定模型**可在 `hd new` 后追加 `--model 模型ID`，把「模型ID」换成该 CLI 支持的值。OpenCode 在原生界面里选模型。更改默认值也请在各自工具里设置。
- **同一目录内另开一组会话**时，可在单独的终端标签页运行 `export HDECK_INSTANCE=demo`，再执行 `hd`。同组的主控和终端使用相同的目录和实例名。实例名为 1–32 个小写英文字母、数字或连字符。`unset HDECK_INSTANCE` 回到默认的 `main`。各实例仍共用原生账号和历史。

### 安装脚本写到哪里

| 内容 | 路径 |
| --- | --- |
| 程序与技能副本 | `~/.local/share/harness-deck/` |
| 命令链接 | `~/.local/bin/hd`、`~/.local/bin/hdeck` |
| 技能链接目标 | `~/.local/share/harness-deck/harness-deck/SKILL.md` 所在目录 |
| 会话登记与增量屏幕缓存 | `~/Library/Application Support/Harness Deck/main/workspaces/<目录路径摘要>/`，自定义实例用实例名替换 `main`。旧记录保留在原实例目录 |

安装脚本先检查目标目录、程序文件和所有命令及技能链接。已知冲突会在写入前一起列出。若写入阶段中断，请根据已完成步骤处理错误并重跑。

安装脚本会在 `~/.agents/skills`、`~/.codex/skills`、`~/.claude/skills`、`~/.config/opencode/skills`、`~/.gemini/antigravity-cli/skills` 和 `~/.gemini/config/skills` 下创建名为 `harness-deck` 的技能链接。它不会安装这些 AI 工具，也不会改写 Ghostty 或默认 tmux 配置。

## 常见问题

| 现象 | 处理方法 |
| --- | --- |
| `command not found: hd` 或运行了别的程序 | 先用 `~/.local/bin/hd doctor` 验证安装。用 `type -a hd` 检查 PATH 和同名别名，重开标签页，或直接用 `~/.local/bin/hdeck`。 |
| `Missing /opt/homebrew/bin/…` | 检查 `brew --prefix`，按第 1 步安装依赖。在 PATH 中加另一个 tmux 或 fzf 无法改变固定路径。 |
| `Existing path preserved` 或 `Existing directory preserved` | 安装位置被普通文件占用时提示 path，已有目录缺少安装标记时提示 directory。命令和技能链接冲突也会提示 path。用 `ls -ld "报错路径"` 检查该项，确认归属并将冲突项备份移开，再重跑 `./install.sh`。 |
| `HDECK_INSTANCE` 格式错误 | 实例名只允许 1–32 个小写英文字母、数字或连字符。可用 `unset HDECK_INSTANCE` 回到默认实例。带 `--json` 的命令会在标准输出返回含 `error` 的对象，退出码为 2。 |
| 主控找不到技能 | 重启主控，或告诉它「请读取 `~/.local/share/harness-deck/harness-deck/SKILL.md`，用 `~/.local/bin/hd` 调度」。 |
| `Run hd in Ghostty` 或 `Open hd in a separate Ghostty tab` | 在 tmux 外的交互式终端直接运行 `hd`，不要通过管道启动界面。也可用 `hd open` 新开 Ghostty 窗口。 |
| `attention`、已创建但未发送 | 用 `hd read ID` 看画面，`hd take ID` 进入输入区。处理登录、授权或草稿后再用 `hd send ID '消息'`，无需重复新建。把 ID 换成 `hd list` 第一列。 |

### 终端能用，子会话却找不到命令或账号

`hd doctor` 按内置路径找可执行文件。子会话从精简环境启动 `/bin/zsh -lic`，会再读取登录和交互式 zsh 配置。只在父终端临时设置的 PATH、代理和服务商变量不会自动传入。用 `hd read ID` 检查退出信息，再用下面的命令排除当前终端临时 PATH 的影响，检查新开的 zsh 能否找到程序。

```sh
codex_bin=/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS
env -i HOME="$HOME" USER="$USER" SHELL=/bin/zsh TERM=xterm-256color \
  PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$codex_bin:$HOME/.local/share/fnm/aliases/default/bin:/usr/bin:/bin:/usr/sbin:/sbin" \
  /bin/zsh -lic 'whence -p codex'
```

如果依赖 nvm、fnm 等版本管理器，把初始化写入 `~/.zshrc`，确保工具有可执行文件，只有 alias 不够。优先用原生 CLI 保存登录设置。修改后新建会话再试。仅由 zsh 初始化提供的命令可能在 `doctor` 中显示 `null`，最终以新会话能否启动为准。

## 更新与换机

从跨目录共享列表的旧版升级时，旧会话按登记的工作目录归组。曾用 `--cwd` 指定其他目录的旧会话，请到那个目录找。已有进程和草稿保留。要让已打开的旧列表使用新规则，先按 `Ctrl+\` 回到左侧，再连按两次 `Ctrl+C` 退出列表，进入目标目录重新运行 `hd`。

- Git 安装的用户在源码根目录运行 `git pull --ff-only && ./install.sh`。源码包用户解压新版到新目录，在新版目录运行 `./install.sh`。重开 hd 后用 `hd doctor` 检查。单独修改源码不会更新已安装的副本。
- 要把当前版本带到另一台 Mac，在原机器的 Git 仓库根目录运行下面的命令。它只打包最新本地提交，包括这份指南。传输生成的压缩包后，在新机器按第 1–3 步安装依赖并选择源码包方式。

```sh
git archive --format=tar.gz --prefix=harness-deck/ -o "$HOME/Downloads/harness-deck.tar.gz" HEAD
```

包里没有 Homebrew 依赖、登录凭据或正在运行的会话。不要复制旧机器上的命令链接、技能链接或会话登记目录。链接指向旧机器的绝对路径，登记文件也无法恢复进程。`hd history` 只查询当前机器上原生工具已保存的项目历史。
