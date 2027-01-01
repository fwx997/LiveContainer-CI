"""Create a verified local/cloud siboot package that installs the three-app IPA."""

from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import html
import io
import json
from pathlib import Path
import plistlib
import re
import shutil
import struct
import sys
from urllib.parse import quote, urlsplit
import zipfile

import package as legacy
from promote_triple import ICON_NAME, NETWORK_HELPER


ROOT = Path(__file__).resolve().parent
WORKSPACE = ROOT.parents[1]
CORE_VERSION = "0.22.1-triple.25"
IPA_NAME = "LiveContainer+SideStore+SideInstaller.ipa"
BOOTSTRAP_PREFIX = "CertificateReuseBuild/"
RECOVERY_SCRIPTS = WORKSPACE / "LC-upstream-20261121/.github/recovery"
BUILD_NOTES = {
    "20270101.126": "改进 Open Minis 和 a-Shell 的 Apple 登录。SideInstaller 续签前核对已安装版本与 IPA，避免签回旧版或同名的其他安装包。修复连续后台续签时的连接清理。",
    "20261230.125": "三合一菜单点选后即可开始切换。LiveContainer 更新至 3.8.18，支持应用网格、标签栏和插件管理。SideStore 分别记住登录与续签成功的线路。更新 SideInstaller 开发者门户和来源列表，改进 Open Minis 登录。",
    "20261212.121": "修复 Open Minis 重装时误把连接被拒绝当作 VPN 已连接、没有打开 LocalDevVPN 的问题。返回后重新验证本机连接，优先复用可用的配对服务。",
    "20261212.120": "SideInstaller 更新至 2.5.0，a-Shell 的 siboot 更新至 2.3.0。新增 WireGuard 回环支持，修复蜂窝切回 Wi-Fi 后重试仍可能调用网络助手的问题。需要飞行模式的蜂窝恢复不支持 WireGuard。",
    "20261209.119": "同步 SideStore 依赖引用及 SideInstaller 2.4.2。Open Minis 补齐已有证书密码兼容与安装包清单修复；a-Shell 更新至 siboot 2.1.1。保留已验证的 Wi-Fi、蜂窝安装、自签、配对与本地备份流程。",
    "20261205.115": "Open Minis 默认使用上次成功登录的 Apple 账户，登录会话有效时直接继续，不再重复选择账号。保留主动切换、添加和忘记账号；仅会话失效时要求重新验证。",
    "20261205.114": "Open Minis 显示助手选项时同步自动检测；已安装且版本匹配则自动继续，仍可立即选择安装或手动连接。移除安装快捷指令按钮下的常驻说明，修复检测与点击同时发生时的处理。",
    "20261205.113": "修复 SideStore 蜂窝自签在打开快捷指令前闪退的问题，并修正 SideInstaller 相同的异步回调声明。内置已在 iPhone 验证可用的网络助手；Open Minis 的安装快捷指令按钮直接分享安装包内文件，无需单独联网下载。",
    "20261205.112": "修复三合一网络助手的文本条件类型，使操作名和回调地址比较正常显示与执行。Open Minis 在跳转前直接提供打开快捷指令、安装快捷指令和手动连接，安装后验证并继续，无需先等检测超时；去掉助手、账户和团队选择中没有实际返回目标的返回按钮。",
    "20261205.111": "修复 Open Minis 网络助手未响应后无法添加和继续的问题，检测时可直接打开助手，添加后重新检测并继续连接。合入 LiveContainer 3.8.15 的系统签名和设备型号显示、SideInstaller 2.4.1 的账户与安装包保留修复，以及 siboot 2.1.0 的 a-Shell 续签和后台配对恢复。",
    "20261204.110": "修复 Open Minis 蜂窝恢复被端口扫描挡住的问题：已有配对先快速检查服务，最多 3 秒后进入网络助手，无需先完整扫描；助手返回后验证配对协议，按需继续查找。保留原配对、证书与手动恢复入口。",
    "20261204.109": "精简蜂窝网络助手界面：删除常驻使用说明与重复提示，只保留开关、检测按钮及操作后的结果。三个应用和 Open Minis 继续共用已签名的助手，保留检测、恢复、离线备份与 a-Shell 入口。",
    "20261204.108": "内置三合一网络助手，LiveContainer、SideStore、SideInstaller 与 Open Minis 共用一份快捷指令。先检查助手版本，已添加直接使用，明确缺少时才提示添加；取消和超时保留重试。蜂窝连接按进度分别准备和恢复网络，保留手动方式、a-Shell 入口和精简压缩。",
    "20261204.107": "修复 Open Minis 蜂窝下自动重试失败后直接停止的问题：恢复飞行模式操作引导，建立本机隧道后提示恢复联网；保留配对文件、VPN 返回自动继续、a-Shell 入口与现有精简体积。",
    "20261204.106": "新增 a-Shell 与 a-Shell mini 本地恢复入口，安装、配对、证书、工具、弹窗和终端说明全面汉化。可通过 pickFolder 访问同一个 livecontainer 文件夹，并直接运行完整 ZIP。首次配对使用 Wi-Fi 或另一台手机的热点，已有配对可通过蜂窝连接安装与恢复；复用有效证书，保留原 Open Minis 入口和三合一全部功能。",
    "20261204.105": "缩小三合一安装包：移除已验证不参与运行的本地符号，并优化 IPA 和完整恢复 ZIP 的无损压缩。保留现有功能、图标、资源、界面动画和 Open Minis 恢复流程，沿用 0.22.1-triple.4 的 VPN 重连与蜂窝安装逻辑。",
    "20261204.104": "修复 LocalDevVPN 返回后卡在检查：不再等待蜂窝网络断开，自动重新发现配对服务，并使用新端口继续连接。取消蜂窝模式确认弹窗和失效的步骤提示；优先复用已验证端口、减少扫描并限制重试时间，停止后取消未完成连接。网络故障保留已有配对文件。",
    "20261203.103": "siboot 在连接本机、恢复联网和安装重连时先自动重试 15 秒，期间显示恢复状态。持续失败后才显示需要手动检查的步骤，恢复后自动继续。提示仅描述实际检测结果，配对、证书复用和蜂窝安装沿用已验证流程。",
    "20261203.102": "修复 siboot 蜂窝模式漏触发：其他本机端口开放但配对服务缺失时，可按提示进入蜂窝模式。配对完成后的再次查找也支持蜂窝回退，切换飞行模式后校验真实配对握手。保留已有配对、证书复用和 Wi-Fi 安装流程。",
    "20261203.101": "三合一首装与恢复切回 siboot，支持直接覆盖和复用同一开发团队的有效证书。合入首次配对修复，蜂窝模式中途停止时会提示恢复网络设置。SideStore 会清理失败的 ADI 会话，在已知的设备端 Anisette 初始化错误下尝试已配置的远程服务器，并在快捷指令启动失败时先保存结果。",
    "20261202.99": "BariStore 优先直接连接本机并复用已有配对、Apple 会话、开发团队和有效证书。「退出安装」保留在安装页并改为窄幅红色按钮。SideStore 会在设备端 Anisette 拒绝旧登录数据时重新准备一次，并补齐 -45061 的中文说明。",
    "20261201.98": "内置 SideInstaller 更新至 2.4.0，新增“我的应用”及逐个或全部续签。终端首装和恢复使用中文版 BariStore，保留原有本地脚本和云端命令，支持 Wi-Fi 与前台蜂窝安装（测试版）。修复退出重试、共享钥匙串、配对及证书交接，保持宿主描述文件复用。SideStore 只保留默认图标，移除其他图标及选择入口；同时剥离不参与运行的本地符号以减小安装包。",
    "20261126.60": "LiveContainer 的 App 页面恢复了左上角的「＋」。点「＋」可通过 IPA 文件或链接安装应用，旁边的「LC ▾」可切换应用。",
    "20261126.61": "LiveContainer 主应用换上白底红色爱心图标。桌面和 SideStore 更新列表使用同一幅图案。",
    "20261126.62": "压缩 LiveContainer 主应用图标和更新列表预览，保留原来的裁切以及普通、深色和系统着色外观。",
    "20261128.63": "siboot 连接不到本机 VPN 时尝试打开 LocalDevVPN，返回 Open Minis 并恢复连接后继续安装。SideStore 遇到系统要求近期解锁时提示解锁后重试，旧刷新记录也显示简短说明。",
    "20261128.64": "合入 LiveContainer 启动快捷指令和 LC2/LC3 辅助进程修复，以及 SideInstaller 2.3.0、siboot 0.22.0 的上游代码。siboot 在本机 VPN 不可达时尝试打开 LocalDevVPN 并等待恢复。SideStore 对近期未解锁的错误提示解锁后重试。蜂窝模式为测试功能，需在提示中主动同意后使用。",
    "20261128.65": "应用切换按钮改为当前应用图标，菜单按勾选标记、应用图标、名称排列。合入 LiveContainer 最新修复、SideInstaller 2.3.0 和 siboot 0.22.0 源码。siboot 在本机 VPN 不可达时尝试打开 LocalDevVPN 并等待恢复，SideStore 对近期未解锁的错误提示解锁后重试。蜂窝模式为测试功能，需在提示中主动同意后使用。",
    "20261128.72": "应用切换弹窗去掉标题和箭头，使用统一圆角的毛玻璃背景。上下留白和左右边距分别对称，保留两条对齐应用名称的细分割线。",
    "20261128.73": "应用切换弹窗去掉标题和箭头，使用统一圆角的毛玻璃背景。上下留白和左右边距分别对称，保留两条对齐应用名称的细分割线。",
    "20261128.75": "应用切换弹窗保留指向按钮的小箭头，箭头与圆角保持间距，修复左侧外凸；移除标题，统一毛玻璃背景，上下和左右分别保留相同的 12pt 边距，仅显示两条对齐名称的分隔线。",
    "20261128.76": "应用切换弹窗恢复系统原生透明玻璃背景与箭头，去掉额外背景层；保留无标题、对称的 12pt 留白以及两条对齐名称的细分隔线。",
    "20261128.77": "应用切换弹窗恢复原来的系统透明玻璃背景与箭头。左侧切换图标向右留出 24pt 空间，箭头仍对准图标中心，避免挤压左上圆角；保留无标题、对称的 12pt 留白及两条对齐名称的细分隔线。",
    "20261128.78": "应用切换弹窗恢复原来的系统透明玻璃背景与箭头。左侧圆形切换按钮向右留出空间，让四个圆角保持一致、箭头继续对准图标中心；保留无标题、对称的 12pt 留白及两条对齐名称的细分隔线。",
    "20261128.79": "应用切换弹窗恢复原来的系统透明玻璃背景与箭头。圆形切换按钮整体向右移动，不再拉长按钮背景；四个圆角保持一致，箭头继续对准图标中心。保留无标题、对称的 12pt 留白及两条对齐名称的细分隔线。",
    "20261128.80": "应用切换改用标准系统菜单和展开动画，保留三个应用图标与当前应用勾选，不显示标题，布局和箭头样式由系统决定。Live 的「＋」与切换图标合并为同一个系统按钮组；其他页面左侧间距缩小至 8pt。",
    "20261128.81": "没有加号的页面，切换图标恢复原本的系统左侧位置，去掉额外占位。Live 的「＋」与切换图标继续共用按钮组；保留标准系统菜单、三个应用图标、当前项勾选和系统动画。",
    "20261128.86": "Live 设置新增本地恢复备份，可更换保存位置、自动保存或立即保存，复用已经下载的完整更新包。云端安装也保存到同一 livecontainer 文件夹，脚本、ZIP 和 IPA 使用固定文件名；后续安装复用固定缓存并清理本次临时解包。SideStore 的三合一更新入口移到 VPN 自动跳转下方；没有加号的页面恢复系统默认左侧位置。",
    "20261129.96": "Live 的「＋」与应用切换图标之间的空白缩小，组合胶囊宽度从约 105pt 收至 96pt，保留标准系统菜单、三个应用图标与当前项勾选。本版包含本地恢复备份、可更换保存位置、自动与手动保存，以及同一 livecontainer 文件夹的本地安装功能。",
    "20261129.97": "三合一更新改为下载完整 ZIP，IPA 与 siboot 分开存放，应用安装后不再携带 siboot。自动和手动备份直接更新挂载文件夹中的同名 ZIP，已有 install-local.sh 继续复用，不额外导出 IPA。终端只保留一份固定缓存，结束后清理本次解压和签名临时目录。",
    "20261129.97.1": "更新前先校验本机缓存与指定 iCloud 文件夹中的完整 ZIP，iPhone 与 iPad 可复用同一份保存包。有效下载在后续安装失败时保留；共享文件同步中等待，未找到匹配包时正常下载。脚本和 ZIP 长期保存在指定位置，相同内容不重复写入。保留“三合一维护”、共用 VPN、紧凑系统菜单及单层下载弹层。",
    "20261129.97.2": "构建号更新为 97.2，已安装 97.1 的设备可正常发现更新。保留完整 ZIP 下载复用：先校验本机缓存与指定 iCloud 文件夹，iPhone 与 iPad 可共用已同步的保存包；首次无匹配包时正常下载，失败重试复用有效下载。指定位置的脚本和 ZIP 长期保留，相同内容不重复写入。",
}
REFRESH_STEPS = """保留原来的 Wi-Fi 查询和有条件复位段：取不到名称时，关闭 3 秒，再开启并等待 5 秒
连接原来的 LocalDevVPN
等待 2 秒
Refresh All Apps：打开“出错时返回结果”
从上一步输出获取词典，设定变量“本次续签结果”
重复 18 次：
    如果词典的 status 等于 pending：
        等待 10 秒
        获取词典的 requestID
        查询本次续签结果：请求 ID 选择上一步输出
        从查询输出获取词典，更新变量“本次续签结果”
    结束如果
结束重复
如果词典的 canDisconnectVPN 等于 1（真）：
    断开原来的 LocalDevVPN
结束如果
获取词典的 message，作为通知正文显示"""


