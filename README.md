# Hoshimi Python 服务端

本仓库保存 Python 服务端核心源码：HTTP/CONNECT 接入、游戏 TCP 网关、战斗 UDP、协议编解码、账号与玩法逻辑、本机 GM 网页，以及客户端扩展的采集接收端。

本项目是源码运行版本，依赖匹配的游戏客户端 DLL 和 Lua 数据；仅下载本仓库不能直接运行。Go 编译版说明由其他仓库维护。

## 目录说明

| 文件或目录 | 用途 |
| --- | --- |
| server.py | 启动入口，连接与协议分发位于 `agl_server/server.py` |
| config.py | 路径、网络、客户端版本及资源配置 |
| client_ext.py、agl_server/client_session.py | Windows x64 游戏启动、扩展加载、采集接收及服务生命周期管理 |
| agl_server/ | 服务端业务、协议、存档和玩法模块 |
| agl_server/proto_bridge.py、agl_server/native_protocol.py | Lua/DLL 桥与原生协议 |
| agl_server/auto_responder.py、protocol_map.json | 协议映射及兜底应答 |
| agl_server/account_*.py、agl_server/user_storage.py | 账号认证、初始化、持久化 |
| agl_server/battle_*.py、hero_*.py、resident_*.py 等 | 按领域划分的玩法 |
| agl_server/hotfix.py、agl_server/cdn_connection.py | 热更新与资源接入 |
| agl_server/gm_admin.py、gm_web/ | 本机 GM 接口与页面 |
| agl_server/diagnostic_bundle.py、agl_server/diagnostic_logging.py、agl_server/client_diagnostic_logs.py | 诊断包预览与下载、运行日志捕获、客户端采集日志收集 |
| rescouces/requirements.txt | 核心依赖说明 |
| rescouces/scripts/gen_cert.ps1 | 旧 HTTPS 模式证书生成 |
| LICENSE、THIRD_PARTY_NOTICES.txt | 许可与第三方声明 |

不包含：真实账号、聊天、GM 备份、本机配置、证书私钥、游戏安装包、DLL、extracted_lua、逆向工具及测试资源。protocol_map.json 是服务端所需协议映射，随源码提供。

## 环境要求

- Windows，PowerShell 7。
- Python 3.10+，必须为 x86_64 的 64 位解释器。
- 匹配版本的 Windows 游戏客户端、tolua.dll 和 Lua 导出文件。
- 核心仅使用 Python 标准库，无须 pip 安装第三方包。资源提取与客户端补丁工具的依赖不属于核心依赖。

~~~powershell
python --version
python -c "import struct; print(struct.calcsize('P') * 8)"
~~~

第二条命令应输出 64。

## 准备客户端资源

1. 准备与协议及 Lua 数据匹配的 Windows 游戏客户端。使用 Hoshimi 编译版完成资源准备后，Lua 数据位于其运行目录下的 runtime/lua（默认在 Hoshimi.exe 旁；自定义运行目录时以实际路径为准）。
2. 确认存在 AetherGazer_Data\Plugins\x86_64\tolua.dll。
3. 在 config_local.py 中将 LUA_SRC_DIR 指向上述 runtime/lua，或把完整 Lua 文件复制到本仓库根目录 extracted_lua。Python 不会自动发现 Hoshimi 的运行目录；协议桥需要 p10_pb 等协议模块及相关依赖，须确认该目录包含完整且版本匹配的文件。
4. 确认 AetherGazer_Data\StreamingAssets\Windows 中的客户端资源可用。

仓库没有附带游戏资源、Lua 提取工具或一键资源准备脚本。不同版本的 DLL、Lua 和协议混用可能导致启动、编码或玩法错误。

## 配置

客户端路径可通过环境变量设置：

~~~powershell
Set-Location E:\Hoshimi\Hoshimi-public-py
$env:AGL_CLIENT_DIR = 'D:\Games\AetherGazer'
$env:AGL_HOST = '127.0.0.1'
~~~

需要指定 Lua 路径时，在仓库根目录创建 config_local.py（已被 Git 忽略）：

~~~python
from pathlib import Path

