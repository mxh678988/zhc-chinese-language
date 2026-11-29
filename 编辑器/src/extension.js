// ZHC 纯中文编程语言 —— VS Code 扩展
const vscode = require("vscode");
const path = require("path");
const fs = require("fs");
const os = require("os");
const { execFile } = require("child_process");
const http = require("http");

let outChannel = null;
let compileCache = null;   // 最近一次失败日志，供大模型自动修复使用

// ---------------------------------------------------------------- 工具

function log(msg) {
  if (!outChannel) outChannel = vscode.window.createOutputChannel("ZHC 编译器");
  outChannel.appendLine(msg);
}

function getConfig() {
  return vscode.workspace.getConfiguration("zhc");
}

// D1 修复：配置项必须校验为「真实文件」，目录一律判为无效，
// 但若配置的是包含目标脚本的目录，则自动补全到该目录下的脚本（容错而非直接失败）。
function asFile(p) {
  if (!p) return "";
  try {
    if (!fs.existsSync(p)) return "";
    return fs.statSync(p).isFile() ? p : "";
  } catch (e) {
    return "";
  }
}

function resolveByCfg(cfgValue, fileName) {
  if (!cfgValue) return "";
  const direct = asFile(cfgValue);
  if (direct) return direct;
  // 配置成目录：尝试补全目录下的同名脚本
  try {
    if (fs.existsSync(cfgValue) && fs.statSync(cfgValue).isDirectory()) {
      const p = path.join(cfgValue, fileName);
      const f = asFile(p);
      if (f) {
        log("配置项指向目录，已自动补全为：" + p);
        return f;
      }
    }
  } catch (e) {}
  return "";
}

function resolveCompiler() {
  const cfg = getConfig().get("compilerPath") || "";
  const byCfg = resolveByCfg(cfg, "zhc.py");
  if (byCfg) return byCfg;
  const folders = vscode.workspace.workspaceFolders || [];
  for (const f of folders) {
    for (const rel of ["zhc/zhc.py", "zhc.py"]) {
      const p = path.join(f.uri.fsPath, rel);
      const hit = asFile(p);
      if (hit) return hit;
    }
  }
  // 随包内置的分发版内核（kernel/zhc.py）：无启动自检，装完即用；
  // 用户在设置里指定 zhc.compilerPath 时优先使用用户的，此处仅兜底。
  const bundled = [
    path.join(__dirname, "..", "kernel", "zhc.py"),
    path.join(__dirname, "kernel", "zhc.py"),
  ];
  for (const b of bundled) {
    const hit = asFile(b);
    if (hit) {
      log("使用扩展内置内核：" + hit);
      return path.normalize(hit);
    }
  }
  // 退化：与本扩展同级向上查找
  let dir = __dirname;
  for (let i = 0; i < 4; i++) {
    const p = path.join(dir, "zhc.py");
    const hit = asFile(p);
    if (hit) return hit;
    dir = path.dirname(dir);
  }
  return "";
}

function runPython(args, cwd) {
  return new Promise((resolve) => {
    const py = getConfig().get("pythonPath") || "python";
    execFile(
      py,
      ["-X", "utf8"].concat(args),
      { cwd, encoding: "utf8", env: Object.assign({}, process.env, { PYTHONIOENCODING: "utf-8" }) },
      (err, stdout, stderr) => {
        if (err && err.code === "ENOENT") {
          vscode.window.showErrorMessage(
            "未检测到 Python。ZHC 扩展通过本机 Python 3 驱动 ZHC 编译器内核，请安装 Python 3 并加入 PATH，或在设置 zhc.pythonPath 中指定解释器路径。"
          );
          resolve({ code: 127, stdout: "", stderr: "python-not-found" });
          return;
        }
        resolve({ code: err ? (err.code || 1) : 0, stdout: stdout || "", stderr: stderr || "" });
      }
    );
  });
}

// ---------------------------------------------------------------- 编译 / 运行

async function ensureSaved() {
  const doc = vscode.window.activeTextEditor && vscode.window.activeTextEditor.document;
  if (!doc) {
    vscode.window.showWarningMessage("请先打开一个 .zc 中文源码文件");
    return null;
  }
  if (doc.isDirty) await doc.save();
  return doc;
}

// 缺内核时的可操作引导：本扩展不含内核（内核绑定机器码授权），需用户指定或先获取
async function promptKernel() {
  const pick = await vscode.window.showErrorMessage(
    "未找到 ZHC 编译器内核 zhc.py。本扩展不含内核，请指定内核位置，或先获取 ZHC 发行包。",
    "选择 zhc.py…",
    "打开设置"
  );
  if (pick === "选择 zhc.py…") return vscode.commands.executeCommand("zhc.setupKernel");
  if (pick === "打开设置") return vscode.commands.executeCommand("workbench.action.openSettings", "zhc.compilerPath");
}