def sha(data):
    return hashlib.sha256(data).hexdigest()


def checked_distribution_base(value):
    result = value.rstrip("/")
    url = urlsplit(result)
    if url.scheme != "https" or not url.hostname or url.username or url.password or url.query or url.fragment:
        raise ValueError("Expected an HTTPS distribution address without credentials, query, or fragment")
    return result


def read_transport(path, expected_commit):
    with zipfile.ZipFile(path) as archive:
        if archive.testzip():
            raise ValueError("The SideInstaller build artifact is corrupt")
        commit = archive.read(BOOTSTRAP_PREFIX + "source-commit.txt").decode().strip()
        if commit != expected_commit:
            raise ValueError("The bootstrap source commit does not match the requested build")
        binary = archive.read(BOOTSTRAP_PREFIX + "siboot-aarch64")
        checksum = archive.read(BOOTSTRAP_PREFIX + "SHA256SUMS").decode().split()[0]
        if sha(binary) != checksum:
            raise ValueError("The bootstrap checksum differs from its build receipt")
        verify_bootstrap(binary)
        lock = archive.read(BOOTSTRAP_PREFIX + "bootstrap-Cargo.lock")
        local_lock = ROOT / "source/SideInstaller/bootstrap/Cargo.lock"
        if lock.decode().splitlines() != local_lock.read_text(encoding="utf-8").splitlines():
            raise ValueError("The bootstrap dependency lock differs from the checked source")
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as standalone:
            for item in archive.infolist():
                if item.filename.startswith("Payload/"):
                    standalone.writestr(item, archive.read(item.filename))
    return binary, output.getvalue()


