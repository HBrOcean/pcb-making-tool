#!/data/data/com.termux/files/usr/bin/bash
# ============================================================
#  PCBMakingTool 一键发布（Termux / Linux / macOS）
#
#  ./push-termux.sh                       默认提交信息（时间戳）
#  ./push-termux.sh "feat: 加网络类"       自定义提交信息
#  ./push-termux.sh "feat: xx" --npm      同时发布到 npm
# ============================================================
set -u

cd "$(dirname "$0")" || exit 1
[ -f "core.py" ] || {
  echo "[ERROR] push-termux.sh must stay in the pcb-making-tool folder root."
  exit 1
}

REPO="${PCBMT_REPO:-https://github.com/HBrOcean/pcb-making-tool.git}"
BRANCH="main"
DO_NPM=0
SKIP_TEST=0
MSG=""

for a in "$@"; do
  case "$a" in
    --npm) DO_NPM=1 ;;
    --force) SKIP_TEST=1 ;;
    *) [ -z "$MSG" ] && MSG="$a" ;;
  esac
done
[ -z "$MSG" ] && MSG="update $(date '+%Y-%m-%d %H:%M:%S')"

echo "============================================"
echo "  PCBMakingTool -> GitHub / npm"
echo "  repo : $REPO"
echo "  msg  : $MSG"
echo "  npm  : $DO_NPM"
echo "============================================"

command -v git >/dev/null 2>&1 || { echo "[ERROR] git not found"; exit 1; }

if [ ! -d ".git" ]; then
  echo "[1/8] git init"
  git init >/dev/null || exit 1
  git branch -M "$BRANCH" >/dev/null 2>&1 || true
else
  echo "[1/8] repo already initialized"
fi

[ -n "$(git config user.name || true)" ] || git config user.name "Oceaniat"
[ -n "$(git config user.email || true)" ] || git config user.email "oceaniat@users.noreply.github.com"

echo "[2/8] configure remote"
if git remote get-url origin >/dev/null 2>&1; then
  git remote set-url origin "$REPO" || exit 1
else
  git remote add origin "$REPO" || exit 1
fi

echo "[3/8] selftest guard"
if [ "$SKIP_TEST" = "1" ]; then
  echo "      skipped (--force)"
elif command -v python3 >/dev/null 2>&1 || command -v python >/dev/null 2>&1; then
  PY=$(command -v python3 || command -v python)
  "$PY" tests/selftest.py >/dev/null 2>&1 || {
    echo "[ERROR] selftest failed. Fix tests before pushing. Run: $PY tests/selftest.py"
    exit 1
  }
  echo "      selftest OK"
else
  echo "      python not found, skip selftest"
fi

echo "[4/8] stage and commit"
git add -A || exit 1
git commit -m "$MSG" >/dev/null 2>&1 || echo "      nothing to commit, continue"

echo "[5/8] push to $BRANCH"
git push -u origin "$BRANCH" || exit 1

VER=""
if command -v node >/dev/null 2>&1 && [ -f package.json ]; then
  VER=$(node -p "require('./package.json').version" 2>/dev/null || true)
fi

if [ -n "$VER" ]; then
  echo "[6/8] tag v$VER"
  git tag -f "v$VER" >/dev/null 2>&1 || true
  git push -f origin "v$VER" || exit 1
else
  echo "[6/8] skip tag (node or package.json not found)"
fi

if [ "$DO_NPM" = "1" ]; then
  echo "[7/8] npm publish"
  command -v npm >/dev/null 2>&1 || { echo "[ERROR] npm not found"; exit 1; }
  npm publish --access public || exit 1
else
  echo "[7/8] skip npm publish (add --npm to enable)"
fi

echo "[8/8] done"
echo "  GitHub : https://github.com/HBrOcean/pcb-making-tool"
echo "  npm    : https://www.npmjs.com/package/pcb-making-tool"
