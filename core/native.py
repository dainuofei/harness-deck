"""Optional read-only native history and precise replies. No writes to harness databases."""
import json, re, sqlite3, contextlib, urllib.parse, os
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from engine import (HOME, ROOT, EXIT_HISTORY, Problem, capture, revision, locked, load, save,
                    compact, items, panes, unlinked_peers)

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

def project(cwd):
    return HOME/".claude/projects"/re.sub(r"[^a-zA-Z0-9]","-",cwd)

def has_data(path):
    try:
        return path.is_file() and path.stat().st_size>0
    except FileNotFoundError:
        return False

def workspace_matches(uris,cwd):
    try:
        places=json.loads(uris or '[]')
        return isinstance(places,list) and any(
            isinstance(x,str) and urllib.parse.unquote(urllib.parse.urlparse(x).path).rstrip('/')==cwd.rstrip('/')
            for x in places)
    except (TypeError,ValueError):
        return False

def saved_rows(db,kind,cwd,ident):
    """Use the same eligibility checks for exact resume and the project picker."""
    if kind=="codex":
        sql="""SELECT id,coalesce(nullif(name,''),title),updated_at,rollout_path FROM threads
               WHERE cwd=? AND archived=0 AND agent_role IS NULL
               AND (has_user_event=1 OR first_user_message!='' OR name!='')"""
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
    return " ".join(t.split())[:88]

def claude_title(path,cwd):
    """Require a project match even when the log starts with a custom title."""
    matched=False
    prompt=custom=""
    with path.open("rb") as f:
        for line in f:
            # Renames are appended anywhere in a log. Avoid decoding large
            # tool and assistant payloads once we have a fallback prompt.
            if b'custom-title' not in line and (prompt or b'"user"' not in line):
                continue
            try: row=json.loads(line)
            except ValueError: continue
            if not isinstance(row,dict): continue
            if row.get("type")=="custom-title":
                custom=simple(row.get("customTitle"))
            elif row.get("type")=="user" and row.get("cwd")==cwd:
                matched=True
                msg=row.get("message")
                if not prompt and not row.get("isMeta") and isinstance(msg,dict):
                    prompt=simple(text_parts(msg.get("content")))
    return (custom or prompt or "Claude Code") if matched else ""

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

def codex_first_turn(path):
    """Thread creation may precede the first prompt by hours."""
    if not path: return None
    try:
        for row in jsonlines(Path(path)):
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
        sql="""SELECT id,first_user_message,rollout_path FROM threads
               WHERE cwd=? AND created_at BETWEEN ? AND ?"""
        with database(kind) as c:
            for ident,msg,path in c.execute(sql,(i["cwd"],i["created"]-2,ts+5)):
                if ok(msg): yield ident,codex_first_turn(path)
    elif kind=="opencode":
        sql="""SELECT s.id,json_extract(m.data,'$.text'),m.time_created
               FROM session_v2 s JOIN session_message m ON m.session_id=s.id
               WHERE s.directory=? AND m.type='user' AND m.time_created BETWEEN ? AND ?"""
        with database(kind) as c:
            for ident,msg,when in c.execute(sql,(i["cwd"],(ts-4)*1000,(ts+6)*1000)):
                if ok(msg): yield ident,when

def welcome_screen(i):
    """A sibling still on its unused start page has not submitted a turn."""
    if i["kind"] not in ("codex","opencode"): return False
    try:
        lines=[line.strip() for line in capture(i,join=True).splitlines() if line.strip()]
    except (OSError,Problem):
        return False
    if not lines: return False
    if i["kind"]=="codex":
        return (lines[0].startswith(">_ OpenAI Codex")
                and any(s.startswith("To get started, describe a task") for s in lines)
                and [s for s in lines if s.startswith("›")]==["› Ask Codex to do anything"])
    # A title tab can appear as soon as another window creates a session.
    if lines[0].endswith("+ New session"): lines=lines[1:]
    return (len(lines)>4 and lines[0]=="▄" and lines[1].startswith("█▀▀█")
            and any(s.startswith(("┃  Ask anything…","┃  Ask anything...")) for s in lines))

def timely_ids(events, start):
    return {uid for uid,t in events if uid and isinstance(t,(int,float)) and start<=t<=start+1000}

def distinct_peers(pending, others, found):
    """Several independent tasks can be submitted before the first result read."""
    peers={o["target"]:o for o in others}
    reserved=found | {o["native"] for o in others}
    for target in pending:
        peer=peers.get(target)
        if not peer: return False
        if not peer.get("probe"):
            if not welcome_screen(peer): return False
            continue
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
            row=next(jsonlines(Path(path)),{})
            if row.get("type")!="session_meta": continue
            meta=row.get("payload",{})
            if meta.get("id")!=uid or meta.get("forked_from_id")!=parent: continue
            stamp=datetime.fromisoformat(meta["timestamp"].replace("Z","+00:00"))
            candidates.append((uid,int(stamp.timestamp()*1000)))
    found=timely_ids(candidates,int(started*1000))
    return found.pop() if len(found)==1 else ""

