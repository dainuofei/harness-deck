"""Public command line contract for any shell-capable controller."""
import argparse, sys, sqlite3
from engine import *
import native
import questions

COMMAND_ERRORS=(Problem,sqlite3.Error,OSError,ValueError,subprocess.SubprocessError)

def parser():
    r=argparse.ArgumentParser(prog="hd",description="Harness Deck · 管理从当前目录创建的 AI 会话")
    p=r.add_subparsers(dest="op",required=True)
    def cmd(name,desc,session=True):
        a=p.add_parser(name,help=desc)
        if session: a.add_argument("id")
        if name in ("send","new"):
            a.add_argument("--keep-eol",action="store_true",help="保留管道输入的全部末尾换行")
            a.add_argument("--managed",action="store_true",help="本轮由主控收集并回答子会话的澄清问题")
        a.add_argument("--json",action="store_true")
        return a
    cmd("open","在 Ghostty 新窗口打开 TUI",False)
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
    a=cmd("ask","子会话向主控提问或取回应答")
    a.add_argument("token",help="主控派发时提供的本轮标识")
    a.add_argument("text",nargs="?")
    a.add_argument("--project",help="主控所在目录")
    a.add_argument("--context",default="")
    a.add_argument("--option",action="append",default=[])
    a.add_argument("--user",action="store_true",help="必须由用户决定")
    a.add_argument("--resume",help="继续取回同一问题的答复")
    a.add_argument("--timeout",type=float,default=25)
    a=cmd("questions","汇总当前项目的待答问题",False)
    a.add_argument("ids",nargs="*")
    a.add_argument("--user",action="store_true",help="只列需要用户决定的问题及人工处理项")
    a=cmd("wake","提醒已经空闲的子会话领取待取答复")
    a.add_argument("qids",nargs="+",help="本会话全部尚未领取的答复编号")
    a.add_argument("--if-rev",required=True,help="刚读到的画面版本")
    for name,desc in (("answer","把答复交给对应的提问任务"),("defer","把问题交由用户决定")):
        a=cmd(name,desc,False)
        a.add_argument("id",nargs="?")
        a.add_argument("qid",nargs="?")
        a.add_argument("--batch",action="store_true",help="从 stdin 读取 JSON 数组")
        if name=="answer":
            a.add_argument("text",nargs="?")
            a.add_argument("--from-user",action="store_true",help="转交用户的明确答复")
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
    a=cmd("result","取最近原生答复，缺失时退回屏幕")
    a.add_argument("--previous",action="store_true",help="只看上一轮可核对的原生答复")
    a.add_argument("-n","--chars",type=int,default=3200,help="最后 n 个字符，0 表示全部")
    for op,desc in [("send","提交任务或追问"),("key","发送导航键"),("interrupt","发送一次 Esc")]:
        a=cmd(op,desc)
        a.add_argument("--if-rev",help="只在原终端且画面版本未改变时操作")
        if op=="send":
            a.add_argument("text",nargs="?",default="-",help="- 从 stdin 读")
            a.add_argument("--queue",action="store_true",help="允许向忙碌的终端输入，Codex 显示排队提示时用 Tab 排队")
        if op=="key": a.add_argument("keys",nargs="+",choices=KEYS)
    a=cmd("wait","本地等待界面稳定、弹窗或匹配",False)
    a.add_argument("ids",nargs="+")
    a.add_argument("--timeout",type=float,default=90)
    a.add_argument("--idle",type=float,default=3)
    condition=a.add_mutually_exclusive_group()
    condition.add_argument("--until",default="",help="屏幕出现指定字面字符串")
    condition.add_argument("--until-idle",action="store_true",help="等待确认空闲，遇到确认、错误或退出也会返回")
    a.add_argument("--after",default="",help="不同于该画面版本才返回")
    a.add_argument("--any",action="store_true",help="返回首次命中轮次的全部匹配项，同轮按参数顺序排列")
    a=cmd("close","结束并移除控制台会话，不删除原生历史")
    a.add_argument("--yes",action="store_true",required=True)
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
        text=capture(i,join=True) if p else ""
        state,source=classify(i,p,text)
        ready=bool(state in ("idle","unknown") and p["paste"] and text.strip()
                   and time.time()-i["created"]>2 and not submitted)
        if ready:
            ready=not observe_draft(i) and (i["kind"]!="agy" or p["x"]==2)
    except COMMAND_ERRORS:
        state,source,ready="unknown","none",False
    return dict(id=i["id"],kind=i["kind"],created=True,state=state,state_source=source,ready=ready,submitted=submitted)

