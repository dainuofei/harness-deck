"""Question routing with fake clients, real CLI processes and a disposable tmux."""
import contextlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import uuid

if "engine" not in sys.modules:
    os.environ["HDECK_INSTANCE"] = "test-" + uuid.uuid4().hex[:12]
CORE = Path(__file__).resolve().parents[1] / "core"
sys.path.insert(0, str(CORE))
import engine as e
import forms
import question_tools
import questions


class Relay(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.home = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        stack.enter_context(patch.object(e, "ROOT", self.home))
        self.item = dict(id="desk", target="one", kind="codex", created=1, native="", cwd=str(self.home))
        self.pane = dict(dead=False, paste=True, activity=0, title="", x=2)
        self.panes = stack.enter_context(patch.object(e, "panes", return_value={"one": self.pane}))
        stack.enter_context(patch.object(e, "capture", return_value="busy"))
        stack.enter_context(patch.object(e, "screen_pair", return_value=("a", "a")))
        self.item.update(relay={"token": "nonce", "requests": []})
        e.save(self.item)

    def post(self, question="Which format?", **kw):
        return questions.ask("desk", "nonce", question, timeout=0, **kw)["qid"]

    def test_no_terminal_input_even_when_the_answer_is_a_command(self):
        qid = self.post()
        self.assertEqual(qid, self.post())
        self.assertEqual(e.wait(["desk"], timeout=0, until_idle=True)[0]["event"], "question")
        self.assertEqual(e.classify(e.load("desk"), self.pane), ("attention","question"))
        with patch.object(e, "paste") as paste, patch.object(e, "tm") as tm:
            with self.assertRaises(e.Problem):
                e.send("desk", "reply", queue=True)
            with self.assertRaises(e.Problem):
                e.press("desk", ["Enter"])
            answer = "/new\n' \" $(echo x) 中文"
            questions.reply("desk", qid, answer)
            self.assertEqual(questions.collect([])["queued"][0]["qid"], qid)
            with self.assertRaises(e.Problem):
                questions.reply("desk", qid, "twice")
            got = questions.ask("desk", "nonce", resume=qid, timeout=0)
            self.assertEqual((got["answer"], got["by"]), (answer, "controller"))
            self.assertFalse(questions.collect([])["queued"])
            self.assertFalse(e.load("desk")["relay"]["requests"])
            paste.assert_not_called()
            tm.assert_not_called()

    def test_question_context_defer_partial_answer_and_stale_targets(self):
        first = self.post(options=["a","b"])
        second = self.post(options=["b","a"])
        third = self.post(options=["a","b"], context="different")
        self.assertEqual(len(questions.collect([])["questions"]), 3)
        questions.reply("desk", first, None, defer=True)
        self.assertEqual(len(questions.collect([], True)["questions"]), 1)
        with self.assertRaisesRegex(e.Problem, "用户"):
            questions.reply("desk", first, "b")
        rows = [dict(id="desk", qid=q, answer="a") for q in (first, "gone", third)]
        with self.assertRaisesRegex(e.Problem, "重复"):
            questions.batch(rows + rows[:1], from_user=True)
        result = questions.batch(rows, from_user=True)
        self.assertEqual([bool(r.get("error")) for r in result], [False,True,False])
        self.assertEqual([r["qid"] for r in questions.pending(e.load("desk"))], [second])
        e.switch_conversation(e.load("desk"))
        with self.assertRaises(e.Problem):
            questions.reply("desk", second, "old")
        with self.assertRaises(e.Problem):
            questions.ask("desk", "nonce", resume=first)
        self.assertNotIn("relay", e.load("desk"))

    def test_idle_pickup_needs_current_revision_and_all_unclaimed_answers(self):
        qids = [self.post(name) for name in ("Language?", "Format?")]
        for qid in qids:
            questions.reply("desk", qid, "private answer", from_user=True)
        rev = e.screen_revision(e.load("desk"), "a")
        with patch.object(e, "paste") as paste, patch.object(e, "tm"), \
                patch.object(e, "draft", return_value=True) as draft, \
                patch.object(e, "status", return_value="busy") as status:
            with self.assertRaises(e.Problem):
                e.send("desk", None, wake=qids, expected=rev)
            status.return_value = "idle"
            with self.assertRaises(e.Problem):
                e.send("desk", None, wake=qids, expected=rev)
            draft.return_value = False
            for ids, expected in [(qids, "stale"), (qids[:1], rev), (["gone"], rev)]:
                with self.assertRaises(e.Problem):
                    e.send("desk", None, wake=ids, expected=expected)
            with self.assertRaises(e.Problem):
                e.send("desk", "another task")
            paste.assert_not_called()
            e.send("desk", None, wake=qids, expected=rev)
        message = paste.call_args.args[1].decode()
        self.assertNotIn("private answer", message)
        new = e.load("desk")["relay"]["token"]
        self.assertNotEqual(new, "nonce")
        for qid in qids:
            self.assertIn(questions.pickup("desk", new, qid), message)
            with self.assertRaises(e.Problem):
                questions.ask("desk", "nonce", resume=qid, timeout=0)
            got = questions.ask("desk", new, resume=qid, timeout=0)
            self.assertEqual((got["answer"], got["by"]), ("private answer", "user"))
        with self.assertRaises(e.Problem):
            questions.reminder(e.load("desk"), qids, "next")

    def test_replacement_death_new_submission_and_wrong_token(self):
        qid = self.post()
        with self.assertRaises(e.Problem):
            questions.ask("desk", "not-mine", resume=qid)
        self.pane["dead"] = True
        with self.assertRaises(e.Problem):
            questions.reply("desk", qid, "late")
        self.pane["dead"] = False
        e.record_submission(e.load("desk"), "different", time.time())
        with self.assertRaises(e.Problem):
            questions.reply("desk", qid, "stale")
        e.save(dict(self.item, target="two"))
        with self.assertRaises(e.Problem):
            question_tools.current("desk", "one", "codex")

    def test_explicit_user_question_cannot_claim_a_supervisor_answer(self):
        qid = self.post()
        questions.reply("desk", qid, "PDF")
        second = questions.ask("desk", "nonce", "Which format?", user=True, timeout=0)
        self.assertEqual(second["status"], "pending")
        self.assertNotEqual(qid, second["qid"])
        self.assertEqual(questions.collect([], True)["questions"][0]["requests"][0]["qid"], second["qid"])

    def test_codex_tool_has_no_approval_surface(self):
        def rpc(method, **params):
            return question_tools.rpc("desk", "one", dict(method=method, params=params, id=1))
        tool, = rpc("tools/list")["result"]["tools"]
        self.assertEqual(tool["name"], "ask_controller")
        self.assertIn("error", rpc("tools/call", name="approve"))
        def post(*args, **kw):
            return original(*args, **kw, timeout=0)
        original = questions.ask
        with patch.object(questions, "ask", side_effect=post):
            res = rpc("tools/call", name=tool["name"],
                      arguments=dict(question="format", options=["pdf","csv"], user_only=True))
        qid = json.loads(res["result"]["content"][0]["text"])["qid"]
        self.assertEqual(questions.pending(e.load("desk"))[0]["source"], "codex")
        questions.reply("desk", qid, "csv", from_user=True)
        self.assertEqual(original("desk", "nonce", resume=qid, timeout=0)["answer"], "csv")

    def test_claude_hook_only_intercepts_matching_question(self):
        self.item.update(kind="claude", native="session")
        e.save(self.item)
        event = dict(hook_event_name="PreToolUse", tool_name="AskUserQuestion", session_id="session",
                     tool_input=dict(questions=[dict(question="which?", options=[dict(label="A")]),
                                                dict(question="tags?", multiSelect=True, options=[])]))
        for changes in (dict(tool_name="Bash"),dict(hook_event_name="PermissionRequest"),
                        dict(tool_name="ExitPlanMode")):
            self.assertEqual(question_tools.claude("desk", "one", dict(event, **changes)), {})
        with self.assertRaises(e.Problem):
            question_tools.claude("desk", "one", dict(event,session_id="other"))
        original = questions.ask
        with patch.object(questions, "ask", side_effect=lambda *a,**kw: original(*a, **dict(kw, timeout=0))):
            question_tools.claude("desk", "one", event)
        q, = questions.pending(e.load("desk"))
        self.assertEqual(q["fields"][0]["options"], ["A"])
        with self.assertRaises(e.Problem):
            questions.reply("desk", q["qid"], "ambiguous")
        with self.assertRaises(e.Problem):
            questions.reply("desk", q["qid"], {"1":"A","2":"not an array"})
        questions.reply("desk", q["qid"], {"1":"A","2":["one","two"]})
        out=question_tools.claude("desk", "one", event)["hookSpecificOutput"]
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertIn("two",out["permissionDecisionReason"])

    def test_form_id_is_bound_to_the_exact_session_and_payload(self):
        self.item.update(kind="opencode",native="ses_fixture")
        e.save(self.item)
        form=dict(id="frm_one", sessionID="ses_fixture", title="format",
                  fields=[dict(key="format",type="string",title="file")])
        with patch.object(forms, "_api", return_value=[form]) as api:
            group,=questions.collect(["desk"])["questions"]
            qid=group["requests"][0]["qid"]
            questions.reply("desk", qid, None, defer=True)
            with self.assertRaisesRegex(e.Problem,"用户"):
                questions.reply("desk", qid, "pdf")
            questions.reply("desk", qid, "pdf", from_user=True)
            self.assertEqual(api.call_args.kwargs,dict(form="frm_one",answer={"format":"pdf"}))
            for change in (dict(sessionID="other"),dict(id="frm_two"),dict(title="new"),
                           dict(fields=[dict(type="external",key="auth")])):
                api.return_value=[dict(form, **change)]
                with self.assertRaises(e.Problem):
                    questions.reply("desk", qid, "html", from_user=True)
                self.assertFalse(api.call_args.kwargs)
            api.return_value=[]
            with self.assertRaises(e.Problem):
                questions.reply("desk", qid, "again")

    def test_login_and_permission_do_not_create_a_question(self):
        self.pane.update(visible=False,alternate=True)
        with patch.object(e, "capture", side_effect=AssertionError):
            page=questions.collect([])
        self.assertFalse(page["questions"])
        self.assertEqual(page["manual"][0]["id"],"desk")
        with self.assertRaises(e.Problem):
            questions.reply("desk","approval","yes",from_user=True)

    def test_special_form_stays_manual_alongside_an_answerable_form(self):
        self.item.update(kind="opencode", native="ses_demo")
        e.save(self.item)
        special = dict(id="frm_special", sessionID="ses_demo", fields=[dict(key="code", type="external")])
        normal = dict(id="frm_pages", sessionID="ses_demo", fields=[dict(key="pages", type="multiselect")])
        with patch.object(forms, "_api", return_value=[special, normal]) as api:
            collected = questions.collect(["desk"])
            self.assertEqual(collected["manual"][0]["source"], "form")
            group, = collected["questions"]
            qid = group["requests"][0]["qid"]
            with self.assertRaises(e.Problem):
                questions.reply("desk", qid, "list")
            questions.reply("desk", qid, {"pages":["list", "grid"]})
            self.assertEqual(api.call_args.kwargs, dict(form="frm_pages", answer={"pages":["list","grid"]}))


class RelayCLI(unittest.TestCase):
    def test_four_clients_one_decision_and_renewable_wait(self):
        # A fake tty replaces each executable. No agent, API or user account is used.
        tty = r"""
import os, tty
tty.setraw(0)
os.write(1, b"\x1b]0;01234567-0123-4567-8901-23456789abcd | Ready\x07\x1b[?2004hREADY\r\n> ")
while True:
    os.read(0, 8192)
"""
        launcher = """
import runpy, sys
sys.path.insert(0, sys.argv.pop(1))
import engine
tm = engine.tm
def offline(*args, **kwargs):
    if args[0] == 'new-session':
        args = (*args[:args.index('/bin/zsh')], sys.executable, '-c', %r)
    return tm(*args, **kwargs)
engine.tm = offline
runpy.run_path(str(engine.BASE / 'deck.py'), run_name='__main__')
""" % tty
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        home = Path(temp.name).resolve()
        project, child = home/"项目 parent's", home/"child"
        project.mkdir()
        child.mkdir()
        suite="test-"+uuid.uuid4().hex[:12]
        env=dict(os.environ, HOME=str(home), HDECK_INSTANCE=suite)
        self.addCleanup(subprocess.run, ["/opt/homebrew/bin/tmux","-L","hdeck-v1-"+suite,"kill-server"],
                        capture_output=True)
        def hd(*args, body=None, expected=0, cwd=project):
            cmd = [sys.executable,"-B","-c",launcher,CORE] if args[0]=="new" else [CORE/"hdeck"]
            p = subprocess.run([*cmd,*args,"--json"], cwd=cwd, env=env, text=True,
                               input=body, capture_output=True, timeout=12)
            self.assertEqual(p.returncode,expected,(args,p.stdout,p.stderr))
            return json.loads(p.stdout)
        for kind in e.KINDS:
            if kind != "codex":
                hd("new",kind,kind,"--cwd",child)
        self.assertTrue(hd("new","codex","codex","--cwd",child,"--managed","--task","Task")["submitted"])
        calls={}
        for kind in e.KINDS:
            if kind != "codex":
                hd("send",kind,"Task","--managed")
            files = list((home/"Library/Application Support/Harness Deck"/suite/"workspaces").glob("*/"+kind+".json"))
            item = json.loads(files[0].read_text())
            self.assertNotIn("Task",item.values())
            token = item["relay"]["token"]
            with patch.object(e, "WORKSPACE", str(project)), patch.object(e, "SUITE", suite):
                cmd=questions.command("ask","--project",str(project),"--json",kind,token)
                self.assertIn(cmd, questions.briefing(item, "Task", token))
            calls[kind]=shlex.split(cmd)[2:]
            r=hd(*calls[kind],"文档语言", "--user","--option","中文","--timeout","0",cwd=child)
            self.assertEqual(r["status"],"pending")
        events=hd("wait",*e.KINDS,"--until-idle","--timeout","0")
        self.assertEqual([r["event"] for r in events], ["question"]*4)
        info=hd("questions",*e.KINDS,"--user")
        self.assertFalse(info["errors"],info)
        group, = info["questions"]
        self.assertEqual({r["kind"] for r in group["requests"]}, set(e.KINDS))
        replies=json.dumps([dict(requests=group["requests"], answer="中文")])
        denied=hd("answer","--batch",body=replies,expected=2)
        self.assertTrue(all("error" in d for d in denied))
        ack=hd("answer","--batch","--from-user",body=replies)
        self.assertTrue(all(r["status"]=="queued" for r in ack))
        for req in group["requests"]:
            response=hd(*calls[req["kind"]],"--resume",req["qid"],cwd=child)
            self.assertEqual((response["answer"],response["by"]),("中文","user"))
        self.assertFalse(hd("questions")["queued"])
        # The real waiting process and the controller run in different directories.
        with subprocess.Popen([CORE/"hdeck",*calls["agy"],"Format?","--json","--timeout","5"],
                              cwd=child,env=env,stdout=subprocess.PIPE,text=True) as proc:
            ev,=hd("wait","agy","--until-idle","--timeout","3")
            self.assertEqual(ev["event"],"question")
            req=hd("questions","agy")["questions"][0]["requests"][0]
            hd("answer","agy",req["qid"],"PDF")
            self.assertEqual(json.loads(proc.communicate(timeout=4)[0])["answer"],"PDF")
        # Check the exact process-local Codex MCP arguments, including a parent
        # project whose name contains an apostrophe and a non-inherited instance.
        path=next((home/"Library/Application Support/Harness Deck"/suite/"workspaces").glob("*/codex.json"))
        with patch.object(e,"WORKSPACE",str(project)), patch.object(e,"SUITE",suite):
            argv=question_tools.launch_args("codex","codex",json.loads(path.read_text())["target"])
        procargs=[json.loads(argv[1].split("=",1)[1]),*json.loads(argv[3].split("=",1)[1])]
        with subprocess.Popen(procargs,env=dict(env,HDECK_INSTANCE="test-other"),cwd=child,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as proc:
            def write(method, **params):
                proc.stdin.write(json.dumps(dict(jsonrpc="2.0",id=1,method=method,params=params))+"\n")
                proc.stdin.flush()
            write("initialize", protocolVersion="2025-06-18")
            self.assertIn("tools", json.loads(proc.stdout.readline())["result"]["capabilities"])
            write("tools/call", name="ask_controller", arguments={"question":"Which branch?"})
            event,=hd("wait","codex","--until-idle","--timeout","4")
            self.assertEqual(event["event"],"question")
            req=hd("questions","codex")["questions"][0]["requests"][0]
            hd("answer","codex",req["qid"],"main")
            body=json.loads(proc.communicate(timeout=5)[0])["result"]["content"][0]["text"]
            self.assertEqual(json.loads(body)["answer"],"main")
