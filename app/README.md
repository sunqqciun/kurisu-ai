# 牧濑红莉栖 · 桌面版

Electron 外壳 + Python 后端，左形象右对话，打包成 exe 可分发给朋友。

## 目录结构

```
app/
├── package.json          Electron + electron-builder 配置
├── .npmrc                npm 国内镜像（见下方说明）
├── main.js               主进程：拉起 Python 后端、开窗口
├── preload.js            安全桥（contextIsolation）
├── start.cmd             启动脚本（清掉干扰环境变量）
└── renderer/             界面
    ├── index.html
    ├── style.css         深色终端风；背景与开机动画全部纯 CSS
    ├── boot.js           开机动画（可跳过、尊重 reduced-motion）
    ├── app.js            对话 / 小黑板 / SSE 流 / 形象联动 / 本地命令
    ├── settings.js       设置面板
    ├── markdown.js       轻量 Markdown + KaTeX
    ├── live2d-stage.js   形象加载与情绪映射
    ├── wizard.js         首次启动向导（API / 隐私边界 / 屏幕观测）
    ├── vendor/           本地化的引擎与字体（2.19 MB）
    └── dev/              浏览器实测页（不打进包）
```

## 开发运行

```bash
cd app
npm install          # 首次，会下 ~268MB 的 Electron（走镜像）
npm start            # 或者双击 start.cmd
```

单独跑后端（调界面时更方便）：

```bash
python desktop_server.py --port 8877 --token devtoken
# 浏览器打开 http://127.0.0.1:8877/?token=devtoken
```

## 它做了什么

### 架构

```
Electron 主进程
   ├─ 挑一个空闲端口
   ├─ 生成一次性访问口令
   ├─ 拉起 python desktop_server.py（环境变量传端口和口令）
   ├─ 轮询 /api/health 直到就绪
   └─ 开窗口指向 http://127.0.0.1:<port>/?token=<口令>

Python 后端（一个进程同时当 API 和静态服务器）
   ├─ /             界面
   ├─ /static/*     前端文件
   ├─ /vendor/*     引擎与字体
   ├─ /model/*      Live2D 模型
   └─ /api/*        对话、设置、记忆
```

**为什么后端跑 HTTP 而不是 IPC**：`.moc3` 和贴图必须走 HTTP 才能被渲染进程加载
（`file://` 会被 CORS 拦），所以后端顺便当静态服务器，省掉一个进程。

### 安全

| 项 | 做法 |
|---|---|
| 监听范围 | 只绑 `127.0.0.1`，不对外网开放 |
| 访问口令 | 每次启动随机生成，通过环境变量传给后端，preload 从 URL 取走后清理地址栏 |
| 渲染进程 | `contextIsolation: true`、`nodeIntegration: false`，只能访问 preload 暴露的方法 |
| API Key | 存本地 `settings.json`（权限 600）；**接口不回传明文**，只回「是否已设置 + 尾部」 |
| 路径穿越 | 模型目录用 `relative_to` 校验 |

### 数学题的两段式输出

模型被要求按固定格式输出：

```
[短评]
一句话，显示在形象上方的透明对话框里

[过程]
完整推导，Markdown + LaTeX，显示在右侧小黑板
```

解析是**宽容**的：拿不到标记就把整段当 `detail`，绝不因为格式问题丢掉回答。
顺序颠倒、全角冒号、多余空格都能解析（测试里有 13 个用例覆盖）。

### 情绪联动

`live2d-stage.js` 用本地正则粗判情绪，切对应表情/动作：

| 情绪 | 表情 |
|---|---|
| happy / joy | smile1 / joy |
| shy | shy / shy2 |
| angry | anger |
| surprise | surprise |
| sad / unhappy | sadness / unhappy |

零成本，不调模型。

## 网络与镜像（重要）

本机实测：`objects.githubusercontent.com` **不可达**，而 `registry.npmmirror.com` 极快。
所以 `app/.npmrc` 里配了国内镜像：

```ini
registry=https://registry.npmmirror.com
electron_mirror=https://registry.npmmirror.com/-/binary/electron/
electron_builder_binaries_mirror=https://registry.npmmirror.com/-/binary/electron-builder-binaries/
```

两个要点：

1. **不要加 `omit=optional`** —— 加了 npm 会把 devDependencies 一起裁掉，
   electron 和 electron-builder 会消失（踩过）。
2. npm 11 会对上面两个键警告 `Unknown project config`，**可以忽略** ——
   electron 的 `install.js` 和 electron-builder 会读取它们。
3. npm 11 默认**阻止 postinstall 脚本**，Electron 二进制不会自动下载。需要：
   ```bash
   npm install-scripts approve electron
   cd node_modules/electron && node install.js
   ```

## 已知坑

