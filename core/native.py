"""Optional read-only native history and precise replies. No writes to harness databases."""
import json, re, sqlite3, contextlib, urllib.parse, os, shutil, subprocess, uuid
from bisect import bisect_left
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple
from engine import (HOME, ENV, EXIT_HISTORY, Problem, capture, revision, locked, load, save, claude_record, task_group,
                    auto_title, compact, native_sessions, owner, panes, unlinked_peers, queue_hint)
from preview import CONTROL
from prompt import AGY_ACTIVITY
import surface

DB={"codex":".codex/state_5.sqlite","opencode":".local/share/opencode/opencode.db",
    "agy":".gemini/antigravity-cli/conversation_summaries.db"}

@contextlib.contextmanager
def database(kind):
    db=sqlite3.connect((HOME/DB[kind]).as_uri()+"?mode=ro",uri=True,timeout=.3)
    try: yield db
    finally: db.close()

def jsonlines(path,limit=0):
    with path.open("rb") as f:
        if limit and path.stat().st_size>limit:
            f.seek(-limit,os.SEEK_END)
            f.readline()
        for line in f:
            try: yield json.loads(line)
            except (ValueError,UnicodeError): continue

class CompressedHistory(OSError):
    pass

def rollout(path,limit=0):
    """Stream the read-only archive when the client has retired the JSONL."""
    plain=Path(path)
    if plain.suffix!=".zst" and has_data(plain):
        yield from jsonlines(plain,limit)
        return
    archive=plain if plain.suffix==".zst" else Path(str(plain)+".zst")
    if not has_data(archive): raise FileNotFoundError(path)
    tool=shutil.which("zstd",path=ENV["PATH"])
    if not tool: raise CompressedHistory("未安装 zstd，无法读取压缩历史")
    # Use an argument vector and never create a decompressed copy.
    with subprocess.Popen([tool,"-qdc","--",str(archive)],stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as proc:
        try:
            for line in proc.stdout:
                try: yield json.loads(line)
                except ValueError: continue
            if proc.wait(): raise CompressedHistory("压缩历史不完整或无法解压")
        finally:
            proc.stdout.close()
            if proc.poll() is None: proc.terminate()

def project(cwd):
    return HOME/".claude/projects"/re.sub(r"[^a-zA-Z0-9]","-",cwd)

def has_data(path):
    try:
        return path.is_file() and path.stat().st_size>0
    except FileNotFoundError:
        return False

def workspace_matches(uris,cwd):
    def matches(uri):
        parsed=urllib.parse.urlparse(uri)
        path=urllib.parse.unquote(parsed.path)
        if os.name=="nt":
            if parsed.netloc: path="//"+parsed.netloc+path
            elif re.match(r"^/[a-zA-Z]:/",path): path=path[1:]
            return Path(path)==Path(cwd)
        return path.rstrip('/')==cwd.rstrip('/')
    try:
        places=json.loads(uris or '[]')
        return isinstance(places,list) and any(
            isinstance(x,str) and matches(x)
            for x in places)
    except (TypeError,ValueError):
        return False

def saved_rows(db,kind,cwd,ident):
    """Use the same eligibility checks for exact resume and the project picker."""
    if kind=="codex":
        columns={row[1] for row in db.execute("PRAGMA table_info(threads)")}
        name="nullif(name,'')" if "name" in columns else "NULL"
        title="nullif(title,'')" if "title" in columns else "NULL"
        sql=f"""SELECT id,coalesce({name},{title},nullif(first_user_message,''),id),updated_at,rollout_path FROM threads
               WHERE cwd=? AND archived=0 AND agent_role IS NULL
               AND (has_user_event=1 OR first_user_message!='' OR {name} IS NOT NULL)"""
        if ident: sql+=" AND id=?"
        for uid,title,ts,path in db.execute(sql+" ORDER BY updated_at DESC",(cwd,ident) if ident else (cwd,)):
            # Older rollouts may be compressed without changing the indexed path.
            if path and (has_data(Path(path)) or has_data(Path(path+".zst"))):
                yield uid,title,ts
    elif kind=="opencode":
        # --session also accepts nonexistent IDs and may silently start fresh.
        sql="""SELECT id,title,time_updated/1000 FROM session_v2 s
               WHERE directory=? AND parent_id IS NULL AND time_archived IS NULL
               AND EXISTS (SELECT 1 FROM session_message m WHERE m.session_id=s.id AND m.type IN ('user','assistant','shell'))"""
        if ident: sql+=" AND id=?"
        yield from db.execute(sql+" ORDER BY time_updated DESC",(cwd,ident) if ident else (cwd,))
    elif kind=="agy":
        sql="""SELECT conversation_id,title,workspace_uris,strftime('%s',last_modified_time),app_data_dir
               FROM conversation_summaries WHERE non_top_level=0 AND step_count>0"""
        if ident: sql+=" AND conversation_id=?"
        for uid,title,uris,ts,folder in db.execute(sql+" ORDER BY last_modified_time DESC",(ident,) if ident else ()):
            if not workspace_matches(uris,cwd): continue
            if folder in ("antigravity-cli","antigravity"):
                store=HOME/".gemini"/folder/"conversations"
                if not any(has_data(store/(uid+ext)) for ext in (".db",".pb")): continue
            yield uid,title,int(ts or 0)

def saved_record(kind,cwd,ident):
    if not (HOME/DB[kind]).is_file(): return None
    with database(kind) as db:
        return next(saved_rows(db,kind,cwd,ident),None)

def missing_history(i):
    """An ID may be reserved before the native client has saved a conversation."""
    ident=i.get("native")
    if not ident: return True
    kind=i["kind"]
    try:
        if kind!="claude":
            return saved_record(kind,i["cwd"],ident) is None
        path=project(i["cwd"])/(ident+".jsonl")
        return not any(isinstance(row,dict) and row.get("type") in ("user","assistant")
                       for row in jsonlines(path))
    except FileNotFoundError:
        return True
    except (OSError,sqlite3.Error,ValueError):
        # A locked or unfamiliar index is not proof that the session is gone.
        return False

EXIT_HINTS={
    "codex": re.compile(r"(?:^|\n)To (?:reconnect|continue this session), run:\n +codex resume ([0-9a-f-]{36})"
                        r"(?:\nOr run codex resume --all and select [^\n]+\.)?\Z"),
    "opencode": re.compile(r"(?:^|\n) *Continue +opencode -s (ses_[a-zA-Z0-9]+)\Z"),
}
SWITCH_HINTS={
    "claude": re.compile(r"(?:^|\n)Resume this session with:\n *claude --resume ([0-9a-f-]{36})\Z"),
}

def exit_record(i,screen):
    """A native hint is useful only at normal exit and with a matching local record."""
    before,_,banner=compact(screen).rpartition("\n")
    if not banner.startswith("Pane is dead (status 0,"): return None
    kind=i["kind"]
    hint=EXIT_HINTS.get(kind)
    match=hint.search(before) if hint else None
    if not match and (i.get("conversation") or i.get("native")) and kind in SWITCH_HINTS:
        match=SWITCH_HINTS[kind].search(before)
    if not match: return None
    ident=match.group(1)
    if ident==i.get("native"): return ident
    try:
        if kind=="claude":
            for j in jsonlines(project(i["cwd"])/(ident+".jsonl")):
                if isinstance(j,dict) and j.get("type")=="user" and j.get("cwd")==i["cwd"]:
                    if j.get("sessionId")==ident: return ident
                    break
        elif saved_record(kind,i["cwd"],ident): return ident
    except (sqlite3.Error,OSError,ValueError): pass
    return ""

@lru_cache(maxsize=128)
def ended_session(target,kind,cwd,ident):
    """A retained dead pane is immutable. Don't recapture it on every list redraw."""
    item=dict(target=target,kind=kind,cwd=cwd,native=ident)
    return exit_record(item,capture(item,EXIT_HISTORY,join=True))

def recovery(i,screen=""):
    """Return a candidate for confirmation, never execute or register terminal output."""
    ident=exit_record(i,screen)
    if ident is not None and ident!=i.get("native"):
        return (ident,"") if ident else ("","Saved conversation unavailable")
    if i.get("native"):
        if missing_history(i): return "", "Saved conversation unavailable"
        return i["native"], ""
    return "", "No linked conversation"

def simple(t):
    if not isinstance(t,str): return ""
    return " ".join(CONTROL.sub(" ",t).split())[:88].encode(errors="replace").decode()

class ClaudeTitles:
    """Incremental state for one project log. Retain only labels and a boundary check."""
    def __init__(self):
        self.version=None
        self.offset=0
        self.anchor=None
        self.matched=False
        self.prompt=self.custom=self.generated=""

    @staticmethod
    def boundary(f,offset):
        start=max(0,offset-128)
        f.seek(start)
        return hash(f.read(offset-start))

    def update(self,path,cwd):
        st=path.stat()
        version=(st.st_ino,st.st_size,st.st_mtime_ns)
        if self.version==version: return
        with path.open("rb") as f:
            # Verify the previous boundary before continuing an append-only log.
            if not (self.offset and self.version[0]==st.st_ino and st.st_size>self.version[1]
                    and self.boundary(f,self.offset)==self.anchor):
                f.seek(0)
                self.matched=False
                self.prompt=self.custom=self.generated=""
            offset=f.tell()
            for line in f:
                # Revisit a partial JSONL record when the writer finishes it.
                if line.endswith(b"\n"): offset+=len(line)
                if b'-title"' not in line and (self.prompt or b'"user"' not in line):
                    continue
                try: row=json.loads(line)
                except ValueError: continue
                if not isinstance(row,dict) or row.get("isSidechain"): continue
                if row.get("type")=="custom-title":
                    self.custom=simple(row.get("customTitle"))
                elif row.get("type")=="ai-title":
                    self.generated=simple(row.get("aiTitle"))
                elif row.get("type")=="user" and row.get("cwd")==cwd:
                    self.matched=True
                    msg=row.get("message")
                    if self.prompt or row.get("isMeta") or row.get("isCompactSummary") or not isinstance(msg,dict):
                        continue
                    text=simple(text_parts(msg.get("content")))
                    if not text.startswith(("<command-", "<local-command-", "<task-notification>")):
                        self.prompt=text
            self.anchor=self.boundary(f,offset)
            self.offset=offset
            self.version=version

@lru_cache(maxsize=128)
def _claude_titles(path,cwd):
    return ClaudeTitles()

def claude_title(path,cwd,*,fallback="Claude Code"):
    """Require a project match even when the log starts with a title."""
    titles=_claude_titles(path,cwd)
    titles.update(path,cwd)
    return (titles.custom or titles.generated or titles.prompt or fallback) if titles.matched else ""

def display_title(i):
    """Resolve a label at read time. Never copy prompt text into a registration."""
    if not auto_title(i) or not i.get("native"): return i["title"]
    kind,cwd,ident=i["kind"],i["cwd"],i["native"]
    try:
        if kind=="claude":
            title=claude_title(project(cwd)/(ident+".jsonl"),cwd,fallback="")
        else:
            row=saved_record(kind,cwd,ident)
            title=simple(row[1]) if row and row[1]!=ident else ""
        return title or i["id"]
    except (OSError,sqlite3.Error,ValueError,TypeError,OverflowError):
        return i["id"]

def history(kind,cwd,n=15):
    rows=[]
    if kind=="claude":
        # Multiple paths can normalize to the same Claude project directory.
        files=[]
        for f in project(cwd).glob("*.jsonl"):
            try: files.append((f.stat().st_mtime,f))
            except FileNotFoundError: continue
        for updated,f in sorted(files,reverse=True):
            try: title=claude_title(f,cwd)
            except FileNotFoundError: continue
            if title: rows.append((f.stem,title,int(updated)))
            if len(rows)>=n: break
    elif (HOME/DB[kind]).is_file():
        with database(kind) as c:
            for row in saved_rows(c,kind,cwd,None):
                rows.append(row)
                if len(rows)>=n: break
    return [dict(id=i,title=simple(t) or i,updated=int(ts)) for i,t,ts in rows]

# OSC 0 carries only the ID on new panes. Ignore all presentation fields
# from older panes, including localized run-state and animation text.
CODEX_ID=re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{5}(?:[0-9a-f]{7}|\.\.\.)")

def codex_thread(i,p):
    if i.get("kind")!="codex": return ""
    field=p.get("title","").partition(" | ")[0]
    if not CODEX_ID.fullmatch(field): return ""
    prefix=field.rstrip(".")
    return "" if prefix==i.get("codex_previous") else prefix

def codex_identity(i,prefix):
    """Empty means not published. None means the index cannot attest this ID."""
    try:
        with database("codex") as db:
            rows=list(db.execute("""SELECT id,cwd FROM threads WHERE id GLOB ?
                                    AND archived=0 AND agent_role IS NULL LIMIT 2""",(prefix+"*",)))
        if not rows: return ""
        if len(rows)==1 and rows[0][1]==i["cwd"] and str(uuid.UUID(rows[0][0]))==rows[0][0]:
            return rows[0][0]
    except READ_ERRORS:
        pass
    return None

def agy_presence(i,p):
    """The interactive process holds exactly one current conversation lock.
    An empty, open presence directory is different from a failed inspection.
    """
    if not p.get("pid"): return None
    directory=HOME/".gemini/antigravity-cli/presence"
    try:
        proc=subprocess.run(["/usr/sbin/lsof","-nP","-p",str(p["pid"]),"-Fn"],
                            stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                            timeout=.6,env=ENV)
        if proc.returncode: return None
        prefix=b"n"+os.fsencode(directory)
        paths={Path(os.fsdecode(line[1:])) for line in proc.stdout.splitlines() if line.startswith(prefix)}
        locks={path.stem for path in paths if path.parent==directory and path.suffix==".lock"}
        if not locks and directory in paths: return ""
        if len(locks)!=1: return None
        ident=locks.pop()
        if str(uuid.UUID(ident))!=ident: return None
        with database("agy") as db:
            row=db.execute("""SELECT workspace_uris FROM conversation_summaries
                              WHERE conversation_id=? AND non_top_level=0""",(ident,)).fetchone()
        if row and workspace_matches(row[0],i["cwd"]): return ident
    except READ_ERRORS+(subprocess.SubprocessError,):
        pass
    return None

def opencode_identity(i,p):
    """Prefer the pane's reserved ID. For native tab changes only, compare
    the OSC title field with a unique, live top-level record in this project.
    Never choose the newest conversation, or break a title tie by recency.
    """
    title=p.get("title","")
    _,sep,name=title.partition(" | ")
    reserved=i.get("oc_reserved")
    current=i.get("native")
    try:
        with database("opencode") as db:
            if reserved:
                row=db.execute("""SELECT directory,parent_id,time_archived FROM session_v2
                                  WHERE id=?""",(reserved,)).fetchone()
                if row:
                    return reserved if row==(i["cwd"],None,None) else None
            if not sep or not name:
                if current:
                    if not i.get("oc_bound"): return current
                    if i.get("oc_home") and i["oc_home"]!=revision(title): return None
                elif not reserved and i.get("entered"):
                    # A new tab does not inherit --session. SQLite can publish
                    # its first user event seconds before OSC identifies it.
                    # Suppress premature idle, but never bind an ID by time.
                    start=int(i["entered"]*1000)
                    p["publishing"]=bool(db.execute("""SELECT 1 FROM session_v2 s
                        JOIN session_message m ON s.id=m.session_id
                        WHERE s.directory=? AND s.parent_id IS NULL AND s.time_archived IS NULL
                        AND m.type='user' AND m.time_created BETWEEN ? AND ? LIMIT 1""",
                        (i["cwd"],start,start+1000)).fetchone())
                return ""
            # OSC titles may be abbreviated. A saved ID remains authoritative
            # while the first title is still being generated.
            if name.endswith("…") and len(name)>1:
                match,args="substr(title,1,?)=?",(len(name)-1,name[:-1])
            else:
                match,args="title=?",(name,)
            rows=db.execute(f"""SELECT id FROM session_v2 WHERE directory=? AND {match}
                                AND parent_id IS NULL AND time_archived IS NULL""",
                            (i["cwd"],*args)).fetchall()
            if (current,) in rows: return current
            if len(rows)==1: return rows[0][0]
    except READ_ERRORS:
        pass
    return None

def codex_first_turn(path):
    """Thread creation may precede the first prompt by hours."""
    if not path: return None
    try:
        for row in rollout(path):
            if row.get("type")!="event_msg": continue
            if row.get("payload",{}).get("type") in ("task_started","user_message"):
                stamp=row.get("timestamp")
                if not stamp: return None
                return int(datetime.fromisoformat(stamp.replace("Z","+00:00")).timestamp()*1000)
    except (OSError,ValueError,TypeError,AttributeError,OverflowError):
        pass
    return None

def prompt_events(i):
    """Matching native input events, including older ones for upgrade checks."""
    fingerprint,ts=i["probe"]
    kind=i["kind"]
    def ok(s): return isinstance(s,str) and revision(s.strip())==fingerprint
    if kind=="agy":
        for j in jsonlines(HOME/".gemini/antigravity-cli/history.jsonl",256000):
            if j.get("workspace")!=i["cwd"]: continue
            msg=j.get("display","")
            if ok(msg) or ok(re.sub(r'^/(?:plan|auto|accept-edits|fast) +','',msg)):
                yield j.get("conversationId"),j.get("timestamp")
    elif kind=="codex":
        with database(kind) as c:
            sql="""SELECT id,first_user_message,rollout_path FROM threads
                   WHERE cwd=? AND created_at BETWEEN ? AND ?"""
            fields={row[1] for row in c.execute("PRAGMA table_info(threads)")}
            if "archived" in fields: sql+=" AND archived=0"
            if "agent_role" in fields: sql+=" AND agent_role IS NULL"
            for ident,msg,path in c.execute(sql,(i["cwd"],i["created"]-2,ts+5)):
                if ok(msg): yield ident,codex_first_turn(path)
    elif kind=="opencode":
        sql="""SELECT s.id,json_extract(m.data,'$.text'),m.time_created
               FROM session_v2 s JOIN session_message m ON m.session_id=s.id
               WHERE s.directory=? AND s.parent_id IS NULL AND s.time_archived IS NULL
               AND m.type='user' AND m.time_created BETWEEN ? AND ?"""
        with database(kind) as c:
            for ident,msg,when in c.execute(sql,(i["cwd"],(ts-4)*1000,(ts+6)*1000)):
                if ok(msg): yield ident,when

def timely_ids(events, start):
    return {uid for uid,t in events if uid and isinstance(t,(int,float)) and start<=t<=start+1000}

def distinct_peers(pending, others, found):
    """Several independent tasks can be submitted before the first result read."""
    peers={o["target"]:o for o in others}
    reserved=found | {o["native"] for o in others}
    for target in pending:
        peer=peers.get(target)
        if not peer: return False
        if not peer.get("probe"): return False
        # Do not recursively bind the peer. Its own timed record must
        # explain a different conversation, independent of read order.
        try:
            ids=timely_ids(prompt_events(peer),int(peer["probe"][1]*1000))
        except (OSError,ValueError,sqlite3.Error,KeyError,TypeError):
            return False
        if len(ids)!=1 or reserved & ids: return False
        reserved.update(ids)
    return True

def codex_fork(i):
    """The ID in the UI's 'forked from' notice is the parent, never the child."""
    parent,started=i["selecting"],i["forked_at"]
    if not parent: return ""
    sql="""SELECT id, rollout_path FROM threads WHERE cwd=? AND archived=0 AND agent_role IS NULL
           AND created_at BETWEEN ? AND ?"""
    candidates=[]
    with database("codex") as db:
        for uid,path in db.execute(sql,(i["cwd"],int(started),int(started)+1)):
            if not path or uid==parent: continue
            row=next(rollout(path),{})
            if row.get("type")!="session_meta": continue
            meta=row.get("payload",{})
            if meta.get("id")!=uid or meta.get("forked_from_id")!=parent: continue
            stamp=datetime.fromisoformat(meta["timestamp"].replace("Z","+00:00"))
            candidates.append((uid,int(stamp.timestamp()*1000)))
    found=timely_ids(candidates,int(started*1000))
    return found.pop() if len(found)==1 else ""

def identify(i):
    """Bind only a unique, timely input from this terminal's project."""
    if i.get("codex_thread") or i.get("codex_previous"): return i
    if "forked_at" in i and not i["native"]:
        try:
            ident=codex_fork(i)
        except (OSError,Problem,ValueError,sqlite3.Error,TypeError,KeyError,AttributeError,OverflowError):
            ident=""
        if ident:
            with locked(i["id"]), locked():
                cur=load(i["id"])
                if cur["target"]!=i["target"]: return i
                if cur.get("conversation")==i["conversation"] and not cur["native"]:
                    cur["native"]=ident
                    for key in ("selecting","forked_at","probe","probe_end","probe_peers"):
                        cur.pop(key,None)
                    save(cur)
                return cur
    if "selecting" in i or not i.get("probe"): return i
    fingerprint,ts=i["probe"]
    # Use the event timestamp, never the time the index became readable.
    # A previous "continue" might be the only record visible so far.
    start=int(ts*1000)
    try:
        events=[(uid,t) for uid,t in prompt_events(i) if uid and isinstance(t,(int,float))]
    except (OSError,ValueError,sqlite3.Error,KeyError,TypeError):
        return i
    # Older automatic links kept their probe. Invalidate one only on
    # contradictory evidence. Explicit resumes never carry a probe.
    if not events or (i["native"] and not any(uid==i["native"] for uid,_ in events)): return i
    # Leave room for local rendering and recording, not for a later turn.
    # Delayed index publication is fine if the event itself was on time.
    found=timely_ids(events,start)
    if not i["native"] and len(found)!=1: return i
    with locked(i["id"]), locked():
        cur=load(i["id"])
        if cur["target"]!=i["target"]: return i
        if cur.get("probe")!=i["probe"] or cur["native"]!=i["native"]: return cur
        others=[o for o in native_sessions() if o["target"]!=i["target"] and o["kind"]==i["kind"]]
        # A client may need time to record a key. Only allow that delay
        # when an unlinked sibling couldn't have submitted it instead.
        pending=unlinked_peers(i,others)
        # A probe can be a follow-up to a manual turn. It does not tell
        # us which conversation that terminal has open.
        resolved={o["target"] for o in others if o["native"]}
        pending.update(set(i.get("probe_peers",()))-resolved)
        if pending and len(found)==1:
            end=int(i.get("probe_end",ts)*1000)
            immediate=any(uid in found and start<=t<=end for uid,t in events)
            # Two workspaces can launch into the same cwd. Timing alone must
            # not attribute the other project's first message to this one.
            shared=any(o["target"] in pending and owner(o)!=owner(i) for o in others)
            if (shared or not immediate) and not distinct_peers(pending,others,found):
                found.clear()
        occupied=any(o["native"] in found or (o["cwd"]==i["cwd"] and o.get("probe") and
                     o["probe"][0]==fingerprint and abs(o["probe"][1]-ts)<6) for o in others)
        if len(found)==1 and not occupied:
            cur["native"]=found.pop()
            for key in ("probe","probe_end","probe_peers"): cur.pop(key,None)
        elif cur["native"] and cur["native"] not in found:
            cur["native"]=""
        else:
            return i
        save(cur)
        return cur

def text_parts(blocks):
    if isinstance(blocks,str): return blocks
    if not isinstance(blocks,list): return ""
    return "\n".join(b["text"] for b in blocks if isinstance(b,dict)
                     and b.get("type") in ("text","output_text") and isinstance(b.get("text"),str))

def milliseconds(stamp):
    if isinstance(stamp,(int,float)): return int(stamp)
    if not isinstance(stamp,str): return None
    # Agy omits trailing zeros. Python 3.9 expects 3 or 6 fractional digits.
    stamp=re.sub(r"\.(\d{1,5})(?=[Z+-]|$)",lambda m:m[0].ljust(7,"0"),stamp)
    try: return int(datetime.fromisoformat(stamp.replace("Z","+00:00")).timestamp()*1000)
    except (ValueError,OverflowError,OSError): return None

class Record(NamedTuple):
    """Public output and the native user inputs that share it, in native order."""
    inputs: tuple
    phase: str
    answer: tuple

class Replies:
    """Fast latest read, optionally collecting a bounded sequence of public replies."""
    def __init__(self,since=None):
        self.last=self.previous=None
        self.started=self.prompt=self.turn_id=self.user_text=None
        self.phase="unknown"
        self.since=since
        self.inputs=[]
        self.records=[]

    def flush(self):
        if self.inputs:
            self.records.append(Record(tuple(self.inputs),self.phase,self.last))
            self.inputs=[]

    def start(self,stamp,prompt=None,turn_id=None,*,join=False):
        if not join or self.phase not in ("pending","progress"): self.flush()
        if self.last and self.phase=="final": self.previous=self.last
        self.last=None
        self.phase="pending"
        self.started=milliseconds(stamp)
        self.user_text=prompt if isinstance(prompt,str) else None
        self.prompt=revision(prompt.strip()) if isinstance(prompt,str) and prompt.strip() else None
        self.turn_id=turn_id
        if (self.since is not None and self.prompt and self.started is not None
                and self.started>=self.since):
            self.inputs.append((self.prompt,self.started,turn_id))

    def answer(self,source,text,phase):
        if isinstance(text,str) and text:
            self.last=(source,text)
            self.phase=phase

    def fresh(self,i):
        # A delayed, repeated "continue" must not revive the previous answer.
        if not i.get("turn"): return True
        fingerprint,stamp=i["turn"]
        if self.started is None or self.started<stamp: return False
        return not fingerprint or not self.prompt or self.prompt==fingerprint

def codex_events(path,since=None):
    """Read complete records back to the current turn, even across large tool outputs."""
    plain=Path(path)
    if plain.suffix==".zst" or not has_data(plain):
        yield from rollout(path)
        return
    blocks=[]
    with plain.open("rb") as f:
        end=f.seek(0,os.SEEK_END)
        while end:
            start=max(0,end-4*1024*1024)
            f.seek(max(0,start-1))
            if start: f.readline()  # The previous block owns a line spanning the boundary.
            events=[]
            found=False
            while f.tell()<end:
                line=f.readline()
                if not line: break
                if b'"event_msg"' not in line and b'"response_item"' not in line: continue
                try: row=json.loads(line)
                except (ValueError,UnicodeError): continue
                if not isinstance(row,dict): continue
                payload=row.get("payload")
                if not isinstance(payload,dict): continue
                kind=payload.get("type")
                if row.get("type")=="response_item":
                    # Only public final messages and the question boundaries.
                    # A single turn can publish several finals across steers.
                    if (kind=="message" and payload.get("role")=="assistant"
                            and payload.get("phase")=="final_answer"):
                        events.append(row)
                    if (kind=="function_call_output" or
                            kind=="function_call" and payload.get("name")=="request_user_input"):
                        call=dict(type=kind,name=payload.get("name"),call_id=payload.get("call_id"))
                        events.append(dict(type="response_item",payload=call))
                    continue
                if row.get("type")!="event_msg": continue
                if kind=="item_completed":
                    item=payload.get("item")
                    if not isinstance(item,dict): continue
                    # Async prompts publish a question-bearing message. The
                    # function output only acknowledges queuing that message.
                    if item.get("type")=="UserMessage" or (
                            item.get("type")=="AgentMessage" and item.get("questions")):
                        questions=item.get("questions")
                        boundary=dict(type=item["type"],id=item.get("id"),
                                      questions=len(questions) if isinstance(questions,list) else int(bool(questions)))
                        if item["type"]=="UserMessage": boundary["content"]=item.get("content")
                        events.append(dict(type="event_msg",timestamp=row.get("timestamp"),payload=dict(type=kind,item=boundary)))
                    continue
                if kind in ("task_started","user_message"):
                    if since is None or (milliseconds(row.get("timestamp")) or float("inf"))<=since:
                        found=True
                elif kind not in ("task_complete","turn_aborted","error"): continue
                events.append(row)
            blocks.append(events)
            if found: break
            end=start
    for events in reversed(blocks):
        yield from events

def codex_question_reply(text,queued):
    """Only an answer referencing the actual pending call continues its turn."""
    match=re.fullmatch(r"<send_user_message_question_reply>\s*(.+?)\s*</send_user_message_question_reply>",text,re.S)
    if not match or not queued: return False
    try:
        answers=json.loads(match[1])
        if not isinstance(answers,list) or not answers: return False
        answered=set()
        for a in answers:
            tool,call,index=json.loads(a["questionItemId"])
            if tool!="request_user_input_async" or (call,index) not in queued: return False
            answered.add((call,index))
        queued.difference_update(answered)
        return True
    except (ValueError,KeyError,TypeError,IndexError):
        return False

def codex_replies(path,r):
    # A completed turn can be empty. Its lifecycle and its public answer
    # are independent, particularly after an interrupt.
    state=None
    waiting=set()
    queued=set()
    finals=[]
    for j in codex_events(path,r.since):
        if not isinstance(j,dict): continue
        if j.get("type")=="response_item":
            call=j.get("payload")
            if not isinstance(call,dict): continue
            if (state=="busy" and call.get("type")=="message" and call.get("role")=="assistant"
                    and call.get("phase")=="final_answer"):
                text=text_parts(call.get("content"))
                if text: finals.append(text)
            if not isinstance(call.get("call_id"),str): continue
            if call.get("type")=="function_call_output": waiting.discard(call["call_id"])
            elif call.get("type")=="function_call" and call.get("name")=="request_user_input":
                waiting.add(call["call_id"])
            continue
        if j.get("type")!="event_msg": continue
        p=j.get("payload")
        if not isinstance(p,dict): continue
        event=p.get("type")
        if event in ("task_started","user_message"):
            waiting.clear()
            queued.clear()
        if event=="item_completed":
            item=p.get("item")
            if not isinstance(item,dict): continue
            if item.get("type")=="UserMessage":
                text=text_parts(item.get("content"))
                if codex_question_reply(text,queued): continue
                queued.clear()
                # Codex can steer within a turn without a second task_started.
                # Keep the turn ID while dating the newly published input.
                if state=="busy" and j.get("timestamp") and item.get("content"):
                    # The first UserMessage may be persisted after two more
                    # Tab presses. Its task_started still identifies its turn.
                    stamp=r.started if not r.prompt and r.started is not None else j["timestamp"]
                    r.start(stamp,text,r.turn_id,join=True)
            elif (item.get("type")=="AgentMessage" and item.get("questions")
                  and isinstance(item.get("id"),str)):
                questions=item["questions"]
                count=len(questions) if isinstance(questions,list) else int(questions)
                queued.update((item["id"],j) for j in range(count))
            continue
        if event=="task_started":
            finals.clear()
            r.start(j.get("timestamp"),turn_id=p.get("turn_id"))
            state="busy"
        elif event=="user_message":
            tid=r.turn_id if r.phase=="pending" else None
            if not tid: finals.clear()
            r.start(j.get("timestamp"),p.get("message"),p.get("turn_id") or tid,join=bool(tid))
            state="busy"
        elif r.turn_id and p.get("turn_id") and r.turn_id!=p["turn_id"]:
            continue
        elif event=="turn_aborted":
            finals.clear()
            r.last=None
            r.phase="aborted"
            state="idle"
        elif event=="task_complete" and r.phase!="aborted":
            r.phase="unknown"
            # last_agent_message normally mirrors the last public item,
            # not the entire output. Never publish anything before completion.
            last=p.get("last_agent_message")
            if isinstance(last,str) and last:
                if finals and finals[-1].strip()==last.strip(): finals[-1]=last
                elif not finals or "\n\n".join(finals).strip()!=last.strip(): finals.append(last)
            r.answer("complete","\n\n".join(finals),"final")
            finals.clear()
            state="idle"
        elif event=="error":
            state="error"
    r.questions=tuple(sorted(waiting | {call for call,_ in queued})) if state=="busy" else ()
    return "attention" if r.questions else state

@lru_cache(maxsize=128)
def _codex_state(path,version):
    # Cache only lifecycle metadata, never transcript text. A changing
    # rollout invalidates this entry even when the tty stays silent.
    r=Replies()
    state=codex_replies(path,r)
    return state,r.started,r.turn_id,r.questions

def opencode_requests(i, *, resource):
    """Only session metadata. All actual interaction stays in the tmux pane."""
    exe=shutil.which("opencode",path=ENV["PATH"])
    if not exe: raise Problem("未找到 OpenCode")
    out=subprocess.run([exe,"api",f"session.{resource}.list","--param","sessionID="+i["native"]],
                       env=ENV,cwd=i["cwd"],stdin=subprocess.DEVNULL,
                       capture_output=True,timeout=.4,check=True)
    rows=json.loads(out.stdout)["data"]
    return rows if isinstance(rows,list) else []

def opencode_pending(i, *, permission_first=False, forms=None):
    """Scope a native signal to this conversation, never a different tab."""
    if not i.get("native"): return None
    resources=("permission","form") if permission_first else ("form","permission")
    for resource in resources:
        try:
            rows=opencode_requests(i,resource=resource)
            current=[row for row in rows if isinstance(row,dict) and row.get("sessionID")==i["native"]]
            ids=sorted(str(row.get("id","")) for row in current)
            if resource=="form" and forms is not None:
                for row in current:
                    for field in row.get("fields") or []:
                        if isinstance(field,dict) and isinstance(field.get("options"),list):
                            forms.append((len(field["options"]),field.get("custom") is True))
            if ids: return resource,ids
        except (Problem,OSError,subprocess.SubprocessError,ValueError,TypeError,KeyError):
            continue
    return None

def opencode_retracted(i):
    try:
        with database("opencode") as db:
            return bool(db.execute("""SELECT 1 FROM session_v2 s WHERE s.id=? AND s.directory=?
                AND (s.time_busy IS NULL OR s.time_busy<=s.time_idle)
                AND NOT EXISTS(SELECT 1 FROM session_message m WHERE m.session_id=s.id
                               AND m.type='user' AND m.time_created>=?)
                AND NOT EXISTS(SELECT 1 FROM session_inbox q WHERE q.session_id=s.id)""",
                (i["native"],i["cwd"],i["turn"][1])).fetchone())
    except READ_ERRORS:
        return False

def opencode_inbox(i):
    """Queued native message IDs survive some interruptions, even when idle."""
    if not i.get("native") or i["kind"]!="opencode": return []
    try:
        with database("opencode") as db:
            return [uid for uid, in db.execute("""SELECT q.id FROM session_inbox q
                JOIN session_v2 s ON s.id=q.session_id WHERE q.session_id=? AND s.directory=?
                AND q.type='user' ORDER BY q.time_created""",(i["native"],i["cwd"]))]
    except READ_ERRORS:
        return []

def _opencode_state(db,ident,cwd):
    # time_busy can stay NULL throughout tool use, and time_idle can still
    # describe the previous turn. Dismissing a native form can terminate
    # the assistant step without a separate idle event. Only the newest
    # step's top-level result counts, never a nested tool error.
    row=db.execute("""SELECT s.idle_outcome,s.time_idle,s.time_busy,
        (SELECT time_created FROM session_message WHERE session_id=s.id
         AND type='user' ORDER BY seq DESC LIMIT 1),
        (SELECT CASE WHEN type='assistant' AND json_extract(data,'$.finish')='error'
                      AND json_extract(data,'$.time.completed') IS NOT NULL
                 THEN CASE WHEN json_extract(data,'$.error.type')='aborted'
                           THEN 'aborted' ELSE 'error' END
                 ELSE type END
         FROM session_message WHERE session_id=s.id
         AND type IN ('user','assistant','idle','error') ORDER BY seq DESC LIMIT 1)
        FROM session_v2 s WHERE s.id=? AND s.directory=?""",(ident,cwd)).fetchone()
    if not row: return None,None
    outcome,idle,busy,started,event=row
    # A failed assistant *attempt* is followed by automatic retries.
    # Until the session closes its busy interval, do not enable resend.
    if event=="error" and busy and (not idle or busy>idle): return "busy",started
    if event=="error": return "error",started
    if event=="aborted" and started: return "idle",started
    if event=="user" or (event=="assistant" and started) or (busy and (not idle or busy>idle)):
        return "busy",started
    if event=="idle" and idle and started and idle>=started:
        return ("error" if outcome=="failed" else "idle"),started
    return None,None

def _agy_state(db,ident,cwd):
    row=db.execute("""SELECT status,not_fully_idle,has_waiting_steps,killed,
        last_user_input_time,workspace_uris FROM conversation_summaries
        WHERE conversation_id=? AND non_top_level=0""",(ident,)).fetchone()
    if not row or not workspace_matches(row[5],cwd): return None,None
    status,working,waiting,killed,stamp,_=row
    if waiting: return "attention",milliseconds(stamp)
    if killed: return "error",milliseconds(stamp)
    if working or status=="CASCADE_RUN_STATUS_RUNNING": return "busy",milliseconds(stamp)
    if status=="CASCADE_RUN_STATUS_IDLE" and working==0 and waiting==0:
        return "idle",milliseconds(stamp)
    return None,None

def lifecycle(i,p):
    """Read the linked conversation only. Never infer idle from file age."""
    ident=i.get("native")
    if not ident: return None,None
    try:
        kind,cwd=i["kind"],i["cwd"]
        if kind=="claude":
            row=claude_record(i,p)
            if row.get("sessionId")!=ident: return None,None
            state=row.get("status")
            if state in ("waiting","needs_input"): state="attention"
            if state not in ("busy","idle","error","attention"): return None,None
            started=milliseconds(row.get("promptedAt"))
            if state=="idle" and started and (row.get("statusUpdatedAt") or 0)<started:
                return None,None
        elif kind=="codex":
            with database(kind) as db:
                row=db.execute("SELECT rollout_path FROM threads WHERE id=? AND cwd=?",(ident,cwd)).fetchone()
            if not row or not isinstance(row[0],str) or row[0].endswith(".zst"): return None,None
            info=Path(row[0]).stat()
            state,started,turn,questions=_codex_state(row[0],(info.st_ino,info.st_size,info.st_mtime_ns))
            p["codex_turn"]=turn
            p["codex_questions"]=questions
            if started is None: return None,None
        else:
            with database(kind) as db:
                if kind=="opencode": state,started=_opencode_state(db,ident,cwd)
                elif kind=="agy": state,started=_agy_state(db,ident,cwd)
                else: return None,None
        # Submission can precede publication of the new turn by seconds.
        # Neither a previous idle nor a previous failure may finish this one.
        if started: p["native_start"]=started
        dated=state in ("idle","error") or (kind=="codex" and state=="attention")
        boundary=i["turn"][1] if i.get("turn") else None
        if (state in ("attention","error") or state=="idle" and i.get("interrupted_at")) and i.get("followups"):
            group,_=task_group(i)
            if group: boundary=next(iter(group.values()))[1]
        if dated and boundary is not None and (not started or started<boundary):
            return None,None
        return state,started
    except READ_ERRORS:
        return None,None

def claude_queued_prompt(j):
    entry=j.get("attachment")
    if (j.get("type")=="attachment" and isinstance(entry,dict) and entry.get("type")=="queued_command"
            and entry.get("commandMode")=="prompt" and entry.get("humanTurn") is True):
        return text_parts(entry.get("prompt")),milliseconds(entry.get("timestamp") or j.get("timestamp"))
    return None,None

def claude_replies(path,r):
    for j in jsonlines(path,0 if r.since is not None else 4*1024*1024):
        if not isinstance(j,dict) or j.get("isSidechain") or j.get("isMeta"): continue
        # Claude can absorb a prompt in a running turn. It then publishes
        # a human queued_command instead of a new user message. Enqueue,
        # cancellation and background task notifications are NOT deliveries.
        if j.get("type")=="attachment":
            prompt,stamp=claude_queued_prompt(j)
            if prompt and stamp is not None:
                if r.phase!="final": r.last=None
                r.start(stamp,prompt,j.get("uuid"),join=True)
            continue
        msg=j.get("message")
        if not isinstance(msg,dict): continue
        content=msg.get("content")
        text=text_parts(content)
        if j.get("type")=="user" and text:
            # A cancellation before the first assistant token has no
            # assistant message ID. Neither marker is a new human input.
            if (j.get("rowSource")=="harness"
                    and (j.get("interruptedMessageId") or j.get("interruptedByCancel") is True)
                    and re.fullmatch(r"\[Request interrupted by user(?: for tool use)?\]",text)):
                r.last,r.phase=None,"aborted"
                continue
            # Local menu output and background command notifications are
            # recorded as user rows, but do not start a new human turn.
            if (j.get("rowSource")=="local" or j.get("promptSource")=="system"
                    or j.get("turnOrigin")=="task_notification"):
                continue
            r.start(j.get("timestamp"),text,j.get("uuid"),join=True)
        elif j.get("type")=="assistant":
            if j.get("isApiErrorMessage"):
                r.answer("error",text,"error")
                continue
            tool=isinstance(content,list) and any(isinstance(b,dict) and b.get("type")=="tool_use" for b in content)
            phase="final" if msg.get("stop_reason") in ("end_turn","stop_sequence") and not tool else "progress"
            r.answer("assistant",text,phase)
            if tool: r.phase="progress"

def busy_receipt(i,text,receipt=None):
    """Look for this input after this submission, never an older identical line."""
    kind,ident=i["kind"],i.get("native")
    if not ident or not i.get("turn"): return None
    since=i["turn"][1]
    try:
        if kind=="opencode":
            with database(kind) as db:
                args=(ident,i["cwd"],since,text)
                row=db.execute("""SELECT m.id FROM session_message m JOIN session_v2 s ON s.id=m.session_id
                        WHERE m.session_id=? AND s.directory=? AND m.time_created>=?
                        AND m.type='user' AND json_extract(m.data,'$.text')=? LIMIT 1""",args).fetchone()
                if row:
                    if receipt is not None: receipt["native_id"]=row[0]
                    return "accepted"
                row=db.execute("""SELECT m.delivery,m.id FROM session_inbox m JOIN session_v2 s ON s.id=m.session_id
                        WHERE m.session_id=? AND s.directory=? AND m.time_created>=? AND m.type='user'
                        AND json_extract(m.payload,'$.text')=? ORDER BY m.time_created DESC LIMIT 1""",args).fetchone()
                if row and receipt is not None: receipt["native_id"]=row[1]
                if row and row[0]=="queue": return "queued"
                if row and row[0]=="steer": return "steer_pending"
        elif kind=="claude":
            queued=False
            path=project(i["cwd"])/(ident+".jsonl")
            for j in jsonlines(path,256*1024):
                if not isinstance(j,dict) or j.get("isSidechain") or j.get("isMeta"): continue
                if (milliseconds(j.get("timestamp")) or 0)<since: continue
                if j.get("type")=="queue-operation":
                    if j.get("operation")=="enqueue" and j.get("content")==text: queued=True
                    elif j.get("operation") in ("remove","dequeue"): queued=False
                    continue
                if j.get("type")=="attachment":
                    prompt,stamp=claude_queued_prompt(j)
                    if prompt!=text or not stamp or stamp<since: continue
                elif (j.get("type")!="user" or j.get("turnOrigin")!="human"
                      or not isinstance(j.get("message"),dict)
                      or text_parts(j["message"].get("content"))!=text): continue
                if receipt is not None: receipt["native_id"]=j.get("uuid")
                return "accepted"
            if queued: return "queued"
        elif kind=="codex":
            r=replies(i)
            if r.started and r.started>=since and r.user_text==text:
                if receipt is not None: receipt["native_id"]=r.turn_id
                return "accepted"
        elif kind=="agy":
            if any(stamp>=since and body==text for stamp,_,body in agy_inputs(i)):
                return "recorded"
    except READ_ERRORS:
        pass
    return None

def opencode_replies(db,ident,cwd,r):
    # Traverse backwards to the previous user turn, even if idle events follow.
    rows=[]
    # OpenCode 2.6 stores assistant blocks in a separate ordered table.
    # Older databases contain inline content and may have no message id.
    parts=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='session_part'").fetchone()
    message_id="m.id" if parts else "NULL"
    for kind,stamp,data,mid in db.execute(f"""SELECT m.type,m.time_created,m.data,{message_id} FROM session_message m
            JOIN session_v2 s ON s.id=m.session_id WHERE m.session_id=? AND s.directory=?
            AND m.type IN ('user','assistant','idle','error') ORDER BY m.seq DESC""",(ident,cwd)):
        rows.append((kind,stamp,data,mid))
        if kind=="user":
            if r.since is not None and stamp<r.since: break
            if r.since is None and sum(row[0]=="user" for row in rows)==2: break
    finish_on_idle=False
    for kind,stamp,data,mid in reversed(rows):
        if kind=="idle":
            event=json.loads(data) if data else {}
            outcome=event.get("outcome") if isinstance(event,dict) else None
            if outcome in ("failed","interrupted"):
                r.phase="error" if outcome=="failed" else "aborted"
            elif finish_on_idle and outcome in (None,"succeeded") and r.last and r.phase=="progress":
                r.phase="final"
            continue
        finish_on_idle=False
        obj=json.loads(data)
        if not isinstance(obj,dict): continue
        if kind=="user": r.start(stamp,obj.get("text"),mid,join=True)
        elif kind=="assistant":
            text=text_parts(obj.get("content"))
            if mid and not text:
                blocks=db.execute("""SELECT data FROM session_part WHERE session_id=? AND message_id=?
                    AND type IN ('text','output_text') ORDER BY ordinal""",(ident,mid))
                text=text_parts([json.loads(block) for block, in blocks])
            # Older records omit finish. Only that same public message can
            # use a subsequent idle as evidence. A tool call or an empty
            # last step must never promote an earlier progress update.
            finish=obj.get("finish")
            if text.strip():
                finish_on_idle=finish is None
                r.answer("assistant",text,"final" if finish in ("stop","end_turn") else "progress")
            else:
                r.last=None
                r.phase="pending"
            clock=obj.get("time")
            if obj.get("finish")=="error" and isinstance(clock,dict) and clock.get("completed") is not None:
                error=obj.get("error")
                r.phase="aborted" if isinstance(error,dict) and error.get("type")=="aborted" else "error"
                if r.phase=="error" and db.execute("""SELECT 1 FROM session_v2
                        WHERE id=? AND directory=? AND time_busy<=?
                        AND (time_idle IS NULL OR time_busy>time_idle)""",(ident,cwd,stamp)).fetchone():
                    r.last,r.phase=None,"pending"
        elif kind=="error":
            r.phase="error"

def replies(i,since=None):
    r=Replies(since)
    kind,ident=i["kind"],i["native"]
    if not ident or kind=="agy": return r
    if kind=="claude":
        claude_replies(project(i["cwd"])/(ident+".jsonl"),r)
    else:
        with database(kind) as c:
            if kind=="codex":
                row=c.execute("SELECT rollout_path FROM threads WHERE id=? AND cwd=?",(ident,i["cwd"])).fetchone()
                if row and row[0]: codex_replies(row[0],r)
            elif kind=="opencode":
                opencode_replies(c,ident,i["cwd"],r)
    r.flush()
    return r

READ_ERRORS=(OSError,ValueError,sqlite3.Error,KeyError,TypeError,OverflowError)

def result(i):
    """Return only a native answer belonging to the current turn."""
    try:
        r=replies(i)
        return r.last if r.fresh(i) else None
    except READ_ERRORS: return None

def screen_answer(kind,s):
    """Never call text from an unrecognized screen a complete reply."""
    lines=compact(s).splitlines()
    prefix={"agy":"> ","codex":"› ","claude":"❯ "}.get(kind)
    if kind=="agy":
        if lines and lines[-1].startswith("? for shortcuts"):
            lines.pop()
            if lines and (lines[-1]==">" or lines[-1].startswith("> ")): lines.pop()
        elif lines and lines[-1]==">": lines.pop()
        # A dismissed slash menu is echoed after the last answer. Only
        # remove the exact local command + matching client acknowledgement.
        while len(lines)>=2:
            menu=re.fullmatch(r"> (/(?:effort|model|context|resume))",lines[-2])
            if not menu or lines[-1].strip()!="⎿  Exited "+menu[1]+" command": break
            del lines[-2:]
    elif kind in ("codex","claude"):
        for k in range(len(lines)-1,-1,-1):
            if (lines[k].strip()==prefix.strip() or (kind=="codex" and
                    (lines[k].startswith(("› Ask Codex to do anything","» ")) or lines[k].strip()=="»"))):
                lines=lines[:k]
                break
    if prefix:
        for k in range(len(lines)-1,-1,-1):
            if lines[k].startswith(prefix) and not lines[k].startswith("> Plan mode:"):
                body=lines[k+1:]
                if kind=="codex":
                    # Continuations of a long prompt are indented. Start at the
                    # first public assistant line, never the echoed question.
                    first=next((j for j,line in enumerate(body) if line.startswith("• ")),None)
                    if first is not None: body=body[first:]
                return "\n".join(body).strip(),True
    if kind=="opencode":
        for k in range(len(lines)-1,-1,-1):
            if re.match(r"^ *[┃│]  \S",lines[k]):
                return "\n".join(lines[k+1:]).strip(),True
    return compact(s).strip(),False

def screen_reply(kind,s):
    return screen_answer(kind,s)[0]

AGY_MODE=re.compile(r"^/(?:plan|auto|accept-edits|fast) +")
AGY_STOP="⎿  Interrupted · What should Antigravity CLI do instead?"

def agy_stopped(text):
    # Agy clips this UI line at the pane edge, even in joined scrollback.
    # Some versions instead wrap the suffix. A clipped native interruption
    # can never certify the partial text above it as a usable answer.
    tail=text.rsplit("⎿",1)
    if len(tail)!=2: return False
    mark="".join(("⎿"+tail[1]).split())
    return mark.startswith("⎿Interrupt") and "".join(AGY_STOP.split()).startswith(mark)

def agy_inputs(i):
    """The CLI logs each submitted prompt, even when it later joins several."""
    path=HOME/".gemini/antigravity-cli/history.jsonl"
    for j in jsonlines(path,1024*1024):
        if (not isinstance(j,dict) or j.get("workspace")!=i["cwd"]
                or j.get("conversationId")!=i["native"]): continue
        display=j.get("display")
        stamp=milliseconds(j.get("timestamp"))
        if not isinstance(display,str) or not stamp: continue
        display=display.strip()
        body=AGY_MODE.sub("",display,1)
        yield stamp,display[:-len(body)] if body else "",body

def agy_body(lines,start):
    body=[]
    for k in range(start,len(lines)):
        s=lines[k]
        if s.startswith("> ") and lines[k-1].startswith("? "): continue
        if s.startswith(("> ","? for shortcuts")) or s==">" or re.fullmatch("─{6,}",s): break
        if s.startswith(("● ","▸ Thought ","○ Thought ")):
            body.clear()
        elif not s or s.startswith("  "):
            body.append(s[2:])
    return "\n".join(body).strip()

def agy_unstarted(i,entries,lines,restored):
    """Exclude only a complete, independently verified queue suffix."""
    if restored and restored==i.get("interrupt_pending"):
        group,_=task_group(i,restored[-1])
        tail=entries[-len(restored):]
        if len(tail)==len(restored) and all(
                stamp>=group[key][1] and revision(body.strip())==group[key][0]
                for key,(stamp,_,body) in zip(restored,tail)):
            return len(restored)
    # While streaming, the log already includes queued inputs. Reconcile
    # full preview lines only. A clipped or stale preview proves nothing.
    tail=lines[-16:]
    if not queue_hint("agy","\n".join(tail)): return 0
    suffix=" (alt+m to send immediately)"
    last=next((j for j in reversed(range(len(tail))) if tail[j].startswith("▸ ")
               and tail[j].endswith(suffix)),None)
    if last is None: return 0
    start=last
    while start and tail[start-1].startswith("▸ "): start-=1
    shown=[row.removeprefix("▸ ") for row in tail[start:last+1]]
    shown[-1]=shown[-1].removesuffix(suffix)
    if shown==[mode+body for _,mode,body in entries[-len(shown):]]:
        return len(shown)
    return 0

def agy_records(i,screen,*,idle,restored=()):
    """Match whole prompt echoes, not just the last line or a timestamp.

    For queued prompts Agy paints the mode prefixes together, then the
    separate bodies. A newer echo closes an earlier block even while busy.
    """
    entries=list(agy_inputs(i))
    # A restored, unexecuted prompt is logged again on Enter but only the
    # resubmission receives a transcript block. Do not drop real repeats.
    for key,link in i.get("followups",{}).items():
        resume=link.get("resume")
        if not resume: continue
        group,_=task_group(i,key)
        for tid in resume["tasks"]:
            fp,first=group[tid]
            entries=[row for row in entries if not (first<=row[0]<resume["at"] and revision(row[2].strip())==fp)]
    # The first visible line is a prefix of the first input, even when
    # several prompts share a block. Avoid scanning the full input history
    # for every echo on every wait poll. Retain native order for duplicates.
    lines=[s.rstrip() for s in screen.splitlines()]
    count=agy_unstarted(i,entries,lines,restored)
    if count: del entries[-count:]
    ordered=sorted((body,n) for n,(_,_,body) in enumerate(entries))
    blocks=[]
    for j,line in enumerate(lines):
        if not line.startswith("> ") or (j and lines[j-1].startswith("? ")): continue
        lead=line[2:]
        count=0
        # At narrow widths the mode can be the entire first row. Agy
        # wraps the body onto the next row, dropping the separator.
        while (mode:=AGY_MODE.match(lead+" ")):
            lead=lead[mode.end():]
            count+=1
        # One native mode marker per input. Old records can omit it.
        width=max(1,count)
        matches=[]
        for pos in range(bisect_left(ordered,(lead,)),len(ordered)):
            body,n=ordered[pos]
            if not body.startswith(lead): break
            if n+width>len(entries): continue
            group=entries[n:n+width]
            prompt="".join(x[1] for x in group)+"\n".join(x[2] for x in group)
            if not prompt.startswith(line[2:]): continue
            rest=prompt
            k=j
            while rest and k<len(lines):
                part=(lines[k][2:] if k==j else lines[k]).strip()
                if not part or not rest.startswith(part): break
                rest=rest[len(part):].lstrip()
                k+=1
            # Before the first token the busy client paints its activity
            # row directly below the echo, without a blank separator.
            if not rest and k<len(lines) and (not lines[k] or not idle and AGY_ACTIVITY.fullmatch(lines[k])):
                matches.append((n,k))
        if matches and len({k for _,k in matches})==1:
            start=matches[0][1]+1
            failure=surface.agy_failure("\n".join(lines[start:start+2]))
            blocks.append((width,sorted(n for n,_ in matches),agy_body(lines,start),failure))
    # A singleton echo and a merged pair can contain precisely the same
    # text. Compute both extremal ordered, non-overlapping alignments.
    # A block is identifiable iff both place it at the same input.
    earliest=[]
    start=0
    for width,indices,_,_ in blocks:
        pos=bisect_left(indices,start)
        if pos==len(indices): return []
        earliest.append(indices[pos])
        start=indices[pos]+width
    records=[]
    end=len(entries)
    verified={(pin[0],pin[3]) for pin in i.get("bindings",{}).values() if len(pin)>3}
    for pos in reversed(range(len(blocks))):
        width,indices,text,failure=blocks[pos]
        right=bisect_left(indices,end-width+1)-1
        if right<0: return []
        end=indices[right]
        n=earliest[pos]
        if earliest[pos]!=end:
            # The input log precedes painting. Keep an earlier, already
            # confirmed echo only with the same time AND exact visible
            # answer. Never resolve a fresh duplicate by its text alone.
            if not text or (entries[n][0],revision(text)) not in verified:
                records.append(Record((),"pending",None))
                continue
        inputs=tuple((revision(body.strip()),stamp,None) for stamp,_,body in entries[n:n+width])
        if failure:
            records.append(Record(inputs,"error",("error",failure)))
            continue
        closed=pos<len(blocks)-1 or idle
        phase="observed" if closed and text else "pending"
        if closed and agy_stopped(text): phase="aborted"
        records.append(Record(inputs,phase,("screen",text) if phase=="observed" else None))
    return records[::-1]

def agy_observed(i,screen,window):
    if not i.get("native"): return None
    if window and window[0]:
        fingerprint,start,end=window
    else:
        with database("agy") as db:
            status,stamp=_agy_state(db,i["native"],i["cwd"])
        if status!="idle" or not stamp: return None
        fingerprint,start,end=None,stamp-1000,stamp+1000
    matches=[rec for rec in agy_records(i,screen,idle=True) if len(rec.inputs)==1
             for fp,stamp,_ in rec.inputs if (not fingerprint or fp==fingerprint) and start<=stamp<end]
    if len(matches)!=1: return None
    if matches[0].phase=="aborted": return AGY_STOP
    return matches[0].answer[1] if matches[0].phase=="observed" else None

def report(i,p,screen,state,limit,previous=False):
    """Separate attribution, phase and clipping. A screen alone cannot attest completion."""
    note=""
    r=Replies()
    try:
        r=replies(i)
    except CompressedHistory as exc:
        note=str(exc)+"，已改读屏幕"
    except READ_ERRORS:
        note="原生记录不可用，已改读屏幕"
    # Enter may reach the tty before its native user event. Never promote
    # the previous answer while that publication is outstanding.
    pending=bool(i.get("entered") and (state=="starting" or i.get("awaiting_input")))
    if p and p.get("unresolved") and i.get("native"):
        r=Replies()
        note="当前对话归属未确认，已忽略旧会话答复"
    fresh=not pending and r.fresh(i)
    got=r.last if fresh else None
    phase=r.phase
    uncertain=False
    observed=None
    if i["kind"]=="agy" and i.get("native") and not (p and p.get("unresolved")):
        window=None
        if previous and i.get("turn") and i.get("recent_turns"):
            window=(*i["recent_turns"][-1],i["turn"][1])
        if window or (not previous and not pending and state=="idle"):
            bounds=window or ((*i["turn"],float("inf")) if i.get("turn") else None)
            with contextlib.suppress(*READ_ERRORS,Problem,subprocess.SubprocessError):
                if not window: observed=agy_observed(i,screen,bounds)
                if not observed:
                    # A long answer pushes its own prompt off the visible
                    # grid. Recover the boundary before clipping the result.
                    observed=agy_observed(i,capture(i,30000,join=True),bounds)
    if observed and observed.endswith(AGY_STOP) and previous:
        raise Problem("该轮只有中断提示，未返回为答复")
    if (not previous and not pending and
            (i.get("retracted") or (fresh and phase=="aborted")
             or (observed and observed.endswith(AGY_STOP)))):
        phase,source,text="aborted","none",""
        note="本轮已中断，OpenCode 已将消息还原到草稿" if i.get("retracted") else "本轮已中断"
    elif observed:
        source,text,phase="screen",observed,"previous" if previous else "observed"
        note="已匹配该会话的输入时间和终端回显，终端文字不保证完整"
    elif previous:
        got=r.previous if fresh else r.last or r.previous
        source,text=got or ("none","")
        phase="previous" if got else "unknown"
        if not got: note="未找到可核对的上一轮原生答复"
    elif pending:
        source,text,phase="none","","pending"
        note="已按回车，正在等待客户端确认输入"
    elif got:
        source,text=got
        if phase=="final" and state in ("busy","attention","error"):
            phase="progress"
    else:
        if not fresh:
            phase="unknown" if state=="idle" else "pending"
        if state=="error": phase="error"
        elif state=="busy" and phase in ("pending","unknown"): phase="progress"
        source="screen"
        tail=capture(i,EXIT_HISTORY,join=True) if p and p["dead"] else screen
        text,bounded=screen_answer(i["kind"],tail)
        if limit==0 and not bounded and p:
            more=capture(i,30000,join=True)
            whole,found=screen_answer(i["kind"],more)
            if found: text,bounded=whole,True
        uncertain=not bounded
        old=r.previous if fresh else r.last
        if (old and old[1] and old[1] in text) or (not fresh and r.last and not bounded):
            text=""
            note="本轮还没有可核对的新答复，可用 --previous 回看旧答"
        elif not note:
            note="仅有屏幕内容，可能不完整" if bounded else "屏幕中的轮次边界不明，可能包含回显或截断"
    clipped=0<limit<len(text)
    if clipped: text="[…]"+text[-limit:]
    out=dict(source=source,phase=phase,final=phase=="final",truncated=clipped,ambiguous=uncertain,text=text)
    if note: out["note"]=note
    return out
