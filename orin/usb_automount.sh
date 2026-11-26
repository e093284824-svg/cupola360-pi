#!/bin/sh
# Orin：錄影隨身碟（UUID 980D-2B32）插上就自動掛載到 /mnt/usb（需要 sudo）：
#   sudo ~/cupola360/orin/usb_automount.sh
#
# 做法：udev 偵測到這支隨身碟插上時，請 systemd 啟動 /etc/fstab 那行產生的 mnt-usb.mount。
# 拔掉時 systemd 會自動卸載（fstab 的掛載跟裝置綁在一起），錄影程式偵測到沒掛載就暫停錄影。
# 只認這支隨身碟的 UUID，插別支隨身碟不會被掛到 /mnt/usb。不會格式化、不會動隨身碟裡的檔案。
set -e
if [ "$(id -u)" -ne 0 ]; then echo "請用 sudo 執行：sudo $0"; exit 1; fi
UUID=980D-2B32
MNT=/mnt/usb
RULE=/etc/udev/rules.d/99-cupola-usb.rules

if ! grep -q "$UUID" /etc/fstab; then
  echo "/etc/fstab 裡找不到 $UUID，請先跑 sudo ~/cupola360/orin/setup_usb.sh"; exit 1
fi
UNIT=$(systemd-escape --path --suffix=mount "$MNT")   # mnt-usb.mount

cat > "$RULE" <<EOF
# Cupola360 錄影隨身碟：插上就自動掛載到 $MNT（$UNIT，來自 /etc/fstab）
ACTION=="add", SUBSYSTEM=="block", ENV{ID_FS_UUID}=="$UUID", TAG+="systemd", ENV{SYSTEMD_WANTS}+="$UNIT"
EOF
echo "已寫入 $RULE"
systemctl daemon-reload
udevadm control --reload-rules

# 現在插著但沒掛載的話：先唯讀檢查檔案系統（上次是直接拔掉的），再掛上
DEV=$(blkid -U "$UUID" 2>/dev/null || true)
if [ -n "$DEV" ] && ! mountpoint -q "$MNT"; then
  echo
  echo "== 檢查 $DEV（唯讀，不會修改）"
  fsck.vfat -n "$DEV" || echo "（檢查有警告，見上方；通常是上次直接拔掉留下的標記，不影響讀寫）"
  udevadm trigger --action=add "$DEV"
  sleep 2
  mountpoint -q "$MNT" || systemctl start "$UNIT"
fi
echo
if mountpoint -q "$MNT"; then
  df -h "$MNT" | tail -1
  echo "完成：隨身碟已掛載。之後拔掉再插上會自動掛載。"
else
  echo "完成：已設定自動掛載（隨身碟目前沒插，插上就會自動掛載）。"
fi
