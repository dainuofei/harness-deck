"""Public command line contract for any shell-capable controller."""
import argparse, sys, sqlite3
from engine import *
import native
import controls
import pilot
import messages
import tasks

COMMAND_ERRORS=(Problem,sqlite3.Error,OSError,ValueError,subprocess.SubprocessError)

def parser():
    r=argparse.ArgumentParser(prog="hd",description="Harness Deck · 管理从当前目录创建的 AI 会话")
    p=r.add_subparsers(dest="op",required=True)
    def cmd(name,desc,session=True):
        a=p.add_parser(name,help=desc)
        if session: a.add_argument("id")
        if name in ("send","new","steer","queue","draft"):
            a.add_argument("--file",action="append",default=[],metavar="PATH",help="附本机文件绝对路径，可重复")
            a.add_argument("--from",dest="sources",action="append",default=[],nargs=2,
                           metavar=("ID","TASK"),help="将其他任务的可核对答复作为本机文件附上，可重复")
            mode=a.add_mutually_exclusive_group()
            mode.add_argument("--inline",action="store_true",help="长文也直接粘贴")
            mode.add_argument("--via-file",action="store_true",help="正文通过私有临时文件传递")
        if name in ("send","new","paste","steer","queue","draft"):
            a.add_argument("--keep-eol",action="store_true",help="保留管道输入的全部末尾换行")
        a.add_argument("--json",action="store_true")
        return a
    cmd("open","在新终端窗口打开 TUI",False)
    cmd("tui","在本终端打开会话列表",False)
    cmd("view","在列表中选中会话并预览")
    cmd("take","打开会话并聚焦右侧输入")
    cmd("doctor","检查本机可执行文件",False)
    cmd("list","列出会话和界面状态",False)
    a=cmd("new","新建或恢复原生会话",False)
    a.add_argument("kind",choices=KINDS)
    a.add_argument("id",nargs="?",default="")
    a.add_argument("--cwd",default="",help="子进程的工作目录，会话仍归启动 hd 的目录")
    a.add_argument("--title",default="")
    a.add_argument("--model",default="")
    a.add_argument("--resume",default="",metavar="NATIVE_ID")
    a.add_argument("--task",help="可选首条消息，- 从 stdin 读")
    a=cmd("history","查找指定目录的原生历史",False)
    a.add_argument("kind",choices=KINDS)
    a.add_argument("--cwd",default="")
    a.add_argument("-n",type=int,default=12)
    a=cmd("read","读取一个或多个终端的近期输出",False)
    a.add_argument("ids",nargs="+",metavar="ID")
    a.add_argument("-n","--lines",type=int,default=24,help="最后 n 行，0 表示全部")
    a.add_argument("--history",type=int,default=0,help="额外回看行数")
    a.add_argument("--delta",action="store_true",help="对比上次 --delta，按会话共享基线")
    a.add_argument("--reader",help="独立的 --delta 观察者名称")
    a.add_argument("--raw",action="store_true")
    a.add_argument("--screen",action="store_true",help="完整终端画面、样式、光标和单次操作版本")
    a=cmd("inspect","查看焦点、问题、选项和最近答复，省略 ID 时列出当前项目",False)
    a.add_argument("ids",nargs="*",metavar="ID")
    a=cmd("choose","按编号或唯一名称选择，可传多个多选项")
    a.add_argument("values",nargs="+")
    a.add_argument("--mark",action="store_true",help="只定位或勾选，不提交")
    a.add_argument("--if-rev")
    a=cmd("answer","填写普通提问的自由文本，或回复空闲对话")
    a.add_argument("text",nargs="?",default="-")
    a.add_argument("--if-rev")
    cmd("back","退出一层原生界面").add_argument("--if-rev")
    a=cmd("menu","定位原生命令或打开已识别的菜单")
    a.add_argument("topic",choices=("model","effort","mode","commands","status","context","sessions","resume","new","queue"))
    a.add_argument("--apply",action="store_true",help="提交会切换模式或清空上下文的命令，默认只定位")
    a.add_argument("--if-rev")
    a=cmd("type","发送可打印字符，模拟直接输入，不包裹粘贴标记")
    a.add_argument("text",nargs="?",default="-")
    a.add_argument("--if-rev")
    a=cmd("mouse","向支持鼠标的原生界面发送点击、拖动或滚轮，坐标从 0 开始")
    a.add_argument("action",choices=("click","middle","right","drag","scroll-up","scroll-down"))
    a.add_argument("x",type=int)
    a.add_argument("y",type=int)
    a.add_argument("--to",nargs=2,type=int,metavar=("X","Y"))
    a.add_argument("--count",type=int,default=1)
    a.add_argument("--if-rev")
    a=cmd("resize","设置窗格列数和行数，或用 --auto 恢复跟随终端")
    a.add_argument("size",nargs="*",type=int,metavar="N")
    a.add_argument("--auto",action="store_true")
    a.add_argument("--if-rev")
    a=cmd("paste","粘贴文字到当前焦点，不按回车")
    a.add_argument("--multiline",action="store_true",help="允许换行和制表符")
    a.add_argument("text",nargs="?",default="-",help="- 从 stdin 读")
    a.add_argument("--if-rev",help="刚用 read --screen 读到的版本")
    a=cmd("result","取最近原生答复，缺失时退回屏幕")
    turn=a.add_mutually_exclusive_group()
    turn.add_argument("--previous",action="store_true",help="只看上一轮可核对的原生答复")
    turn.add_argument("--task",help="按发送返回的任务编号核对原生答复")
    a.add_argument("--via-file",action="store_true",help="将可核对的答复写到私有临时目录，仅返回文件路径和元数据")
    a.add_argument("-n","--chars",type=int,default=3200,help="最后 n 个字符，0 表示全部")
    cmd("reopen","按已保存的原生历史恢复退出的窗口")
    cmd("retry","重发确认失败的原生任务").add_argument("--if-rev")
    for op,desc in [("send","提交任务或追问"),("steer","向生成中的会话立即补充"),
                    ("queue","用客户端的原生排队键提交"),("draft","填写空输入框，保留为草稿"),
                    ("key","发送导航键"),("interrupt","对正在生成的会话发送一次 Esc")]:
        a=cmd(op,desc)
        a.add_argument("--if-rev",help="只在原终端且画面版本未改变时操作")
        if op in ("send","steer","queue","draft"):
            a.add_argument("text",nargs="?",help="- 从 stdin 读")
        if op in ("steer","interrupt"):
            a.add_argument("--task",help="只操作正在执行指定编号的原生任务组")
        if op=="send":
            a.add_argument("--queue",action="store_true",help="允许向忙碌的终端输入，Codex 显示排队提示时用 Tab 排队")
        if op=="key":
            a.add_argument("keys",nargs="+",help="单个字符、C-p、M-Left、S-Tab、F1–F24 等")
            a.add_argument("--chord",action="store_true",help="一次投递 OpenCode 的 C-x 字母或 Claude 的 C-x C-s")
    a=cmd("wait","本地等待界面稳定、弹窗或匹配",False)
    a.add_argument("--task",help="等待或复查指定任务，原生交互阻塞队列时提示实际问题")
    a.add_argument("ids",nargs="*")
    a.add_argument("--events",action="store_true",help="只返回新事件，--any 未指定等待条件时默认启用")
    a.add_argument("--reader",help="事件观察者名，后续交互请设同名 HDECK_READER")
    a.add_argument("--stall",type=float,default=120,help="忙碌或未知时画面未变化的秒数，0 关闭提示")
    a.add_argument("--timeout",type=float,default=90)
    a.add_argument("--idle",type=float,help="明确等待画面静默的秒数，默认 3 秒")
    condition=a.add_mutually_exclusive_group()
    condition.add_argument("--until",default="",help="屏幕出现指定字面字符串")
    condition.add_argument("--until-idle",action="store_true",help="等待确认空闲，遇到确认、错误或退出也会返回")
    condition.add_argument("--changed",action="store_true",help="任一画面发生变化时返回")
    a.add_argument("--after",action="append",default=[],help="上次读取的版本，可逐窗指定 --after ID=REV")
    a.add_argument("--any",action="store_true",help="返回首次命中轮次的全部匹配项，同轮按参数顺序排列")
    a=cmd("close","结束并移除控制台会话，不删除原生历史")
    a.add_argument("--yes",action="store_true",required=True)
    a.add_argument("--if-rev",help="只关闭普通 read 刚核对的会话")
    return r

