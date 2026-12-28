"""Private tmux server. Only native interactive CLIs are launched here."""
import contextlib, difflib, fcntl, hashlib, json, os, re, shutil, subprocess, time, uuid
from pathlib import Path
from prompt import (chat_command, claude_blank_cursor, codex_history_picker, codex_queue_hint,
                    has_draft, opencode_history_picker, opencode_tab, submitted_line)

HOME = Path.home()
BASE = Path(__file__).resolve().parent
SUITE = os.environ.get("HDECK_INSTANCE","main")
ROOT = HOME / "Library/Application Support/Harness Deck" / SUITE
# Bind once, before resolving any child's --cwd. getcwd follows directory symlinks.
WORKSPACE = os.getcwd()
TM = ["/opt/homebrew/bin/tmux", "-u", "-L", "hdeck-v1-"+SUITE, "-f", str(BASE/"tmux.conf")]
KINDS = ("claude","codex","opencode","agy")
# tmux can scroll the last diagnostic off the grid when adding its exit banner.
EXIT_HISTORY = 64
TOOLS = [str(HOME/".local/bin"),"/opt/homebrew/bin","/usr/local/bin",
         "/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS",
         str(HOME/".local/share/fnm/aliases/default/bin"),"/usr/bin","/bin","/usr/sbin","/sbin"]
ENV = {k:v for k,v in os.environ.items() if k in ("HOME","USER","LOGNAME","TMPDIR","SSH_AUTH_SOCK","__CF_USER_TEXT_ENCODING")}
ENV.update(SHELL="/bin/zsh",PATH=":".join(TOOLS),TERM="xterm-256color",LANG="en_US.UTF-8",COLORTERM="truecolor")
if SUITE != "main": ENV["HDECK_INSTANCE"]=SUITE
class Problem(Exception): pass
class MissingSession(Problem): pass

def init():
    if not re.fullmatch(r"[a-z0-9-]{1,32}", SUITE):
        raise Problem("HDECK_INSTANCE 需为 1–32 个小写英文字母、数字或连字符")
    os.umask(0o077)
    ROOT.mkdir(exist_ok=True,parents=True,mode=0o700)

@contextlib.contextmanager
def locked():
    with (ROOT/"guard").open("a") as f:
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
    return key

def workspace_dir():
    return ROOT/"workspaces"/hashlib.sha256(os.fsencode(WORKSPACE)).hexdigest()

def registration(key, *, missing_ok=False):
    """Resolve an ID only here. Keep old files in place for already attached viewers."""
    name=validate(key)+".json"
    path=workspace_dir()/name
    try: return path,json.loads(path.read_text())
    except FileNotFoundError: pass
    legacy=ROOT/name
    try: old=json.loads(legacy.read_text())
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
    tmp.write_text(json.dumps({k:v for k,v in item.items() if k!="manual"},ensure_ascii=False))
    tmp.replace(path)

def _records(paths):
    for f in paths:
        try: yield json.loads(f.read_text())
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
    fmt="#{session_name} #{pane_id} #{pane_dead} #{window_activity} #{pane_width} #{pane_height} #{bracket_paste_flag} #{cursor_x} #{cursor_y} #{pane_pid} #{session_attached} #{pane_dead_status} #{pane_title}"
    result={}
    # A pane title may contain spaces or Unicode line separators.
    for line in tm("list-panes","-a","-F",fmt,check=False).split("\n"):
        if not line: continue
        s,pane,dead,activity,cols,rows,ready,x,y,pid,attached,code,title=line.split(" ",12)
        result[s]=dict(pane=pane,dead=dead=="1",activity=int(activity or 0),cols=int(cols),rows=int(rows),
                       paste=ready=="1",x=int(x),y=int(y),pid=int(pid) if pid else None,
                       attached=int(attached),code=code,title=title)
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

