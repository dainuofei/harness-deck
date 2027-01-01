"""Private tmux or Windows ConPTY sessions for native interactive CLIs."""
import contextlib, difflib, hashlib, json, os, re, shutil, subprocess, time, uuid
from pathlib import Path
from preview import LINK, SGR
import surface
from prompt import chat_enter, focused_lines, pasted_in_editor, operation_grid, operation_cursor, chat_command, blank_cursor, codex_queue_hint, has_draft

HOME = Path.home()
BASE = Path(__file__).resolve().parent
SUITE = os.environ.get("HDECK_INSTANCE","main")
WINDOWS = os.name == "nt"
if WINDOWS:
    import msvcrt
    import win_backend as win
    ROOT = Path(os.environ.get("LOCALAPPDATA", HOME/"AppData/Local")) / "Harness Deck/instances" / SUITE
else:
    import fcntl
    ROOT = HOME / "Library/Application Support/Harness Deck" / SUITE
# Bind once, before resolving any child's --cwd. getcwd follows directory symlinks.
WORKSPACE = os.path.normcase(os.getcwd())
TM = ["/opt/homebrew/bin/tmux", "-u", "-L", "hdeck-v1-"+SUITE, "-f", str(BASE/"tmux.conf")]
KINDS = ("claude","codex","opencode","agy")
# tmux can scroll the last diagnostic off the grid when adding its exit banner.
EXIT_HISTORY = 64
TOOLS = [str(HOME/".local/bin"),"/opt/homebrew/bin","/usr/local/bin",
         "/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS",
         str(HOME/".local/share/fnm/aliases/default/bin"),"/usr/bin","/bin","/usr/sbin","/sbin"]
if WINDOWS:
    ENV = os.environ.copy()
else:
    ENV = {k:v for k,v in os.environ.items() if k in ("HOME","USER","LOGNAME","TMPDIR","SSH_AUTH_SOCK","__CF_USER_TEXT_ENCODING")}
    ENV.update(SHELL="/bin/zsh",PATH=":".join(TOOLS),TERM="xterm-256color",LANG="en_US.UTF-8",COLORTERM="truecolor")
if SUITE != "main": ENV["HDECK_INSTANCE"]=SUITE
class Problem(Exception): pass
class MissingSession(Problem): pass

def init():
    if not re.fullmatch(r"[a-z0-9-]{1,32}", SUITE):
        raise Problem("HDECK_INSTANCE 需为 1–32 个小写英文字母、数字或连字符")
    if WINDOWS: validate(SUITE)
    else: os.umask(0o077)
    ROOT.mkdir(exist_ok=True,parents=True,mode=0o700)

@contextlib.contextmanager
def locked(key=None):
    """Lock one registration. Acquire the instance lock second for cross-ID work."""
    if key is None:
        path=ROOT/"guard"
    else:
        # Match case-insensitive registration aliases, including legacy records.
        folder=workspace_dir()
        folder.mkdir(mode=0o700,exist_ok=True,parents=True)
        path=folder/("."+validate(key).lower()+".lock")
    with path.open("a+b") as f:
        if WINDOWS:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_LOCK, 1)
        else:
            fcntl.flock(f, fcntl.LOCK_EX)
        yield

def tm(*args, check=True, data=None):
    p=subprocess.run(TM+list(args),env=ENV,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                     input=data,timeout=8,cwd=HOME)
    if check and p.returncode:
        raise Problem(p.stderr.decode(errors='replace').strip() or "终端服务无响应")
    return p.stdout.decode(errors="replace")

def validate(key):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,55}",key or ""):
        raise Problem("会话 ID 需为 1–56 位英文字母、数字、_ 或 -，首位为字母或数字")
    if WINDOWS and re.fullmatch(r"(?i)con|prn|aux|nul|com[1-9]|lpt[1-9]",key):
        raise Problem("请避开 Windows 保留设备名")
    return key

def workspace_dir():
    return ROOT/"workspaces"/hashlib.sha256(os.fsencode(WORKSPACE)).hexdigest()

def registration(key, *, missing_ok=False):
    """Resolve an ID only here. Keep old files in place for already attached viewers."""
    name=validate(key)+".json"
    path=workspace_dir()/name
    try: return path,json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError: pass
    legacy=ROOT/name
    try: old=json.loads(legacy.read_text(encoding="utf-8"))
    except FileNotFoundError: old=None
    if old and owner(old)==WORKSPACE: return legacy,old
    if missing_ok: return path,None
    raise MissingSession("当前目录没有此会话 "+key)

def owner(item):
    # Old flat registrations predate --cwd being separate from the owning directory.
    return item.get("workspace") or item["cwd"]

def load(key):
    return registration(key)[1]

def save(item):
    path,previous=registration(item["id"],missing_ok=True)
    if previous is None: path.parent.mkdir(exist_ok=True,parents=True,mode=0o700)
    tmp=path.with_suffix(".tmp")
    # Discard the obsolete ownership flag as old registrations are updated.
    tmp.write_text(json.dumps({k:v for k,v in item.items() if k!="manual"},ensure_ascii=False),encoding="utf-8")
    tmp.replace(path)

def _records(paths):
    for f in paths:
        try: yield json.loads(f.read_text(encoding="utf-8"))
        except FileNotFoundError: continue  # Another view just removed an exited pane.

def items():
    folder=workspace_dir()
    entries=list(_records(folder.glob("*.json")))
    entries.extend(i for i in _records(ROOT.glob("*.json"))
                   if owner(i)==WORKSPACE and not (folder/(i["id"]+".json")).exists())
    return sorted(entries,key=lambda x:-x["created"])

def native_sessions():
    """Only for native-ID conflicts and ambiguous history, never for routing commands."""
    yield from _records(ROOT.glob("*.json"))
    yield from _records((ROOT/"workspaces").glob("*/*.json"))

def panes():
    if WINDOWS: return win.panes()
    fmt="#{session_name} #{pane_id} #{pane_dead} #{window_activity} #{pane_width} #{pane_height} #{bracket_paste_flag} #{cursor_x} #{cursor_y} #{pane_pid} #{session_attached} #{pane_dead_status} #{cursor_flag} #{alternate_on} #{pane_title}"
    result={}
    # A pane title may contain spaces or Unicode line separators.
    for line in tm("list-panes","-a","-F",fmt,check=False).split("\n"):
        if not line: continue
        s,pane,dead,activity,cols,rows,ready,x,y,pid,attached,code,visible,alternate,title=line.split(" ",14)
        result[s]=dict(pane=pane,dead=dead=="1",activity=int(activity or 0),cols=int(cols),rows=int(rows),
                       paste=ready=="1",x=int(x),y=int(y),pid=int(pid) if pid else None,
                       attached=int(attached),code=code,visible=visible=="1",alternate=alternate=="1",title=title)
    return result

def directory(cwd):
    p=Path(cwd or os.getcwd()).expanduser().resolve()
    if not p.is_dir(): raise Problem(f"找不到目录 {p}")
    return str(p)

def auto_title(i):
    # Older registrations used the public ID as the default label.
    return i.get("auto_title",i["title"]==i["id"])