def selected_history(i,screen):
    """After a native switch, demand a unique saved turn visible in this pane."""
    kind=i["kind"]
    text=compact(screen)
    if "Pane is dead" in text:
        p=panes().get(i["target"])
        if p and p["dead"]:
            return exit_record(i,capture(i,EXIT_HISTORY,join=True)) or ""
    if "selecting" not in i: return ""
    if "forked_at" in i: return codex_fork(i)
    if kind=="codex":
        # The index stores the *first* user message. A later follow-up
        # might itself be the opening question in a different thread.
        if not text.lstrip().startswith(">_ OpenAI Codex"): return ""
        if "T R A N S C R I P T" in text or "enter resume" in text or "Thread forked from" in text: return ""
        pairs=re.findall(r"^› (.+)\n• (.+)$",text,re.M)
        if not pairs or re.search(r"^› (.+)$",text,re.M)[1]!=pairs[0][0]: return ""
        question,answer=pairs[0][0],pairs[-1][1]
        sql="""SELECT id FROM threads WHERE cwd=? AND first_user_message=?
               AND archived=0 AND agent_role IS NULL LIMIT 2"""
    elif kind=="opencode":
        pairs=re.findall(r"^ *[┃│]  (\S.*)\n +(\S.*)\n +\S.* · ",text,re.M)
        if not pairs: return ""
        question,answer=pairs[-1]
        sql="""SELECT DISTINCT s.id FROM session_v2 s JOIN session_message m ON s.id=m.session_id
               WHERE s.directory=? AND m.type='user' AND json_extract(m.data,'$.text')=?
               AND s.parent_id IS NULL AND s.time_archived IS NULL LIMIT 2"""
    else: return ""
    with database(kind) as db:
        matches=list(db.execute(sql,(i["cwd"],question)))
    if len(matches)!=1: return ""
    ident=matches[0][0]
    # A tab click can reach tmux before the new body has been drawn.
    if kind=="opencode" and ident==i["selecting"]: return ""
    reply=result(dict(i,native=ident))
    if reply and reply[1].strip()==answer: return ident
    return ""

def identify(i):
    """Bind only a unique, timely input from this terminal's project."""
    if i.get("conversation") and not i["native"]:
        # An ambiguous /new first turn can still acquire definitive
        # evidence from the normal exit footer of this exact pane.
        try:
            ident=selected_history(i,capture(i,join=True))
        except (OSError,Problem,ValueError,sqlite3.Error,TypeError,KeyError,AttributeError,OverflowError):
            ident=""
        if ident:
            with locked():
                cur=load(i["id"])
                if cur["target"]!=i["target"]: return i
                if cur.get("conversation")==i["conversation"] and not cur["native"]:
                    cur["native"]=ident
                    for key in ("selecting","forked_at","probe","probe_end","probe_peers"):
                        cur.pop(key,None)
                    save(cur)
                return cur
        if "selecting" in i: return i
    if not i.get("probe"): return i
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
    with locked():
        cur=load(i["id"])
        if cur["target"]!=i["target"]: return i
        if cur.get("probe")!=i["probe"] or cur["native"]!=i["native"]: return cur
        others=[o for o in items() if o["target"]!=i["target"] and o["kind"]==i["kind"]]
        # A client may need time to record a key. Only allow that delay
        # when an unlinked sibling couldn't have submitted it instead.
        pending=unlinked_peers(i,others)
        # A probe can be a follow-up to a manual turn. It does not tell
        # us which conversation that terminal has open.
        resolved={o["target"] for o in others if o["native"]}
        pending.update(set(i.get("probe_peers",()))-resolved)
        if pending and len(found)==1:
            end=int(i.get("probe_end",ts)*1000)
            if (not any(uid in found and start<=t<=end for uid,t in events)
                    and not distinct_peers(pending,others,found)):
                found.clear()
        occupied=any(o["native"] in found or (o.get("probe") and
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

def result(i):
    """Only return assistant text, never raw traces, tool arguments or reasoning."""
    kind=i["kind"]
    ident=i["native"]
    if not ident: return None
    try:
        if kind=="claude":
            answer=None
            for j in jsonlines(project(i["cwd"])/(ident+".jsonl"),4*1024*1024):
                if j.get("type")=="user" and not j.get("isMeta") and text_parts(j["message"]["content"]): answer=None
                if j.get("type")=="assistant" and not j.get("isSidechain"):
                    t=text_parts(j["message"]["content"])
                    if t: answer=("error" if j.get("isApiErrorMessage") else "assistant",t)
            return answer
        if kind=="agy": return None
        with database(kind) as c:
            if kind=="codex":
                r=c.execute("SELECT rollout_path FROM threads WHERE id=? AND cwd=?",(ident,i["cwd"])).fetchone()
                if not r: return None
                answer=None
                for j in jsonlines(Path(r[0]),4*1024*1024):
                    if j.get("type")!="event_msg": continue
                    p=j.get("payload",{})
                    if p.get("type") in ("task_started","turn_aborted"): answer=None
                    if p.get("type")=="task_complete" and p.get("last_agent_message"):
                        answer=("complete",p["last_agent_message"])
                return answer
            if kind=="opencode":
                r=c.execute("SELECT m.type,json_extract(m.data,'$.content') FROM session_message m JOIN session_v2 s ON s.id=m.session_id WHERE m.session_id=? AND s.directory=? AND m.type IN ('user','assistant') ORDER BY m.seq DESC LIMIT 1",(ident,i["cwd"])).fetchone()
                if r and r[0]=="assistant" and r[1]:
                    t=text_parts(json.loads(r[1]))
                    if t: return ("assistant",t)
    except (OSError,ValueError,sqlite3.Error,KeyError,TypeError): pass
    return None

def screen_reply(kind,s):
    lines=compact(s).splitlines()
    if kind=="agy":
        start=next((k for k in reversed(range(len(lines))) if re.match(r"^> \S",lines[k]) and not lines[k].startswith("> Plan mode:")),None)
        if start is not None:
            lines=lines[start+1:]
            while lines and (lines[-1].strip()==">" or lines[-1].startswith("? for shortcuts")): lines.pop()
    return "\n".join(lines[-18:]).strip()