def create(kind,key="",cwd="",title="",resume="",model="",*,replace_target=None,managed=False):
    if kind not in KINDS: raise Problem("不支持的 Harness")
    cwd=directory(cwd)
    key=validate(key or (kind+"-"+uuid.uuid4().hex[:6]))
    if resume and not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{1,140}",resume):
        raise Problem("请使用原生会话 ID")
    if model and (kind=="opencode" or model.startswith("-")):
        raise Problem("请在原生界面选择模型")
    with locked():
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
        if managed:
            from question_tools import launch_args
            argv+=launch_args(kind,key,target)
        native=resume
        if kind=="codex":
            # Private tmux title only. Leave the user's config, status line
            # and the outer terminal's hd title alone.
            argv+=["-c",'tui.terminal_title=["thread-id","run-state","activity"]']
        if resume:
            argv += [dict(claude="--resume",codex="resume",opencode="--session",agy="--conversation")[kind],resume]
        elif kind=="claude":
            native=str(uuid.uuid4())
            argv += ["--session-id",native]
        if model: argv+=["--model",model]
        i=dict(id=key,kind=kind,title=(title or key)[:90],cwd=cwd,workspace=WORKSPACE,created=time.time(),
               auto_title=auto_title(previous) if previous else not title,
               target=target,native=native,model=model)
        if managed and kind in ("claude","codex"): i["question_tool"]=True
        # Set the colours in the same command queue, before the new program
        # can query them. Scope them to this pane even on an existing server.
        style=(";","set-option","-p","-t","="+target+":","window-style",codex_window_style()) if kind=="codex" else ()
        # A clean login shell picks up the user's PATH and native settings. Never pass prompts to a shell.
        tm("new-session","-d","-s",target,"-c",cwd,"-x","112","-y","36",
           "/bin/zsh","-lic",'exec "$@"',"hdeck",*argv,*style)
        try:
            label(i)
            save(i)
        except Exception:
            tm("kill-session","-t","="+target,check=False)
            raise
        if replace_target is not None:
            # A fresh target keeps old views and pending close confirmations
            # from acting on the replacement. Retire the dead pane only now.
            clear_reads(path)
            if replace_target in live:
                tm("kill-session","-t","="+replace_target,check=False)
    return i

def label(i):
    # A title is displayed, never evaluated as a terminal format.
    name=re.sub(r"[\x00-\x1f\x7f-\x9f#]", " ", i["title"])
    tm("set-option","-t",i["target"],"@deck-title",i["kind"]+"  /  "+name[:60])

def getpane(i,live=None,allow_dead=False):
    p=(panes() if live is None else live).get(i["target"])
    if not p or (p["dead"] and not allow_dead): raise Problem("会话已结束，请通过原生历史恢复")
    return p

def capture(i,history=0,color=False,join=False):
    opts=["-e", "-N"] if color else []
    if join: opts+=["-J"]
    if history: opts+=["-S","-"+str(min(30000,max(int(history),0)))]
    text=tm("capture-pane","-p",*opts,"-t","="+i["target"]+":")
    return text if color else text.rstrip("\n")

def screen_pair(i):
    """One tmux round trip for the physical grid and its soft-wrapped lines."""
    target="="+i["target"]+":"
    # Use the height from this snapshot, not a potentially stale list-panes.
    data=tm("display-message","-p","-t",target,"#{pane_height}",";",
            "capture-pane","-p","-t",target,";",
            "capture-pane","-p","-J","-t",target)
    height,_,body=data.partition("\n")
    rows=body.split("\n",int(height))
    return "\n".join(rows[:-1]).rstrip("\n"),rows[-1].rstrip("\n")

def revision(s):
    return hashlib.blake2s(s.encode(),digest_size=6).hexdigest()

def destination(i):
    # /clear and /new can replace a conversation without replacing its tty.
    return i["target"]+("."+i["conversation"] if i.get("conversation") else "")

def check_destination(i, expected):
    if destination(i)!=expected:
        raise Problem("会话已更换，请重新确认")

def screen_revision(i, screen):
    # Two distinct terminals can have byte-identical welcome screens.
    # Scope display versions to the terminal, but leave prompt probes portable.
    return revision(destination(i)+"\0"+screen)

def switch_conversation(i,ident="",*,selecting=False,forked_at=None,codex_thread=""):
    """Start a new input generation under locked(), preserving the pane and label."""
    i.pop("relay",None)
    i.pop("deferred_forms",None)
    # The old Codex title can survive Enter until the next redraw.
    previous=i.pop("codex_thread",None)
    i.pop("codex_previous",None)
    if codex_thread: i["codex_thread"]=codex_thread
    elif previous and not ident: i["codex_previous"]=previous
    for key in ("probe","probe_end","probe_peers","sent","before","busy_seen","turn","selecting","forked_at"):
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

