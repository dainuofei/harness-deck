#!/bin/bash
set -eu
cd "$(dirname "$0")"
dest="$HOME/.local/share/harness-deck"
bin="$HOME/.local/bin/hd"
legacy="$HOME/.local/bin/hdeck"
for tool in /opt/homebrew/bin/fzf /opt/homebrew/bin/tmux; do
    if ! test -x "$tool"; then echo "Missing $tool" >&2; exit 1; fi
done
if ! test -d "$dest" && { test -e "$dest" || test -L "$dest"; }; then
    echo "Existing path preserved: $dest" >&2; exit 1
fi
if test -d "$dest" && ! test -f "$dest/.hdeck"; then
    echo "Existing directory preserved: $dest" >&2;exit 1
fi
mkdir -p "$dest/core" "$dest/harness-deck/agents" "$HOME/.local/bin"
touch "$dest/.hdeck"
cp core/*.py core/hdeck core/*.conf "$dest/core/"
cp harness-deck/SKILL.md "$dest/harness-deck/"
cp harness-deck/agents/openai.yaml "$dest/harness-deck/agents/"
link() {
    mkdir -p "$(dirname "$2")"
    if [ -L "$2" ] && [ "$(readlink "$2")" = "$1" ]; then return; fi
    if [ -e "$2" ] || [ -L "$2" ]; then echo "Existing path preserved: $2" >&2; return 1; fi
    ln -s "$1" "$2"
}
if test -L "$legacy" && test "$(readlink "$legacy")" = "$HOME/Applications/Harness Deck.app/Contents/Resources/core/hdeck"; then
    unlink "$legacy"
fi
link "$dest/core/hdeck" "$bin"
link "$dest/core/hdeck" "$legacy"
for base in "$HOME/.agents/skills" "$HOME/.codex/skills" "$HOME/.claude/skills" "$HOME/.config/opencode/skills" "$HOME/.gemini/antigravity-cli/skills" "$HOME/.gemini/config/skills"; do
    link "$dest/harness-deck" "$base/harness-deck"
done
"$bin" doctor
