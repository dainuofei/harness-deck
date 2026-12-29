"""Small controller views and guarded actions on the original tmux pane."""
import concurrent.futures
import contextlib
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import tempfile
import time

import controls
import engine as e
import messages
import native
import surface
import tasks

ERRORS = (e.Problem, OSError, ValueError, sqlite3.Error, subprocess.SubprocessError)
Problem = e.Problem


def reader(name=None):
    return e.validate(name or os.environ.get("HDECK_READER") or "lead")


def memory(key, name=None):
    # Separate from read --delta. Only hashes/counters are persisted, never drafts.
    return e.workspace_dir() / ".pilot" / (e.validate(key).lower()+"."+reader(name))


def load_memory(key, name=None):
    try:
        return json.loads(memory(key,name).read_text())
    except (FileNotFoundError, ValueError):
        return {}


def save_memory(key, name=None, **values):
    path=memory(key,name)
    path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    data=load_memory(key,name)
    data.update(values)
    with tempfile.NamedTemporaryFile("w",dir=path.parent,delete=False) as f:
        json.dump(data,f)
    os.replace(f.name,path)


def frame(key):
    initial=controls._prepare(key)
    with e.locked(key):
        item,info,raw=controls._snapshot(key,initial,details=True)
    info.update(controls._render(raw))
    cursor=info["cursor"]
    info["draft"]=e.visible_draft(item,raw,cursor["x"],cursor["y"],cursor["visible"]) if info["bracketed"] else None
    info.update(surface.panel(info))
    if info["view"]!="terminal": info["draft"]=None
    if item.get("interrupted_at") and info["draft"]:
        info["_field"]=raw,cursor["x"],cursor["y"],cursor["visible"]
    return info


def capture(key):
    try:
        return frame(key)
    except Problem as exc:
        item=e.load(key)
        p=e.panes().get(item["target"])
        # A first paint between two samples must not turn an empty startup
        # frame into an unavailable event. Preserve genuine identity errors.
        if p and not p["dead"] and not isinstance(exc,controls.EmptyFrame):
            raise
        state="ended" if not p or p["dead"] else "starting"
        screen=e.screen_pair(item)[0] if p and p["dead"] else ""
        text=e.capture(item,8,join=True) if screen else ""
        return dict(id=key,kind=item["kind"],state=state,state_source="process",view=state,
                    _item=item,_paint=e.revision(text),scope=controls._scope(item),text=text,
                    rev=e.screen_revision(item,screen),cursor={},draft=None)


def receipt(r):
    i=r["_item"]
    panel=None
    if r["kind"]=="opencode" and (r.get("request")=="form" or r.get("queue_menu")) and r.get("selected"):
        # The activity bar above OpenCode's form may redraw after the question.
        # Pin the complete form (including descriptions, colours and footer),
        # native request, cursor mode and selection, not the old transcript.
        lines=r["text"].split("\n")
        if r.get("queue_menu"):
            inbox=native.opencode_inbox(i)
            start=max(0,r["cursor"]["y"]-1) if inbox else -1
        else:
            inbox=None
            start=max((j for j,line in enumerate(lines) if surface.content(line)=="Questions"),default=-1)
        if start>=0:
            panel=e.revision(repr((r["pane"],r["cols"],r["rows"],start,inbox,lines[start:],
                                   [s for s in r["styles"] if s[0]>=start],r["selected"],
                                   r["cursor"] if r["cursor"]["visible"] else False)))
    batch=r.get("_batch")
    return dict(rev=r["rev"],scope=r["scope"],target=e.destination(i),paint=r["_paint"],state=r["state"],panel=panel,entered=i.get("entered"),
                active=list(batch.active) if batch and r["state"]=="busy" else [],
                human=i.get("human_input"),epoch=i.get("screen_input"))


def remember(r,name=None,**extra):
    batch=schedule(r)
    with e.locked(r["id"]):
        i=e.load(r["id"])
        if e.destination(i)==e.destination(r["_item"]) and i.get("screen_input")==r["_item"].get("screen_input"):
            if batch: batch.remember(i)
            save_memory(r["id"],name,observed=receipt(r),**extra)


def schedule(r):
    if "_batch" not in r and e.task_id(r["_item"]) and not r["_item"].get("awaiting_input"):
        r["_batch"]=tasks.Batch(r["_item"],r["state"],unresolved=r.get("unresolved"),field=r.get("_field"))
    return r.get("_batch")


