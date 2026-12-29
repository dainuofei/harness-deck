"""Recognize actionable parts of native TUIs. Unknown layouts remain readable."""
import re

import preview

RULE = re.compile(r"[─━═▔▀╹┃│╭╯╰╮ ]*")
OPTION = re.compile(r"^\s*(?:[┃│]\s*)?([›❯>])?\s*(\d{1,3})[.)]\s+(.+?)\s*$")
BOX = re.compile(r"^\[([ xX✓✔])\]\s*")
# Only the trailing, client-supplied row opens the write-in editor.
# Ordinary labels (even "Other" in a menu) are arbitrary user data.
WRITE_IN = {"codex":"Other", "claude":"Type something else",
            "opencode":"Type your own answer", "agy":"Write-in..."}
APPROVAL = re.compile(
    r"(?i)^(?:permission (?:required|request)|do you (?:want to (?:allow|proceed)|trust)|"
    r"trust (?:the |this )?(?:directory|folder)|allow (?:once|always|this|execution)|"
    r"yes,? (?:allow|proceed|and don.t ask)|approve\b|grant permission|"
    r"sign in (?:with|to)|log in (?:with|to)|enter (?:your )?(?:password|api key|verification code)|"
    r"是否(?:信任|允许|授权|确认执行)|允许本次|始终允许|确认执行|输入(?:密码|验证码))")
RETRY = re.compile(r"^(?:⚠ (?:Retrying in [^·]{1,20}|Retry due)|"
                   r"[·✢✳✶✻✽*] .+ · retrying in [^·]{1,20}) · attempt (\d{1,6})(?: ·|/\d+$)",re.I)
FAILURES = (
    ("configuration",r"^⚠ failed to construct executor: "),
    ("rate_limit", r"rate.?limit|too many requests|\b429\b|请求过于频繁"),
    ("quota", r"quota|insufficient (?:credit|balance)|billing limit|额度不足"),
    ("context", r"context (?:window|length|limit)|prompt (?:is )?too long|上下文.*(?:超|满)"),
    ("network", r"connection (?:failed|closed|reset|refused)|ECONNRESET|ETIMEDOUT|timed? ?out|network error|disconnected|网络错误"),
    ("provider", r"api error|provider error|server error|\b5\d\d\b"),
)


def content(s):
    return s.strip().lstrip("┃│").strip()


def visible(lines):
    return [content(s) for s in lines if not RULE.fullmatch(s) and not re.fullmatch(r'[ \u2800-\u28ff]+', s)]


def startup_panel(kind, text, cursor_visible):
    """Match a bounded launch screen, never a sentence in chat or a draft."""
    if cursor_visible is not False: return None
    lines=visible(text.splitlines())[-14:]
    if kind=="agy" and lines and re.fullmatch(r"[\u2800-\u28ff ]*Signing in(?:…|\.\.\.)",lines[-1]):
        return "starting"
    if kind not in ("claude","agy") or len(lines)<4: return None
    header="Trust this folder?" if kind=="claude" else "Do you trust the contents of this project?"
    if header not in lines: return None
    choices=lines[lines.index(header)+1:]
    labels={s.lstrip("❯> ") for s in choices}
    if ({"Yes, I trust this folder","No, exit"} <= labels
            and any(s.startswith(("❯ ","> ")) for s in choices)
            and any(re.search(r"enter (?:to )?confirm",s,re.I) for s in choices[-2:])):
        return "approval"
    return None


def agy_failure(text):
    """Only the native warning + error ID at the last empty composer."""
    lines=[s.rstrip() for s in text.splitlines() if not RULE.fullmatch(s)]
    if lines and lines[-1].startswith("? for shortcuts"): lines.pop()
    if lines and lines[-1]==">": lines.pop()
    if len(lines)>=2 and re.fullmatch(r"Error ID: [0-9a-f-]{32,}",lines[-1]):
        return next((s for s in lines[-4:-1] if s.startswith("⚠ failed to construct executor: ")),None)


def problem(text, state):
    """Text can explain an error, but never establish a successful turn or permit retry."""
    if state=="error" and (failure:=agy_failure(text)): return "configuration",failure
    for s in reversed(visible(text.splitlines())[-10:]):
        retry=RETRY.match(s)
        if retry and state!="busy": continue
        if not retry and state != "error" and not re.match(r"(?i)^(?:[✗✖⚠⎿!●•×]\s*)?(?:error\b|api error|failed\b|reconnecting|retrying|unexpected status|network error|rate limit|connection (?:failed|reset)|context (?:window|limit).*(?:full|exceed))",s):
            continue
        for name, pattern in FAILURES:
            if re.search(pattern, s, re.I):
                return name, s[:200]
        if retry: return "provider",s[:200]
    return ("error", "") if state == "error" else (None, "")