def verify_bootstrap(data):
    if len(data) < 64 or data[:6] != b"\x7fELF\x02\x01":
        raise ValueError("The bootstrap must be a little-endian ELF64 executable")
    if struct.unpack_from("<HH", data, 16) != (2, 183):
        raise ValueError("The bootstrap must be a static ARM64 executable")
    offset = struct.unpack_from("<Q", data, 32)[0]
    length, count = struct.unpack_from("<HH", data, 54)
    if length < 56 or offset + length * count > len(data):
        raise ValueError("The bootstrap program header table is incomplete")
    if any(struct.unpack_from("<I", data, offset + length * n)[0] == 3 for n in range(count)):
        raise ValueError("The bootstrap cannot depend on a dynamic interpreter in Minis")
    if CORE_VERSION.encode() not in data or b"--certificate" not in data:
        raise ValueError("The bootstrap is missing the three-app / certificate import revision")


def replace_required(value, old, new):
    if old not in value:
        raise ValueError("The installer template changed: " + old)
    return value.replace(old, new)


def local_installer(binary, ipa, build, *, template=None):
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+){0,2}", build):
        raise ValueError("Unexpected recovery build number")
    if template is None:
        template = (RECOVERY_SCRIPTS / "install.sh").read_bytes()
    result = template.decode("utf-8")
    result = replace_required(result, "__BUILD__", build)
    result = replace_required(result, "__IPA_SHA256__", sha(ipa))
    result = replace_required(result, "__CORE_SHA256__", sha(binary))
    return result.encode("utf-8")


def standalone_entry(entry):
    # Only the separately exported text file omits the final LF. ZIP entries are opaque bytes.
    return entry.decode("utf-8").rstrip("\n")


def write_metadata(path, value):
    legacy.text(path, json.dumps(value, ensure_ascii=False, indent=2))


def entry_script(manifest, primary, secondary, *, local):
    if local:
        return standalone_entry((RECOVERY_SCRIPTS / "install-local.sh").read_bytes())
    result = (RECOVERY_SCRIPTS / "install-cloud.sh").read_text(encoding="utf-8")
    values = {
        "__SIBOOT_PRIMARY__": primary,
        "__SIBOOT_SECONDARY__": secondary,
        "__SIBOOT_PACKAGE_SHA256__": manifest["package"]["sha256"],
        "__SIBOOT_LOCAL_ENTRY_SHA256__": manifest["recovery_entry_sha256"],
        "__SIBOOT_IPA_SHA256__": manifest["resources"]["assets/" + IPA_NAME]["sha256"],
        "__SIBOOT_INSTALLER_SHA256__": manifest["resources"]["install.sh"]["sha256"],
        "__SIBOOT_CORE_SHA256__": manifest["resources"]["assets/siboot-aarch64"]["sha256"],
        "__SIBOOT_BUILD__": manifest["host"]["build"],
    }
    for old, new in values.items():
        result = replace_required(result, old, new)
    return result.rstrip()