def digest(r, detail=True):
    # A batch must be actionable without a second, potentially stale read.
    detail=detail or r["view"] in ("question","approval","menu","attention","commands")
    out={k:v for k,v in r.items() if not k.startswith("_") and k not in (
        "styles","text","cursor","pane","bracketed","mouse","sgr_mouse","appkeys","alternate","unresolved","cols","rows")}
    i=r["_item"]
    lines=surface.visible(r["text"].splitlines())
    batch=schedule(r)
    if batch: out.update(batch.activity())
    elif e.task_id(i): out["task"]=e.task_id(i)
    if r.get("unresolved"): out["unresolved"]=True
    if r.get("view")=="approval":
        out["next"]="需要用户在原生窗口处理"
    elif r.get("submit"):
        out["next"]="key Enter / back"
    elif r.get("queued"):
        out["next"]="choose / answer"
    elif r["view"] in ("menu","commands") and not r.get("options"):
        out["next"]="key / back"
    elif r.get("options"):
        out["next"]="choose / answer / back" if r["view"]=="question" else "choose / back"
    elif r["state"]=="ended":
        out["next"]="reopen"
    if detail:
        usage=surface.context(r)
        if usage: out["context"]=usage
        out["status"]=surface.status_lines(r)
        if not out["status"]: del out["status"]
    reason,note=surface.problem(r["text"],r["state"])
    if reason: out["issue"]=reason
    if r["kind"] in ("opencode","claude") and r["view"]=="terminal" and (retry:=surface.RETRY.match(note)):
        out.update(retry_attempt=int(retry[1]),next="客户端正在自动重试，继续 wait，勿重发")
    if r["state"]=="idle" and r["view"]=="terminal" and not r.get("unresolved"):
        with contextlib.suppress(*ERRORS):
            limit=650 if detail else 160
            if batch:
                reply=batch.current(limit)
            else:
                reply=native.report(i,None,r["text"],"idle",limit)
            out.update(phase=reply["phase"],final=reply["final"],source=reply["source"],
                       truncated=reply["truncated"],ambiguous=reply["ambiguous"])
            if reply.get("issue"): out["issue"]=reply["issue"]
            # A draft belongs to the editor, not to the completed turn.
            # Native replies can be delivered without touching the editor.
            if reply["phase"]=="error":
                note=reply["text"] or "原生客户端报告错误"
            elif reply["phase"]=="aborted":
                note=reply.get("note","本轮已中断")
                if i.get("retracted") and r["draft"] and i.get("interrupted_at")==i.get("screen_input"):
                    out.update(restored=True,next="检查已还原的草稿，不要重复发送")
            elif batch and not reply["text"]:
                note=reply.get("note","未取得这一轮的正文")
            elif reply["final"] or reply["phase"]=="observed" or (i["kind"]=="agy" and not r["draft"] and i.get("turn") and not reply["ambiguous"]):
                note=reply["text"]
                if reply["truncated"] and out.get("task"):
                    out["next"]=f"result {r['id']} --task {out['task']} -n 0"
                elif reply["truncated"]:
                    out["next"]=f"result {r['id']} -n 0"
                if detail and r["draft"]:
                    out["editor"]="\n".join(lines[-5:])[-400:]
    if r.get("options"):
        if detail:
            # Include explanations and keyboard hints without the transcript.
            start=next((n for n in range(len(lines)-1,-1,-1) if r.get("question") and (lines[n]==r["question"] or lines[n].endswith(": "+r["question"]))),None)
            if start is not None and not r.get("queued"):
                note="\n".join(lines[start:][:22])
            else:
                note=r.get("question","")
        else:
            note=r.get("question","")
    if r["view"]=="menu" and r.get("options") and (r["kind"]=="opencode" or r.get("horizontal")):
        note=r["question"]+"\n"+"\n".join(("› " if j==r["selected"] else "  ")+f"{j}. {s}" for j,s in enumerate(r["options"],1))
    if r.get("submit"):
        start=next((n for n in range(len(lines)-1,-1,-1) if lines[n]=="Questions" or lines[n].startswith("Ask  ")),None)
        note="\n".join(lines[start:]) if start is not None else ""
    if not note:
        note="\n".join(lines[-(13 if detail else 3):])
    if detail and r["view"]=="attention":
        out["next"]="read --screen / key"
    out["text"]=note[-(1500 if detail else 200):]
    if not detail:
        for k in ("state_source","options","multi","first","selected","scope"):
            out.pop(k,None)
        if not any(out.get(k) for k in ("restored","paused_tasks","retry_attempt")): out.pop("next",None)
    return out


def inspect(key,detail=True,name=None):
    r=capture(key)
    out=digest(r,detail)
    remember(r,name)
    return out


def many(keys, fn):
    def one(k):
        try: return fn(k)
        except ERRORS as exc: return dict(id=k,error=str(exc))
    if len(keys)<2: return [one(k) for k in keys]
    with concurrent.futures.ThreadPoolExecutor(min(len(keys),6)) as pool:
        return list(pool.map(one,keys))


def same_owner(old,new):
    a,b=old["_item"],new["_item"]
    return (e.destination(a)==e.destination(b) and a.get("human_input")==b.get("human_input")
            and new.get("pane")==old.get("pane") and b.get("screen_input",0)==a.get("screen_input",0)+1)