def option_label(s):
    s = re.split(r" {2,}|\s+·\s+|[：（]|: ", s.strip())[0]
    return re.sub(r"(?:\s*(?:\((?:current|recommended|default)\)|✔|✓))+\s*$", "", s, flags=re.I).strip()


def selected_by_style(info, rows):
    # Older OpenCode uses the border colour. In 2.6 the active number
    # and its label share an accent while inactive numbers are dimmer.
    if info["kind"] != "opencode":
        return None
    active = []
    paired = []
    focused = None
    cursor = info["cursor"]
    for n, number in rows:
        styles = [(x,s) for y,x,s in info["styles"] if y == n]
        line = info["text"].split("\n")[n]
        if "┃" not in line:
            continue
        by_x = dict(styles)
        border = by_x.get(line.index("┃"))
        start = line.find(str(number)+".")
        if border and start >= 0 and by_x.get(start) == border:
            active.append(number)
        option=OPTION.match(line)
        if option and start>=0 and info.get("request")=="form" and by_x.get(start):
            box=BOX.match(option[3])
            label=option.start(3)+(box.end() if box else 0)
            if by_x[start]==by_x.get(label): paired.append(number)
            # OpenCode 2.6 dims the placeholder when Enter opens the editor.
            # Its visible insertion point then replaces the label accent.
            if (not box and option[3]=="Type your own answer" and cursor["visible"]
                    and (cursor["y"],cursor["x"])==(n,label)):
                focused=number
    if focused is not None:
        return focused if set(active+paired)<={focused} else None
    if not active and len(rows)>1 and len(paired)==1: return paired[0]
    return active[0] if len(active)==1 else None


def command_line(info,lines):
    cursor=info["cursor"]
    y=cursor["y"]
    if not cursor["visible"] or not 0<=y<len(lines): return None
    prompt=re.fullmatch(r"\s*[┃│›»❯>]\s+(/[\w-]*)",lines[y])
    if not prompt: return None
    slug=prompt[1]
    kind=info["kind"]
    leader={"codex":"›","claude":"❯","agy":">","opencode":"┃"}[kind]
    # OpenCode draws data from the underlying view outside the menu.
    nearby=lines[y+1:y+9] if kind=="agy" else lines[max(0,y-14):y]
    found=[m[1] for s in nearby if (m:=re.match(r"\s*"+leader+r"\s+(/[\w-]+)\s{2,}",s))]
    return dict(view="commands",command=slug,highlight=found[0] if found else None)


def overlay(info,lines):
    """The transparent palette can show transcript text even between title words."""
    x=info["cursor"]["x"]
    y=info["cursor"]["y"]
    # In OpenCode 2.6 the search field itself is the title. The variant
    # selector has no search field and hides the native cursor.
    searching=info["cursor"]["visible"]
    styles={(row,col):style for row,col,style in info["styles"]}
    if not searching:
        # The read-only status dialog is centered, with the underlying chat
        # visible on both sides. Its title starts one cell left of a picker.
        left=info.get("cols",0)//2-30
        for j,line in enumerate(lines):
            if ("Status" in line and all((j,left+offset) in styles for offset in (0,3,54,60))
                    and re.search(r"\bStatus +esc\b",line)):
                return dict(view="menu",question="Status")
        x=info.get("cols",0)//2-26
        y=next((j for j,line in enumerate(lines) if "Select variant" in line and (j,x) in styles),-1)
    if not 0<=y<len(lines) or x<3: return None
    def cells(row,bold=False,left=0):
        col=0
        label=[]
        style=""
        for c,w in preview.glyphs(lines[row]):
            # Centering at ceil(cols/2) leaves one fewer cell on the
            # right on odd widths. The picker itself is still 52 cells.
            if col>=min(info.get("cols",x+52),x+52): break
            style=styles.get((row,col),style)
            if col>=x-left:
                label.append(c if not bold or style.endswith(";1") else " ")
            col+=w
        return "".join(label).strip()
    title=cells(y)
    current=((y,x-4) in styles and (y,x) in styles and re.fullmatch(
        r"Search (?:commands|models|agents|sessions|queued prompts)\s+esc" if searching else r"Select variant\s+esc",title))
    if current:
        title=title.removesuffix("esc").rstrip()
        start=y+2
    else:
        y-=2
        if not searching or y<0 or not styles.get((y,x),"").endswith(";1"): return None
        title=cells(y,True)
        if not cells(y).endswith("esc") or not re.fullmatch(
                r"Select model(?: variant)?|Select variant|Select agent|Switch agent|Commands|Switch session",title,re.I):
            return None
        start=y+4
    out=dict(view="menu",question=title)
    if title=="Search queued prompts": out["queue_menu"]=True
    if title.lower() in ("commands","switch session","search commands","search sessions"): return out
    options=[]
    selected=[]
    for row in range(start,len(lines)):
        if current and (row,x-4) not in styles: break
        style=styles.get((row,x))
        if not style: continue
        active=(cells(row,left=4).startswith("┃") if current else
                (row,x-3) in styles and (row,x+55) in styles)
        if not active and style.endswith(";1"): continue
        label=cells(row)
        if "ctrl+" in label: break
        name=label.split("  ")[0]
        if title=="Search agents": name=name.split(" ")[0]
        if not name: continue
        options.append(name)
        if active: selected.append(len(options))
    if len(selected)==1: out.update(first=1,selected=selected[0],options=options)
    return out