def codex_window_style():
    # Control clients have no outer tty. Without a pane style tmux can
    # answer both OSC 10 and 11 with black, which Codex caches at startup.
    ghostty="/Applications/Ghostty.app/Contents/MacOS/ghostty"
    try:
        config=subprocess.check_output([ghostty,"+show-config","--changes-only=false","--no-pager"],
                                       cwd=HOME,env=ENV,stdin=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                                       text=True,errors="replace",timeout=1)
        colors=dict(re.findall(r"^(foreground|background) = (#[0-9a-fA-F]{6})$",config,re.M))
        if len(colors)==2 and colors["foreground"].lower()!=colors["background"].lower():
            return "fg={foreground},bg={background}".format(**colors)
    except (OSError,subprocess.SubprocessError):
        pass
    return "fg=#ffffff,bg=#282c34"  # Ghostty defaults for CLI-only installs.

def create(kind,key="",cwd="",title="",resume="",model="",*,replace_target=None):
    if kind not in KINDS: raise Problem("不支持的 Harness")
    cwd=directory(cwd)
    key=validate(key or (kind+"-"+uuid.uuid4().hex[:6]))
    if resume and not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{1,140}",resume):
        raise Problem("请使用原生会话 ID")
    if model and (kind=="opencode" or model.startswith("-")):
        raise Problem("请在原生界面选择模型")
    with locked(key), locked():
        path,previous=registration(key,missing_ok=True)
        live=panes() if resume or replace_target else {}
        if replace_target is not None:
            if not previous or previous["target"]!=replace_target:
                raise Problem("会话已更换，请重新确认")
            if replace_target in live and not live[replace_target]["dead"]:
                raise Problem("会话仍在运行 "+key)
            # A rename may have completed while the recovery menu was open.
            title=previous["title"]
        # On a case-insensitive volume, Desk and desk can name the same
        # registration. Check under the creation lock before starting a pane.
        elif previous:
            raise Problem("ID 已使用，请打开原会话或换一个 ID")
        if resume:
            # All workspaces share native histories and the instance creation lock.
            for i in native_sessions():
                if i["kind"]!=kind or i.get("native")!=resume: continue
                if not live.get(i["target"],{"dead":True})["dead"]:
                    if owner(i)!=WORKSPACE:
                        raise Problem("这条原生历史已在其他目录打开")
                    raise Problem("该会话已打开 "+i["id"])
        target="hd-"+uuid.uuid4().hex
        argv=[kind]
        native=resume
        if kind=="codex":
            # Private tmux title only. Leave the user's config, status line
            # and the outer terminal's hd title alone.
            argv+=["-c",'tui.terminal_title=["thread-id"]']
        if resume:
            argv += [dict(claude="--resume",codex="resume",opencode="--session",agy="--conversation")[kind],resume]
        elif kind=="claude":
            native=str(uuid.uuid4())
            argv += ["--session-id",native]
        elif kind=="opencode":
            # v2 creates this exact ID on the first real turn, not at launch.
            reserved="ses_"+uuid.uuid4().hex[:26]
            argv+=["--session",reserved]
        if model: argv+=["--model",model]
        i=dict(id=key,kind=kind,title=(title or key)[:90],cwd=cwd,workspace=WORKSPACE,created=time.time(),
               auto_title=auto_title(previous) if previous else not title,
               target=target,native=native,model=model)
        if kind=="opencode" and not resume: i["oc_reserved"]=reserved
        # Set the colours in the same command queue, before the new program
        # can query them. Scope them to this pane even on an existing server.
        if WINDOWS:
            win.start(target,cwd,argv)
        else:
            style=(";","set-option","-p","-t","="+target+":","window-style",codex_window_style()) if kind=="codex" else ()
            # A clean login shell picks up the user's PATH and native settings. Never pass prompts to a shell.
            tm("new-session","-d","-s",target,"-c",cwd,"-x","112","-y","36",
               "/bin/zsh","-lic",'exec "$@"',"hdeck",*argv,*style)
        try:
            label(i)
            save(i)
        except Exception:
            kill_session(target,check=False)
            raise
        if replace_target is not None:
            # A fresh target keeps old views and pending close confirmations
            # from acting on the replacement. Retire the dead pane only now.
            clear_reads(path)
            if replace_target in live:
                kill_session(replace_target,check=False)
    return i

def kill_session(target,check=True):
    if not WINDOWS: return tm("kill-session","-t","="+target,check=check)
    try: win.request(target,"close")
    except (Problem,OSError):
        if check: raise

def label(i):
    if WINDOWS: return  # The Windows viewer reads the registration directly.
    # A title is displayed, never evaluated as a terminal format.
    name=re.sub(r"[\x00-\x1f\x7f-\x9f#]", " ", i["title"])
    tm("set-option","-t",i["target"],"@deck-title",i["kind"]+"  /  "+name[:60])

def getpane(i,live=None,allow_dead=False):
    p=(panes() if live is None else live).get(i["target"])
    if not p or (p["dead"] and not allow_dead): raise Problem("会话已结束，请通过原生历史恢复")
    return p

def capture(i,history=0,color=False,join=False):
    if WINDOWS:
        frame=win.frame(i,history)
        return frame["raw" if color else "joined" if join else "plain"]
    opts=["-e", "-N"] if color else []
    if join: opts+=["-J"]
    if history: opts+=["-S","-"+str(min(30000,max(int(history),0)))]
    text=tm("capture-pane","-p",*opts,"-t","="+i["target"]+":")
    return text if color else text.rstrip("\n")

class Screen(str):
    """Plain physical text plus metadata captured in the same tmux queue."""
    def __new__(cls, raw, meta):
        obj=super().__new__(cls,"\n".join(row.rstrip(" ") for row in SGR.sub("",raw).split("\n")).rstrip("\n"))
        obj.raw, obj.meta=raw,meta
        return obj

    def field(self):
        x,y,visible=map(int,self.meta.split()[:3])
        return self.raw,x,y,visible


def screen_pair(i):
    if WINDOWS:
        frame=win.frame(i)
        p=frame["info"]
        meta=[p["x"],p["y"],int(p["visible"]),p["pane"],p["cols"],int(p["paste"]),
              int(p["alternate"]),int(p["mouse"]),int(p["appkeys"]),p["rows"]]
        return Screen(frame["raw"]," ".join(map(str,meta))),frame["joined"]
    target="="+i["target"]+":"
    data=tm("display-message","-p","-t",target,
            "#{pane_height} #{cursor_x} #{cursor_y} #{cursor_flag} #{pane_id} #{pane_width} "
            "#{bracket_paste_flag} #{alternate_on} #{mouse_any_flag} #{keypad_cursor_flag}",";",
            "capture-pane","-p","-e","-N","-t",target,";",
            "capture-pane","-p","-J","-t",target)
    header,_,body=data.partition("\n")
    height,_,meta=header.partition(" ")
    rows=body.split("\n",int(height))
    raw=LINK.sub("", "\n".join(rows[:-1])+"\n")
    return Screen(raw,meta+" "+height),rows[-1].rstrip("\n")

def revision(s):
    return hashlib.blake2s(s.encode(),digest_size=6).hexdigest()

def destination(i):
    # /clear and /new can replace a conversation without replacing its tty.
    return i["target"]+("."+i["conversation"] if i.get("conversation") else "")

def task_id(i, turn=None):
    """Stable across native ID publication and menu navigation."""
    turn=turn or i.get("turn")
    if turn and turn[0]:
        return revision(json.dumps([destination(i),turn]))
    return None