def settle(old, timeout=1.0):
    """Bounded redraw wait. A changed epoch alone is not a client response."""
    end=time.monotonic()+timeout
    previous=None
    while True:
        time.sleep(.055)
        r=capture(old["id"])
        if r["state"]=="ended" and e.destination(r["_item"])==e.destination(old["_item"]):
            return r,"ended"
        if r["state"]=="starting" and r["view"]=="starting" and time.monotonic()<end:
            continue
        if not same_owner(old,r):
            a,b=old["_item"],r["_item"]
            if (old.get("pane")==r.get("pane") and a["target"]==b["target"]
                    and e.destination(a)!=e.destination(b) and a.get("human_input")==b.get("human_input")
                    and b.get("screen_input",0)==a.get("screen_input",0)+1):
                return r,"switched"
            return r,"interrupted"
        if (old["view"]=="question" and r["view"]=="attention" and time.monotonic()<end):
            # The form can disappear before its native waiting flag clears.
            continue
        if (old["view"]=="menu" and r["view"]=="terminal" and r["state"]=="starting"
                and r["state_source"]=="submission" and time.monotonic()<end):
            # A local slash menu may close before its Enter barrier expires.
            # Don't advertise a reusable editor until the client is ready.
            continue
        if r["_paint"]!=old["_paint"]:
            if previous==r["_paint"] or time.monotonic()>=end: return r,"redrawn"
        elif time.monotonic()>=end:
            return r,"unchanged"
        previous=r["_paint"]


def begin(key,expected=None,*,seen=False):
    r=frame(key)
    if expected and expected!=r["rev"]:
        raise Problem("目标、状态或画面已变，请重新 inspect。未输入")
    r["_strict"]=bool(expected)
    if not expected:
        saved=load_memory(key).get("observed")
        # A slash command briefly sets the submission barrier even when
        # it only opened a local menu. Still compare all cells and epochs.
        seen_now=receipt(r)
        if saved and saved.get("state")=="starting" and r["state"]=="idle" and r["view"]=="menu":
            saved=dict(saved,state=r["state"],rev=r["rev"])
        if (seen or r.get("queue_menu")) and saved and saved.get("panel") and saved["panel"]==seen_now["panel"]:
            saved=dict(saved,paint=seen_now["paint"],rev=seen_now["rev"])
        if saved and saved!=seen_now:
            raise Problem("上次观察后窗口、人工输入或画面已变化，请重新 inspect。未输入")
        if not saved and seen:
            raise Problem("请先用 hd inspect "+key+" 核对问题和焦点")
    return r


def response(r, **meta):
    remember(r)
    return dict(digest(r),**meta)


def resumes_queue(r,action):
    """Only the exact, unedited pending prompt or a native queue selection."""
    if action.get("keys") not in (["Enter"],["C-m"],["Return"]): return False
    if r.get("queue_menu"): return dict(menu=True)
    if not r.get("_field") or r["state"]!="idle": return False
    batch=schedule(r)
    if not batch or not batch.restored or batch.restored[-1]!=batch.latest: return False
    # A fresh retry gets a new task. Inputs that never ran keep theirs.
    retry=any(key not in batch.holds for key in batch.restored)
    return dict(tasks=batch.restored,fp=batch.restored_fp,retry=retry)


def form_input(r,**action):
    previous=receipt(r)
    def same_form(item,info,raw):
        fresh=dict(info,_item=item,_paint="",**controls._render(raw))
        fresh.update(surface.panel(fresh))
        return dict(previous,paint="",rev=info["rev"])==receipt(fresh)
    guard=same_form if previous["panel"] and not r.get("_strict") else None
    return controls.act(r["id"],r["rev"],same_form=guard,resuming=resumes_queue(r,action),**action)


def act(r, **action):
    form_input(r,**action)
    return settle(r)


def operate(key,expected=None,**action):
    r=begin(key,expected)
    if not expected and r["state"]=="attention" and not load_memory(key).get("observed"):
        raise Problem("交互界面请先 inspect 核对题意和焦点")
    if r["view"]=="approval":
        raise Problem("请由用户处理授权")
    if not expected and r["draft"] and r["view"]=="terminal" and not load_memory(key).get("observed"):
        raise Problem("可能有草稿，请先 inspect 核对")
    result=controls.act(key,r["rev"],resuming=resumes_queue(r,action),**action)
    return feedback(r,result)


def feedback(old,result):
    try:
        r,change=settle(old)
        if (old["view"]=="question" and change=="redrawn" and r["view"]=="attention"
                and r.get("request")=="form" and r["scope"]==old["scope"] and r["cursor"]["visible"]):
            # Codex removes an answered panel before publishing its input.
            # A different request/input or any visible panel always wins.
            remember(r,answered=dict(scope=r["scope"],epoch=r["_item"].get("screen_input"),at=time.time()))
            out=digest(r,False)
            out.update(next="wait --any",text="已离开问题，等待客户端更新",feedback=change,**result)
            return out
        if old["view"]=="question" and r["view"]=="terminal" and r["state"]=="busy":
            remember(r)
            return dict(digest(r,False),feedback=change,**result)
        return response(r,feedback=change,**{k:v for k,v in result.items() if k!="id"})
    except ERRORS as exc:
        return dict(result,feedback="unknown",note=f"已投递，回读失败。{exc}。请检查现场，勿重复发送")


