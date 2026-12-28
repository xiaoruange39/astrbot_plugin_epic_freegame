import asyncio
import re
import copy
import math
import random
import json
import html
import base64
import io
import subprocess
import sys
from pathlib import Path
from datetime import datetime
from urllib.parse import urlparse
import ipaddress

import aiohttp
from croniter import croniter

from astrbot.api.event import filter, AstrMessageEvent
from astrbot.api.event import MessageChain
from astrbot.api.star import Context, Star, StarTools
from astrbot.api import logger, AstrBotConfig
import astrbot.api.message_components as Comp

try:
    from PIL import Image as PILImage, ImageDraw, ImageFont
    HAS_PILLOW = True
except ImportError:
    HAS_PILLOW = False


# ==================== 本地渲染：动态字体发现 ====================

# 中文字体名关键字（优先级从高到低），用于从系统字体中筛选
_CJK_FONT_KEYWORDS = [
    "noto sans cjk", "noto sans sc", "source han sans",  # Noto / 思源
    "microsoft yahei", "msyh",                            # 微软雅黑
    "pingfang", "ping fang",                               # 苹方
    "simhei", "heiti",                                     # 黑体
    "wqy", "wenquanyi",                                    # 文泉驿
    "droid sans fallback",                                 # Droid
    "simsun", "songti",                                    # 宋体
    "kaiti", "simkai",                                     # 楷体
    "fang",                                                # 仿宋
]

# 系统字体扫描目录
_FONT_SCAN_DIRS = [
    "/usr/share/fonts",
    "/usr/local/share/fonts",
    "C:/Windows/Fonts",
    "/System/Library/Fonts",
    "/Library/Fonts",
    Path.home() / ".local/share/fonts",
    Path.home() / ".fonts",
]


def _discover_cjk_font() -> str | None:
    """动态发现系统中可用的中文字体，优先使用 fc-list，回退到文件系统扫描"""
    # 策略 1: 使用 fc-list（Linux/macOS 常用）
    font = _discover_via_fc_list()
    if font:
        return font
    # 策略 2: 扫描常见字体目录
    return _discover_via_scan()


def _discover_via_fc_list() -> str | None:
    """通过 fc-list 命令查找中文字体"""
    try:
        result = subprocess.run(
            ["fc-list", ":lang=zh", "--format=%{file}\n"],
            capture_output=True, text=True, timeout=5,
        )
        if result.returncode != 0 or not result.stdout.strip():
            return None
        candidates = [line.strip() for line in result.stdout.splitlines() if line.strip()]
        if not candidates:
            return None
        # 按关键字优先级排序
        for kw in _CJK_FONT_KEYWORDS:
            for path in candidates:
                if kw in path.lower():
                    return path
        # 没有匹配关键字，返回第一个可用的
        return candidates[0]
    except (FileNotFoundError, subprocess.TimeoutExpired, Exception):
        return None


def _discover_via_scan() -> str | None:
    """扫描文件系统中常见字体目录，查找中文字体文件"""
    font_files: list[str] = []
    for scan_dir in _FONT_SCAN_DIRS:
        scan_path = Path(scan_dir)
        if not scan_path.is_dir():
            continue
        try:
            for f in scan_path.rglob("*"):
                if f.suffix.lower() in (".ttf", ".ttc", ".otf") and f.is_file():
                    font_files.append(str(f))
        except (PermissionError, OSError):
            continue
    if not font_files:
        return None
    # 按 CJK 关键字优先级筛选
    for kw in _CJK_FONT_KEYWORDS:
        for path in font_files:
            if kw in path.lower():
                return path
    # 兜底：返回任意找到的字体（至少能渲染英文数字）
    return font_files[0] if font_files else None


def _wrap_text(text: str, font, max_width: int, max_lines: int | None = 2) -> list[str]:
    """将文本按像素宽度自动换行，超出 max_lines 时截断并添加省略号"""
    lines: list[str] = []
    remaining = text.replace("\n", " ").replace("\r", "").strip()
    if not remaining:
        return []
    while remaining and (max_lines is None or len(lines) < max_lines):
        is_last = max_lines is not None and len(lines) == max_lines - 1
        line = ""
        consumed = 0
        for i, char in enumerate(remaining):
            candidate = line + char
            if font.getlength(candidate) > max_width:
                break
            line = candidate
            consumed = i + 1
        else:
            lines.append(remaining)
            remaining = ""
            break
        if not line:
            line = remaining[0]
            remaining = remaining[1:]
        else:
            remaining = remaining[consumed:]
        if is_last and remaining:
            while line and font.getlength(line + "…") > max_width:
                line = line[:-1]
            line += "…"
        lines.append(line)
    return lines


# ==================== HTML 模板 ====================

# Epic 原模板在浏览器中的逻辑画布宽度。截图只取 body 元素，实际图片高度
# 由浏览器根据卡片内容计算，不在代码中固定。
T2I_BROWSER_WIDTH = 600
T2I_INITIAL_VIEWPORT_HEIGHT = 800
TUN_FAKE_IP_RANGES = (
    "198.18.0.0/15",
    "2001:2::/48",
)
TUN_FAKE_IP_NETWORKS = tuple(
    ipaddress.ip_network(network) for network in TUN_FAKE_IP_RANGES
)

