"""Structured questions for a live delegation. No terminal input or permission replies."""
import json
import math
import shlex
import time
import uuid

import engine as e


def command(*args):
    return shlex.join(["HDECK_INSTANCE=" + e.SUITE, str(e.BASE / "hdeck"), *args])


def briefing(item, message, token):
    """A shared app server may not inherit tmux's environment or the owner's cwd."""
    if message.lstrip().startswith("/"):
        raise e.Problem("请把原生命令与主控任务分开发送")
    ask = command("ask", "--project", e.WORKSPACE, "--json", item["id"], token)
    native = {"codex": "有 ask_controller 工具时优先用它，",
              "claude": "可用 AskUserQuestion 交给主控，",
              "opencode": "可用原生问题表单交给主控，"}.get(item["kind"], "")
    if not item.get("question_tool") and item["kind"] != "opencode":
        native = ""
    return e.clean(message + "\n\n[主控协作] 需要澄清时，" + native + "可运行 " + ask +
                   " '问题' 向主控提问，可重复加 --option '选项'，需要用户决定时用此命令加 --user。"
                   "避免直接弹窗问用户。返回 pending 时按 resume 命令继续取答，先做独立工作，取答前别结束任务。"
                   "提问工具不可用时在回复里直接问主控。登录和权限审批仍由用户在客户端处理，不要传凭据。")


def live(key, token=None):
    """Call only under engine.locked. Switches discard the entire old mailbox."""
    item = e.load(key)
    pane = e.getpane(item)
    item = e.refresh_session(item, pane, under_lock=True)
    if token is not None and item.get("relay", {}).get("token") != token:
        raise e.Problem("任务已更换或没有启用主控问答")
    return item, pane


def pending(item):
    return [q for q in item.get("relay", {}).get("requests", []) if "answer" not in q]


def pickup(key, token, qid):
    return command("ask", key, token, "--project", e.WORKSPACE, "--resume", qid, "--json")


def reminder(item, qids, token):
    """Carry only unclaimed replies across an explicit, revision-checked wake-up."""
    rows = item.get("relay", {}).get("requests", [])
    if not qids or pending(item) or sorted(qids) != sorted(q["qid"] for q in rows):
        raise e.Problem("待领取的答复已变，请重新查询问题")
    commands = [pickup(item["id"], token, q["qid"]) for q in rows]
    message = "主控已答复。请逐条运行以下命令取答，再继续原任务。\n" + "\n".join(commands)
    return briefing(item, message, token), rows


def _find(item, qid):
    for row in item.get("relay", {}).get("requests", []):
        if row["qid"] == qid:
            return row
    raise e.Problem("问题已失效或不属于当前任务")


def _field(text, options):
    if not isinstance(text, str) or not isinstance(options, list) or len(options) > 32:
        raise e.Problem("问题格式错误")
    if not all(isinstance(opt, str) for opt in options):
        raise e.Problem("选项必须是文字")
    return dict(question=e.clean(text), options=[e.clean(opt) for opt in options])


def ask(key, token, text=None, options=None, *, context="", user=False, resume=None,
        timeout=25, source="hd", fields=None, session=None):
    """The child waits outside the lock. A tool timeout does not lose a question."""
    if not math.isfinite(timeout) or not 0 <= timeout <= 3600:
        raise e.Problem("等待时间应为 0 到 3600 秒")
    with e.locked():
        item, _ = live(key, token)
        if session is not None and item.get("native") != session:
            raise e.Problem("提问来自其他原生会话")
        rows = item["relay"]["requests"]
        if resume:
            if text is not None or options or user or context:
                raise e.Problem("续取答复时请只指定问题 ID")
            q = _find(item, resume)
        else:
            if fields is None:
                fields = [_field(text, options or [])]
            if not isinstance(context, str):
                raise e.Problem("上下文必须是文字")
            if context:
                context = e.clean(context)
            # A retry after the shell was interrupted reuses even an unread answer.
            q = next((r for r in rows if r["fields"] == fields and r["context"] == context
                      and r["source"] == source and not (user and r.get("by") == "controller")), None)
            if q is None:
                if len(rows) >= 32:
                    raise e.Problem("当前任务待处理的问题过多")
                q = dict(qid=uuid.uuid4().hex[:20], fields=fields, context=context,
                         user_only=user, source=source)
                rows.append(q)
                e.save(item)
            elif user and not q["user_only"] and "answer" not in q:
                q["user_only"] = True
                e.save(item)
        qid = q["qid"]
    end = time.monotonic() + timeout
    while True:
        # Readers see atomic renames. Only taking an answer needs the write lock.
        current = e.load(key)
        q = _find(current, qid)
        if "answer" in q:
            with e.locked():
                item, _ = live(key, token)
                q = _find(item, qid)
                item["relay"]["requests"].remove(q)
                e.save(item)
                return dict(id=key, qid=qid, status="answered", answer=q["answer"], by=q["by"])
        remaining = end - time.monotonic()
        if remaining <= 0:
            return dict(id=key, qid=qid, status="pending", resume=pickup(key, token, qid))
        time.sleep(min(.35, remaining))