def execute(a):
    op=a.op
    if op=="open":
        subprocess.run(["/usr/bin/open","-na","Ghostty","--args","--working-directory="+os.getcwd(),"-e",str(BASE/"hdeck")],check=True)
        return {"opened":True}
    if op=="doctor":
        return {x:shutil.which(x,path=ENV["PATH"]) for x in (*KINDS,"tmux","fzf")}
    if op=="list":
        for i in items(): native.identify(i)
        return listing(True)
    if op=="ask":
        if a.project:
            import engine
            engine.WORKSPACE=directory(a.project)
        body=message(a.text,False) if a.text is not None else None
        return questions.ask(a.id,a.token,body,a.option,context=a.context,user=a.user,
                             resume=a.resume,timeout=a.timeout)
    if op=="questions":
        return questions.collect(a.ids,a.user)
    if op=="wake":
        return dict(id=a.id,before=send(a.id,None,expected=a.if_rev,wake=a.qids))
    if op in ("answer","defer"):
        options=dict(from_user=getattr(a,"from_user",False),defer=op=="defer")
        if a.batch:
            if a.id or a.qid or getattr(a,"text",None) is not None:
                raise Problem("--batch 只接受 stdin JSON 数组")
            return questions.batch(json.loads(message("-",False)),**options)
        if not a.id or not a.qid: raise Problem("请指定会话 ID 和问题 qid")
        value=message(a.text if a.text is not None else "-",False) if op=="answer" else None
        return questions.reply(a.id,a.qid,value,**options)
    if op=="new":
        msg=clean(message(a.task,a.keep_eol)) if a.task is not None else None
        if a.managed and (msg is None or msg.lstrip().startswith("/")):
            raise Problem("--managed 需要用 --task 指定普通任务")
        if a.resume:
            # Only preflight IDs managed here. External resumes belong to the CLI.
            cwd=directory(a.cwd)
            for entry in listing():
                if (entry["state"]=="ended" and entry["kind"]==a.kind and entry["native"]==a.resume
                        and entry["cwd"]==cwd and native.missing_history(entry)):
                    raise Problem(f"{a.kind} 未保存这条对话或记录已不可用。请在原目录新建会话或用 hd history {a.kind} 选择历史")
        i=create(a.kind,a.id,a.cwd,a.title,a.resume,a.model,managed=a.managed)
        if msg is None: return startup(i,False)
        try:
            before=send(i["id"],msg,target=i["target"],managed=a.managed)
        except Problem as e:
            error=Problem("已创建 "+i["id"]+"。"+str(e))
            error.details=startup(i,False)
            raise error from e
        current=load(i["id"])
        if current["target"]!=i["target"]: raise Problem("首条消息已提交，原会话随后被更换")
        return dict(startup(current,True),before=before)
    if op=="history":
        return native.history(a.kind,directory(a.cwd),max(1,min(a.n,100)))
    if op=="read":
        if len(a.ids)==1: return read(a.ids[0],a.history,a.delta,a.raw,a.lines,a.reader)
        # Sample each window separately. Never hold the input lock for a batch
        # or advance a shared delta baseline twice for a repeated ID.
        out=[]
        for key in dict.fromkeys(a.ids):
            try: out.append(read(key,a.history,a.delta,a.raw,a.lines,a.reader))
            except COMMAND_ERRORS as exc: out.append(dict(id=key,error=str(exc)))
        return out
    if op=="result":
        i=native.identify(load(a.id))
        p=panes().get(i["target"])
        i=refresh_session(i,p)
        s,joined=screen_pair(i) if p else ("","")
        state,source=classify(i,p,joined)
        out=native.report(i,p,joined,state,a.chars,a.previous)
        current=load(a.id)
        check_destination(current,destination(i))
        if current.get("turn")!=i.get("turn"):
            raise Problem("读取期间有新消息，请重新查看本轮答复")
        return dict(id=a.id,state=state,state_source=source,rev=screen_revision(i,s),**out)
    if op=="send":
        # Reading a message from stdin may itself block while the ID is reused.
        target=destination(load(a.id))
        return dict(id=a.id,before=send(a.id,message(a.text,a.keep_eol),queue=a.queue,expected=a.if_rev,
                                        target=target,managed=a.managed))
    if op=="wait":
        if a.timeout<0 or a.idle<0 or not all(__import__("math").isfinite(v) for v in (a.timeout,a.idle)):
            raise Problem("超时和静默秒数必须是非负有限数")
        keys=list(dict.fromkeys(a.ids))
        result=wait(keys,a.timeout,a.idle,a.until,a.after,a.any,a.until_idle)
        detached={row["id"] for row in result if row.get("cause") in ("replaced","removed")}
        for k in keys:
            if k in detached: continue
            try: native.identify(load(k))
            except MissingSession: pass  # A viewer already cleaned up the exited pane.
        return result
    if op=="close":
        remove(a.id)
        return dict(closed=a.id)
    press(a.id,["Escape"] if op=="interrupt" else a.keys,a.if_rev)
    return dict(id=a.id,sent=True)

def display(op,rows):
    if isinstance(rows,list):
        for row in rows: display(op,row)
    elif op in ("questions","ask"):
        print(json.dumps(rows,ensure_ascii=False,indent=2))
    elif op=="list":
        print(rows["id"],rows["kind"],rows["state"],rows["title"] if rows["title"]!=rows["id"] else "",rows["cwd"],sep="\t")
    elif op=="history":
        print(rows["id"],time.strftime("%m-%d %H:%M",time.localtime(rows["updated"])),rows["title"],sep="\t")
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
        if args.op in ("read","answer","defer") and isinstance(ret,list) and any("error" in x for x in ret): sys.exit(2)
        if args.op=="questions" and ret["errors"]: sys.exit(2)
    except COMMAND_ERRORS as e:
        if "args" in locals() and args.json: print(json.dumps(dict(error=str(e),**getattr(e,"details",{})),ensure_ascii=False))
        else: print("hd:",e,file=sys.stderr)
        sys.exit(2)
    except KeyboardInterrupt: sys.exit(130)
