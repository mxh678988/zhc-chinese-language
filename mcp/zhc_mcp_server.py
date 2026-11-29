# -*- coding: utf-8 -*-
"""ZHC-AGENT-2.1 —— MCP 2026-07-28 无状态服务端（stdio JSON-RPC 2.0）。

协议口径（2026-07-28 修订版）：
- 无 initialize/initialized 握手、无 Mcp-Session-Id：每个请求自描述，
  params._meta 携带 protocolVersion / clientInfo / capabilities。
- server/discover 是客户端可选的能力发现方法（本实现提供）。
- 需要人确认的调用走 MRTR（Multi Round-Trip Requests）：首次返回
  resultType="input_required" + inputRequests，客户端带 params.inputResponses
  重试同一调用，不依赖长连接双向流。
- 列表响应携带 ttlMs / cacheScope，且顺序确定（工具名排序固定），
  让客户端缓存目录后 prompt cache 仍稳定。
- Tasks 是官方扩展 io.modelcontextprotocol/tasks（tasks/create / tasks/get /
  tasks/update），本实现按扩展提供。
- Roots / Sampling / Logging 已废弃，本实现不提供，遇到即按方法不存在回错。

铁律（与语言内核一致）：本服务端不 import 任何 ZHC 源码模块，
所有能力一律经 CLI 子进程调用 zhc.py，层间只走 CLI/文件契约。
"""

import base64
import io
import json
import os
import subprocess
import sys
import threading
import time
import uuid

协议版本 = "2026-07-28"
服务名 = "zhc-agent"
服务版本 = "2.1.0"
扩展名 = "io.modelcontextprotocol/tasks"
任务目录 = os.path.join(os.environ.get("TEMP") or os.path.join(os.path.expanduser("~"), ".cache"),
                    "zhc_mcp_tasks")
缓存毫秒 = 60000

ZHC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "zhc.py")
# 编辑面脚本（跳转定义 / 格式化）：纯文本层能力，按铁律一律以 CLI 子进程调用，不 import
编辑面 = os.path.join(os.path.dirname(os.path.abspath(__file__)), "zhc_编辑面.py")
Python = sys.executable

废弃方法 = {"sampling/createMessage", "roots/list", "logging/setLevel",
        "elicitation/create", "initialize", "notifications/initialized"}

工具表 = [
    {
        "name": "zhc.诊断",
        "description": "对一段 ZHC 中文源码做词法与语法检查，返回 JSON 诊断（不写盘、不执行）",
        "inputSchema": {
            "type": "object",
            "properties": {"源码": {"type": "string", "description": "ZHC 源码全文"}},
            "required": ["源码"],
            "additionalProperties": False,
        },
        "副作用": False,
    },
    {
        "name": "zhc.手册",
        "description": "打印 ZHC 系统级类型与内置函数手册（--api）",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "副作用": False,
    },
    {
        "name": "zhc.导出c",
        "description": "把 ZHC 源码编译为中间 C 代码并返回文本（不生成可执行文件）",
        "inputSchema": {
            "type": "object",
            "properties": {"源码": {"type": "string"}},
            "required": ["源码"],
            "additionalProperties": False,
        },
        "副作用": False,
    },
    {
        "name": "zhc.编译",
        "description": "把 ZHC 源码编译为 x86-64 可执行文件（写盘，需确认）",
        "inputSchema": {
            "type": "object",
            "properties": {
                "源码": {"type": "string"},
                "输出": {"type": "string", "description": "exe 输出路径"},
            },
            "required": ["源码"],
            "additionalProperties": False,
        },
        "副作用": True,
    },
    {
        "name": "zhc.运行",
        "description": "编译并立即运行 ZHC 源码，返回程序输出（会执行任意代码，需确认）",
        "inputSchema": {
            "type": "object",
            "properties": {
                "源码": {"type": "string"},
                "运行限时": {"type": "integer", "minimum": 1, "maximum": 120, "default": 20},
            },
            "required": ["源码"],
            "additionalProperties": False,
        },
        "副作用": True,
    },
    {
        "name": "zhc.格式化",
        "description": "按块结构重排 ZHC 源码的前导缩进（只改行首空白，不动任何非空白字符，幂等）",
        "inputSchema": {
            "type": "object",
            "properties": {
                "源码": {"type": "string", "description": "ZHC 源码全文"},
                "缩进": {"type": "string", "enum": ["空格", "制表符"], "default": "空格",
                         "description": "行首缩进单位：空格（默认）或制表符"},
                "缩进宽度": {"type": "integer", "minimum": 1, "maximum": 8, "default": 4,
                             "description": "当缩进为空格时每层宽度"},
            },
            "required": ["源码"],
            "additionalProperties": False,
        },
        "副作用": False,
    },
    {
        "name": "zhc.定义",
        "description": "跳转定义：按 1-based 行/列定位该处符号在本文档中的定义点（函数 > 定义 > 设）",
        "inputSchema": {
            "type": "object",
            "properties": {
                "源码": {"type": "string", "description": "ZHC 源码全文"},
                "行": {"type": "integer", "minimum": 1, "description": "光标所在行，从 1 开始"},
                "列": {"type": "integer", "minimum": 1, "description": "光标所在列，从 1 开始"},
            },
            "required": ["源码", "行", "列"],
            "additionalProperties": False,
        },
        "副作用": False,
    },
]
工具索引 = {t["name"]: t for t in 工具表}