def task_group(i,task=None):
    """Return consecutive busy submissions and the next independent input boundary.

    The last submission ('turn') guards the editor. It need not be the
    input the native client is currently working on.
    """
    turns=i.get("recent_turns",[])+[i.get("turn")]
    ids=[task_id(i,t) if t else None for t in turns]
    if task is not None and task not in ids:
        raise Problem("任务不属于当前对话或已超出最近的记录范围，未返回其他轮答复")
    left=right=ids.index(task) if task is not None else len(ids)-1
    follow=i.get("followups",{})
    while left and ids[left] in follow and ids[left-1]: left-=1
    while right+1<len(ids) and ids[right+1] in follow: right+=1
    group={ids[j]:turns[j] for j in range(left,right+1) if ids[j]}
    end=turns[right+1][1] if right+1<len(ids) else None
    return group,end

def check_destination(i, expected):
    if destination(i)!=expected:
        raise Problem("会话已更换，请重新确认")

def screen_revision(i, screen):
    # Preserve cursor and selection changes even when plain text is identical.
    frame=screen
    if isinstance(screen, Screen):
        raw,x,y,visible=screen.field()
        grid=operation_grid(i.get("kind"),raw,x,y,visible)
        cursor=operation_cursor(i.get("kind"),grid,x,y,visible)
        frame=(cursor,screen.meta.split()[3:],grid)
        # A guard obtained from plain read must also expire on queue
        # promotion, even when the two tasks paint identical screens.
        if i.get("followups") and task_id(i) in i["followups"]:
            import tasks
            frame=(frame,tasks.Batch(i,"unknown").anchor())
    return revision(json.dumps([destination(i),i.get("native"),i.get("turn"),i.get("entered"),i.get("screen_input"),frame],
                               ensure_ascii=False))

def begin_turn(i,*,follow=False):
    if i.get("turn"):
        recent=i.get("recent_turns",[])+[i["turn"]]
        # Never cut a live queue in half. Trim at independent boundaries.
        if not follow and len(recent)>64:
            links=i.get("followups",{})
            start=len(recent)-64
            while start<len(recent) and task_id(i,recent[start]) in links: start+=1
            if start==len(recent):
                # The last batch alone exceeded the normal retention limit.
                start-=1
                while start and task_id(i,recent[start]) in links: start-=1
            recent=recent[start:]
            keep={task_id(i,t) for t in recent}
            i["followups"]={k:v for k,v in links.items() if k in keep}
            i["bindings"]={k:v for k,v in i.get("bindings",{}).items() if k in keep}
            i["stopped"]=[tid for tid in i.get("stopped",()) if tid in keep]
        i["recent_turns"]=recent
    # Retire obsolete data from older installations only at a real boundary.
    for key in ("entered","awaiting_input","relay","deferred_forms","question_tool","interrupted_at","interrupt_pending","retracted","space_input"):
        i.pop(key,None)

def switch_conversation(i,ident="",*,selecting=False,forked_at=None,codex_thread=""):
    """Start a new input generation under locked(), preserving the pane and label."""
    begin_turn(i)
    i.pop("recent_turns",None)
    i.pop("followups",None)
    i.pop("bindings",None)
    i.pop("stopped",None)
    i.pop("closed_through",None)
    # The old Codex title can survive Enter until the next redraw.
    previous=i.pop("codex_thread",None)
    i.pop("codex_previous",None)
    if codex_thread: i["codex_thread"]=codex_thread
    elif previous and not ident: i["codex_previous"]=previous
    for key in ("probe","probe_end","probe_peers","sent","before","busy_seen","turn","oc_reserved","oc_bound","agy_linked","selecting","forked_at"):
        i.pop(key,None)
    if selecting or forked_at is not None: i["selecting"]=i["native"]
    if forked_at is not None: i["forked_at"]=forked_at
    i.update(native=ident,conversation=uuid.uuid4().hex)
    clear_reads(registration(i["id"])[0])
    save(i)

def claude_record(i,p):
    """Only this live process can attest to an in-place Claude session change."""
    if i.get("kind")!="claude" or not p or p["dead"] or not p.get("pid"): return {}
    path=HOME/".claude/sessions"/(str(p["pid"])+".json")
    try:
        if path.stat().st_mtime<i["created"]: return {}
        row=json.loads(path.read_bytes())
        if row["pid"]==p["pid"] and row["cwd"]==i["cwd"]:
            ident=row["sessionId"]
            if isinstance(ident,str) and str(uuid.UUID(ident))==ident: return row
    except (OSError,ValueError,KeyError,TypeError):
        pass
    return {}

def claude_session(i,p):
    return claude_record(i,p).get("sessionId","")

def _refresh_identity(i,p,*,under_lock=False):
    """Validate the pane's identity without consulting rendered editor text."""
    import native
    prefix=home=""
    publish=bound=False
    if p:
        for key in ("unpublished","unresolved","publishing"): p.pop(key,None)
    kind=i.get("kind")
    if p and p["dead"] and str(p.get("code"))=="0" and kind!="agy":
        # This footer is for post-exit recovery only. A dead pane always reports ended.
        try: ident=native.ended_session(i["target"],kind,i["cwd"],i["native"])
        except Problem: return i
        if ident is None or ident==i["native"]: return i
    elif kind=="codex" and p and not p["dead"]:
        prefix=native.codex_thread(i,p)
        if not prefix: return i
        prior=i.get("native") or i.get("codex_thread")
        changed=bool(prior and not prior.startswith(prefix) and not prefix.startswith(prior))
        if not changed and i.get("codex_thread") and i["native"]: return i
        ident=i["native"] if i["native"] and not changed else native.codex_identity(i,prefix)
        p["unpublished"]=ident==""
        ident=ident or ""
        if i.get("codex_thread")==prefix and not ident: return i
        publish=not changed
    elif kind in ("agy","opencode") and p and not p["dead"] and p.get("paste"):
        if kind=="agy":
            ident=native.agy_presence(i,p)
            # An explicit resume or a just-indexed send can precede the lock.
            if ident=="" and i.get("native") and not i.get("agy_linked"): ident=None
            bound=bool(ident and not i.get("agy_linked"))
        else:
            ident=native.opencode_identity(i,p)
            bound=bool(ident and not i.get("oc_bound") and " | " in p.get("title",""))
            if (ident=="" and i.get("oc_reserved") and not i.get("oc_home")
                    and p.get("alternate") and p.get("visible") and p.get("title")):
                home=revision(p["title"])
        p["unpublished"]=ident==""
        if ident is None:
            p["unresolved"]=True
            return i
        if ident==i["native"] and not home and not bound: return i
        publish=not i["native"] or ident==i["native"]
    else:
        ident=claude_session(i,p)
        if not ident or ident==i["native"]: return i
    if not under_lock:
        # Recheck the native observation under the write lock. Do not publish
        # a stale ID over a replacement, a rename or a later tab change.
        with locked(i["id"]):
            cur=load(i["id"])
            if cur["target"]!=i["target"]: return i
            latest=panes().get(cur["target"])
            if not latest: return i
            result=_refresh_identity(cur,latest,under_lock=True)
            if latest is not p:
                p.clear()
                p.update(latest)
            return result
    if not publish:
        switch_conversation(i,ident,codex_thread=prefix)
    else:
        # First publication is not a switch: preserve revisions, submitted
        # turns and waiters attached before the first turn.
        if prefix: i["codex_thread"]=prefix
        if home: i["oc_home"]=home
        if bound: i["agy_linked" if kind=="agy" else "oc_bound"]=True
        if ident: i.pop("oc_reserved",None)
        i["native"]=ident
        for key in ("codex_previous","probe","probe_end","probe_peers","selecting","forked_at"):
            if ident or prefix: i.pop(key,None)
        save(i)
    return i

