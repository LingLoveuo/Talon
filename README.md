# Talon · 英雄联盟战绩助手

本地 HTTP 后端 + PyQt5 原生桌面界面组成的英雄联盟战绩助手。后端只监听 `127.0.0.1`，数据来自国服 SGP 与本地 LCU 客户端接口，界面无浏览器内核、无 WebView。

> 当前版本：**v0.1.0**

## 功能特性

- **战绩查询与详情**：国服 SGP 优先、LCU 回退，支持分页加载更多；详情页展示双方十人出装、符文、伤害与对位信息。
- **对位矩阵**：选人 / 对局阶段双方十人战绩一览，行列随窗口高度自适应，不出现滚动条。
- **分路识别**：优先使用 SGP 的 `teamPosition`，并以分路任务装备、`timeline` 兜底；大乱斗等特殊模式不显示分路。
- **局内辅助**：实时对局状态、LP 记录、选人 BP、自动操作、设置锁定。
- **界面**：深色 / 浅色主题、自绘无边框标题栏、高 DPI 与多分辨率适配、提权引导。
- **在线更新**：支持 `version.json` 或 GitHub Releases 最新版接口，下载后校验 SHA-256 并自动替换重启。
- **小彩蛋**：感谢声明里的手绘风青蛙小游戏（20 秒点飞虫喂小青蛙）。

## 目录结构

```
Talon/
├─ app.py                 # 本地后端：HTTP 服务（127.0.0.1:17321）、LCU / SGP 数据整形
├─ ui_qt.py               # PyQt5 桌面界面
├─ core/
│  ├─ lcu.py              # 客户端发现与 LCU 接口
│  ├─ live.py             # 实时对局
│  ├─ lp_tracker.py       # LP 记录
│  ├─ settings_lock.py    # 设置锁定
│  ├─ social.py           # 社交 / 好友
│  ├─ paths.py            # 路径与配置
│  └─ updater.py          # 在线更新（检查 / 下载 / 替换重启）
├─ assets/                # 字体、段位与分路图标
├─ build/                 # 应用图标与生成脚本
├─ web/                   # 旧版网页界面（后端仍可访问）
├─ tests/                 # 离线自测脚本
├─ 启动.bat               # 优先启动便携版，否则以源码运行
└─ 打包.bat               # 一键 PyInstaller 打包为 Talon便携版/
```

## 从源码运行

需要 Python 3.10+ 与 Windows 10/11。

```bat
pip install -r requirements.txt
python app.py
```

或直接双击 `启动.bat`。运行时需本机英雄联盟客户端已登录。

## 打包

双击 `打包.bat`，会用 PyInstaller 以 onedir 方式生成 `Talon便携版/`（`Talon.exe` + `_internal/`），整个文件夹可直接拷贝到其他电脑使用，用户数据保存在同级的 `data/` 目录。

## 在线更新

- 默认更新源：`https://api.github.com/repos/LingLoveuo/Talon/releases/latest`（可在「软件 → 关于 → 更新源地址」中覆盖为自定义 `version.json`）。
- 发版方式：把便携版内容（`Talon.exe` 与 `_internal/`，**不要包含 `data/`**）打成 zip，作为 GitHub Release 的 `.zip` 附件上传，Release 的 tag 即版本号（如 `v0.2.0`）。

## 免责声明

- 本软件为第三方辅助工具，与 Riot Games、腾讯无关。
- 仅读取本机客户端对外提供的公开数据，不修改游戏内存、文件或通信内容；请遵守游戏服务条款，使用风险自负。
- 本软件完全免费，任何付费购买均为被骗。

## 致谢

感谢 LingLuo 在开发过程中给予的灵感与陪伴，也感谢雪蛙与呱呱。