def 回(号, 结果):
    return {"jsonrpc": "2.0", "id": 号, "result": 结果}


def 错(号, 码, 信息, 附加=None):
    体 = {"code": 码, "message": 信息}
    if 附加 is not None:
        体["data"] = 附加
    return {"jsonrpc": "2.0", "id": 号, "error": 体}


def 写源码(文本):
    d = os.path.join(任务目录, "src")
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, "s_%s.zc" % uuid.uuid4().hex[:10])
    io.open(p, "w", encoding="utf-8", newline="\n").write(文本)
    return p


def 跑(argv, 超时=60):
    try:
        p = subprocess.run(argv, cwd=os.path.dirname(ZHC), capture_output=True, timeout=超时)
    except subprocess.TimeoutExpired:
        return 124, "", "超时：%d 秒未结束" % 超时
    except OSError as ex:
        return 125, "", "无法启动编译器：%s" % ex
    return (p.returncode, p.stdout.decode("utf-8", "replace"), p.stderr.decode("utf-8", "replace"))


def 文本内容(t):
    return [{"type": "text", "text": t}]


# ---------------------------------------------------------------- 工具执行
def 执行(名, 参数):
    """只依赖 CLI 子进程；返回 (是否成功, 文本)。"""
    if 名 == "zhc.手册":
        码, 出, 错出 = 跑([Python, ZHC, "--api"])
        return (码 == 0, 出 if 码 == 0 else (错出 or 出))
    if 名 == "zhc.诊断":
        源 = 写源码(str(参数.get("源码") or ""))
        码, 出, 错出 = 跑([Python, ZHC, 源, "--诊断"])
        # --诊断 的约定是用退出码表达「有无诊断」，JSON 本身有效即算调用成功
        try:
            json.loads(出)
            有效 = True
        except Exception:
            有效 = False
        return (有效, 出 if 有效 else (错出 or 出))
    if 名 == "zhc.导出c":
        源 = 写源码(str(参数.get("源码") or ""))
        码, 出, 错出 = 跑([Python, ZHC, 源, "--emit-c"])
        return (码 == 0, 出 if 码 == 0 else (错出 or 出))
    if 名 == "zhc.编译":
        源 = 写源码(str(参数.get("源码") or ""))
        出路径 = 参数.get("输出") or os.path.join(任务目录, "out_%s.exe" % uuid.uuid4().hex[:8])
        码, 出, 错出 = 跑([Python, ZHC, 源, "-o", 出路径])
        if 码 != 0:
            return (False, 错出 or 出)
        return (True, "编译完成：%s（%d 字节）" % (出路径, os.path.getsize(出路径)
                                            if os.path.exists(出路径) else -1))
    if 名 == "zhc.运行":
        源 = 写源码(str(参数.get("源码") or ""))
        限 = int(参数.get("运行限时") or 20)
        码, 出, 错出 = 跑([Python, ZHC, 源, "--run", "--运行限时", str(限)], 超时=限 + 45)
        return (码 == 0, 出 if 码 == 0 else (错出 or 出))
    if 名 == "zhc.格式化":
        源 = 写源码(str(参数.get("源码") or ""))
        制表 = str(参数.get("缩进") or "空格") in ("制表符", "tab", "Tab", "TAB")
        try:
            宽 = int(参数.get("缩进宽度") or 4)
        except Exception:
            宽 = 4
        宽 = min(8, max(1, 宽))
        argv = [Python, 编辑面, "格式化", 源, "--宽", str(宽)]
        if 制表:
            argv.append("--制表")
        码, 出, 错出 = 跑(argv)
        return (码 == 0, 出 if 码 == 0 else (错出 or 出))
    if 名 == "zhc.定义":
        源 = 写源码(str(参数.get("源码") or ""))
        try:
            行 = int(参数.get("行") or 0)
            列 = int(参数.get("列") or 0)
        except Exception:
            return (False, "参数非法：行/列 必须是整数（从 1 开始）")
        if 行 < 1 or 列 < 1:
            return (False, "参数非法：行/列 必须从 1 开始")
        码, 出, 错出 = 跑([Python, 编辑面, "定义", 源, str(行), str(列)])
        return (码 == 0, 出 if 码 == 0 else (错出 or 出))
    return (False, "未知工具：%s" % 名)