def refresh_session(i,p,*,under_lock=False):
    prefix=""
    if (p and p["dead"] and str(p.get("code"))=="0" and i["kind"]!="agy"
            and (i.get("native") or i.get("codex_thread") or i.get("codex_previous"))):
        # A native switch and exit may both happen between two observations.
        # Use the same verified footer as Resume, even for a linked pane.
        from native import ended_session
        try: ident=ended_session(i["target"],i["kind"],i["cwd"],i["native"])
        except Problem: return i
        if ident is None or ident==i["native"]: return i
    elif i.get("kind")=="codex" and p and not p["dead"]:
        from native import codex_title, codex_identity
        prefix,_=codex_title(i,p)
        if not prefix: return i
        prior=i.get("native") or i.get("codex_thread")
        changed=bool(prior and not prior.startswith(prefix) and not prefix.startswith(prior))
        if not changed and i.get("codex_thread") and i["native"]: return i
        ident=i["native"] if i["native"] and not changed else codex_identity(i,prefix)
        if i.get("codex_thread")==prefix and not ident: return i
    else:
        ident=claude_session(i,p)
        if not ident or ident==i["native"]: return i
    if not under_lock:
        # Do not overwrite a concurrent rename, another switch or a reused ID.
        with locked():
            cur=load(i["id"])
            if cur["target"]!=i["target"]: return i
            return refresh_session(cur,panes().get(cur["target"]),under_lock=True)
    if not prefix:
        switch_conversation(i,ident)
    elif changed:
        switch_conversation(i,ident,codex_thread=prefix)
    else:
        # Publishing the first saved ID for this title must preserve rev,
        # the latest submission and the current waiter's destination.
        i.update(codex_thread=prefix,native=ident)
        for key in ("codex_previous","probe","probe_end","probe_peers","selecting","forked_at"):
            i.pop(key,None)
        save(i)
    return i

GATE=re.compile(r"trust (?:the (?:contents|files)|this (?:folder|project|directory)|these files)|Yes, I trust|Allow (?:once|always)|Do you want to (?:allow|proceed|run|make)|would you like to (?:run|allow|proceed)|(?:approve|allow) (?:this|the following) (?:command|action|tool|request)|(?:sign|log) in (?:with|to)|select (?:a )?login|choose (?:a )?(?:login|theme)|enter to confirm|enter to select|确认执行|是否允许|信任此|信任这个|确认并继续", re.I)
BUSY=re.compile(r"(?:esc|escape|ctrl\+c|⌃c) (?:to )?(?:interrupt|cancel|stop|abort)|(?:esc|ctrl\+c) again to|press esc to|esc (?:中断|取消)|working \(\d+s", re.I)
SUBMISSION_GRACE_MS=5000

def classify(i,p,s):
    """Return agent state and evidence, independently of terminal activity."""
    import native
    if not p or p["dead"]: return "ended","process"
    if i.get("relay"):
        from questions import pending
        if pending(i): return "attention","question"
    _,signal=native.codex_title(i,p)
    if signal=="attention": return "attention","native"
    tail="\n".join(compact(s).splitlines()[-12:])
    if GATE.search(tail): return "attention","screen"
    if signal in ("busy","starting"): return signal,"native"
    state=native.activity(i,p)
    if state=="attention": return state,"native"
    if re.search(r"API Error: [45]\d\d|Failed to authenticate|invalid api key|Not logged in|Error:.*(?:quota|connect|provider)",tail,re.I):
        return "error","screen"
    if state in ("busy","error"): return state,"native"
    # A live cancel shortcut can precede native publication. Don't mistake
    # an old question or answer quoting the shortcut for a running turn.
    if not signal and state=="idle":
        tail="\n".join(row for row in tail.splitlines()
                       if not row.lstrip().startswith(("› ","» ","❯ ","> ","⏺ ","┃  "))
                       and (not row.startswith("• ") or row.startswith("• Working (")))
    if not signal and BUSY.search(tail): return "busy","screen"
    if not p.get("paste"):
        return ("starting","process") if time.time()-i["created"]<15 else ("unknown","none")
    if state=="idle": return state,"native"
    if i.get("turn"):
        if time.time()*1000-i["turn"][1]<SUBMISSION_GRACE_MS: return "busy","submission"
    elif signal=="idle":
        return "idle","native"
    elif (i.get("kind")=="codex" and not i.get("codex_thread") and not i.get("busy_seen")
          and not i.get("native") and time.time()-i["created"]<15):
        # Codex enables bracketed paste during the splash, before its first title.
        return "starting","process"
    elif not i.get("native") and not i.get("busy_seen") and native.welcome(i.get("kind"),s):
        return "idle","welcome"
    return "unknown","none"