GAME_CLIENT_DIR = Path(r"D:\Games\AetherGazer")
STREAMING_ASSETS_DIR = GAME_CLIENT_DIR / "AetherGazer_Data" / "StreamingAssets" / "Windows"
TOLUA_PATH = GAME_CLIENT_DIR / "AetherGazer_Data" / "Plugins" / "x86_64" / "tolua.dll"
LUA_SRC_DIR = Path(r"D:\Hoshimi\runtime\lua")
HOST = "127.0.0.1"
~~~

示例假设 Hoshimi 编译版运行目录为 D:\Hoshimi，请替换为实际路径。本地配置在默认值和环境变量之后加载，同名配置以本地配置为准。覆盖 GAME_CLIENT_DIR 时，要同时设置依赖它的两个路径，如示例所示。

| 环境变量 | 默认值 | 用途 |
| --- | --- | --- |
| AGL_CLIENT_DIR | D:\Games\AetherGazer | 客户端根目录 |
| AGL_STREAMING_ASSETS_DIR | 由客户端路径推导 | Windows 资源目录 |
| AGL_TOLUA_PATH | 由客户端路径推导 | x64 tolua.dll |
| AGL_HOST | 0.0.0.0 | 监听地址，本机使用可改 127.0.0.1 |
| AGL_HTTP_PORT | 8080 | HTTP/CONNECT |
| AGL_TCP_PORT | 5001 | 游戏 TCP 与战斗 UDP |
| AGL_ENABLE_HTTPS | 0 | 启用旧 HTTPS 模式 |
| AGL_HTTPS_PORT | 443 | 旧 HTTPS 端口 |
| AGL_CLIENT_VERSION | 307 | 客户端版本参数 |
| AGL_CLIENT_VERSION_NAME | v5.2.0 | 客户端版本名 |
| AGL_RESOURCE_MODE | proxy | proxy 本地转发；direct 官方 CDN |
| AGL_HOTFIX_URL | 本机 HTTP 端口下 /hotfix/ | 热更新地址 |
| AGL_RESOURCE_DOWNLOAD_URL | config.py 中的官方资源地址 | 资源下载上游 |

版本值是现有源码默认配置，不代表兼容所有版本。LUA_SRC_DIR、CLIENT_EXT_DLL、AUTO_LAUNCH_CLIENT 只能通过 config_local.py 覆盖，没有专用环境变量。

## 启动与访问

~~~powershell
Set-Location E:\Hoshimi\Hoshimi-public-py
python -B -c "from config import validate_environment; ok, issues = validate_environment(); print('\n'.join(issues) or '基础环境检查通过'); raise SystemExit(0 if ok else 1)"
python -B server.py
~~~

启动顺序：基础环境检查、协议自检、监听 HTTP/TCP/UDP，全部就绪后按配置启动游戏并接入扩展。默认端口为 8080、5001、5001，启用旧 HTTPS 时才使用 443；证书加载或端口绑定失败时结束启动。基础环境检查不代替完整启动验证。按 Ctrl+C 停止。

本机 GM 页面地址为 http://127.0.0.1:8080/gm/，HTTP 端口变化时相应调整。GM 校验回环来源、本机 Host 与同源请求。

客户端需要匹配的接入配置或配套脚本。本仓库没有附带客户端切换脚本，启动服务不会自动完成客户端接入配置。

### 诊断包与运行日志

GM 的“诊断包”页面按时间预览并下载 ZIP，内容包括白名单配置摘要、源码运行标识、协议兜底累计快照，以及三类日志：服务端 `logs/`、客户端采集日志、`GAME_CLIENT_DIR/CrashSightLog/`。预览有效期 10 分钟，重新生成会替换旧预览；下载内容与预览一致，不自动上传。

`python -B server.py` 同时把控制台输出保存为 `logs/` 下带时间戳的日志，单文件 10 MiB，保留三份轮转文件。

普通日志按行时间筛选，无可识别时间时按文件修改时间选择并提示。HOOK JSONL 按 `observed_filetime` 筛选，摘要和原始文件按会话窗口相交纳入快照，可能包含范围外内容，空文件也保留；ZIP 保留 `hook-logs/<运行目录>/`，兼容旧 `logs/client/`。HOOK 只检查最多 64 个运行目录及 64 个会话，收集至多 64 个文件，拒绝链接和日志内指定的路径。

