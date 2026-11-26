#!/bin/sh
# Orin 不會拔電，隨身碟不需要 flush（flush 會讓 FAT32 每次寫入都馬上寫進隨身碟，拖慢速度）。
# 這個腳本把 /etc/fstab 裡錄影隨身碟的 flush 拿掉並重新掛載（需要 sudo）：
#   sudo ~/cupola360/orin/usb_noflush.sh
# 重新掛載時會暫停服務約 5～10 秒（錄影會少這幾秒）；隨身碟裡的檔案不會被動到。
set -e
if [ "$(id -u)" -ne 0 ]; then echo "請用 sudo 執行：sudo $0"; exit 1; fi
UUID=980D-2B32
MNT=/mnt/usb
if ! grep -q "$UUID" /etc/fstab; then echo "/etc/fstab 裡找不到 $UUID，請先跑 setup_usb.sh"; exit 1; fi
if grep "$UUID" /etc/fstab | grep -q ",flush"; then
  cp /etc/fstab /etc/fstab.bak-cupola-noflush
  sed -i "/$UUID/s/,flush//" /etc/fstab
  echo "已從 /etc/fstab 拿掉 flush（備份在 /etc/fstab.bak-cupola-noflush）"
else
  echo "/etc/fstab 裡已經沒有 flush"
fi
grep "$UUID" /etc/fstab
systemctl daemon-reload
systemctl stop cupola-viewer cupola-mediamtx
sync
umount "$MNT"
mount "$MNT"
systemctl start cupola-mediamtx cupola-viewer
echo
mount | grep " $MNT "
echo "完成：隨身碟已不用 flush 重新掛載，服務已重新啟動。"
