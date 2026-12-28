"""Prepare plain text for a native editor. Attachments are local paths."""
import json
import os
from pathlib import Path
import tempfile

import engine as e

def stage(name,data,folder=None):
    if folder is None: folder=Path(tempfile.mkdtemp(dir="/tmp",prefix="hdeck-"))
    path=folder/name
    with path.open("x",encoding="utf-8",newline="") as f: f.write(data)
    return str(path)


def prepare(text, files, *, kind=None, inline=False, via_file=False):
    refs=[]
    for name in files:
        path=Path(name).expanduser().absolute()
        if not path.is_file() or not os.access(path,os.R_OK):
            raise e.Problem(f"找不到可读文件 {path}")
        refs.append(e.clean(str(path)))
        if not refs[-1].isprintable(): raise e.Problem("文件名含控制字符")
    if text is None and not refs: return None,{}
    text=text or ""
    meta={"files":refs} if refs else {}
    # A collapsed paste token cannot establish which text reached the
    # editor. Include path bytes when deciding whether to send a short note.
    limit=196 if kind=="opencode" else 480
    paths=json.dumps(refs,ensure_ascii=False)
    note=" 相关本机文件 "+paths if refs else ""
    if via_file or (text and not inline and (len((text+note).encode())>limit or len(text.splitlines())>2)):
        if not text.strip(): raise e.Problem("请提供任务正文")
        meta["message_file"]=stage("task.txt",text)
        text=f"请按 {meta['message_file']} 中的完整任务执行。"
    if refs and not inline and len((text+note).encode())>limit:
        folder=Path(meta["message_file"]).parent if "message_file" in meta else None
        meta["file_list"]=stage("files.json",paths,folder)
        note=" 本机文件路径清单 "+meta["file_list"]
    return e.clean(text+note),meta
