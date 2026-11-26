#!/bin/sh
# 開機時樹莓派 3 辨識 USB 隨身碟比較慢，10 秒等不到就放棄掛載。
# 這個腳本把等待時間改成 90 秒，並立刻掛載（需要 sudo）：
#   sudo ~/cupola360/systemd/fix_usb_timeout.sh
set -e
if [ "$(id -u)" -ne 0 ]; then echo "請用 sudo 執行：sudo $0"; exit 1; fi
cp /etc/fstab /etc/fstab.bak-cupola2
sed -i '/980D-2B32/s/x-systemd.device-timeout=[0-9]*s/x-systemd.device-timeout=90s/' /etc/fstab
grep 980D-2B32 /etc/fstab
systemctl daemon-reload
mountpoint -q /mnt/usb || mount /mnt/usb
df -h /mnt/usb | tail -1
echo "完成：開機會等隨身碟最多 90 秒，現在也已經掛載。"
