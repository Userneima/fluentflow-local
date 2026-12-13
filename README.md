# FluentFlow Local

让 agent 替你走完长视频的学习流程，在本地运行。贴一条抖音、Bilibili、YouTube 链接，或者选一个本机
文件，它把音视频转成文字，再写成一份可以编辑和导出的笔记。转录在本机完成，不上传；笔记
由你当前使用的 agent 完成；在网页上处理或明确交给后台时才使用配置的模型。飞书导出连接你配置的服务。

**最省事的装法**：把这个仓库的链接发给你的 Claude Code 或 Codex，说「帮我装上 FluentFlow」。它会按
[AGENT_INSTALL.md](AGENT_INSTALL.md) 从头装到尾，中途不需要你输密码或点任何东西。自己装也只要在终端里
运行一条命令（Windows 见 AGENT_INSTALL.md）：

```bash
curl -fsSL https://raw.githubusercontent.com/Userneima/fluentflow-local/main/install.sh | bash
```

国内打不开 GitHub 时，从 npmmirror 取随每个发布版发的安装包，解出安装脚本运行（代码也在那个包里）：

```bash
d=$(mktemp -d) && curl -fsSL https://registry.npmmirror.com/fluentflow-local/latest -o "$d/m.json" && curl -fsSL -o "$d/p.tgz" "$(plutil -extract dist.tarball raw -o - "$d/m.json")" && tar -xzf "$d/p.tgz" -C "$d" package && FLUENTFLOW_INSTALL_SOURCE="$d/package/source" bash "$d/package/install.sh" && rm -rf "$d"
```

下面是分步安装的说明，一条命令装不上时再看。

![主界面](docs/images/home.png)

转录用的是本机的 Whisper 模型，Apple 芯片走 GPU 加速。讲话人区分、人声增强都
在设置里，处理过程中的判断会写进每个任务的记录，而不是藏在日志里。

![设置](docs/images/settings.png)

把视频交给 Codex、Claude Code 等 agent 时，默认由当前 agent 看材料、判断剪辑、写笔记并自行查漏，
不会因为设置里有 Key 就先调别的模型。FluentFlow 负责本机转录、截图、渲染和保存。当前 agent
确实无法完成时，再明确使用配置的模型兜底。按画面字幕和词表修正转录稿里听错的词、给英文录像配中文字幕，
也由当前 agent 在任务做完后、写笔记之前做：FluentFlow 把材料交给它，它改好交回，改动照样进转录稿、字幕文件和产出文件夹，
能逐条撤回。

想调整笔记写法，把不满意的地方、你改过的笔记或希望以后怎么写告诉自己的 agent。
agent 会先确认适用范围，再修改你的个人写法；只影响之后生成的随看笔记，已有笔记不自动重写。
「设置 → 写笔记」可以查看当前写法、修改来源，或撤回到以前的写法；撤回不调用模型。
没有 Claude、由文字模型写笔记时，读的也是这同一份写法（加上一句「只有转录文字、没有截图」），写出的笔记在 md、PDF 和飞书那份开头注明「由文字模型按转录稿写，没看画面」。复习笔记使用独立的写法。

## 能在什么机器上跑

- **macOS**：Apple 芯片（M 系列）转录走 GPU 加速。Intel Mac 也能装，转录走 CPU，会慢不少。
  不需要先装别的东西，FFmpeg、Node.js 和 Python 由安装脚本装进 FluentFlow 自己的数据文件夹。
- **Windows 10 / 11**：有 NVIDIA 显卡时走 GPU，没有就走 CPU。一条命令安装（`install.ps1`）把整个产品
  （代码、Python 环境、数据、FFmpeg、转录模型）放进你选的盘上的一个 `FluentFlow` 文件夹，默认推荐 C 盘以外
  剩余空间最大的盘；缺 Python 时给当前用户装一个（装在 C 盘，和普通装 Python 一样）。

磁盘预留约 8 GB，明细见下文「需要多少磁盘空间」。

## 安装

先把代码拿到本地。装了 git 的话：

```bash
git clone https://github.com/Userneima/fluentflow-local.git
cd fluentflow-local
```