def status(i,p,s):
    return classify(i,p,s)[0]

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
            try: state,source=classify(i,p,capture(i,join=True))
            except Problem: pass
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

def paste(i,data,*,raw=False):
    """Write under locked(). Keep key bytes out of argv and never parse them as commands."""
    buf="hdeck-"+uuid.uuid4().hex
    try:
        tm("load-buffer","-b",buf,"-",";","paste-buffer","-drS" if raw else "-dp",
           "-b",buf,"-t","="+i["target"]+":",data=data)
    except Exception:
        tm("delete-buffer","-b",buf,check=False)
        raise

def editor(i):
    # Read cursor and styled grid together, immediately before the paste.
    target="="+i["target"]+":"
    meta,_,raw=tm("display-message","-p","-t",target,"#{cursor_x} #{cursor_y} #{cursor_flag}",";",
                  "capture-pane","-p","-e","-N","-t",target).partition("\n")
    x,y,visible=map(int,meta.split())
    return raw,x,y,visible

def observe_draft(i):
    """Unlike the send-side check, observation must never move the cursor."""
    return has_draft(i["kind"],*editor(i))

def draft(i):
    raw,x,y,visible=editor(i)
    if has_draft(i["kind"],raw,x,y,visible): return True
    if i["kind"]!="claude" or visible: return False
    target="="+i["target"]+":"
    before=claude_blank_cursor(raw)
    if not before or before[0]!=2: return False
    # At Home a spaces-only draft paints exactly the same grid as an
    # empty field. End changes only the cursor. Keep the input lock until
    # we have restored Home on that same row or submitted the message.
    tm("send-keys","-c","","-t",target,"End")
    time.sleep(.12)
    after=claude_blank_cursor(capture(i,color=True))
    if after==before: return False
    if after and after[1]==before[1] and after[0]>before[0]:
        tm("send-keys","-c","","-t",target,"Home")
        time.sleep(.08)
    return True

def unlinked_peers(i, entries):
    """Other terminals that could produce the same native history event."""
    return {o["target"] for o in entries if o["target"]!=i["target"]
            and o["kind"]==i["kind"] and o["cwd"]==i["cwd"]
            and not o["native"]}

def record_submission(i,text,submitted,*,manual=False,relay=None):
    """Track the latest submission separately from first-turn identity evidence."""
    command=chat_command(i["kind"],text.strip())
    if command:
        switch_conversation(i,forked_at=submitted if command=="/fork" else None)
        return
    unlinked=not i["native"] and "selecting" not in i and not i.get("probe") and not i.get("codex_thread")
    if manual and (not text or text.startswith("/")): return
    i.pop("deferred_forms",None)
    i.pop("relay",None)
    if relay: i["relay"]=relay
    i["turn"]=[revision(text.strip()),int(submitted*1000)]
    i["busy_seen"]=False
    if unlinked and i["kind"]!="claude":
        i["probe"]=[i["turn"][0],submitted]
        i["probe_end"]=time.time()
        peers=unlinked_peers(i,native_sessions())
        if peers: i["probe_peers"]=sorted(peers)
    save(i)

def submission_view(i,click=None):
    pane="="+i["target"]+":"
    meta,_,raw=tm("display-message","-p","-t",pane,"#{cursor_y} #{cursor_flag}",";",
                  "capture-pane","-p","-e","-N","-t",pane).partition("\n")
    if i["kind"]=="opencode":
        if opencode_history_picker(raw,click): return "select",""
        if click is not None: return (opencode_tab(raw,click[0]) if click[1]==0 else ""),""
    if i["kind"]=="codex" and codex_history_picker(raw): return "select",""
    return "",submitted_line(i["kind"],raw,*map(int,meta.split()))

@contextlib.contextmanager
def manual_submit(item,click=None,pending=None):
    """Observe a focused Enter or click, never a draft edit or paste."""
    i=load(item["id"])
    if i["target"]!=item["target"]: raise Problem("会话已更换，请重新确认")
    action,text=submission_view(i,click)
    # A client can accept pasted input before it redraws the editor. Wait
    # only for that redraw. Infer the action from the UI, never the paste.
    while (pending and click is None and not action and revision(text)!=pending[0]
           and time.monotonic()<pending[1]):
        time.sleep(.015)
        action,text=submission_view(i)
    submitted=time.time()
    yield
    if action:
        switch_conversation(i,selecting=action=="select")
    elif click is None:
        record_submission(i,text,submitted,manual=True)