def check_step(old,new,change):
    if change!="redrawn" or old["scope"]!=new["scope"] or new["view"]=="approval":
        stop(new,"画面没有确认预期变化，或原任务已改变")


def stop(r,reason,**details):
    exc=Problem(reason+"。已停下，请核对当前界面")
    exc.details=response(r,**details)
    raise exc


def choice(r, value):
    options=r.get("options",[])
    first=r.get("first",1)
    # A numeric label (e.g. "200") need not be a row number. If both
    # interpretations are possible, never submit a different row by guess.
    label=value.removeprefix("=")
    found=[j for j,s in enumerate(options,first) if label.casefold() in (s.casefold(),surface.option_label(s).casefold())]
    index=value.removeprefix("#")
    if index.isdecimal() and len(index)<=5:
        n=int(index)
        if first<=n<first+len(options):
            if value.startswith("#") or not found or found==[n]: return n
            stop(r,"数字与选项文字冲突，请用 #编号 或 =选项文字")
    if len(found)==1: return found[0]
    stop(r,"没有唯一匹配的选项 "+value)


def move(r,n):
    if r.get("selected") is None: stop(r,"无法确认当前高亮")
    for _ in range(32):
        if n==r["selected"]: return r
        delta=1 if n>r["selected"] else -1
        up,down=("Left","Right") if r.get("horizontal") else ("Up","Down")
        after,change=act(r,keys=[down if delta==1 else up])
        check_step(r,after,change)
        if (after.get("question")!=r.get("question") or after.get("options")!=r.get("options")
                or after.get("selected")!=r["selected"]+delta):
            stop(after,"选项、题目或高亮位置与预期不符")
        r=after
    stop(r,"超过当前菜单的导航范围")


def expand(r):
    if not r.get("queued"): return r
    after,change=act(r,keys=["S-Left"])
    check_step(r,after,change)
    if (after.get("queued") or after["view"]!="question" or not r.get("question")
            or r["question"] not in after.get("question","")):
        stop(after,"已展开，请核对问题")
    return after


def write_in(r,text):
    text=e.clean(text)
    if text!=text.strip() or not text.isprintable() or r.get("multi"):
        stop(r,"请用单行短文本，自由多选请按界面操作")
    if r["kind"] in ("opencode","agy") and not r["cursor"]["visible"]:
        after,change=act(r,keys=["Enter"])
        check_step(r,after,change)
        if (after.get("question")!=r.get("question") or after.get("options")!=r["options"]
                or after.get("selected")!=r["selected"]):
            stop(after,"未确认自由输入框")
        r=after
    def value(row,*,empty=False):
        lines=row["text"].split("\n")
        y=row["cursor"]["y"]
        if not 0<=y<len(lines): return None
        line=lines[y]
        if row["kind"]=="agy": return line.strip()
        m=surface.OPTION.match(line)
        if empty and r["kind"]=="opencode" and m and row["cursor"]["x"]!=m.start(3):
            return None
        return m[3] if m and int(m[2])==r["selected"] else None
    if not r["cursor"]["visible"] or value(r,empty=True)!=("" if r["kind"]=="agy" else r["options"][r["selected"]-r["first"]]):
        stop(r,"未确认空白输入焦点")
    after,change=act(r,text=text)
    check_step(r,after,change)
    if (after.get("question")!=r.get("question") or after["view"]!="question"
            or not after["cursor"]["visible"] or value(after)!=text):
        stop(after,"未核对到完整回答，未提交",pasted=True,submitted=False)
    return feedback(after,form_input(after,keys=["Enter"]))


def step(r,key):
    after,change=act(r,keys=[key])
    check_step(r,after,change)
    return after


def mark_choices(r,numbers,mark):
    checked=set(r["checked"])
    if checked-set(numbers):
        stop(r,"已有其他勾选，未清除")
    for n in numbers:
        if n in checked: continue
        r=move(r,n)
        toggle="Enter" if r["kind"]=="opencode" else "Space"
        if n==r.get("custom") or not re.search(toggle+" (?:to )?toggle",r["text"],re.I):
            stop(r,"无法核对多选快捷键")
        after=step(r,toggle)
        checked.add(n)
        if (after.get("question")!=r.get("question") or after.get("options")!=r["options"]
                or set(after.get("checked",[]))!=checked or after.get("selected")!=n):
            stop(after,"多选结果与预期不符")
        r=after
    if mark: return r
    if r["kind"]=="claude":
        r=step(move(r,r["first"]+len(r["options"])-1),"Down")
        if not r.get("submit") or set(r.get("checked",[]))!=checked: stop(r,"未确认提交按钮")
    elif r["kind"]=="opencode":
        labels=[r["options"][n-r["first"]] for n in numbers]
        r=step(r,"Tab")
        if not r.get("submit") or not all(label in r["text"] for label in labels):
            stop(r,"已到下一页，请核对")
    elif "enter submit" not in r["text"].lower():
        stop(r,"未确认提交键")
    return r


