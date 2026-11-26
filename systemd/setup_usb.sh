#!/bin/sh
# 設定 USB 隨身碟開機自動掛載到 /mnt/usb（需要 sudo）：sudo ~/cupola360/systemd/setup_usb.sh
# 不會格式化，隨身碟原本的檔案不會被動到；錄影放在 /mnt/usb/cupola_rec
set -e
if [ "$(id -u)" -ne 0 ]; then echo "請用 sudo 執行：sudo $0"; exit 1; fi

UUID=980D-2B32   # 錄影用的 32GB 隨身碟（FAT32，沒有標籤；原本的檔案保留）
MNT=/mnt/usb
# flush：FAT32 盡快把資料寫進隨身碟，突然斷電時損失比較少
LINE="UUID=$UUID $MNT vfat defaults,nofail,noatime,flush,uid=1000,gid=1000,umask=022,x-systemd.device-timeout=90s 0 0"
# 90 秒：樹莓派 3 開機時 USB 隨身碟辨識比較慢，10 秒會等不到

mkdir -p "$MNT"
# 沒掛載時把 /mnt/usb 設成不可寫入，避免錄影誤寫進 SD 卡把系統塞滿
mountpoint -q "$MNT" || chattr +i "$MNT"

if ! grep -q "$UUID" /etc/fstab; then
  cp /etc/fstab /etc/fstab.bak-cupola
  echo "$LINE" >> /etc/fstab
  echo "已加入 /etc/fstab（備份在 /etc/fstab.bak-cupola）"
fi
systemctl daemon-reload
mountpoint -q "$MNT" || mount "$MNT"
sudo -u leo mkdir -p "$MNT/cupola_rec"
echo
df -h "$MNT"
echo "完成：隨身碟已掛載到 $MNT，之後開機會自動掛載。"
