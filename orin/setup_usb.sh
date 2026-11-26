#!/bin/sh
# Orin：設定錄影隨身碟開機自動掛載到 /mnt/usb（需要 sudo）：sudo ~/cupola360/orin/setup_usb.sh
# 不會格式化，隨身碟原本的檔案（含樹莓派錄的 cupola_rec/）都不會被動到；
# Orin 的錄影放在另一個資料夾 /mnt/usb/cupola_rec_orin（只保留 1 小時的刪除只作用在這裡）
set -e
if [ "$(id -u)" -ne 0 ]; then echo "請用 sudo 執行：sudo $0"; exit 1; fi

UUID=980D-2B32   # 錄影用的 32GB 隨身碟（FAT32，原本樹莓派用的那支）
MNT=/mnt/usb
# nofail：沒插也能開機（Orin 不拔電，不用 flush；flush 會拖慢寫入）
LINE="UUID=$UUID $MNT vfat defaults,nofail,noatime,uid=1000,gid=1000,umask=022,x-systemd.device-timeout=30s 0 0"

mkdir -p "$MNT"
# 沒掛載時把 /mnt/usb 設成不可寫入，避免錄影誤寫進 NVMe 系統碟
mountpoint -q "$MNT" || chattr +i "$MNT"

if ! grep -q "$UUID" /etc/fstab; then
  cp /etc/fstab /etc/fstab.bak-cupola
  echo "$LINE" >> /etc/fstab
  echo "已加入 /etc/fstab（備份在 /etc/fstab.bak-cupola）"
fi
systemctl daemon-reload
mountpoint -q "$MNT" || mount "$MNT"
sudo -u nvidia mkdir -p "$MNT/cupola_rec_orin"
echo
df -h "$MNT"
echo "完成：隨身碟已掛載到 $MNT，之後開機會自動掛載。"