async function doCompile(andRun) {
  const doc = await ensureSaved();
  if (!doc) return;
  const compiler = resolveCompiler();
  if (!compiler) {
    await promptKernel();
    return;
  }
  const file = doc.uri.fsPath;
  const args = [compiler, file];
  if (andRun) args.push("--run");
  log(`> ${getConfig().get("pythonPath") || "python"} ${args.join(" ")}`);

  const r = await runPython(args, path.dirname(file));
  if (r.stdout) log(r.stdout.trim());
  if (r.stderr) log(r.stderr.trim());
  compileCache = r.code === 0 ? null : r.stderr;

  if (r.code === 0) {
    vscode.window.showInformationMessage(andRun ? "编译并运行完成" : "编译成功，已生成 64 位程序");
    if (andRun && r.stdout) {
      outChannel.show(true);
    }
  } else {
    vscode.window.showErrorMessage("编译失败，详见输出面板");
    outChannel.show(true);
  }
}

async function doEmitC() {
  const doc = await ensureSaved();
  if (!doc) return;
  const compiler = resolveCompiler();
  if (!compiler) return;
  const r = await runPython([compiler, doc.uri.fsPath, "--emit-c"], path.dirname(doc.uri.fsPath));
  if (r.code !== 0) {
    vscode.window.showErrorMessage("生成失败：" + r.stderr.slice(0, 300));
    return;
  }
  const d = await vscode.workspace.openTextDocument({ language: "c", content: r.stdout });
  await vscode.window.showTextDocument(d, { viewColumn: vscode.ViewColumn.Beside, preview: true });
}

// ---------------------------------------------------------------- 大模型生成

const SYNTAX_BRIEF = `你是 ZHC 纯中文编程语言的代码生成器。该语言规则如下：
- 变量定义：定义 变量名 为 类型 表达式    （类型：整数/浮点/文本/逻辑）
- 赋值：设 变量名 为 表达式
- 输出：输出 表达式, 表达式 ...
- 条件：如果 条件 则 ... 否则如果 条件 则 ... 否则 ... 结束
- 当循环：当 条件 则 ... 结束
- 计数循环：循环 变量 从 起 到 止 步 步长 ... 结束
- 函数：函数 名称(参数:类型, 参数:类型) 返回 类型 ... 结束
- 返回：返回 表达式
- 布尔：真/假；逻辑运算符：且 或 非
- 注释：# 到行尾
- 标识符可用中文，但不要以关键字（定义/设/为/输出/如果/则/否则/结束/当/循环/从/到/步/函数/返回/整数/浮点/文本/逻辑/真/假/且/或/非）开头。
只输出代码，不要解释，不要 Markdown 代码块围栏。`;

function ollamaGenerate(prompt) {
  return new Promise((resolve, reject) => {
    const endpoint = getConfig().get("ollamaEndpoint") || "http://127.0.0.1:11434";
    const model = getConfig().get("ollamaModel") || "qwen2.5:3b";
    const url = new URL("/api/generate", endpoint);
    const body = JSON.stringify({ model, prompt, stream: false, options: { temperature: 0.2 } });
    const req = http.request(
      {
        hostname: url.hostname,
        port: url.port || 80,
        path: url.pathname,
        method: "POST",
        headers: { "Content-Type": "application/json", "Content-Length": Buffer.byteLength(body) },
        timeout: 180000,
      },
      (res) => {
        let data = "";
        res.on("data", (c) => (data += c));
        res.on("end", () => {
          try {
            resolve(JSON.parse(data).response || "");
          } catch (e) {
            reject(new Error("模型返回解析失败：" + data.slice(0, 200)));
          }
        });
      }
    );
    req.on("error", reject);
    req.on("timeout", () => { req.destroy(); reject(new Error("模型响应超时")); });
    req.write(body);
    req.end();
  });
}

