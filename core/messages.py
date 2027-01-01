"""Prepare plain text for a native editor. Attachments are local paths."""
import contextlib
import json
import os
from pathlib import Path
import tempfile

import engine as e

def _discard(path):
    # Only private files created by stage(). Never remove caller attachments.
    with contextlib.suppress(OSError): path.unlink()
    with contextlib.suppress(OSError): path.parent.rmdir()


def discard(meta):
    if "pasted" in meta or meta.get("submitted"): return
    for key in ("message_file","file_list"):
        if meta.get(key): _discard(Path(meta.pop(key)))
    paths={source["result_file"] for source in meta.pop("sources",[])}
    for path in paths: _discard(Path(path))
    if paths: meta["files"]=[p for p in meta.get("files",[]) if p not in paths]
    if not meta.get("files"): meta.pop("files",None)


@contextlib.contextmanager
def unsubmitted(meta):
    """Roll back staging only while no terminal could have received the paths."""
    try:
        yield
    except BaseException:
        discard(meta)
        raise


def stage(name,data,folder=None):
    if folder is None: folder=Path(tempfile.mkdtemp(dir=e.ROOT if e.WINDOWS else "/tmp",prefix="hdeck-"))
    path=folder/name
    try:
        with path.open("x",encoding="utf-8",newline="") as f: f.write(data)
    except FileExistsError:
        raise
    except (OSError,UnicodeError):
        _discard(path)
        raise
    return str(path)


def prepare(text, files, *, kind=None, inline=False, via_file=False, answers=()):
    refs=[]
    for name in files:
        path=Path(name).expanduser().absolute()
        if not path.is_file() or not os.access(path,os.R_OK):
            raise e.Problem(f"找不到可读文件 {path}")
        refs.append(e.clean(str(path)))
        if not refs[-1].isprintable(): raise e.Problem("文件名含控制字符")
    if text is None and not refs and not answers: return None,{}
    text=text or ""
    meta={"files":refs} if refs else {}
    # Include the paths at both stages. In addition to the byte budget,
    # OpenCode folds a one-line paste after 150 UTF-16 code units.
    def too_long(value):
        if kind=="opencode":
            return len(value.encode())>196 or len(value.encode("utf-16-le"))>300
        return len(value.encode())>480
    with unsubmitted(meta):
        hints=[]
        for row in answers:
            source={k:row[k] for k in ("id","task","tasks","positions","merged","phase","source") if k in row}
            source["result_file"]=stage("result.txt",row["text"])
            refs.append(source["result_file"])
            meta["files"]=refs
            meta.setdefault("sources",[]).append(source)
            hint=[]
            if row.get("merged"):
                positions="、".join(map(str,row["positions"]))
                hint.append(f"{len(row['tasks'])}项合并答复，请核对第{positions}项输入，答复顺序可能不同")
            if row["phase"]=="observed":
                hint.append("终端文字可能不完整")
            origin="、".join(row.get("tasks") or [row["task"]])
            hints.append("，".join([f"文件{len(refs)}来自 {row['id']} 的任务 {origin}",*hint]))
        if hints:
            text+=(" " if text else "")+"。".join(hints)+"。"
        paths=json.dumps(refs,ensure_ascii=False)
        note=" 相关本机文件 "+paths if refs else ""
        if via_file or (text and not inline and (too_long(text+note) or len(text.splitlines())>2)):
            if not text.strip(): raise e.Problem("请提供任务正文")
            meta["message_file"]=stage("task.txt",text)
            text=f"请按 {meta['message_file']} 中的完整任务执行。"
        if refs and not inline and too_long(text+note):
            folder=Path(meta["message_file"]).parent if "message_file" in meta else None
            meta["file_list"]=stage("files.json",paths,folder)
            note=" 本机文件路径清单 "+meta["file_list"]
        return e.clean(text+note),meta
