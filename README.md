![:name](https://count.getloli.com/@astrbot_plugin_epic_freegame?name=astrbot_plugin_epic_freegame&theme=booru-r6gdrawfriends&padding=7&offset=0&align=top&scale=1&pixelated=1&darkmode=auto)

# 🎮 astrbot_plugin_epic_freegame

> Epic Games 每周免费游戏推送插件（AstrBot 版）

通过 [60s API](https://60s.viki.moe/) 获取 Epic 每周免费游戏信息，渲染为精美卡片图片并推送到群聊，支持深色 / 浅色 / 下雪三套主题。

![Preview](https://s41.ax1x.com/2026/05/22/pmpazP1.jpg) 

## ✨ 功能

- 📋 **手动查询** — 发送 `/epic` 即可查看当前 Epic 免费游戏
- 🔔 **定时推送** — 支持 Cron 表达式，自动定时推送到指定群聊
- 🎯 **白名单推送** — 可在 WebUI 中直接配置推送目标群组
- 🖼️ **精美图片渲染** — 游戏信息渲染为精美卡片图
- 🌗 **深色 / 浅色 / 下雪主题** — 一键切换，下雪主题带冬日雪花点缀 ❄
- 💾 **智能缓存** — 对比缓存数据，仅在内容更新时推送，避免重复打扰

## 📦 安装

在 AstrBot WebUI 插件市场中搜索 `astrbot_plugin_epic_freegame` 安装，或通过仓库地址安装：

```
https://github.com/xiaoruange39/astrbot_plugin_epic_freegame
```

### 依赖

插件依赖以下 Python 包（会自动安装）：

- `aiohttp` — HTTP 请求
- `croniter` — Cron 表达式解析

## ⚙️ 配置说明

安装后在 AstrBot WebUI 的插件配置页面中进行设置：

| 配置项 | 类型 | 说明 | 默认值 |
|--------|------|------|--------|
| `api_urls` | list | Epic 免费游戏 API 地址列表，按顺序请求并自动回退。请到 https://docs.60s-api.viki.moe/7306811m0 获取公共 API 或自建 API | `['https://60s.viki.moe/v2/epic', 'https://api.60s.viki.moe/v2/epic']` |
| `cron_time` | string | 定时推送 Cron 表达式，为空则不启用 | 空 |
| `enable_cache` | bool | 启用缓存对比，避免重复推送 | `true` |
| `dark_mode` | bool | 深色模式开关（仅在 `theme` 为「跟随深色模式」时生效） | `true` |
| `theme` | string | 主题：`跟随深色模式` / `深色` / `浅色` / `下雪` | `跟随深色模式` |
| `show_loading_message` | bool | 手动 `/epic` 时是否显示“正在获取”提示 | `true` |
| `push_targets` | list | 白名单群组 UMO 列表 | `[]` |

### 🕐 Cron 表达式示例

| 表达式 | 含义 |
|--------|------|
| `0 10 * * *` | 每天 10:00 推送 |
| `0 10 * * 5` | 每周五 10:00 推送 |
| `0 10,20 * * *` | 每天 10:00 和 20:00 推送 |
| `0 12 * * 1,4` | 每周一、周四 12:00 推送 |

### 🎯 推送目标配置

**WebUI 配置（推荐）**

在 `push_targets`（白名单群组 UMO 列表）中添加目标群组的 UMO。

> 💡 **如何获取 UMO？** 在目标群聊中发送 `/sid`，即可获取该群的完整 UMO。

## 📖 指令列表

| 指令 | 说明 |
|------|------|
| `/epic` | 查询当前 Epic 免费游戏，渲染为图片发送 |

## 🎨 主题预览

插件内置三套主题：

- **深色模式** — 深蓝紫色调背景，青蓝色标题，半透明蓝紫玻璃卡片
- **浅色模式** — 浅灰蓝渐变背景，白色半透明毛玻璃卡片
- **下雪模式** ❄ — 冰蓝渐变雪景背景，霜白毛玻璃卡片，静态雪花点缀

在 WebUI 中通过 `theme` 直接选择主题；设为「跟随深色模式」时，沿用 `dark_mode` 开关切换深色 / 浅色（兼容旧配置）。浏览器渲染与 Pillow 本地渲染均支持全部主题。

## 📄 License

MIT

## 👤 作者

- **xiaoruange39**
- **[QQ群](https://qm.qq.com/q/8kdJ2Bzf6S)**
