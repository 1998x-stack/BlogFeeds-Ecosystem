#!/usr/bin/env bash
# setup.sh — BlogFeeds-Ecosystem 一键初始化
# Usage: bash setup.sh
#
# 依赖检查只覆盖本系统真正需要的东西：Python、uv（可选）、curl（可选）。

set -e
cd "$(dirname "$0")"
BOLD='\033[1m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m' # No Color

echo -e "${BOLD}╔═══════════════════════════════════════╗${NC}"
echo -e "${BOLD}║   BlogFeeds-Ecosystem  Setup          ║${NC}"
echo -e "${BOLD}╚═══════════════════════════════════════╝${NC}"
echo ""

# ── Python version ──
echo -ne "${YELLOW}[1/4]${NC} Checking Python version... "
PY_VERSION=$(python3 --version 2>&1 | cut -d' ' -f2)
PY_MAJOR=$(echo "$PY_VERSION" | cut -d'.' -f1)
PY_MINOR=$(echo "$PY_VERSION" | cut -d'.' -f2)
if [ "$PY_MAJOR" -ge 3 ] && [ "$PY_MINOR" -ge 9 ]; then
    echo -e "${GREEN}✔${NC} Python $PY_VERSION"
else
    echo -e "${YELLOW}⚠${NC} Python $PY_VERSION (需要 ≥ 3.9)"
fi

# ── Install dependencies ──
echo -ne "${YELLOW}[2/4]${NC} Installing Python dependencies... "
if [ -f uv.lock ] && command -v uv &>/dev/null; then
    uv sync --quiet 2>&1 | tail -1
    echo -e "${GREEN}✔${NC} done (uv sync, 已锁定版本)"
elif [ -f requirements.txt ]; then
    pip3 install -r requirements.txt -q 2>&1 | tail -1
    echo -e "${GREEN}✔${NC} done (requirements.txt, 未锁定)"
else
    echo -e "${YELLOW}⚠${NC} 未找到 uv.lock / requirements.txt，跳过"
fi

# ── Check curl (可选：仅 proxy_curl fetcher 需要) ──
echo -ne "${YELLOW}[3/4]${NC} Checking curl (optional)... "
if command -v curl &>/dev/null; then
    echo -e "${GREEN}✔${NC} curl $(curl --version | head -1 | awk '{print $2}')"
else
    echo -e "${YELLOW}⚠${NC} curl 未安装（仅 proxy_curl fetcher 需要，aiohttp 直连不受影响）"
fi

# ── List sources ──
echo -ne "${YELLOW}[4/4]${NC} Scanning blog sources... "
SOURCE_COUNT=$(PYTHONPATH="$(pwd)/src" python3 -c "
import blogfeeds.fetchers  # noqa: F401
from blogfeeds.registry import all_sources
print(len(all_sources()))
" 2>/dev/null || echo "0")
echo -e "${GREEN}✔${NC} $SOURCE_COUNT sources found"
echo ""

# ── Summary ──
echo -e "${BOLD}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${NC}"
echo -e "${BOLD}  Setup complete!${NC}"
echo ""
echo "  Run crawl:    ${GREEN}python3 feed.py${NC}"
echo "  Quick check:  ${GREEN}python3 feed.py --list-fetchers${NC}"
echo "  Sources:      ${GREEN}python3 feed.py --list-sources${NC}"
echo ""
echo "  说明：默认网络模式是 DIRECT，不需要任何代理软件。"
echo "        如需 HTTP 代理，设置 BLOG_FEEDS_HTTP_PROXY=http://host:port（见 .env.example）。"
echo ""
echo -e "${BOLD}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${NC}"
