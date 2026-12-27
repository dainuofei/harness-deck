"""Ghostty session navigation. Use a direct tmux client only for full screen."""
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


def adjacent(key, offset):
    panes = e.panes()
    ids = [i["id"] for i in e.items() if not panes.get(i["target"], {"dead": True})["dead"]]
    return ids[(ids.index(key) + offset) % len(ids)] if key in ids else key


def attach(key, take=False):
    tty()
    env = e.ENV.copy()
    for name in ("TERM", "TERMINFO", "TERMINFO_DIRS", "COLORTERM", "TERM_PROGRAM", "TERM_PROGRAM_VERSION"):
        if name in os.environ:
            env[name] = os.environ[name]
    # Running Deck servers can predate this version. The extra table applies
    # only to the viewing client. The native editor always keeps its arrows.
    e.tm("source-file", str(e.BASE / "view.conf"))
    while True:
        i = e.load(key)
        p = e.getpane(i)
        if take:
            i = e.handoff(key, True)
        flags = [] if take else (["-r"] if p["attached"] else ["-f", "read-only"])
        cmd = e.TM + ["attach-session", "-E", *flags, "-t", "=" + i["target"]]
        if not take:
            cmd += [";", "switch-client", "-T", "deck-view"]
        code = subprocess.run(cmd, env=env).returncode
        if not take and code in (43, 44):
            key = adjacent(key, -1 if code == 43 else 1)
        elif not take and code == 45:
            # A detached draft may still have a manual lock. Never release
            # another client's live editor from a read-only view.
            if e.load(key)["manual"] and not e.writers(i):
                e.handoff(key, False)
        elif code == 42:
            if take:
                e.handoff(key, False)
            take = not take
        else:
            return key


def picker(lines, options):
    env = {k: v for k, v in os.environ.items() if not k.startswith("FZF_")}
    args = [FZF, "--ansi", "--read0", "--print0", "--layout=reverse", "--no-sort", "--no-multi",
            "--cycle", "--delimiter=\\t", "--accept-nth=1", "--with-nth=2..", "--pointer=▎",
            "--info=hidden", "--no-scrollbar", "--padding=1,2", "--header-first", "--bind=right:accept,left:abort",
            "--color=fg+:-1,bg+:-1,hl:115,hl+:115,pointer:115,prompt:115,header:248,border:240",
            *options]
    out = subprocess.run(args, input=("\0".join(lines) + "\0").encode(), env=env, stdout=subprocess.PIPE)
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
        options += [("open", "Full screen", "→"), ("take", "Take over", "t"),
                    ("release", "Release", "r"), ("rename", "Rename", "e"),
                    ("close", "End session", "d")]
    options.append(("quit", "Quit", "q"))
    return picker([op + "\t" + name.ljust(18) + paint(hint, 245) for op, name, hint in options],
                  ["--no-input", "--header=Actions\n"])


def confirm(question, yes):
    return picker(["no\tCancel", "yes\t" + paint(yes, 215)],
                  ["--header=" + safe(question) + "\n", "--no-input"]) == "yes"


def start(kind, cwd, ident="", title=""):
    i = e.create(kind, cwd=cwd, resume=ident, title=title)
    return attach(i["id"], True)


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
                return attach(i["id"])
    return start(kind, cwd, choice, next((x["title"][:32] for x in records if x["id"] == choice), ""))


def menu():
    tty()
    last = note = ""
    while True:
        try:
            op, key = Browser(last, note).run()
            last, note = key, ""
            if op == "actions":
                op = actions(key)
            if op == "quit":
                return
            if not op:
                continue
            if op == "new":
                k = choose_kind("New   " + shortpath(os.getcwd()))
                if k:
                    last = start(k, os.getcwd())
                continue
            if op == "history":
                k = key[1:] if key.startswith("+") else choose_kind("History   " + shortpath(os.getcwd()))
                if k:
                    last = recall(k, os.getcwd()) or key
                continue
            if key.startswith("+"):
                if op in ("open", "take"):
                    last = start(key[1:], os.getcwd())
                continue
            i = e.load(key)
            if op == "release":
                e.handoff(key, False)
            elif op == "close":
                pane = e.panes().get(i["target"])
                scope = " in all windows" if pane and pane["attached"] else ""
                if confirm("End " + i["title"] + scope + "?", "End session"):
                    e.remove(key, confirmed_target=i["target"])
            elif op == "rename":
                title = input(safe(i["title"]) + "  →  ").strip()
                if title:
                    with e.locked():
                        i = e.load(key)
                        i["title"] = safe(title)[:90]
                        if i["target"] in e.panes():
                            e.label(i)
                        e.save(i)
            elif op in ("open", "take"):
                p = e.panes().get(i["target"])
                if p and not p["dead"]:
                    last = attach(key, op == "take")
                else:
                    ident = native.identify(i)["native"]
                    if ident and confirm("Resume " + i["title"] + "?", "Resume"):
                        last = start(i["kind"], i["cwd"], ident, i["title"])
                    elif not ident:
                        last = recall(i["kind"], i["cwd"]) or key
        except (e.Problem, OSError, ValueError, sqlite3.Error, subprocess.SubprocessError) as ex:
            note = str(ex)
            time.sleep(.1)
        except KeyboardInterrupt:
            pass
