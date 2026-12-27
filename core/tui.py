"""Ghostty-native selection via fzf. tmux attaches directly to the caller's tty."""
import os, sys, time, re, subprocess, signal, sqlite3
from pathlib import Path
import engine as e
import native

FZF="/opt/homebrew/bin/fzf"
NAMES={"claude":"Claude Code","opencode":"OpenCode","codex":"Codex","agy":"Antigravity"}
PALETTE={"claude":216,"opencode":147,"codex":115,"agy":111}
STATES={"manual":("人工",222),"attention":("待确认",215),"error":("错误",203),"busy":("执行中",114),
        "active":("有输出",115),"quiet":("静默",245),"starting":("启动中",110),"ended":("已结束",242),"inspect":("待检查",215)}
def safe(s):
    return re.sub(r'[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]',' ',str(s))
def paint(s,n=245,bold=False):
    return '\033['+('1;' if bold else '')+'38;5;'+str(n)+'m'+safe(s)+'\033[0m'
def shortpath(path):
    return safe(path).replace(str(e.HOME)+'/','~/')
def tty():
    if not sys.stdin.isatty() or not sys.stdout.isatty(): raise e.Problem("请进入 Ghostty 后运行 hdeck")
    if os.environ.get("TMUX"): raise e.Problem("请在独立 Ghostty 标签页运行 hdeck。AI 操作会话用 hdeck list/read/send 等子命令。")

def attach(key,take=False):
    tty()
    while True:
        i=e.load(key)
        p=e.getpane(i)
        if take: i=e.handoff(key,True)
        flags=[] if take else (["-r"] if p["attached"] else ["-f","read-only"])
        env=e.ENV.copy()
        for k in ("TERM","TERMINFO","TERMINFO_DIRS","COLORTERM","TERM_PROGRAM","TERM_PROGRAM_VERSION"):
            if k in os.environ: env[k]=os.environ[k]
        cmd=e.TM+["attach-session","-E",*flags,"-t","="+i["target"]]
        # Let tmux and the harness talk directly to Ghostty, without a relay or screen emulation.
        code=subprocess.run(cmd,env=env).returncode
        if code!=42: break
        if take or i["manual"]: e.handoff(key,False)
        take=not take
    return key

def rows():
    result=[]
    for i in e.listing(True):
        k=i["kind"]
        state,c=STATES[i["state"]]
        folder=Path(i["cwd"]).name
        first=paint("● ",c)+paint(i["title"],252,True)
        second="  "+paint(NAMES[k],PALETTE[k])+"  "+paint(state,c)+"  "+paint(folder,243)
        result.append(i["id"]+"\t"+first+"\n"+second)
    for k in NAMES:
        result.append("+"+k+"\t"+paint("＋ ",PALETTE[k])+paint(NAMES[k],PALETTE[k],True)+paint("   新建",243))
    return result

def render_preview(key):
    if not key: return
    if key.startswith("+"):
        kind=key[1:]
        print(" "+paint(NAMES[kind],PALETTE[kind],True)+"    "+paint("新会话",246))
        print("\n "+paint("目录   ",244)+shortpath(os.getcwd()))
        print("\n "+paint("Enter",115,True)+"  启动并接管    "+paint("h",115,True)+"  恢复历史")
        print("\n "+paint("进入原生会话后",248))
        print(" "+paint("Ctrl+] ",115)+"返回列表，进程和草稿保留")
        print(" "+paint("F2     ",115)+"切换只读与人工输入")
        print("\n "+paint("在任意能运行本地命令的 AI 中发送",248))
        print(" "+paint("“用 Harness Deck 管理会话，… ”",254))
        print(" "+paint("主控创建的新会话会自动出现。",245))
        return
    i=e.load(key)
    p=e.panes().get(i["target"])
    print(" "+paint(NAMES[i["kind"]],PALETTE[i["kind"]],True)+"   "+safe(key))
    print(" "+paint(shortpath(i["cwd"]),245))
    if not p or p["dead"]:
        print("\n "+paint("原进程已结束。按 Enter 从历史恢复。",215));return
    print()
    # Retain SGR colours only. A read-only preview cannot send OSC or device commands.
    raw=e.capture(i,color=True)
    out=[]
    for line in raw.splitlines():
        clean=re.sub(r'\x1b(?!\[[0-9;:]*m)|[\x00-\x1a\x1c-\x1f\x7f-\x9f]', '',line)
        plain=re.sub(r'\x1b\[[0-9;:]*m','',clean).strip()
        if plain and not re.fullmatch('[─━═┃│╹▀ ]+',plain):
            out.append(' '+clean.strip()+'\033[0m')
    h=max(3,int(os.environ.get("FZF_PREVIEW_LINES",25))-4)
    print('\n'.join(out[-h:]))

def picker(lines,options):
    env={k:v for k,v in os.environ.items() if not k.startswith("FZF_")}
    env["HDECK_EXE"]=str(e.BASE/"hdeck")
    env["SHELL"]="/bin/sh"
    args=[FZF,'--ansi','--read0','--print0','--layout=reverse','--no-sort','--no-multi','--cycle',
          '--delimiter=\\t','--accept-nth=1','--with-nth=2..','--pointer=▌','--info=hidden',
          '--color=fg+:-1,bg+:-1,hl:115,hl+:115,pointer:115,prompt:115,header:248,footer:248,border:240,label:115,preview-border:240',
          '--with-shell=/bin/sh -c',*options]
    output=subprocess.run(args,input=('\0'.join(lines)+'\0').encode(),env=env,stdout=subprocess.PIPE)
    if output.returncode in (1,130,-2):return []
    if output.returncode:raise e.Problem("fzf 无法打开，退出码 "+str(output.returncode))
    return output.stdout.decode().rstrip('\0').split('\0')