def refresh_session(i,p,*,under_lock=False):
    import native
    i=_refresh_identity(i,p,under_lock=under_lock)
    if not p or p["dead"] or p.get("unresolved"): return i
    # OpenCode can undo an interrupted turn, removing even its user row.
    # Only acknowledge that rollback after this controller's Escape when
    # the exact submitted text has reappeared in the original composer.
    if (i.get("kind")=="opencode" and not i.get("retracted") and i.get("native")
            and i.get("interrupted_at") and i["interrupted_at"]==i.get("screen_input")
            and i.get("turn") and i["turn"][0] and p.get("paste") and p.get("visible")):
        if not under_lock:
            with locked(i["id"]):
                cur=load(i["id"])
                if destination(cur)!=destination(i): return i
                return refresh_session(cur,panes().get(cur["target"]),under_lock=True)
        field=focused_lines(*editor(i))
        if field and field[0] in ("┃","│"):
            lines=[s.rstrip() for s in field[1]]
            if (any(revision(sep.join(lines).strip())==i["turn"][0] for sep in (""," ","\n"))
                    and native.opencode_retracted(i)):
                i["retracted"]=True
                save(i)
    if not i.get("entered") or not i.get("native"): return i
    # Enter alone may be an editor action. Invalidate a previous
    # reply and wait only after the client publishes a new input boundary.
    _,started=native.lifecycle(i,p)
    if not started or started<int(i["entered"]*1000): return i
    if not under_lock:
        with locked(i["id"]):
            cur=load(i["id"])
            if cur["target"]!=i["target"]: return i
            return refresh_session(cur,panes().get(cur["target"]),under_lock=True)
    # The native start clock can lag the input log (especially Agy).
    # Once confirmed, use the actual Enter boundary to close prior tasks.
    entered=int(i["entered"]*1000)
    begin_turn(i)
    i["turn"]=[None,entered]
    save(i)
    return i

SUBMISSION_GRACE_MS=5000

def classify(i,p):
    """Session state has no screen input. Only lifecycle and terminal metadata."""
    import native
    if not p or p["dead"]: return "ended","process"
    kind=i.get("kind")
    # For example, the first Agy lock can appear before its workspace row.
    # Do not reuse the previous ID or discard a just-observed submission.
    state,started=(None,None) if p.get("unresolved") else native.lifecycle(i,p)
    if state in ("attention","error"): return state,"native"
    # These interactive clients disable the editor cursor for modal choices.
    # Claude can paint its own cursor, so only its session record attests waiting.
    if p.get("paste") and p.get("alternate") and p.get("visible") is False:
        if kind=="opencode" and state=="busy" and native.opencode_pending(i):
            return "attention","native"
        if kind in ("codex","agy","opencode"): return "attention","process"
    if state=="busy": return state,"native"
    now=time.time()
    # Enter can also dismiss a dialog or submit an empty field. It is a
    # short publication barrier, never itself evidence of a running turn.
    entered=i.get("entered")
    if entered and (i.get("awaiting_input") or p.get("publishing")):
        return ("busy","submission") if now-entered<5 else ("unknown","none")
    if entered and now-entered<1.25 and (not started or started<int(entered*1000)):
        return "starting","submission"
    if state=="idle": return state,"native"
    if i.get("retracted") and not p.get("unresolved"): return "idle","native"
    if i.get("turn"):
        if now*1000-max(i["turn"][1],i.get("sent",0)*1000)<SUBMISSION_GRACE_MS: return "busy","submission"
        return "unknown","none"
    if p.get("unresolved"): return "unknown","none"
    fresh=not (i.get("native") or i.get("probe") or "selecting" in i)
    if fresh and p.get("paste") and p.get("visible") and p.get("unpublished"):
        if (kind=="agy" and not p.get("alternate")) or (kind in ("opencode","codex") and p.get("alternate")):
            return "idle","native"
    splash=fresh and kind=="codex" and not i.get("codex_thread") and p.get("alternate",True)
    if (not p.get("paste") or splash) and now-i.get("created",0)<15:
        return "starting","process"
    return "unknown","none"

def status(i,p):
    return classify(i,p)[0]

def interface(i,p,text):
    """Use explicit native launch panels only to block input, never to allow it."""
    if not p or p["dead"]: return None
    if i["kind"]=="agy" and surface.agy_failure(text): return "error"
    if p.get("visible") is not False: return None
    return surface.startup_panel(i["kind"],text,p["visible"])

def observed_state(i,p,text=None,*,next_probe=None):
    """Use the same launch and form evidence for public status readouts."""
    if p and not p["dead"] and (i.get("kind")=="agy" or i.get("kind")=="claude" and p.get("visible") is False):
        with contextlib.suppress(Problem):
            panel=interface(i,p,capture(i) if text is None else text)
            if panel: return ("attention" if panel=="approval" else panel),"interface"
    state,source=classify(i,p)
    if (i.get("kind")=="opencode" and i.get("native") and state in ("busy","unknown")
            and p.get("visible") and not p.get("unresolved")):
        # The write-in field restores the cursor. Polling checks native
        # requests at most once per second, one-off reads use a cheap hint.
        import native
        if next_probe is None:
            probe=False
            with contextlib.suppress(Problem):
                rows=(capture(i) if text is None else text).splitlines()
                probe=any(surface.content(row)=="Questions" for row in rows)
        else:
            probe=time.monotonic()>=next_probe.get(i["id"],0)
            if probe: next_probe[i["id"]]=time.monotonic()+1
        if probe and native.opencode_pending(i): return "attention","native"
    return state,source

def uncertain_turn(i,p):
    return bool(i.get("turn") or i.get("awaiting_input") or i.get("busy_seen") or p.get("publishing")
                or (p.get("unresolved") and i.get("native")))

def input_candidate(i,p,state):
    if state=="idle" and i["kind"]=="opencode":
        import native
        if native.opencode_inbox(i): return False
    return state=="idle" or (state=="unknown" and not uncertain_turn(i,p))

def link_pending(i):
    # identify() may take the write lock. Never call it from inside locked().
    if not i.get("native") and (i.get("probe") or "selecting" in i):
        import native
        return native.identify(i)
    return i

def listing(details=False,*,targets=False,detail_targets=None):
    import native
    entries=items()
    if not entries: return []
    live=panes()
    out=[]
    for i in entries:
        p=live.get(i["target"])
        i=refresh_session(i,p)
        # The interactive list can be the only reader after a manual Enter.
        inspect=details and p and not p["dead"] and (detail_targets is None or i["target"] in detail_targets)
        if inspect or (targets and auto_title(i)):
            i=link_pending(i)
        state,source=("ended","process") if not p or p["dead"] else ("unknown","none")
        if inspect:
            state,source=observed_state(i,p)
        out.append({k:i[k] for k in ("id","kind","cwd","created","native","model")}|
                   dict(title=native.display_title(i),state=state,state_source=source,alive=state!="ended",
                        activity=p["activity"] if p else 0,
                        exit=p["code"] if p else None))
        if targets:
            out[-1]["target"]=i["target"]
            if i.get("conversation"): out[-1]["conversation"]=i["conversation"]
    return out

def clean(text):
    text=text.replace("\r\n","\n").replace("\r","\n")
    if not text.strip() or re.search(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]",text):
        raise Problem("输入为空或含有终端控制字符")
    if len(text.encode())>100000: raise Problem("输入过长，请改用本地文件")
    return text