| 现象 | 原因 | 解决 |
|---|---|---|
| `Cannot read properties of undefined (reading 'isPackaged')` | 环境里设了 `ELECTRON_RUN_AS_NODE=1`，Electron 以纯 Node 模式跑了 | 用 `start.cmd`，它显式清掉这个变量 |
| `/static/*` 全部 404 | Flask 默认的 `/static/<filename>` 抢占了路由 | 已修：`Flask(__name__, static_folder=None)` |
| 形象不显示，且设置弹窗也不弹 | `app.js` 里裸调用了 `settings.js` 作用域的 `openSettings`，抛异常中断了 `boot()` | 已修：通过 `window.Kurisu.openSettings` 调用并容错 |
| `npm install` 后 electron 消失 | `.npmrc` 里的 `omit=optional` | 已移除 |

## 开机动画

启动时约 **4.2 秒**的开场，然后揭幕。

### 三个阶段

| 时间 | 画面 |
|---|---|
| 0 ~ 0.9s | 电影黑边合拢，透视网格展开 |
| 0.9 ~ 2.5s | 终端逐行打印启动日志，进度条 000% → 099% |
| 2.1 ~ 4.2s | Amadeus 三角标记淡入，`AMADEUS` 逐字亮起，`SYSTEM ONLINE`；进度满格后揭幕 |

终端日志里藏了个彩蛋：`worldline reference ......... 1.048596`。

### 全部纯 CSS，零图片

Amadeus 标记是用 `clip-path` 画的多边形三角 + 等宽字体，**没有引用任何图片**。
这样做的三个理由：

1. **无版权顾虑** —— 那个 `Amadeus.png` 是从游戏素材里来的，自己画一个更稳
2. **任意分辨率都锐利** —— 不糊
3. **能直接改色** —— 想换配色只改 CSS 变量

标记上有两层 `drop-shadow` 辉光，`boot-climax` 阶段会加强，做出"系统点亮"的感觉。

### 它顺便解决了实际问题

动画同时**遮住了 Live2D 模型的加载时间**。揭幕时机是：

```js
Promise.all([动画完成, 形象加载完成]).then(() => 聚焦输入框)
```

取**较晚**的那个 —— 所以不会出现"动画演完了但形象还在转圈"的尴尬。

### 永远挡不住你

三层保险：

| 保险 | 做法 |
|---|---|
| 跳过 | **点一下画面**或**按任意键**立即结束 |
| 系统设置 | 检测到 `prefers-reduced-motion: reduce` 时**直接跳过**动画 |
| 异常兜底 | `boot()` 抛异常时直接进界面；动画元素若残留也会被移除 |

测试里有 6 项专门锁这些（跳过机制、reduced-motion、`overlay.remove()`、
`finish()` 暴露、启动失败不阻塞主流程）。

### 想看某一帧长什么样

动画是时间驱动的，普通截图抓不到中间帧。所以做了个**冻结帧测试页**：
它在 `boot.js` 加载前劫持 `setTimeout` / `requestAnimationFrame` / `performance.now`，
换成手动时钟，把动画精确定格在指定时刻。

```
http://127.0.0.1:8877/static/dev/boot-test.html?at=1600   终端日志阶段
http://127.0.0.1:8877/static/dev/boot-test.html?at=3400   标记完全显示
```

页面上会同时显示 DOM 状态（终端行数、标记 opacity、进度宽度），
截图和断言都方便。

## 读图（发题目截图）

很多数学题没法用文字说清（几何图、带上下文的题面）。所以支持直接发图。

**三种发图方式：**

| 方式 | 说明 |
|---|---|
| 点输入框左边的 **＋** | 选文件，可多选 |
| **拖拽**图片到对话区 | 会出现虚线提示 |
| **Ctrl+V 粘贴** | 用截图工具截完直接粘，最常用 |

最多 4 张。图片会先在本地压缩，然后跟着下一条消息发出去。

### 发图后自动走数学流程

有图时**默认按数学题处理**（不依赖文字里有没有"计算"这类词）——
你发题图基本就是要解题。所以会直接：

1. 读出图里的条件
2. 需要计算时调 sympy 验证
3. 短评显示在形象嘴边，完整过程写到小黑板

实测一道几何题的输出：

```
[sympy] 结果：5      ← 调 sympy 验证了

短评：「勾股定理直接套，斜边是 BC。」

小黑板：
  由图可知：三角形左下角是直角顶点，竖直边标 3、水平边标 4…
  - ∠A = 90°，所以 A 是直角顶点；
  - 夹着直角的 AB、AC 是两条直角边，长度分别是 3 和 4；
  - 与直角相对的那条边 BC 是斜边，正是要求的量。
  $$BC^2 = AB^2 + AC^2 = 3^2 + 4^2 = 9 + 16 = 25$$
```

### 图片在本地怎么处理

`image_util.py` 做四件事，都是必要的：

| 处理 | 为什么 |
|---|---|
| 统一转 **JPEG** | 实测发现 MIME 声明与实际内容不符时，API 会**静默返回空正文**（不报错），统一格式避免这类坑 |
| 缩放到最长边 **1600** | 实测 1.5MB 的 PNG 要 3.0 秒，压缩后快得多 |
| 重新编码 | 顺带丢掉 EXIF 里的 GPS、设备信息 |
| 逐级降质量 | 保证 base64 不超过 4MB |

**图片 token 实测稳定在 1002**（不随尺寸线性增长），所以压缩主要省的是**延迟**而非 token。

