# 牧濑红莉栖 AI 桌面助手

一个基于 DeepSeek API 的桌面 AI 助手，采用《命运石之门》中牧濑红莉栖的人格设定。
提供 Live2D 立绘、数学解题、学习轨迹与知识管理、长期记忆，以及受限的电脑操作能力。

## 功能

### 桌面形象
- Electron 桌面窗口，内置 Live2D 立绘（表情与动作）
- 对话气泡与数学小黑板两种展示方式

### 学习轨迹
- **自动建档**：每道数学题按「学科 / 章节 / 知识点」记录
- **缺口检测**：发现知识链条上尚未学习的章节并提示
- **复习汇总**：按章节汇总已学知识点，挑选典型题

### 数学
- sympy 精确符号计算（含结果自检）
- 证明草稿（deepseek-reasoner 推理模型）
- Lean 4 形式化验证（本机安装后可用；未安装时明确提示不可用）

### 知识库
- 覆盖 6 门数学课程：近世代数、泛函分析、微分几何、图像处理、量子计算数学基础、科学计算
- 随使用动态积累：问到的新知识点自动建档，再问就提升重要度，无需预置

### 记忆
- 短期记忆（最近对话）、长期记忆（稳定事实）、情节记忆（历史对话检索）

### 电脑操作
- 读取文件（PDF / Word / PPT / 纯文本）
- 执行白名单程序、访问网络
- 敏感操作经权限闸门确认，安全规则由代码强制

## 快速开始

**一键安装**：双击 `install.bat`。

安装程序会自动（一次双击完成）：缺 Python / Node.js 就从国内镜像下载并安装 → 建虚拟环境装 Python 依赖 → 装 Electron → 引导填写 DeepSeek API Key。下载均走国内镜像（Python/Node.js 用 npmmirror、pip 用清华、npm/Electron 用 npmmirror）；全部装在项目目录内（Python 在 `.python`、Node.js 在 `.node`、虚拟环境在 `.venv`、Electron 在 `app/node_modules`），删除项目目录即卸载干净。

> 如果双击时 Windows 提示「无法验证发布者」，点「更多信息」→「仍要运行」即可（这是下载文件的正常提示）。

**启动桌面窗口**：

```powershell
cd app
start.cmd
```

**其它入口**（不需要桌面窗口）：

```powershell
.venv\Scripts\python.exe main.py              # 终端版
.venv\Scripts\python.exe desktop_server.py    # 浏览器访问 http://127.0.0.1:8899
```

## 项目结构

```
├── main.py                 终端版入口
├── desktop_server.py       桌面版后端（Flask + SSE）
├── core/                   业务逻辑（记忆、数学、权限等）
├── app/                    Electron 桌面壳与前端资源
├── skills/study-tracker/   学习轨迹与知识库技能
├── live2d/                 Live2D 模型与贴图
├── requirements.txt        Python 依赖
└── .env.example            API Key 配置模板
```

## 依赖

- Python 3.10+
- Node.js（桌面窗口需要）
- DeepSeek API Key（[申请地址](https://platform.deepseek.com/)）
- Python 包清单见 `requirements.txt`