每文件读取不超过 4 MiB，大文件保留末尾，JSONL 另用少量首段判断会话时间并计入额度；超限摘要整份跳过。三个来源各有 8 MiB 独立额度，合计 24 MiB。缺失、读取失败、截断或字符替换都会提示。不会额外收集完整配置、存档或 SDK 缓存；日志保留原文件名，不进行自动脱敏，ZIP 原始流以预览的解码文本保存，磁盘原字节不改写。分享前请逐项检查。实现入口为 `agl_server/diagnostic_bundle.py`、`agl_server/client_diagnostic_logs.py`；调试与验证请使用隔离目录。

## 客户端扩展接入

全部监听就绪后，服务端默认启动 `GAME_CLIENT_DIR/AetherGazer.exe`，等待 `tolua.dll` 后注入 `CLIENT_EXT_DLL`，由同一进程接收 Lua 错误和 Windows 原生调试输出，并保存 Unity、stdout、stderr 三份原始日志。采集跟随本次游戏或服务端生命周期，没有日常采集时限。

- DLL：把 Hoshimi-EXT 构建的 `HoshimiExt.dll` 放在 `server.py` 同级，或在 config_local.py 设置 `CLIENT_EXT_DLL`。公共 Python 源码不包含二进制文件。
- 生命周期：游戏退出后服务端继续运行，不自动重启游戏；停服时先完成采集收尾，保留游戏进程；接入、通信或保存失败时显示原因并保持服务运行。
- 只开服或远程开服：在 config_local.py 设置 `AUTO_LAUNCH_CLIENT = False`。游戏电脑仍需要本机接收端。
- 日志：每次运行在 `logs/` 下按实际运行日志文件名去掉 `.log` 建立目录，保存 `<会话 ID>.jsonl`、同名 `.summary.json` 及三份原始日志；例如 `2026-12-05T19-27-06.log` 对应 `logs/2026-12-05T19-27-06/`。

首次 start 确认后，新 DLL 通过真实 A/W API 各发送一条 `origin=collector_probe` 自检，目标调用标为 `origin=target`。`received_events` 包含自检，`native_debug_events` 只计目标来源；兼容旧 DLL 缺省的 target 来源。摘要 `coverage` 单独记录自检、游戏输出是否可见、末尾是否收到排空确认，以及原始文件的存在状态、大小、修改时间和是否仍可能增长。尚未开始、旧 DLL 不支持自检、零游戏输出和正常排空分别记录，不混称为采集通过；`started_filetime`、`ended_filetime` 是控制端会话时间。

### 独立诊断命令

`client_ext.py` 可单独运行，不启动服务端、不读取配置或账号存档，仅使用标准库，无需 C++ 开发宿主。先关闭服务端的自动启动并完成客户端接入配置，再执行；路径均须为绝对路径：

~~~powershell
python -B .\client_ext.py --launch --target-exe D:\Games\AetherGazer\AetherGazer.exe --dll E:\Hoshimi\Hoshimi-EXT\dist\HoshimiExt.dll --out E:\Hoshimi-Temp\Hoshimi-EXT\sessions --startup-timeout 120 --duration 60
~~~

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| --launch / --pid | 必选其一 | 直接启动指定 EXE；或接入已运行且已加载 tolua.dll 的目标 |
| --target-exe、--dll、--out | 必填 | 游戏 EXE、扩展 DLL、会话输出目录 |
| --startup-timeout | 120 | 等待 tolua.dll 的秒数，范围 (0, 3600]，不占采集时长 |
| --duration | 60 | 采集秒数，范围 [0, 3600]；0 表示持续至游戏退出或中断 |
| --client-arg | 无 | 传给游戏的一个参数，可重复；含空格时用 PowerShell 引号包围整个参数 |

控制端只跟踪本次创建的进程，不扫描已有游戏，也不追踪启动器子进程，应直接指定游戏 EXE。`-logFile` 由控制端管理，不能另外传入 `-logFile` 或 `-nolog`。

### 覆盖边界

