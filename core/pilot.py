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
import native
import surface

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
    info["draft"]=e.has_draft(item["kind"],raw,cursor["x"],cursor["y"],cursor["visible"]) if info["bracketed"] else None
    info.update(surface.panel(info))
    if info["view"]!="terminal": info["draft"]=None
    return info


def capture(key):
    try:
        return frame(key)
    except Problem:
        item=e.load(key)
        p=e.panes().get(item["target"])
        if p and not p["dead"] and e.capture(item).strip():
            raise
        state="ended" if not p or p["dead"] else "starting"
        text=e.capture(item,8,join=True) if p and p["dead"] else ""
        return dict(id=key,kind=item["kind"],state=state,state_source="process",view=state,
                    _item=item,_paint=e.revision(text),scope=controls._scope(item),text=text,
                    rev=e.screen_revision(item,text),cursor={},draft=None)


def receipt(r):
    i=r["_item"]
    return dict(rev=r["rev"],scope=r["scope"],target=e.destination(i),paint=r["_paint"],state=r["state"],
                human=i.get("human_input"),epoch=i.get("screen_input"))


def remember(r,name=None):
    with e.locked(r["id"]):
        i=e.load(r["id"])
        if e.destination(i)==e.destination(r["_item"]) and i.get("screen_input")==r["_item"].get("screen_input"):
            save_memory(r["id"],name,observed=receipt(r))


def digest(r, detail=True, name=None):
    out={k:v for k,v in r.items() if not k.startswith("_") and k not in (
        "styles","text","cursor","pane","bracketed","mouse","sgr_mouse","appkeys","alternate","unresolved","cols","rows")}
    i=r["_item"]
    lines=surface.visible(r["text"].splitlines())
    if r.get("unresolved"): out["unresolved"]=True
    if r.get("view")=="approval":
        out["next"]="需要用户在原生窗口处理"
    elif r.get("submit"):
        out["next"]="key Enter / back"
    elif r.get("queued"):
        out["next"]="choose / answer"
    elif r.get("options"):
        out["next"]="choose / answer / back" if r["view"]=="question" else "choose / back"
    elif r["state"]=="ended":
        out["next"]="reopen"
    if detail:
        out["status"]=surface.status_lines(r)
        if not out["status"]: del out["status"]
    reason,note=surface.problem(r["text"],r["state"])
    if reason: out["issue"]=reason
    if r["state"]=="idle" and r["view"]=="terminal" and not r["draft"] and not r.get("unresolved"):
        with contextlib.suppress(*ERRORS):
            reply=native.report(i,None,r["text"],"idle",650 if detail else 160)
            out.update(phase=reply["phase"],final=reply["final"],source=reply["source"])
            if reply["final"] or (i["kind"]=="agy" and i.get("turn") and not reply["ambiguous"]):
                note=reply["text"]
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
    if r.get("submit"): note=""
    if not note:
        note="\n".join(lines[-(13 if detail else 3):])
    if detail and r["view"]=="attention":
        out["next"]="read --screen / key"
    out["text"]=note[-(1500 if detail else 200):]
    if not detail:
        for k in ("state_source","options","multi","first","selected","scope","next"):
            out.pop(k,None)
    return out


def inspect(key,detail=True,name=None):
    r=capture(key)
    out=digest(r,detail,name)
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
        if not same_owner(old,r): return r,"interrupted"
        if r["_paint"]!=old["_paint"]:
            if previous==r["_paint"] or time.monotonic()>=end: return r,"redrawn"
        elif time.monotonic()>=end:
            return r,"unchanged"
        previous=r["_paint"]


def begin(key,expected=None,*,seen=False):
    r=frame(key)
    if expected and expected!=r["rev"]:
        raise Problem("目标、状态或画面已变，请重新 inspect。未输入")
    if not expected:
        saved=load_memory(key).get("observed")
        # A slash command briefly sets the submission barrier even when
        # it only opened a local menu. Still compare all cells and epochs.
        seen_now=receipt(r)
        if saved and saved.get("state")=="starting" and r["state"]=="idle" and r["view"]=="menu":
            saved=dict(saved,state=r["state"],rev=r["rev"])
        if saved and saved!=seen_now:
            raise Problem("上次观察后窗口、人工输入或画面已变化，请重新 inspect。未输入")
        if not saved and seen:
            raise Problem("请先用 hd inspect "+key+" 核对问题和焦点")
    return r


def response(r, **meta):
    remember(r)
    return dict(digest(r),**meta)


def act(r, **action):
    controls.act(r["id"],r["rev"],**action)
    return settle(r)


def operate(key,expected=None,**action):
    r=begin(key,expected)
    if not expected and r["state"]=="attention" and not load_memory(key).get("observed"):
        raise Problem("交互界面请先 inspect 核对题意和焦点")
    if r["view"]=="approval":
        raise Problem("请由用户处理授权")
    if not expected and r["draft"] and r["view"]=="terminal" and not load_memory(key).get("observed"):
        raise Problem("可能有草稿，请先 inspect 核对")
    result=controls.act(key,r["rev"],**action)
    return feedback(r,result)


def feedback(old,result):
    try:
        r,change=settle(old)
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
    if value.isdecimal():
        n=int(value)
        if first<=n<first+len(options): return n
    else:
        found=[j for j,s in enumerate(options,first) if value.casefold() in (s.casefold(),surface.option_label(s).casefold())]
        if len(found)==1: return found[0]
    stop(r,"没有唯一匹配的选项 "+value)


