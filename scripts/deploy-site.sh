#!/usr/bin/env bash
# 部署 doclens 官网到 https://www.doclens.com.cn/doclens/
#
#   ./scripts/deploy-site.sh            # 上传 site/ 并校验
#   ./scripts/deploy-site.sh --dry-run  # 只打包看大小，不上传
#
# 前提：本机 ssh 密钥已加到服务器 ~/.ssh/authorized_keys（~/.ssh/config 里可加 Host 别名）。
# nginx 的 location /doclens/ 已指向服务器的 SITE_DIR，脚本不动 nginx、不需要 sudo。
set -euo pipefail
# Git Bash rewrites /home/... arguments into Windows paths: keep them as written
export MSYS_NO_PATHCONV=1

HOST="${DEPLOY_HOST:-www.doclens.com.cn}"
SITE_DIR="${DEPLOY_SITE_DIR:-/home/lianghao/doclens_release/site}"
URL="${DEPLOY_URL:-https://www.doclens.com.cn/doclens/}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"

cd "$ROOT/site"
EXCLUDE=(--exclude='.taste-skill' --exclude='shots' --exclude='tiles' --exclude='*.log' --exclude='.verify.log' --exclude='site-map.*' --exclude='.site-map.log')

# 站点地图对照：声明（BRIEF.md「站点地图」）与 site/ 实际链接双向一致，否则不上线
echo "站点地图对照 ..."
python "$(cygpath -w "$ROOT/scripts/site-map.py")" "$(cygpath -w "$ROOT/site")" --brief "$(cygpath -w "$ROOT/BRIEF.md")" --dot > "$ROOT/site/.site-map.log" || {
  echo "site-map: 有差异，不上线（见 site/.site-map.log）"; tail -n 30 "$ROOT/site/.site-map.log"; exit 1; }
echo "  一致"

echo "打包 site/ ..."
TAR="/tmp/deploy-site-$$.tgz"; rm -f "$TAR"
tar czf "$TAR" "${EXCLUDE[@]}" .
SIZE=$(wc -c < "$TAR" | awk '{printf "%.1fM", $1/1048576}')
echo "  包大小 $SIZE（不含 .taste-skill / shots / tiles / 日志）"

if [[ "${1:-}" == "--dry-run" ]]; then rm -f "$TAR"; exit 0; fi

echo "上传到 $HOST:$SITE_DIR ..."
ssh -o BatchMode=yes "$HOST" "mkdir -p '$SITE_DIR'"
# 先传到临时目录再原子替换，避免传一半时线上半新半旧
ssh -o BatchMode=yes "$HOST" "rm -rf '$SITE_DIR.new' && mkdir -p '$SITE_DIR.new'"
tar czf - "${EXCLUDE[@]}" . | ssh -o BatchMode=yes "$HOST" "tar xzf - -C '$SITE_DIR.new'"
ssh -o BatchMode=yes "$HOST" bash -s -- "$SITE_DIR" <<'REMOTE'
set -e
D="$1"
if [ -d "$D" ]; then mv "$D" "$D.bak.$(date +%Y%m%d%H%M%S)"; fi
mv "$D.new" "$D"
ls -dt "$D".bak.* 2>/dev/null | tail -n +4 | xargs -r rm -rf
du -sh "$D"
REMOTE
rm -f "$TAR"

echo "校验 $URL ..."
for p in "" "features/" "install/" "assets/system.css"; do
  code=$(curl -s -o /dev/null -w '%{http_code}' "${URL}${p}")
  echo "  /${p}  ${code}"
  [[ "$code" == "200" ]] || { echo "校验失败"; exit 1; }
done
echo "完成：$URL"
