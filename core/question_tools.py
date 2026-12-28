"""Process-local native integration for delegated interactive clients."""
import json
import os
import shlex
import sys

import engine as e
import questions


def launch_args(kind, key, target):
    args = ["-BE", str(e.BASE / "question_tools.py"), kind, e.SUITE, e.WORKSPACE, key, target]
    if kind == "claude":
        hook = dict(type="command", command=shlex.join([sys.executable, *args]), timeout=300)
        rule = dict(matcher="^AskUserQuestion$", hooks=[hook])
        return ["--settings", json.dumps({"hooks": {"PreToolUse": [rule]}}, ensure_ascii=False)]
    if kind == "codex":
        # Scoped to this CLI. Do not install a global server or change tool trust.
        config = "mcp_servers.hd_questions."
        return ["-c", config + "command=" + json.dumps(sys.executable, ensure_ascii=False),
                "-c", config + "args=" + json.dumps(args, ensure_ascii=False)]
    return []


def current(key, target, kind):
    i = e.load(key)
    if i["kind"] != kind or i["target"] != target or not i.get("relay"):
        raise e.Problem("当前任务未启用主控问答")
    return i["relay"]["token"]


def claude(key, target, event):
    if (event.get("hook_event_name") != "PreToolUse" or event.get("tool_name") != "AskUserQuestion"
            or not event.get("session_id")):
        return {}
    token = current(key, target, "claude")
    fields = []
    for n, q in enumerate(event["tool_input"]["questions"], 1):
        if q.get("isSecret"):
            return {}
        options = q.get("options", [])
        f = questions._field(q["question"], [opt["label"] for opt in options])
        f.update(key=str(n), multiple=bool(q.get("multiSelect")),
                 descriptions=[opt.get("description", "") for opt in options])
        fields.append(f)
    if not fields:
        return {}
    result = questions.ask(key, token, fields=fields, source="claude", timeout=270,
                           session=event["session_id"])
    # Return the answer to the model instead of opening a second question UI.
    # Never grant a permission. On a timeout the model can resume the same request.
    message = ("主控已答复，按此继续执行原任务。" if result["status"] == "answered"
               else "已交主控，请用 resume 命令继续取答，不要重复提问。")
    return {"hookSpecificOutput": dict(hookEventName="PreToolUse", permissionDecision="deny",
                                        permissionDecisionReason=message + json.dumps(result, ensure_ascii=False))}


TOOL = dict(name="ask_controller",
            description="Ask the supervising agent for clarification. If pending, use the returned resume command. Never request credentials or tool approvals.",
            inputSchema=dict(type="object", additionalProperties=False, required=["question"],
                             properties=dict(question=dict(type="string"), context=dict(type="string"),
                                             options=dict(type="array", items=dict(type="string")),
                                             user_only=dict(type="boolean"))))


def rpc(key, target, request):
    """Minimal newline-delimited MCP stdio server for the private Codex invocation."""
    if "id" not in request:
        return
    reply = dict(jsonrpc="2.0", id=request["id"])
    method, params = request.get("method"), request.get("params", {})
    if method == "initialize":
        version = params.get("protocolVersion")
        if version not in ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"):
            version = "2025-11-25"
        reply["result"] = dict(protocolVersion=version, capabilities={"tools": {}},
                               serverInfo=dict(name="hd-questions", version="1"))
    elif method == "ping":
        reply["result"] = {}
    elif method == "tools/list":
        reply["result"] = {"tools": [TOOL]}
    elif method == "tools/call" and params.get("name") == TOOL["name"]:
        try:
            args = params["arguments"]
            token = current(key, target, "codex")
            answer = questions.ask(key, token, args["question"], args.get("options"),
                                   context=args.get("context", ""), user=bool(args.get("user_only")),
                                   source="codex")
            reply["result"] = dict(content=[dict(type="text", text=json.dumps(answer, ensure_ascii=False))])
        except (e.Problem, OSError, ValueError, KeyError, TypeError) as exc:
            reply["result"] = dict(isError=True, content=[dict(type="text", text=str(exc))])
    else:
        reply["error"] = dict(code=-32601, message="Unsupported method")
    return reply


if __name__ == "__main__":
    kind, suite, project, key, target = sys.argv[1:]
    if suite != e.SUITE:
        # App servers may be shared by multiple terminals and instances.
        os.environ["HDECK_INSTANCE"] = suite
        os.execv(sys.executable, [sys.executable, "-BE", *sys.argv])
    e.WORKSPACE = e.directory(project)
    e.init()
    if kind == "claude":
        try:
            output = claude(key, target, json.load(sys.stdin))
        except (e.Problem, OSError, ValueError, KeyError, TypeError, AttributeError):
            output = {}  # No matching delegation. Preserve the native question.
        print(json.dumps(output, ensure_ascii=False))
    elif kind == "codex":
        for line in sys.stdin:
            response = rpc(key, target, json.loads(line))
            if response is not None:
                print(json.dumps(response, ensure_ascii=False), flush=True)