def paste(i,data,*,raw=False,pane=None):
    """Write under locked(). Keep key bytes out of argv and never parse them as commands."""
    if WINDOWS:
        win.request(pane or i["target"],"write",text=data.decode(),raw=raw)
        return
    buf="hdeck-"+uuid.uuid4().hex
    try:
        tm("load-buffer","-b",buf,"-",";","paste-buffer","-drS" if raw else "-dp",
           "-b",buf,"-t",pane or "="+i["target"]+":",data=data)
    except Exception:
        tm("delete-buffer","-b",buf,check=False)
        raise

def send_keys(target,*keys):
    if WINDOWS:
        pane=target.strip("=:")
        appkeys=win.request(pane,"info")["appkeys"]
        text="".join(win.key_sequence(key,appkeys) for key in keys)
        win.request(pane,"write",text=text,raw=True)
    else:
        tm("send-keys","-c","","-t",target,*keys)

def editor(i):
    # Read cursor and styled grid together, immediately before the paste.
    if WINDOWS: return screen_pair(i)[0].field()
    target="="+i["target"]+":"
    meta,_,raw=tm("display-message","-p","-t",target,"#{cursor_x} #{cursor_y} #{cursor_flag}",";",
                  "capture-pane","-p","-e","-N","-t",target).partition("\n")
    x,y,visible=map(int,meta.split())
    return LINK.sub("",raw),x,y,visible

def visible_draft(i,*field):
    return has_draft(i["kind"],*field) or bool(i.get("space_input") and blank_cursor(i["kind"],*field))

def observe_draft(i):
    """Unlike the send-side check, observation must never move the cursor."""
    return visible_draft(i,*editor(i))

def draft(i):
    raw,x,y,visible=editor(i)
    if has_draft(i["kind"],raw,x,y,visible): return True
    target="="+i["target"]+":"
    before=blank_cursor(i["kind"],raw,x,y,visible)
    if not before or before[0]!=2: return False
    # At Home a spaces-only draft paints exactly the same grid as an
    # empty field. Compare columns in the same single-line composer:
    # streaming output can push the whole editor down between samples.
    send_keys(target,"End")
    time.sleep(.12)
    after=blank_cursor(i["kind"],*editor(i),after_probe=True)
    if after and after[0]==before[0]: return False
    if after and after[0]>before[0]:
        send_keys(target,"Home")
        time.sleep(.08)
    return True

def unlinked_peers(i, entries):
    """Other terminals that could produce the same native history event."""
    return {o["target"] for o in entries if o["target"]!=i["target"]
            and o["kind"]==i["kind"] and o["cwd"]==i["cwd"]
            and not o["native"]}

def record_submission(i,text,submitted,*,follow=None):
    """Track the latest submission separately from first-turn identity evidence."""
    command=chat_command(i["kind"],text.strip())
    if command:
        switch_conversation(i,forked_at=submitted if command=="/fork" else None)
        return
    if text.lstrip().startswith("/"):
        # Local slash commands can open menus without creating any model turn.
        # If a command actually submits, refresh_session observes the native event.
        i["entered"]=submitted
        save(i)
        return
    unlinked=not i["native"] and "selecting" not in i and not i.get("probe") and not i.get("codex_thread")
    begin_turn(i,follow=bool(follow))
    i["turn"]=[revision(text.strip()),int(submitted*1000)]
    if follow: i.setdefault("followups",{})[task_id(i)]=dict(mode=follow)
    i["busy_seen"]=False
    if unlinked and i["kind"]!="claude" and not i.get("oc_reserved"):
        i["probe"]=[i["turn"][0],submitted]
        i["probe_end"]=time.time()
        peers=unlinked_peers(i,native_sessions())
        if peers: i["probe_peers"]=sorted(peers)
    save(i)

def invalidate_input(item, *, human=False):
    """Invalidate prior reads even if input eventually restores an identical frame."""
    current=load(item["id"])
    if current["target"]!=item["target"]: raise Problem("会话已更换，请重新确认")
    current["screen_input"]=current.get("screen_input",0)+1
    current.pop("space_input",None)
    if human: current["human_input"]=current["screen_input"]
    save(current)
    return current


@contextlib.contextmanager
def manual_submit(item, *, chat=False):
    """Record only an input boundary. Never read or fingerprint the user's draft."""
    i=load(item["id"])
    if i["target"]!=item["target"]: raise Problem("会话已更换，请重新确认")
    entered=time.time()
    yield
    if not i.get("awaiting_input"):
        i["entered"]=entered
    if chat: i["awaiting_input"]=True
    save(i)

def verify_paste(i,original,field,text,queue,prior_state,intent=None):
    """Check the live destination, focus and echo again before pressing Enter."""
    import native
    deadline=time.monotonic()+1.5
    time.sleep(.24 if len(text)<2000 else .52)
    while True:
        current=load(i["id"])
        p=getpane(current)
        refresh_session(current,p,under_lock=True)
        check_destination(current,destination(i))
        if (any(p.get(k)!=original.get(k) for k in ("pane","pid","cols","rows","alternate"))
                or not p["paste"] or (current.get("native") and p.get("unresolved"))
                or any(i.get(k)!=current.get(k) for k in ("turn","entered","screen_input"))
                or (i.get("native") and current.get("native")!=i["native"])):
            raise Problem("原终端、焦点或任务已变")
        state,source=classify(current,p)
        if (state in ("attention","ended") or (state=="error" and prior_state!="error")
                or (state=="busy" and not queue)
                or (current["kind"]=="opencode" and native.opencode_pending(current,permission_first=True))):
            raise Problem("客户端状态变化或正在等待交互")
        if intent in ("steer","queue") and (state,source)!=("busy","native"):
            raise Problem("未能再次确认本轮正在生成，未转为普通消息")
        if intent=="steer":
            marker="codex_turn" if i["kind"]=="codex" else "native_start"
            if original.get(marker) and original[marker]!=p.get(marker):
                raise Problem("粘贴期间原生任务已切换，未把补充交给下一轮")
        after=editor(current)
        if pasted_in_editor(field,after,text):
            if intent=="steer" and original.get("anchor"):
                import tasks
                if tasks.Batch(current,state).anchor()!=original["anchor"]:
                    raise Problem("粘贴期间活动任务已切换，未提交补充")
            # Keep any freshly published native identity.
            i.update(current)
            if intent=="draft": return None
            if intent in ("steer","queue") and i["kind"]=="codex":
                if not codex_queue_hint(after[0],after[2]): raise Problem("未发现 Codex 的排队提示")
                return "Tab" if intent=="queue" else "Enter"
            if intent=="queue" and i["kind"]=="opencode": return "C-x Enter"
            if queue and i["kind"]=="codex":
                if codex_queue_hint(after[0],after[2]): return "Tab"
                if state=="busy": raise Problem("无法确认排队快捷键")
            return "Enter"
        if after!=field or time.monotonic()>=deadline:
            raise Problem("无法核对当前输入框中的粘贴回显")
        time.sleep(.06)


def queue_hint(kind,text):
    rows=[s.strip() for s in text.splitlines() if s.strip()][-14:]
    # A quoted shortcut in the conversation is not a live queue. Both
    # clients also change the empty composer when a queue is present.
    if kind=="claude":
        return (any(re.fullmatch(r"❯\s+Press up to edit queued messages",s) for s in rows[-4:])
                and any(re.fullmatch(r"⎿\s+Queued · ctrl\+x ctrl\+s to send now",s) for s in rows))
    return (any(s.startswith("Press up to edit queued messages") for s in rows[-2:])
            and any(s.startswith("▸ ") and s.endswith("(alt+m to send immediately)") for s in rows))


