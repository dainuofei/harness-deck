"""Reconcile local submissions with native inputs. Never manufacture a turn per key."""
from collections import defaultdict
import subprocess

import engine as e
import native
import surface

DONE = ("final","observed","aborted","error")


def queued(item):
    return bool(item.get("followups") and e.task_id(item) in item["followups"])


def assign(group,links,records,end,*,agy=False,codex=False,bindings=None):
    """Bind native IDs first. Repeated text needs order and matching cardinality.

    A later *submission* does not end the previous turn. Only a new independent
    batch does. Never split one native answer or reuse an input for two tasks.
    """
    inputs=defaultdict(list)
    wanted=defaultdict(list)
    for task,(fp,stamp) in group.items():
        wanted[fp].append(task)
    resumed={t for key in group for t in links.get(key,{}).get("resume",{}).get("tasks",())}
    def eligible(t,row):
        # Codex Tab submits a future turn. A human can press Enter with
        # the very same text before that turn starts. Such a steer is
        # never the queued item, even during the equal-count interval.
        return (row[1]>=group[t][1] and
                (not codex or not row[0][1] or t in resumed or links.get(t,{}).get("mode")!="queue"))
    for n,record in enumerate(records):
        for j,(fp,stamp,uid) in enumerate(record.inputs):
            if fp in wanted and (end is None or stamp<end) and stamp>=group[wanted[fp][0]][1]:
                inputs[fp].append(((n,j),stamp,uid))
    matched={}
    for fp,tasks in wanted.items():
        observed=inputs[fp]
        # A later human submission can have exactly the same body. Once
        # confirmed never move a task to a different input, even if its
        # original record is no longer readable.
        bound=set()
        for task in tasks:
            pin=(bindings or {}).get(task)
            if not pin: continue
            bound.add(task)
            exact=[row for row in observed if [row[1],row[2],row[0][1]]==pin[:3] and eligible(task,row)]
            if len(exact)==1:
                matched[exact[0][0]]=task
                observed.remove(exact[0])
        # Multiple identical steers share one Codex turn ID. Bind the
        # entire set only when all copies in that turn are accounted for.
        anchors=defaultdict(list)
        for task in tasks:
            if task in bound: continue
            link=links.get(task,{})
            uid=link.get("native_id") or link.get("steer_turn")
            if uid: anchors[uid].append(task)
        for uid,targets in anchors.items():
            # A steer must be an additional input to the anchored turn.
            extra=all(links[t].get("steer_turn")==uid for t in targets)
            exact=[row for row in observed if row[2]==uid and row[1]>=group[targets[0]][1]
                   and (not extra or row[0][1]>0)]
            if (len(exact)==len(targets) and len({row[0][0] for row in exact})==1
                    and all(eligible(t,row) for t,row in zip(targets,exact))):
                for t,row in zip(targets,exact):
                    matched[row[0]]=t
                    observed.remove(row)
                bound.update(targets)
            elif any(links[t].get("native_id") for t in targets):
                # A published native message ID is authoritative, even when
                # its message has not yet entered the public conversation.
                bound.update(targets)
                for row in exact: observed.remove(row)
        remaining=[t for t in tasks if t not in bound]
        if codex and remaining:
            observed=[row for row in observed if any(eligible(t,row) for t in remaining)]
        if len(observed)==len(remaining):
            # Equal counts are insufficient if a candidate predates its send.
            if not all(eligible(t,row) for t,row in zip(remaining,observed)): continue
            # Different delivery modes have no common FIFO guarantee.
            modes={links.get(t,{}).get("mode") for t in remaining}
            if ("steer" in modes and "queue" in modes and
                    any(row[1]>=group[t][1] for row,t in zip(observed,remaining[1:]))):
                continue
            for t,(pos,_,_) in zip(remaining,observed): matched[pos]=t
        elif len(observed)<len(remaining):
            # A later duplicate is still queued. Only the unambiguous prefix
            # can be resolved before the other records are published.
            for index,(pos,stamp,_) in enumerate(observed):
                task=remaining[index]
                if not eligible(task,observed[index]) or stamp>=group[remaining[index+1]][1]: break
                matched[pos]=task
    groups=[]
    for n,record in enumerate(records):
        ids=tuple(matched.get((n,j)) for j in range(len(record.inputs)))
        # A manual or unidentified input in a shared reply prevents export.
        if not ids or not all(ids): continue
        # Agy paints a promoted prompt in a separate, adjacent block. The
        # earlier empty block has no standalone reply of its own.
        if (agy and groups and groups[-1][1] is records[n-1] and records[n-1].phase=="pending"
                and not records[n-1].answer and links.get(ids[0],{}).get("mode")=="steer"):
            ids=groups.pop()[0]+ids
        groups.append((ids,record))
    return groups