def 要确认(名, 参数):
    工具 = 工具索引.get(名)
    if not 工具 or not 工具.get("副作用"):
        return None
    return {
        "id": "确认",
        "kind": "confirm",
        "prompt": "即将执行有副作用的操作：%s。%s" % (
            名, "会实际执行该源码，可能读写文件或访问网络。" if 名 == "zhc.运行" else "会在磁盘写入可执行文件。"),
        "target": {"tool": 名, "arguments": 参数},
    }


# ---------------------------------------------------------------- Tasks 扩展
def _任务路径(tid):
    return os.path.join(任务目录, "%s.json" % tid)


def _读任务(tid):
    p = _任务路径(tid)
    if not os.path.isfile(p):
        return None
    return json.loads(io.open(p, encoding="utf-8").read())


def _写任务(tid, 体):
    os.makedirs(任务目录, exist_ok=True)
    io.open(_任务路径(tid), "w", encoding="utf-8", newline="\n").write(
        json.dumps(体, ensure_ascii=False, indent=2))


def _跑任务(tid, 名, 参数):
    def 体():
        try:
            ok, 文本 = 执行(名, 参数)
            现 = _读任务(tid) or {}
            现.update({"status": "completed" if ok else "failed",
                       "isError": not ok, "result": 文本,
                       "updatedAt": time.strftime("%Y-%m-%dT%H:%M:%S")})
            _写任务(tid, 现)
        except Exception as ex:  # 任务线程不允许抛到进程外
            现 = _读任务(tid) or {}
            现.update({"status": "failed", "isError": True, "result": "内部异常：%s" % ex,
                       "updatedAt": time.strftime("%Y-%m-%dT%H:%M:%S")})
            _写任务(tid, 现)
    threading.Thread(target=体, daemon=True).start()


# ---------------------------------------------------------------- 协议面
def 发现(号, 请求):
    return 回(号, {
        "protocolVersion": 协议版本,
        "serverInfo": {"name": 服务名, "version": 服务版本, "title": "ZHC 中文编程智能体"},
        "capabilities": {
            "tools": {"listChanged": False},
            "tasks": {"pollIntervalMs": 500},
            "extensions": [扩展名],
            "deprecated": ["roots", "sampling", "logging"],
        },
        "instructions": "无状态协议：每个请求自带 _meta.protocolVersion；有副作用的工具走 MRTR 确认。",
    })


def 工具列表(号, 请求):
    # 顺序确定：按工具名排序，保证重连后 prompt cache 命中
    列 = [{k: t[k] for k in ("name", "description", "inputSchema")}
          for t in sorted(工具表, key=lambda x: x["name"])]
    return 回(号, {"tools": 列, "ttlMs": 缓存毫秒, "cacheScope": "global",
                   "order": [t["name"] for t in 列]})


def 工具调用(号, 请求):
    参数们 = 请求.get("params") or {}
    名 = 参数们.get("name")
    参 = 参数们.get("arguments") or {}
    if 名 not in 工具索引:
        return 错(号, -32602, "未知工具：%s" % 名)
    确认项 = 要确认(名, 参)
    答复 = 参数们.get("inputResponses") or {}
    if 确认项 and not (isinstance(答复, dict) and 答复.get("确认") is True):
        return 回(号, {
            "resultType": "input_required",
            "inputRequests": [确认项],
            "requestState": base64.b64encode(
                json.dumps({"tool": 名, "arguments": 参}, ensure_ascii=False).encode("utf-8")
            ).decode("ascii"),
             "ttlMs": 缓存毫秒,
        })
    ok, 文本 = 执行(名, 参)
    return 回(号, {
        "resultType": "complete",
        "isError": not ok,
        "content": 文本内容(文本),
    })