def codex_queue_count(shown,text,steer=False):
    """Count complete copies in this queue, including indented path wraps."""
    heading=("• Messages to be submitted after next tool call" if steer else "• Queued follow-up inputs")
    _,sep,tail=shown.rpartition(heading)
    if not sep: return 0
    if not steer:
        tail,sep,_=tail.partition("⇧← edit last queued message")
        if not sep: return 0
    matches=0
    parts=[]
    for line in tail.splitlines()+[""]:
        if parts and line.startswith("    ") and line.strip():
            parts.append(line.strip())
            continue
        if parts:
            rest=text
            for part in parts:
                if not rest.startswith(part): break
                rest=rest[len(part):].lstrip()
            else:
                if not rest: matches+=1
        parts=[line.strip()[2:]] if line.strip().startswith("↳ ") else []
    return matches


def queue_preview(kind,shown,text,already,before):
    """Require a queue-specific echo, not a matching string in the transcript."""
    if kind=="opencode":
        def count(screen):
            return max((int(m[1]) for s in screen.splitlines()
                        if (m:=re.fullmatch(r"[┃│]?\s*(\d+) queued · "+re.escape(text),s.strip()))),default=0)
        if count(shown)>count(before): return "queue_line"
    elif kind=="claude":
        def count(screen):
            return sum(s.strip().replace("\xa0"," ")=="❯ "+text for s in screen.splitlines())
        if queue_hint(kind,shown) and count(shown)>count(before): return "queue_line"
    elif kind=="agy":
        if not queue_hint(kind,shown): return None
        pattern=re.compile(r"(?m)^\s*▸ (?:/plan )?(.+?) \(alt\+m to send immediately\)\s*$")
        rows=pattern.findall(shown)
        if rows.count(text)>pattern.findall(before).count(text): return "queue_line"
        # The full paste was verified before Enter. Only a new, single
        # native queue row can corroborate a clipped preview afterwards.
        if not already and len(rows)==1:
            preview=re.fullmatch(r"(.{16,})(?:\.\.\.|…)",rows[0])
            if preview and text.startswith(preview[1]): return "queue_preview"
    return None


def confirm_busy_input(i,p,text,intent,delivery,already,before):
    """Only promote a verified, newly queued line in the same native editor."""
    import native
    kind=i["kind"]
    promote=intent=="steer" and kind in ("claude","agy")
    if promote: delivery["delivery"]="queued_or_consumed"
    deadline=time.monotonic()+.65
    while time.monotonic()<deadline:
        time.sleep(.07)
        current=load(i["id"])
        pane=getpane(current)
        refresh_session(current,pane,under_lock=True)
        if (destination(current)!=destination(i) or pane["pane"]!=p["pane"]
                or current.get("turn")!=i.get("turn") or pane.get("unresolved")):
            return
        receipt={}
        proof=native.busy_receipt(current,text,receipt)
        if receipt:
            current["followups"][task_id(current)].update(receipt)
            save(current)
        if proof in ("accepted","steer_pending") or (proof=="queued" and intent=="queue"):
            delivery.update(delivery=proof,evidence="native")
            return
        if proof=="recorded" and intent=="queue":
            # Agy records input before execution. Prefer an explicit queue
            # line below, but retain this evidence when the line is clipped.
            delivery.update(delivery="accepted",evidence="native")
        if status(current,pane)!="busy": return
        if intent=="steer" and kind=="opencode": continue
        _,shown=screen_pair(current)
        if kind=="codex":
            steer=intent=="steer"
            if codex_queue_count(shown,text,steer)>codex_queue_count(before,text,steer):
                # A later Enter can overtake an identical Tab. Bind the
                # steering line to the turn on both sides of the keystroke.
                if steer and p.get("codex_turn") and p["codex_turn"]==pane.get("codex_turn"):
                    current["followups"][task_id(current)]["steer_turn"]=p["codex_turn"]
                    save(current)
                delivery.update(delivery="steer_pending" if steer else "queued",evidence="queue_line")
                return
            continue
        evidence=queue_preview(kind,shown,text,already,before)
        if not evidence: continue
        if intent=="queue": delivery.update(delivery="queued",evidence=evidence)
        elif kind=="claude" and proof!="queued":
            # Claude can paint a queue before flushing the JSONL entry.
            continue
        elif not already and not draft(current) and queue_hint(kind,shown):
            # Enter already submitted the prompt. If the original turn
            # ended meanwhile, leave it queued rather than promote it
            # into a different task or send anything a second time.
            if p.get("anchor"):
                import tasks
                if tasks.Batch(current,"busy").anchor()!=p["anchor"]: return
            chord="C-x C-s" if kind=="claude" else "M-m"
            send_keys(p["pane"],*chord.split())
            delivery.update(keys="Enter "+chord,delivery="steer_requested",evidence=evidence)
            if kind=="agy":
                current["followups"][task_id(current)]["mode"]="steer"
                save(current)
        return


def queue_advanced(i,waiting):
    """Allow concurrent appenders only across verified queue receipts.

    Each intervening input epoch must account for exactly one new task.
    A key, draft, interruption or independent turn breaks that chain.
    """
    turn,epoch=waiting
    steps=i.get("screen_input",0)-(epoch or 0)
    recent=i.get("recent_turns",[])
    if steps<1 or steps>len(recent) or recent[-steps]!=turn: return False
    links=i.get("followups",{})
    for t in recent[len(recent)-steps+1:]+[i.get("turn")]:
        link=links.get(task_id(i,t),{}) if t else {}
        if link.get("mode")!="queue" or not link.get("confirmed"): return False
    return True


