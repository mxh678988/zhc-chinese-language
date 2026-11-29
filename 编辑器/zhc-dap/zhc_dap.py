#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ZHC 调试适配器（Debug Adapter Protocol，stdio 版）。

与 IDE 的关系：
    IDE（VS Code / 任何 DAP 客户端）──DAP JSON-RPC(stdio)──> 本适配器 ──文本命令──> 被调试的 .exe

被调试程序来自 `zhc.py <源码>.zc --调试`：编译器在每条语句后插入
  zhc_dbg_vi/vf/vs/vp/vt（上报变量快照）+ zhc_dbg_stop（断点/单步停靠）
停靠行号就是**中文源码行号**，由编译器按中文行记账生成，没有反查偏移，
因此断点错位在本架构下不是「大概率对」，而是结构上不存在。

通道协议（程序 ↔ 适配器，均走程序的标准输入输出）：
  适配器 → 程序：一行一条命令
      B 3,7,12   设置断点集合（中文行号，逗号分隔；空表示清除）
      C          继续（跑到下一个断点）
      N          单步（跑到下一条语句）
      Q          退出程序
  程序 → 适配器：事件行一律以哨兵 \\001DBG 开头，其余字节是程序自身输出
      \\001DBG READY             运行时启动、等待断点集合
      \\001DBG VAR <行> <名> <类> <值>   变量快照（类：i/f/s/p/t）
      \\001DBG HIT <行>          到达停靠点，阻塞等命令

用法：
    python zhc_dap.py                       # 由 IDE 拉起（stdio）
    python zhc_dap.py --自检 <源码> <行号>   # 命令行冒烟：断点、变量、单步一次过
    python zhc_dap.py --版本