HTML_TEMPLATE = '''
<!DOCTYPE html>
<html lang="zh-CN" class="{{ theme }}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<style>
  * { margin: 0; padding: 0; box-sizing: border-box; }

  html { min-height: 100%; }

  body {
    font-family: "Noto Sans SC", "Source Han Sans SC", "Microsoft YaHei", "PingFang SC", "Hiragino Sans GB", "WenQuanYi Micro Hei", "WenQuanYi Zen Hei", "Droid Sans Fallback", "SimHei", "Helvetica Neue", Arial, sans-serif;
    padding: 0;
    width: 600px;
    min-height: 100%;
    overflow-x: hidden;
  }

  .app {
    width: 600px;
    padding: 24px;
    margin: 0;
    background: transparent;
  }

  /* ========== 浅色模式 ========== */
  html.light, body.light {
    background: #e8eaf0 linear-gradient(145deg, #e8eaf0, #dde1ea, #d0d5e0);
    color: #333;
  }

  body.light .header h1 {
    color: #1a1a2e;
  }

  body.light .game-card {
    background: rgba(255, 255, 255, 0.45);
    border: 1px solid rgba(255, 255, 255, 0.7);
    border-top: 1px solid rgba(255, 255, 255, 0.9);
  }

  body.light .game-status.free { color: #2e7d32; }
  body.light .game-status.upcoming { color: #e65100; }
  body.light .game-title { color: #111; }
  body.light .game-desc { color: #555; }
  body.light .price-original { color: #999; }
  body.light .price-current-free { color: #2e7d32; }
  body.light .price-current-upcoming { color: #e65100; }
  body.light .footer { color: #aaa; }
  body.light .empty-hint { color: #999; }

  /* ========== 深色模式 (Steam 风格) ========== */
  html.dark, body.dark {
    background: #171a21 linear-gradient(145deg, #171a21, #1b2838, #1e2d40);
    color: #c7d5e0;
  }

  body.dark .header h1 {
    color: #66c0f4;
  }

  body.dark .game-card {
    background: rgba(30, 50, 70, 0.45);
    border: 1px solid rgba(102, 192, 244, 0.12);
    border-top: 1px solid rgba(102, 192, 244, 0.2);
  }

  body.dark .game-status.free { color: #66bb6a; }
  body.dark .game-status.upcoming { color: #ffa726; }
  body.dark .game-title { color: #e5e5e5; }
  body.dark .game-desc { color: #8f98a0; }
  body.dark .price-original { color: #626f78; }
  body.dark .price-current-free { color: #66bb6a; }
  body.dark .price-current-upcoming { color: #ffa726; }
  body.dark .footer { color: #4c6070; }
  body.dark .empty-hint { color: #4c6070; }

  /* ========== 下雪模式 (冬日冰雪) ========== */
  html.snow, body.snow {
    background: #dce9f5 linear-gradient(160deg, #eaf3fb, #d3e4f4, #bcd4ec);
    color: #2b3a55;
  }

  body.snow { position: relative; }

  body.snow .header h1 {
    color: #2f6fb3;
    text-shadow: 0 1px 0 rgba(255, 255, 255, 0.8);
  }

  body.snow .game-card {
    background: rgba(255, 255, 255, 0.55);
    border: 1px solid rgba(255, 255, 255, 0.85);
    border-top: 1px solid rgba(255, 255, 255, 1);
  }

  body.snow .game-status.free { color: #1e8e5a; }
  body.snow .game-status.upcoming { color: #d67a18; }
  body.snow .game-title { color: #1a2a42; }
  body.snow .game-desc { color: #5a6c84; }
  body.snow .price-original { color: #96a4b6; }
  body.snow .price-current-free { color: #1e8e5a; }
  body.snow .price-current-upcoming { color: #d67a18; }
  body.snow .footer { color: #8ca0b8; }
  body.snow .empty-hint { color: #8ca0b8; }

  /* 雪花装饰层：仅下雪主题显示，静态定位保证截图稳定 */
  .snow-layer {
    display: none;
    position: absolute;
    inset: 0;
    overflow: hidden;
    pointer-events: none;
    z-index: 0;
  }

  body.snow .snow-layer { display: block; }

  .snow-layer svg {
    position: absolute;
    display: block;
    user-select: none;
  }

  .app { position: relative; z-index: 1; }

  /* 底部积雪：仅下雪主题显示，两层雪堆营造起伏感 */
  .snow-ground {
    display: none;
    position: absolute;
    left: 0;
    right: 0;
    bottom: 0;
    height: 56px;
    pointer-events: none;
    z-index: 0;
  }

  body.snow .snow-ground { display: block; }

  .snow-ground svg {
    display: block;
    width: 100%;
    height: 100%;
  }

  /* 为底部积雪留出空间，避免页脚压在雪堆上 */
  body.snow .app { padding-bottom: 64px; }

  /* 远景：朦胧月亮与雪山剪影 */
  .snow-backdrop {
    display: none;
    position: absolute;
    inset: 0;
    overflow: hidden;
    pointer-events: none;
    z-index: 0;
  }

  body.snow .snow-backdrop { display: block; }

  .snow-moon {
    position: absolute;
    top: 22px;
    right: 30px;
    width: 44px;
    height: 44px;
    border-radius: 50%;
    background: rgba(255, 255, 255, 0.95);
    box-shadow: 0 0 26px 10px rgba(255, 255, 255, 0.5);
  }

  .snow-mountains {
    position: absolute;
    left: 0;
    right: 0;
    bottom: 34px;
    height: 170px;
  }

  .snow-mountains svg { display: block; width: 100%; height: 100%; }

  /* 雪堆小场景：松树、雪人、礼物盒 */
  .snow-scene {
    display: none;
    position: absolute;
    left: 0;
    right: 0;
    bottom: 10px;
    height: 96px;
    pointer-events: none;
    z-index: 0;
  }

  body.snow .snow-scene { display: block; }

  .snow-scene svg { display: block; width: 100%; height: 100%; }

  /* 卡片顶沿积雪：白色雪檐 + 圆弧雪滴 */
  body.snow .game-card { position: relative; }

  body.snow .game-card::before {
    content: "";
    position: absolute;
    top: 0;
    left: 0;
    right: 0;
    height: 12px;
    background:
      linear-gradient(#fff, #fff) top / 100% 5px no-repeat,
      radial-gradient(circle at 9px 0, #fff 7px, rgba(255, 255, 255, 0) 8px) top left / 18px 12px repeat-x;
    opacity: 0.95;
  }

  /* 标题两侧雪花 */
  .title-flake {
    display: none;
    width: 18px;
    height: 18px;
    vertical-align: -2px;
    margin: 0 10px;
  }

  body.snow .title-flake { display: inline-block; }

  /* ========== 通用布局 ========== */
  .header {
    text-align: center;
    margin-bottom: 22px;
  }

  .header h1 {
    font-size: 24px;
    font-weight: 700;
  }

  .game-grid {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 28px;
  }

  /* 液态玻璃卡片 */
  .game-card {
    border-radius: 16px;
    min-width: 0;
    overflow: hidden;
    padding: 14px;
    backdrop-filter: blur(40px) saturate(180%);
    -webkit-backdrop-filter: blur(40px) saturate(180%);
    transition: transform 0.2s ease;
  }

  .game-status {
    font-size: 13px;
    font-weight: 700;
    margin-bottom: 8px;
    line-height: 1.4;
    overflow-wrap: anywhere;
  }

  .game-cover {
    width: 100%;
    aspect-ratio: 16 / 10;
    object-fit: cover;
    display: block;
    border-radius: 10px;
    margin-bottom: 10px;
  }

  .game-title {
    font-size: 18px;
    font-weight: 700;
    margin-bottom: 8px;
    line-height: 1.4;
    overflow-wrap: anywhere;
  }

  .game-desc {
    font-size: 14px;
    line-height: 1.7;
    margin-bottom: 10px;
    overflow-wrap: anywhere;
  }

  .game-price {
    font-size: 14px;
    display: flex;
    align-items: center;
    gap: 8px;
    flex-wrap: wrap;
  }

  .price-original {
    text-decoration: line-through;
    font-size: 14px;
  }

  .price-current-free {
    font-weight: 700;
    font-size: 15px;
  }

  .price-current-upcoming {
    font-weight: 700;
    font-size: 15px;
  }

  .footer {
    text-align: center;
    margin-top: 20px;
    font-size: 11px;
  }

  .empty-hint {
    text-align: center;
    padding: 30px;
    font-size: 14px;
    grid-column: 1 / -1;
  }
</style>
</head>
<body class="{{ theme }}">
<div class="snow-backdrop" aria-hidden="true">
  <div class="snow-moon"></div>
  <div class="snow-mountains">
    <svg viewBox="0 0 600 170" preserveAspectRatio="none">
      <path d="M0,170 L0,110 L70,40 L130,95 L210,25 L290,100 L370,55 L450,110 L520,60 L600,120 L600,170 Z" fill="rgba(148,180,216,0.32)"/>
      <path d="M58,52 L70,40 L82,52 L76,49 L70,53 L64,49 Z" fill="rgba(255,255,255,0.75)"/>
      <path d="M198,37 L210,25 L222,37 L216,34 L210,38 L204,34 Z" fill="rgba(255,255,255,0.75)"/>
      <path d="M508,72 L520,60 L532,72 L526,69 L520,73 L514,69 Z" fill="rgba(255,255,255,0.75)"/>
      <path d="M0,170 L0,140 L90,80 L180,135 L260,90 L360,140 L460,95 L560,140 L600,120 L600,170 Z" fill="rgba(122,158,202,0.28)"/>
    </svg>
  </div>
</div>
<div class="snow-layer" aria-hidden="true"></div>
<div class="snow-ground" aria-hidden="true">
  <svg viewBox="0 0 600 56" preserveAspectRatio="none">
    <path d="M0,30 C50,16 110,38 180,28 C250,18 320,42 400,32 C470,24 540,38 600,26 L600,56 L0,56 Z" fill="rgba(255,255,255,0.65)"/>
    <path d="M0,44 C70,32 150,52 240,42 C330,32 420,54 500,44 C550,38 580,46 600,42 L600,56 L0,56 Z" fill="#ffffff"/>
  </svg>
</div>
<div class="snow-scene" aria-hidden="true">
  <svg viewBox="0 0 600 96">
    <!-- 左侧松树（大） -->
    <rect x="43" y="78" width="6" height="10" fill="#8a6f5c"/>
    <path d="M46,28 L62,58 L30,58 Z" fill="#6d94b5"/>
    <path d="M46,44 L66,74 L26,74 Z" fill="#6d94b5"/>
    <path d="M46,58 L70,88 L22,88 Z" fill="#6d94b5"/>
    <path d="M46,28 L54,43 L46,41 L38,43 Z" fill="rgba(255,255,255,0.8)"/>
    <!-- 左侧松树（小） -->
    <rect x="92" y="84" width="5" height="8" fill="#8a6f5c"/>
    <path d="M95,50 L107,72 L83,72 Z" fill="#7fa3c2"/>
    <path d="M95,62 L110,86 L80,86 Z" fill="#7fa3c2"/>
    <!-- 礼物盒 -->
    <rect x="122" y="72" width="20" height="16" rx="2" fill="#c98080"/>
    <rect x="130" y="72" width="4" height="16" fill="#f3e3c3"/>
    <ellipse cx="128" cy="69" rx="4" ry="3" fill="#f3e3c3"/>
    <ellipse cx="136" cy="69" rx="4" ry="3" fill="#f3e3c3"/>
    <!-- 雪人 -->
    <line x1="492" y1="72" x2="482" y2="64" stroke="#8a6f5c" stroke-width="2" stroke-linecap="round"/>
    <line x1="518" y1="72" x2="528" y2="64" stroke="#8a6f5c" stroke-width="2" stroke-linecap="round"/>
    <circle cx="505" cy="78" r="13" fill="#ffffff" stroke="#b9cfe4" stroke-width="1.5"/>
    <circle cx="505" cy="58" r="9" fill="#ffffff" stroke="#b9cfe4" stroke-width="1.5"/>
    <circle cx="502" cy="55" r="1.3" fill="#46617f"/>
    <circle cx="508" cy="55" r="1.3" fill="#46617f"/>
    <path d="M505,58 L513,60 L505,62 Z" fill="#e8964a"/>
    <path d="M496,66 Q505,70 514,66 L514,69 Q505,73 496,69 Z" fill="#d98a8a"/>
    <rect x="509" y="68" width="4" height="9" rx="1.5" fill="#d98a8a"/>
    <circle cx="505" cy="75" r="1.2" fill="#46617f"/>
    <circle cx="505" cy="81" r="1.2" fill="#46617f"/>
    <!-- 右侧松树 -->
    <rect x="557" y="78" width="6" height="10" fill="#8a6f5c"/>
    <path d="M560,32 L575,60 L545,60 Z" fill="#6d94b5"/>
    <path d="M560,47 L579,76 L541,76 Z" fill="#6d94b5"/>
    <path d="M560,60 L582,88 L538,88 Z" fill="#6d94b5"/>
    <path d="M560,32 L567,45 L560,43 L553,45 Z" fill="rgba(255,255,255,0.8)"/>
  </svg>
</div>
<div class="app">
  <div class="header">
    <h1><svg class="title-flake" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 2v20M4 6l16 12M20 6L4 18M12 2l-2.5 2.5M12 2l2.5 2.5M12 22l-2.5-2.5M12 22l2.5-2.5M4 6l3.4 0.4M4 6l0.4 3.4M20 18l-3.4-0.4M20 18l-0.4-3.4M20 6l-3.4 0.4M20 6l-0.4 3.4M4 18l3.4-0.4M4 18l0.4-3.4" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" fill="none"/></svg>Epic免费游戏<svg class="title-flake" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 2v20M4 6l16 12M20 6L4 18M12 2l-2.5 2.5M12 2l2.5 2.5M12 22l-2.5-2.5M12 22l2.5-2.5M4 6l3.4 0.4M4 6l0.4 3.4M20 18l-3.4-0.4M20 18l-0.4-3.4M20 6l-3.4 0.4M20 6l-0.4 3.4M4 18l3.4-0.4M4 18l0.4-3.4" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" fill="none"/></svg></h1>
  </div>

  <div class="game-grid">
    {% for game in all_games %}
    <div class="game-card">
      {% if game.is_free_now %}
      <div class="game-status free">现在免费，结束日期: {{ game.free_end }}</div>
      {% else %}
      <div class="game-status upcoming">即将推出，开始: {{ game.free_start }} ~ 结束: {{ game.free_end }}</div>
      {% endif %}

      {% if game.cover %}
      <img class="game-cover" src="{{ game.cover }}" alt="cover" />
      {% endif %}

      <div class="game-title">{{ game.title }}</div>
      <div class="game-desc">{{ game.description }}</div>
      <div class="game-price">
        {% if game.original_price_desc and game.original_price_desc != "0" %}
        <span class="price-original">{{ game.original_price_desc }}</span>
        {% endif %}
        {% if game.is_free_now %}
        <span class="price-current-free">免费</span>
        {% else %}
        <span class="price-current-upcoming">{{ game.original_price_desc }}</span>
        {% endif %}
      </div>
    </div>
    {% endfor %}

    {% if not all_games %}
    <div class="empty-hint">暂无免费游戏数据 🎮</div>
    {% endif %}
  </div>

  <div class="footer">
    Epic Games 周免游戏推送 · by xiaoruange39 · Powered by AstrBot
  </div>
</div>
<script>
(function () {
  // 下雪主题：按面积固定密度生成雪花。
  // 每片雪花是宽高相等的内联 SVG（固定像素尺寸 + 默认 preserveAspectRatio），
  // 不随图片高度/宽度缩放，任何渲染缩放下都不会变形。
  if (!document.body.classList.contains('snow')) return;
  var layer = document.querySelector('.snow-layer');
  if (!layer) return;
  var W = document.body.offsetWidth, H = document.body.offsetHeight;
  var seed = 20261228;
  function rnd() { seed = (seed * 1103515245 + 12345) % 2147483648; return seed / 2147483648; }
  var NS = 'http://www.w3.org/2000/svg';
  var FLAKE = 'M12 2v20M4 6l16 12M20 6L4 18'
    + 'M12 2l-2.5 2.5M12 2l2.5 2.5M12 22l-2.5-2.5M12 22l2.5-2.5'
    + 'M4 6l3.4 0.4M4 6l0.4 3.4M20 18l-3.4-0.4M20 18l-0.4-3.4'
    + 'M20 6l-3.4 0.4M20 6l-0.4 3.4M4 18l3.4-0.4M4 18l0.4-3.4';
  var count = Math.max(6, Math.round(W * H / 18000));
  for (var i = 0; i < count; i++) {
    var size = 8 + rnd() * 12;
    var x = rnd() * (W - size), y = rnd() * (H - size);
    var svg = document.createElementNS(NS, 'svg');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('width', size);
    svg.setAttribute('height', size);
    svg.style.left = x + 'px';
    svg.style.top = y + 'px';
    svg.style.opacity = (0.45 + rnd() * 0.45).toFixed(2);
    var p = document.createElementNS(NS, 'path');
    p.setAttribute('d', FLAKE);
    p.setAttribute('stroke', '#ffffff');
    p.setAttribute('stroke-width', '1.6');
    p.setAttribute('stroke-linecap', 'round');
    p.setAttribute('fill', 'none');
    svg.appendChild(p);
    layer.appendChild(svg);
  }
})();
</script>
</body>
</html>
'''


