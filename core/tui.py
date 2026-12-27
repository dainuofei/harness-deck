"""Ghostty session navigation and modal pickers."""
import os
import sqlite3
import subprocess
import sys
import time

import engine as e
import native
from screen import Browser, NAMES, PALETTE, paint, safe, shortpath

FZF = "/opt/homebrew/bin/fzf"


def tty():
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise e.Problem("Run hd in Ghostty")
    if os.environ.get("TMUX"):
        raise e.Problem("Open hd in a separate Ghostty tab")


def picker(lines, options):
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


def choose_kind(prompt):
    return picker([k + "\t" + paint(v, PALETTE[k], True) for k, v in NAMES.items()],
                  ["--no-input", "--header=" + prompt + "\n"])


def actions(selected):
    options = [("new", "New", "n"), ("history", "History", "h")]
    if not selected.startswith("+"):
        options += [("open", "Focus input", "→"), ("rename", "Rename", "e"),
                    ("close", "End session", "d")]
    return picker([op + "\t" + name.ljust(18) + paint(hint, 245) for op, name, hint in options],
                  ["--no-input", "--header=Actions\n"])


def confirm(question, yes):
    return picker(["no\tCancel", "yes\t" + paint(yes, 215)],
                  ["--header=" + safe(question) + "\n", "--no-input"]) == "yes"


def start(kind, cwd, ident="", title=""):
    i = e.create(kind, cwd=cwd, resume=ident, title=title)
    return i["id"]


def recall(kind, cwd):
    records = native.history(kind, cwd, 80)
    if not records:
        raise e.Problem("No history here · " + NAMES[kind])
    options = [j["id"] + "\t" + paint(time.strftime("%m-%d %H:%M", time.localtime(j["updated"])), 244) +
               "   " + safe(j["title"]) for j in records]
    choice = picker(options, ["--prompt=/ ", "--header=" + NAMES[kind] + "   " + shortpath(cwd) + "\n"])
    if not choice:
        return ""
    for i in e.items():
        if i["kind"] == kind and native.identify(i)["native"] == choice:
            found = e.panes().get(i["target"])
            if found and not found["dead"]:
                return i["id"]
    return start(kind, cwd, choice, next((x["title"][:32] for x in records if x["id"] == choice), ""))


def perform(op, key):
    """Return the next selection, or None to go back to the invoking menu."""
    if op == "new":
        kind = choose_kind("New   " + shortpath(os.getcwd()))
        return start(kind, os.getcwd()) if kind else None
    if op == "history":
        if key.startswith("+"):
            return recall(key[1:], os.getcwd()) or None
        while kind := choose_kind("History   " + shortpath(os.getcwd())):
            chosen = recall(kind, os.getcwd())
            if chosen:
                return chosen
        return None
    if key.startswith("+"):
        return start(key[1:], os.getcwd()) if op == "open" else None
    i = e.load(key)
    if op == "close":
        pane = e.panes().get(i["target"])
        scope = " in all windows" if pane and pane["attached"] else ""
        if not confirm("End " + i["title"] + scope + "?", "End session"):
            return None
        e.remove(key, confirmed_target=i["target"])
    elif op == "rename":
        title = picker([], ["--prompt=" + safe(i["title"]) + "  →  ",
                            "--bind=enter:accept-or-print-query,left:backward-char,right:forward-char"]).strip()
        if not title:
            return None
        with e.locked():
            i = e.load(key)
            i["title"] = safe(title)[:90]
            if i["target"] in e.panes():
                e.label(i)
            e.save(i)
    elif op == "open":
        p = e.panes().get(i["target"])
        if p and not p["dead"]:
            return key
        ident = native.identify(i)["native"]
        if not ident:
            return recall(i["kind"], i["cwd"]) or None
        if not confirm("Resume " + i["title"] + "?", "Resume"):
            return None
        return start(i["kind"], i["cwd"], ident, i["title"])
    return key


def menu(last="", focus=False):
    tty()
    if last:
        e.getpane(e.load(last), allow_dead=not focus)
    note = ""
    query = None
    while True:
        try:
            browser = Browser(last, note, query)
            op, key = browser.run(focus)
            if op == "quit":
                return
            last, note, query, focus = key, "", browser.query, False
            choices = iter(lambda: actions(key), "") if op == "actions" else [op]
            for choice in choices:
                chosen = perform(choice, key)
                if chosen:
                    last = chosen
                    focus = choice in ("open", "new", "history")
                    break
            if last != key:
                query = None
        except (e.Problem, OSError, ValueError, sqlite3.Error, subprocess.SubprocessError) as ex:
            focus = False
            note = str(ex)
            time.sleep(.1)
        except KeyboardInterrupt:
            focus = False