"""

import json
import os
import subprocess
import sys
import threading
import time

哨兵 = "\x01DBG "
协议版本 = "1.0"
适配器版本 = "1.0"

调试模式环境变量 = "ZHC_DEBUG"
单步上限 = 1000          # 同行多语句去重的安全阀，防同类停靠打转


def 记录(文本):
    """排障日志：只有设置了 ZHC_DAP_LOG 才落盘，正常调试不产生副作用。"""
    路径 = os.environ.get("ZHC_DAP_LOG")
    if not 路径:
        return
    try:
        with open(路径, "a", encoding="utf-8") as f:
            f.write("[%s] %s\n" % (time.strftime("%H:%M:%S"), 文本))
    except OSError:
        pass


class 传输层:
    """DAP 报文收发：Content-Length 头 + UTF-8 JSON 体。"""

    def __init__(self, 读流=None, 写流=None):
        self.读流 = 读流 or sys.stdin.buffer
        self.写流 = 写流 or sys.stdout.buffer
        self.写锁 = threading.Lock()

    def 读报文(self):
        长度 = None
        while True:
            行 = self.读流.readline()
            if not 行:
                return None
            行 = 行.decode("ascii", "replace").strip()
            if not 行:
                break
            小写 = 行.lower()
            if 小写.startswith("content-length:"):
                try:
                    长度 = int(行.split(":", 1)[1].strip())
                except ValueError:
                    长度 = None
        if 长度 is None:
            return None
        体 = b""
        while len(体) < 长度:
            块 = self.读流.read(长度 - len(体))
            if not 块:
                return None
            体 += 块
        try:
            return json.loads(体.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as e:
            记录("报文解析失败：%r" % (e,))
            return None

    def 写报文(self, 报文):
        体 = json.dumps(报文, ensure_ascii=False).encode("utf-8")
        头 = ("Content-Length: %d\r\n\r\n" % len(体)).encode("ascii")
        with self.写锁:
            self.写流.write(头 + 体)
            self.写流.flush()


class 调试会话:
    def __init__(self, 传输):
        self.传输 = 传输
        self.请求序号 = 0
        self.进程 = None
        self.源码路径 = None
        self.程序路径 = None
        self.断点 = {}                 # 源码路径 -> [行号]
        self.配置完成 = threading.Event()
        self.线程表 = []
        self.最近事件 = []
        self.运行中 = False
        self.读了线程 = None
        self.已退出 = False
        self.最后停靠行 = 0
        self.待定变量 = []
        self.前进模式 = "C"           # 上一次前往下一条停靠用的是 C 还是 N
        self.当前行 = 0
        self.已发初始化事件 = False
        self.输出锁 = self.传输.写锁
        self.就绪 = False
        self.断点已下发 = False

    # ---------- 发往 IDE 的报文
    def 发事件(self, 事件, 体):
        self.传输.写报文({"type": "event", "event": 事件, "body": 体})
        记录("事件 %s %r" % (事件, 体))

    def 发应答(self, 请求, 成功=True, 体=None, 消息=None):
        报文 = {"type": "response", "request_seq": 请求.get("seq", 0),
                "success": 成功, "command": 请求.get("command", "")}
        if 体 is not None:
            报文["body"] = 体
        if 消息:
            报文["message"] = 消息
        self.传输.写报文(报文)
        记录("应答 %s 成功=%s" % (请求.get("command"), 成功))

    def 输出(self, 文本, 类别="stdout"):
        if 文本:
            self.发事件("output", {"category": 类别, "output": 文本})

    # ---------- 被调试进程
    def 构建(self, 源码):
        根 = os.path.dirname(os.path.abspath(__file__))
        内核 = os.path.join(os.path.dirname(os.path.dirname(根)), "zhc.py")
        if not os.path.isfile(内核):
            raise RuntimeError("找不到编译器 zhc.py：%s" % 内核)
        基 = os.path.splitext(os.path.abspath(源码))[0]
        程序 = 基 + ".dbg.exe"
        命令 = [sys.executable, 内核, os.path.abspath(源码), "--调试", "-o", 程序]
        记录("构建命令 %r" % (命令,))
        结果 = subprocess.run(命令, capture_output=True, text=True,
                              encoding="utf-8", errors="replace")
        if 结果.returncode != 0:
            raise RuntimeError((结果.stdout or "") + (结果.stderr or ""))
        return 程序

    def 启动进程(self, 程序, 工作目录=None):
        环境 = dict(os.environ)
        环境[调试模式环境变量] = "1"
        self.进程 = subprocess.Popen(
            [程序], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, bufsize=0, env=环境,
            cwd=工作目录 or os.path.dirname(os.path.abspath(程序)))
        self.已退出 = False
        self.读了线程 = threading.Thread(target=self.读程序输出, daemon=True)
        self.读了线程.start()

    def 发程序(self, 命令):
        if not self.进程 or self.进程.poll() is not None:
            return False
        try:
            self.进程.stdin.write((命令 + "\n").encode("utf-8"))
            self.进程.stdin.flush()
            记录("→程序 %r" % 命令)
            return True
        except (BrokenPipeError, OSError) as e:
            记录("写入程序失败 %r" % (e,))
            return False

    def 断点命令(self):
        all_bp = []
        for 行集 in self.断点.values():
            all_bp.extend(行集)
        all_bp = sorted(set(int(x) for x in all_bp if int(x) > 0))
        return "B " + ",".join(str(x) for x in all_bp)

    def 读程序输出(self):
        缓冲 = b""
        while True:
            块 = self.进程.stdout.read(1)
            if not 块:
                break
            缓冲 += 块
            while True:
                位置 = 缓冲.find(哨兵.encode("ascii"))
                if 位置 < 0:
                    # 可能是跨块截断的哨兵前缀，留 8 字节待续
                    if len(缓冲) > 8:
                        文本 = 缓冲[:-8]
                        缓冲 = 缓冲[-8:]
                        self.输出(文本.decode("utf-8", "replace"))
                    break
                if 位置 > 0:
                    self.输出(缓冲[:位置].decode("utf-8", "replace"))
                    缓冲 = 缓冲[位置:]
                if b"\n" not in 缓冲:
                    break
                行, 缓冲 = 缓冲.split(b"\n", 1)
                self.处理事件(行.decode("utf-8", "replace")[len(哨兵):].strip())
        if 缓冲:
            self.输出(缓冲.decode("utf-8", "replace"))
        self.收尾()

    def 处理事件(self, 行):
        记录("←程序 %r" % 行)
        if 行.startswith("READY"):
            self.就绪 = True
            # 不能在这里直接下发断点：IDE 的 setBreakpoints 可能还在路上，
            # 先给 IDE 2 秒把断点送齐，到点仍未 configurationDone 就按现状放行。
            threading.Thread(target=self.就绪放行, daemon=True).start()
            return
        if 行.startswith("VAR "):
            段 = 行.split(" ", 4)
            if len(段) >= 5:
                try:
                    行号 = int(段[1])
                except ValueError:
                    行号 = 0
                self.待定变量.append({"行": 行号, "名": 段[2], "类": 段[3], "值": 段[4]})
            return
        if 行.startswith("HIT "):
            try:
                行号 = int(行.split(" ", 1)[1].strip())
            except ValueError:
                行号 = 0
            self.到达停靠点(行号)
            return

    def 就绪放行(self):
        self.配置完成.wait(timeout=2)
        if not self.断点已下发:
            self.断点已下发 = True
            self.发程序(self.断点命令())
        self.配置完成.set()

    def 到达停靠点(self, 行号):
        if not self.配置完成.is_set():
            self.发程序("C")
            return
        if 行号 and 行号 == self.最后停靠行:
            # 同一中文行可能有多条语句（每句一个停靠点），单步时按前进模式直接放行
            记录("同行停靠去重：%d" % 行号)
            self.发程序(self.前进模式)
            return
        self.最后停靠行 = 行号
        self.当前行 = 行号
        self.运行中 = False
        变量 = {}
        for 项 in self.待定变量:
            if 项["行"] == 行号:
                变量[项["名"]] = 项
        self.待定变量 = [x for x in self.待定变量 if x["行"] != 行号]
        self.最近事件 = list(变量.values())
        原因 = "step" if self.前进模式 == "N" else "breakpoint"
        self.发事件("stopped", {"reason": 原因, "threadId": 1, "allThreadsStopped": True,
                              "description": "停在中文源码第 %d 行" % 行号,
                              "zhc行": 行号,
                              "zhc变量": [{"名": x["名"], "值": x["值"]} for x in self.最近事件]})
        for 项 in self.最近事件:
            self.输出("%s = %s\n" % (项["名"], 项["值"]), "console")

    def 收尾(self):
        if self.已退出:
            return
        self.已退出 = True
        try:
            码 = self.进程.wait(timeout=5) if self.进程 else 0
        except subprocess.TimeoutExpired:
            码 = -1
        self.发事件("exited", {"exitCode": 码})
        self.发事件("terminated", {})

    # ---------- 请求分发
    def 处理请求(self, 请求):
        命令 = 请求.get("command", "")
        参数 = 请求.get("arguments") or {}
        处理 = getattr(self, "请_" + 命令.replace("-", "_"), None)
        if 处理 is None:
            self.发应答(请求, 成功=False, 消息="ZHC 调试适配器不支持命令 %s" % 命令)
            return
        try:
            处理(请求, 参数)
        except Exception as e:      # 任何适配器内部异常都要回失败应答，不能让 IDE 空等
            self.发应答(请求, 成功=False, 消息="适配器内部错误：%r" % (e,))
            记录("内部错误 %r" % (e,))

    def 请_initialize(self, 请求, 参数):
        self.发应答(请求, 体={
            "supportsConfigurationDoneRequest": True,
            "supportsSetVariable": False,
            "supportsConditionalBreakpoints": False,
            "supportsFunctionBreakpoints": False,
            "supportsHitConditionalBreakpoints": False,
            "supportsEvaluateForHovers": False,
            "supportsTerminateRequest": True,
            "supportTerminateDebuggee": True,
            "supportsSingleThreadExecutionRequests": False,
            "exceptionBreakpointFilters": [],
        })
        if not self.已发初始化事件:
            self.已发初始化事件 = True
            self.发事件("initialized", {})

    def 请_launch(self, 请求, 参数):
        self.源码路径 = 参数.get("source") or 参数.get("program")
        if not self.源码路径:
            self.发应答(请求, 成功=False, 消息="launch 需要参数 source（.zc 源码绝对路径）")
            return
        self.源码路径 = os.path.abspath(self.源码路径)
        try:
            if self.源码路径.lower().endswith(".zc"):
                self.程序路径 = self.构建(self.源码路径)
            else:
                self.程序路径 = self.源码路径
        except RuntimeError as e:
            self.输出("构建失败：\n%s\n" % e, "stderr")
            self.发应答(请求, 成功=False, 消息="调试构建失败，详见调试控制台")
            self.发事件("terminated", {})
            return
        self.发应答(请求, 体={})
        self.输出("ZHC 调试会话启动：%s\n" % self.程序路径, "console")
        self.启动进程(self.程序路径, 参数.get("cwd"))
        self.线程表 = [{"id": 1, "name": "主线程（中文源码语句流）"}]
        # launch 不阻塞：IDE 紧接着会发 setBreakpoints 与 configurationDone，
        # 断点集合统一在「就绪放行」里下发，避免读循环被卡住造成 IDE 端死等。

    def 请_configurationDone(self, 请求, 参数):
        self.发应答(请求, 体={})
        self.配置完成.set()
        if not self.断点已下发:
            self.断点已下发 = True
            self.发程序(self.断点命令())
        self.前进模式 = "C"
        self.最后停靠行 = 0
        self.运行中 = True

    def 请_setBreakpoints(self, 请求, 参数):
        源 = 参数.get("source") or {}
        路径 = 源.get("path") or self.源码路径
        列表 = 参数.get("breakpoints") or []
        行集 = []
        应答 = []
        for 项 in 列表:
            try:
                行号 = int(项.get("line") or 0)
            except (TypeError, ValueError):
                行号 = 0
            行集.append(行号)
            应答.append({"verified": 行号 > 0, "line": 行号,
                         "source": {"name": os.path.basename(路径 or ""), "path": 路径}})
        if 路径:
            self.断点[路径] = 行集
        self.发应答(请求, 体={"breakpoints": 应答})
        if self.进程 and self.断点已下发:
            self.发程序(self.断点命令())

    def 请_setExceptionBreakpoints(self, 请求, 参数):
        self.发应答(请求, 体={})

    def 请_threads(self, 请求, 参数):
        if not self.线程表:
            self.线程表 = [{"id": 1, "name": "主线程（中文源码语句流）"}]
        self.发应答(请求, 体={"threads": self.线程表})

    def 请_stackTrace(self, 请求, 参数):
        帧 = []
        if self.当前行:
            帧.append({
                "id": 1,
                "name": "main",
                "line": self.当前行,
                "column": 1,
                "source": {"name": os.path.basename(self.源码路径 or ""), "path": self.源码路径},
            })
        self.发应答(请求, 体={"stackFrames": 帧, "totalFrames": len(帧)})

    def 请_scopes(self, 请求, 参数):
        self.发应答(请求, 体={"scopes": [{
            "name": "变量（中文名）", "variablesReference": 1,
            "expensive": False, "presentationHint": "locals"}]})

    def 请_variables(self, 请求, 参数):
        变量 = [{"name": 项["名"], "value": 项["值"], "type": 项["类"], "variablesReference": 0}
                for 项 in self.最近事件]
        self.发应答(请求, 体={"variables": 变量})

    def 请_continue(self, 请求, 参数):
        self.前进模式 = "C"
        self.运行中 = True
        self.发应答(请求, 体={"allThreadsContinued": True})
        self.发程序("C")

    def 请_next(self, 请求, 参数):
        self.前进模式 = "N"
        self.运行中 = True
        self.发应答(请求, 体={})
        self.发程序("N")

    def 请_stepIn(self, 请求, 参数):
        self.请_next(请求, 参数)

    def 请_stepOut(self, 请求, 参数):
        self.请_next(请求, 参数)

    def 请_pause(self, 请求, 参数):
        self.发应答(请求, 成功=False, 消息="ZHC 调试器为语句级停靠，暂不支持异步暂停")

    def 请_disconnect(self, 请求, 参数):
        self.发程序("Q")
        if self.进程 and self.进程.poll() is None:
            try:
                self.进程.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.进程.kill()
        self.发应答(请求, 体={})

    def 请_terminate(self, 请求, 参数):
        self.发程序("Q")
        self.发应答(请求, 体={})

    def 请_evaluate(self, 请求, 参数):
        self.发应答(请求, 成功=False, 消息="暂不支持表达式求值（语句级调试）")


def 自检(源码, 断点行, 工作目录=None):
    """命令行冒烟：不经 IDE 直接驱动一次调试会话，验证断点/变量/单步。"""
    日志 = []

    class 桩传输:
        写锁 = threading.Lock()

        @staticmethod
        def 写报文(报文):
            日志.append(报文)

    会话 = 调试会话(桩传输())
    源码 = os.path.abspath(源码)
    if 源码.lower().endswith(".zc"):
        程序 = 会话.构建(源码)
    else:
        程序 = 源码
    会话.源码路径 = 源码
    会话.断点[源码] = [断点行]
    会话.启动进程(程序, 工作目录)
    截止 = time.time() + 10
    while time.time() < 截止 and not 会话.就绪:
        time.sleep(0.05)
    if not 会话.就绪:
        raise RuntimeError("程序未就绪")
    会话.就绪放行()
    first = None
    截止 = time.time() + 10
    while time.time() < 截止:
        first = [e for e in 日志 if e.get("event") == "stopped"]
        if first:
            break
        time.sleep(0.05)
    if not first:
        raise RuntimeError("未在任何断点停靠")
    首次 = first[0]["body"]
    会话.发程序("N")
    截止 = time.time() + 10
    while time.time() < 截止:
        if len([e for e in 日志 if e.get("event") == "stopped"]) > len(first):
            break
        time.sleep(0.05)
    会话.发程序("Q")
    停靠 = [e for e in 日志 if e.get("event") == "stopped"]
    return {
        "程序": 程序,
        "首次停靠": 首次,
        "单步后停靠": 停靠[1]["body"] if len(停靠) > 1 else None,
        "停靠次数": len(停靠),
        "事件流": [e.get("event") for e in 日志],
    }


def 主程序():
    if len(sys.argv) >= 2 and sys.argv[1] == "--自检":
        if len(sys.argv) < 4:
            print("用法：python zhc_dap.py --自检 <源码.zc> <断点行号>", file=sys.stderr)
            return 2
        结果 = 自检(sys.argv[2], int(sys.argv[3]))
        print(json.dumps(结果, ensure_ascii=False, indent=1))
        return 0
    if len(sys.argv) >= 2 and sys.argv[1] == "--版本":
        print(json.dumps({"适配器": "zhc-dap", "版本": 适配器版本, "协议": 协议版本},
                         ensure_ascii=False))
        return 0
    传输 = 传输层()
    会话 = 调试会话(传输)
    记录("适配器启动 pid=%d" % os.getpid())
    while True:
        请求 = 传输.读报文()
        if 请求 is None:
            break
        if 请求.get("type") != "request":
            continue
        会话.处理请求(请求)
        if 请求.get("command") == "disconnect":
            break
    return 0


if __name__ == "__main__":
    sys.exit(主程序())