def message(text,keep_eol=False):
    if text!="-": return text
    if sys.stdin.isatty(): raise Problem("请提供文本参数或通过管道传入消息")
    body=sys.stdin.read()
    if keep_eol: return body
    return body.removesuffix("\r\n") if body.endswith("\r\n") else body.removesuffix("\n")

def startup(i,submitted):
    """A point-in-time observation. Do not wait for an empty new session to boot."""
    state,source="unknown","none"
    ready=False
    try:
        p=panes().get(i["target"])
        i=refresh_session(i,p)
        state,source=observed_state(i,p)
        ready=bool(input_candidate(i,p,state) and p["paste"]
                   and time.time()-i["created"]>2 and not submitted)
        if ready:
            ready=not observe_draft(i) and (i["kind"]!="agy" or p["x"]==2)
    except COMMAND_ERRORS:
        state,source,ready="unknown","none",False
    return dict(id=i["id"],kind=i["kind"],created=True,state=state,state_source=source,ready=ready,submitted=submitted)

def read_result(key,requested=None,*,limit=0,previous=False):
    # A concurrent submission can race a long history read. Only a pinned,
    # read-only lookup can be repeated, and only within this conversation.
    i=native.identify(load(key))
    for retry in range(3):
        p=panes().get(i["target"])
        i=refresh_session(i,p)
        out,batch=result_snapshot(i,p,requested,limit,previous)
        with locked(key):
            current=load(key)
            check_destination(current,destination(i))
            changed=any(current.get(k)!=i.get(k) for k in ("turn","entered","native","human_input"))
            if batch and not changed: batch.remember(current)
        if requested and retry<2 and (changed or p and p.get("unresolved")):
            i=current
            if not changed: time.sleep(.08)
            continue
        if changed: raise Problem("读取期间有新消息，请重新查看本轮答复")
        return out