def choose(key,values,expected=None,*,mark=False,write=False):
    r=expand(begin(key,expected,seen=True))
    if write and r["view"]=="terminal" and r["state"]=="idle":
        return send(key,values[0],r["rev"],initial=r["_item"])
    if r["view"] not in ("menu","question") or not r.get("options"):
        stop(r,"未识别到可操作的选项")
    if write:
        if r["view"]!="question": stop(r,"当前不是普通提问")
        if not r.get("custom"): stop(r,"没有确认自由回答入口")
        return write_in(move(r,r["custom"]),values[0])
    if len(values)!=1 and not r.get("multi"):
        stop(r,"本题未确认允许多选")
    numbers=[choice(r,v) for v in values]
    if len(set(numbers))!=len(numbers): stop(r,"选项重复")
    r=mark_choices(r,numbers,mark) if r.get("multi") else move(r,numbers[0])
    if mark: return response(r,feedback="selected")
    if r.get("custom") and r.get("selected")==r["custom"] and not r.get("multi"):
        stop(r,"这是自由回答入口，请用 answer")
    confirm="Enter"
    if r["kind"]=="claude" and "s to use this session only" in r["text"]:
        confirm="s"
    return feedback(r,form_input(r,keys=[confirm]))


def completion(r,batch,ids,task=None):
    # A historical reply has no actionable controls. Never attach the
    # current form, its focus or the pane's draft to an older result.
    out={k:r[k] for k in ("id","kind","state","state_source","rev") if k in r}
    out.update(batch.report(task or ids[0],650,explicit=bool(task)))
    if ids==batch.active and r["state"]=="idle": out["draft"]=r.get("draft")
    phase=out["phase"]
    out["event"]="idle" if phase=="observed" and r["state"]=="idle" else phase
    if phase=="unknown": out["event"]="unconfirmed"
    if out["truncated"]: out["next"]=f"result {r['id']} --task {task or ids[0]} -n 0"
    return out


