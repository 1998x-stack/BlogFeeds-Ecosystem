#!/usr/bin/env bash
# setup.sh — BlogFeeds-Ecosystem 一键初始化
# Usage: bash setup.sh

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
echo -ne "${YELLOW}[1/5]${NC} Checking Python version... "
PY_VERSION=$(python3 --version 2>&1 | cut -d' ' -f2)
PY_MAJOR=$(echo "$PY_VERSION" | cut -d'.' -f1)
PY_MINOR=$(echo "$PY_VERSION" | cut -d'.' -f2)
if [ "$PY_MAJOR" -ge 3 ] && [ "$PY_MINOR" -ge 9 ]; then
    echo -e "${GREEN}✔${NC} Python $PY_VERSION"
else
    echo -e "${YELLOW}⚠${NC} Python $PY_VERSION (≥ 3.9 recommended)"
fi

# ── Install dependencies ──
echo -ne "${YELLOW}[2/5]${NC} Installing Python dependencies... "
if [ -f requirements.txt ]; then
    pip3 install -r requirements.txt -q 2>&1 | tail -1
    echo -e "${GREEN}✔${NC} done"
else
    echo -e "${YELLOW}⚠${NC} requirements.txt not found, skipping"
fi

# ── Check curl ──
echo -ne "${YELLOW}[3/5]${NC} Checking curl... "
if command -v curl &>/dev/null; then
    echo -e "${GREEN}✔${NC} curl $(curl --version | head -1 | awk '{print $2}')"
else
    echo -e "${YELLOW}✘${NC} curl not found (needed for proxy_curl fetcher)"
fi

# ── Check ClashX API ──
echo -ne "${YELLOW}[4/5]${NC} Checking ClashX API... "
API_PORT=$(defaults read com.west2online.ClashX apiPort 2>/dev/null || echo "")
if [ -n "$API_PORT" ]; then
    echo -e "${GREEN}✔${NC} ClashX API on port $API_PORT"
    # Verify API responds
    if curl -s --max-time 2 "http://127.0.0.1:$API_PORT/proxies" >/dev/null 2>&1; then
        echo -e "         ${GREEN}✔${NC} API reachable"
    else
        echo -e "         ${YELLOW}⚠${NC} API port found but not responding"
    fi
else
    echo -e "${YELLOW}⚠${NC} ClashX not detected (node_rotate fetcher unavailable)"
fi

# ── List sources ──
echo -ne "${YELLOW}[5/5]${NC} Scanning blog sources... "
SOURCE_COUNT=$(python3 -c "
import src.fetchers
from src.registry import all_sources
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
echo -e "${BOLD}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${NC}"
