"""Versioned access to a tmux grid. Only the controller interprets its contents."""
import contextlib
import json
import re
import time

import engine as e
import native
import preview
import tasks


class SnapshotChanged(e.Problem):
    """The identity changed between preparation and the locked capture."""

class EmptyFrame(e.Problem):
    """The same live pane has yet to paint a usable frame."""

# tmux silently types unrecognized key names. Parse a single, explicit key
# instead of passing unchecked strings (including tmux command separators).
NAMED = frozenset(e.KEYS + ("Delete", "DC", "Insert", "IC", "NPage", "PPage",
                            "Backspace", "Esc", "Return"))
ALIASES = {"Backspace": "BSpace", "Esc": "Escape", "Return": "Enter",
           "Delete": "DC", "Insert": "IC", "S-Tab": "BTab"}


def key_name(name):
    if len(name) == 1 and name.isprintable():
        return name
    mods = []
    while len(name) > 2 and name[:2] in ("C-", "M-", "S-"):
        if name[0] in mods:
            raise e.Problem("组合键的修饰符重复")
        mods.append(name[0])
        name = name[2:]
    if not (name in NAMED or re.fullmatch(r"F(?:[1-9]|1[0-9]|2[0-4])", name)
            or (mods and re.fullmatch(r"[!-~]", name))):
        raise e.Problem("未知按键，请传入单个字符、功能键或 C-、M-、S- 组合键")
    # tmux accepts only F1..F12. Use the xterm shifted function keys for
    # the second bank, otherwise tmux types the letters 'F13' into the tty.
    if re.fullmatch(r"F(?:1[3-9]|2[0-4])", name):
        name = "F" + str(int(name[1:]) - 12)
        if "S" not in mods:
            mods.append("S")
    key = "".join(m+"-" for m in mods) + ALIASES.get(name, name)
    return ALIASES.get(key, key)


def key_bytes(name):
    """Use literal bytes for characters and lossless CSI-u for ambiguous chords."""
    if len(name) == 1:
        return name.encode()
    mods = set()
    while len(name) > 2 and name[:2] in ("C-", "M-", "S-"):
        mods.add(name[0])
        name = name[2:]
    if not mods:
        return None
    if mods == {"S"} and len(name) == 1 and name.isalpha():
        return name.upper().encode()
    # Legacy terminals collapse Shift+Enter to a submit. Encode the actual
    # chord even when the destination hasn't enabled tmux extended keys.
    code = {"Enter": 13, "Tab": 9, "BSpace": 127, "Space": 32, "Escape": 27}.get(name)
    if len(name) == 1 and ("S" in mods or ("C" in mods and name.isdigit())):
        code = ord(name)
    if code and ("S" in mods or "C" in mods and name != "Space"):
        flags = 1 + sum({"C": 4, "M": 2, "S": 1}[m] for m in mods)
        return f"\033[{code};{flags}u".encode()
    return None


def pointer(info, action, x, y, end=None, count=1):
    if not info["mouse"]:
        raise e.Problem("原生客户端未启用鼠标，请使用键盘或 read --history")
    if (action == "drag") != bool(end):
        raise e.Problem("拖动须指定 --to X Y，其他操作不使用 --to")
    if not 1 <= count <= 100 or (count != 1 and not action.startswith("scroll-")):
        raise e.Problem("滚动次数需为 1–100，其他操作每次只执行一次")

    def packet(button, col, row, up=False):
        if not (0 <= col < info["cols"] and 0 <= row < info["rows"]):
            raise e.Problem("坐标超出窗格范围，左上角是 0 0")
        if info["sgr_mouse"]:
            return f"\033[<{button};{col+1};{row+1}{'m' if up else 'M'}".encode()
        if max(col, row) >= 223:
            raise e.Problem("坐标超出旧式终端鼠标范围")
        return b"\033[M" + bytes([35 if up else 32+button, col+33, row+33])

    button = {"click": 0, "middle": 1, "right": 2, "drag": 0, "scroll-up": 64, "scroll-down": 65}[action]
    down = packet(button, x, y)
    if button >= 64:
        return down * count
    if end:
        return down + packet(32, *end) + packet(button, *end, up=True)
    return down + packet(button, x, y, up=True)