def event(r,stall,name,*,immediate=False,task=None):
    """Deduplicate the live view and completed work independently per reader."""
    i=r["_item"]
    key=r["id"]
    now=time.time()
    state=r["state"]
    active=state in ("busy","unknown","starting")
    turn=[e.destination(i),i.get("turn"),r.get("_turn")]
    batch=schedule(r)
    if batch and batch.native_turn and r.get("_turn") and batch.native_turn!=r["_turn"]:
        # The next native turn started between the grid and history reads.
        # Re-sample instead of sending a spurious idle or a stale question.
        return None
    report=None
    if task and not (batch and task in batch.group):
        try:
            past=tasks.Batch(i,state,task=task,unresolved=r.get("unresolved"))
        except Problem:
            return dict(id=key,event="replaced",cause="task",task=task,current_task=e.task_id(i))
        with e.locked(key):
            current=e.load(key)
            if e.destination(current)!=e.destination(i): return dict(id=key,event="replaced")
            if current.get("turn")!=i.get("turn"): return None
            past.remember(current)
        for ids in past.finished:
            if task in ids: return completion(r,past,ids,task)
        return dict(id=key,event="unconfirmed",**past.report(task,0))
    if state=="idle" and i.get("turn") and r["view"]=="terminal" and not r.get("unresolved"):
        # Read outside the input lock. Idle may precede the final history row.
        if batch:
            if task:
                if task not in batch.holds and not any(task in ids for ids in batch.finished):
                    report=dict(id=key,kind=i["kind"],state=state,**batch.report(task,650))
            elif not batch.holds and batch.active not in batch.finished:
                report=digest(r)
        elif task or load_memory(key,name).get("events",{}).get("finished")!=turn:
            report=digest(r)
    completed=[]
    with e.locked(key):
        current=e.load(key)
        if (controls._scope(current)!=controls._scope(i) or current.get("screen_input")!=i.get("screen_input")
                or current.get("entered")!=i.get("entered")):
            return None
        if (batch and tasks.queued(i) and (r["view"]!="terminal" or state in ("idle","error"))
                and not r.get("unresolved") and tasks.Batch(current,state).anchor()!=batch.anchor()):
            return None  # native promotion between the form and delivery
        memory_data=load_memory(key,name)
        past=memory_data.get("events",{})
        if past.get("turn") and past["turn"][0]!=turn[0]: past={}
        rec=dict(past)
        rec["human"]=i.get("human_input")
        if r["_paint"]!=past.get("paint") or past.get("turn")!=turn:
            rec.update(paint=r["_paint"],since=now,turn=turn)
        settling=False
        if batch and (report or "unconfirmed" in batch.holds.values()) and not immediate and not r.get("draft"):
            # Idle may briefly precede the next turn or the last answer's
            # publication. Deliver completed work without waking a waiter
            # for a still pending input on the first sample of that edge.
            if past.get("turn")!=turn: rec.pop("gap",None)
            settling=now-rec.setdefault("gap",now)<.65
            if settling: report=None
        else: rec.pop("gap",None)
        human=bool(rec["human"] and rec["human"]!=past.get("human"))
        # A reader starts at the first batch it observed. Starting the
        # next one must not silently consume older unclaimed completions.
        retained={e.task_id(i,t) for t in i.get("recent_turns",[]) if t[0]}
        if batch: retained.update(batch.group)
        seen=set(past.get("completed",[])).intersection(retained)
        start=rec.setdefault("start",next(iter(batch.group.values()))[1] if batch else int(now*1000))
        gaps=set(past.get("gaps",[])).intersection(retained)
        if not task and not human and not r.get("unresolved"):
            skip=seen.union(batch.group if batch else ())
            for old in tasks.unread(i,state,start,skip):
                old.remember(current)
                for ids in old.finished:
                    if not seen.issuperset(ids):
                        completed.append(completion(r,old,ids))
                        seen.update(ids)
                for tid in old.group:
                    if tid not in seen and tid not in gaps:
                        row=old.report(tid,0)
                        row.update(event="unconfirmed",ambiguous=True,text="",source="none")
                        completed.append(dict(id=key,**row))
                        gaps.update(row.get("tasks",[tid]))
        if batch and not human:
            batch.remember(current)
            for ids in batch.finished:
                if task in ids or (not task and not seen.issuperset(ids)):
                    completed.append(completion(r,batch,ids,task))
                    seen.update(ids)
            holds={tid:phase for tid,phase in past.get("holds",{}).items() if batch.holds.get(tid)==phase}
            for key_id,phase in batch.holds.items():
                if phase=="unconfirmed" and settling: continue
                if task==key_id or (not task and key_id not in holds):
                    completed.append(completion(r,batch,(key_id,),key_id))
                    holds[key_id]=phase
            if holds: rec["holds"]=holds
            else: rec.pop("holds",None)
        rec["completed"]=sorted(seen)
        rec["gaps"]=sorted(gaps-seen)
        cause=None
        tag=None
        if task and completed:
            pass
        elif state=="ended":
            cause="ended"
        elif r["view"] in ("question","approval","menu","attention"):
            cause=r["view"]
            # Two successive forms can have identical wording within
            # one turn. A submitted answer consumes the first control.
            tag=[r["scope"],i.get("screen_input"),r.get("question"),r.get("options"),
                 r["_paint"] if cause=="approval" else None]
        elif state=="error" and not (batch and batch.active in batch.finished
                                     and batch.by_task[batch.active[0]][1].phase=="error"):
            cause="error"
        elif report and (task or past.get("finished")!=turn):
            if report.get("final"): cause="final"
            elif report.get("phase") in ("aborted","error"): cause=report["phase"]
            elif task or past.get("idle")!=turn: cause="idle"
        elif active and surface.problem(r["text"],state)[0]:
            cause="issue"
        elif active and stall and now-rec.get("since",now)>=stall:
            cause="stalled"
            tag=rec["since"]
        if cause=="attention":
            answered=memory_data.get("answered",{})
            if (answered.get("scope")==r["scope"] and answered.get("epoch")==i.get("screen_input")
                    and r.get("request")=="form" and r["cursor"]["visible"] and now-answered["at"]<8):
                cause=None
            if not rec.get("attention_since"): rec["attention_since"]=now
            if not immediate and now-rec["attention_since"]<.7: cause=None
        else:
            rec.pop("attention_since",None)
        if r["view"]=="terminal" and rec.pop("control",False):
            rec.pop("delivered",None)
        token=e.revision(json.dumps([turn,cause,tag]))
        if not task and past.get("delivered")==token: cause=None
        if human:
            cause="human"
        elif cause:
            rec["delivered"]=token
            rec["control"]=cause in ("question","approval","menu","attention")
            if cause=="idle": rec["idle"]=turn
            if (cause in ("final","aborted") or (cause=="error" and state=="idle")
                    or (cause=="idle" and report.get("phase")=="observed")):
                rec["finished"]=turn
        if cause or rec!=past or completed:
            save_memory(key,name,events=rec,**({"observed":receipt(r)} if cause or completed else {}))
    if cause=="human":
        notice={k:r[k] for k in ("id","kind","state","state_source","scope","rev","view","draft") if k in r}
        if batch: notice.update(batch.activity())
        elif e.task_id(i): notice["task"]=e.task_id(i)
        return dict(notice,event=cause,final=False,next="inspect "+key,text="检测到人工输入，请核对当前窗口")
    if cause:
        live=dict(report or digest(r),event=cause)
        if task and batch and task not in batch.active and not report:
            live["waiting_for"]=task
        if not completed: return live
        completed.append(live)
    return completed[0] if len(completed)==1 and not tasks.queued(i) else completed or None