class EpicFreeGamePlugin(Star):
    """Epic Games 每周免费游戏推送插件

    功能：
    1. /epic 指令：手动查询当前 Epic 免费游戏
    2. 定时推送：根据 Cron 表达式自动推送到配置好的目标
    """

    # 备用 API 列表，依次尝试
    FALLBACK_APIS = [
        "https://60s.viki.moe/v2/epic",
        "https://api.60s.viki.moe/v2/epic",
    ]

    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.config = config
        api_urls_raw = config.get("api_urls", [])
        legacy_api_url = config.get("api_url", "")
        self.api_urls: list[str] = self._normalize_api_urls(api_urls_raw)
        for api_url in self._normalize_api_urls(legacy_api_url):
            if api_url not in self.api_urls:
                self.api_urls.insert(0, api_url)
        self.cron_time: str = config.get("cron_time", "")
        self.enable_cache: bool = config.get("enable_cache", True)
        self.dark_mode: bool = config.get("dark_mode", True)
        # 主题：显式选择优先；"跟随深色模式"（或旧配置缺失）时沿用 dark_mode 开关
        theme_raw = config.get("theme", "跟随深色模式")
        theme_map = {"深色": "dark", "浅色": "light", "下雪": "snow"}
        self.theme: str = theme_map.get(theme_raw) or ("dark" if self.dark_mode else "light")
        self.show_loading_message: bool = config.get("show_loading_message", True)
        self.render_mode: str = config.get("render_mode", "自动")

        # 从配置中读取推送目标列表
        push_targets_raw = config.get("push_targets", [])
        if isinstance(push_targets_raw, list):
            self.push_targets: list[str] = [t.strip() for t in push_targets_raw if isinstance(t, str) and t.strip()]
        else:
            self.push_targets: list[str] = []

        # 数据目录（使用框架提供的 StarTools.get_data_dir()）
        self.data_dir = StarTools.get_data_dir("astrbot_plugin_epic_freegame")
        self.data_dir.mkdir(parents=True, exist_ok=True)

        # 缓存文件路径
        self.cache_path = self.data_dir / "epic_free_cache.json"

        # 定时任务句柄
        self._cron_task: asyncio.Task | None = None

        # 字体缓存（本地渲染用）
        self._font_path: str | None = None
        self._font_searched: bool = False

        # 尝试在初始化时启动定时任务（应对 Web UI 修改配置后的热重载场景）
        # 热重载时 __init__ 是在运行的异步上下文中调用的，而 on_loaded 生命周期事件不会再触发
        try:
            loop = asyncio.get_running_loop()
            if self.cron_time:
                self._start_cron_task()
                logger.info(f"Epic 免费游戏定时推送已在热重载时随配置更新启动, Cron: {self.cron_time}")
        except RuntimeError:
            # 冷启动阶段可能尚未初始化好运行中循环，交予 on_loaded 生命周期触发
            pass

        # 共享 HTTP 会话（延迟初始化，复用 TCP 连接池）
        self._http_session: aiohttp.ClientSession | None = None

    @filter.on_astrbot_loaded()
    async def on_loaded(self):
        """AstrBot 首次初始化完成后启动定时任务"""
        if self.cron_time and (self._cron_task is None or self._cron_task.done()):
            self._start_cron_task()
            logger.info(f"Epic 免费游戏定时推送已随框架启动激活, Cron: {self.cron_time}")
        elif not self.cron_time:
            logger.info("未配置 Cron 表达式，Epic 免费游戏定时推送未启用")

    # ==================== 指令 ====================

    @filter.command("epic")
    async def cmd_epic(self, event: AstrMessageEvent):
        '''查询当前 Epic 免费游戏'''
        if self.show_loading_message:
            yield event.plain_result("正在获取 Epic 免费游戏信息，请稍候... 🎮")

        try:
            games = await self._fetch_games()
            if not games:
                yield event.plain_result("未获取到任何游戏数据 😢")
                return

            try:
                image_comp = await self._render_games(games)
                if image_comp is None:
                    # 纯文字模式
                    yield event.plain_result(self._format_games_as_text(games))
                else:
                    yield event.chain_result([image_comp])
            except Exception as render_err:
                logger.warning(f"Epic 免费游戏图片渲染失败，切换为文本模式: {render_err}")
                text_result = self._format_games_as_text(games)
                yield event.plain_result(f"【⚠️ 渲染失败，已切换为文本模式】\n\n{text_result}")

        except Exception as e:
            logger.error(f"获取 Epic 免费游戏信息失败: {e}")
            yield event.plain_result("获取 Epic 免费游戏信息失败，请稍后重试 😢")

    # ==================== 核心逻辑 ====================

    async def _get_session(self) -> aiohttp.ClientSession:
        """获取共享的 HTTP 会话（延迟初始化，加锁防竞态）"""
        if getattr(self, "_session_lock", None) is None:
            self._session_lock = asyncio.Lock()
            
        async with self._session_lock:
            if self._http_session is None or self._http_session.closed:
                self._http_session = aiohttp.ClientSession(
                    timeout=aiohttp.ClientTimeout(total=15)
                )
            return self._http_session

    @staticmethod
    def _normalize_api_urls(value) -> list[str]:
        """Normalize API URL config from list, comma-separated, or newline-separated input."""
        if isinstance(value, str):
            candidates = re.split(r"[\n,，;；]+", value)
        elif isinstance(value, (list, tuple, set)):
            candidates = []
            for item in value:
                if isinstance(item, str):
                    candidates.extend(re.split(r"[\n,，;；]+", item))
        else:
            candidates = []

        urls: list[str] = []
        seen: set[str] = set()
        for candidate in candidates:
            url = candidate.strip()
            if url and url not in seen:
                urls.append(url)
                seen.add(url)
        return urls

    async def _fetch_games(self) -> list[dict] | None:
        """从 API 获取 Epic 免费游戏数据，支持备用 API 自动回退"""
        # 构建尝试顺序：用户配置的 API 优先，然后是备用 API
        apis_to_try = []
        apis_to_try.extend(self.api_urls)
        for api in self.FALLBACK_APIS:
            if api not in apis_to_try:
                apis_to_try.append(api)

        if not apis_to_try:
            logger.warning("未配置 API 地址且无可用备用 API")
            return None

        last_error = None
        session = await self._get_session()
        # 强制使用 identity (无压缩) 以彻底解决 Brotli 解码问题。
        # 即使 server 忽略此头，identity 也是最通用的。
        headers = {
            "Accept-Encoding": "identity",
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        }
        for api_url in apis_to_try:
            try:
                async with session.get(api_url, headers=headers) as resp:
                    if resp.status != 200:
                        logger.warning(f"API {api_url} 请求失败，状态码: {resp.status}")
                        continue
                    data = await resp.json()

                # 安全解析：确保 data 类型正确，避免 AttributeError
                if isinstance(data, list):
                    games = data
                elif isinstance(data, dict):
                    games = data.get("data", [])
                else:
                    logger.warning(f"API {api_url} 返回了意外的数据类型: {type(data).__name__}")
                    games = []
                # 轻量数据清洗：仅保留 dict 类型的有效游戏条目
                games = [g for g in games if isinstance(g, dict)]
                if not games:
                    logger.info(f"API {api_url} 未返回有效游戏数据，尝试下一个")
                    continue

                return games

            except Exception as e:
                logger.warning(f"API {api_url} 请求出错: {e}")
                last_error = e
                continue

        if last_error:
            logger.error(f"所有 API 均请求失败，最后一个错误: {last_error}")
            raise last_error

        logger.info("所有 API 均未返回游戏数据")
        return None

    async def _sanitize_cover_url(self, url: str) -> str:
        """
        校验封面图 URL，防止 SSRF。
        兼容 TUN Fake IP 模式下的 IPv4/IPv6 Fake IP 地址，
        但只对可信的 Epic 官方图片域名放行。
        """
        if not url or not isinstance(url, str):
            return ""

        try:
            parsed = urlparse(url)

            # 只允许 HTTPS
            if parsed.scheme != "https":
                return ""

            hostname = parsed.hostname or ""
            hostname_lower = hostname.lower().rstrip(".")

            # 拒绝本机及本地域名
            blocked_hostnames = {
                "localhost",
                "localhost.localdomain",
                "ip6-localhost",
                "ip6-loopback",
            }

            if (
                hostname_lower in blocked_hostnames
                or hostname_lower.endswith(".local")
            ):
                return ""

            # 允许使用 TUN Fake IP 的可信封面域名
            trusted_cover_domains = (
                "epicgames.com",
                "unrealengine.com",
            )

            is_trusted_cover_host = any(
                hostname_lower == domain
                or hostname_lower.endswith("." + domain)
                for domain in trusted_cover_domains
            )

            try:
                loop = asyncio.get_running_loop()
                addr_info = await loop.getaddrinfo(hostname, None)

                for result in addr_info:
                    ip_str = result[4][0]
                    ip = ipaddress.ip_address(ip_str)

                    # TUN Fake IP：仅对 Epic 官方相关域名放行
                    if any(ip in network for network in TUN_FAKE_IP_NETWORKS):
                        if is_trusted_cover_host:
                            continue

                        logger.warning(
                            f"拒绝非可信域名的 Fake IP 地址: "
                            f"{hostname_lower} -> {ip}"
                        )
                        return ""

                    # 其他地址仍执行原来的安全检查
                    if (
                        ip.is_private
                        or ip.is_loopback
                        or ip.is_link_local
                        or ip.is_reserved
                        or ip.is_multicast
                        or ip.is_unspecified
                        or not getattr(ip, "is_global", True)
                    ):
                        logger.warning(
                            f"封面地址被安全检查拦截: "
                            f"{hostname_lower} -> {ip}"
                        )
                        return ""

            except Exception as exc:
                logger.warning(
                    f"封面域名解析失败: {hostname_lower}: {exc}"
                )
                return ""

            return url

        except Exception as exc:
            logger.warning(f"封面 URL 校验失败: {url}: {exc}")
            return ""

    # ==================== 渲染 ====================

    @staticmethod
    def _game_sort_key(g: dict):
        """排序键: 正在免费 > 即将免费，再按开始时间升序"""
        free_start = g.get("free_start_at", 0)
        if free_start is None:
            return (not g.get("is_free_now", False), 0)
        try:
            return (not g.get("is_free_now", False), int(free_start))
        except (ValueError, TypeError):
            pass
        try:
            dt_str = str(free_start).replace("Z", "+00:00")
            dt = datetime.fromisoformat(dt_str)
            return (not g.get("is_free_now", False), int(dt.timestamp()))
        except (ValueError, TypeError):
            pass
        return (not g.get("is_free_now", False), 0)

    def _find_font(self) -> str | None:
        """动态查找系统中可用的中文字体（结果会缓存）"""
        if self._font_searched:
            return self._font_path
        self._font_searched = True
        self._font_path = _discover_cjk_font()
        if self._font_path:
            logger.info(f"本地渲染将使用字体: {self._font_path}")
        else:
            logger.warning("未找到可用的中文字体，本地渲染将不可用。建议安装: apt install fonts-noto-cjk")
        return self._font_path

    async def _render_games(self, games: list[dict]) -> Comp.Image | None:
        """根据 render_mode 分发到对应渲染器，返回 Image 组件或 None（纯文字模式）"""
        if self.render_mode == "纯文字":
            return None  # 调用方会处理纯文字输出
        elif self.render_mode == "本地渲染":
            if not HAS_PILLOW:
                raise RuntimeError("Pillow 未安装，无法使用本地渲染模式")
            return await self._render_games_local(games)
        elif self.render_mode == "API渲染":
            return await self._render_games_api(games)
        else:  # 自动: 先尝试 API，失败后回退本地
            try:
                return await self._render_games_api(games)
            except Exception as e:
                logger.warning(f"API 渲染失败，尝试切换到本地渲染: {e}")
                if HAS_PILLOW:
                    return await self._render_games_local(games)
                raise

    async def _render_games_api(self, games: list[dict]) -> Comp.Image:
        """按 Epic 原浏览器布局截图，失败时回退到框架 T2I。"""
        render_games = copy.deepcopy(games)

        for game in render_games:
            game["title"] = html.escape(str(game.get("title", "")))
            raw_desc = str(game.get("description", ""))
            clean_desc = re.sub(r'\[/?[a-zA-Z0-9]+\]', '', raw_desc)
            game["description"] = html.escape(clean_desc)
            game["original_price_desc"] = html.escape(str(game.get("original_price_desc", "")))
            game["free_start"] = html.escape(str(game.get("free_start", "")))
            game["free_end"] = html.escape(str(game.get("free_end", "")))
            safe_cover = await self._sanitize_cover_url(game.get("cover", ""))
            game["cover"] = html.escape(safe_cover, quote=True)

        all_games = sorted(render_games, key=self._game_sort_key)

        render_data = {
            "all_games": all_games,
            "theme": self.theme,
        }

        # 与 who_at_me 一致：优先让 Playwright 截取页面元素本身。viewport
        # 只决定 CSS 排版环境，截图宽高由 body 的实际边界决定。
        try:
            render_result = await asyncio.wait_for(
                self._render_html_with_browser(HTML_TEMPLATE, render_data),
                timeout=45,
            )
            return self._image_component_from_t2i_result(render_result)
        except Exception as exc:
            logger.warning(
                "浏览器元素截图失败，回退到 AstrBot T2I: "
                f"{type(exc).__name__}: {exc}"
            )

        last_error: Exception | None = None
        for options in self._t2i_render_options():
            try:
                render_result = await self.html_render(
                    HTML_TEMPLATE,
                    render_data,
                    return_url=False,
                    options=options,
                )
                return self._image_component_from_t2i_result(
                    render_result,
                    crop_css_width=T2I_BROWSER_WIDTH,
                )
            except Exception as exc:
                last_error = exc
                logger.warning(
                    "AstrBot T2I 渲染失败，尝试下一策略: "
                    f"{type(exc).__name__}: {exc}"
                )

        if last_error:
            raise last_error
        raise RuntimeError("T2I 渲染没有返回有效图片")

    async def _render_html_with_browser(
        self,
        template: str,
        data: dict,
    ) -> bytes:
        """在原 600px 浏览器画布中渲染，并按 body 的自然边界截图。"""
        from jinja2 import Environment
        from playwright.async_api import async_playwright

        # 上游字段已逐项 html.escape，关闭 Jinja 二次转义。
        html_text = Environment(autoescape=False).from_string(template).render(**data)
        browser = None
        async with async_playwright() as playwright:
            try:
                browser = await playwright.chromium.launch(
                    args=["--disable-dev-shm-usage", "--disable-gpu", "--no-sandbox"]
                )
                page = await browser.new_page(
                    viewport={
                        "width": T2I_BROWSER_WIDTH,
                        "height": T2I_INITIAL_VIEWPORT_HEIGHT,
                    },
                    device_scale_factor=2,
                )
                await page.set_content(
                    html_text,
                    wait_until="domcontentloaded",
                    timeout=30_000,
                )
                await self._wait_for_browser_assets(page)

                # 参考 message_stats: 动态同步视口以实现高清无留白截图
                rect = await page.evaluate("""
                    () => {
                        const el = document.querySelector('.app') || document.body;
                        return {
                            width: Math.ceil(el.offsetWidth),
                            height: Math.ceil(el.offsetHeight)
                        };
                    }
                """)
                await page.set_viewport_size({"width": rect["width"], "height": rect["height"]})
                return await page.screenshot(
                    type="png", 
                    full_page=True, 
                    animations="disabled",
                    omit_background=True
                )
            finally:
                if browser is not None:
                    await browser.close()

    @staticmethod
    def _t2i_render_options() -> list[dict]:
        """兼容 AstrBot 本地/远程 T2I 的两级截图策略。"""
        return [
            {
                "full_page": True,
                "type": "png",
                "device_scale_factor_level": "ultra",
                "animations": "disabled",
                "scale": "css",
                "timeout": 50_000,
            },
            {
                "full_page": True,
                "type": "jpeg",
                "quality": 80,
                "device_scale_factor_level": "high",
                "animations": "disabled",
                "scale": "css",
                "timeout": 100_000,
            },
        ]

    @staticmethod
    async def _wait_for_browser_assets(page) -> None:
        """等待字体和封面图加载；单个资源失败不会阻塞整张截图。"""
        try:
            await page.evaluate(
                """
                async () => {
                  const delay = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
                  if (document.fonts && document.fonts.ready) {
                    await Promise.race([
                      document.fonts.ready.catch(() => {}),
                      delay(1500),
                    ]);
                  }
                  const images = Array.from(document.images || []);
                  await Promise.race([
                    Promise.all(images.map((img) => new Promise((resolve) => {
                      if (img.complete) {
                        resolve();
                        return;
                      }
                      img.addEventListener("load", resolve, { once: true });
                      img.addEventListener("error", resolve, { once: true });
                    }))),
                    delay(10000),
                  ]);
                }
                """
            )
            await page.wait_for_timeout(300)
        except Exception as exc:
            logger.debug(
                "等待浏览器资源加载失败，继续截图: "
                f"{type(exc).__name__}: {exc}"
            )

    @staticmethod
    def _has_image_magic(data: bytes) -> bool:
        return data.startswith(b"\x89PNG") or data.startswith(b"\xff\xd8")

    @staticmethod
    def _crop_t2i_to_browser_width(data: bytes, css_width: int) -> bytes:
        """裁掉 T2I 默认宽页面右侧区域，高度保持浏览器自然高度。支持检测并保持 Device Scale Factor。"""
        if not HAS_PILLOW or css_width <= 0:
            return data
        try:
            with PILImage.open(io.BytesIO(data)) as image:
                # 自动计算倍率（例如 1200 / 600 = 2.0x）
                scale = max(1.0, image.width / 1280.0) if image.width > 800 else 1.0
                # 如果是针对特定的 T2I 浏览器模拟，通常宽度是 1280px
                # 但如果渲染器直接返回了 2x 的 600px 页面（1200px），我们需要处理
                
                # 策略：如果图片宽度远大于目标 CSS 宽度，尝试检测倍率
                target_px_width = css_width
                if image.width >= css_width * 1.5:
                    # 极大概率是 2x 甚至更高倍率的截图
                    # 检查是否是 2x (1200) 或默认 1280
                    if abs(image.width - 1200) < 50: # Playwright 2x
                        target_px_width = css_width * 2
                    elif image.width >= 1280: # AstrBot Default T2I
                        # 在 1280px 容器里，内容只占左侧 css_width
                        # 如果是 2x 的 1280 (2560)，则需要对应倍率
                        scale = image.width / 1280.0
                        target_px_width = int(css_width * scale)
                
                if image.width <= target_px_width:
                    return data
                
                cropped = image.crop((0, 0, target_px_width, image.height))
                output = io.BytesIO()
                if data.startswith(b"\xff\xd8"):
                    cropped.convert("RGB").save(
                        output,
                        format="JPEG",
                        quality=92,
                        optimize=True,
                    )
                else:
                    cropped.save(output, format="PNG")
                return output.getvalue()
        except Exception as exc:
            logger.debug(
                "T2I 右侧空白裁切跳过: "
                f"{type(exc).__name__}: {exc}"
            )
            return data

    @classmethod
    def _image_component_from_t2i_result(
        cls,
        render_result: bytes | bytearray | str,
        crop_css_width: int | None = None,
    ) -> Comp.Image:
        """Convert AstrBot T2I bytes/path output to a portable image component."""
        if isinstance(render_result, (bytes, bytearray)):
            image_data = bytes(render_result)
            if not cls._has_image_magic(image_data):
                raise RuntimeError("T2I renderer returned invalid image bytes")
            if crop_css_width is not None:
                image_data = cls._crop_t2i_to_browser_width(
                    image_data,
                    crop_css_width,
                )
            encoded = base64.b64encode(image_data).decode("ascii")
            return Comp.Image(file=f"base64://{encoded}")

        if not isinstance(render_result, str) or not render_result:
            raise RuntimeError("T2I renderer returned an empty or unsupported result")

        if render_result.startswith("base64://"):
            try:
                image_data = base64.b64decode(render_result.removeprefix("base64://"))
            except Exception as exc:
                raise RuntimeError("T2I renderer returned invalid base64 data") from exc
            if not cls._has_image_magic(image_data):
                raise RuntimeError("T2I renderer returned non-image base64 data")
            if crop_css_width is not None:
                image_data = cls._crop_t2i_to_browser_width(
                    image_data,
                    crop_css_width,
                )
            encoded = base64.b64encode(image_data).decode("ascii")
            return Comp.Image(file=f"base64://{encoded}")

        if render_result.startswith(("http://", "https://")):
            logger.warning(
                "T2I renderer returned a URL despite return_url=False; "
                "falling back to a URL image component"
            )
            return Comp.Image.fromURL(render_result)

        image_path = Path(render_result)
        if not image_path.is_file():
            raise RuntimeError(f"T2I renderer returned a missing image path: {render_result}")

        try:
            image_data = image_path.read_bytes()
        except OSError as exc:
            raise RuntimeError(f"Unable to read T2I image: {image_path}") from exc

        if not cls._has_image_magic(image_data):
            raise RuntimeError("T2I renderer returned a non-image file")

        if crop_css_width is not None:
            image_data = cls._crop_t2i_to_browser_width(
                image_data,
                crop_css_width,
            )
            encoded = base64.b64encode(image_data).decode("ascii")
            return Comp.Image(file=f"base64://{encoded}")

        return Comp.Image.fromFileSystem(str(image_path.resolve()))

    async def _download_cover_image(self, url: str):
        """下载封面图并返回 PIL Image 对象"""
        safe_url = await self._sanitize_cover_url(url)
        if not safe_url:
            return None
        try:
            session = await self._get_session()
            async with session.get(safe_url, timeout=aiohttp.ClientTimeout(total=10)) as resp:
                if resp.status != 200:
                    return None
                data = await resp.read()
                return PILImage.open(io.BytesIO(data))
        except Exception:
            return None

    @staticmethod
    def _draw_snowflakes(img: "PILImage.Image", scale: int) -> None:
        """下雪主题：在背景上绘制静态雪花点缀（固定随机种子，渲染结果可复现）"""
        rng = random.Random(20261228)
        draw = ImageDraw.Draw(img, "RGBA")
        w, h = img.size
        count = max(8, (w * h) // (16000 * scale * scale))
        for _ in range(count):
            x = rng.uniform(0, w)
            y = rng.uniform(0, h)
            r = rng.uniform(1.2, 3.4) * scale
            alpha = rng.randint(110, 210)
            draw.ellipse([(x - r, y - r), (x + r, y + r)], fill=(255, 255, 255, alpha))

    @staticmethod
    def _draw_snow_ground(img: "PILImage.Image", scale: int) -> None:
        """下雪主题：在画布底部绘制两层起伏的积雪"""
        draw = ImageDraw.Draw(img, "RGBA")
        w, h = img.size
        layers = (
            (34, 8, 60, 0.0, (255, 255, 255, 170)),
            (20, 6, 45, 2.0, (255, 255, 255, 240)),
        )
        for base, amp, period, phase, color in layers:
            points = [
                (x, h - base * scale + amp * scale * math.sin(x / (period * scale) + phase))
                for x in range(0, w + 1, 4 * scale)
            ]
            points += [(w, h), (0, h)]
            draw.polygon(points, fill=color)

    @staticmethod
    def _draw_flake_icon(draw, cx, cy, r, color, width):
        """绘制六角雪花图标：六条辐条 + 每条辐条末端的人字形冰晶分叉"""
        for k in range(6):
            ang = math.pi / 2 + k * math.pi / 3
            dx, dy = math.cos(ang), math.sin(ang)
            draw.line([(cx, cy), (cx + r * dx, cy + r * dy)], fill=color, width=width)
            # 在 60% 处向两侧后方画出分叉
            bx, by = cx + 0.6 * r * dx, cy + 0.6 * r * dy
            bl = 0.32 * r
            for side in (-1, 1):
                ba = ang + side * math.pi / 3.5
                draw.line([(bx, by), (bx + bl * math.cos(ba), by + bl * math.sin(ba))],
                          fill=color, width=width)

    @staticmethod
    def _draw_snow_backdrop(img: "PILImage.Image", scale: int) -> None:
        """下雪主题远景：朦胧月亮 + 两层雪山剪影（带雪顶）"""
        S = scale
        w, h = img.size
        draw = ImageDraw.Draw(img, "RGBA")
        # 月亮：径向渐变柔光（避免同心圆环的生硬感）
        mx, my = w - 52 * S, 44 * S
        glow_r = 36 * S
        grad = PILImage.radial_gradient("L").resize((glow_r * 2, glow_r * 2), PILImage.LANCZOS)
        glow = PILImage.new("RGBA", (glow_r * 2, glow_r * 2), (255, 255, 255, 0))
        glow.putalpha(grad.point(lambda v: max(0, 200 - v)))
        img.paste(glow, (mx - glow_r, my - glow_r), glow)
        glow.close()
        grad.close()
        r = 20 * S
        draw.ellipse([(mx - r, my - r), (mx + r, my + r)], fill=(255, 255, 255, 240))
        # 雪山：坐标为 (x, 距山脚高度)，山脚位于底部积雪上方
        base = h - 34 * S
        far = [(0, 60), (70, 130), (130, 75), (210, 145), (290, 70),
               (370, 115), (450, 60), (520, 110), (600, 50)]
        near = [(0, 30), (90, 90), (180, 35), (260, 80), (360, 30),
                (460, 75), (560, 30), (600, 50)]
        for peaks, color in ((far, (148, 180, 216, 80)), (near, (122, 158, 202, 70))):
            pts = [(x * S, base - ph * S) for x, ph in peaks]
            pts += [(w, h), (0, h)]
            draw.polygon(pts, fill=color)
        # 远山雪顶
        for px, ph in ((70, 130), (210, 145), (520, 110)):
            x, y = px * S, base - ph * S
            draw.polygon(
                [(x - 12 * S, y + 12 * S), (x, y), (x + 12 * S, y + 12 * S),
                 (x + 6 * S, y + 9 * S), (x, y + 13 * S), (x - 6 * S, y + 9 * S)],
                fill=(255, 255, 255, 190),
            )

    @staticmethod
    def _draw_snow_scene(img: "PILImage.Image", scale: int) -> None:
        """下雪主题近景：雪堆上的松树、礼物盒与雪人"""
        S = scale
        w, h = img.size
        draw = ImageDraw.Draw(img, "RGBA")
        pine, pine2 = (109, 148, 181, 255), (127, 163, 194, 255)
        trunk = (138, 111, 92, 255)

        def tree(cx, bottom, size, color):
            # size: 1.0 大树 / 0.65 小树
            u = size * S
            draw.rectangle([(cx - 3 * u, bottom - 10 * u), (cx + 3 * u, bottom)], fill=trunk)
            for top, half, bot in ((60, 16, 30), (44, 20, 16), (30, 24, 0)):
                draw.polygon(
                    [(cx, bottom - top * u), (cx + half * u, bottom - bot * u),
                     (cx - half * u, bottom - bot * u)],
                    fill=color,
                )
            # 树顶积雪
            draw.polygon(
                [(cx, bottom - 60 * u), (cx + 8 * u, bottom - 45 * u),
                 (cx, bottom - 47 * u), (cx - 8 * u, bottom - 45 * u)],
                fill=(255, 255, 255, 205),
            )

        tree(46 * S, h - 14 * S, 1.0, pine)
        tree(95 * S, h - 10 * S, 0.65, pine2)
        tree(560 * S, h - 14 * S, 1.0, pine)

        # 礼物盒
        gx, gy = 122 * S, h - 32 * S
        draw.rounded_rectangle([(gx, gy), (gx + 20 * S, gy + 16 * S)], radius=2 * S,
                               fill=(201, 128, 128, 255))
        draw.rectangle([(gx + 8 * S, gy), (gx + 12 * S, gy + 16 * S)], fill=(243, 227, 195, 255))
        for bx in (gx + 6 * S, gx + 14 * S):
            draw.ellipse([(bx - 4 * S, gy - 6 * S), (bx + 4 * S, gy)], fill=(243, 227, 195, 255))

        # 雪人
        cx = 505 * S
        by, ty = h - 26 * S, h - 46 * S
        outline = (185, 207, 228, 255)
        face = (70, 97, 127, 255)
        lw = max(1, int(1.5 * S))
        draw.line([(cx - 13 * S, by - 6 * S), (cx - 23 * S, by - 14 * S)], fill=trunk, width=2 * S)
        draw.line([(cx + 13 * S, by - 6 * S), (cx + 23 * S, by - 14 * S)], fill=trunk, width=2 * S)
        draw.ellipse([(cx - 13 * S, by - 13 * S), (cx + 13 * S, by + 13 * S)],
                     fill=(255, 255, 255, 255), outline=outline, width=lw)
        draw.ellipse([(cx - 9 * S, ty - 9 * S), (cx + 9 * S, ty + 9 * S)],
                     fill=(255, 255, 255, 255), outline=outline, width=lw)
        for ex in (cx - 3 * S, cx + 3 * S):
            draw.ellipse([(ex - 1.3 * S, ty - 4.3 * S), (ex + 1.3 * S, ty - 1.7 * S)], fill=face)
        draw.polygon([(cx, ty), (cx + 8 * S, ty + 2 * S), (cx, ty + 4 * S)], fill=(232, 150, 74, 255))
        scarf = (217, 138, 138, 255)
        draw.line([(cx - 9 * S, ty + 9 * S), (cx + 9 * S, ty + 9 * S)], fill=scarf, width=3 * S)
        draw.rounded_rectangle([(cx + 4 * S, ty + 9 * S), (cx + 8 * S, ty + 18 * S)],
                               radius=1.5 * S, fill=scarf)
        for by2 in (by - 3 * S, by + 3 * S):
            draw.ellipse([(cx - 1.2 * S, by2 - 1.2 * S), (cx + 1.2 * S, by2 + 1.2 * S)], fill=face)

    @staticmethod
    def _draw_card_snow(img: "PILImage.Image", x: int, y: int, cw: int, ch: int, scale: int) -> None:
        """下雪主题：卡片顶沿积雪（白色雪檐 + 圆弧雪滴，按卡片圆角裁剪）

        以 2x 超采样绘制后缩小抗锯齿；合成时必须把雪檐自身 alpha 与
        卡片圆角蒙版相乘，否则透明区域会把黑色 RGB 底贴到卡片上。
        """
        from PIL import ImageChops
        S = scale * 2
        tile_h = 12 * S
        tile = PILImage.new("RGBA", (cw * 2, tile_h), (0, 0, 0, 0))
        d = ImageDraw.Draw(tile)
        snow = (255, 255, 255, 242)
        d.rectangle([(0, 0), (cw * 2, 5 * S)], fill=snow)
        # 雪滴图案整体水平居中，保证左右边缘对称
        r = 4 * S
        step = 18 * S
        n = max(1, int((cw * 2 - 12 * S) / step) + 1)
        start = (cw * 2 - (n - 1) * step) / 2
        for i in range(n):
            cx = start + i * step
            d.ellipse([(cx - r, 5 * S - r), (cx + r, 5 * S + r)], fill=snow)
        tile = tile.resize((cw, 12 * scale), PILImage.LANCZOS)
        mask = PILImage.new("L", (cw * 2, ch * 2), 0)
        ImageDraw.Draw(mask).rounded_rectangle(
            [(0, 0), (cw * 2 - 1, ch * 2 - 1)], radius=16 * S, fill=255,
        )
        mask = mask.resize((cw, ch), PILImage.LANCZOS).crop((0, 0, cw, 12 * scale))
        combined = ImageChops.multiply(tile.getchannel("A"), mask)
        img.paste(tile.convert("RGB"), (x, y), combined)
        tile.close()
        mask.close()

    async def _render_games_local(self, games: list[dict]) -> Comp.Image:
        """使用 Pillow 本地渲染游戏卡片，返回 base64 编码的 Image 组件"""

        fp = self._find_font()
        if not fp:
            raise RuntimeError("未找到可用的 CJK 字体，无法进行本地渲染")

        # --- 缩放与字体 ---
        S = 2  # 2x 高清缩放
        f_header = ImageFont.truetype(fp, 24 * S)
        f_status = ImageFont.truetype(fp, 13 * S)
        f_title = ImageFont.truetype(fp, 18 * S)
        f_desc = ImageFont.truetype(fp, 14 * S)
        f_price = ImageFont.truetype(fp, 14 * S)
        f_footer = ImageFont.truetype(fp, 11 * S)

        # --- 布局常量 ---
        W = 600 * S
        PAD = 24 * S
        GAP = 28 * S
        CPAD = 14 * S
        CRAD = 16 * S
        CW = (W - PAD * 2 - GAP) // 2
        TAW = CW - CPAD * 2
        COV_W = TAW
        COV_H = int(COV_W * 10 / 16)
        COV_RAD = 10 * S

        def _lh(font, extra_px=8):
            bbox = font.getbbox("Ag中")
            return (bbox[3] - bbox[1]) + extra_px * S

        LH_S = _lh(f_status)
        LH_T = _lh(f_title)
        LH_D = _lh(f_desc, 6)
        LH_P = _lh(f_price)

        # --- 颜色 ---
        if self.theme == "snow":
            BG = (220, 233, 245)
            CARD_BG = (247, 251, 255)
            HDR_C = (47, 111, 179)
            TTL_C = (26, 42, 66)
            DSC_C = (90, 108, 132)
            FR_C = (30, 142, 90)
            UP_C = (214, 122, 24)
            PO_C = (150, 164, 182)
            FTR_C = (140, 160, 184)
        elif self.theme == "dark":
            BG = (23, 26, 33)
            CARD_BG = (30, 45, 62)
            HDR_C = (102, 192, 244)
            TTL_C = (229, 229, 229)
            DSC_C = (143, 152, 160)
            FR_C = (102, 187, 106)
            UP_C = (255, 167, 38)
            PO_C = (98, 111, 120)
            FTR_C = (76, 96, 112)
        else:
            BG = (232, 234, 240)
            CARD_BG = (245, 247, 252)
            HDR_C = (26, 26, 46)
            TTL_C = (17, 17, 17)
            DSC_C = (85, 85, 85)
            FR_C = (46, 125, 50)
            UP_C = (230, 81, 0)
            PO_C = (153, 153, 153)
            FTR_C = (170, 170, 170)

        # --- 数据清洗（无需 HTML 转义） ---
        cleaned: list[dict] = []
        for game in games:
            raw_desc = str(game.get("description", ""))
            cleaned.append({
                "title": str(game.get("title", "")),
                "description": re.sub(r'\[/?[a-zA-Z0-9]+\]', '', raw_desc),
                "original_price_desc": str(game.get("original_price_desc", "")),
                "free_start": str(game.get("free_start", "")),
                "free_end": str(game.get("free_end", "")),
                "cover_url": game.get("cover", ""),
                "is_free_now": game.get("is_free_now", False),
                "free_start_at": game.get("free_start_at", 0),
            })
        all_games = sorted(cleaned, key=self._game_sort_key)

        # --- 并发下载封面 ---
        cover_imgs: dict[int, PILImage.Image] = {}
        sem = asyncio.Semaphore(5)

        async def _dl(idx: int, url: str):
            async with sem:
                img = await self._download_cover_image(url)
                if img is not None:
                    cover_imgs[idx] = img

        dl_tasks = [_dl(i, g["cover_url"]) for i, g in enumerate(all_games) if g["cover_url"]]
        if dl_tasks:
            await asyncio.gather(*dl_tasks)

        # --- 预计算每张卡片布局 ---
        cards: list[dict] = []
        for i, game in enumerate(all_games):
            if game["is_free_now"]:
                st = f"现在免费，结束日期: {game['free_end']}"
            else:
                st = f"即将推出，{game['free_start']} ~ {game['free_end']}"
            s_lines = _wrap_text(st, f_status, TAW, None)
            t_lines = _wrap_text(game["title"], f_title, TAW, None)
            d_lines = _wrap_text(game["description"], f_desc, TAW, None)
            has_cov = i in cover_imgs

            h = CPAD
            h += len(s_lines) * LH_S + 8 * S
            if has_cov:
                h += COV_H + 10 * S
            h += len(t_lines) * LH_T + 8 * S
            if d_lines:
                h += len(d_lines) * LH_D + 10 * S
            h += LH_P + CPAD

            cards.append({
                "game": game, "s_lines": s_lines, "t_lines": t_lines,
                "d_lines": d_lines, "has_cov": has_cov, "idx": i, "h": h,
            })

        # --- 空状态 ---
        if not cards:
            eh = 300 * S
            img = PILImage.new("RGB", (W, eh), BG)
            if self.theme == "snow":
                self._draw_snow_backdrop(img, S)
                self._draw_snowflakes(img, S)
                self._draw_snow_ground(img, S)
                self._draw_snow_scene(img, S)
            draw = ImageDraw.Draw(img)
            hdr = "Epic免费游戏"
            draw.text(((W - f_header.getlength(hdr)) / 2, PAD), hdr, fill=HDR_C, font=f_header)
            if self.theme == "snow":
                hw = f_header.getlength(hdr)
                hb = f_header.getbbox("Ag中")
                hcy = PAD + (hb[3] - hb[1]) / 2
                for fx in ((W - hw) / 2 - 22 * S, (W + hw) / 2 + 22 * S):
                    self._draw_flake_icon(draw, fx, hcy, 8 * S, HDR_C, max(1, int(1.5 * S)))
            hint = "暂无免费游戏数据 🎮"
            draw.text(((W - f_title.getlength(hint)) / 2, eh // 2), hint, fill=DSC_C, font=f_title)
            return self._pil_to_comp_image(img)

        # --- 计算行高与总高 ---
        rows: list[tuple] = []
        for i in range(0, len(cards), 2):
            left = cards[i]
            right = cards[i + 1] if i + 1 < len(cards) else None
            rh = left["h"] if right is None else max(left["h"], right["h"])
            rows.append((left, right, rh))

        hdr_bbox = f_header.getbbox("Ag中")
        hdr_h = hdr_bbox[3] - hdr_bbox[1]
        header_block = PAD + hdr_h + 22 * S

        ftr_bbox = f_footer.getbbox("Ag中")
        ftr_h = ftr_bbox[3] - ftr_bbox[1]
        footer_block = 20 * S + ftr_h + PAD
        if self.theme == "snow":
            # 为底部积雪留出空间，避免页脚压在雪堆上
            footer_block += 32 * S

        grid_h = sum(rh for _, _, rh in rows) + GAP * max(0, len(rows) - 1)
        total_h = header_block + grid_h + footer_block

        # --- 创建画布并绘制 ---
        img = PILImage.new("RGB", (W, total_h), BG)
        if self.theme == "snow":
            self._draw_snow_backdrop(img, S)
            self._draw_snowflakes(img, S)
            self._draw_snow_ground(img, S)
            self._draw_snow_scene(img, S)
        draw = ImageDraw.Draw(img)

        # 标题
        hdr = "Epic免费游戏"
        draw.text(((W - f_header.getlength(hdr)) / 2, PAD), hdr, fill=HDR_C, font=f_header)
        if self.theme == "snow":
            hw = f_header.getlength(hdr)
            hcy = PAD + hdr_h / 2
            for fx in ((W - hw) / 2 - 22 * S, (W + hw) / 2 + 22 * S):
                self._draw_flake_icon(draw, fx, hcy, 8 * S, HDR_C, max(1, int(1.5 * S)))

        y = header_block
        for left, right, row_h in rows:
            for col, cd in enumerate([left, right]):
                if cd is None:
                    continue
                game = cd["game"]
                x = PAD + col * (CW + GAP)

                # 卡片背景（圆角矩形）
                draw.rounded_rectangle(
                    [(x, y), (x + CW, y + row_h)],
                    radius=CRAD, fill=CARD_BG,
                )
                if self.theme == "snow":
                    self._draw_card_snow(img, x, y, CW, row_h, S)

                cx = x + CPAD
                cy = y + CPAD

                # 状态文本
                sc = FR_C if game["is_free_now"] else UP_C
                for ln in cd["s_lines"]:
                    draw.text((cx, cy), ln, fill=sc, font=f_status)
                    cy += LH_S
                cy += 8 * S

                # 封面
                if cd["has_cov"]:
                    cov = cover_imgs[cd["idx"]]
                    cov_rgb = cov.convert("RGB").resize((COV_W, COV_H), PILImage.LANCZOS)
                    # 创建圆角蒙版
                    mask = PILImage.new("L", (COV_W, COV_H), 0)
                    ImageDraw.Draw(mask).rounded_rectangle(
                        [(0, 0), (COV_W - 1, COV_H - 1)], radius=COV_RAD, fill=255,
                    )
                    img.paste(cov_rgb, (cx, cy), mask)
                    cov_rgb.close()
                    mask.close()
                    cy += COV_H + 10 * S

                # 标题
                for ln in cd["t_lines"]:
                    draw.text((cx, cy), ln, fill=TTL_C, font=f_title)
                    cy += LH_T
                cy += 8 * S

                # 描述
                for ln in cd["d_lines"]:
                    draw.text((cx, cy), ln, fill=DSC_C, font=f_desc)
                    cy += LH_D
                if cd["d_lines"]:
                    cy += 10 * S

                # 价格
                if game["is_free_now"]:
                    px = cx
                    orig = game["original_price_desc"]
                    if orig and orig != "0":
                        ow = f_price.getlength(orig)
                        draw.text((px, cy), orig, fill=PO_C, font=f_price)
                        # 删除线
                        line_y = cy + LH_P // 2
                        draw.line([(px, line_y), (px + ow, line_y)], fill=PO_C, width=S)
                        px += int(ow) + 8 * S
                    draw.text((px, cy), "免费", fill=FR_C, font=f_price)
                else:
                    draw.text((cx, cy), game["original_price_desc"], fill=UP_C, font=f_price)

            y += row_h + GAP

        # 页脚
        ftr = "Epic Games 周免游戏推送 · by xiaoruange39 · Powered by AstrBot"
        ftr_w = f_footer.getlength(ftr)
        draw.text(((W - ftr_w) / 2, total_h - PAD - ftr_h), ftr, fill=FTR_C, font=f_footer)

        # 清理封面资源
        for cov in cover_imgs.values():
            try:
                cov.close()
            except Exception:
                pass

        return self._pil_to_comp_image(img)

    @staticmethod
    def _pil_to_comp_image(img: "PILImage.Image") -> Comp.Image:
        """将 PIL Image 转换为 base64 编码的 Comp.Image 组件"""
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=90, optimize=True)
        img.close()
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        return Comp.Image(file=f"base64://{b64}")

    def _format_games_as_text(self, games: list[dict]) -> str:
        """将游戏数据格式化为纯文本，作为渲染失败时的兜底方案"""
        lines = ["🎮 Epic 免费游戏列表", ""]
        for game in games:
            title = game.get("title", "未知游戏")
            is_free = game.get("is_free_now", False)
            start = game.get("free_start", "")
            end = game.get("free_end", "")
            price = game.get("original_price_desc", "免费")
            
            if is_free:
                status = f"✅ 正在免费 (至 {end})"
            else:
                status = f"⏳ 即将推出 ({start} ~ {end})"
            
            lines.append(f"【{title}】")
            lines.append(f"状态: {status}")
            lines.append(f"原价: {price}")
            lines.append("--------------------")
        
        lines.append("Tip: 图片渲染服务稳定后将恢复图片展示。")
        return "\n".join(lines)

    # ==================== 定时任务 ====================

    def _start_cron_task(self):
        """启动 Cron 定时任务"""
        if self._cron_task and not self._cron_task.done():
            self._cron_task.cancel()

        self._cron_task = asyncio.create_task(self._cron_loop())

    async def _cron_loop(self):
        """Cron 循环：调度与重试解耦"""
        try:
            cron = croniter(self.cron_time)
        except (ValueError, KeyError) as e:
            logger.error(f"无效的 Cron 表达式 '{self.cron_time}': {e}")
            return

        max_retries = 5  # 每个调度点最大重试次数

        while True:
            try:
                # === 调度阶段：等待下一个 Cron 时间点 ===
                next_time = cron.get_next(datetime)
                now = datetime.now()
                wait_seconds = (next_time - now).total_seconds()

                if wait_seconds > 0:
                    logger.info(f"Epic 定时推送：下次执行时间 {next_time.strftime('%Y-%m-%d %H:%M:%S')}，等待 {wait_seconds:.0f} 秒")
                    await asyncio.sleep(wait_seconds)

                # === 执行阶段：在当前调度点内重试 ===
                retry_delay = 30  # 初始重试延迟（秒）
                max_retry_delay = 600  # 最大重试延迟（秒）

                for attempt in range(1, max_retries + 1):
                    try:
                        await self._cron_push()
                        break  # 成功，跳出重试循环，推进到下一个 cron 时间
                    except Exception as e:
                        if attempt < max_retries:
                            logger.error(f"Epic 定时推送第 {attempt} 次尝试失败: {e}，{retry_delay} 秒后重试")
                            await asyncio.sleep(retry_delay)
                            retry_delay = min(retry_delay * 2, max_retry_delay)
                        else:
                            logger.error(f"Epic 定时推送第 {attempt} 次尝试失败: {e}，已达最大重试次数，等待下一个调度点")

            except asyncio.CancelledError:
                logger.info("Epic 定时推送任务已取消")
                break
            except Exception as e:
                # cron.get_next() 或其他意外错误
                logger.error(f"Epic 定时推送调度出错: {e}，60 秒后重试")
                await asyncio.sleep(60)

    async def _cron_push(self):
        """定时推送逻辑"""
        # 从配置中获取推送目标，去重
        all_targets = list(dict.fromkeys(self.push_targets))

        if not all_targets:
            logger.info("没有推送目标，跳过 Epic 免费游戏推送")
            return

        try:
            games = await self._fetch_games()
            if not games:
                return

            # 缓存对比（对列表项按稳定键排序后比较，避免仅因顺序变化触发误推送）
            if self.enable_cache:
                last_data = self._load_cache()
                # 按游戏标题和时间组合排序后再序列化，解决同名元素排列不唯一问题
                def _cache_sort_key(g):
                    return f"{g.get('title', '')}_{g.get('free_start_at', 0)}"
                new_data_str = json.dumps(
                    sorted(games, key=_cache_sort_key),
                    ensure_ascii=False, sort_keys=True
                )
                last_data_str = json.dumps(
                    sorted(last_data, key=_cache_sort_key),
                    ensure_ascii=False, sort_keys=True
                ) if last_data else None

                if last_data_str == new_data_str:
                    logger.info("Epic 免费游戏数据未更新，跳过推送")
                    return

            logger.info(f"Epic 免费游戏数据已更新，正在推送到 {len(all_targets)} 个会话...")

            # 渲染消息内容
            rendered = await self._render_games(games)

            # 推送到所有目标（采用并发执行和 Semaphore 限流）
            semaphore = asyncio.Semaphore(5)
            success_count = 0

            async def send_to_target(umo_target: str):
                nonlocal success_count
                async with semaphore:
                    try:
                        msg_chain = MessageChain()
                        if rendered is None:
                            msg_chain.message(self._format_games_as_text(games))
                        else:
                            msg_chain.chain = [rendered]
                        await self.context.send_message(umo_target, msg_chain)
                        success_count += 1
                    except Exception as e:
                        logger.error(f"推送到 {umo_target} 失败: {e}")

            if all_targets:
                tasks = [send_to_target(umo) for umo in all_targets]
                await asyncio.gather(*tasks)

            # 仅在有成功发送时更新缓存，或者本身没有目标配置时（逻辑防空）
            if self.enable_cache:
                if success_count > 0:
                    self._save_cache(games)
                    logger.info("Epic 免费游戏推送完成（已更新缓存）")
                else:
                    logger.warning("所有配置的推送目标均发送失败，本次不更新缓存，等待下个周期重试。")
            else:
                logger.info("Epic 免费游戏推送完成")

        except Exception as e:
            logger.error(f"Epic 定时推送执行出错: {e}")
            raise  # 向上抛出，让 _cron_loop 的指数退避重试机制生效

    # ==================== 持久化 ====================

    def _load_cache(self) -> list | None:
        """加载缓存数据"""
        if self.cache_path.exists():
            try:
                with open(self.cache_path, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception as e:
                logger.warning(f"读取缓存失败: {e}")
        return None

    def _save_cache(self, data: list):
        """保存缓存数据"""
        try:
            with open(self.cache_path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except Exception as e:
            logger.error(f"保存缓存失败: {e}")

    # ==================== 生命周期 ====================

    async def terminate(self):
        """插件卸载/停用时调用"""
        if self._cron_task and not self._cron_task.done():
            self._cron_task.cancel()
            try:
                await self._cron_task
            except asyncio.CancelledError:
                pass

        # 关闭共享 HTTP 会话
        if self._http_session and not self._http_session.closed:
            await self._http_session.close()

        logger.info("Epic 免费游戏插件已停用")