没装 git 也可以：到 [Releases](https://github.com/Userneima/fluentflow-local/releases) 页面下载
最新版本的 Source code (zip)，解压后在终端里进入解压出来的文件夹。在一台全新的 Mac 上第一次
运行 `git`，系统会弹窗要求安装命令行开发者工具，点「安装」等它装完再重跑即可。

国内网络不用另外设置：安装时每样要下载的东西（Python 安装包、pip、npm、Node.js、说话人模型、
转录模型，Windows 上还有 FFmpeg）都有国内来源，安装脚本先试原站几秒，连不上或明显慢就改从镜像下载
（清华源、npmmirror、ModelScope、hf-mirror）。按固定校验值核对的有：Node.js、Windows 的 Python 安装包和
FFmpeg、说话人模型、npm 上的代码包；pip 装的 Python 库和转录模型只按版本（锁定文件或模型名）下载，不再
逐个核对文件哈希。没有国内来源的只有两处：macOS 缺 FFmpeg 时从 `ffmpeg.martin-riedl.de` 下载；机器上
没有任何合格 Python（3.10 到 3.14）时用 uv 装一个，uv 这个程序本身从 GitHub 下载。你自己设了
`PIP_INDEX_URL` 或 npm 的 registry 时按你设的来。

### macOS

```bash
bash launchers/macos/setup-local.sh
```

它会建虚拟环境、装 Python 和前端依赖、构建前端、在后台开始下载转录模型，最后在桌面生成
「FluentFlow Local.app」。装完双击桌面图标即可使用，不需要再开终端。桌面图标生成不了（比如桌面写不进去）
只提醒一句，安装照常完成。

整个过程不需要你回答任何问题，也不要密码。缺的 FFmpeg、Node.js 和 Python 装进 FluentFlow 自己的
数据文件夹，不经过 Homebrew。`--skip-desktop`
不生成桌面图标，`--skip-model` 不下转录模型（留到第一次转录时再下）。

Apple 芯片的 Mac 上，Python 依赖按 `requirements-local.lock.macos-arm64.txt` 安装，那是一份
实际测过的版本组合；Windows 按 `requirements-local.lock.windows-AMD64.txt`；Intel Mac 和 Linux 按 `requirements-local.txt` 的版本下限装最新的。依赖用 uv 装（比 pip 快得多），装不上 uv 时退回 pip。

转录模型（1.5 到 3 GB）在后台下载，安装不等它：装完就能打开页面，下完之前提交的录像在任务里显示
「正在下载转录模型」，下完自动接着转。进度写在数据目录的 `logs/model-download.log`；没下成时第一次转录会再下，
也可以手动运行 `scripts/stt_model.py fetch --mirror` 从镜像补下。

### Windows

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\launchers\windows\setup-local.ps1
```

同样是一次装完，同样不问问题。缺 FFmpeg 时从国内镜像下载（连不上再用 winget），缺 Python 时下载官方安装包给当前用户装上（原站和国内镜像挑快的）。用一条命令（发布包）装的，界面是发版时构建好的，不装 Node.js、不构建；git 检出的才下载 Node.js 免安装版在本机构建。
数据、FFmpeg、转录模型的位置按代码目录里 `.env` 写的来（`FLUENTFLOW_DATA_DIR`、`HF_HOME`）；一条命令安装会替你写好，
指向它的 `FluentFlow` 文件夹，单独运行这个脚本、`.env` 里没写时，数据在 `%APPDATA%\FluentFlow`，模型在用户目录的 Hugging Face 缓存。
检测到 NVIDIA 显卡时，它会把 CUDA 12 与 cuDNN 9 运行库装进这个虚拟环境；不需要装机器级
CUDA Toolkit，但显卡驱动要在。`-SkipModel` 不下转录模型。装完双击桌面上的
「FluentFlow Local」启动。

如果脚本装完 Python 或 Node.js 后提示找不到它们，关掉这个 PowerShell 窗口，开一个新的再运行一次。
Python 依赖按 `requirements-local.lock.windows-AMD64.txt` 装：在 GitHub 的 Windows 机器上装过、跑过全套测试的确切版本，覆盖 Python 3.10 到 3.14。

已经装好、只想补 GPU 运行库：

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-windows-gpu.txt
```

有显卡时转录用 large-v3，没有时自动降到 medium。运行库缺失会退回 CPU，并在启动
检查里说明缺什么。

### 手动安装

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-local.txt
npm install
npm run build:frontend
.venv/bin/python scripts/stt_model.py fetch
.venv/bin/python -m uvicorn backend.local_main:app --host 127.0.0.1 --port 8000
```

需要 Python 3.10 到 3.14 和 FFmpeg。AI 与飞书凭据在应用的设置页里填写。运行数据默认
保存在系统应用数据目录（macOS 是 `~/Library/Application Support/FluentFlow`），
不在仓库中。

## 第一次使用

1. 双击桌面上的「FluentFlow Local」。它在后台启动服务，然后在浏览器里打开
   `http://127.0.0.1:8000`。关掉浏览器标签不会停掉服务，再双击一次图标就回到页面。
2. 决定谁来写笔记：交给你自己的 agent（什么都不用填），或者在「设置 → 账号和 Key」填一个模型 API Key
   （下一节说明）。
3. 回到首页，贴一条视频链接，或者切到「本机文件」选一个文件，点「开始生成笔记」。15 分钟以内的短视频不剪气口，笔记写得短：讲了什么、按顺序几段写完。
4. 处理完的任务在「处理记录」里，点标题打开编辑器，可以改转录稿、改笔记；笔记里的截图能自己裁：鼠标移到图上点「裁剪」，拖框选要留的部分，PDF、飞书和产出文件夹里的图跟着变。md 和 PDF 都在产出文件夹里，导出到飞书靠设置里的自动导出，或者交给你的 agent；置顶的课在「正在学」里，点「继续学习」回到编辑器，在同一浏览器接着看。普通笔记点「看笔记」。点「详情」看剪辑报告、文件大小和字数，仍在等你判断的记录也可以点「去气口」。可以搜标题、文件名和笔记开头 240 个字符，在「有笔记」里勾「只看未学完」，或只看待你判断、有问题、进行中的记录；旧任务在「⋯」里点「不管了」就移出「有问题」，处理不了的点右侧的删除按钮直接删；从链接来的失败记录可以点「打开原链接」去平台上看原视频或图文。
5. 本机的录像，产出放在原片旁边的同名文件夹里（原片不动）：剪后视频、笔记的 PDF 和 md 版。只有字幕文件（.srt、.vtt）、
   没有视频的，交给你的 agent 按路径处理，笔记也放在字幕旁边的同名文件夹里，下面说的同步、挪位置都一样，只是字幕文件本身挪走后不会按文件名去找。想把产出和原片分开放，
   在放录像的文件夹里建一个「FluentFlow 产出位置.md」，写一行「产出位置：../2.剪后视频」这样的位置（相对这份文件所在的
   文件夹），里面子文件夹里的录像，产出就建在那个位置下同名的子文件夹里。原片和产出文件夹挪了位置，FluentFlow 会按
   文件名找回原片（核对是同一个文件），再照这条规则或在附近找到产出文件夹，接着同步。码率高的录像
   另有一份不剪的压缩版（要有硬件 HEVC 编码器，目前只认 Mac 的；Windows 上不出这一份）；转录稿、字幕和截图在「过程文件」里。
   文件夹里的字幕和转录稿只是副本，在那里改不会收回 FluentFlow，要改在编辑器里改；FluentFlow 更新它时，你改过的那份
   改名成「原名_我的修改-时间」留在旁边。md 版用 Obsidian 打开最好；在 Obsidian 里改它，
   停下一分钟后会同步回 FluentFlow，PDF 跟着更新。每次被覆盖的整篇旧版都按时间存在「过程文件/历史版本」里，
   文件名末尾写着是谁把它换掉的（网页编辑、Obsidian、agent、重写、飞书、恢复）；每次改了什么记在
   「过程文件/修改记录.md」，新的在最上面：时间、谁改的、改在哪一章、原文和改成，整篇换掉的只写字数变化。
   要找回某一版，跟你的 agent 说「这篇笔记少了内容，帮我找之前的版本」，它会列出各版的字数变化，你确认后
   恢复，任务里的笔记、md、PDF 和飞书那篇一起变回去；也可以自己把那份复制回来。在 Obsidian 里粘贴的图片，网页和 PDF 里看不到；Obsidian 的标注框（`> [!question] ……`）在 PDF 里印成带标签的引用块。

Bilibili 高清、YouTube 受限视频要登录才能下载。在「设置 → 拿到素材」里点「调整」，在「视频链接下载登录态」
里选你平时登录这些网站的浏览器，它会在本机读取那个浏览器的登录状态，不上传。macOS 上读取
Chrome、Edge、Brave 的登录态要解开浏览器的 Cookie 密钥，系统会弹出钥匙串访问的授权框，点「始终允许」
即可；较新版本的 Chrome 加了额外的保护，读取可能失败，这时换 Safari 或 Firefox，或者在浏览器里把
Cookie 导出成文件后用 `YT_DLP_COOKIES_FILE` 指定。读不到登录态时，链接会改为不带登录继续下载，
任务记录里会注明。这个选择存在本机服务里（偏好项 `video_cookies_browser`），AI 工具（MCP）提交的
链接也用它。

视频画面上烧着字幕时（访谈、播客剪辑常见），转录完会对照画面上的字幕修正转录稿里听错的人名、模型名、
英文和数字：先在本机把整条视频的字幕读出来，和转录稿逐句比，对不上的句子交给模型判断是不是听错，只在字幕清楚写出正确写法时替换。改好的
是转录稿本身，笔记、字幕文件、编辑页都用改好的版本。改了哪些可以问你的 agent「这条按字幕改了哪些词」，
改错的让它撤回。只在 macOS 上有（用系统自带的文字识别）；画面上没有字幕的视频只多花几秒就跳过。
从平台直接拿到字幕的链接不经过这一步。

转录完（有画面字幕时在按字幕修正之后）、写笔记之前，模型会读一遍转录稿，按录像所在系列的词表
（见下面「校正文档」那段）和前后文改正听错的名字和术语，比如「Cloud Cool」改成「Claude Code」、
「OpenCloud」改成「OpenClaw」。词表里没有的听错词也按前后文改，包括听成同音字的普通词（「签量式问卷」改成「轻量式问卷」）；
读着像听错、又拿不准是哪个词的，不改，在原处标「（存疑）」，模型的猜测记在修改记录里。只换听错的词，不改句子、不润色。
改的是转录稿本身，笔记、字幕文件、编辑页都用改好的版本；你在编辑页改过的句子不会被动。改了哪些、
哪处是按词表改的、哪处是按上下文判断的、哪处标了存疑，问你的 agent；改错的、标错的让它撤回。已经处理完的录像，补了词表
以后可以让 agent 对那一条重新做一遍。在网页上处理或明确交给后台时，开了 Claude 订阅用订阅，没有时用你设置里的文字模型；
交给 agent 处理的录像，按字幕修正、按词表修正和英文字幕翻译都由 agent 自己做，不用设置里的 Key，记录里写着是 agent 改的、用的什么模型。

B 站和 YouTube 视频最高下载 720p，够转写和截图用。链接下载不限大小，
下载前按平台给出的大小看磁盘空间够不够，不够会在提交后直接说明，不再先下载。

同一条链接（只差分享来源之类的跟踪参数也算同一条）正在排队或处理时，再提交不会重复下载，
直接回到那条任务；已经处理完的链接再提交时，会先确认是否真要再处理一次。

只想要视频文件、不要笔记时，贴好链接后点「只下载视频」：下载完就结束，视频放在同一个产出文件夹里，
处理记录显示「已下载」。

## 什么会离开这台电脑

转录、剪气口、抽帧都在本机完成。只有用到下面这些功能时才会连外部服务，而且只发那项功能需要的内容：
写笔记、对照画面字幕修正转录稿、按词表改正转录稿，发转录文本和标题给你选的模型服务商（没有 Key 时发给 Claude）；图文笔记把转录稿和截取的画面一起发给 Claude（用你自己的
Anthropic API Key）；导出飞书发笔记内容和截图到你的飞书，默认通过 `lark-cli` 以你本人的身份写入，没装
`lark-cli` 时才用你在设置里填的飞书应用；下载视频链接访问对应的视频平台。

抖音链接有一个例外：它经第三方解析服务下载，会把这条分享链接（只有链接本身，不含任何其他信息）
交给 `sph.miuistore.com` 换取下载地址；这个服务再从它自己的接口 `apikr.convry.com` 取结果，那一步
发过去的是它加密过的视频编号。不想让抖音链接经过第三方，就把视频下载到本机，用「本机文件」处理。

## 停止

关掉浏览器标签不会停掉服务，它还在后台跑着，下次双击图标会直接回到页面。要真正停掉它：

- macOS：再双击一次桌面上的「FluentFlow Local」，在弹出的对话框里点「停止服务」。有任务正在处理时它会
  先问你。正在导出的剪后视频会跟着停下，不会留在后台继续占着电脑。停掉后再打开，那些任务在原来的
  记录上从被打断的那一步接着做，做完的步骤不重做；被打断的那一步里已经拿到的模型回答直接沿用，不再花
  第二次钱（用 Claude 订阅写的笔记照旧整篇重写）；正在转录的会从头转录。用终端启动的，在那个终端窗口
  按 Ctrl+C。
- Windows：双击桌面上的「停止 FluentFlow Local」。服务在后台跑，启动器的窗口检查完、打开页面就关掉，关窗口不会停服务。

重启电脑也会停掉它；它不会开机自启。

## 处理途中合上电脑或断网

有任务在处理时，FluentFlow 会让电脑不因为放着不动而睡眠，但挡不住合上盖子、电量过低或你手动让它睡眠。
睡眠期间处理暂停，醒来后接着做，已经做完的部分不会丢。

转录、剪掉空白、导出视频、压缩都在本机做，断网不受影响。判断剪哪里和写笔记要连模型：判断剪哪里时连不上，
就只按音量剪；写笔记时连不上，这篇笔记会显示失败，联网后在处理记录里点「重做这一步」，断网前已经写好的
部分不会重新花钱；也可以在编辑页点「写笔记」整篇重写。用本机 Claude 订阅
写笔记的，失败提示会说明是连不上，不用重新登录。

处理途中想停下来：转录阶段在处理记录里点「⋯ → 取消任务」；转录完之后的剪辑、写笔记、压缩、发飞书，点
「⋯ → 停下这一步」。停下的任务显示「已停下」，旁边的「接着做」从停下的那一步开始，前面做完的不重做；
剪辑判断已经做完的，只重新导出，不再花钱让模型判断；停在一步中间的，这一步已经拿到的模型回答直接沿用。
某一步失败的任务显示「完成，但某一步失败」，点
「重做这一步」。编辑页顶部也有同样的入口。

## 谁来写笔记

转录在本机跑，不需要任何账号，也不花钱。笔记要用模型来写，有两种方式：

- **交给你自己的 agent**：已经在用 Claude Code 或 Codex 的话，什么都不用填。agent 通过
  FluentFlow 的 MCP 工具取到转录稿、截图和写法要求，写好后存回来。没有笔记的任务，编辑器里会
  给出一句可以直接复制给 agent 的话。把一段视频或链接直接交给它时，它发现 FluentFlow 没在跑，
  会自己在后台把服务启动起来（不打开浏览器页面），不用你先双击图标；起不来时它会告诉你日志在哪。
- **在 FluentFlow 里填一个模型 Key**：笔记在每个任务处理完时自动写好，费用由你的模型账号直接
  付，不经过我们。Key 都填在「设置 → 账号和 Key」：

- **文本模型**：推荐通义千问，也可以选 DeepSeek、Kimi、MiMo 或 OpenAI；在设置里选服务商，
  页面上有各家创建 Key 的地址。填好后每个任务处理完都会根据转录稿写一份笔记。
- **Anthropic API Key（可选）**：另外填上它，笔记改由 Claude 结合视频画面来写，能引用幻灯片和
  白板上的内容。Key 在 [Anthropic 控制台](https://console.anthropic.com/settings/keys) 创建。
- 一个 Key 都没有，处理完会得到转录稿、字幕和剪好的音视频，笔记交给你的 agent 来写。

Key 保存在本机的应用数据目录里，填完立即生效，不必重启。打开「设置」，每一步（拿到素材、剪辑、转录、写笔记、
产出和同步、你的 agent）一行写着现在是谁在做、怎么做，有要你处理的事排在最上面；点「调整」改这一步的选项。
写笔记用哪家模型、要不要区分讲话人、处理完要不要自动导出飞书，存在本机服务里：让 agent 提交的录像也照这几项处理，
agent 为某一条单独指定的除外。

每条录像在每个环节花了多久，在处理记录里每条「⋯ → 处理过程」的「各环节用时」里：最上面是从提交到做完的全程，下面每个做过的环节一行（排队、取素材、转录、修正转录稿、剪辑、写笔记、压缩副本、发飞书），剪辑再分成判断剪哪里、生成剪后视频、整理处理报告。失败的环节标「失败」，还在做的标「进行中」并往上数。你的 agent 写的笔记，从它取材料算到存好。几个环节同时进行时，各环节加起来会比全程长，卡片上会写明。

每次调用模型花了多少，在处理记录里每条「⋯ → 处理过程」的「模型用量」里：最上面是这条录像一共用了多少 token、
约多少钱，下面每一步（修正转录稿、剪辑、写笔记……）一行，写着用的哪个模型、调了几次、多少 token、约多少钱。
钱数按服务商官网公布的单价、用服务商收钱的币种算（DeepSeek 按人民币，分高峰、非高峰两档，按调用时间算；Anthropic 按美元），是估算，以服务商后台的账单为准；
价格表里没有的模型只显示 token。走 Claude 订阅的写「订阅，不按次计费」。不属于哪条录像的调用（检查 Key、整理笔记风格）在「设置 → 账号和 Key」最下面一行。问你的 agent 也能拿到同样的数。

转录常把同一类录像里的人名、模型名、英文术语听错时，在录像所在的文件夹（或它上面任意一层，几层都放了就一起读）放一份
`FluentFlow 校正文档.md`，写上正确写法和常被听成什么，转录完就会照它改正转录稿，写笔记时也照它写对。怎么做、什么词该放进去、
怎么分享给别人，见 [词表制作规则](docs/07-词表制作规则.md)。

处理完得到的笔记顺着讲者说的顺序写，适合边看视频边读（随看笔记）。看完以后想留一份学习、复习用的，
让你的 agent 写一份**复习笔记**（agent 自己写，不另花 FluentFlow 的模型额度；要 FluentFlow 自己的模型写也可以，跟它说一声）：它以你改过的随看笔记为底稿（你改对的词、问题框里你自己写的答案都会留下），
按主线和主题重新组织，同一件事只留一份；开头是一句话主线和知识地图，讲者的预测和判断单独标出，
最后是术语表、自测题和还没弄清的地方。正文不写出处，想知道某个点是录像哪里讲的，直接问 agent。它写在随看笔记旁边，
叫「<名>_复习笔记.md」，旁边一份 PDF。
读完觉得哪里不好，把意见告诉 agent，它只改那部分，不从头重写。随看笔记之后再改，复习笔记不会自动跟着变，要时让 agent 重新生成。

更多可配置项（端口、数据目录、
下载源等）在 `distribution/local.env.example` 里有说明，复制成仓库根目录的 `.env` 再改。

## 导出到飞书

导出有两种：在「设置 → 产出和同步」里打开处理完自动导出，或者让你的 agent 导出（`export_result`）。在同一处点「调整」，选飞书导出路线：

- **自动选择**（默认）：这台电脑装了并登录了 `lark-cli` 就用本机身份导出，否则用飞书应用导出。
- **本机身份导出**：装好飞书官方命令行工具 `lark-cli`（`npm install -g @larksuite/cli`）
  并运行 `lark-cli auth login` 登录，笔记会以你本人的身份写进「我的文档库」，不需要建应用。
- **飞书应用导出**：在[飞书开放平台](https://open.feishu.cn/app)建一个企业自建应用，开通云文档
  的创建与编辑权限，把 App ID 和 App Secret 填进「设置 → 账号和 Key」。文档建在「设置 →
  产出和同步」里填的飞书文件夹里（先把文件夹共享给这个应用并给编辑权限）；不填时建在应用自己的
  空间里，你本人可能打不开。

两条路线都会把笔记里的截图一起传上去。本机身份导出时，
笔记在飞书里和在 Obsidian 里看起来一样：问题框、提示框是飞书的高亮块（按图标区分是哪种框），表格保持
表格，跳到本篇某一章的链接点了就跳到飞书文档里的那一章。用本机身份导出过的笔记会和那篇飞书文档
保持同步：之后笔记有改动（在 FluentFlow 里改，或在 Obsidian 里改后收回），停下一分钟就更新同一篇
文档，只重写改过的那几章，没改的章节连同截图和你在飞书里留的评论都不动；再导出一次也是更新这一篇。
在飞书里改了也会收回来：每两分钟看一次飞书，那边停下一分钟后，只把飞书里改过的章节写回笔记（md 和 PDF
跟着更新），高亮块变回问题框、提示框，章节链接变回 Obsidian 的写法，在飞书里贴的图存进截图文件夹；没在飞书
里改的章节保持你原来的写法。两边都改了按章节合并：只在一边改的章节用那一边的，两边都改的章节以后改的为准，另一份另存在 md 旁边。任何一边被覆盖之前，被覆盖的
那一版都存进笔记旁的「过程文件/历史版本」；飞书那篇自上次同步后没人在飞书里改过，就不再另存一份（它和
FluentFlow 这边存的是同一份笔记）。飞书那篇被删了或打不开，这篇笔记就停止同步，任务里写明原因；
要重新同步就再导出一次，会新建一篇。
导出过的文档链接记在任务里，编辑器的导出按钮旁显示「已导出 · 打开」；用飞书应用导出的，再导出一次会新建一篇文档。导出失败时
提示会说明是哪一类问题（没装或没登录 `lark-cli`、缺哪项权限、凭证不对、文件夹找不到、请求太频繁）
以及下一步怎么做。AI 工具通过 MCP `export_result` 导出时，同样按这里选的路线和文件夹（偏好
`lark_export_route`、`lark_folder_token`），导出后的链接也会出现在编辑器里。

## 让 Claude Code、Codex 等 AI 工具调用它

笔记章节要和视频时间对齐时，直接让当前 agent 做：在 Codex 里就由 Codex 读笔记和带时间的转录稿、
交回章节时间表，不要求安装或登录 Claude，也不用另填模型 Key。它接手后，这条任务不会再由后台调用
Claude 对齐；只更新章节时间，不改笔记正文、文件或处理记录顺序。agent 写的笔记 FluentFlow 不会自己对齐，
任务做完时会提醒 agent 去对。已经对好的时间不准，告诉 agent「整篇重新对齐」，它会重读材料把每一节重对一遍。
编辑页播放剪后视频时，右侧笔记跟着播放进度高亮正在讲的那一节，一节很长时按播放进度在节内往下滚，讲到哪里大致就显示到哪里；标题栏的「笔记跟随」开关可以关掉。拿不准笔记里某句话是不是讲者原话时，选中它，选区旁会出现「看原话」，点一下播到录像里说它的那几句，并在左边的转录里标出来。

FluentFlow Local 自带一个 MCP 服务（让 AI 工具直接调用本应用的标准接口），AI 工具可以替你
提交视频、等待结果、读取和写笔记。这个接口要一个访问令牌才开，安装脚本已经生成好一串写进了仓库根目录的
`.env`（`FLUENTFLOW_ACCESS_TOKEN=` 那一行），后台服务和 MCP 服务都从这里读。

1. 一条命令安装已经替你注册好了：Claude Code、Codex 有命令行就注册，装了 OpenCode 的写进它的
   `opencode.json`（只动 `fluentflow-local` 这一条），端口不是 8000 时都带上地址。自己装的，打开应用左下角
   「菜单 → Agent 接入」，复制 Claude Code 或 Codex 的命令到终端运行一次。在这台电脑上
   不用填令牌，MCP 服务自己从 `.env` 读；面板顶部写着有没有 agent 连上。也可以直接照
   [AGENT_INSTALL.md](AGENT_INSTALL.md)「Run one command」一节最后那段的命令注册。
2. 想确认接通了，在仓库目录运行
   `.venv/bin/python scripts/check_mcp_server.py --backend-e2e`（Windows 为
   `.venv\Scripts\python.exe scripts\check_mcp_server.py --backend-e2e`）：它启动 MCP 服务、核对工具清单，
   再提交一段不写笔记的短文字稿走一遍提交、等待、读取，任务列表里会多出一条「MCP smoke transcript」。
   令牌默认从 `.env` 读。

## 在同一局域网的其他设备上打开

默认只有这台电脑能打开 FluentFlow Local，桌面图标启动时也只监听本机。要让同一网络的其他设备打开，
在 `.env` 里加一行 `FLUENTFLOW_ALLOW_NON_LOOPBACK=1`，然后在仓库目录手动启动：

```bash
.venv/bin/python -m uvicorn backend.local_main:app --host 0.0.0.0 --port 8000
```

再按上一节设置 `FLUENTFLOW_ACCESS_TOKEN`。其他设备用这台电脑的 IP 地址（例如 `http://192.168.1.5:8000`）
或它自己的 `.local` 名字打开页面，先在那台设备的「菜单 → Agent 接入」里填入同一串令牌：其他设备查看、
提交、修改都要带这个令牌，没填之前只能打开页面本身。没设令牌时，其他设备什么数据都拿不到。
令牌拦住的是没有它的人，网络里的流量本身没有加密，所以只在家里、自己的办公室这类可信网络上打开，
在咖啡馆、学校、公司公共 Wi-Fi 上不要开，用完把这一行删掉再重启。
FluentFlow 只回应发给本机地址、本机 IP 或本机 `.local` 名的请求；前面架了反向代理、要用别的名字打开时，
把这个名字写进 `.env` 的 `FLUENTFLOW_ALLOWED_HOSTS`。

## 更新到新版本

有新版本时，页面左下角会出现「新版本 vX」，下面就是这一份的更新命令，点「复制更新命令」拿去运行即可。
用一条命令（发布包）装的，也可以再运行一次当初那条安装命令：装在自选文件夹的不用再写位置，它会问正在运行的服务
装在哪，接着更新那一份（服务没在运行时按默认位置装；正在运行的是开发者自己的 git 检出时不接管，按默认位置装这一份）。
也可以直接对你的 agent 说「更新 FluentFlow」：它会把新版本下到旁边，保留 `.env`、任务记录、设置和模型，
停掉服务、换上新代码、补齐新版本要的依赖和模型，再重新启动；中间任何一步失败，就换回原来的版本并照常启动。
有任务正在处理时它不动，等任务做完再运行。数据、链接下载或模型的位置设在代码目录里面（包括写成相对路径的），
或者写法看不准它在哪时，它也不动，并说明是哪一项：更新会换掉整个代码目录。

更新被中途关掉或断电时：新代码还没放进来，原来的版本会被放回原位再照常判断；写了一半的拷贝没有更新标记，
下次运行会停下来说清是它，确认不要了删掉再运行，不会当成你的文件夹删掉。Windows 上整个 `FluentFlow`
文件夹挪到别的盘以后，`.env` 里的位置会在下次安装、或双击桌面图标启动时改成新位置，任务和模型跟着走。

用 git 检出的：

```bash
cd fluentflow-local
git pull
bash launchers/macos/setup-local.sh
```

Windows 同样是 `git pull` 后重新运行 `setup-local.ps1`。

## 出问题时

先跑一遍启动前检查，它会逐项说明缺什么、转录会走哪条路：

```bash
.venv/bin/python scripts/check_local_readiness.py
```

Windows 上是 `.venv\Scripts\python.exe scripts\check_local_readiness.py`。

服务日志在 `~/Library/Logs/FluentFlow/local.log`（Windows 是
`%LOCALAPPDATA%\FluentFlow\Logs\local.log`），每行开头是当时的时间。单个任务里每一步的判断写在该任务的处理记录里。
还解决不了，到 [Issues](https://github.com/Userneima/fluentflow-local/issues) 提问，附上检查
结果和日志末尾几十行；不要附 API Key、`.env` 或你的媒体文件。

## 需要多少磁盘空间

在一台 Apple Silicon Mac 上实测（2026-10-18）：

| | 占用 |
| --- | --- |
| Python 依赖（`.venv`，其中 PyTorch 约 0.6 GB，苹果芯片的转录引擎要用） | 1.7 GB |
| 前端依赖与构建产物 | 0.2 GB |
| 转录模型 large-v3-turbo（苹果芯片） | 1.5 GB |
| 说话人区分模型 | 0.04 GB |

产品自己占约 3.5 GB。加上系统层的 Xcode 命令行工具、Homebrew、FFmpeg 和 Node.js
（这台机器上量到约 2.8 GB），一台全新的 Mac 从零到跑完第一个任务约 6.5 GB。

用 NVIDIA 显卡转录的电脑下载 large-v3（约 3.1 GB）；只用 CPU 转录的电脑自动改用 medium（约 1.5 GB），
不会下载跑不动的那个模型。

之后每个任务还会在应用数据目录里留下剪后视频、截图和中间产物，随使用增长，没有上限：用了一个多月的
这台机器上约 20 GB，大头是各任务的产出（剪后视频多半和原片旁边文件夹里那份是同一个文件，删了也省不出空间）。
网页上传的原片默认一直保留，`FLUENTFLOW_SOURCE_RETENTION_DAYS` 可以设成到期清理。

模型从 Hugging Face 下载。那里连不上时安装脚本和服务启动时都会自动改用镜像 `hf-mirror.com`，
也可以用 `HF_ENDPOINT` 指定自己的源，或者给 `scripts/stt_model.py fetch` 加 `--mirror`。

## 卸载

```bash
bash launchers/macos/uninstall-local.sh            # 只卸程序
bash launchers/macos/uninstall-local.sh --models   # 连转录模型一起
bash launchers/macos/uninstall-local.sh --data     # 连任务数据一起
bash launchers/macos/uninstall-local.sh --all --dry-run   # 先看看要删什么
```

Windows 用 `launchers\windows\uninstall-local.ps1`，开关是 `-Models`、`-Data`、
`-All`、`-DryRun`。

默认只删程序：用一条命令（发布包）装的，整个代码目录连同虚拟环境一起删，更新失败时留在旁边的那份也删；用 git 检出的，只删虚拟环境、
前端依赖和构建产物，代码留着（里面可能有你的改动）。另外删安装时下载的 FFmpeg、Node.js，桌面启动器、日志、
给 agent 的 skill，并注销 Claude Code、Codex、OpenCode 里的 `fluentflow-local` 工具（只在它指向这份安装时）。这些重装就回来。
转录模型和任务数据各自需要显式开口：模型在 Hugging Face 的公共缓存里时，脚本只删本产品下载过的那几个目录；
任务数据删掉无法恢复，所以会再确认一次。数据目录里有 FluentFlow 认不出的文件时（比如数据目录指到了你自己也在用的文件夹），
只删 FluentFlow 自己的那些，认不出的留着，并列出来让你自己看着删；没有别的可删、只剩认不出的东西时也会列出来，不再只说「没有找到需要删除的东西」。`bin`、`models`、`logs` 这类常见名字的文件夹，里面装的也得是 FluentFlow 放的东西才删，你自己的同名文件夹不动。数据、链接下载或模型设在代码目录里面时，
代码目录不整个删，只删程序自己的部分。你自己复制或改名出来的代码文件夹（比如 `app.old`）不会被当成更新留下的那份删掉。

Windows 上用一条命令装进 `FluentFlow` 文件夹的，`-All` 删完后这个文件夹也不在了。也可以让你的 agent 替你卸载，
做法写在 [AGENT_INSTALL.md](AGENT_INSTALL.md) 的「Uninstalling」。

机器上原本就有的 FFmpeg、Node.js、Homebrew 和 Python 不会被动；Windows 上安装脚本替你装的 Python 也留着，
在「设置 → 应用」里可以自己卸载。

## Development

这是本地版的独立开发仓库，功能、构建、测试、启动器和文档都在这里维护。与 FluentFlow Hosted
的边界和跨仓库移植规则见 `docs/05-仓库边界.md`。

```bash
npm run lint:frontend
npm run build:frontend
npm run test:frontend
.venv/bin/python -m pytest tests/ -q
.venv/bin/python -m ruff check backend/ scripts/
```

`npm run build:frontend` 生成本地版由 `backend.local_main` 提供的 `frontend/dist-local`。
版本号只写在 `VERSION` 文件里，`package.json` 的 `version` 必须和它一致，CI 会比对。
每个 `FLUENTFLOW_*` 环境变量的含义和默认值列在 `docs/04-维护手册.md`。
不要提交该构建目录、`.env`、媒体、任务数据库或导出内容。

启动前的环境检查可以单独跑，它会说明转录会走哪条路、模型在不在本机：

```bash
.venv/bin/python scripts/check_local_readiness.py
```

## License

FluentFlow Local 使用 GNU Affero General Public License v3.0 或更高版本（AGPL-3.0-or-later）。如果你修改本项目并将其作为网络服务提供，AGPL 可能要求向该服务用户提供相应源代码；这不是法律意见，请阅读仓库中的 `LICENSE` 并自行取得法律建议。