def wait(keys,timeout,stall,name=None,task=None):
    deadline=time.monotonic()+timeout
    targets={}
    for k in keys:
        try: targets[k]=e.destination(e.load(k))
        except e.MissingSession: targets[k]=None
    if not keys: targets={i["id"]:e.destination(i) for i in e.items()}
    if not targets: raise Problem("当前目录没有会话")
    def poll(k):
        if targets[k] is None: return dict(id=k,event="removed")
        try:
            try: r=capture(k)
            except controls.SnapshotChanged:
                # Publication of a new turn can race one observation. Never
                # let a retried read silently follow /new into another chat.
                if e.destination(e.load(k))!=targets[k]: return dict(id=k,event="replaced")
                r=capture(k)
            if e.destination(r["_item"])!=targets[k]:
                return dict(id=k,event="replaced")
            return event(r,stall,name,immediate=timeout==0,task=task)
        except e.MissingSession:
            return dict(id=k,event="removed")
    while True:
        if not keys:
            for i in e.items(): targets.setdefault(i["id"],e.destination(i))
        rows=[row for result in many(list(targets),poll) if result
              for row in (result if isinstance(result,list) else [result])]
        for row in rows:
            if "error" in row: row["event"]="unavailable"
        if rows: return rows
        left=deadline-time.monotonic()
        if left<=0: return [dict(event="timeout")]
        time.sleep(min(left,.4))


def back(key,expected=None):
    r=begin(key,expected)
    if r["view"] in ("approval","terminal"):
        stop(r,"未确认可退出的普通界面")
    # Escape dismisses suggestions but leaves the slash in the editor.
    # Only erase an exact preview that this reader typed into an empty
    # composer. A fresh inspect alone never transfers draft ownership.
    owned=(r["view"]=="commands" and load_memory(key).get("preview")==receipt(r))
    result=feedback(r,form_input(r,keys=["C-u" if owned else "Escape"]))
    if (result.get("view")=="terminal" and result.get("draft") is False
            and result.get("state") in ("idle","unknown")):
        result["returned"]="editor"
    elif result.get("view")=="commands" and not result.get("highlight"):
        result.update(returned="draft",next="输入框仍有文字，请核对草稿")
    elif result.get("view") in ("menu","question","commands") and result.get("feedback")=="redrawn":
        result["returned"]="parent"
    else:
        result["returned"]="unconfirmed"
    return result


def interrupt(key,expected=None,task=None):
    if expected and not expected.startswith("screen-"):
        expected=controls.from_read(key,expected)
    r=frame(key)
    if expected and r["rev"]!=expected: raise Problem("状态已变，请重新 inspect")
    if r["state"]!="busy" or r["state_source"]!="native" or r["view"]!="terminal" or r["draft"] is not False:
        stop(r,"未确认正在生成，或输入框有草稿")
    saved=load_memory(key).get("observed",{})
    if not expected and saved and (saved["target"]!=e.destination(r["_item"]) or saved["human"]!=r["_item"].get("human_input")):
        raise Problem("目标或人工输入已变化，请先 inspect")
    batch=schedule(r)
    if batch: batch.require_active(task,() if expected else saved.get("active",()))
    elif task is not None: raise Problem("未确认指定任务正在执行，未中断")
    # Output can keep streaming. Check the native turn, focus and input
    # epochs under the write lock instead of racing the spinner.
    result=controls.act(key,r["rev"],keys=["Escape"],interrupt=dict(r,_strict=bool(expected)))
    if r["kind"]!="opencode": return feedback(r,result)
    after,change=settle(r,.45)
    if (change=="redrawn" and r["scope"]==after["scope"] and after["state"]=="busy"
            and "esc again to interrupt" in after["text"].splitlines()[-1]):
        result=controls.act(key,after["rev"],keys=["Escape"],interrupt=dict(after,second=True))
        result.update(before=r["rev"],presses=2)
        return feedback(after,result)
    return response(after,feedback=change,sent=True,presses=1)


def send(key,text,expected=None,*,initial,intent="send",legacy=False,meta=None,task=None):
    delivery=dict(meta or {},submitted=False)
    try:
        saved=load_memory(key).get("observed",{})
        target=e.destination(initial)
        if not expected and saved and (saved["target"]!=target or saved["human"]!=initial.get("human_input")):
            raise Problem("目标或人工输入已变化，请先 inspect")
        before=e.send(key,text,expected=expected,queue=legacy,target=target,intent=intent,
                      human=initial.get("human_input",0),delivery=delivery,task=task,
                      seen=() if expected else saved.get("active",()))
    except ERRORS as exc:
        exc.details=dict(delivery,**getattr(exc,"details",{}))
        messages.discard(exc.details)
        raise
    if intent=="draft":
        try:
            r=capture(key)
            if e.destination(r["_item"])==target:
                return response(r,before=before,**delivery)
        except ERRORS: pass
    return dict(id=key,before=before,**delivery)