def send(key,text,timeout=18,queue=False,expected=None,*,target=None,managed=False,wake=None):
    if wake is not None:
        if not expected or queue or text is not None: raise Problem("提醒取答需要核对当前画面和问题编号")
    else:
        text=clean(text)
    initial=load(key)
    relay=None
    if managed or wake is not None:
        from questions import briefing, reminder
        if queue: raise Problem("主控任务不能排到另一轮中，请等当前轮结束")
        relay=dict(token=uuid.uuid4().hex,requests=[])
        if wake is None: text=briefing(initial,text,relay["token"])
    if target is None: target=destination(initial)
    link_pending(initial)
    end=time.monotonic()+timeout
    while True:
        with locked():
            i=load(key)
            # Public IDs are reusable. A startup wait must stay with the
            # terminal that was selected before the first sleep.
            if destination(i)!=target:
                raise Problem("会话已更换，请先检查新会话。未发送")
            p=getpane(i)
            refresh_session(i,p,under_lock=True)
            if destination(i)!=target: raise Problem("会话已更换，请先检查新会话。未发送")
            s,joined=screen_pair(i)
            state=status(i,p,joined)
            before=screen_revision(i,s)
            if expected is not None and before!=expected: raise Problem("画面已变，请先重新读取")
            if wake is not None:
                if state!="idle": raise Problem("只有确认空闲时才能提醒取答")
                text,relay["requests"]=reminder(i,wake,relay["token"])
            elif i.get("relay",{}).get("requests"):
                raise Problem("仍有待答问题或未领取的答复，请用 hd questions 核对。未发送")
            if state=="attention": raise Problem("需要人工确认，请查看终端。未发送")
            if (state=="busy" or time.time()-i.get("sent",0)<1.25) and not queue: raise Problem("会话正在生成。请先等待，或明确使用 --queue")
            if state=="unknown" and (i.get("turn") or i.get("busy_seen")) and not queue:
                raise Problem("无法确认本轮已停止，请先检查会话，或明确使用 --queue")
            if state!="starting" and p["paste"] and s.strip() and (time.time()-i["created"]>2) and (i["kind"]!="agy" or p["x"]==2 or queue):
                if draft(i):
                    raise Problem("光标不在空输入框起点，请先检查是否有草稿或弹窗")
                # Paste as data, even for multiline prompts. A separate key event submits.
                paste(i,text.encode())
                time.sleep(.24 if len(text)<2000 else .52)
                pane="="+i["target"]+":"
                submit="Enter"
                if queue and i["kind"]=="codex":
                    # Enter steers a running turn. Check the live shortcut
                    # after pasting, as the turn can finish during the paste.
                    y,_,grid=tm("display-message","-p","-t",pane,"#{cursor_y}",";",
                                "capture-pane","-p","-e","-N","-t",pane).partition("\n")
                    if codex_queue_hint(grid,int(y)):
                        submit="Tab"
                message=text
                if i["kind"] in ("codex","opencode") and text.startswith("/"):
                    _,choice=submission_view(i)
                    if chat_command(i["kind"],choice): message=choice
                # The client can timestamp the turn before tmux returns.
                submitted=time.time()
                tm("send-keys","-c","","-t",pane,submit)
                i.update(sent=time.time(),before=before,busy_seen=False)
                record_submission(i,message,submitted,relay=relay)
                return before
        if time.monotonic()>=end: raise Problem("尚未发现可输入的终端，请先 read 检查。未发送")
        time.sleep(.33)