def instructions(archive_name, refresh_available=False, shortcuts_url=None, ashell_available=False,
                 network_assistant=False):
    refresh = f"""已提供可导入的自动续签快捷指令，优先从下载页获取；下面是手工配置的备选步骤：
保留本机原来的 LiveContainer 应用、LocalDevVPN 选择及有条件 Wi-Fi 恢复段，去掉重复 VPN 连接及固定成功通知。
下面所有词典取值都使用变量“本次续签结果”，查询动作选择同一个 LiveContainer 应用：

{REFRESH_STEPS}

查询不会重新刷新；未确认结束时不强制断开。系统终止或手动停止快捷指令时不能保证执行后续收尾。
若新选项未显示，重新添加当前 LiveContainer 的 Refresh All Apps 动作，不能用 SI 的刷新动作替代。
原 iCloud 分享链接没有被修改；可导入的签名文件通过下载页单独提供。
""" if refresh_available else ""
    ashell_steps = """## 方法二：a-Shell / a-Shell mini

从 App Store 安装 a-Shell 或 a-Shell mini、LocalDevVPN。首次配对连接 Wi-Fi，
也可以连接另一台手机提供的热点；仅打开目标手机自己的热点不等于已连接 Wi-Fi。
开启开发者模式并按系统提示重启，连接 LocalDevVPN，允许 a-Shell 使用本地网络。

在 a-Shell 中先运行：

    pickFolder

在系统选择器中选中同一个 livecontainer 文件夹。选择返回后运行：

    bookmark livecontainer
    python3 LiveContainer-triple-local.zip

以后进入这个已授权文件夹并启动：

    jump livecontainer
    python3 LiveContainer-triple-local.zip

安装页默认选择三合一。首次点安装后按提示开始配对，保持验证码画中画，进入
设置 → 隐私与安全性 → 开发者模式 → 与 siboot 配对，输入设备密码和验证码后返回。
若开发者模式未出现，先在安装器的“工具 → 配对”启动配对，再回设置开启。
登录 Apple ID 并选择原团队，签名后直接覆盖安装；不要先删除原应用。
后续配对仍有效时可使用蜂窝数据，保持 LocalDevVPN 连接及 a-Shell 前台运行。

a-Shell 的 pickFolder 是文件访问授权与书签，不是 Open Minis 的 /var/minis/mounts 路径。
它不会自动继承 Open Minis 的挂载或私有登录数据；两边各自保存配对和会话，
通过安装后的三合一复用同一团队的有效证书。私有恢复缓存位于 a-Shell 的
Documents/.siboot-triple；共享文件夹仍只保留 install-local.sh 和完整 ZIP。
没有重新下载本地已验证的 IPA。云盘文件未同步或无法读取时等待/报错，不改为重复下载。
以后只替换同名 ZIP，不额外导出 IPA，不删除已有脚本；更新后的兼容层随 ZIP 一起更新。
当前版本通过协议、签名、离线回放和界面测试；a-Shell 真机首装与蜂窝恢复仍需实机验收。

""" if ashell_available else ""
    helper_steps = """## 三合一网络助手

Live 设置 → 三合一维护 → 蜂窝网络助手，可检查是否已添加并控制共用开关。
LiveContainer、SideStore、SideInstaller 共用名称“三合一网络助手”的同一份快捷指令。
检查会打开快捷指令运行无网络改动的版本检查；已添加且版本匹配时直接继续。
三个应用的原生入口仅在明确找不到助手时提示添加，取消、超时或版本不符可重试。
Open Minis 立即显示“打开快捷指令”“安装快捷指令”“手动连接”，同时自动检测助手；检测通过自动继续，也可直接选择安装或手动连接。
点“安装快捷指令”会直接分享完整安装包内的签名文件，无需再次下载；可用快捷指令打开，或保存到“文件”后打开。
检测期间可点“打开网络助手”；添加后返回并点“已添加，继续”，通过重新检测才准备网络。
第一次添加仍需在系统快捷指令界面确认，应用不能静默加入个人快捷指令库。
应用内使用已内置的签名文件；首装前也可从本下载页单独下载“三合一网络助手.shortcut”，
在“文件”App 中打开并添加。请保留名称“三合一网络助手”。无需放进 livecontainer 文件夹。
Open Minis 和 SideInstaller 使用飞行模式准备与恢复，SideStore 分别暂停和恢复蜂窝数据。
恢复动作由连接进度触发；系统杀掉应用或手动停止快捷指令时，请检查网络设置是否已恢复。
无法确认助手时保留手动操作；本机隧道握手仍是继续安装的依据。尚未完成真机蜂窝验收。

""" if network_assistant else ""
    return f"""# LiveContainer + SideStore + SideInstaller 三合一

## 共用保存位置

在 iCloud 云盘准备 livecontainer 文件夹，iPhone 与 iPad 可选择同一个位置。
保存 install-local.sh 和 {archive_name} 两个文件，保留固定文件名。
两种终端都读取同一完整 ZIP，但各自授权访问这个文件夹。

## 方法一：Open Minis

先在系统“文件”里准备本地文件夹 livecontainer，再到 Open Minis 的“挂载文件夹”中
选择该文件夹，挂载名称填 livecontainer。终端路径为 /var/minis/mounts/livecontainer。
Minis 1.16 的默认 shared 可能与独立终端不是同一个目录，不要用终端内手动导入副本代替挂载。

将 install-local.sh 与 {archive_name} 放在该文件夹，执行：

    sh /var/minis/mounts/livecontainer/install-local.sh

挂载文件夹只需入口脚本和完整 ZIP；以后只替换同名 ZIP，已有脚本保持不变。
云端命令也默认保存到这个挂载目录；指定其他已挂载目录时设置 SIBOOT_PACKAGE_DIR。
Live 设置 → 三合一维护 → 本地恢复备份 → 保存位置，选择同一个 livecontainer 文件夹。
自动保存和“立即保存”共用此位置，之后仍可更换。
Live 更新下载并校验完整 ZIP，提取 IPA 安装；自动或手动保存直接复用同一个 ZIP。
首次把 install-local.sh 和 ZIP 放到挂载文件夹。以后只更新同名 ZIP，已有脚本继续使用。
ZIP 中分别保存三合一 IPA 和 siboot 安装器。

终端安装器只保留一份固定恢复缓存，本次解压和签名工作目录在结束时回收。
不扫描或删除历史版本；登录、配对、证书数据保留。
如果挂载暂未恢复，请回到 Minis 的挂载设置重新启用该文件夹，勿在终端新建同名空目录。
已经安装过时，即使挂载暂不可用，也可以执行 siboot 使用上次终端缓存。

脚本只读取本地资源；Apple 登录、签名和原 Anisette 服务仍需要网络。
保持 LocalDevVPN 连接。Open Minis 支持 Wi-Fi 和蜂窝安装，直接检测本机服务并复用已有配对和证书。
不需要主动确认蜂窝模式。VPN 返回后先快速检查已有配对服务；未连接时进入网络助手检测，必要扫描限速并设置截止时间。
缺少助手时可添加，添加后返回继续检测；未收到回执时可重新检测或主动选择手动连接。
助手准备飞行模式后返回 Minis，保持 Wi-Fi 关闭和 LocalDevVPN 连接，建立本机隧道后再恢复联网。手动连接遵循相同步骤，也可改连 Wi-Fi 或另一台手机的热点。
服务仍不可用时停止并提示检查，保留已有配对。联网恢复后可重试。
安装成功、失败或主动退出后，都应恢复原来的飞行模式和蜂窝设置。
首次全新配对与已有配对的蜂窝恢复仍需真机验证。终端输入 siboot 可重跑已缓存的三合一安装。
这次直接安装一个三合一应用，无需先装独立 SideInstaller。

{helper_steps}{ashell_steps}## 安装之后与后续更新

安装后打开三合一，进入 SideStore 登录初装使用的同一 Apple ID 和团队。
SideStore 会复用首装交接的证书和私钥，之后由它续签整个组合包。
需要首次完整自签时，在 SideStore 进行；可以稍后再做，不需要卸载重装。
首次使用 LiveContainer 运行普通客体（例如 Henge）时，进入 LC 设置，
选择“从 SideStore 导入证书”完成一次 JITLess 设置；以后更换证书需重新导入。
内置 SI 无需这一步即可启动；使用它的签名工具时仍需登录同一 Apple ID，
已交接的私钥会用于复用现有证书，SS 与 SI 的登录会话各自独立。
三个应用通过顶部切换菜单进入；安装、配对或持续定位期间先完成或停止任务。

保留 ~/.siboot 恢复缓存、登录、配对和签名密钥。旧私钥已丢失时，
可以用 siboot --certificate /root/certificate.p12 导入仍有效的证书及私钥。
已安装同团队同标识的二合一时按覆盖更新处理，不要先删除现有 App。
不同签名团队可能生成另一份 App；不要为了释放名额直接删除有数据的旧副本。

自动续签仍需按 SideStore 的快捷指令和 VPN 要求配置。
{refresh}

在 Live 设置 → 三合一维护 → 三合一更新中可以修改“更新地址”，默认使用腾讯云地址。
填写 HTTPS 的 source.json 地址或其所在目录，保存后检查更新；只有一个地址输入框。
海外同步同一版本，可在下载页复制海外 source.json 地址后手工切换。
更新卡片显示实际副本名称与构建号，下载时显示已下载大小、总大小及实时速度。
没有新构建时不会重复提示升级；备用地址若只有旧版本，也不会降级当前应用。
无人值守后台续签应有可用 Wi-Fi；仅蜂窝网络时，现有蜂窝续签流程需要前台操作。
保留原有有条件 Wi-Fi 复位作为恢复尝试，它不保证解决所有锁屏网络问题。
若系统提示设备最近未解锁，请先解锁设备，再回到 SideStore 手动续签一次。
长期锁屏时系统可能拒绝建立配对连接，定时自动化仍受这一限制。
快捷指令下载页：{shortcuts_url or '参见本次安装包下载页中的快捷指令链接'}

在系统“快捷指令”中搜索“SI ·”，可添加内置 SI 的安装、续签、VPN、配对及定位动作。
首次执行前先打开内置 SI，接受条款并完成所需的登录或配对；动作会返回实际结果。
收藏地点和应用选择列表由 SI 更新，首次使用时先在 SI 加载相应列表。
本包须经设备首装、切换、完整自签和后台续签验收；构建通过不代表真机验收通过。

SideInstaller by FrizzleM: https://github.com/FrizzleM/SideInstaller
本人的源码构建包含三合一启动、证书交接、切换保护和组合包更新适配。
完整许可随包保留，不使用官方 IPA 作为此包的 SideInstaller 二进制来源。
"""


