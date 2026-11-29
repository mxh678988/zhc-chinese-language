# ZHC · 老孟中文编程语言

纯中文语法的编译器。中文写，中文报错，一键出原生 x86-64 程序；也能编 WebAssembly。

> 语言面 `ZHC-LANG 2.0`，契约 `1.8`　·　内容版本 `1.0.23`　·　许可 `MIT-0`
> 著作权归 **BY LAOMENG 网络工作室**　·　GitHub 官方源：`mxh678988/zhc-chinese-language`

---

## 它是什么

ZHC 把中文源码（`.zc`）编译成中间 C 代码，再交由 MSVC 生成原生 PE32+（x86-64）可执行文件；另支持 `wasm32-wasip1` 与 `wasm32-unknown-unknown` 两个 WebAssembly 目标。

关键词、类型名、内置函数、错误码全部为中文。报错不是英文转译，而是原生的中文诊断：给出错误码、行列位置、期望与实际。

一句话定位：**这是给中文母语者的第一门编程语言**，不打算替代 Python。

---

## 看一眼语法

```
定义 合计 为 整数 0
循环 序 从 1 到 100 步 1
    设 合计 为 合计 + 序
结束
输出 "1 到 100 之和是 ", 合计
```

真实运行结果（不是示意）：

```
$ python zhc.py --run 基础.zc
[编译成功] 基础.exe
1 到 100 之和是 5050
```

条件、循环、函数：

```
如果 计数 > 10 则
    输出 "超限"
否则如果 计数 == 1 则
    输出 "等于一"
否则
    输出 "正常", 计数
结束

函数 平方(甲:整数) 返回 整数
    返回 甲 * 甲
结束
输出 平方(7)
```

---

## 在线体验（零安装）

浏览器直接跑，不装 Python、不装编译器：

**https://mxh678988.github.io/zhc-chinese-language/**

单文件 HTML，内嵌 `wasm32-unknown-unknown` 产物（14604 B），零外部依赖。页面里自带示例源码，点运行即可看到输出从 WASM 线性内存按 UTF-8 取回。

---

## 安装与使用

### 1. 准备

- Windows x64
- Python 3.10+
- MSVC 生成工具（Visual Studio Build Tools 的 C++ 生成工具），用于链接出 exe
- 编 WASM 目标时另需 wasi-sdk

### 2. 直接跑

```
git clone https://github.com/mxh678988/zhc-chinese-language.git
cd zhc-chinese-language
python zhc.py --run 示例/基础.zc
```

### 3. 常用命令

| 命令 | 作用 |
|---|---|
| `--run` | 编译并立即运行，输出程序 stdout |
| `--emit-c` | 只输出中间 C 代码，不链接（可审查编译结果） |
| `--诊断` | 只做词法/语法检查，JSON 输出，供编辑器与 LSP 使用 |
| `--映射` | 输出源码映射表（C 行号 → 中文源码行号） |
| `--调试` | 生成带调试插桩的构建，供 DAP 断点单步 |
| `--api` | 打印系统级类型与内置函数手册 |
| `--target` | `x86-64` / `wasm32-wasi` / `wasm32-unknown-unknown` |
| `--版本` | 打印版本号 |

```
$ python zhc.py --版本
ZHC-LANG 2.0（语言契约 1.8）
```

---

## 三种接法

### A. 在 AI 客户端里用（MCP）

本仓库提供 MCP 服务端 `mcp/zhc_mcp_server.py`（MCP `2026-07-28` 无状态协议，零第三方依赖；同一进程兼容 Claude Desktop / Cursor / Cline 等有状态旧客户端，自动协商 `2025-06-18` 等版本）。接上之后，Claude Desktop / Cursor / Cline 可以直接调用 7 个工具写、查、编、跑 ZHC：

`zhc.诊断`　`zhc.手册`　`zhc.导出c`　`zhc.编译`　`zhc.运行`　`zhc.格式化`　`zhc.定义`

配置样例见 [`mcp/mcp_config_示例.json`](mcp/mcp_config_示例.json)，接法说明见 [`mcp/README.md`](mcp/README.md)。

> 为什么需要它：主流大模型没有 ZHC 的语法先验，凭 prompt 生成命中率低；MCP 把编译器的诊断与手册直接交给模型，才能稳定写对。

### B. 在编辑器里用（VS Code）

安装扩展 `zhc-chinese-language`：语法高亮、中文关键字补全、右键编译运行、`Ctrl+Alt+R`、F5 断点调试（DAP）、中文诊断。

扩展自带内核与语言服务，安装即用，无需另配。从本仓库 Releases 下载 `.vsix` 后 `code --install-extension zhc-chinese-language-x.y.z.vsix` 即可。

### C. 在网页里用（WASM）

`--target wasm32-unknown-unknown` 产出零 WASI 依赖的 `.wasm`，可在浏览器或 Node 宿主直接执行，无需本地编译链。

---

## 目录

```
zhc.py                  语言内核（单文件，无第三方依赖）
mcp/zhc_mcp_server.py   MCP 服务端
示例/                    可直接编译运行的 .zc 示例
教程/                    第 01–07 课讲解与配套示例
编辑器/                  VS Code 扩展源码、LSP、DAP
```

---

## 语言规模

| 项目 | 数量 |
|---|---|
| 关键字 | 44 |
| 类型关键字 | 11 |
| 内置函数 | 39 |
| 错误码 | 39 |

错误码分段示例：`E010` / `E011` / `E012` 词法类，`E204` 语句结构类。诊断返回结构化 JSON（码、行、列、期望、实际），便于机器处理。

---

## 边界（先说清楚，避免误解）

1. **不与 Python / Go 争生态。** 中文编程的生态为零是结构性问题，不是靠堆功能能解的。
2. **不做"说句需求就跑起来"。** 可靠上限是"模型生成 + 编译器校验 + 报错回灌重试"。
3. **不汉化运行时与系统接口。** 那只是加一层翻译负担，没有收益。
4. 定位只有三个：**教学语言**、**领域 DSL 基座**、**中文语料 × 编译器的研究样本**。

---

## 许可

`MIT-0`。商用、修改、再散布均无需署名。语言内核与标志体系著作权归 BY LAOMENG 网络工作室。

详见 [LICENSE](LICENSE)。

---

## 其他渠道

| 渠道 | 已发布 | 用途 |
|---|---|---|
| SkillHub（skillhub.cn） | `laomeng-zhc` / `laomeng-zhc-agent` / `-kb` / `-tutorial` @1.0.21 | AI 技能包，含内核 + 桥 + 示例 + 语言服务 |
| ClawHub | `laomeng-zhc@1.0.23`、`laomeng-zhc-agent@1.0.23`（Moderate CLEAN） | 技能包，同上渠道适配版 |
| GitHub Releases（本仓库） | `v1.0.23` | VSIX 扩展包（0.2.10，已内置内核）、1.0.23 技能包 |
| GitHub Pages（本仓库） | main /docs | 在线体验单文件演示页（内嵌 wasm） |

---

BY LAOMENG 网络工作室 · 老孟（孟祥辉）
*（内容由AI生成，仅供参考）*