def send(key,text,timeout=18,queue=False,expected=None,*,target=None,intent=None,delivery=None,human=None,launch=False,
         task=None,seen=()):
    import native
    text=clean(text)
    if delivery is None: delivery={}
    active=intent in ("steer","queue")
    queue=queue or active or intent=="draft"
    if active and text.lstrip().startswith("/"): raise Problem("忙碌时无法保证斜杠命令的投递方式")
    initial=load(key)
    if target is None: target=destination(initial)
    link_pending(initial)
    end=time.monotonic()+timeout
    waiting=None
    mounting=None
    while True:
        with locked(key):
            i=load(key)
            # Public IDs are reusable. A startup wait must stay with the
            # terminal that was selected before the first sleep.
            if destination(i)!=target:
                raise Problem("会话已更换，请先检查新会话。未发送")
            p=getpane(i)
            refresh_session(i,p,under_lock=True)
            if destination(i)!=target: raise Problem("会话已更换，请先检查新会话。未发送")
            s,joined=screen_pair(i)
            state,source=classify(i,p)
            panel=interface(i,p,s)
            if panel=="error":
                blocked=Problem("原生客户端初始化失败，请核对模型和连接。未输入")
                blocked.details=dict(state="error",state_source="interface",issue="configuration",
                                     ready=False,submitted=False)
                raise blocked
            if panel=="approval":
                blocked=Problem("需要用户在原生窗口确认目录信任。未输入")
                blocked.details=dict(state="attention",state_source="interface",view="approval",
                                     ready=False,submitted=False,next="需要用户在原生窗口处理")
                raise blocked
            if launch and i.get("screen_input"):
                raise Problem("启动期间已有输入，未发送首条任务，请 inspect 核对")
            if panel=="starting" or (state=="attention" and source=="process" and not expected
                                     and not i.get("screen_input") and not i.get("turn")
                                     and time.time()-i["created"]<(15 if launch else 3)):
                # OpenCode hides its cursor while mounting the editor. Agy
                # can show an automatic sign-in spinner for several seconds.
                state="starting"
            before=screen_revision(i,s)
            guarded=None
            if expected and expected.startswith("screen-"):
                import controls
                checked=controls._snapshot(key,i,details=True)[1]
                before=checked["rev"]
                guarded=checked["_batch"]
            if expected is not None and before!=expected: raise Problem("画面已变，请先重新读取")
            if human is not None and i.get("human_input",0)!=human:
                raise Problem("用户已操作，请重新 inspect。未输入")
            if (waiting and waiting!=(i.get("turn"),i.get("screen_input"))
                    and not (intent=="queue" and queue_advanced(i,waiting))):
                raise Problem("等待原生状态期间任务或输入已变，请先 inspect。未输入")
            if state=="idle" and native.opencode_inbox(i):
                raise Problem(f"原生队列仍有消息，先用 hd menu {key} queue 核对。未输入")
            if state=="attention" or (i["kind"]=="opencode" and i.get("native")
                                      and native.opencode_pending(i,permission_first=True)):
                raise Problem("终端正在等待交互，请用 hd inspect 核对。未发送")
            publishing=(state=="busy" and source=="submission" or
                        state=="unknown" and not p.get("unresolved") and
                        (waiting or time.time()-i.get("sent",0)<timeout))
            if (active and not expected and publishing
                    and i.get("turn") and time.monotonic()<end):
                # Agy's first native update may take longer than the short
                # public submission grace. Keep waiting within this call's
                # deadline, without treating unknown as permission to paste.
                waiting=(i["turn"],i.get("screen_input"))
            elif active and (state!="busy" or source!="native"):
                if state!="idle": raise Problem("未确认原生会话正在生成，请先 inspect。未输入")
                raise Problem("未确认原生会话正在生成，未输入。空闲时请用 send")
            else:
                waiting=None
            if (state=="busy" or time.time()-i.get("sent",0)<1.25) and not queue: raise Problem("会话正在生成。请先等待，或明确使用 --queue")
            if state=="unknown" and not queue and uncertain_turn(i,p):
                raise Problem("无法确认本轮已停止，请先检查会话，或明确使用 --queue")
            ready=not waiting and state!="starting" and p["paste"] and s.strip() and time.time()-i["created"]>2
            if ready and i["kind"]=="agy" and p["x"]!=2 and not queue:
                # Agy also moves its cursor away from column 2 during
                # startup. An actual composer draft should fail immediately.
                field=focused_lines(*s.field()) if isinstance(s,Screen) else None
                if field and field[0]==">": raise Problem("输入框已有草稿或光标已移动，未发送")
                ready=False
            if ready and intent=="steer" and (task is not None or task_id(i)):
                import tasks
                owner=guarded or tasks.Batch(i,state,unresolved=p.get("unresolved"))
                if (not owner.active and not expected and not p.get("unresolved")
                        and task_id(i) and not tasks.queued(i) and time.time()-i.get("sent",0)<timeout
                        and time.monotonic()<end):
                    # Native busy can precede publication of its user row.
                    waiting=(i["turn"],i.get("screen_input"))
                    ready=False
                else:
                    p["anchor"]=owner.require_active(task,seen)
            if ready and draft(i):
                # A new OpenCode editor can paint the placeholder before
                # the muted model separator finishes fading in. Recheck
                # from the top, before any paste, with the same input epoch.
                if (i["kind"]=="opencode" and i.get("oc_reserved") and not expected
                        and not i.get("turn") and not i.get("screen_input")
                        and time.time()-i["created"]<15):
                    mounting=mounting or min(end,time.monotonic()+1.2)
                if not mounting or time.monotonic()>=mounting:
                    raise Problem("光标不在空输入框起点，请先检查是否有草稿或弹窗")
                waiting=(i.get("turn"),i.get("screen_input"))
                ready=False
            if ready:
                if i["kind"]=="agy" and state=="idle" and task_id(i):
                    import tasks
                    tasks.Batch(i,state,unresolved=p.get("unresolved")).remember(i)
                # Paste as data, even for multiline prompts. A separate key event submits.
                field=s.field() if isinstance(s,Screen) else editor(i)
                already=active and i["kind"] in ("claude","agy") and queue_hint(i["kind"],joined)
                if already and intent=="steer":
                    raise Problem("已有排队消息，不能确保只提前发送本条")
                i=invalidate_input(i)
                # An I/O error during paste cannot prove the editor never
                # received the paths. Keep staged files in that case.
                delivery["pasted"]=None
                paste(i,text.encode())
                delivery["pasted"]=True
                try:
                    submit=verify_paste(i,p,field,text,queue,state,intent)
                except (Problem,OSError,ValueError,subprocess.SubprocessError) as exc:
                    error=Problem(f"已粘贴，未提交。{exc}。请重新读屏，不要重复发送")
                    error.details=dict(pasted=True,submitted=False)
                    raise error from exc
                delivery.update(pasted=True,submitted=False,keys=submit)
                if not submit: return before
                submitted=time.time()
                send_keys(p["pane"],*submit.split())
                delivery["submitted"]=True
                if active: delivery["delivery"]=intent+"_requested"
                i.update(sent=time.time(),before=before,busy_seen=False)
                if state=="idle" and i.get("turn") and i["kind"]=="agy":
                    i["closed_through"]=i["turn"][1]
                follow=(intent if active else "queue") if state=="busy" else None
                # Agy Enter always queues first. Only Alt+M promotes it.
                if follow=="steer" and i["kind"]=="agy": follow="queue"
                record_submission(i,text,submitted,follow=follow)
                if not text.lstrip().startswith("/") and task_id(i): delivery["task"]=task_id(i)
                if active:
                    try:
                        confirm_busy_input(i,p,text,intent,delivery,already,joined)
                        if intent=="queue" and delivery["delivery"] in ("queued","accepted"):
                            current=load(key)
                            link=current.get("followups",{}).get(task_id(i))
                            if link and current.get("turn")==i.get("turn"):
                                link["confirmed"]=True
                                save(current)
                    except (Problem,OSError,ValueError,subprocess.SubprocessError):
                        delivery.update(delivery="unknown",note="提交后回读失败，请核对现场，勿重复提交")
                return before
        if time.monotonic()>=end: raise Problem("尚未发现可输入的终端，请先 read 检查。未发送")
        time.sleep(.09 if waiting else .33)

KEYS=("Space","Enter","Escape","Tab","BTab","Up","Down","Left","Right","BSpace","Home","End","PageUp","PageDown","C-c","C-u","C-l","C-r")

def remove(key, *, confirmed_target=None, exited_target=None, expected=None):
    """Check the displayed conversation or the exact exited terminal under the removal lock."""
    with locked(key):
        try: path,i=registration(key)
        except MissingSession:
            if exited_target is not None: return False
            raise
        if exited_target is not None and i["target"]!=exited_target:
            return False
        p=panes().get(i["target"])
        if exited_target is not None and not (p and p["dead"] and str(p["code"])=="0"):
            return False
        if confirmed_target is not None:
            check_destination(i,confirmed_target)
            if p and not p["dead"]:
                check_destination(refresh_session(i,p,under_lock=True),confirmed_target)
        if expected is not None:
            if expected.startswith("screen-") and p and not p["dead"]:
                import controls
                current=controls._snapshot(key,i)[1]["rev"]
            else:
                current=screen_revision(i,screen_pair(i)[0]) if p else None
            if current!=expected:
                raise Problem("画面已变，请先重新读取。未关闭")
        if p: kill_session(i["target"])
        path.unlink()
        clear_reads(path.with_name(i["id"]+".json"))
        for cache in (workspace_dir()/".pilot").glob(i["id"].lower()+".*"):
            cache.unlink(missing_ok=True)
        return True

