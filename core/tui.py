"""Ghostty session navigation and modal pickers."""
import os
import sqlite3
import subprocess
import sys
import time

import engine as e
import native
from grid import GridOrder
from screen import Browser, NAMES, paint, safe, shortpath

FZF = e.win.executable("fzf") if e.WINDOWS else "/opt/homebrew/bin/fzf"


def tty():
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise e.Problem("Run hd in Windows Terminal" if e.WINDOWS else "Run hd in Ghostty")
    if not e.WINDOWS and os.environ.get("TMUX"):
        raise e.Problem("Open hd in a separate Ghostty tab")


def picker(lines, options):
    if not FZF:
        raise e.Problem("Install fzf and add it to PATH")
    env = {k: v for k, v in os.environ.items() if not k.startswith("FZF_")}
    args = [FZF, "--ansi", "--read0", "--print0", "--layout=reverse", "--no-sort", "--no-multi",
            "--cycle", "--delimiter=\\t", "--accept-nth=1", "--with-nth=2..", "--pointer=▎",
            "--info=hidden", "--no-scrollbar", "--padding=1,2", "--header-first", "--bind=right:accept,left:abort",
            "--color=fg+:-1,bg+:-1,hl:115,hl+:115,pointer:115,prompt:115,header:248,border:240",
            *options]
    data = "".join(line + "\0" for line in lines).encode()
    out = subprocess.run(args, input=data, env=env, stdout=subprocess.PIPE)
    if out.returncode in (1, 130, -2):
        return ""
    if out.returncode:
        raise e.Problem("fzf exited with status " + str(out.returncode))
    return out.stdout.decode().rstrip("\0")


def choose_kind(mode):
    op, key = Browser(picker=mode).run()
    return key[1:] if op == "open" else ""


def actions(selected):
    options = [("new", "New", "n"), ("history", "History", "h")]
    if selected and not selected.startswith("+"):
        options += [("open", "Focus input", "→"), ("rename", "Rename", "e"),
                    ("close", "End session", "d")]
    return picker([op + "\t" + name.ljust(18) + paint(hint, 245) for op, name, hint in options],
                  ["--no-input", "--header=Actions\n"])


def confirm(question, yes):
    return picker(["no\tCancel", "yes\t" + paint(yes, 215)],
                  ["--header=" + safe(question) + "\n", "--no-input"]) == "yes"


def start(kind, cwd, ident=""):
    return e.create(kind, cwd=cwd, resume=ident)


def reopen(item, ident):
    return e.create(item["kind"], key=item["id"], cwd=item["cwd"], title=item["title"],
                    resume=ident, model=item["model"], replace_target=item["target"])


def matching_session(kind, cwd, ident):
    ended = None
    live = e.panes()
    for i in e.items():
        if i["kind"] != kind:
            continue
        found = live.get(i["target"])
        i = native.identify(e.refresh_session(i, found))
        if i["native"] == ident:
            if found and not found["dead"]:
                return i, None
            if not ended and i["cwd"] == cwd:
                ended = i
    return None, ended


def recall(kind, cwd, *, replace=None):
    records = native.history(kind, cwd, 80)
    if not records:
        raise e.Problem("No history here · " + NAMES[kind])
    options = [j["id"] + "\t" + paint(time.strftime("%m-%d %H:%M", time.localtime(j["updated"])), 244) +
               "   " + safe(j["title"]) for j in records]
    choice = picker(options, ["--prompt=/ ", "--header=" + NAMES[kind] + "   " + shortpath(cwd) + "\n"])
    if not choice:
        return None
    active, ended = matching_session(kind, cwd, choice)
    if active:
        return active
    if ended or replace:
        return reopen(ended or replace, choice)
    return start(kind, cwd, choice)


def perform(op, key, *, displayed_target=None):
    """Return the chosen registration, or None to go back to the invoking menu."""
    if op == "new":
        kind = choose_kind(op)
        return start(kind, os.getcwd()) if kind else None
    if op == "history":
        if key.startswith("+"):
            return recall(key[1:], os.getcwd())
        while kind := choose_kind(op):
            chosen = recall(kind, os.getcwd())
            if chosen:
                return chosen
        return None
    if key.startswith("+"):
        return start(key[1:], os.getcwd()) if op == "open" else None
    i = e.load(key)
    if displayed_target is not None:
        e.check_destination(i, displayed_target)
    if op == "close":
        pane = e.panes().get(i["target"])
        scope = " in all windows" if pane and pane["attached"] else ""
        if not confirm("End " + native.display_title(i) + scope + "?", "End session"):
            return None
        e.remove(key, confirmed_target=e.destination(i))
    elif op == "rename":
        expected = e.destination(i)
        title = picker([], ["--prompt=" + safe(native.display_title(i)) + "  →  ",
                            "--bind=enter:accept-or-print-query,left:backward-char,right:forward-char"]).strip()
        if not title:
            return None
        with e.locked(key):
            i = e.load(key)
            e.check_destination(i, expected)
            pane = e.panes().get(i["target"])
            if pane and not pane["dead"]:
                i = e.refresh_session(i, pane, under_lock=True)
                e.check_destination(i, expected)
            i["title"] = safe(title)[:90]
            i["auto_title"] = False
            if pane:
                e.label(i)
            e.save(i)
    elif op == "open":
        p = e.panes().get(i["target"])
        if p and not p["dead"]:
            return i
        i = native.identify(i)
        tail = e.capture(i, e.EXIT_HISTORY, join=True) if p else ""
        ident, reason = native.recovery(i, tail)
        if reason:
            choice = picker(["new\tStart a new conversation here", "history\tChoose from project history"],
                            ["--no-input", "--header=" + reason + " · " + NAMES[i["kind"]] +
                             " · " + safe(key) + "\n" + shortpath(i["cwd"]) + "\n"])
            if choice == "new":
                return reopen(i, "")
            if choice == "history":
                return recall(i["kind"], i["cwd"], replace=i)
            return None
        label = native.display_title(i)
        if i["native"] != ident:
            label += " · " + ident
        if not confirm("Resume " + label + "?", "Resume"):
            return None
        active, _ = matching_session(i["kind"], i["cwd"], ident)
        return active or reopen(i, ident)
    return i


def menu(last="", focus=False):
    tty()
    focus_target = None
    if last:
        # The registration is still useful after the tmux server has exited.
        initial = e.load(last)
        if focus:
            focus_target = e.destination(e.refresh_session(initial, e.panes().get(initial["target"])))
    note = ""
    query = None
    order = GridOrder()
    while True:
        try:
            browser = Browser(last, note, query, order=order)
            op, key = browser.run(focus_target)
            if op == "quit":
                return
            last, note, query, focus_target = key, "", browser.query, None
            choices = iter(lambda: actions(key), "") if op == "actions" else [op]
            for choice in choices:
                # A picker can outlive the conversation it was opened for.
                selected = browser.shown[browser.pos] if browser.shown else None
                target = (e.destination(selected) if choice in ("open", "close", "rename")
                          and selected and selected.get("target") else None)
                chosen = perform(choice, key, displayed_target=target)
                if chosen:
                    last = chosen["id"]
                    if choice in ("open", "new", "history"):
                        focus_target = e.destination(chosen)
                    break
            if last != key:
                query = None
        except (e.Problem, OSError, ValueError, sqlite3.Error, subprocess.SubprocessError) as ex:
            focus_target = None
            note = str(ex)
            time.sleep(.1)
        except KeyboardInterrupt:
            focus_target = None