def label(ids,task=None):
    meta={}
    if len(ids)==1: meta["task"]=ids[0]
    elif ids:
        meta.update(tasks=list(ids),merged=True,note="原生客户端合并处理了这些输入，无法拆分独立答复")
        if task in ids: meta["task"]=task
    return meta


def restored_inputs(item,group,field):
    """Compare the entire reflowed editor with submitted fingerprints.

    Only the submitted task IDs and a fingerprint of the combined input
    survive this read. Never save draft text or guess between duplicates.
    """
    if not field or not item.get("interrupted_at") or item["interrupted_at"]!=item.get("screen_input"):
        return [],None
    focused=e.focused_lines(*field)
    if not focused or focused[0] not in ("»","›","❯",">","┃","│"): return [],None
    rows=[line.strip() for line in focused[1]]
    known=defaultdict(list)
    for key,(fp,_) in group.items(): known[fp].append(key)
    fingerprints=[]
    bodies=[]
    start=0
    while start<len(rows):
        matches=set()
        for end in range(start+1,len(rows)+1):
            for sep in (""," ","\n"):
                value=sep.join(rows[start:end]).strip()
                body=native.AGY_MODE.sub("",value,1) if item["kind"]=="agy" else value
                fp=e.revision(body)
                if fp in known: matches.add((fp,end,value if start else body))
        if len(matches)!=1: return [],None
        fp,start,value=matches.pop()
        fingerprints.append(fp)
        bodies.append(value)
    # Identity belongs to the complete ordered set, not an arbitrary
    # occurrence of a repeated line. Reject partial or reordered sets.
    present=set(fingerprints)
    found=[key for key,(fp,_) in group.items() if fp in present]
    if [group[key][0] for key in found]!=fingerprints:
        # The interrupted input itself can be identical to its successors.
        # Require the entire pending list seen under the interrupt guard,
        # or exclude only proven cancellations on older registrations.
        pending=item.get("interrupt_pending")
        if pending is None: pending=[k for k in group if k not in item.get("stopped",())]
        if (not pending or not all(k in found and item.get("followups",{}).get(k,{}).get("confirmed")
                                  for k in pending)
                or [group[k][0] for k in pending]!=fingerprints):
            return [],None
        found=pending
    return found,e.revision("\n".join(bodies))


def resumed_records(group,links,records):
    """A native client may restore several queued prompts into one draft."""
    for key in group:
        resume=links.get(key,{}).get("resume")
        if not resume or len(resume["tasks"])<2: continue
        for j,record in enumerate(records):
            if len(record.inputs)!=1: continue
            fp,stamp,uid=record.inputs[0]
            if stamp<resume["at"] or fp!=resume["fp"]: continue
            inputs=tuple((group[t][0],stamp,uid) for t in resume["tasks"])
            records[j]=record._replace(inputs=inputs)
            break
    return records


def history(item,since,idle,*,restored=()):
    if item["kind"]=="agy":
        return native.agy_records(item,e.capture(item,30000,join=True),idle=idle,restored=restored),None
    replies=native.replies(item,since)
    return replies.records,replies.turn_id if item["kind"]=="codex" else None