def validate_combined(ipa, sidestore, sideinstaller):
    sys.path.insert(0, str(WORKSPACE / "LC-upstream-20261121/.github"))
    from verify_ipa import verify_combined
    verify_combined(ipa, sidestore, sideinstaller)
    with zipfile.ZipFile(ipa) as archive:
        return plistlib.loads(archive.read("Payload/LiveContainer.app/Info.plist"))


def prepare(ipa_path, transport, sidestore_path, commit, output, ci_run, *, replaces_package_sha256=None,
            bootstrap_run=None, compress_archive=None, ashell=None, external_bootstrap=None, actions_repository=None):
    github_run = type(ci_run) is int and ci_run > 0
    codemagic_run = isinstance(ci_run, str) and re.fullmatch(r"[0-9a-f]{24}", ci_run)
    if not re.fullmatch(r"[0-9a-f]{40}", commit) or not (github_run or codemagic_run):
        raise ValueError("An exact source commit and successful CI run ID are required")
    if actions_repository is not None and (not github_run or actions_repository != "fwx997/LiveContainer-CI"):
        raise ValueError("The Actions repository override requires a LiveContainer-CI GitHub run")
    if replaces_package_sha256 is not None and not re.fullmatch(r"[0-9a-f]{64}", replaces_package_sha256):
        raise ValueError("A same-build replacement must identify the exact previous ZIP hash")
    binary, standalone = read_transport(transport, commit)
    core_commit = commit
    if external_bootstrap is not None:
        # Keep the tested Minis executable independently attributable to its original build.
        core_commit = external_bootstrap.get("source_commit", "")
        binary = external_bootstrap.get("binary")
        if bootstrap_run is None or not re.fullmatch(r"[0-9a-f]{40}", core_commit):
            raise ValueError("An external bootstrap requires its source commit and build run")
        if not isinstance(binary, bytes) or sha(binary) != external_bootstrap.get("sha256"):
            raise ValueError("Unexpected external bootstrap checksum")
        verify_bootstrap(binary)
    installer_build = {"version": CORE_VERSION, "sha256": sha(binary), "bytes": len(binary),
                       "source_commit": core_commit, "source_repository": "fwx997/SideInstaller"}
    if github_run:
        installer_build.update(actions_run=ci_run, repository=actions_repository or "fwx997/SideStore")
    else:
        installer_build.update(codemagic_build=ci_run, repository="fwx997/LiveContainer-CI")
    if bootstrap_run is not None:
        if not github_run or type(bootstrap_run) is not int or bootstrap_run <= 0:
            raise ValueError("A bootstrap-only update requires its tested GitHub run")
        installer_build.update(actions_run=bootstrap_run, repository=actions_repository or "fwx997/SideInstaller",
                               application_actions_run=ci_run)
    output.mkdir(parents=True, exist_ok=True)
    source_ipa = output / "SideInstaller-source.ipa"
    source_ipa.write_bytes(standalone)
    info = validate_combined(ipa_path, sidestore_path, source_ipa)
    metadata_name = "Payload/LiveContainer.app/Metadata.appintents/extract.actionsdata"
    icon_path = "Payload/LiveContainer.app/" + ICON_NAME
    with zipfile.ZipFile(ipa_path) as archive:
        metadata = json.loads(archive.read(metadata_name)) if metadata_name in archive.namelist() else {}
        icon = archive.read(icon_path) if icon_path in archive.namelist() else None
        helper_path = "Payload/LiveContainer.app/Recovery/" + NETWORK_HELPER
        helper = archive.read(helper_path) if helper_path in archive.namelist() else None
        if int(info["CFBundleVersion"].split(".")[1]) >= 108 and helper is None:
            raise ValueError("The current delivery is missing the correctly named network assistant")
        if helper is not None and not helper.startswith(b"AEA1"):
            raise ValueError("The bundled network assistant must be signed")
        if "Payload/LiveContainer.app/Recovery/siboot-aarch64" in archive.namelist():
            raise ValueError("The recovery core must be distributed outside the IPA")
        if info.get("LCRecoveryFormatVersion") != 2 or info.get("LCRecoveryBootstrapSHA256") != sha(binary):
            raise ValueError("The external recovery core must match the validated bootstrap build")
        scripts = {}
        for script in ("install.sh", "install-local.sh"):
            embedded = archive.read("Payload/LiveContainer.app/Recovery/" + script)
            scripts[script] = embedded
            if not embedded or embedded != (RECOVERY_SCRIPTS / script).read_bytes():
                raise ValueError("The embedded recovery template differs from the delivery template: " + script)
    info["LCRefreshResultAvailable"] = "GetRefreshResultIntent" in metadata.get("actions", {})
    build = info["CFBundleVersion"]
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+){0,2}", build):
        raise ValueError("Unexpected combined build number")
    release = "siboot-" + CORE_VERSION + "-triple-" + build
    archive_name = "LiveContainer-triple-local.zip"
    config = legacy.configuration()
    shortcuts_url = config["primary"].rstrip("/") + "/shortcuts/"
    ipa = ipa_path.read_bytes()
    resources = {
        "install.sh": local_installer(binary, ipa, build, template=scripts["install.sh"]),
        "assets/" + IPA_NAME: ipa,
        "assets/siboot-aarch64": binary,
    }
    manifest = {
        "kind": "livecontainer-sidestore-sideinstaller", "release": release,
        "source_commit": commit, "build_run": ci_run, "installer_build": installer_build,
        "resources": {name: {"sha256": sha(data), "bytes": len(data)} for name, data in resources.items()},
        "host": {"version": info["CFBundleShortVersionString"], "build": build},
        "package_revision": info["LCRecoveryPackageRevision"],
        "refresh_result_available": info["LCRefreshResultAvailable"],
        "runtime": {"github_required": False, "apple_required": True},
        "recovery_format": 2, "bootstrap_sha256": sha(binary),
        "recovery_entry_sha256": sha(scripts["install-local.sh"]),
        "ios_install_tested": False,
    }
    if replaces_package_sha256 is not None:
        manifest["replaces_package_sha256"] = replaces_package_sha256
    if ashell is not None:
        manifest["ashell"] = ashell["manifest"]
    if helper is not None:
        manifest["network_assistant"] = {"name": "三合一网络助手", "protocol": "lc-network-v1",
                                         "sha256": sha(helper), "bytes": len(helper)}
        (output / NETWORK_HELPER).write_bytes(helper)
    if icon is not None:
        (output / ICON_NAME).write_bytes(icon)
        manifest["icon_sha256"] = sha(icon)
    with zipfile.ZipFile(output / archive_name, "w") as archive:
        for name, data in resources.items():
            legacy.add_member(archive, name, data)
        legacy.add_member(archive, "install-local.sh", scripts["install-local.sh"])
        legacy.add_member(archive, "README.zh-CN.md", instructions(archive_name, info["LCRefreshResultAvailable"], shortcuts_url,
                                                               ashell_available=ashell is not None,
                                                               network_assistant=helper is not None).encode("utf-8"))
        legacy.add_member(archive, "SideInstaller-LICENSE.md", (ROOT / "source/SideInstaller/LICENSE.md").read_bytes())
        if helper is not None:
            legacy.add_member(archive, "network/" + NETWORK_HELPER, helper)
        if ashell is not None:
            for name, data in ashell["files"].items():
                if name == "__main__.py":
                    archive.writestr(name, data, compress_type=zipfile.ZIP_DEFLATED)
                else:
                    legacy.add_member(archive, name, data)
        sums = "".join(f"{spec['sha256']}  {name}\n" for name, spec in manifest["resources"].items())
        legacy.add_member(archive, "SHA256SUMS", sums.encode())
        legacy.add_member(archive, "manifest.json", json.dumps(manifest, indent=2).encode())
    if compress_archive is not None:
        compress_archive(output / archive_name)
    manifest["package"] = {"name": archive_name, "sha256": legacy.digest(output / archive_name),
                           "bytes": (output / archive_name).stat().st_size}
    primary = config.get("update_primary", config["primary"]) + "/triple"
    secondary = config.get("update_secondary", config.get("update_primary", config["secondary"])) + "/triple"
    legacy.text(output / "install-local.sh", standalone_entry(scripts["install-local.sh"]))
    legacy.text(output / "install.sh", entry_script(manifest, primary, secondary, local=False))
    shutil.copy2(ipa_path, output / IPA_NAME)
    (output / "siboot-aarch64").write_bytes(binary)
    legacy.text(output / "README.zh-CN.md", instructions(archive_name, info["LCRefreshResultAvailable"], shortcuts_url,
                                                        ashell_available=ashell is not None,
                                                        network_assistant=helper is not None).rstrip())
    manifest["installer_sha256"] = legacy.digest(output / "install.sh")
    manifest["local_entry_sha256"] = legacy.digest(output / "install-local.sh")
    write_source(output, info, manifest, primary)
    write_metadata(output / "manifest.json", manifest)
    write_page(output, manifest, primary)
    from verify_triple import verify
    verify(output)
    return manifest


