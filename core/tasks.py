"""Reconcile local submissions with native inputs. Never manufacture a turn per key."""
from collections import defaultdict
import subprocess

import engine as e
import native

DONE = ("final","observed","aborted","error")


def queued(item):
    return bool(item.get("followups") and e.task_id(item) in item["followups"])


def assign(group,links,records,end,*,agy=False):
    """Bind native IDs first. Repeated text needs order and matching cardinality.

    A later *submission* does not end the previous turn. Only a new independent
    batch does. Never split one native answer or reuse an input for two tasks.
    """
    inputs=defaultdict(list)
    wanted=defaultdict(list)
    for task,(fp,stamp) in group.items():
        wanted[fp].append(task)
    for n,record in enumerate(records):
        for j,(fp,stamp,uid) in enumerate(record.inputs):
            if fp in wanted and (end is None or stamp<end) and stamp>=group[wanted[fp][0]][1]:
                inputs[fp].append(((n,j),stamp,uid))
    matched={}
    for fp,tasks in wanted.items():
        observed=inputs[fp]
        remaining=[]
        for task in tasks:
            uid=links.get(task,{}).get("native_id")
            if not uid:
                remaining.append(task)
                continue
            exact=[row for row in observed if row[2]==uid and row[1]>=group[task][1]]
            if len(exact)==1:
                matched[exact[0][0]]=task
                observed.remove(exact[0])
        if len(observed)==len(remaining):
            # Equal counts are insufficient if a candidate predates its send.
            if all(stamp>=group[t][1] for t,(_,stamp,_) in zip(remaining,observed)):
                for t,(pos,_,_) in zip(remaining,observed): matched[pos]=t
        elif len(observed)<len(remaining):
            # A later duplicate is still queued. Only the unambiguous prefix
            # can be resolved before the other records are published.
            for index,(pos,stamp,_) in enumerate(observed):
                task=remaining[index]
                if not group[task][1]<=stamp<group[remaining[index+1]][1]: break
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


class Batch:
    """One read-only snapshot. Rebuild from client records, never cache answer bodies."""
    def __init__(self,item,state,*,task=None,unresolved=False):
        self.group,end=e.task_group(item,task)
        self.historical=end is not None
        self.state=state
        self.latest=e.task_id(item)
        self.active=()
        self.by_task={}
        self.finished=[]
        self.pending=list(self.group)
        if not self.group or not item.get("native") or unresolved: return
        try:
            if item["kind"]=="agy":
                # A new task can cover the old footer before its own echo
                # appears. Preserve the idle observation made by send.
                closed=self.historical and item.get("closed_through",0)>=next(reversed(self.group.values()))[1]
                records=native.agy_records(item,e.capture(item,30000,join=True),idle=closed or state=="idle")
            else:
                since=next(iter(self.group.values()))[1]
                records=native.replies(item,since).records
        except native.READ_ERRORS+(e.Problem,subprocess.SubprocessError):
            return
        for ids,record in assign(self.group,item.get("followups",{}),records,end,agy=item["kind"]=="agy"):
            current=not self.historical and record is records[-1]
            if current:
                self.active=ids
                # Some clients publish the final text before closing the step.
                if record.phase=="final" and state in ("busy","attention","error"):
                    record=record._replace(phase="progress")
            for key in ids:
                self.by_task[key]=ids,record
                self.pending.remove(key)
            if record.phase in DONE: self.finished.append(ids)

    def activity(self):
        out=label(self.active)
        if self.pending: out["pending_tasks"]=self.pending
        if not self.active:
            out.update(ambiguous=True,note="尚不能确认当前原生输入属于哪项任务")
        return out

    def report(self,task,limit,*,explicit=True):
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
        if self.latest not in ids: out["historical"]=True
        if record.phase=="observed":
            out["note"]=(out["note"]+"。" if "note" in out else "")+"已核对原生输入与回显，终端文字可能不完整"
        return out