KEYS=("Enter","Escape","Tab","BTab","Up","Down","Left","Right","BSpace","Home","End","PageUp","PageDown","C-c","C-u","C-l","C-r")
def press(key,keys,expected=None):
    if not keys or any(x not in KEYS for x in keys): raise Problem("可用按键 "+" ".join(KEYS))
    with locked():
        i=load(key)
        p=getpane(i)
        refresh_session(i,p,under_lock=True)
        s,joined=screen_pair(i)
        if expected is not None and screen_revision(i,s)!=expected: raise Problem("画面已变，请先重新读取")
        if status(i,p,joined)=="attention" and any(x not in ("Escape","C-c") for x in keys):
            raise Problem("确认界面需要用户处理")
        command=("send-keys","-c","","-t","="+i["target"]+":")
        if "Enter" in keys and (i["kind"] in ("codex","opencode","agy") or
                                i["kind"]=="claude" and p.get("paste")):
            # Editing or navigating before Enter can change which command
            # is selected. Observe the submission, not the original draft.
            index=keys.index("Enter")
            if index:
                tm(*command,*keys[:index])
                time.sleep(.08)
            with manual_submit(i):
                tm(*command,*keys[index:])
        else:
            tm(*command,*keys)

def remove(key, *, confirmed_target=None, exited_target=None):
    """Check the displayed conversation or the exact exited terminal under the removal lock."""
    with locked():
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
        if p: tm("kill-session","-t","="+i["target"])
        path.unlink()
        clear_reads(path.with_name(i["id"]+".json"))
        return True

def compact(s):
    return "\n".join(x.rstrip() for x in s.splitlines() if x.strip() and not re.fullmatch(r"[ ─━═╭╮╰╯│┃▔▀╹╌]+",x))

def clear_reads(file):
    file.with_suffix(".last").unlink(missing_ok=True)
    for path in file.parent.glob(file.stem+".last.*"):
        path.unlink(missing_ok=True)

def observe(i,p,joined):
    state,source=classify(i,p,joined)
    draft_present=observe_draft(i) if p and not p["dead"] and p.get("paste") else None
    busy=state=="busy"
    if busy and source!="submission" and not i.get("busy_seen"):
        i["busy_seen"]=True
        save(i)
    ready=bool((state=="idle" or state=="unknown" and not (i.get("turn") or i.get("busy_seen")))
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
    with locked():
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
            old=path.read_text().splitlines() if path.exists() else []
            rows=s.splitlines()
            path.write_text(s)
            changes=difflib.SequenceMatcher(None,old,rows,autojunk=False).get_opcodes()
            out.update(changed=old!=rows,deleted=sum(b-a for op,a,b,_,_ in changes if op in ("delete","replace")))
            s="\n".join(v for op,_,_,j,k in changes if op in ("insert","replace") for v in rows[j:k])
        rows=s.splitlines()
        out["truncated"]=0<lines<len(rows)
        if lines>0: s="\n".join(rows[-lines:])
        return dict(id=key,**out,rev=rev,text=s)

def wait(keys,timeout=90,idle=3,until="",after="",any_one=False,until_idle=False):
    """Return observed events, never claim task success from silence."""
    deadline=time.monotonic()+timeout
    seen={}
    original={}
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
                state,source=classify(i,p,joined)
                # tmux reads can straddle /new or /clear. Recheck the saved
                # generation and the live conversation before trusting this frame.
                if p:
                    current=load(k)
                    if destination(current)==expected and not p["dead"]:
                        if current.get("kind")=="claude":
                            current=refresh_session(current,p)
                        elif current.get("codex_thread") and (until or state not in ("busy","starting")):
                            latest=panes().get(i["target"])
                            if not latest or latest["dead"]:
                                state,source="ended","process"
                            elif latest.get("title")!=p.get("title"):
                                current=refresh_session(current,latest)
                                state,source=classify(current,latest,joined)
                    if destination(current)!=expected:
                        detached(k,"replaced")
                        continue
                    if current.get("turn")!=i.get("turn"):
                        seen.pop(k,None)
                        continue
            except Problem:
                # A manual quit may remove the terminal between two samples.
                # Only report an end for a session this waiter actually saw.
                if k not in original: raise
                with locked():
                    try: current=load(k)
                    except MissingSession: current=None
                if current and destination(current)==destination(original[k]): raise
                detached(k,"replaced" if current else "removed")
                continue
            rev=screen_revision(i,s)
            now=time.monotonic()
            if k not in seen or seen[k][0]!=rev: seen[k]=(rev,now)
            # tmux IO can itself take us past the deadline, even mid-poll.
            if timeout and now>deadline: continue
            reason=None
            if source=="question": reason="question"
            elif state in ("ended","attention","error"): reason=state
            # Only this read-only filter accepts pre-upgrade screen versions.
            elif (not after or (rev!=after and revision(s)!=after)) and (not until or until in joined):
                if until: reason="match"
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