def panel(info):
    """Only treat bounded native menus as choices. Never execute transcript prose."""
    lines = info["text"].split("\n")
    kind = info["kind"]
    clean = [content(s) for s in lines]
    tail = visible(lines)[-16:]
    foot = " ".join(tail[-4:]).lower()
    attention = info["state"]=="attention"
    if info["request"]=="permission" or (attention and any(APPROVAL.match(s) for s in tail)):
        return dict(view="approval")
    if (kind=="claude" and not info["cursor"]["visible"] and "←/→ to switch" in foot
            and "esc to close" in foot and any(re.match(r"Settings +Status +Config +Usage\b",s) for s in clean)):
        return dict(view="menu",question="Settings")
    if ("esc close" in foot and not info["cursor"]["visible"]
            and (kind=="agy" and "└ Context Usage" in clean or kind=="codex" and "usage settings" in foot)):
        return dict(view="menu",question="Context")
    if not attention:
        command=command_line(info,lines)
        if command: return command
    if kind=="opencode" and not info["request"]:
        palette=overlay(info,lines)
        if palette: return palette
    if kind=="codex" and info["request"]=="form" and "⇧← to answer" in clean:
        count=next((int(m[1]) for line in reversed(clean) if (m:=re.match(r"\? (\d+) questions?",line))),1)
        titles=[n for n,s in enumerate(clean) if s.startswith("? ") and not re.match(r"\? \d+ questions?",s)]
        index=titles[-count] if count and len(titles)>=count else -1
        labels=[]
        for s in clean[index+1:]:
            if not s: continue
            if not s.startswith("• ") or s.startswith("• Working"): break
            labels.append(s[2:].strip())
        return dict(view="question", queued=True, question=clean[index][2:] if index>=0 else "",
                    options=labels if index>=0 else [])
    if kind in ("claude","agy") and not info["cursor"]["visible"]:
        # Agy grows its transcript downwards, leaving unused terminal rows
        # below the panel until the first page of output fills up.
        for j in range(len(lines)-2,-1,-1):
            marker=re.search("[▲◉]",lines[j])
            if not marker or not any(s in ("Set Effort","Effort") for s in clean[max(0,j-3):j]): continue
            opts=list(re.finditer(r"\b(?:low|medium|high|xhigh|max|ultra)\b",lines[j+1],re.I))
            active=[n for n,m in enumerate(opts,1) if m.start()<=marker.start()<m.end()]
            if len(active)==1 and "enter" in foot and "←/→" in foot:
                return dict(view="menu",question="Effort",first=1,selected=active[0],
                            options=[m[0] for m in opts],horizontal=True)
    boundary = -1
    menu = ""
    for j,s in enumerate(clean):
        if not s: continue
        if ((kind=="claude" and (s.startswith("Ask ·") or s.startswith("Ask  ") and "Submit" in s)) or
            (kind=="agy" and re.match(r"Question \d+/\d+",s)) or
            (kind=="opencode" and s=="Questions" and info["request"]=="form")):
            boundary,menu=j,"question"
        elif (kind=="codex" and attention and not info["cursor"]["visible"]
              and s=="Where should the new conversation run?" and "enter select · esc back" in foot):
            boundary,menu=j,"menu"
        elif re.fullmatch(r"(?i)(?:select|switch|choose) (?:a )?(?:model(?: and effort)?|reasoning level for .+|(?:reasoning )?effort|model variant|agent|session)(?:\s+esc)?",s):
            boundary,menu=j,"menu"
    action = bool(re.search(r"enter (?:to )?(?:select|submit|save|confirm|toggle)|[←↑]/[→↓] (?:to )?navigate|space (?:to )?(?:toggle|select)",foot))
    if (kind=="codex" and action and "⇧→ main prompt" in foot
            and (info["request"]=="form" or ("• Queued follow-up inputs" in clean and "⌃] skip" in foot))):
        attention=True
        menu="question"
        boundary=max((j for j,s in enumerate(clean) if "Working (" in s or s=="• Queued follow-up inputs"),default=-1)
    if menu=="menu" and not attention and info["cursor"]["visible"]:
        menu=""
    if menu=="question" and not attention:
        menu=""
    if menu and (action or (kind=="opencode" and menu=="menu" and clean[boundary].endswith("esc"))):
        matches = [(j,OPTION.match(lines[j])) for j in range(boundary+1,len(lines))]
        numbered=[(j,int(m[2]),m[3],m[1]) for j,m in matches if m]
        if numbered:
            # A transcript can contain numbered lines above an active panel.
            starts=[j for j,(_,num,_,_) in enumerate(numbered) if num==1]
            if starts: numbered=numbered[starts[-1]:]
            nums=[num for _,num,_,_ in numbered]
            active=[num for _,num,_,mark in numbered if mark]
            selected=active[0] if len(active)==1 else selected_by_style(info,[(n,num) for n,num,_,_ in numbered])
            opts=[s for _,_,s,_ in numbered]
            if any(APPROVAL.match(s) for s in opts):
                return dict(view="approval")
            head=visible(lines[max(boundary,0):numbered[0][0]])
            question = (head[-1] if head else "") if menu=="question" else clean[boundary]
            if kind=="agy": question=re.sub(r"^Question \d+/\d+:\s*", "", question)
            boxes=[BOX.match(s) for s in opts]
            multi=menu=="question" and any(boxes)
            out=dict(view=menu,question=question,options=[BOX.sub("",s) for s in opts],first=nums[0],selected=selected,multi=multi)
            if menu=="question" and out["options"][-1]==WRITE_IN.get(kind):
                forms=info.get("_forms")
                if not forms or ((nums[-1]-1,True) in forms and (nums[-1],False) not in forms):
                    out["custom"]=nums[-1]
            if kind=="claude" and opts==["Submit answers","Cancel"] and "Submit" in clean[boundary]:
                out.update(question="Submit",submit=True)
            if multi:
                out["checked"]=[n for n,b in zip(nums,boxes) if b and b[1]!=" "]
                if kind=="claude" and any(re.fullmatch("❯ +Submit",s) for s in tail[-3:]):
                    out["submit"]=True
            if nums!=list(range(nums[0],nums[0]+len(nums))): out["selected"]=None
            return out
        if kind=="agy" and menu=="menu" and "Search:" in clean:
            start=clean.index("Search:")+1
            opts=[]
            selected=None
            for s in clean[start:]:
                if s.startswith(("Effort","Keyboard:")): break
                if not s or RULE.fullmatch(s): continue
                opts.append(s.removeprefix("> "))
                if s.startswith("> "): selected=len(opts)
            return dict(view="menu",question=clean[boundary],options=opts,first=1,selected=selected)
        if kind=="opencode" and menu=="question" and "enter submit" in foot and "⇆ tab" in foot:
            return dict(view=menu,question="Submit",submit=True)
        return dict(view=menu,question=clean[boundary] if boundary>=0 else "")
    if attention and any(APPROVAL.match(s.lstrip("❯›> ")) for s in tail):
        return dict(view="approval")
    return dict(view="attention" if attention else "terminal")