def source_icon_url(primary, manifest):
    if "icon_sha256" in manifest:
        return f"{primary}/{ICON_NAME}?v={manifest['icon_sha256'][:16]}"
    return "https://raw.githubusercontent.com/LiveContainer/LiveContainer/main/screenshots/AppIcon1024.png"


def write_source(output, info, manifest, primary, *, default_primary=None):
    primary = checked_distribution_base(primary)
    default_primary = checked_distribution_base(default_primary or primary)
    download = primary + "/" + manifest["package"]["name"]
    default_download = default_primary + "/" + manifest["package"]["name"]
    if info.get("LCCombinedUpdateURL") != default_download:
        raise ValueError("The IPA's configured update URL differs from the declared default")
    if info.get("LCCombinedSourceURL") != default_primary + "/source.json":
        raise ValueError("The IPA's combined source URL differs from the declared default")
    manifest["distribution"] = {"base_url": primary, "default_update_url": default_download,
                                "default_source_url": default_primary + "/source.json"}
    item = {
        "name": "LiveContainer + SideStore + SideInstaller",
        "bundleIdentifier": "com.kdt.livecontainer", "developerName": "fwx997",
        "version": info["CFBundleShortVersionString"], "buildVersion": info["CFBundleVersion"],
        "versionDate": datetime.strptime(info["CFBundleVersion"].split(".")[0], "%Y%m%d").strftime("%Y-%m-%dT00:00:00+08:00"), "downloadURL": download,
        "size": manifest["package"]["bytes"],
        "localizedDescription": "三合一私用源码构建，siboot 首装，SideStore 整包续签。SideInstaller by FrizzleM。",
        "iconURL": source_icon_url(primary, manifest),
        "versionDescription": "内置完整 SideInstaller；统一切换菜单、首次证书/配对交接和整包续签。" + (
            "新增 JIT 工具及源订阅，接入 24 项 SI 系统快捷指令；SideStore 自动启用 LocalDevVPN 并返回继续操作。"
            if info.get("LCSideInstallerShortcutsVersion") == 1 else ""),
        "minOSVersion": info.get("MinimumOSVersion", "17.4"), "tintColor": "#0784FC",
    }
    if info.get("LCRefreshResultAvailable"):
        item["versionDescription"] += "续签错误可返回结果，支持按本次请求查询；快捷指令确认结束后断开 VPN 并通知真实结果。"
        item["versionDescription"] += "修复已安装最新版仍提示更新；三合一更新默认腾讯云，海外同步相同安装包，可自定义更新地址；下载显示已传输大小和实时速度。"
    if item["buildVersion"] in BUILD_NOTES:
        item["versionDescription"] = BUILD_NOTES[item["buildVersion"]]
    item["versions"] = [{
        "version": item["version"], "buildVersion": item["buildVersion"],
        "date": item["versionDate"], "localizedDescription": item["versionDescription"],
        "downloadURL": download, "size": item["size"], "minOSVersion": item["minOSVersion"],
        "sha256": manifest["package"]["sha256"],
    }]
    source = {"name": item["name"], "identifier": "com.livecontainer.source",
              "subtitle": "三合一私用源", "apps": [item], "news": []}
    write_metadata(output / "source.json", source)
    manifest["source_sha256"] = legacy.digest(output / "source.json")


