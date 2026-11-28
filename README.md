# kurisu-chat —— 牧濑红莉栖 AI 学习助手

牧濑红莉栖人设的 DeepSeek 对话助手。核心能力是**学习轨迹**：
自动记录你学过的数学知识、检测学习缺口、考前系统复习。

## 快速开始

**一键安装**：双击 `install.bat`（或 `python install.py`）。

它会自动：检查 Python / Node.js → 装 Python 依赖（清华镜像）→ 装 Electron（npmmirror 镜像）→ 引导你填 API Key。缺 Python / Node.js 时会提示去官网下载。

> 也可以手动装：
>
> ```powershell
> pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
> cd app && npm install --registry=https://registry.npmmirror.com
> ```

API Key 写在 `.env`（模板见 `.env.example`，安装程序会引导填写）：

```bash
DEEPSEEK_API_KEY=sk-...
```

### 桌面窗口（推荐，带 Live2D 立绘）

```powershell
cd app
start.cmd        # 打开桌面窗口：自动拉起后端 + 显示牧濑红莉栖 Live2D 立绘
```

> Electron 会自动找 Python 解释器，按优先级：环境变量 `KURISU_PYTHON` →
> `.env` 里的 `KURISU_DATA_PYTHON` → `D:\anaconda3\envs\py310\python.exe`。
> 换机器时在 `.env` 里设 `KURISU_DATA_PYTHON` 指向你的 python.exe 即可。

### 其它入口（不用桌面窗口）

```powershell
python main.py              # 终端版
python desktop_server.py    # Flask 后端，浏览器打开 http://127.0.0.1:8899
```

---

## 学习轨迹（study-tracker）

这是本项目**唯一的核心技能**。它管的不是「算一道题」，而是「你学到哪了」。

### 能做什么

| 功能 | 说明 |
|---|---|
| **自动建档** | 每道数学题答完，后端自动按「学科 + 章节 + 知识点」记一条，无需你发话 |
| **缺口检测** | 你问第 3 章的题，但第 2 章没记录过 → 提醒「中间缺第 2 章，要不要先补」 |
| **考试复习** | 「帮我复习微分几何」→ 汇总已学知识点（按章节分组）+ 挑典型题 + 列未学章节 |

缺口检测的措辞是克制的：**「没记录过」≠「完全不会」**，技能里明令禁止夸大。

### 三层结构

| 层 | 位置 | 作用 |
|---|---|---|
| **数据层** | `core/study.py` | 建档、缺口算法、复习汇总（真正干活） |
| **技能层** | `skills/study-tracker/SKILL.md` | 告诉模型什么时候查、怎么读结果 |
| **知识库** | `core/kb_store.py`、`core/kb_generate.py` | 把学过的知识系统整理成框架 |

**一个分工决定**：自动建档和缺口检测**不走技能**，是 `desktop_server.py`
里的 `_study_hint` 直连数据层。因为「要不要记录」不该消耗模型判断力 ——
每道题都让模型决定既慢又容易漏。只有「查看 / 复习」这种开放意图才交给技能。

### 知识库（学习轨迹的升级）

学习轨迹记「你问了什么」，知识库把学过的知识**整理成框架**：

```
data/
├── kb.db                SQLite 三张表（kp 结构 / kp_stat 重要度 / kp_touch 提及日志）
└── knowledge_base/      给人看 + 给 AI 读的视图（6 学科）
```

四个核心机制：

1. **重要度公式**：`base + (1-base)·(1-0.75^n)`，`n` 是你**明确提到**的次数。
   多问几次 Hahn-Banach，它的重要度就涨上去。
2. **提及日志可追溯**：`kp_touch` 表记「你什么时候、因为什么提到这条」，
   所以能答出「为什么重要度是 0.85」，不是一笔糊涂账。
3. **中英互译**：知识点名统一翻译成英文（`core/cn2en.py`），
   「巴拿赫空间」「Banach 空间」「Banach space」三种写法命中同一条。
4. **内容现场生成**：6 个学科（近世代数 / 泛函分析 / 微分几何 /
   数据图像处理 / 量子计算的数学基础 / 科学计算）共 415 条知识点，
   由 DeepSeek 生成，不写死在代码里。

命令行维护（也可让红莉栖调）：

```powershell
python core\kb_cli.py review --subject 泛函分析 --top 20    # 按重要度查
python core\kb_cli.py search --subject 泛函分析 --query "Hahn"
python core\kb_cli.py add-question --subject 泛函分析 --chapter "第5章" --statement "..."
python core\kb_cli.py build --subject 泛函分析               # 重建某学科
```

### 怎么触发

自然语言即可，没有斜杠命令：

```
帮我复习微分几何
我学过什么
我漏了哪几章
这些知识点帮我整理一下
快考试了，帮我总结一下
```

模型读到意图后去读 `SKILL.md`，再调 `scripts/study.py` 拿数据 ——
技能里写死「不调脚本不许报学习记录」，它不会凭印象瞎说。

### 内置 13 门教材大纲

同济高数 / 线代、浙大概率、华东师大数分、北大高代、陈维桓微分几何、
周民强实变、钟玉泉复变、抽象代数、潘承洞数论、吕林根解析几何、
熊金城拓扑、张恭庆泛函分析。章节顺序即依赖顺序，缺口检测据此判断。

---

## 目录结构

```
├── main.py                 终端版入口
├── desktop_server.py       桌面版后端入口（Flask + SSE）
├── core/                   业务代码（study.py / kb_store.py / cn2en.py 等）
├── app/                    Electron 桌面壳 + 前端资源
├── skills/study-tracker/   学习轨迹技能（唯一技能）
├── docs/                   设计文档
├── requirements.txt        Python 依赖
└── .env.example            API Key 模板
```

---

## 其它核心能力（简要）

- **数学**：sympy 精确符号计算；证明 / Lean 草稿（本机有 Lean 才可用，没装会明确报告不可用，不假装验证）
- **记忆**：短期 + 长期 + 情节记忆（本地检索，不额外花钱）
- **环境能力**：读文件（PDF / Word / PPT）、执行程序、上网 ——
  危险操作走权限闸门，由代码强制，不靠提示词

---

## 依赖

- Python 3.10+
- DeepSeek API key
- 见 `requirements.txt`（`pip install -r requirements.txt` 一条命令装完）
