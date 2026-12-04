#!/usr/bin/env bash
# 装新版本**之前**把机器人上的状态拉到笔记本备份(Phase 6 P0;只准备,装不装用户定)。
#
# 对 Orin 只读(rsync 从机器人拉,机器人上不写)。Orin 盘 99%,备份**不**放机器人上。
# 拉:/var/lib/nexwar/agent 下的状态 JSON 和地图目录;/etc/nexwar 下的**非密钥**配置;当前槽名与
# release.json。**不拉**:私钥 / 证书 / 注册凭据(只记 sha256,回滚后核对没被动过)、录包。
# 结束写 SHA256SUMS,回滚后可以 `sha256sum -c` 核对数据是否原样。
#
#   tools/robot_backup_pull.sh                      # → runs/robot-backup/<时刻>/
set -euo pipefail
ORIN=${ORIN:-robot@192.168.168.100}
DEST=${DEST:-runs/robot-backup/$(date +%m%d-%H%M%S)}
[ -e "$DEST" ] && { echo "$DEST 已存在" >&2; exit 2; }
mkdir -p "$DEST"
SSH=(ssh -o BatchMode=yes -o ConnectTimeout=5)
RS=(rsync -a --info=stats1 -e "ssh -o BatchMode=yes -o ConnectTimeout=5")

echo "当前槽:" | tee "$DEST/slot.txt"
"${SSH[@]}" "$ORIN" 'readlink -f /opt/nexwar/current; cat /opt/nexwar/current/release.json 2>/dev/null' \
  | tee -a "$DEST/slot.txt"

# 代理数据:状态 JSON + 地图(几百 MB);不拉录包(*.db3 / *.mcap,另有登记)和发件箱
"${RS[@]}" --exclude '*.db3' --exclude '*.mcap' --exclude 'outbox/' --exclude 'bags/' \
  "$ORIN:/var/lib/nexwar/agent/" "$DEST/var-lib-nexwar-agent/"

# 配置:只拉明文配置;密钥类只记哈希
"${RS[@]}" --exclude '*.key' --exclude '*.pem' --exclude '*.p12' --exclude 'registration.json' \
  --exclude '*secret*' --exclude '*token*' "$ORIN:/etc/nexwar/" "$DEST/etc-nexwar/" 2>/dev/null \
  || echo "(/etc/nexwar 有读不了的文件,跳过;见上面 rsync 报错)"
"${SSH[@]}" "$ORIN" 'cd /etc/nexwar 2>/dev/null && find . -type f \( -name "*.key" -o -name "*.pem" \
  -o -name "*.p12" -o -name registration.json -o -name "*secret*" -o -name "*token*" \) \
  -exec sha256sum {} + 2>/dev/null' > "$DEST/etc-nexwar-secrets.sha256" || true

(cd "$DEST" && find . -type f ! -name SHA256SUMS -print0 | sort -z | xargs -0 sha256sum > SHA256SUMS)
du -sh "$DEST"
echo "备份在 $DEST;回滚后核对:比对机器人上同样文件的 sha256(密钥类见 etc-nexwar-secrets.sha256)"