def move(r,n):
    if r.get("selected") is None: stop(r,"无法确认当前高亮")
    for _ in range(32):
        if n==r["selected"]: return r
        delta=1 if n>r["selected"] else -1
        after,change=act(r,keys=["Down" if delta==1 else "Up"])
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
    def value(row):
        line=row["text"].splitlines()[row["cursor"]["y"]]
        if row["kind"]=="agy": return line.strip()
        m=surface.OPTION.match(line)
        return m[3] if m and int(m[2])==r["selected"] else None
    if not r["cursor"]["visible"] or value(r)!=("" if r["kind"]=="agy" else r["options"][r["selected"]-r["first"]]):
        stop(r,"未确认空白输入焦点")
    after,change=act(r,text=text)
    check_step(r,after,change)
    if (after.get("question")!=r.get("question") or after["view"]!="question"
            or not after["cursor"]["visible"] or value(after)!=text):
        stop(after,"未核对到完整回答，未提交",pasted=True,submitted=False)
    return feedback(after,controls.act(r["id"],after["rev"],keys=["Enter"]))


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
        if surface.WRITE_IN.match(r["options"][n-r["first"]]) or not re.search(toggle+" (?:to )?toggle",r["text"],re.I):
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
        return dict(id=key,before=e.send(key,values[0],expected=r["rev"],target=e.destination(r["_item"])))
    if r["view"] not in ("menu","question") or not r.get("options"):
        stop(r,"未识别到可操作的选项")
    if write:
        if r["view"]!="question": stop(r,"当前不是普通提问")
        matched=[i for i,s in enumerate(r["options"],r["first"]) if surface.WRITE_IN.match(s)]
        if len(matched)!=1: stop(r,"没有唯一的自由回答入口")
        return write_in(move(r,matched[0]),values[0])
    if len(values)!=1 and not r.get("multi"):
        stop(r,"本题未确认允许多选")
    numbers=[choice(r,v) for v in values]
    if len(set(numbers))!=len(numbers): stop(r,"选项重复")
    r=mark_choices(r,numbers,mark) if r.get("multi") else move(r,numbers[0])
    if mark: return response(r,feedback="selected")
    if r.get("options") and not r.get("multi") and surface.WRITE_IN.match(r["options"][r["selected"]-r["first"]]):
        stop(r,"这是自由回答入口，请用 answer")
    confirm="Enter"
    if r["kind"]=="claude" and "s to use this session only" in r["text"]:
        confirm="s"
    return feedback(r,controls.act(key,r["rev"],keys=[confirm]))


def event(r, stall, name):
    """Deliver each state transition once per reader. Navigation isn't a new question."""
    i=r["_item"]
    key=r["id"]
    now=time.time()
    active=r["state"] in ("busy","unknown","starting")
    turn=[e.destination(i),i.get("turn"),r.get("_turn")]
    state=r["state"]
    with e.locked(key):
        current=e.load(key)
        if (e.destination(current)!=e.destination(i) or current.get("screen_input")!=i.get("screen_input")
                or current.get("turn")!=i.get("turn")):
            return None
        past=load_memory(key,name).get("events",{})
        rec=dict(past)
        rec["human"]=i.get("human_input")
        if r["_paint"]!=past.get("paint") or past.get("turn")!=turn:
            rec.update(paint=r["_paint"],since=now,turn=turn)
        cause=None
        tag=None
        if state=="ended":
            cause="ended"
        elif r["view"] in ("question","approval","menu","attention"):
            cause=r["view"]
            tag=[r["scope"],r.get("question"),r.get("options")]
        elif state=="error":
            cause="error"
        elif state=="idle" and i.get("turn") and not r.get("unresolved"):
            cause="idle"
        elif active and stall and now-rec.get("since",now)>=stall:
            cause="stalled"
            tag=rec["since"]
        token=[turn,cause,tag]
        if cause is None or past.get("delivered")==token:
            cause=None
        if rec["human"] and rec["human"]!=past.get("human"):
            cause="human"
        elif cause:
            rec["delivered"]=token
        if cause or rec!=past:
            save_memory(key,name,events=rec,**({"observed":receipt(r)} if cause else {}))
    if cause:
        report=digest(r)
        if cause=="idle" and report.get("final"): cause="final"
        return dict(report,event=cause)


def wait(keys,timeout,stall,name=None):
    deadline=time.monotonic()+timeout
    targets={k:e.load(k)["target"] for k in keys}
    if not keys: targets={i["id"]:i["target"] for i in e.items()}
    if not targets: raise Problem("当前目录没有会话")
    def poll(k):
        try:
            r=capture(k)
            if r["_item"]["target"]!=targets[k]:
                return dict(id=k,event="replaced")
            return event(r,stall,name)
        except e.MissingSession:
            return dict(id=k,event="removed")
    while True:
        if not keys:
            for i in e.items(): targets.setdefault(i["id"],i["target"])
        rows=[row for row in many(list(targets),poll) if row]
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
    return feedback(r,controls.act(key,r["rev"],keys=["Escape"]))


def interrupt(key,expected=None):
    r=frame(key)
    if expected and r["rev"]!=expected: raise Problem("状态已变，请重新 inspect")
    if r["state"]!="busy" or r["view"]!="terminal" or r.get("draft"):
        stop(r,"未确认正在生成，或输入框有草稿")
    return feedback(r,controls.act(key,r["rev"],keys=["Escape"]))