def _frame(item, pane):
    # Include attributes and cursor-only changes. A selector may change only
    # the background colour of a row while the entire text stays identical.
    if e.WINDOWS:
        frame=e.win.frame(item)
        p=frame["info"]
        if p["pane"]!=pane["pane"] or p["dead"]:
            raise e.Problem("原终端已更换或退出")
        if not frame["plain"].strip():
            raise EmptyFrame("终端尚无画面")
        info={k:p[k] for k in ("pane","mouse","sgr_mouse","appkeys","cols","rows","alternate")}
        info.update(cursor={k:p[k] for k in ("x","y","visible")}, bracketed=p["paste"])
        return frame["raw"],info
    target = "=" + item["target"] + ":"
    meta, _, raw = e.tm("display-message", "-p", "-t", target,
                        "#{pane_id} #{pane_dead} #{pane_width} #{pane_height} "
                        "#{cursor_x} #{cursor_y} #{cursor_flag} #{bracket_paste_flag} #{alternate_on} "
                        "#{mouse_any_flag} #{mouse_sgr_flag} #{keypad_cursor_flag}",
                        ";", "capture-pane", "-p", "-e", "-N", "-t", target).partition("\n")
    pid, dead, width, height, x, y, visible, paste, alt, *modes = meta.split()
    if pid != pane["pane"] or dead != "0":
        raise e.Problem("原终端已更换或退出")
    if not raw.strip():
        raise EmptyFrame("终端尚无画面")
    cursor = dict(x=int(x), y=int(y), visible=visible == "1")
    mouse, sgr, appkeys = modes or ["0", "0", "0"]
    return preview.LINK.sub("", raw), dict(
        pane=pid, mouse=mouse == "1", sgr_mouse=sgr == "1", appkeys=appkeys == "1",
        cols=int(width), rows=int(height), cursor=cursor,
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
    return e.revision(json.dumps([e.destination(item), item.get("native"), item.get("turn"), item.get("human_input")]))


def _snapshot(key, initial, *, details=False):
    item = e.load(key)
    pane = e.getpane(item)
    item = e.refresh_session(item, pane, under_lock=True)
    if _scope(initial) != _scope(item):
        raise SnapshotChanged("窗口、对话或任务已更换，请重新读屏")
    request = None
    forms = []
    if item["kind"] == "opencode" and not pane.get("unresolved"):
        request = native.opencode_pending(item, permission_first=True, forms=forms)
    if request:
        state, source = "attention", "native"
    else:
        state, source = e.classify(item, pane)
    if state == "attention" and pane.get("codex_questions"):
        request = ("form", pane["codex_questions"])
    raw, info = _frame(item, pane)
    if not request:
        panel=e.interface(item,dict(pane,visible=info["cursor"]["visible"]),preview.SGR.sub("",raw))
        if panel=="approval":
            state,source,request="attention","interface",("permission","workspace")
        elif panel in ("starting","error"):
            state,source=panel,"interface"
    info["unresolved"] = bool(item.get("native") and pane.get("unresolved"))
    scope = _scope(item)
    turn = pane.get("codex_turn")
    if not turn and tasks.queued(item):
        turn = pane.get("native_start")
    cursor = info["cursor"]
    batch=None
    if e.task_id(item) and not item.get("awaiting_input"):
        field=(raw,cursor["x"],cursor["y"],cursor["visible"]) if item.get("interrupted_at") else None
        batch=tasks.Batch(item,state,unresolved=info["unresolved"],field=field)
        if turn and batch.native_turn and batch.native_turn!=turn:
            raise SnapshotChanged("原生任务已切换，请重新读屏")
    # The displayed owner must come from exactly the observation that
    # generated the revision. Claude can advance without changing its clock.
    if request or turn or batch:
        scope = e.revision(json.dumps([scope,turn,request,batch.anchor() if batch else None]))
    grid = e.operation_grid(item["kind"], raw, cursor["x"], cursor["y"], cursor["visible"])
    position = e.operation_cursor(item["kind"], grid, cursor["x"], cursor["y"], cursor["visible"])
    stamp = [scope, item.get("entered"), item.get("screen_input"), dict(info, cursor=position),
             state, source, request, grid]
    rev = "screen-" + e.revision(json.dumps(stamp, ensure_ascii=False))
    info.update(id=key, kind=item["kind"], rev=rev, scope=scope, state=state,
                state_source=source, request=request[0] if request else None)
    if details:
        # A key consumes a revision even if it was ignored. Feedback must
        # compare actual terminal cells independently of that input counter.
        info.update(_paint=e.revision(repr((position,grid,info["rows"],info["cols"]))),
                    _turn=turn,_item=item,_forms=forms,_batch=batch)
    return item, info, raw


def _prepare(key):
    # Native linking may itself acquire the registration lock.
    item = e.link_pending(e.load(key))
    return e.refresh_session(item, e.getpane(item))


def read(key):
    initial = _prepare(key)
    with e.locked(key):
        _, info, raw = _snapshot(key, initial)
    return dict(info, **_render(raw))

def from_read(key,expected):
    """Upgrade a plain read guard from one locked frame, without sending a key."""
    initial=_prepare(key)
    with e.locked(key):
        item,info,raw=_snapshot(key,initial)
        cursor=info["cursor"]
        meta=[cursor["x"],cursor["y"],int(cursor["visible"]),info["pane"],info["cols"],
              int(info["bracketed"]),int(info["alternate"]),int(info["mouse"]),int(info["appkeys"]),info["rows"]]
        if e.screen_revision(item,e.Screen(raw," ".join(map(str,meta))))!=expected:
            raise e.Problem("画面已变，请先重新读取。未输入")
        if info["state"]=="attention":
            raise e.Problem("交互界面请先用 inspect 核对")
        return info["rev"]


def act(key, expected, *, keys=None, chord=False, text=None, literal=False, multiline=False,
        mouse=None, size=None, interrupt=None, same_form=None, resuming=False):
    """Consume one version. Never submit implicitly or run a sequence blind."""
    if not expected or not expected.startswith("screen-"):
        raise e.Problem("请先用 hd read --screen 读取完整画面")
    if sum(x is not None for x in (keys, text, mouse, size)) != 1:
        raise e.Problem("每次只执行一个操作")
    if text is not None:
        if literal:
            if not text or not text.isprintable() or len(text.encode()) > 100000:
                raise e.Problem("逐字输入只接受可打印字符，最多 100000 字节")
        else:
            text = e.clean(text)
            if not multiline and ("\n" in text or "\t" in text):
                raise e.Problem("多行草稿请加 --multiline，提交须单独按键")
    if chord:
        if not keys or len(keys)!=2 or keys[0]!="C-x" or not re.fullmatch("[a-z]|C-s",keys[1]):
            raise e.Problem("原生前缀快捷键需为 C-x 加单个小写字母或 C-s")
    elif keys is not None:
        if len(keys) != 1:
            raise e.Problem("每次只按一个键，随后重新读屏")
        name = key_name(keys[0])
    if size and not (2 <= size[0] <= 1000 and 2 <= size[1] <= 500):
        raise e.Problem("窗格宽度应为 2–1000 列，高度应为 2–500 行")
    initial = _prepare(key)
    with e.locked(key):
        item, info, raw = _snapshot(key, initial)
        if interrupt is not None:
            original=interrupt["_item"]
            cursor=info["cursor"]
            if ((interrupt.get("_strict") and info["rev"]!=expected)
                    or keys!=["Escape"] or info["state"]!="busy" or info["state_source"]!="native"
                    or info["scope"]!=interrupt["scope"] or info["pane"]!=interrupt["pane"]
                    or item.get("screen_input")!=original.get("screen_input")
                    or item.get("entered")!=original.get("entered") or not info["bracketed"]
                    or e.visible_draft(item,raw,cursor["x"],cursor["y"],cursor["visible"])):
                raise e.Problem("生成已结束，或任务、输入框已变化，未中断")
            if interrupt.get("second") and "esc again to interrupt" not in _render(raw)["text"].splitlines()[-1]:
                raise e.Problem("二次中断提示已消失，未再次按键")
        elif info["rev"] != expected and not (same_form and same_form(item,info,raw)):
            raise e.Problem("目标、状态或画面已变，请重新读屏。未输入")
        if info["unresolved"]:
            raise e.Problem("暂时无法确认当前对话，请重新读屏")
        if info["request"] == "permission":
            raise e.Problem("原生权限请求需要用户处理")
        if chord:
            cursor=info["cursor"]
            supported=(item["kind"]=="opencode" and len(keys[1])==1 or
                       item["kind"]=="claude" and keys[1]=="C-s")
            if (not supported or info["state"] not in ("idle","busy") or info["request"]
                    or not info["bracketed"] or e.visible_draft(item,raw,cursor["x"],cursor["y"],cursor["visible"])):
                raise e.Problem("未确认该客户端快捷键或空输入框，未输入")
        if text is not None and not literal and not info["bracketed"]:
            raise e.Problem("当前终端未启用受保护的粘贴模式")
        if mouse:
            data = pointer(info, *mouse)
        # Invalidate even if the key is ignored or redraws an identical frame.
        item["screen_input"] = item.get("screen_input", 0) + 1
        # The grid at Home is identical for a blank and a spaces-only
        # field. Remember known whitespace across cursor-only navigation.
        if (text is not None and text.isspace()) or keys==["Space"]:
            item["space_input"]=True
        elif not size and keys not in (["Home"],["End"],["Left"],["Right"],["C-a"],["C-e"]):
            item.pop("space_input",None)
        if interrupt is not None and item.get("turn"):
            item["interrupted_at"]=item["screen_input"]
            batch=interrupt.get("_batch")
            item["interrupt_pending"]=batch.pending if batch else []
        elif (size is not None and item.get("interrupted_at")
              and item["interrupted_at"]==item["screen_input"]-1):
            # Resizing invalidates the old frame, but cannot edit a draft.
            # Require another full fingerprint match on the new grid.
            item["interrupted_at"]=item["screen_input"]
        e.save(item)
        pane = info["pane"]
        if size is not None:
            if e.WINDOWS:
                e.win.request(pane,"resize",size=size)
            elif size:
                e.tm("resize-window", "-t", pane, "-x", str(size[0]), "-y", str(size[1]))
            else:
                e.tm("set-option", "-wu", "-t", pane, "window-size")
        elif mouse:
            e.paste(item, data, raw=True, pane=pane)
        elif text is not None:
            e.paste(item, text.encode(), raw=literal, pane=pane)
        elif chord:
            e.send_keys(pane,*keys)
        elif (data := key_bytes(name)) is not None:
            e.paste(item, data, raw=True, pane=pane)
        else:
            enter = name in ("Enter", "C-m") and info["state"] != "attention"
            cursor = info["cursor"]
            field = raw, cursor["x"], cursor["y"], cursor["visible"]
            chat = enter and e.chat_enter(*field) and e.has_draft(item["kind"], *field)
            if enter and resuming: submitted=time.time()
            with e.manual_submit(item, chat=chat) if enter and not resuming else contextlib.nullcontext():
                # tmux treats a trailing semicolon as a command separator.
                e.send_keys(pane, name.removesuffix(";")+"\\;" if not e.WINDOWS and name.endswith(";") else name)
            if enter and resuming:
                # A queued native user input already has a task. An anonymous
                # Enter boundary here would detach it just as it starts.
                item.pop("interrupted_at",None)
                item.pop("interrupt_pending",None)
                item.pop("retracted",None)
                item["sent"]=submitted
                if resuming.get("retry"):
                    e.begin_turn(item)
                    item["turn"]=[resuming["fp"],int(submitted*1000)]
                    item["busy_seen"]=False
                elif not resuming.get("menu"):
                    item["followups"][e.task_id(item)]["resume"]=dict(resuming,at=int(submitted*1000))
                e.save(item)
    return dict(id=key, sent=True, before=expected)
