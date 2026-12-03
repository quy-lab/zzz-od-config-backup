# 配置备份（一条龙插件）

给[绝区零一条龙](https://github.com/OneDragon-Anything/ZenlessZoneZero-OneDragon)用的插件：把一条龙的设置打包成带时间的 zip，每天自动备份一次；设置改坏了、重装了，可以一键恢复。

对应官方 issue：[OneDragon-Anything/ZenlessZoneZero-OneDragon#2770](https://github.com/OneDragon-Anything/ZenlessZoneZero-OneDragon/issues/2770)。

## 能做什么

- **自动备份**：打开一条龙时、跑一条龙时各检查一次，今天还没有自动备份就备份一份。合计一天最多一次。
- **手动备份**：设置页里点「立即备份」。
- **只留最近 N 份**：默认 15 份，超过就删最旧的。
- **一键恢复**：在备份列表里点「恢复」。恢复前会先把当前设置再备份一份（「恢复前」备份），后悔了可以用它恢复回来。

## 备份哪些东西

| 内容 | 默认 | 说明 |
|---|---|---|
| `config/` 里你自己的设置 | 备份 | 例如 `env.yml`、`one_dragon.yml`、每个账号的 `config/01/…`、自己写的自动战斗配置 |
| `plugin_data/` | 备份 | 其他插件保存的数据 |
| `plugins/.dev/` | 备份 | 开发中的插件代码（包括 `.git`，跳过 `__pycache__` 等缓存） |

不备份的：

- 程序自带的文件（被 git 管着的，例如 `config/project.yml`、`*.sample.yml`）。它们随代码更新，恢复旧版本反而会出问题。
- 缓存：`config/temp/`、`config/plugin_market_cache.json`。
- 本插件自己的 `plugin_data/config_backup/`（备份默认就放在这里面）。

> ⚠️ 备份里有游戏账号密码（`game_account.yml`）、推送渠道的 token（`push.yml`）等，都是明文。备份文件别随便发给别人。

## 怎么用

1. 安装后，一条龙列表最前面会多一项「配置备份」，默认勾选。
2. 点这一项右边的齿轮，打开设置页：
   - **立即备份**：马上备份一份。
   - **备份位置**：默认放在 `plugin_data/config_backup/backups`，删掉一条龙文件夹会一起丢。建议改到一条龙文件夹外面。
   - **最多保留几份**、**打开程序时自动备份**、**备份插件数据**、**备份开发版插件**。
   - **恢复**里的三个开关：同时恢复插件数据（默认开）、同时恢复开发版插件（默认关）、恢复完自动重新打开一条龙（默认开）。
   - 最下面是**备份列表**，每份后面有「恢复」按钮。

## 恢复是怎么做的

一条龙开着的时候，会把读进内存的设置随时写回文件（关闭时也会写一次）。所以不能在一条龙开着时直接换文件，否则换上的设置会被旧值盖掉。

点「恢复」并确认后：

1. 检查：有任务在跑、或者还有别的一条龙程序（例如 MCP 服务）开着时，不让恢复。
2. 把要恢复的文件解压到 `plugin_data/config_backup/restore_job/`，算好清单。
3. 做一份「恢复前」备份。
4. 启动一个独立的 PowerShell 小脚本，然后关闭一条龙。
5. 小脚本等一条龙完全退出（最多 3 分钟，超时就放弃，什么都不动），然后照清单换文件：
   - `config/` 里的设置换成和备份时一模一样：备份里有的放回去，备份里没有、后来多出来的移走。
   - `plugin_data/`、`plugins/.dev/`：备份里有哪个插件的目录，就把这个目录整个换成备份里的。
   - 移走的文件不直接删，放在 `restore_job/moved/` 里。
6. 写结果文件，重新打开一条龙。设置页最上面会显示「上次恢复：成功 / 失败」。

## 开发

本仓库按插件仓库布局组织：插件本体在 `config_backup/`，测试在 `tests/`。

把仓库 clone 到一条龙的 `plugins/.dev/` 下面开发和测试：

```powershell
cd <一条龙目录>
git clone https://github.com/quy-lab/zzz-od-config-backup.git plugins/.dev/zzz-od-config-backup
.venv\Scripts\python.exe -m pytest plugins/.dev/zzz-od-config-backup/tests
```

| 文件 | 作用 |
|---|---|
| `config_backup/backup_core.py` | 核心逻辑：挑文件、打包、删旧备份、准备恢复。不依赖 Qt 和一条龙上下文 |
| `config_backup/backup_service.py` | 自动备份（每天一次、跨进程锁）、发起恢复 |
| `config_backup/restore_helper.ps1` | 恢复小脚本，一条龙退出后照清单换文件 |
| `config_backup/setting_interface.py` | 设置页 |
| `config_backup/app.py` | 一条龙列表里的「配置备份」 |

## 许可

GPL-3.0，与一条龙主程序一致。
