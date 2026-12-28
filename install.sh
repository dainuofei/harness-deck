#!/bin/bash
set -eu
cd "$(dirname "$0")"
dest="$HOME/.local/share/harness-deck"
bin="$HOME/.local/bin/hd"
legacy="$HOME/.local/bin/hdeck"
old_app="$HOME/Applications/Harness Deck.app/Contents/Resources/core/hdeck"
bases=("$HOME/.agents/skills" "$HOME/.codex/skills" "$HOME/.claude/skills"
       "$HOME/.config/opencode/skills" "$HOME/.gemini/antigravity-cli/skills" "$HOME/.gemini/config/skills")
for tool in /opt/homebrew/bin/fzf /opt/homebrew/bin/tmux; do
    if ! test -x "$tool"; then echo "Missing $tool" >&2; exit 1; fi
done

# Check all known collisions before touching even an existing installation.
conflicts=0
conflict() { echo "Existing path preserved: $1" >&2; conflicts=1; }
check_parent() {
    local parent
    parent=$(dirname "$1")
    while [[ ! -d "$parent" ]]; do
        if [[ -e "$parent" || -L "$parent" ]]; then conflict "$parent"; return; fi
        parent=$(dirname "$parent")
    done
}
check_link() {
    check_parent "$2"
    if [[ -L "$2" ]]; then
        local target
        target=$(readlink "$2")
        if [[ "$target" == "$1" || ( "$2" == "$legacy" && "$target" == "$old_app" ) ]]; then return; fi
    fi
    if [[ -e "$2" || -L "$2" ]]; then conflict "$2"; fi
}
if [[ -L "$dest" || ( -e "$dest" && ! -d "$dest" ) ]]; then
    conflict "$dest"
elif [[ -d "$dest" && ! -f "$dest/.hdeck" ]]; then
    echo "Existing directory preserved: $dest" >&2; conflicts=1
fi
for dir in "$dest/core" "$dest/harness-deck" "$dest/harness-deck/agents"; do
    if [[ -L "$dir" || ( -e "$dir" && ! -d "$dir" ) ]]; then conflict "$dir"; fi
done
for file in .hdeck core/*.py core/hdeck core/*.conf harness-deck/SKILL.md harness-deck/agents/openai.yaml; do
    path="$dest/$file"
    if [[ -L "$path" || ( -e "$path" && ! -f "$path" ) ]]; then conflict "$path"; fi
    if [[ "$file" != .hdeck && ! -f "$file" ]]; then echo "Missing $file" >&2; conflicts=1; fi
done
check_parent "$dest"
check_link "$dest/core/hdeck" "$bin"
check_link "$dest/core/hdeck" "$legacy"
for base in "${bases[@]}"; do check_link "$dest/harness-deck" "$base/harness-deck"; done
if (( conflicts )); then exit 1; fi

done_steps=""
trap 'echo "安装中断。已完成${done_steps:-（无）}。请处理上方错误后重跑 ./install.sh" >&2' ERR
mkdir -p "$dest"
touch "$dest/.hdeck"
mkdir -p "$dest/core" "$dest/harness-deck/agents" "$HOME/.local/bin"
done_steps=" 安装目录"
cp core/*.py core/hdeck core/*.conf "$dest/core/"
done_steps+="、程序"
cp harness-deck/SKILL.md "$dest/harness-deck/"
cp harness-deck/agents/openai.yaml "$dest/harness-deck/agents/"
done_steps+="、技能"
link() {
    mkdir -p "$(dirname "$2")"
    if [[ ! -L "$2" || "$(readlink "$2")" != "$1" ]]; then
        ln -s "$1" "$2"
    fi
    done_steps+="、$2"
}
set -E
link "$dest/core/hdeck" "$bin"
if [[ -L "$legacy" && "$(readlink "$legacy")" == "$old_app" ]]; then unlink "$legacy"; fi
link "$dest/core/hdeck" "$legacy"
for base in "${bases[@]}"; do link "$dest/harness-deck" "$base/harness-deck"; done
"$bin" doctor