def status_lines(info):
    """Surface only metadata actually displayed by the harness."""
    lines=visible(info["text"].splitlines())
    kind=info["kind"]
    patterns={
        "codex":r"(?i)^(?:gpt-|o[1-9]|[\w.-]+/[\w.-]+).+ · |^\d+% (?:context|left)",
        "claude":r"(?i)^(?:● .*effort|.* with .* effort · |[⏵⏸].*(?:shift\+tab|agents))",
        "opencode":r"(?i)^(?:build|plan|explore|general) · ",
        "agy":r"(?i)(?:^|  )(?:plan|fast|planning|normal) · ",
    }
    return [s[:136] for s in (lines[:3]+lines[-5:]) if re.search(patterns[kind],s)][-2:]


def context(info):
    """Extract only a native usage readout. Percent can mean remaining or used."""
    pattern={
        "codex":r"Context window:\s*(?:\[[█░ ]+\]\s*)?([0-9.]+% left[^\n]*)",
        "opencode":r"([\d.]+[kKmM]? \([\d.]+%\))(?: +· +[\d.]+% cache)? +ctrl\+p commands",
        "claude":r"([\d.]+[kKmM]?/[\d.]+[kKmM]? tokens \([\d.]+%\))",
        "agy":r"([\d.]+[kKmM]?/[\d.]+[kKmM]? tokens \([\d.]+%\))",
    }
    matches=re.findall(pattern[info["kind"]],info["text"])
    return matches[-1].strip() if matches else None