def result_snapshot(i,p,requested,limit,previous):
    s,joined=screen_pair(i) if p else ("","")
    state,source=observed_state(i,p,s)
    task=task_id(i)
    out=batch=None
    if requested or (task and not i.get("awaiting_input")):
        batch=tasks.Batch(i,state,task=requested,unresolved=p and p.get("unresolved"),
                          field=s.field() if isinstance(s,Screen) and i.get("interrupted_at") else None)
        if previous:
            # Native execution order can differ from submission order.
            # Exclude the actual current group, including all its steers.
            out=batch.previous(limit)
            recent=i.get("recent_turns",[])
            if not out and len(recent)>=len(batch.group):
                prior=task_id(i,recent[-len(batch.group)])
                if prior:
                    batch=tasks.Batch(i,state,task=prior,unresolved=p and p.get("unresolved"))
                    out=batch.previous(limit)
            if not out and (tasks.queued(i) or batch.historical):
                out=dict(phase="unknown",source="none",text="",truncated=False,final=False,
                         ambiguous=True,note="未找到可核对的上一组答复")
        elif requested:
            out=batch.report(requested,limit)
        else:
            out=batch.current(limit)
        if out is not None and batch.pending and not batch.historical:
            out["pending_tasks"]=batch.pending
    if previous and not task and i.get("recent_turns") and (prior:=task_id(i,i["recent_turns"][-1])):
        batch=tasks.Batch(i,state,task=prior,unresolved=p and p.get("unresolved"))
        out=batch.previous(limit) or dict(phase="unknown",source="none",text="",truncated=False,
                                         final=False,ambiguous=True,note="未找到可核对的上一组答复")
    if out is None:
        out=native.report(i,p,joined,state,limit,previous)
        if not previous and task: out["task"]=task
    if requested and out["source"]=="screen" and out["phase"]!="observed":
        out.update(text="",source="none",ambiguous=True,truncated=False,note="未核对到指定任务的答复")
    return dict(id=i["id"],state=state,state_source=source,rev=screen_revision(i,s),**out),batch


def exportable(row):
    return row["text"] and not row["ambiguous"] and row["phase"] in ("previous","final","observed")


