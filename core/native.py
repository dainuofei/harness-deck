"""Optional read-only native history and precise replies. No writes to harness databases."""
import json, re, sqlite3, contextlib, urllib.parse, datetime, os
from pathlib import Path
from engine import HOME, ROOT, revision, locked, load, save, compact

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

def missing_claude_history(i):
    """--session-id reserves an ID before Claude saves any conversation."""
    if i["kind"]!="claude": return False
    if not i.get("native"): return True
    path=project(i["cwd"])/(i["native"]+".jsonl")
    try:
        # A file with only startup metadata isn't resumable either.
        return not any(isinstance(row,dict) and row.get("type") in ("user","assistant")
                       for row in jsonlines(path))
    except FileNotFoundError:
        return True
    except OSError:
        # If the transcript cannot be inspected, let the native CLI decide.
        return False

def simple(t):
    if not isinstance(t,str): return ""
    return " ".join(t.split())[:88]

def history(kind,cwd,n=15):
    rows=[]
    if kind=="claude":
        files=sorted(project(cwd).glob("*.jsonl"),key=lambda f:-f.stat().st_mtime)
        for f in files[:n*2]:
            title=custom=""
            for ix,j in enumerate(jsonlines(f)):
                if ix>100: break
                if not isinstance(j,dict): continue
                if j.get("type")=="custom-title":
                    custom=simple(j.get("customTitle"))
                if j.get("type")=="user" and j.get("cwd")==cwd:
                    prompt="" if j.get("isMeta") else simple(j["message"].get("content",""))
                    title=custom or prompt or "Claude Code"
                    break
            if title: rows.append((f.stem,title,int(f.stat().st_mtime)))
            if len(rows)>=n: break
    else:
        with database(kind) as c:
            if kind=="codex":
                rows=c.execute("SELECT id,coalesce(nullif(name,''),title),updated_at FROM threads WHERE cwd=? AND archived=0 AND (has_user_event=1 OR first_user_message!='') AND agent_role IS NULL ORDER BY updated_at DESC LIMIT ?",(cwd,n)).fetchall()
            elif kind=="opencode":
                rows=c.execute("SELECT id,title,time_updated/1000 FROM session_v2 WHERE directory=? AND parent_id IS NULL AND time_archived IS NULL ORDER BY time_updated DESC LIMIT ?",(cwd,n)).fetchall()
            elif kind=="agy":
                for ident,title,uris,ts in c.execute("SELECT conversation_id,title,workspace_uris,last_modified_time FROM conversation_summaries WHERE non_top_level=0 ORDER BY last_modified_time DESC"):
                    places=json.loads(uris or '[]')
                    if any(urllib.parse.unquote(urllib.parse.urlparse(x).path).rstrip('/')==cwd.rstrip('/') for x in places):
                        rows.append((ident,title,datetime.datetime.fromisoformat(ts).timestamp()))
                        if len(rows)>=n: break
    return [dict(id=i,title=simple(t) or i,updated=int(ts)) for i,t,ts in rows]

def identify(i):
    """Only bind a native record on a unique exact prompt, directory and time match."""
    if i["native"] or not i.get("probe"): return i
    kind=i["kind"]
    fingerprint,ts=i["probe"]
    def ok(s): return revision(s.strip())==fingerprint
    found=set()
    try:
        if kind=="agy":
            for j in jsonlines(HOME/".gemini/antigravity-cli/history.jsonl",256000):
                if j.get("workspace")==i["cwd"] and abs(j.get("timestamp",0)/1000-ts)<6:
                    msg=j.get("display","")
                    if ok(msg) or ok(re.sub(r'^/(?:plan|auto|accept-edits|fast) +','',msg)):
                        found.add(j.get("conversationId"))
        else:
            with database(kind) as c:
                if kind=="codex":
                    for ident,msg in c.execute("SELECT id,first_user_message FROM threads WHERE cwd=? AND created_at BETWEEN ? AND ?",(i["cwd"],i["created"]-2,ts+5)):
                        if msg and ok(msg): found.add(ident)
                if kind=="opencode":
                    for ident,msg in c.execute("SELECT s.id,json_extract(m.data,'$.text') FROM session_v2 s JOIN session_message m ON m.session_id=s.id WHERE s.directory=? AND m.type='user' AND m.time_created BETWEEN ? AND ?",(i["cwd"],(ts-4)*1000,(ts+6)*1000)):
                        if msg and ok(msg): found.add(ident)
        found.discard(None)
        if len(found)==1:
            with locked():
                cur=load(i["id"])
                if cur["target"]==i["target"] and not cur["native"] and cur.get("probe")==i["probe"]:
                    from engine import items
                    if any(o["target"]!=cur["target"] and o["kind"]==kind and
                           (o.get("native") in found or (o.get("probe") and o["probe"][0]==fingerprint and abs(o["probe"][1]-ts)<6))
                           for o in items()): return i
                    cur["native"]=found.pop()
                    save(cur)
                    return cur
    except (OSError,ValueError,sqlite3.Error,KeyError,TypeError): pass
    return i

def text_parts(blocks):
    if isinstance(blocks,str): return blocks
    return "\n".join(b.get("text","") for b in blocks if b.get("type") in ("text","output_text"))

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