def prepare_mirror(directory, output, base_url):
    from verify_triple import verify
    verify(directory)
    base_url = checked_distribution_base(base_url)
    if output.resolve() == directory.resolve() or output.is_symlink():
        raise ValueError("A mirror needs its own local directory")
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    output.mkdir(parents=True, exist_ok=True)
    for name in ("README.zh-CN.md", IPA_NAME, "siboot-aarch64", manifest["package"]["name"]):
        shutil.copy2(directory / name, output / name)
    if "icon_sha256" in manifest:
        shutil.copy2(directory / ICON_NAME, output / ICON_NAME)
    if "network_assistant" in manifest:
        shutil.copy2(directory / NETWORK_HELPER, output / NETWORK_HELPER)
    with zipfile.ZipFile(output / IPA_NAME) as archive:
        info = plistlib.loads(archive.read("Payload/LiveContainer.app/Info.plist"))
    source_url = info.get("LCCombinedSourceURL", "")
    if not source_url.endswith("/source.json"):
        raise ValueError("The IPA has no declared default update source")
    info["LCRefreshResultAvailable"] = manifest.get("refresh_result_available", False)
    legacy.text(output / "install.sh", entry_script(manifest, base_url, "", local=False))
    shutil.copy2(directory / "install-local.sh", output / "install-local.sh")
    manifest["installer_sha256"] = legacy.digest(output / "install.sh")
    manifest["local_entry_sha256"] = legacy.digest(output / "install-local.sh")
    write_source(output, info, manifest, base_url, default_primary=source_url.removesuffix("/source.json"))
    write_metadata(output / "manifest.json", manifest)
    write_page(output, manifest, base_url)
    verify(output)
    return manifest


def write_page(output, manifest, primary):
    command = ("cd /var/minis/mounts/livecontainer && "
               f"wget -T 30 -O /tmp/triple-install.sh '{primary}/install.sh' && "
               'SIBOOT_PACKAGE_DIR="$PWD" sh /tmp/triple-install.sh')
    config = legacy.configuration()
    default_source = manifest.get("distribution", {}).get("default_source_url", primary + "/source.json")
    overseas_source = config.get("overseas_primary", config.get("update_primary", config["primary"])) + "/triple/source.json"
    shortcuts_url = primary.removesuffix("/triple") + "/shortcuts/"
    shortcut_downloads = " · ".join(
        '<a href="' + html.escape(shortcuts_url + quote("SideStore自动续签（" + device + "）修正版2.shortcut"), quote=True)
        + '">下载' + label + '快捷指令（修正版 2）</a>'
        for device, label in (("手机", "手机"), ("iPad", "iPad "))
    )
    updates = ""
    build = manifest["host"]["build"]
    if build in BUILD_NOTES:
        updates = (f'<section id="updates"><h2>本次更新 · {html.escape(build)}</h2>'
                   f'<p>{html.escape(BUILD_NOTES[build])}</p></section>')
    elif manifest.get("refresh_result_available"):
        updates = ("<section id=\"updates\"><h2>本次更新 · " + html.escape(manifest["host"]["build"]) + "</h2>"
                   "<ul><li>修复已安装最新版仍显示更新卡片；更新卡片展示具体副本名称和完整构建号。</li>"
                   "<li>三合一更新默认使用腾讯云，海外同步相同安装包。在 Live 设置 → 三合一维护 → 三合一更新中，直接修改唯一的“更新地址”即可切换服务。</li>"
                   "<li>更新下载显示已下载大小、总大小和实时速度，并区分连接服务器、等待数据与下载后处理。</li>"
                   "<li>保留原快捷指令最前面的有条件 Wi-Fi 恢复段；普通续签失败后仍可返回结果并执行 VPN 收尾。</li></ul>"
                   "<p>更新地址填写 source.json 的 HTTPS 地址或所在目录。手动保存过自定义地址时继续使用该地址；需要切回腾讯云可恢复默认并保存。</p>"
                   "<p>更新应用不会自动修改已有快捷指令，请从下方链接导入对应版本并手动运行一次。</p></section>")
    refresh = ""
    if manifest.get("refresh_result_available"):
        refresh = ("<h2 id=\"shortcuts\">自动续签快捷指令</h2><p>" + shortcut_downloads + "</p>"
                   "<p>修正版 2 修复条件缺值、请求 ID 未绑定及通知显示默认文案。删除先前导入的错误版，再在“文件”App 中打开并添加修正版 2。"
                   "让原定时自动化运行新指令；首次手动运行并按提示授权。<a href=\"" + html.escape(shortcuts_url, quote=True) + "\">详细导入说明</a>。</p>"
                   "<details><summary>手工修改备选步骤</summary><pre>" + html.escape(REFRESH_STEPS) + "</pre>"
                   "<p>所有词典取值都读取变量“本次续签结果”；查询动作选择同一 LiveContainer 应用。"
                   "如果看不到“出错时返回结果”，请重新添加当前 LiveContainer 的 Refresh All Apps 动作；不要选择 SI 的刷新动作。"
                   "未确认续签结束时会保留 VPN 并提示。系统终止或手动停止时不能保证收尾。</p></details>"
                   "<p>无需连接电脑或准备 Mac。定时设置仍需在设备上关联一次；原 iCloud 分享链接未更新。</p>")
    helper_section = ""
    if "network_assistant" in manifest:
        helper_section = f"""<section id="network"><h2>共用蜂窝网络助手</h2>
<p><a href="{quote(NETWORK_HELPER)}" download="{NETWORK_HELPER}">下载三合一网络助手</a>。在“文件”App 中打开并添加，保留名称“三合一网络助手”。
本文件也已内置在应用中，无需放进 livecontainer 文件夹。</p>
<p>Live 设置 → 三合一维护 → 蜂窝网络助手。三个应用共用开关与同一份助手。
三个应用先运行不修改网络的版本检查，已添加直接继续；明确找不到时提示添加，取消、超时或版本不符可重试。
Open Minis 立即显示“打开快捷指令”“安装快捷指令”“手动连接”，同时自动检测助手；检测通过自动继续，也可直接选择安装或手动连接。添加后返回并点“已添加，继续”。
安装按钮直接分享完整安装包内的文件，不再额外下载；可在分享面板用快捷指令打开，或保存到“文件”后打开。
检查会短暂打开快捷指令，首次添加需要系统确认。</p>
<p>Open Minis 与 SideInstaller 通过助手准备飞行模式，隧道建立后恢复联网；SideStore 按续签进度暂停和恢复蜂窝数据。
无法确认助手时保留手动方式。系统中断后请检查网络是否恢复。真机蜂窝切换仍需实机验收。</p></section>"""
    ashell_section = ""
    if "ashell" in manifest:
        ashell_section = """<section id="ashell"><h2>方法二：a-Shell / a-Shell mini</h2>
<ol><li>从 App Store 安装 <a href="https://apps.apple.com/app/id1543537943">a-Shell mini</a> 或
<a href="https://apps.apple.com/app/id1473805438">a-Shell</a>，以及 LocalDevVPN。</li>
<li><strong>首次配对连接 Wi-Fi 或另一台手机的热点。</strong>热点提供方可以使用蜂窝上网。
开启目标手机自己的个人热点，不等于它已连接 Wi-Fi。配对完成后可切换蜂窝数据。</li>
<li>开启“设置 → 隐私与安全性 → 开发者模式”，按系统提示重启；连接 LocalDevVPN，允许 a-Shell 的“本地网络”权限。</li>
<li>将本页完整 ZIP 和入口脚本保存到共用的 <code>livecontainer</code> 文件夹。
在 a-Shell 输入以下命令，在系统文件选择器中选中这个文件夹：</li></ol>
<pre>pickFolder</pre><p>选择返回后，保存书签并直接启动完整 ZIP：</p>
<pre>bookmark livecontainer
python3 LiveContainer-triple-local.zip</pre>
<ol start="5"><li>安装页默认选择三合一。点安装，按提示开始配对并保持验证码画中画，
进入系统“开发者模式”页，点“与 siboot 配对”，输入设备密码和验证码，再返回 a-Shell。
若开发者模式尚未出现，先在安装器“工具 → 配对”开始配对，再回设置开启。</li>
<li>登录 Apple ID，选择原来的团队，签名并覆盖安装；首次安装后按系统要求信任开发者。
保持 a-Shell 在前台工作。已有配对继续复用，后续支持 Wi-Fi 或蜂窝安装和恢复。</li></ol>
<p>以后直接返回书签并启动，无需重新选择文件夹：</p>
<pre>jump livecontainer
python3 LiveContainer-triple-local.zip</pre>
<p><strong>pickFolder 是 a-Shell 的文件夹授权，路径不是 /var/minis/mounts/livecontainer。</strong>
不要把 Open Minis 的终端命令直接复制进 a-Shell。书签失效时重新运行 pickFolder 并选择原文件夹。</p>
<p>a-Shell 自带 Python 和所需加密库，无需安装额外依赖。登录、配对与恢复缓存在自己的私有目录，
不会给共用文件夹额外添加 IPA 或状态文件。两个终端的私有登录和配对各自保存，
可从已安装的三合一复用同一团队的有效证书。</p>
<p>本入口已完成协议、签名与离线校验；a-Shell 真机首次安装、热点配对和蜂窝恢复仍需实机验收。</p></section>"""
    content = f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex,nofollow,noarchive"><meta name="referrer" content="no-referrer">