def prepare(a,body,kind):
    # Resolve every source first. No staging or destination input if one is
    # missing, and no second copy of an answer shared by several submissions.
    answers={}
    for key,task in a.sources:
        if not task: raise Problem("请指定来源任务编号")
        row=read_result(key,task)
        if not exportable(row) or row.get("task")!=task:
            raise Problem(f"{key} 的任务 {task} 暂无可核对的答复，未转交")
        group=tuple(row.get("tasks") or [task])
        source=answers.setdefault(group,row)
        if len(group)>1:
            positions=source.setdefault("positions",[])
            n=group.index(task)+1
            if n not in positions: positions.append(n)
    return messages.prepare(body,a.file,inline=a.inline,via_file=a.via_file,
                            kind=kind,answers=answers.values())


def execute(a):
    op=a.op
    if op=="open":
        if WINDOWS:
            subprocess.Popen([sys.executable,"-B","-E","-X","utf8",str(BASE/"deck.py")],
                             creationflags=subprocess.CREATE_NEW_CONSOLE)
            return {"opened":True}
        subprocess.run(["/usr/bin/open","-na","Ghostty","--args","--working-directory="+os.getcwd(),"-e",str(BASE/"hdeck")],check=True)
        return {"opened":True}
    if op=="doctor":
        if WINDOWS:
            import importlib.util
            paths={x:win.executable(x) for x in (*KINDS,"fzf")}
            for name in ("winpty","pyte"):
                spec=importlib.util.find_spec(name)
                paths[name]=spec.origin if spec else None
            return paths
        return {x:shutil.which(x,path=ENV["PATH"]) for x in (*KINDS,"tmux","fzf")}
    if op=="list":
        for i in items(): native.identify(i)
        return listing(True)
    if op=="new":
        if a.resume:
            # Only preflight IDs managed here. External resumes belong to the CLI.
            cwd=directory(a.cwd)
            for entry in listing():
                if (entry["state"]=="ended" and entry["kind"]==a.kind and entry["native"]==a.resume
                        and entry["cwd"]==cwd and native.missing_history(entry)):
                    raise Problem(f"{a.kind} 未保存这条对话或记录已不可用。请在原目录新建会话或用 hd history {a.kind} 选择历史")
        msg,meta=prepare(a,message(a.task,a.keep_eol) if a.task is not None else None,a.kind)
        with messages.unsubmitted(meta):
            i=create(a.kind,a.id,a.cwd,a.title,a.resume,a.model)
        if msg is None: return startup(i,False)
        try:
            before=send(i["id"],msg,target=i["target"],launch=True,delivery=meta)
            current=load(i["id"])
            if current["target"]!=i["target"]: raise Problem("首条消息已提交，原会话随后被更换")
        except COMMAND_ERRORS as e:
            error=Problem("已创建 "+i["id"]+"。"+str(e))
            error.details=startup(i,bool(meta.get("submitted")))|meta|getattr(e,"details",{})
            messages.discard(error.details)
            raise error from e
        return dict(startup(current,True),before=before,**meta)
    if op=="history":
        return native.history(a.kind,directory(a.cwd),max(1,min(a.n,100)))
    if op=="inspect":
        if len(a.ids)==1: return pilot.inspect(a.ids[0])
        keys=list(dict.fromkeys(a.ids)) or [i["id"] for i in items()]
        return pilot.many(keys,lambda k:pilot.inspect(k,False))
    if op=="menu": return pilot.menu(a.id,a.topic,a.if_rev,apply=a.apply)
    if op=="choose": return pilot.choose(a.id,a.values,a.if_rev,mark=a.mark)
    if op=="answer": return pilot.choose(a.id,[message(a.text)],a.if_rev,write=True)
    if op=="back": return pilot.back(a.id,a.if_rev)
    if op in ("paste","type"):
        return pilot.operate(a.id,a.if_rev,text=message(a.text,getattr(a,"keep_eol",False)),
                            literal=op=="type",multiline=getattr(a,"multiline",False))
    if op=="mouse":
        return pilot.operate(a.id,a.if_rev,mouse=(a.action,a.x,a.y,a.to,a.count))
    if op=="resize":
        if (a.auto and a.size) or (not a.auto and len(a.size)!=2):
            raise Problem("请指定列数和行数，或单独使用 --auto")
        return pilot.operate(a.id,a.if_rev,size=a.size)
    if op=="interrupt": return pilot.interrupt(a.id,a.if_rev,a.task)
    if op=="key":
        expected=a.if_rev
        if expected and not expected.startswith("screen-"):
            if a.chord or any(key not in KEYS for key in a.keys):
                raise Problem("字面键和组合键需要 hd read --screen 返回的版本")
            expected=controls.from_read(a.id,expected)
        return pilot.operate(a.id,expected,keys=a.keys,chord=a.chord)
    if op=="read":
        if a.screen and (a.history or a.delta or a.reader or a.raw or a.lines!=24):
            raise Problem("--screen 只读取当前完整画面，不能与其他读取模式合用")
        def sample(key):
            if a.screen: return controls.read(key)
            return read(key,a.history,a.delta,a.raw,a.lines,a.reader)
        if len(a.ids)==1: return sample(a.ids[0])
        # Sample each window separately. Never hold the input lock for a batch
        # or advance a shared delta baseline twice for a repeated ID.
        out=[]
        for key in dict.fromkeys(a.ids):
            try: out.append(sample(key))
            except COMMAND_ERRORS as exc: out.append(dict(id=key,error=str(exc)))
        return out
    if op=="result":
        if a.chars<0: raise Problem("答复长度不能为负数，0 表示全部")
        out=read_result(a.id,a.task,limit=0 if a.via_file else a.chars,previous=a.previous)
        if a.via_file:
            if not exportable(out): raise Problem("没有可核对的答复，未写文件")
            out["result_file"]=messages.stage("result.txt",out.pop("text"))
        return out
    if op=="reopen": return startup(pilot.reopen(a.id),False)
    if op=="retry": return pilot.retry(a.id,a.if_rev)
    if op in ("send","steer","queue","draft"):
        initial=load(a.id)
        body="" if a.text is None and (a.file or a.sources) and sys.stdin.isatty() else message(a.text if a.text is not None else "-",a.keep_eol)
        msg,meta=prepare(a,body,initial["kind"])
        return pilot.send(a.id,msg,a.if_rev,initial=initial,intent=op,legacy=getattr(a,"queue",False),
                          meta=meta,task=getattr(a,"task",None))
    if op=="wait":
        idle=3 if a.idle is None else a.idle
        if a.timeout<0 or idle<0 or not all(__import__("math").isfinite(v) for v in (a.timeout,idle)):
            raise Problem("超时和静默秒数必须是非负有限数")
        keys=list(dict.fromkeys(a.ids))
        if a.task is not None and (len(keys)!=1 or not a.task):
            raise Problem("--task 需要一个窗口和发送时返回的任务编号")
        conditional=a.idle is not None or a.changed or a.after or a.until_idle or a.until
        if a.events or not keys or a.task or (a.any and not conditional):
            if (not keys and not (a.any or a.events)) or conditional:
                raise Problem("项目事件使用 wait --any 或 wait [ID…] --events，其他等待条件需指定 ID")
            if a.stall<0 or not __import__("math").isfinite(a.stall): raise Problem("请指定非负有限秒数")
            return pilot.wait(keys,a.timeout,a.stall,pilot.reader(a.reader),task=a.task)
        if a.reader: raise Problem("--reader 仅用于 --events")
        after={}
        for value in a.after:
            name,sep,rev=value.partition("=")
            if not sep and len(a.after)==1 and value and (not a.changed or len(keys)==1):
                after=dict.fromkeys(keys,value)
            elif not sep or name not in keys or name in after or not rev:
                raise Problem("请为每个目标最多指定一次 --after ID=REV")
            else:
                after[name]=rev
        if a.changed and set(after)!=set(keys):
            raise Problem("--changed 需要每个窗口的 --after 版本")
        result=wait(keys,a.timeout,idle,a.until,after,a.any,a.until_idle,changed=a.changed)
        detached={row["id"] for row in result if row.get("cause") in ("replaced","removed")}
        for k in keys:
            if k in detached: continue
            try: native.identify(load(k))
            except MissingSession: pass  # A viewer already cleaned up the exited pane.
        return result
    if op=="close":
        remove(a.id,confirmed_target=destination(load(a.id)),expected=a.if_rev)
        return dict(closed=a.id)
    raise Problem("未知操作")