def unread(item,state,start,seen):
    """Replay earlier batches for an existing reader using one history read."""
    remaining=[e.task_id(item,t) for t in item.get("recent_turns",[]) if t[1]>=start and t[0]]
    missing=[tid for tid in remaining if tid not in seen]
    if not missing or not item.get("native"): return
    first,_=e.task_group(item,missing[0])
    try:
        # All callers here have a newer independent submission. The
        # previous Agy footer may disappear before the next echo arrives.
        snapshot=history(item,next(iter(first.values()))[1],state=="idle" or bool(item.get("closed_through")))
    except native.READ_ERRORS+(e.Problem,subprocess.SubprocessError):
        return
    for tid in missing:
        if tid in seen: continue
        batch=Batch(item,state,task=tid,snapshot=snapshot)
        seen.update(batch.group)
        yield batch


class Batch:
    """One read-only snapshot. Rebuild from client records, never cache answer bodies."""
    def __init__(self,item,state,*,task=None,unresolved=False,field=None,snapshot=None):
        self.group,end=e.task_group(item,task)
        self.historical=end is not None
        self.state=state
        self.latest=e.task_id(item)
        self.active=()
        self.closing=False
        self.native_turn=None
        self.by_task={}
        self.finished=[]
        self.pins={}
        self.holds={}
        self.restored=[]
        self.key=item["id"]
        self.pending=list(self.group)
        if not self.group or not item.get("native") or unresolved: return
        restored,fp=restored_inputs(item,self.group,field) if not self.historical and state=="idle" else ([],None)
        try:
            # A new task can cover the old footer before its own echo.
            closed=self.historical and item.get("closed_through",0)>=next(reversed(self.group.values()))[1]
            since=next(iter(self.group.values()))[1]
            records,self.native_turn=snapshot or history(item,since,closed or state=="idle",restored=restored)
        except native.READ_ERRORS+(e.Problem,subprocess.SubprocessError):
            return
        self.restored,self.restored_fp=restored,fp
        links=item.get("followups",{})
        stopped={tid for key in self.group for tid in links.get(key,{}).get("aborted",())}
        stopped.update(item.get("stopped",()))
        if not self.historical and item.get("retracted"): stopped.add(self.latest)
        records=resumed_records(self.group,links,list(records))
        for ids,record in assign(self.group,links,records,end,agy=item["kind"]=="agy",
                                 codex=item["kind"]=="codex",bindings=item.get("bindings")):
            current=not self.historical and record is records[-1]
            if current and self.native_turn and record.inputs[-1][2]!=self.native_turn:
                current=False  # next task_started has arrived without its user message
            if stopped.intersection(ids):
                record=record._replace(phase="aborted",answer=None)
            if current:
                self.active=ids
                self.closing=record.phase in DONE and state=="busy"
                # Some clients publish the final text before closing the step.
                if record.phase=="final" and state in ("busy","attention","error"):
                    record=record._replace(phase="progress")
                if record.phase in ("pending","progress") and self.restored and set(ids)<=set(self.restored):
                    record=record._replace(phase="aborted",answer=None)
            for key in ids:
                self.by_task[key]=ids,record
                self.pending.remove(key)
            if record.phase in DONE:
                self.finished.append(ids)
                if len(ids)==len(record.inputs):
                    for j,(key,(_,stamp,uid)) in enumerate(zip(ids,record.inputs)):
                        self.pins[key]=[stamp,uid,j]
                        if j==0 and record.phase=="observed":
                            self.pins[key].append(e.revision(record.answer[1]))
        # Claude may join the retried user row to the interrupted input
        # without ever writing a cancellation row for the old attempt.
        for key in self.group:
            if key in stopped and key not in self.by_task:
                self.by_task[key]=(key,),native.Record((),"aborted",None)
                self.pending.remove(key)
                self.finished.append((key,))
                if item.get("retracted") and key==self.latest: self.active=(key,)
        if not self.historical and state=="idle" and self.pending:
            inbox=native.opencode_inbox(item)
            for key in self.pending:
                if key in self.restored: self.holds[key]="restored"
                elif links.get(key,{}).get("native_id") in inbox: self.holds[key]="paused"
                elif not inbox and (self.active in self.finished or not self.active):
                    self.holds[key]="unconfirmed"

    def remember(self,item):
        """Caller holds the registration lock. No text is stored."""
        dirty=False
        for tid,pin in self.pins.items():
            if tid not in item.get("bindings",{}):
                item.setdefault("bindings",{})[tid]=pin
                dirty=True
        # Agy removes its stop marker on the next Enter. Never later
        # export the unfinished body as a usable historical answer.
        stopped=set(item.get("stopped",()))
        aborted={tid for tid,(_,record) in self.by_task.items() if record.phase=="aborted"}
        if not stopped.issuperset(aborted):
            item["stopped"]=sorted(stopped|aborted)
            dirty=True
        if dirty: e.save(item)

    def recovery(self):
        if self.restored:
            return dict(restored=True,restored_tasks=self.restored,next="核对原生草稿，确认后 key Enter，勿重复发送")
        paused=[key for key,phase in self.holds.items() if phase=="paused"]
        return dict(paused_tasks=paused,next=f"menu {self.key} queue") if paused else {}

    def anchor(self):
        if not self.active: return None
        return self.active,self.by_task[self.active[0]][1].inputs,self.closing

    def require_active(self,task=None,seen=()):
        if (not self.active or self.closing or (task is not None and task not in self.active)
                or (not task and set(seen).intersection(self.group) and not set(seen).intersection(self.active))):
            raise e.Problem("活动任务已切换或归属未确认，请重新 inspect。未输入")
        return self.anchor()

    def activity(self):
        out=label(self.active)
        out.update(self.recovery())
        if self.pending: out["pending_tasks"]=self.pending
        if not self.active:
            out.update(ambiguous=True,note="尚不能确认当前原生输入属于哪项任务")
        return out

    def current(self,limit):
        if self.active: return self.report(self.active[0],limit,explicit=False)
        if self.latest in self.by_task:
            return dict(phase="unknown",source="none",text="",truncated=False,final=False,
                        ambiguous=True,note="当前原生输入与已派发的任务不符，请按任务编号核对")
        out=self.report(self.latest,limit)
        if len(self.group)>1: out.pop("task",None)
        return out

    def previous(self,limit):
        for ids in reversed(self.finished):
            if ids!=self.active and self.by_task[ids[0]][1].phase in ("observed","final"):
                out=self.report(ids[0],limit,explicit=False)
                out.update(phase="previous",final=False)
                return out

    def report(self,task,limit,*,explicit=True):
        if self.holds.get(task) in ("restored","paused"):
            phase=self.holds[task]
            return dict(task=task,phase=phase,final=False,source="none",text="",ambiguous=False,
                        truncated=False,note="已还原到输入框" if phase=="restored" else "仍在原生队列中",**self.recovery())
        if task not in self.by_task:
            waiting=not self.historical and self.state in ("starting","attention","busy","unknown")
            return dict(task=task,phase="pending" if waiting else "unknown",final=False,
                        source="none",text="",ambiguous=True,truncated=False,
                        note="等待核对原生输入" if waiting else "未找到唯一对应的原生记录，未用其他任务的答复替代")
        ids,record=self.by_task[task]
        source,text=record.answer or ("none","")
        if record.phase=="aborted": source,text="none",""
        clipped=0<limit<len(text)
        out=label(ids,task if explicit else None)
        out.update(phase=record.phase,final=record.phase=="final",source=source,ambiguous=False,
                   text="[…]"+text[-limit:] if clipped else text,truncated=clipped)
        if self.historical or ids!=self.active: out["historical"]=True
        if record.phase=="error": out["issue"]=surface.problem(text,"error")[0]
        if record.phase=="aborted":
            out["note"]="本轮已中断"
            if ids==self.active: out.update(self.recovery())
        if record.phase=="observed":
            out["note"]=(out["note"]+"。" if "note" in out else "")+"已核对原生输入与回显，终端文字可能不完整"
        return out