def 任务创建(号, 请求):
    参 = (请求.get("params") or {}).get("arguments") or {}
    名 = (请求.get("params") or {}).get("name")
    if 名 not in 工具索引:
        return 错(号, -32602, "未知工具：%s" % 名)
    tid = "t-%s" % uuid.uuid4().hex[:12]
    _写任务(tid, {"taskId": tid, "tool": 名, "status": "working", "isError": False,
                   "result": "", "createdAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
                   "updatedAt": time.strftime("%Y-%m-%dT%H:%M:%S")})
    _跑任务(tid, 名, 参)
    return 回(号, {"taskId": tid, "status": "working", "pollIntervalMs": 500,
                   "extension": 扩展名})


def 任务查询(号, 请求):
    tid = (请求.get("params") or {}).get("taskId")
    体 = _读任务(str(tid or ""))
    if not 体:
        return 错(号, -32602, "未知任务：%s" % tid)
    return 回(号, 体)


def 任务更新(号, 请求):
    参 = 请求.get("params") or {}
    tid = 参.get("taskId")
    体 = _读任务(str(tid or ""))
    if not 体:
        return 错(号, -32602, "未知任务：%s" % tid)
    允 = {"status", "result", "isError"}
    改 = {k: v for k, v in 参.items() if k in 允}
    if not 改:
        return 错(号, -32602, "tasks/update 至少需要 status / result / isError 之一")
    体.update(改)
    体["updatedAt"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    _写任务(str(tid), 体)
    return 回(号, 体)


路由表 = {
    "server/discover": 发现,
    "tools/list": 工具列表,
    "tools/call": 工具调用,
    "tasks/create": 任务创建,
    "tasks/get": 任务查询,
    "tasks/update": 任务更新,
}


def 路由头(请求):
    """Streamable HTTP 适配：网关/WAF 只读头就能路由与限流，不必解析 JSON 体。"""
    方法 = str(请求.get("method") or "")
    名 = ((请求.get("params") or {}).get("name")
          if isinstance(请求.get("params"), dict) else None)
    头 = {"Mcp-Method": 方法}
    if 名:
        头["Mcp-Name"] = str(名)
    return 头


def 处理(请求):
    if not isinstance(请求, dict):
        return 错(None, -32700, "报文非法：请求必须是 JSON 对象")
    号 = 请求.get("id")
    方法 = 请求.get("method")
    if not isinstance(方法, str):
        return 错(号, -32600, "请求非法：缺少 method")
    if 方法 in 废弃方法:
        return 错(号, -32601, "方法已废弃或不提供：%s" % 方法,
                  {"deprecated": True, "protocolVersion": 协议版本})
    元 = ((请求.get("params") or {}).get("_meta") or {}) \
        if isinstance(请求.get("params") or {}, dict) else {}
    版本 = 元.get("protocolVersion") or 协议版本
    if str(版本) != 协议版本:
        return 错(号, -32600, "不支持的协议版本：%s（本服务端 %s）" % (版本, 协议版本),
                  {"supported": [协议版本]})
    表 = 路由表.get(方法)
    if 表 is None:
        return 错(号, -32601, "方法不存在：%s" % 方法)
    try:
        return 表(号, 请求)
    except Exception as ex:  # 任何异常都转成响应，绝不把栈打到 stdout
        return 错(号, -32603, "内部错误：%s" % ex)


def main():
    inp = sys.stdin.buffer
    out = sys.stdout.buffer
    for raw in inp:
        行 = raw.strip()
        if not 行:
            continue
        try:
            请求 = json.loads(行.decode("utf-8", "replace"))
        except Exception as ex:
            响应 = 错(None, -32700, "JSON 解析失败：%s" % ex)
        else:
            响应 = 处理(请求)
        out.write((json.dumps(响应, ensure_ascii=False) + "\n").encode("utf-8"))
        out.flush()


if __name__ == "__main__":
    main()