<title>三合一私用安装包</title><style>
body{{font:16px/1.7 system-ui;margin:24px auto;padding:0 20px;max-width:760px;color:#172438;overflow-wrap:anywhere}}
pre{{padding:16px;background:#f1f3f7;white-space:pre-wrap;overflow-wrap:anywhere}}
a{{color:#205ec3}} section{{scroll-margin-top:20px}}
@media(prefers-color-scheme:dark){{body{{background:#14161b;color:#e3e8f0}}pre{{background:#232731}}a{{color:#91b8ff}}}}
</style><h1>LiveContainer + SideStore + SideInstaller</h1>
<p>构建 {html.escape(manifest['host']['build'])}。由 siboot 首装，再由 SideStore 续签整个组合包。</p>
{updates}
<p><a href="#minis">Open Minis 安装</a> · <a href="#ashell">a-Shell / mini 安装</a> · <a href="#backup">共用文件夹与更新</a></p>
<h2 id="backup">两种终端共用一个保存文件夹</h2>
<p><a href="{manifest['package']['name']}">下载完整本地 ZIP</a> ·
<a href="install-local.sh">本地入口脚本</a> · <a href="{quote(IPA_NAME)}">三合一 IPA</a></p>
<p>在 iCloud 云盘准备 <code>livecontainer</code> 文件夹，iPhone 与 iPad 可以选择同一个位置。只需这两个固定名称的文件：</p>
<pre>livecontainer/
├─ install-local.sh
└─ LiveContainer-triple-local.zip</pre>
<p>在 Live 设置 → 三合一维护 → 本地恢复备份中选择同一个 <code>livecontainer</code> 文件夹，可开启自动保存或点“立即保存”；保存位置随时可改。首次放入入口脚本和完整 ZIP，以后只替换同名 ZIP，已有脚本继续复用，不额外导出 IPA 或重新打包。</p>
<p>等待 iCloud 文件同步完成后再运行。两个终端各自授权访问同一个文件夹，不会自动继承对方的挂载。
本地 ZIP 已验证时直接复用；同步中或不可读时等待或提示错误，不会静默重复下载。正式备份长期保留。</p>
<section id="minis"><h2>方法一：Open Minis</h2>
<ol><li>打开 Open Minis 的“挂载文件夹”，选择上述 <code>livecontainer</code>，挂载名称填写 <code>livecontainer</code>。</li>
<li>连接 LocalDevVPN，进入 Open Minis 终端执行：</li></ol>
<pre>sh /var/minis/mounts/livecontainer/install-local.sh</pre>
<p>如果尚未下载完整包，可在挂载完成后使用本服务器的云端命令；下载结果保存到同一文件夹：</p>
<pre>{html.escape(command)}</pre>
<p>Open Minis 支持 Wi-Fi 和蜂窝安装，自动检测连接、查找配对服务，已有配对和证书继续复用。
VPN 返回后先快速检查已有配对服务，未连接时进入网络助手检测。缺少助手时可添加，添加后返回继续检测；未收到回执时可重新检测或选择手动连接。
助手准备飞行模式后返回 Minis，保持 Wi-Fi 关闭和 LocalDevVPN 连接，建立本机隧道后恢复联网。手动连接遵循相同步骤。
也可连接 Wi-Fi 或另一台手机的热点。服务持续不可用时停止并保留配对。首次配对按安装页和系统设置提示完成。</p>
<p>Minis 1.16 的独立终端默认 <code>shared</code> 与系统“文件”中的 <code>Minis/shared</code> 不是同一目录。
必须明确选择“挂载文件夹”；重启后不可用时重新启用挂载，不要在终端创建同名空目录。
已安装过时也可运行 <code>siboot</code> 使用上次缓存。</p></section>
{helper_section}
{ashell_section}
<h2 id="upgrade">已有用户更新与安装后操作</h2>
<p>使用原来的 Apple ID 和团队覆盖安装，保留现有应用。已有脚本保持不变，只替换同名完整 ZIP，再按对应终端的方法运行。</p>
<p>新版固定保留一份终端恢复缓存，结束后清理本次解压、签名临时文件；保留登录、配对和证书数据。只管理今后的工作目录，不清理历史数据。</p>
<p>首次登录 SideStore 使用首装相同的 Apple ID 和团队，保留 ~/.siboot 的恢复数据、密钥和配对记录。</p>
<p>安装本版后，Live 设置 → 三合一维护 → 三合一更新 → 更新地址默认为 <code>{html.escape(default_source)}</code>。</p>
<p>手动切换海外时，填写：<code>{html.escape(overseas_source)}</code>。本页更新源：<a href="source.json">source.json</a>。</p>
{refresh}
<p><a href="README.zh-CN.md">完整说明与验证边界</a> · <a href="manifest.json">版本与 SHA-256</a></p>
<p>SideInstaller by FrizzleM · <a href="https://github.com/FrizzleM/SideInstaller">原项目</a></p>
</html>"""
    legacy.text(output / "index.html", content)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ipa", required=True, type=Path)
    parser.add_argument("--sideinstaller-transport", required=True, type=Path)
    parser.add_argument("--sidestore", required=True, type=Path)
    parser.add_argument("--source-commit", required=True)
    parser.add_argument("--ci-run", required=True, type=int)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    result = prepare(args.ipa, args.sideinstaller_transport, args.sidestore, args.source_commit,
                     args.output, args.ci_run)
    print(json.dumps(result["package"], indent=2))


if __name__ == "__main__":
    main()