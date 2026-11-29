---
AIGC:
    Label: "1"
    ContentProducer: 001191440300708461136T1XGW3
    ProduceID: 350ab7144af9618434cdce7bfa6d84e8_d83057e1ebd511f1a20652540072b1e8
    ReservedCode1: bIEZ98vfHNRQXBGrudV7SJZk9T8mHU6GBF7ude2eNp1ygmvrUiFP1ZlbiTDWkfl5T4lE8bauHyJDHYkGSmZDZiOKv3+RlBPrnnq+35Q0gF0YCTpI3kBPp5Fe9gWv4WwWHo5tr3HI6KRtc2yw37wF1aDJD0kpfhyww28Dvq/sSgXDbEgATTV309szP/c=
    ContentPropagator: 001191440300708461136T1XGW3
    PropagateID: 350ab7144af9618434cdce7bfa6d84e8_d83057e1ebd511f1a20652540072b1e8
    ReservedCode2: bIEZ98vfHNRQXBGrudV7SJZk9T8mHU6GBF7ude2eNp1ygmvrUiFP1ZlbiTDWkfl5T4lE8bauHyJDHYkGSmZDZiOKv3+RlBPrnnq+35Q0gF0YCTpI3kBPp5Fe9gWv4WwWHo5tr3HI6KRtc2yw37wF1aDJD0kpfhyww28Dvq/sSgXDbEgATTV309szP/c=
---

# ZHC MCP 服务端接法

服务端：`zhc_mcp_server.py`（与 `zhc.py` 内核同仓库，零第三方依赖）

- 服务名：`zhc-agent`　版本：`2.1.0`
- 协议：MCP `2026-07-28`（无状态，每请求自描述，无 initialize 握手、无 session id）
- 铁律：服务端不 import 任何 ZHC 源码模块，所有能力经 CLI 子进程调用 `zhc.py`

---

## 提供的 7 个工具

| 工具 | 作用 | 是否写盘 / 执行 |
|---|---|---|
| `zhc.诊断` | 词法与语法检查，返回 JSON 诊断 | 否 |
| `zhc.手册` | 打印系统级类型与内置函数手册（`--api`） | 否 |
| `zhc.导出c` | 编译为中间 C 代码并返回文本 | 否 |
| `zhc.格式化` | 按块结构重排前导缩进，幂等，只动行首空白 | 是（返回文本） |
| `zhc.定义` | 按 1-based 行列定位符号定义点 | 否 |
| `zhc.编译` | 编译为 x86-64 可执行文件 | **写盘，需确认** |
| `zhc.运行` | 编译并立即运行，返回程序输出 | **执行任意代码，需确认** |

需要人确认的调用走 MRTR：首次返回 `resultType="input_required"` + `inputRequests`，客户端带 `params.inputResponses` 重试同一调用。

---

## 客户端配置

### Claude Desktop

配置文件：`%APPDATA%\Claude\claude_desktop_config.json`（macOS：`~/Library/Application Support/Claude/claude_desktop_config.json`）

```json
{
  "mcpServers": {
    "zhc-agent": {
      "command": "python",
      "args": ["D:/DevEnv/zhc/mcp/zhc_mcp_server.py"],
      "env": { "PYTHONIOENCODING": "utf-8" }
    }
  }
}
```

### Cursor

配置文件：`%USERPROFILE%\.cursor\mcp.json`，结构同上。

### Cline / 其他兼容客户端

在 MCP Servers 面板选择「Edit JSON」，粘入与上面相同的 `mcpServers` 片段即可。

---

## 验证

命令行直接握手，看到 7 个工具即接通：

```bash
echo '{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{"_meta":{"protocolVersion":"2026-07-28","clientInfo":{"name":"probe","version":"0"}}}}' | python zhc_mcp_server.py
```

预期：`result.tools` 含 7 项，`ttlMs=60000`、`cacheScope=global`，工具名按字典序固定（保证客户端 prompt cache 稳定）。

---

## 注意

1. **路径必须指向真实内核所在层。** 服务端用 `os.path.dirname(os.path.dirname(__file__))` 推导 `zhc.py` 位置，因此 `zhc_mcp_server.py` 必须与 `zhc.py` 保持「一级子目录」关系。若把它单独拷到别处，会找不到内核。
2. **`zhc.运行` 会执行模型生成的任意代码。** 生产环境建议只在沙箱容器内开放该工具，或改用 `zhc.诊断` + `zhc.导出c` 两个只读工具。
3. **编译出 exe 依赖 MSVC。** 只做诊断/格式化/跳转时不需要 MSVC；调 `zhc.编译`、`zhc.运行` 才需要。
4. **编码固定 UTF-8。** Windows 下务必设置 `PYTHONIOENCODING=utf-8`，否则中文诊断可能乱码。
*（内容由AI生成，仅供参考）*