async function doAiGenerate() {
  const need = await vscode.window.showInputBox({
    prompt: "用中文描述你要实现的功能",
    placeHolder: "例如：输出 1 到 100 之间所有能被 3 整除的数",
  });
  if (!need) return;

  const editor = vscode.window.activeTextEditor;
  const context = editor ? editor.document.getText().slice(0, 2000) : "";
  let prompt = SYNTAX_BRIEF + "\n\n需求：" + need;
  if (context.trim()) prompt += "\n\n当前文件内容（可参考或在其基础上追加）：\n" + context;
  if (compileCache) prompt += "\n\n上一次编译报错如下，请修正：\n" + compileCache.slice(0, 800);

  try {
    const code = await vscode.window.withProgress(
      { location: vscode.ProgressLocation.Notification, title: "本地模型生成 ZHC 代码中…" },
      () => ollamaGenerate(prompt)
    );
    const cleaned = code.replace(/^```[a-zA-Z]*\s*/g, "").replace(/```\s*$/g, "").trim();
    const doc = await vscode.workspace.openTextDocument({ language: "zhc", content: cleaned });
    await vscode.window.showTextDocument(doc, { viewColumn: vscode.ViewColumn.Beside, preview: false });
    vscode.window.showInformationMessage("已生成，确认无误后可保存为 .zc 编译");
  } catch (e) {
    vscode.window.showErrorMessage("生成失败：" + e.message + "（请确认 Ollama 已启动）");
  }
}

// ---------------------------------------------------------------- 补全

const KEYWORDS = [
  "定义", "设", "为", "输出", "如果", "则", "否则如果", "否则", "结束",
  "当", "循环", "从", "到", "步", "函数", "返回", "整数", "浮点", "文本",
  "逻辑", "真", "假", "且", "或", "非",
];

const SNIPPETS = [
  {
    label: "定义变量",
    insert: "定义 ${1:甲} 为 ${2:整数} ${3:0}",
    doc: "定义一个新变量",
  },
  {
    label: "如果语句",
    insert: "如果 ${1:条件} 则\n\t$0\n结束",
    doc: "条件分支",
  },
  {
    label: "计数循环",
    insert: "循环 ${1:序} 从 ${2:1} 到 ${3:10} 步 ${4:1}\n\t$0\n结束",
    doc: "计数循环",
  },
  {
    label: "当循环",
    insert: "当 ${1:条件} 则\n\t$0\n结束",
    doc: "条件循环",
  },
  {
    label: "函数定义",
    insert: "函数 ${1:名称}(${2:参数}:${3:整数}) 返回 ${4:整数}\n\t$0\n结束",
    doc: "定义函数",
  },
  {
    label: "输出",
    insert: "输出 ${1:表达式}",
    doc: "输出到控制台",
  },
];

function provideCompletionItems(document, position) {
  const line = document.lineAt(position).text.slice(0, position.character);
  const m = line.match(/[\p{Script=Han}A-Za-z0-9_]*$/u);
  const prefix = m ? m[0] : "";
  const items = [];

  for (const s of SNIPPETS) {
    const item = new vscode.CompletionItem(s.label, vscode.CompletionItemKind.Snippet);
    item.insertText = new vscode.SnippetString(s.insert);
    item.documentation = s.doc;
    item.detail = "ZHC 语句模板";
    items.push(item);
  }
  for (const k of KEYWORDS) {
    const item = new vscode.CompletionItem(k, vscode.CompletionItemKind.Keyword);
    item.detail = "ZHC 关键字";
    items.push(item);
  }
  if (!prefix) return items;
  return items;
}

// ---------------------------------------------------------------- 语言服务（LSP）

let lspClient = null;

function resolveLspServer() {
  const cfg = getConfig().get("lspPath") || "";
  const byCfg = resolveByCfg(cfg, "zhc_lsp.py");
  if (byCfg) return byCfg;
  const cands = [];
  for (const f of vscode.workspace.workspaceFolders || []) {
    cands.push(path.join(f.uri.fsPath, "zhc", "编辑器", "zhc-lsp", "zhc_lsp.py"));
    cands.push(path.join(f.uri.fsPath, "编辑器", "zhc-lsp", "zhc_lsp.py"));
    cands.push(path.join(f.uri.fsPath, "zhc-lsp", "zhc_lsp.py"));
  }
  // 扩展自身位置：编辑器/zhc-vscode/src -> 编辑器/zhc-lsp/zhc_lsp.py
  cands.push(path.join(__dirname, "..", "..", "zhc-lsp", "zhc_lsp.py"));
  // 打包后 LSP 若随包分发（扩展根下的 zhc-lsp）
  cands.push(path.join(__dirname, "..", "zhc-lsp", "zhc_lsp.py"));
  for (const c of cands) {
    const hit = asFile(c);
    if (hit) return path.normalize(hit);
  }
  return "";
}

