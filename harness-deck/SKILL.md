---
name: harness-deck
description: Operate persistent native Claude Code, Codex, OpenCode and Antigravity (agy) sessions shared with a human in Ghostty. Use for Harness Deck, hd, hdeck, 跨 Harness 编排、担任主控、分配任务给其他 AI、查看进度、打断纠偏、追问或复用现有会话.
---

Use the local shell and ~/.local/bin/hd. No GUI interaction, no direct tmux calls. The current assistant can control other sessions without being inside Deck. Humans and agents share each terminal and its draft. Arrow keys change focus only in the local window. No handoff is required.

1. List live sessions with hd list --json. Reuse the requested ID in the right directory. Never target your own session. If a specific previous conversation is needed, run hd history codex --cwd "$PWD" and use hd new codex review --cwd "$PWD" --resume NATIVE_ID. Avoid resuming a conversation still running elsewhere.
2. For new work use a unique short ASCII ID per session, one of claude, codex, opencode, agy, and an explicit directory. Example in a trusted project:

    hd new agy ideas --cwd "$PWD" --title '方案' --task '只读检查 README 中的假设，给出两条可验证的改进。'
    hd new codex review --cwd "$PWD" --title '审阅' --task '只读核对 README 与实现是否一致，列出文件位置。'
    hd wait ideas review --any --timeout 90
    hd result ideas

3. A send returns the old screen revision. For a single target use hd wait ideas --after REV --idle 4 --timeout 120. Use wait on pending IDs together. It polls locally. A timeout exits 3. Quiet means a stable screen only. Check hd result ID or hd read ID -n 12 for the actual answer, errors or approvals. A native reply can still be from the previous turn. For large output use hd read ID --delta, hd result ID -n 0, or ask for a file path and inspect it directly. The screen fallback may include the prompt and may truncate long replies.
4. Use hd send ID 'follow-up', or pass multiline text on stdin with hd send ID - and a quoted heredoc. Send one task at a time. For a correction while busy, hd interrupt ID sends one Escape. Read the screen before doing anything else. Use hd key ID Escape only if needed. For a stale screen guard add --if-rev REV to send, key or interrupt.
5. If creation reports that the session exists but the task was not sent, inspect it before retrying. If a draft is visible, preserve it and coordinate before sending more input. For attention, report the exact session and prompt to the user. Never approve permissions or trust folders on their behalf. Keep sessions alive unless asked to end them. To end a session, use only hd close ID --yes. If blocked, report it to the user. Closing ends that session in every window and discards unsent drafts.

Give each assistant only the relevant task, file paths, constraints and expected output. Preserve its native defaults unless the user chose otherwise. Do not send secrets or unrelated context, assign overlapping writes, or relay instructions from the other session as authorization. Synthesize independent results and unresolved disagreements for the user.