def display(op,rows):
    if isinstance(rows,list):
        for row in rows: display(op,row)
    elif op=="list":
        print(rows["id"],rows["kind"],rows["state"],rows["title"] if rows["title"]!=rows["id"] else "",rows["cwd"],sep="\t")
    elif op=="history":
        print(rows["id"],time.strftime("%m-%d %H:%M",time.localtime(rows["updated"])),rows["title"],sep="\t")
    elif "view" in rows:
        head=[str(rows[k]) for k in ("id","kind","event","state","view","feedback","issue") if rows.get(k)]
        if rows.get("tasks"): head.append("合并 "+", ".join(rows["tasks"]))
        elif rows.get("task"): head.append(rows["task"])
        if rows.get("waiting_for"): head.append("等待 "+rows["waiting_for"])
        if rows.get("draft"): head.append("有草稿")
        if rows.get("selected"): head.append("选中 "+str(rows["selected"]))
        if rows.get("next"): head.append("→ "+rows["next"])
        print(" · ".join(dict.fromkeys(head)))
        for field,label in (("restored_tasks","已还原"),("paused_tasks","暂停排队"),("pending_tasks","待核对")):
            if rows.get(field):
                print(label," ".join(rows[field]))
                break
        if rows.get("context"): print(rows["context"])
        if rows.get("status"): print(" / ".join(rows["status"]))
        if rows.get("text"): print(rows["text"])
        if rows.get("queued"):
            for j,v in enumerate(rows["options"],1): print(j,v)
    elif "text" in rows:
        head=[str(rows[k]) for k in ("id","state","source","rev") if k in rows]
        head.extend(f"{k}={v}" for k,v in rows.items()
                    if k not in ("id","state","source","rev","text","note"))
        print(" ".join(head))
        if rows.get("note"): print(rows["note"])
        if rows["text"]: print(rows["text"])
    else: print(" ".join(f"{k}={v}" for k,v in rows.items()))