- 观测点只有匹配 SHA-256 的 `tolua.dll` 的 `lua_pcall` 返回错误，以及 `OutputDebugStringA/W`。可能包含已被游戏处理的错误，不能作为原生崩溃结论。
- 字符串只复制前 1024 字节，非法编码用 Base64 保存；不调用 tostring 或 traceback，不保证完整 Lua 栈，也不保证覆盖最早的初始化调用。
- 同一目标进程只支持一次会话。停止或失败后 Hook 保留并转发原函数，重新接入需重启目标。
- 采集中目标退出记为 `client_exited`，管道关闭而目标仍存活记为 `disconnected`，控制端退出码均为 1。
- 原始日志由游戏进程写入，控制端结束后仍可增长；摘要记录收尾时的文件状态快照，不代表文件已封口。

协议字段、会话阶段和验证记录在 Hoshimi-EXT 的 `docs/protocol.md`、`docs/validation.md` 维护；原生现场另用 EXT 的 `scripts/capture-native-dump.ps1`，见 `docs/native-dumps.md`。

## 可选旧 HTTPS 模式

默认不需要证书。使用旧模式时：

~~~powershell
pwsh -File .\rescouces\scripts\gen_cert.ps1
$env:AGL_ENABLE_HTTPS = '1'
python -B server.py
~~~

证书和私钥生成在仓库根目录，已被 Git 忽略。信任证书与客户端重定向须按实际接入方案配置，生成证书本身不完成接入。

## 存档与备份

账号、聊天、GM 操作及备份等数据位于 data/，整个目录被 Git 忽略。协议覆盖报告位于 rescouces/protocol_coverage.md；运行时客户端补丁备份位于 rescouces/client_patch_backup/，也不提交。

停服后备份整个 data/；恢复前先备份现状。本仓库未复制原工作目录真实账号，不会自动继承旧存档。本机配置与证书需要单独保管。

### 玩法修改约束

梦境、介质攫取和多维变量的业务事实分别由 `agl_server/dream_advance.py`、`agl_server/equip_seizure.py` 与 `agl_server/polyhedron_game.py` 管理。修改这些玩法时，应同时核对开战快照、缓存应答前的有效性校验、领奖幂等、协议推送顺序和写盘失败后的会话状态；不能只检查函数登记或语法。

- 扭曲梦境按周期、难度和 Boss 保存积分及角色占用。旧 `100:stage` 记录没有难度归属，原数据保留，不猜测补入新积分；旧领奖记录无法判定归属时暂停当期领奖，换期后恢复。
- 介质攫取只接受战报中的实际波次，同日累计分只增加最高分的提升量。公式、官服轮换与排期仍待原生样本核实。
- 多维变量使用局号和节点快照拒绝旧局结算；特殊房间返回后消费已进入的门，招募及商店交易保存实际扣费和领取事实。总分仍为本地近似；A-02 缺少可确认的 NPC 生命时拒绝结算，特殊关和完整客户端流程仍需实机验证。

跨语言实现以相同业务输入核对协议与存档结果。验证使用隔离账号和临时存储，覆盖成功、非法输入、重复请求、重载和保存失败；临时验证代码及客户端取证材料不随源码提交。

## 故障排查

| 现象 | 排查 |
| --- | --- |
| DLL 不存在 | 检查 TOLUA_PATH、本地配置与客户端路径 |
| DLL 加载失败 | 检查解释器 x64、DLL 版本及系统依赖 |
| Lua 目录不存在或 require 失败 | 检查 LUA_SRC_DIR、协议模块与依赖完整性 |
| 协议自检失败 | 核对 DLL、Lua、协议映射和客户端版本，保留具体异常 |
| 端口绑定失败 | 检查 8080/5001 TCP 和 5001 UDP 占用，修改后同步客户端配置 |
| GM 无法访问 | 使用本机回环地址和实际 HTTP 端口，确认服务启动成功 |
| 客户端无法连接 | 检查接入配置、监听地址及 HTTP/TCP/UDP 端口 |
| 资源加载失败 | 检查资源完整性、版本、上游连接与 proxy/direct 配置 |
| 游戏未自动启动或无采集日志 | 检查 AUTO_LAUNCH_CLIENT、CLIENT_EXT_DLL、logs/ 下本次运行目录及会话摘要 |

## 许可

使用和再分发前阅读 LICENSE 与 THIRD_PARTY_NOTICES.txt。游戏资源与 DLL 由使用者自行准备。