def retry(key,expected=None):
    r=begin(key,expected,seen=True)
    i=r["_item"]
    if r["view"]!="terminal" or r["state"] not in ("error","idle") or r["draft"] is not False:
        stop(r,"未确认可重试的错误或空输入框")
    history=native.replies(i)
    batch=schedule(r)
    if not batch or batch.active!=(e.task_id(i),) or batch.pending:
        stop(r,"没有唯一可重试的当前任务，请核对已合并或仍在排队的输入")
    if not (i.get("turn") and i["turn"][0] and history.fresh(i) and history.user_text
            and history.prompt==i["turn"][0] and (r["state"]=="error" or history.phase=="error")):
        stop(r,"缺少同一轮的失败和原始任务记录，未重发")
    return send(key,history.user_text,r["rev"],initial=i)


def reopen(key):
    i=e.load(key)
    pane=e.panes().get(i["target"])
    if pane and not pane["dead"]: raise Problem("会话仍在运行")
    ident,reason=native.recovery(i,e.capture(i,e.EXIT_HISTORY,join=True) if pane else "")
    if not ident or (i.get("native") and ident!=i["native"]):
        raise Problem("未能核对原生历史，请用 history 查看。"+reason)
    fresh=e.create(i["kind"],key,i["cwd"],i["title"],ident,i["model"],replace_target=i["target"])
    with e.locked(key):
        if e.load(key)["target"]==fresh["target"]: save_memory(key,observed={})
    return fresh


# Invoke only a known command currently highlighted by the client.
MENUS={
    "codex":dict(model="model",effort="model",mode="plan",new="new",resume="resume",context="status",status="status"),
    "claude":dict(model="model",effort="effort",mode="plan",new="clear",resume="resume",context="context",status="status"),
    "opencode":dict(model="models",effort="effort",mode="agents",new="new",resume="sessions",status="status"),
    "agy":dict(model="model",effort="effort",mode="plan",new="clear",resume="resume",context="context"),
}


def menu(key,topic,expected=None,*,apply=False):
    r=frame(key)
    saved=load_memory(key).get("observed",{})
    if expected and expected!=r["rev"]: raise Problem("画面已变，未输入")
    if not expected and saved and (saved["target"]!=e.destination(r["_item"]) or saved["human"]!=r["_item"].get("human_input")):
        raise Problem("目标或人工输入已变化，请先 inspect")
    if topic=="queue":
        if (r["kind"]!="opencode" or r["view"]!="terminal" or r["state"] not in ("idle","busy")
                or r["draft"] is not False or not native.opencode_inbox(r["_item"])):
            stop(r,"未确认 OpenCode 原生队列或空输入框")
        return feedback(r,controls.act(key,r["rev"],keys=["C-x","q"],chord=True))
    if r["view"]!="terminal" or r["state"] not in ("idle","unknown") or r["draft"] is not False:
        stop(r,"未确认空闲输入框")
    kind=r["kind"]
    if topic=="sessions": topic="resume"
    if topic=="commands" and kind=="opencode":
        return feedback(r,controls.act(key,r["rev"],keys=["C-p"]))
    if kind=="opencode" and topic=="context":
        return response(r,context=surface.context(r) or "unknown",feedback="read",text="")
    if kind=="agy" and topic=="status":
        # /statusline toggles a preference. Inspect the existing footer only.
        lines=surface.visible(r["text"].splitlines())
        footer=lines[-1] if lines else ""
        match=re.fullmatch(r"\? for shortcuts\s+(.+)",footer)
        if not match: stop(r,"未看到原生状态栏，未更改设置")
        return response(r,status=[match[1]],feedback="read",text="")
    slug="" if topic=="commands" else MENUS[kind].get(topic)
    if slug is None: stop(r,"该客户端没有对应的已核实菜单，请用 commands")
    typed,change=act(r,text="/"+slug,literal=True)
    check_step(r,typed,change)
    if typed.get("command")!="/"+slug: stop(typed,"未确认斜杠命令，未按回车")
    remember(typed,preview=receipt(typed))
    if not slug or (not apply and (topic=="new" or slug=="plan")):
        return dict(digest(typed),feedback="preview",next="确认后 key Enter / back" if slug else "key / back")
    if typed.get("highlight")!="/"+slug:
        stop(typed,"高亮的命令不符，未按回车")
    result=feedback(typed,controls.act(key,typed["rev"],keys=["Enter"]))
    if (kind=="codex" and topic=="effort" and result.get("view")=="menu"
            and result.get("selected") and "(current)" in result["options"][result["selected"]-result["first"]]):
        return choose(key,[str(result["selected"])],result["rev"])
    return result