async function startLsp(context) {
  let lc = null;
  try {
    lc = require("vscode-languageclient/node");
  } catch (e) {
    log("未安装 vscode-languageclient，回退为内置轻量补全");
    return false;
  }
  const serverPath = resolveLspServer();
  if (!serverPath) {
    log("未找到 zhc_lsp.py，回退为内置轻量补全（可在设置 zhc.lspPath 中指定）");
    return false;
  }
  const python = getConfig().get("pythonPath") || "python";
  // 把编译器所在目录透传给语言服务，扩展装到用户目录后（LSP 随包分发）也能找到 zhc.py
  const env = Object.assign({}, process.env);
  const compilerPath = resolveCompiler();
  if (compilerPath) env.ZHC_HOME = path.dirname(compilerPath);
  const run = {
    command: python,
    args: ["-X", "utf8", serverPath],
    transport: lc.TransportKind.stdio,
    options: { cwd: path.dirname(serverPath), env },
  };
  const clientOptions = {
    documentSelector: [{ language: "zhc" }],
    synchronize: {},
    // 双保险：initialize 时把编译器目录再传给语言服务，避免仅靠环境变量
    initializationOptions: compilerPath ? { zhcPath: path.dirname(compilerPath) } : {},
  };
  lspClient = new lc.LanguageClient("zhc-lsp", "ZHC 语言服务", { run, debug: run }, clientOptions);
  context.subscriptions.push({ dispose: () => { if (lspClient) { lspClient.stop(); lspClient = null; } } });
  try {
    await lspClient.start();
    log("ZHC 语言服务已启动：" + serverPath);
    return true;
  } catch (e) {
    log("语言服务启动失败，回退为内置轻量补全：" + (e && e.message ? e.message : e));
    try { await lspClient.stop(); } catch (_) {}
    lspClient = null;
    return false;
  }
}

// ---------------------------------------------------------------- 激活

async function activate(context) {
  // 调试器（DAP）：ZHC 中文调试 —— 断点/单步/变量均以中文源码行号为基准
  try {
    context.subscriptions.push(vscode.debug.registerDebugAdapterDescriptorFactory("zhc", new ZhcDapFactory()));
    context.subscriptions.push(vscode.debug.registerDebugConfigurationProvider("zhc", new ZhcDebugConfigProvider()));
    log("调试适配器已注册（type=zhc）");
  } catch (e) {
    log(`调试适配器注册失败：${e.message}`);
  }

  outChannel = vscode.window.createOutputChannel("ZHC 编译器");
  context.subscriptions.push(outChannel);

  context.subscriptions.push(vscode.commands.registerCommand("zhc.build", () => doCompile(false)));
  context.subscriptions.push(vscode.commands.registerCommand("zhc.run", () => doCompile(true)));
  context.subscriptions.push(vscode.commands.registerCommand("zhc.emitC", doEmitC));
  context.subscriptions.push(vscode.commands.registerCommand("zhc.setupKernel", async () => {
    const sel = await vscode.window.showOpenDialog({
      canSelectMany: false,
      canSelectFiles: true,
      canSelectFolders: false,
      filters: { "ZHC 内核": ["py"] },
      openLabel: "指定 zhc.py",
      title: "选择 ZHC 编译器内核 zhc.py",
    });
    if (!sel || !sel.length) return;
    const target = (vscode.workspace.workspaceFolders || []).length
      ? vscode.ConfigurationTarget.Workspace
      : vscode.ConfigurationTarget.Global;
    await getConfig().update("compilerPath", sel[0].fsPath, target);
    vscode.window.showInformationMessage("已指定 ZHC 内核：" + sel[0].fsPath);
    vscode.commands.executeCommand("zhc.restartLsp");
  }));
  context.subscriptions.push(vscode.commands.registerCommand("zhc.aiGenerate", doAiGenerate));
  context.subscriptions.push(vscode.commands.registerCommand("zhc.restartLsp", async () => {
    if (lspClient) {
      try { await lspClient.stop(); } catch (_) {}
      lspClient = null;
    }
    const ok = await startLsp(context);
    vscode.window.showInformationMessage(ok ? "ZHC 语言服务已重启" : "语言服务未启动，当前为内置轻量补全");
  }));

  // D2 修复：Ctrl+Alt+R 在部分中文输入法/AltGr 布局下会被系统吞掉，
  // 补一个状态栏按钮作为 100% 可用的 GUI 入口，不再依赖键位是否命中。
  const runBtn = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Right, 100);
  runBtn.text = "$(play) ZHC 运行";
  runBtn.tooltip = "编译并运行当前 .zc 文件（快捷键 Ctrl+Alt+R / Ctrl+Alt+Shift+R，或此按钮）";
  runBtn.command = "zhc.run";
  context.subscriptions.push(runBtn);
  const refreshRunBtn = () => {
    const ed = vscode.window.activeTextEditor;
    if (ed && ed.document && ed.document.languageId === "zhc") runBtn.show();
    else runBtn.hide();
  };
  refreshRunBtn();
  context.subscriptions.push(vscode.window.onDidChangeActiveTextEditor(refreshRunBtn));
  context.subscriptions.push(vscode.workspace.onDidOpenTextDocument(refreshRunBtn));

  const lspOk = await startLsp(context);
  if (!lspOk) {
    context.subscriptions.push(
      vscode.languages.registerCompletionItemProvider(
        { language: "zhc", scheme: "file" },
        { provideCompletionItems },
        "定", "设", "如", "当", "循", "函", "输", "否", "返", "整", "浮", "文", "逻"
      )
    );
  }
}

