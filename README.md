# Hoshimi Python 服务端

> **TL;DR（一句话简介）**  
> 这是 Hoshimi Python 服务端的**开源源码库**。负责 HTTP/CONNECT 接入、TCP 游戏网关、UDP 战斗服务、业务玩法逻辑、本地 GM 管理后台，以及客户端扩展（Hoshimi-EXT）的日志采集接收。

> [!WARNING]
> **重要认知同步**：  
> 本仓库是**纯源码仓库**，不是开箱即用的游戏整合包！  
> 运行必须依赖游戏客户端的 `tolua.dll` 和解包好的 Lua 脚本。  
>  如果你只是想痛快玩游戏，请直接前往下载 [Go 编译成品版](https://github.com/AGHoshimi/Hoshimi/releases)。

---

## 快速导航

- [目录结构速览](#目录结构速览)
- [环境要求](#环境要求)
- [三步准备客户端资源](#三步准备客户端资源)
- [配置说明](#配置说明)
- [启动与 GM 访问](#启动与-gm-访问)
- [客户端扩展接入（Hoshimi-EXT）](#客户端扩展接入hoshimi-ext)
- [独立诊断模式（不启动服务端）](#独立诊断模式不启动服务端)
- [诊断包与运行日志](#诊断包与运行日志)
- [核心玩法修改注意事项](#核心玩法修改注意事项)
- [故障秒查表](#故障秒查表)

---

## 目录结构速览

```text
E:\Hoshimi\Hoshimi-public-py/
├── server.py                   # 启动入口（连接分发与主逻辑）
├── config.py                   # 核心配置文件（路径、端口、版本）
├── client_ext.py               # 独立诊断脚本 & 扩展加载控制端
├── protocol_map.json           # 协议 ID 与名称映射表
├── agl_server/                 # 服务端核心代码包
│   ├── client_session.py       # 游戏进程生命周期与扩展管理
│   ├── proto_bridge.py         # Lua/DLL 交互协议桥
│   ├── native_protocol.py      # 原生协议编解码
│   ├── auto_responder.py       # 协议映射与兜底应答逻辑
│   ├── account_*.py            # 账号登录、注册与持久化
│   ├── battle_*.py             # 单人/联机战斗逻辑
│   ├── gm_admin.py             # GM 后台接口
│   └── diagnostic_bundle.py    # 诊断包生成与导出
├── gm_web/                     # GM 网页前端资源
└── rescouces/                  # 辅助资源、依赖说明与证书脚本
```

> [!NOTE]
> 仓库内**不包含**：真实账号存档、GM 备份、玩家聊天、本地私人配置、证书私钥、游戏安装包、`tolua.dll`、解包 Lua 脚本及逆向工具。

---

## 环境要求

在动手前，请确保你的机器满足以下硬性条件：

1. **操作系统**：Windows 64 位，使用 **PowerShell 7** (`pwsh`)。
2. **Python 版本**：**Python 3.10+**，且必须是 **64 位（x86_64）**。
3. **游戏资源**：版本匹配的 PC 客户端、`tolua.dll` 以及解包出的 Lua 导出文件。
4. **依赖极简**：服务端核心**仅使用 Python 标准库**，完全不需要执行 `pip install` 安装第三方包！

 **64 位 Python 快速自检命令**：
```powershell
python --version
python -c "import struct; print(struct.calcsize('P') * 8)"
```
> 第二条命令输出必须为 `64`。如果输出 32，后续加载 `tolua.dll` 会直接崩溃。

---

## 三步准备客户端资源

仓库不自带游戏文件和 Lua 提取工具，你需要按以下三步对齐资源：

### 1. 搞定 Lua 脚本
- **推荐做法**：先下载 [Hoshimi 编译版](https://github.com/AGHoshimi/Hoshimi/releases) 执行 `prepare`，执行完后在运行目录下找到 `runtime/lua` 文件夹。
- **配置指向**：可以在本地新建 `config_local.py` 将 `LUA_SRC_DIR` 指向该目录；或者直接把里面的所有 Lua 脚本复制到本仓库根目录的 `extracted_lua/` 文件夹下。
-  确保目录内包含 `p10_pb` 等核心协议依赖模块，版本必须与客户端一致。

### 2. 确认 `tolua.dll`
- 检查你的游戏安装目录中是否存在：  
  `AetherGazer_Data\Plugins\x86_64\tolua.dll`

### 3. 确认游戏静态资源
- 检查你的客户端资源目录是否完好：  
  `AetherGazer_Data\StreamingAssets\Windows\`

---

## 配置说明

配置加载优先级：**`config_local.py`（最高） > 环境变量 > `config.py` 默认值（最低）**。

### 推荐方式：创建本地配置文件 `config_local.py`
在仓库根目录新建 `config_local.py`（该文件已在 `.gitignore` 中，不会被误提交）：

```python
from pathlib import Path

# 1. 游戏客户端根目录（包含 AetherGazer.exe 的目录）
GAME_CLIENT_DIR = Path(r"D:\Games\AetherGazer")

# 2. 派生路径（修改了 GAME_CLIENT_DIR 时，建议同时指明以下两项）
STREAMING_ASSETS_DIR = GAME_CLIENT_DIR / "AetherGazer_Data" / "StreamingAssets" / "Windows"
TOLUA_PATH = GAME_CLIENT_DIR / "AetherGazer_Data" / "Plugins" / "x86_64" / "tolua.dll"

# 3. Lua 脚本目录（可指向 Hoshimi 编译版的 runtime/lua）
LUA_SRC_DIR = Path(r"D:\Hoshimi\runtime\lua")

# 4. 监听地址与自动化开关
HOST = "127.0.0.1"
AUTO_LAUNCH_CLIENT = True  # 开服后是否自动启动并注入游戏；纯开服或远程开服请改成 False
```

### 备用方式：通过环境变量配置

```powershell
Set-Location E:\Hoshimi\Hoshimi-public-py
$env:AGL_CLIENT_DIR = 'D:\Games\AetherGazer'
$env:AGL_HOST = '127.0.0.1'
```

### 完整配置字典

| 配置项 / 环境变量 | 默认值 | 作用说明 |
| :--- | :--- | :--- |
| `AGL_CLIENT_DIR` | `D:\Games\AetherGazer` | 游戏根目录 |
| `AGL_STREAMING_ASSETS_DIR` | 由客户端路径推导 | Windows 静态资源目录 |
| `AGL_TOLUA_PATH` | 由客户端路径推导 | 64 位 `tolua.dll` 路径 |
| `AGL_HOST` | `0.0.0.0` | 服务端监听 IP（本机单人玩建议改 `127.0.0.1`） |
| `AGL_HTTP_PORT` | `8080` | HTTP/CONNECT 登录网关与 GM 端口 |
| `AGL_TCP_PORT` | `5001` | 游戏 TCP 逻辑网关 & UDP 战斗端口 |
| `AGL_ENABLE_HTTPS` | `0` | 是否启用旧版 HTTPS 模式（`1` 为开启） |
| `AGL_HTTPS_PORT` | `443` | 旧版 HTTPS 端口 |
| `AGL_CLIENT_VERSION` | `307` | 客户端协议内部版本号 |
| `AGL_CLIENT_VERSION_NAME` | `v5.2.0` | 客户端版本名称展示 |
| `AGL_RESOURCE_MODE` | `proxy` | 资源下载模式：`proxy` 本地转发；`direct` 直连官方 CDN |
| `AGL_HOTFIX_URL` | 本机 `http://<HOST>:<PORT>/hotfix/` | 热更新地址 |
| `LUA_SRC_DIR` | `extracted_lua/` | **仅支持在 config_local.py 中配置** |
| `AUTO_LAUNCH_CLIENT` | `True` | **仅支持在 config_local.py 中配置**（是否自动拉起游戏） |
| `CLIENT_EXT_DLL` | 根目录下 `HoshimiExt.dll` | **仅支持在 config_local.py 中配置**（扩展 DLL 路径） |

---

## 启动与 GM 访问

### 1. 运行自检与启动
在 PowerShell 7 中执行：

```powershell
Set-Location E:\Hoshimi\Hoshimi-public-py

# 步骤 A：环境自检（确保缺少依赖时能提前报警）
python -B -c "from config import validate_environment; ok, issues = validate_environment(); print('\n'.join(issues) or ' 基础环境检查通过'); raise SystemExit(0 if ok else 1)"

# 步骤 B：启动服务
python -B server.py
```

> [!TIP]
> 为什么总是加 `-B`？  
> `-B` 可以阻止 Python 生成 `__pycache__` 字节码文件，保持工作区绝对干净。

### 2. 服务启动流程
1. 环境合法性检查；
2. 核心协议与映射表自检；
3. 绑定并监听 HTTP (8080)、TCP (5001)、UDP (5001)；
4. 若全部成功且 `AUTO_LAUNCH_CLIENT=True`，自动拉起游戏客户端并注入扩展 DLL；
5. 按 `Ctrl+C` 可安全退出服务端。

### 3. 打开 GM 管理后台
服务启动后，浏览器访问：  
 [http://127.0.0.1:8080/gm/](http://127.0.0.1:8080/gm/)  
*(若修改了 `AGL_HTTP_PORT`，请替换对应端口)*  
后台具备回环校验、同源与 Host 头校验，保障本机安全性。

> [!IMPORTANT]
> 本仓库只包含服务端，**不自带客户端一键切服补丁脚本**。请配合发布仓库的 `scripts/switch-client.ps1` 将客户端指向本地服。

---

## 客户端扩展接入（Hoshimi-EXT）

服务端已无缝集成客户端 Native 扩展，实现对深空之眼客户端深层运行状态的全面捕获：

### 工作机制
- **全自动注入**：服务监听全部就绪后，启动 `AetherGazer.exe`，轮询等待其加载 `tolua.dll`，随后立即将 `HoshimiExt.dll` 注入游戏进程。
- **双向无损采集**：
  - 拦截并捕获 `lua_pcall` 抛出的全部 Lua 运行时报错；
  - 拦截 Windows `OutputDebugStringA/W` 原生调试输出；
  - 同时独占捕获并落盘三份底层日志：Unity 引擎日志（`-logFile`）、进程 `stdout` 与 `stderr`。
- **独立进程生命周期**：
  - 游戏关了，服务端依然正常运行，绝不强行退出；
  - 服务端停服时，会优雅等待采集通道收尾排空，**绝不强杀游戏进程**；
  - 采集意外中断或断开时，仅记录日志，服务本身保持稳健。
- **日志归档位置**：
  - 每次启动会在 `logs/` 下创建与当次运行日志同名的文件夹（如 `logs/2026-12-05T19-27-06/`）。
  - 内含：`<会话ID>.jsonl`、`<会话ID>.summary.json`、以及 3 份原始流日志。

---

## 独立诊断模式（不启动服务端）

如果你只想单独排查客户端问题，不想开服务器，可以直接用 `client_ext.py` 进行独立采集。

> **前置条件**：先通过客户端切服脚本配置好客户端，确保使用绝对路径执行：

```powershell
python -B .\client_ext.py `
  --launch `
  --target-exe "D:\Games\AetherGazer\AetherGazer.exe" `
  --dll "E:\Hoshimi\Hoshimi-EXT\dist\HoshimiExt.dll" `
  --out "E:\Hoshimi-Temp\sessions" `
  --startup-timeout 120 `
  --duration 60
```

### 参数速查

| 参数 | 是否必填 | 默认值 | 作用说明 |
| :--- | :---: | :---: | :--- |
| `--launch` | 二选一 | - | 新建并拉起游戏进程 |
| `--pid` | 二选一 | - | 接入已在运行中且已加载 `tolua.dll` 的游戏 PID |
| `--target-exe` | `--launch` 时必填 | - | 游戏 `AetherGazer.exe` 的绝对路径 |
| `--dll` | 必填 | - | `HoshimiExt.dll` 的绝对路径 |
| `--out` | 必填 | - | 会话日志与摘要输出目录 |
| `--startup-timeout` | 选填 | `120` | 等待游戏加载 tolua.dll 的最大超时（秒，范围 1~3600） |
| `--duration` | 选填 | `60` | 采集持续秒数（`0` 代表一直采集直到游戏退出或手动中断） |
| `--client-arg` | 选填 | 无 | 透传给游戏启动参数（可多次指定；有空格用引号包裹） |

### 采集边界与技术红线
1. **报错观测点**：仅拦截 SHA-256 匹配的 `tolua.dll` 中的 `lua_pcall` 错误和原生 `OutputDebugString`。已被游戏内部 catch 处理的异常也会被记录，**不代表游戏原生崩溃**。
2. **截断保真**：单条文本最多截断前 1024 字节；非法编码转 Base64 存储；不强行调用 Lua 栈追踪，避免对游戏线程产生二次负荷。
3. **单实例限制**：同一个游戏进程生命周期内只支持单次会话。

---

## 诊断包与运行日志

通过 GM 管理页面的 **「诊断包」** 功能，可以一键预览并打包下载完整的排错 ZIP 包：

- **打包范围**：
  1. 白名单配置摘要（无泄漏敏感数据）；
  2. 服务端控制台日志（`logs/` 下轮转日志，单文件 10MB，最多保留 3 份历史）；
  3. 客户端 Native 采集日志（`hook-logs/` 目录）；
  4. 游戏客户端崩溃日志（`CrashSightLog/`）。
- **额度与安全策略**：
  - 预览快照有效期 10 分钟，生成后内容锁定，所见即所得；
  - 三类日志来源各设 8MB 上限（总计最多 24MB），单文件超 4MB 自动截取末尾并明确标注；
  - 严禁抓取软链接与越界路径；
  - **特别提醒**：日志文件包含原始报错文字，**不进行自动脱敏**。向他人或公开社区分享诊断包前，请自行解压检查是否包含私人信息！

---

## 核心玩法修改注意事项

如果你需要对核心玩法业务逻辑进行二次开发或修复，请务必遵守各模块的业务约束（代码位于 `agl_server/`）：

| 玩法模块 | 对应业务源码 | 必须坚守的业务事实与约束 |
| :--- | :--- | :--- |
| **扭曲梦境** | `dream_advance.py` | 严格按周期、难度、Boss 保存积分与角色锁定状态。<br>旧版未带难度的 `100:stage` 记录保留原样，不得主观臆测补分；领奖判定不明确时暂停当期，换期后自动恢复。 |
| **介质攫取** | `equip_seizure.py` | 仅认可结算战报中的真实波次；同日累计得分只按最高分增长差额累加。严禁虚增分数。 |
| **多维变量** | `polyhedron_game.py` | 凭借「局号 + 节点快照」坚决拒绝跨局结算；特殊房间返回后即时扣除对应进入次数；商店与招募严格记账。<br>遇到 NPC 血量缺失（如 A-02 关卡）时坚决拒绝结算。 |

---

## 故障秒查表

遇到问题先别慌，对号入座查下表：

| 现象 | 90% 的原因 | 对应解决办法 |
| :--- | :--- | :--- |
| 启动报 DLL 不存在 | `TOLUA_PATH` 配置路径不对 | 核对客户端路径，确保 `AetherGazer_Data\Plugins\x86_64\tolua.dll` 存在 |
| 加载 DLL 报错 / Crash | Python 不是 64 位，或缺失运行库 | 重新下载 64 位 Python 3.10+，安装 VC++ Redistributable 64 位运行库 |
| Lua 报错找不到模块 | Lua 提取目录残缺或版本不符 | 确认 `LUA_SRC_DIR` 指向完整的 `runtime/lua` 目录，检查包含 `p10_pb` |
| 启动报端口被占用 | 8080 或 5001 端口被其他程序抢了 | 用 `netstat -ano \| findstr 8080` 查占用进程并关掉，或在配置中改端口 |
| GM 页面进不去 | 端口错误或使用了非本机 IP | 确认服务端成功开服；使用 `http://127.0.0.1:8080/gm/` 本机地址打开 |
| 客户端连不上本地服 | 切服补丁没生效或防火墙拦截 | 重新运行切服脚本；检查 Windows 防火墙是否放行了 8080 与 5001 端口 |
| 游戏内资源下载报错 | 官方资源已下架或模式设置有误 | 检查 `AGL_RESOURCE_MODE` 是否为 `proxy`；检查网络与官方资源源连通性 |
| 游戏没自动开 / 没日志 | 自动启动被关闭或缺少扩展 DLL | 检查 `AUTO_LAUNCH_CLIENT` 是否为 `True`，确保根目录有 `HoshimiExt.dll` |

---

## 许可证说明

本项目遵循 [LICENSE](LICENSE) 开源协议，第三方开源软件与引用声明见 [THIRD_PARTY_NOTICES.txt](THIRD_PARTY_NOTICES.txt)。  
游戏本体、美术素材、客户端程序及相关商标均归原版权方所有，本仓库仅供编程研究与技术学习交流。