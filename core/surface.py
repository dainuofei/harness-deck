"""Recognize actionable parts of native TUIs. Unknown layouts remain readable."""
import re

RULE = re.compile(r"[─━═▔▀╹┃│╭╯╰╮ ]*")
OPTION = re.compile(r"^\s*(?:[┃│]\s*)?([›❯>])?\s*(\d{1,3})[.)]\s+(.+?)\s*$")
BOX = re.compile(r"^\[([ xX✓✔])\]\s*")
WRITE_IN = re.compile(r"^(?:other|type (?:something else|your own answer)|write.in|其他|自定义)(?:\W.*)?$", re.I)
APPROVAL = re.compile(
    r"(?i)^(?:permission (?:required|request)|do you (?:want to (?:allow|proceed)|trust)|"
    r"trust (?:the |this )?(?:directory|folder)|allow (?:once|always|this|execution)|"
    r"yes,? (?:allow|proceed|and don.t ask)|approve\b|grant permission|"
    r"sign in (?:with|to)|log in (?:with|to)|enter (?:your )?(?:password|api key|verification code)|"
    r"是否(?:信任|允许|授权|确认执行)|允许本次|始终允许|确认执行|输入(?:密码|验证码))")
FAILURES = (
    ("rate_limit", r"rate.?limit|too many requests|\b429\b|请求过于频繁"),
    ("quota", r"quota|insufficient (?:credit|balance)|billing limit|额度不足"),
    ("context", r"context (?:window|length|limit)|prompt (?:is )?too long|上下文.*(?:超|满)"),
    ("network", r"connection (?:failed|closed|reset|refused)|timed? ?out|network error|disconnected|网络错误"),
    ("provider", r"api error|provider error|server error|\b5\d\d\b"),
)


def content(s):
    return s.strip().lstrip("┃│").strip()


def visible(lines):
    return [content(s) for s in lines if not RULE.fullmatch(s) and not re.fullmatch(r'[ \u2800-\u28ff]+', s)]


def problem(text, state):
    """Text can explain an error, but never establish a successful turn or permit retry."""
    for s in reversed(visible(text.splitlines())[-10:]):
        if state != "error" and not re.match(r"(?i)^(?:[✗✖⚠⎿!●•×]\s*)?(?:error\b|api error|failed\b|reconnecting|retrying|unexpected status|network error|rate limit|connection (?:failed|reset)|context (?:window|limit).*(?:full|exceed))",s):
            continue
        for name, pattern in FAILURES:
            if re.search(pattern, s, re.I):
                return name, s[:200]
    return ("error", "") if state == "error" else (None, "")


def option_label(s):
    s = re.split(r" {2,}|\s+·\s+|[：（]|: ", s.strip())[0]
    return re.sub(r"(?:\s*(?:\((?:current|recommended|default)\)|✔|✓))+\s*$", "", s, flags=re.I).strip()


def selected_by_style(info, rows):
    # OpenCode paints the active label with the same accent as the left border.
    if info["kind"] != "opencode":
        return None
    active = []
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
    return active[0] if len(active)==1 else None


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
    if kind=="codex" and info["request"]=="form" and "⇧← to answer" in clean:
        index=max((n for n,s in enumerate(clean) if s.startswith("? ") and not re.match(r"\? \d+ questions?",s)),default=-1)
        labels=[]
        for s in clean[index+1:]:
            if not s: continue
            if not s.startswith("• ") or s.startswith("• Working"): break
            labels.append(s[2:].strip())
        return dict(view="question", queued=True, question=clean[index][2:] if index>=0 else "",
                    options=labels if index>=0 else [])
    boundary = -1
    menu = ""
    for j,s in enumerate(clean):
        if not s: continue
        if ((kind=="claude" and s.startswith("Ask ·")) or
            (kind=="agy" and re.match(r"Question \d+/\d+",s)) or
            (kind=="opencode" and s=="Questions" and info["request"]=="form")):
            boundary,menu=j,"question"
        elif re.fullmatch(r"(?i)(?:select|switch|choose) (?:a )?(?:model(?: and effort)?|(?:reasoning )?effort|model variant|agent|session)(?:\s+esc)?",s):
            boundary,menu=j,"menu"
    action = bool(re.search(r"enter (?:to )?(?:select|submit|save|confirm|toggle)|[←↑]/[→↓] (?:to )?navigate|space (?:to )?(?:toggle|select)",foot))
    if kind=="codex" and info["request"]=="form" and action and "⇧→ main prompt" in foot:
        menu="question"
        boundary=max((j for j,s in enumerate(clean) if "Working (" in s or s=="• Queued follow-up inputs"),default=-1)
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