def _group(groups, item, q):
    # Never coalesce across different contexts, option order or decision makers.
    value = {k: q[k] for k in ("fields", "context", "user_only")}
    group = groups.setdefault(json.dumps(value, sort_keys=True), dict(value, requests=[]))
    group["requests"].append(dict(id=item["id"], kind=item["kind"],
                                  qid=q["qid"], source=q["source"]))


def collect(keys, user_only=False):
    """Group identical questions, preserving explicit destinations for fan-out."""
    groups, manual, errors, queued = {}, [], [], []
    panes = e.panes()
    for key in dict.fromkeys(keys or [i["id"] for i in e.items()]):
        try:
            i = e.link_pending(e.load(key))
            pane = panes.get(i["target"])
            if not pane or pane["dead"]:
                if keys:
                    errors.append(dict(id=key, error="会话已结束"))
                continue
            i = e.refresh_session(i, pane)
            requests = pending(i)
            for q in i.get("relay", {}).get("requests", []):
                if "answer" in q:
                    queued.append(dict(id=key, qid=q["qid"], by=q["by"]))
            if i["kind"] == "opencode" and i.get("native"):
                from forms import forms
                try:
                    requests.extend(forms(i, manual=manual))
                except e.Problem as exc:
                    errors.append(dict(id=key, error=str(exc)))
            if not requests and not any(row["id"] == key for row in manual):
                state, source = e.classify(i, pane, e.capture(i, join=True))
                if state == "attention":
                    manual.append(dict(id=key, kind=i["kind"], source=source))
            for q in requests:
                if not user_only or q["user_only"]:
                    _group(groups, i, q)
        except (e.Problem, OSError) as exc:
            errors.append(dict(id=key, error=str(exc)))
    return dict(questions=list(groups.values()), manual=manual, queued=queued, errors=errors)


def _validate(value):
    if isinstance(value, str):
        return e.clean(value)
    if isinstance(value, list) and value and all(isinstance(v, str) for v in value):
        return [e.clean(v) for v in value]
    raise e.Problem("请提供非空文字或多选答案")


def answers(q, value):
    if len(q["fields"]) == 1 and isinstance(value, str):
        if q["fields"][0].get("multiple"):
            raise e.Problem("多选问题需要按 key 提供选项数组")
        return e.clean(value)
    if not isinstance(value, dict):
        raise e.Problem("多字段答复需要按 key 提供 JSON 对象")
    keys = {field.get("key", "answer") for field in q["fields"]}
    if set(value) != keys:
        raise e.Problem("答复的字段与问题不一致")
    for field in q["fields"]:
        if "multiple" in field and field["multiple"] != isinstance(value[field["key"]], list):
            raise e.Problem("多选字段请提供数组，单选请提供文字")
    return {k: _validate(v) for k, v in value.items()}


def reply(key, qid, value, *, from_user=False, defer=False):
    """Route by immutable request id, never by a group index or public name alone."""
    if qid.startswith("form-"):
        from forms import reply_form
        return reply_form(key, qid, value, from_user, defer)
    with e.locked():
        item, _ = live(key)
        q = _find(item, qid)
        if "answer" in q:
            raise e.Problem("问题已经答复")
        if defer:
            q["user_only"] = True
        else:
            if q["user_only"] and not from_user:
                raise e.Problem("请等用户明确答复后使用 --from-user")
            q.update(answer=answers(q, value), by="user" if from_user else "controller")
        e.save(item)
    return dict(id=key, qid=qid, status="deferred" if defer else "queued")


def batch(rows, *, from_user=False, defer=False):
    """Validate routing before sending. Report races and failures per recipient."""
    if not isinstance(rows, list) or not rows:
        raise e.Problem("请提供非空 JSON 数组")
    jobs = {}
    for row in rows:
        if not isinstance(row, dict) or (not defer and "answer" not in row):
            raise e.Problem("每条答复需要指定问题和 answer")
        requests = row.get("requests", [row])
        if not isinstance(requests, list) or not requests:
            raise e.Problem("缺少答复目标")
        for req in requests:
            if not isinstance(req, dict) or not all(isinstance(req.get(k), str) for k in ("id", "qid")):
                raise e.Problem("每个目标都需要 id 和 qid")
            target = e.validate(req["id"]), e.validate(req["qid"])
            if target in jobs:
                raise e.Problem("同一批次不能重复答复同一问题")
            jobs[target] = row.get("answer")
    results = []
    for (key, qid), value in jobs.items():
        try:
            results.append(reply(key, qid, value, from_user=from_user, defer=defer))
        except (e.Problem, OSError) as exc:
            results.append(dict(id=key, qid=qid, error=str(exc)))
    return results