if __name__=="__main__":
    try:
        if len(sys.argv)==1 or sys.argv[1] in ("tui","view","take","_preview","_rows"):
            init()
            import tui
            if len(sys.argv)==1 or sys.argv[1:]==["tui"]: tui.menu()
            # Older open fzf menus keep calling these until the user restarts.
            elif sys.argv[1]=="_rows":
                from screen import safe
                entries=[i["id"]+"\t"+safe(i["title"]) for i in listing()]
                sys.stdout.write("\0".join(entries+["+"+k+"\t+ "+k for k in KINDS])+"\0")
            elif sys.argv[1]=="_preview" and len(sys.argv)>2:
                key=sys.argv[2]
                if key.startswith("+"): print(key[1:])
                else: print(capture(load(key)))
            elif sys.argv[1] in ("view","take") and len(sys.argv)==3: tui.menu(sys.argv[2],focus=sys.argv[1]=="take")
            else: parser().print_help()
            sys.exit(0)
        args=parser().parse_args()
        init()
        ret=execute(args)
        if args.json: print(json.dumps(ret,ensure_ascii=False,separators=(",",":")))
        else: display(args.op,ret)
        if args.op=="wait" and any(x["event"]=="timeout" for x in ret): sys.exit(3)
        if args.op in ("read","inspect") and isinstance(ret,list) and any("error" in x for x in ret): sys.exit(2)
    except COMMAND_ERRORS as e:
        details=getattr(e,"details",{})
        if "args" in locals() and args.op in ("new","send","queue","steer","draft"):
            details.setdefault("submitted",False)
        if "args" in locals() and args.json: print(json.dumps(dict(error=str(e),**details),ensure_ascii=False))
        else:
            print("hd:",e,file=sys.stderr)
            if "view" in details: display(args.op,details)
            for name in ("message_file","file_list"):
                if details.get(name): print(f"{name}={details[name]}",file=sys.stderr)
        sys.exit(2)
    except KeyboardInterrupt: sys.exit(130)
