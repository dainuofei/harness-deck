"""Versioned access to a tmux grid. Only the controller interprets its contents."""
import json

import engine as e
import native
import preview

# Numeric shortcuts are literal input and require the same fresh grid as paste.
KEYS = e.KEYS + tuple("0123456789")


def _frame(item, pane):
    # Include attributes and cursor-only changes. A selector may change only
    # the background colour of a row while the entire text stays identical.
    target = "=" + item["target"] + ":"
    meta, _, raw = e.tm("display-message", "-p", "-t", target,
                        "#{pane_id} #{pane_dead} #{pane_width} #{pane_height} "
                        "#{cursor_x} #{cursor_y} #{cursor_flag} #{bracket_paste_flag} #{alternate_on}",
                        ";", "capture-pane", "-p", "-e", "-N", "-t", target).partition("\n")
    pid, dead, width, height, x, y, visible, paste, alt = meta.split()
    if pid != pane["pane"] or dead != "0" or not raw.strip():
        raise e.Problem("原终端已更换、退出或尚无画面")
    cursor = dict(x=int(x), y=int(y), visible=visible == "1")
    return raw, dict(pane=pid, cols=int(width), rows=int(height), cursor=cursor,
                     bracketed=paste == "1", alternate=alt == "1")


def _render(raw):
    # SGR transitions are terminal metadata, not markup from the conversation.
    lines, styles = [], []
    for y, cells in enumerate(preview._grid(raw)):
        lines.append("".join(char for char, _, _ in cells).rstrip(" "))
        x, previous = 0, ""
        for _, width, (style, _) in cells:
            if style != previous:
                styles.append([y, x, style])
                previous = style
            x += width
    return dict(text="\n".join(lines), styles=styles)


def _scope(item):
    return e.revision(json.dumps([e.destination(item), item.get("native"), item.get("turn")]))


def _snapshot(key, initial, request):
    item = e.load(key)
    pane = e.getpane(item)
    item = e.refresh_session(item, pane, under_lock=True)
    if _scope(initial) != _scope(item):
        raise e.Problem("窗口、对话或任务已更换，请重新读屏")
    if request and not pane.get("unresolved"):
        state, source = "attention", "native"
    else:
        state, source = e.classify(item, pane)
    raw, info = _frame(item, pane)
    info["unresolved"] = bool(item.get("native") and pane.get("unresolved"))
    scope = _scope(item)
    if request:
        scope = e.revision(json.dumps([scope, request]))
    stamp = [scope, item.get("entered"), item.get("screen_input"), info, state, source, request, raw]
    rev = "screen-" + e.revision(json.dumps(stamp, ensure_ascii=False))
    info.update(id=key, kind=item["kind"], rev=rev, scope=scope, state=state,
                state_source=source, request=request[0] if request else None)
    return item, info, raw


def _prepare(key):
    # Keep the optional native query outside the shared input lock.
    item = e.link_pending(e.load(key))
    item = e.refresh_session(item, e.getpane(item))
    request = None
    if item["kind"] == "opencode":
        request = native.opencode_pending(item, permission_first=True)
    return item, request


def read(key):
    initial, request = _prepare(key)
    with e.locked():
        _, info, raw = _snapshot(key, initial, request)
    return dict(info, **_render(raw))


def act(key, expected, *, keys=None, text=None):
    """One guarded action, never submit implicitly or run a sequence blind."""
    if not expected or not expected.startswith("screen-"):
        raise e.Problem("请先用 hd read --screen 读取完整画面")
    if text is not None:
        text = e.clean(text)
        if keys or "\n" in text or "\t" in text:
            raise e.Problem("只可粘贴一行文字，切换焦点和提交须单独按键")
    elif not keys or len(keys) != 1 or keys[0] not in KEYS:
        raise e.Problem("每次只按一个键，随后重新读屏")
    initial, request = _prepare(key)
    with e.locked():
        item, info, _ = _snapshot(key, initial, request)
        if info["rev"] != expected:
            raise e.Problem("目标、状态或画面已变，请重新读屏。未输入")
        if info["unresolved"]:
            raise e.Problem("暂时无法确认当前对话，请重新读屏")
        if info["request"] == "permission":
            raise e.Problem("原生权限请求需要用户处理")
        if text is not None and not info["bracketed"]:
            raise e.Problem("当前终端未启用受保护的粘贴模式")
        # Invalidate the read even if the client ignores a key or redraws the
        # same frame. No answer text or screen contents go in the registration.
        item["screen_input"] = item.get("screen_input", 0) + 1
        e.save(item)
        if text is not None:
            e.paste(item, text.encode(), pane=info["pane"])
        else:
            e.tm("send-keys", "-c", "", "-t", info["pane"], keys[0])
    return dict(id=key, sent=True, before=expected)
