# Phigros 4.2.0 候选适配（v25）

日期：2026-12-18。输入是已解密的 arm64 IPA，包内 `CFBundleShortVersionString` 为 4.2.0。UnityFramework UUID 为 `0b9049be-0c18-3c51-9e48-c8ccf251f3d1`，最低系统版本 iOS 15.0，构建 SDK 为 iOS 27.2。IPA 同样是带 ZIP64 字段的 Info-ZIP 包。

## 补丁位置

全部由 `src/find_profile.py` 定位，并逐一核对。

| 目标 | 4.1.0.1（包内 4.0.5） | 4.2.0 |
| --- | --- | --- |
| Application.Quit(int) / Application.Quit() | 0x392384C / 0x392389C | 0x390AED0 / 0x390AF20 |
| 崩溃回调 | 0x8A1D48 | 0x8A2D88 |
| 系统版本判断入口 | 0x1443D08 | 0x144607C |
| bundle_id CFString / 原字符串 | 0x47E6FE8 / 0x43A3934 | 0x47D40C0 / 0x438A6B4 |
| bundleIdentifier stub / selector 引用 | 0x3C316C0 / 0x480FDB8 | 0x3C17420 / 0x4800018 |
| 兼容代码起始空隙 | 0x4490500 | 0x4480580 |

## 新的系统版本判断序言

SDK 27.2 编译出的 `__isPlatformVersionAtLeast` 寄存器分配不同，序言变成 `sub sp,#0x50 ; stp x24,x23 ; stp x22,x21 ; stp x20,x19 ; stp x29,x30`。打包版本号时，它先把参数移到 x19 到 x22，再用 `lsl/bfi/bfxil` 打包。

确认方法：在整个 UnityFramework 中，只有它调用 `__availability_version_check` 的 stub，而且它同样有 72 个 bl 调用者。

`patch_v14.py` 只把第一条指令换成跳向空隙的跳转，那时参数仍在 w0 到 w3，所以同一个应答桩对两种序言都正确。现在 `patch_v14.py` 用 `AVAIL_PROLOGUES` 接受已知的两种序言，未知序言仍会拒绝。`find_profile.py` 也改为不论使用哪些寄存器都能识别版本号打包指令。

## 场景启动修复（黑屏）

4.2.0 的 Info.plist 新增 `UIApplicationSceneManifest`（`PhigrosSceneDelegate`），Unity 的初始化也从 `-application:didFinishLaunchingWithOptions:` 移到了 `-[UnityAppController phigrosInitUnityWithScene:]`，改由场景代理调用。iOS 12 没有 UIScene，这个方法永远不会被调用，所以第一次转换的包在真机上只显示黑屏：日志停在 Unity 版本和方向信息之后。

`patch_v15.py` 的修复步骤如下：

- 用 `clsprobe`/`imp_rev` 找到 `phigrosInitUnityWithScene:` 和 `didFinishLaunchingWithOptions:` 的实现，以及该选择器的 `__objc_stubs` 入口。
- 在兼容代码空隙中放入两段小代码。第一段把 `self` 保存到 x22（原函数不使用 x22，已检查）。第二段在原函数 `return YES` 前调用 `[self phigrosInitUnityWithScene:self]`，然后返回 1。
- 在 4.2.0 中，入口 0xFA18、init 0xFAD8、stub 0x3C211A0、空隙 0x44807C0。
- 找不到 `phigrosInitUnityWithScene:` 的旧版本（4.0.x）原样复制，不做改动。

`port_to_ios12.py` 同时从 Info.plist 删除 `UIApplicationSceneManifest`，让 iOS 12 走传统窗口启动流程。

## 离线结果

- 完整转换成功，输出 2,347,771,051 字节（含场景启动修复）。
- 两个 Quit、崩溃回调、bundle_id 字面量、bundleIdentifier 钩子和系统版本判断的补丁都打在上表所列地址。两个 Mach-O 都写入了空 SuperBlob。
- 两个 Mach-O 都通过 iOS 12 classic dyld 与 iOS 13/14 加载规则检查。
- `zipcheck`：0 个本地头问题、0 个警告；`zipfile.testzip()`：所有 CRC 正确。
- 导入符号：共 1,878 个，没有来自 iOS 12 上不存在的库的强引用；`weak.txt` 的 407 个名称全部仍被引用。iOS 13 以上才有的函数 `_CAFrameRateRangeMake`、`___darwin_check_fd_set_overflow`、`__availability_version_check` 照旧由 `avail_stubs` 接管，`objc_opt_*` 由原有的 thunk 接管。
- 41 项回归测试通过（1 项按环境跳过）。
- 2026-12-18 真机验证：iPad mini 2（iPad4,4，iOS 12.5.8）能进入游戏，设置界面正常显示。