def compact(s):
    return "\n".join(x.rstrip() for x in s.splitlines() if x.strip() and not re.fullmatch(r"[ ─━═╭╮╰╯│┃▔▀╹╌]+",x))

def clear_reads(file):
    file.with_suffix(".last").unlink(missing_ok=True)
    for path in file.parent.glob(file.stem+".last.*"):
        path.unlink(missing_ok=True)

def observe(i,p,joined):
    state,source=observed_state(i,p,joined)
    draft_present=observe_draft(i) if source!="interface" and p and not p["dead"] and p.get("paste") else None
    busy=state=="busy"
    if busy and source!="submission" and not i.get("busy_seen"):
        i["busy_seen"]=True
        save(i)
    elif state=="idle" and p.get("unpublished") and i.pop("busy_seen",None):
        # A pre-upgrade read could have mistaken a never-sent draft for work.
        save(i)
    ready=bool(input_candidate(i,p,state)
               and draft_present is False and joined.strip()
               and time.time()-i["created"]>2 and time.time()-i.get("sent",0)>=1.25
               and (i["kind"]!="agy" or p["x"]==2))
    return dict(state=state,state_source=source,alive=state!="ended",ready=ready,draft=draft_present,
                active=bool(p and not p["dead"] and time.time()-p["activity"]<2),
                generation=state if state in ("busy","idle","ended") else "unknown",
                busy_seen=bool(i.get("busy_seen")))

def read(key,history=0,delta=False,raw=False,lines=24,reader=None):
    if reader is not None:
        if not delta: raise Problem("--reader 需与 --delta 一起使用")
        validate(reader)
    link_pending(load(key))
    with locked(key):
        file,i=registration(key)
        p=getpane(i,allow_dead=True)
        refresh_session(i,p,under_lock=True)
        screen,joined=screen_pair(i)
        if p["dead"] and not raw and not history: history=EXIT_HISTORY
        s=capture(i,history,join=True) if history else joined if raw else screen
        rev=screen_revision(i,screen)
        if not raw: s=compact(s)
        out=observe(i,p,joined)
        if delta:
            path=file.with_name(i["id"]+".last"+("."+revision(reader) if reader else ""))
            old=path.read_text(encoding="utf-8").splitlines() if path.exists() else []
            rows=s.splitlines()
            path.write_text(s,encoding="utf-8")
            changes=difflib.SequenceMatcher(None,old,rows,autojunk=False).get_opcodes()
            out.update(changed=old!=rows,deleted=sum(b-a for op,a,b,_,_ in changes if op in ("delete","replace")))
            s="\n".join(v for op,_,_,j,k in changes if op in ("insert","replace") for v in rows[j:k])
        rows=s.splitlines()
        out["truncated"]=0<lines<len(rows)
        if lines>0: s="\n".join(rows[-lines:])
        return dict(id=key,**out,rev=rev,text=s)

def wait(keys,timeout=90,idle=3,until="",after="",any_one=False,until_idle=False,*,changed=False):
    """Return observed events, never claim task success from silence."""
    deadline=time.monotonic()+timeout
    seen={}
    original={}
    next_probe={}
    events={}
    def last_rev(key):
        # A switch can invalidate even the very first frame. Never tag text
        # from the new conversation with the original conversation's version.
        return seen[key][0] if key in seen else screen_revision(original[key],"")

    def detached(key,cause):
        if not timeout or time.monotonic()<=deadline:
            events[key]=dict(id=key,event="ended",cause=cause,rev=last_rev(key))

    # A zero timeout is a single, non-waiting observation of every target.
    while not original or time.monotonic()<deadline:
        live=panes()
        for k in keys:
            if k in events: continue
            if k in original and time.monotonic()>=deadline: break
            try:
                i=link_pending(load(k))
                p=live.get(i["target"])
                i=refresh_session(i,p)
                # A label can be reused, even in the same pane after /new.
                expected=destination(original.setdefault(k,i))
                if expected!=destination(i):
                    detached(k,"replaced")
                    continue
                s,joined=screen_pair(i) if p else ("","")
                state,source=observed_state(i,p,s,next_probe=next_probe)
                # tmux reads can straddle /new or /clear. Recheck the saved
                # generation and the live conversation before trusting this frame.
                if p:
                    current=load(k)
                    if destination(current)==expected and not p["dead"]:
                        if current.get("kind")=="claude":
                            current=refresh_session(current,p)
                        elif (current.get("codex_thread") or current.get("kind") in ("opencode","agy")) and (until or state not in ("busy","starting")):
                            latest=panes().get(i["target"])
                            if not latest or latest["dead"]:
                                state,source="ended","process"
                            elif (current.get("kind")=="agy" or p.get("unpublished")
                                  or latest.get("title")!=p.get("title") or latest.get("visible")!=p.get("visible")):
                                current=refresh_session(current,latest)
                                if source!="native" or state!="attention":
                                    state,source=observed_state(current,latest,s,next_probe=next_probe)
                    if destination(current)!=expected:
                        detached(k,"replaced")
                        continue
                    if current.get("turn")!=i.get("turn") or current.get("entered")!=i.get("entered"):
                        seen.pop(k,None)
                        continue
                baseline=after.get(k,"") if isinstance(after,dict) else after
                rev=screen_revision(i,s)
                if baseline.startswith("screen-") and p and not p["dead"]:
                    import controls
                    row=controls.read(k)
                    if destination(load(k))!=expected:
                        detached(k,"replaced")
                        continue
                    rev,state,source=row["rev"],row["state"],row["state_source"]
            except Problem:
                # A manual quit may remove the terminal between two samples.
                # Only report an end for a session this waiter actually saw.
                if k not in original: raise
                with locked(k):
                    try: current=load(k)
                    except MissingSession: current=None
                if current and destination(current)==destination(original[k]): raise
                detached(k,"replaced" if current else "removed")
                continue
            now=time.monotonic()
            if k not in seen or seen[k][0]!=rev: seen[k]=(rev,now)
            # tmux IO can itself take us past the deadline, even mid-poll.
            if timeout and now>deadline: continue
            reason=None
            if state=="ended" or (state in ("attention","error") and (not changed or rev!=baseline)): reason=state
            # Only this read-only filter accepts pre-upgrade screen versions.
            elif (not baseline or (rev!=baseline and revision(s)!=baseline)) and (not until or until in joined):
                if changed: reason="changed"
                elif until: reason="match"
                elif until_idle:
                    if state=="idle": reason="idle"
                elif state not in ("busy","starting") and p.get("paste") and now-seen[k][1]>=idle:
                    reason="quiet"
            if reason:
                events[k]=dict(id=k,event=reason,rev=rev)
                if until_idle: events[k]["state_source"]=source
        if len(events)==len(keys) or (any_one and events): break
        remaining=deadline-time.monotonic()
        if remaining<=0: break
        # Sample short waits before expiry too, without spinning at the end.
        # --any reports the first matching poll. Sample more often to avoid
        # grouping distinct completions, retaining argument order for ties.
        interval=.25 if any_one else .7
        time.sleep(min(interval,remaining,max(.05,remaining/2)))
    if not (any_one and events):
        for k in keys:
            if k not in events: events[k]=dict(id=k,event="timeout",rev=last_rev(k))
    return list(events.values())