def choose_kind(prompt):
    result=picker([k+'\t'+paint('●  '+v,PALETTE[k],True) for k,v in NAMES.items()],
                  ['--no-input','--header='+prompt,'--gap=1','--footer=↑ ↓ 选择    Enter 确认    Esc 返回','--padding=1,2'])
    return result[-1] if result else ''

def confirm(question,yes):
    result=picker(["no\t取消","yes\t"+paint(yes,215)],['--header='+safe(question),'--no-input','--padding=1,2'])
    return result==["yes"]

def start(kind,cwd,ident='',title=''):
    i=e.create(kind,cwd=cwd,resume=ident,title=title)
    return attach(i["id"],True)

def recall(kind,cwd):
    records=native.history(kind,cwd,80)
    if not records:raise e.Problem(NAMES[kind]+" 在此目录没有历史，可用 hdeck new --resume 指定 ID")
    options=[j["id"]+"\t"+paint(time.strftime("%m-%d %H:%M",time.localtime(j["updated"])),244)+"   "+safe(j["title"]) for j in records]
    choice=picker(options,['--prompt=搜索  ','--header='+NAMES[kind]+'   '+shortpath(cwd),'--header-first',
                '--footer=Enter 恢复原生记录    Esc 返回','--padding=1,2'])
    if not choice:return ""
    for i in e.items():
        if i["kind"]==kind and native.identify(i)["native"]==choice[0]:
            found=e.panes().get(i["target"])
            if found and not found["dead"]:return attach(i["id"],False)
    return start(kind,cwd,choice[0],next((x["title"][:32] for x in records if x["id"]==choice[0]),""))

def menu():
    tty()
    keys={"t":"take","r":"release","n":"new","h":"history","e":"rename","d":"close","/":"find"}
    labels=["t 接管","r 交还","e 改名","d 结束","n 新建","h 历史","/ 搜索","q 退出"]
    click="case \"$FZF_CLICK_FOOTER_WORD\" in t|接管) echo 'print(take)+accept';; r|交还) echo 'print(release)+accept';; e|改名) echo 'print(rename)+accept';; d|结束) echo 'print(close)+accept';; n|新建) echo 'print(new)+accept';; h|历史) echo 'print(history)+accept';; /|搜索) echo 'print(find)+accept';; q|退出) echo abort;; esac"
    last=note=""
    searching=False
    while True:
        data=rows()
        pos=next((n+1 for n,row in enumerate(data) if row.partition('\t')[0]==last),1)
        opts=['--padding=1,1','--gap=1','--gap-line=','--marker-multi-line=   ','--track','--id-nth=1',
              '--header='+(' '+paint('Harness Deck',115,True)+'  '+paint('·  '+str(len(data)-4)+' 个会话',245)+'\n '+paint(note or ('Enter 打开    ↑ ↓ 选择    Esc 返回' if searching else 'Enter 查看  ·  双击打开'),222 if note else 245)),
              '--header-first','--header-border=bottom','--footer-border=top',
              '--preview="$HDECK_EXE" _preview {1}','--preview-window=right:60%:border-left:nowrap:<48(down:48%:border-top)',
              '--bind=load:pos('+str(pos)+')+unbind(load)',
              '--bind=every(1.6):reload-sync("$HDECK_EXE" _rows)+refresh-preview']
        if searching:
            opts+=['--prompt=搜索  ','--footer=输入名称筛选    Esc 返回']
        else:
            opts+=['--no-input','--footer= '+'   '.join(labels[:4])+'\n '+'   '.join(labels[4:]),
                   '--bind=q:abort,'+','.join(k+':print('+a+')+accept' for k,a in keys.items()),
                   '--bind=click-footer:transform:'+click]
        choice=picker(data,opts)
        note=""
        if not choice:
            if searching: searching=False;continue
            return
        searching=False
        key=choice[-1]
        op=choice[0] if len(choice)>1 else "open"
        last=key
        try:
            if op=="find": searching=True;continue
            if op=="new":
                k=choose_kind("新建会话    "+shortpath(os.getcwd()))
                if k:last=start(k,os.getcwd())
                continue
            if op=="history":
                k=key[1:] if key.startswith("+") else choose_kind("恢复历史    "+shortpath(os.getcwd()))
                if k:last=recall(k,os.getcwd()) or key
                continue
            if key.startswith("+"):
                if op in ("open","take"):last=start(key[1:],os.getcwd())
                continue
            i=e.load(key)
            if op=="release":
                e.handoff(key,False)
                note="已交还 "+key
            elif op=="close":
                if confirm("结束 "+i["title"]+" 的进程？原生历史会保留。","结束并移除"):
                    e.remove(key)
            elif op=="rename":
                print("当前名称  "+safe(i["title"]))
                title=input("新名称（留空取消） › ").strip()
                if title:
                    with e.locked():
                        i=e.load(key);i["title"]=safe(title)[:90]
                        if i["target"] in e.panes():e.label(i)
                        e.save(i)
            else:
                p=e.panes().get(i["target"])
                if p and not p["dead"]:last=attach(key,op=="take")
                else:
                    ident=native.identify(i)["native"]
                    if ident and confirm("恢复 "+i["title"]+" ？","打开原生历史"):last=start(i["kind"],i["cwd"],ident,i["title"])
                    elif not ident:last=recall(i["kind"],i["cwd"]) or key
        except (e.Problem,OSError,ValueError,sqlite3.Error,subprocess.SubprocessError) as ex:
            note=str(ex)
        except KeyboardInterrupt: pass