async function deactivate() {
  if (lspClient) {
    try { await lspClient.stop(); } catch (_) {}
    lspClient = null;
  }
}


// ---------- 调试器（DAP）：ZHC 中文调试 ----------
// 适配器 zhc_dap.py 对外是标准 DAP，停靠行号即中文源码行号，反向无需偏移换算。
function resolveDapAdapter() {
  const cfg = getConfig().get("dapPath") || "";
  if (cfg) {
    const hit = asFile(cfg);
    if (hit) return path.normalize(hit);
  }
  const cands = [];
  // 开发态：编辑器/zhc-vscode/src -> 编辑器/zhc-dap/zhc_dap.py
  cands.push(path.join(__dirname, "..", "..", "zhc-dap", "zhc_dap.py"));
  // 打包态：扩展根下随包 zhc-dap/zhc_dap.py
  cands.push(path.join(__dirname, "..", "zhc-dap", "zhc_dap.py"));
  for (const f of vscode.workspace.workspaceFolders || []) {
    cands.push(path.join(f.uri.fsPath, "zhc-dap", "zhc_dap.py"));
    cands.push(path.join(f.uri.fsPath, "编辑器", "zhc-dap", "zhc_dap.py"));
  }
  for (const c of cands) {
    const hit = asFile(c);
    if (hit) return path.normalize(hit);
  }
  return "";
}

class ZhcDapFactory {
  createDebugAdapterDescriptor(session) {
    const adapter = resolveDapAdapter();
    if (!adapter) {
      vscode.window.showErrorMessage("未找到 zhc_dap.py 调试适配器，可在设置 zhc.dapPath 中指定。");
      return undefined;
    }
    const pythonPath = getConfig().get("pythonPath") || "python";
    const compilerPath = resolveCompiler();
    const env = Object.assign({}, process.env, {
      PYTHONIOENCODING: "utf-8",
      PYTHONUTF8: "1",
      ZHC_DEBUG: "1"
    });
    if (compilerPath) env.ZHC_HOME = path.dirname(compilerPath);
    log(`调试适配器：${pythonPath} -X utf8 ${adapter}`);
    return new vscode.DebugAdapterExecutable(pythonPath, ["-X", "utf8", adapter], {
      cwd: path.dirname(adapter),
      env
    });
  }
}

class ZhcDebugConfigProvider {
  resolveDebugConfiguration(folder, config, token) {
    if (!config || (!config.type && !config.request && !config.name)) {
      // 无 launch.json 时按 F5：直接调当前 .zc 文件
      const editor = vscode.window.activeTextEditor;
      if (!editor || editor.document.languageId !== "zhc") {
        vscode.window.showInformationMessage("请先打开一个 .zc 中文源码文件再进行调试。");
        return undefined;
      }
      config = { type: "zhc", request: "launch", name: "ZHC：调试当前文件", source: "${file}", cwd: "${fileDirname}" };
    }
    if (!config.source || config.source === "${file}") {
      const editor = vscode.window.activeTextEditor;
      if (!editor || editor.document.languageId !== "zhc") {
        vscode.window.showInformationMessage("请先打开一个 .zc 中文源码文件再进行调试。");
        return undefined;
      }
      if (editor.document.isUntitled) {
        vscode.window.showWarningMessage("调试前请先保存当前 .zc 文件。");
        return undefined;
      }
      config.source = editor.document.uri.fsPath;
    }
    if (!config.cwd || config.cwd === "${fileDirname}") {
      config.cwd = path.dirname(config.source);
    }
    return config;
  }
}

module.exports = { activate, deactivate, __resolveCompiler: resolveCompiler, __resolveLspServer: resolveLspServer, __resolveDapAdapter: resolveDapAdapter };