### 一个必须注意的坑：图片请求不能传 temperature

官方文档写明**思考模式不支持 `temperature`/`presence_penalty`/`frequency_penalty`**，
传了不报错但也不生效。我实测更糟：**带图 + 传 temperature 时会偶发空正文**。

所以 `math_teacher.py` 里是有图就不传：

```python
if not has_image:
    kwargs["temperature"] = 0.3
```

### 短评兜底

模型调完 sympy 后**有时会忘记 `[短评]/[过程]` 格式**，导致短评为空——
而短评要显示在角色嘴边，不能丢。两层处理：

1. 工具返回结果时追加一句格式提醒
2. 万一还是忘，`first_line_summary()` 从正文里按**文字密度**抽一句顶上
   （不能无脑取第一行——公式被剥离后常留下 `\^2+4^2` 这种碎片，不是人话）

实测修完之后**短评命中率 5/5**。

## 本地命令（不调用 API）

在输入框里输入以 `/` 开头的命令，**纯本地执行，不花 token**：

| 命令 | 作用 |
|---|---|
| `/expr <名字>` | 切表情。不填名字则随机 |
| `/exprs` | 列出所有表情 |
| `/motion <名字>` | 播放动作。不填则随机 |
| `/motions` | 列出所有动作 |
| `/emotion <名字>` | 测试情绪联动（表情 + 动作一起切） |
| `/emotions` | 列出所有可测情绪 |
| `/emote <文字>` | 用真实情绪检测跑一遍，看会切到什么 |
| `/hide` / `/show` | 隐藏 / 显示形象 |
| `/help` | 显示帮助 |

### 试试这些

```
/expr anger              直接切愤怒表情
/exprs                   看看有哪些表情
/motion random3          播第 3 个随机待机
/emote 哼，才不是为了你     看情绪检测判成什么
/emotion shy             测试害羞联动
```

### 表情与动作清单（来自模型）

**10 个表情**：`neutral` `smile1` `smile2` `joy` `shy` `shy2`
`surprise` `sadness` `unhappy` `anger`

**15 个动作**：上面 10 个同名 + `random1`~`random5`

### 情绪联动

对话时按回复内容**自动**切表情/动作，零成本（本地正则，不调模型）：

| 情绪 | 触发例 | 表情 |
|---|---|---|
| `angry` | 「笨蛋」「烦死」 | anger |
| `sad` | 「抱歉」「算错了」 | sadness |
| `shy` | 「别误会」「才不是」 | shy / shy2 |
| `surprise` | 「真的吗」「居然」 | surprise |
| `happy` | 「太好了」「厉害」 | smile1 |
| `joy` | 「哈哈」「有趣」 | joy |
| `unhappy` | 「不行」「有问题」 | unhappy |

**两个容易踩的坑（都已处理并加了防回归测试）：**

1. **顺序即优先级**。`sad` 必须排在 `happy` 前面，
   否则「是我**算错**了」会被开心类的模式抢先命中。
2. **强弱模式分层**。「不错」在「今天天气**不错**」里根本不是情绪表达，
   所以它算弱模式，必须有感叹号/语气词（「不错嘛！」）才算数。
   否则你说句普通的话她就在那儿笑，情绪会和内容不匹配。

浏览器里可以自己验证这套规则：

```
http://127.0.0.1:8877/static/dev/command-test.html
```

## 测试

```bash
python selftest_desktop.py     # 138 项：数学解析、设置存储、前端一致性、
                               #         滚动 CSS、命令表、情绪映射、开机动画
python selftest_image.py       # 51 项：图片处理、多模态消息构造、接口契约
python selftest_summary.py     # 14 项：短评兜底（工具调用后格式丢失）
```

`selftest_desktop.py` 里有几项是**防回归的关键**：

- `index.html` 引用的每个资源都能在磁盘上解析到（防 404）
- `app.js` / `settings.js` 引用的每个 DOM id 都存在于 `index.html`（防 undefined）
- `desktop_server.py` 里有关掉默认 static 目录的那行（防 `/static/` 404）
- API Key 的 masked 输出不含明文
- 小黑板相关的 `min-height: 0` 都在（防「滚不动」回归）
- 表情/动作清单与 `model3.json` 完全一致（防写错名字）
- 情绪检测：`sad` 优先级高于 `happy`、「不错」被降级为弱模式
- `boot.js` 在 `app.js` 之前加载（否则 `Boot` 未定义）
- 开机动画有跳过机制、尊重 reduced-motion、完成后移除遮罩

浏览器实测页（`renderer/dev/`，不打进包）：

| 页面 | 验证什么 |
|---|---|
| `board-test.html` | 小黑板滚动 + KaTeX 公式渲染 |
| `command-test.html` | 情绪检测规则 + 命令表 |
| `boot-test.html?at=3400` | 开机动画的任意一帧 |

## 打包（待做）

```bash
cd app
npm run build        # 需要先准备 resources/backend/
```

打包前需要把 Python 后端用 PyInstaller 打成 `kurisu-server.exe`，
放到 `app/resources/backend/`，electron-builder 会把它塞进安装包。
这一步还没做。
