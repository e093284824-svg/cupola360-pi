#!/bin/sh
# 讓 leo 可以控制樹莓派的綠燈（led0），給錄影指示燈用（需要 sudo）：
#   sudo ~/cupola360/systemd/setup_led.sh
# 只開放 led0 的 trigger 和 brightness 兩個檔案，其他不變；開機後也會自動套用。
set -e
if [ "$(id -u)" -ne 0 ]; then echo "請用 sudo 執行：sudo $0"; exit 1; fi

cat > /etc/udev/rules.d/99-cupola-led.rules <<'EOF'
# Cupola360 錄影指示燈：讓 leo 群組可以寫入綠燈（led0）的 trigger 和 brightness
SUBSYSTEM=="leds", KERNEL=="led0", ACTION=="add|change", RUN+="/bin/chgrp leo /sys%p/trigger /sys%p/brightness", RUN+="/bin/chmod g+w /sys%p/trigger /sys%p/brightness"
EOF
udevadm control --reload
udevadm trigger --subsystem-match=leds --action=change
sleep 1
ls -l /sys/class/leds/led0/trigger /sys/class/leds/led0/brightness
echo "完成：綠燈權限已設定。"
