#!/bin/sh
# 套用「錄影有聲音、不會被重設」的設定（需要 sudo）：sudo ~/cupola360/systemd/apply_av_record.sh
# - 換上新的 MediaMTX 設定（~/mediamtx/cupola.yml.new → cupola.yml，舊的備份成 cupola.yml.bak-av）
# - 網頁服務改從 ~/cupola360/systemd/viewer.env 讀參數（之後改參數不用 sudo）
# - 重啟兩個服務
set -e
if [ "$(id -u)" -ne 0 ]; then echo "請用 sudo 執行：sudo $0"; exit 1; fi
H=/home/leo
if [ -f $H/mediamtx/cupola.yml.new ]; then
  cp $H/mediamtx/cupola.yml $H/mediamtx/cupola.yml.bak-av
  mv $H/mediamtx/cupola.yml.new $H/mediamtx/cupola.yml
  chown leo:leo $H/mediamtx/cupola.yml $H/mediamtx/cupola.yml.bak-av
fi
cp /etc/systemd/system/cupola-viewer.service /etc/systemd/system/cupola-viewer.service.bak-av
install -m 644 $H/cupola360/systemd/cupola-viewer.service /etc/systemd/system/cupola-viewer.service
systemctl daemon-reload
# 這次開機已經錄過的話，重新計時再錄一輪 10 分鐘（測試用）
rm -f /tmp/cupola_rec_session.json /dev/shm/cupola_rec_session.json
systemctl restart cupola-mediamtx cupola-viewer
sleep 3
systemctl --no-pager --lines=0 status cupola-mediamtx cupola-viewer | grep -E "Active|●"
sync
echo "完成：錄影改錄 camr（有聲音），網頁參數在 ~/cupola360/systemd/viewer.env。"
