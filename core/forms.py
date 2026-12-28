"""OpenCode v2 pending forms. Only use the session-scoped form API."""
import hashlib
import json
import re
import shutil
import subprocess

import engine as e
import questions


def _api(item, *, form=None, answer=None, resource="form", timeout=4):
    exe = shutil.which("opencode", path=e.ENV["PATH"])
    if not exe:
        raise e.Problem("未找到 OpenCode，无法读取原生表单")
    args = [exe, "api", "session.form.reply" if form else f"session.{resource}.list",
            "--param", "sessionID=" + item["native"]]
    if form:
        args += ["--param", "formID=" + form, "--data", json.dumps({"answer": answer})]
    try:
        out = subprocess.run(args, env=e.ENV, cwd=item["cwd"], stdin=subprocess.DEVNULL,
                             capture_output=True, timeout=timeout, check=True)
        if not form:
            forms = json.loads(out.stdout)["data"]
            if isinstance(forms, list):
                return forms
            raise ValueError
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError):
        raise e.Problem("无法确认 OpenCode 表单状态，请重新检查原生会话") from None


def _parse(item, form):
    if not isinstance(form, dict) or form.get("sessionID") != item["native"]:
        raise e.Problem("OpenCode 表单不属于这个会话")
    ident = form.get("id")
    fields = form.get("fields")
    if not isinstance(ident, str) or not re.fullmatch(r"frm_[\w-]+", ident) or not isinstance(fields, list) or not fields:
        raise e.Problem("OpenCode 表单格式无法识别")
    # Never automate external links, hidden inputs, conditional fields or credentials.
    seen = set()
    for f in fields:
        if (not isinstance(f, dict) or f.get("type") not in ("string", "multiselect")
                or f.get("hidden") or f.get("when") or f.get("format") or f.get("secret")
                or not isinstance(f.get("key"), str) or not f["key"] or f["key"] in seen):
            raise e.Problem("特殊 OpenCode 表单需要在原窗口处理")
        seen.add(f["key"])
    # Bind even identical forms to the exact pane, conversation and input generation.
    data = [e.destination(item), item.get("turn"), form]
    qid = "form-" + hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()[:24]
    return dict(qid=qid, source="opencode", form=ident, fields=fields,
                context=form.get("title", ""), user_only=qid in item.get("deferred_forms", []))


def forms(item, *, manual=None):
    # One special form must not hide ordinary questions sent alongside it.
    result = []
    for form in _api(item):
        try:
            result.append(_parse(item, form))
        except e.Problem as exc:
            if manual is None:
                raise
            manual.append(dict(id=item["id"], kind=item["kind"], source="form", reason=str(exc)))
    return result


def reply_form(key, qid, value, from_user, defer):
    with e.locked():
        item, _ = questions.live(key)
        if item.get("kind") != "opencode" or not item.get("native"):
            raise e.Problem("无法确认原生对话")
    # Do not hold the shared input lock while waiting on the CLI.
    q = next((q for q in forms(item, manual=[]) if q["qid"] == qid), None)
    if not q:
        raise e.Problem("表单已处理或已更换")
    with e.locked():
        current, _ = questions.live(key)
        e.check_destination(current, e.destination(item))
        if current.get("turn") != item.get("turn") or current["native"] != item["native"]:
            raise e.Problem("表单所属对话或任务已更换")
        deferred = current.setdefault("deferred_forms", [])
        if defer:
            if qid not in deferred:
                deferred.append(qid)
                e.save(current)
            return dict(id=key, qid=qid, status="deferred")
        if qid in deferred and not from_user:
            raise e.Problem("请等用户明确答复后使用 --from-user")
    answer = questions.answers(q, value)
    if isinstance(answer, str):
        answer = {q["fields"][0]["key"]: answer}
    for field in q["fields"]:
        if (field["type"] == "multiselect") != isinstance(answer[field["key"]], list):
            raise e.Problem("多选字段请提供数组，单选请提供文字")
    # The server resolves by both IDs and rejects a second reply (HTTP 409).
    _api(item, form=q["form"], answer=answer)
    return dict(id=key, qid=qid, status="submitted")
