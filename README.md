# Cupola360 360° 攝影機接收與錄影（樹莓派／Jetson Orin NX）

把 Cupola360 PoE 360° 攝影機（3840x1920）接到樹莓派 3 或 Jetson Orin NX，做到：

- **網頁即時看**：4K 主串流／1080P 子串流（WebRTC，樹莓派不解碼）、相容模式（MJPEG），平面全景或 360° 拖曳檢視
- **通電自動錄影**（樹莓派）：每次通電錄 4K＋聲音 10 分鐘存到 USB 隨身碟，可隨時斷電，最多只損失最後幾秒
- **連續循環錄影**（Orin）：網頁開關、密碼保護、只保留最近 1 小時
- 看門狗自動處理串流卡住、綠燈顯示錄影狀態、空間不足自動刪最舊錄影、手機熱點設定

![架構圖](architecture.png)

## 檔案說明

| 檔案 | 用途 |
|---|---|
| `web_viewer.py` | 主程式：網頁伺服器（埠 8000）、錄影控制、看門狗、轉送、清理、綠燈 |
| `web/index.html` | 網頁介面（畫質選單、360° 檢視、截圖、錄影開關） |
| `rtp_relay.py` | 影像／聲音轉送（不解碼）；`AudioRetimer` 修正攝影機聲音時間戳記 |
| `rec_session.py` | 每次通電錄 N 分鐘（樹莓派） |
| `rec_control.py`、`rec_auth.py` | 網頁錄影開關與密碼（Orin） |
| `rec_janitor.py` | 依保留時間／剩餘空間／總量刪最舊錄影 |
| `mtx_watchdog.py` | 用 MediaMTX API 偵測卡住並重連或重啟 |
| `led_status.py` | 樹莓派綠燈（led0）狀態 |
| `cupola_receiver.py` | 最早的 OpenCV 接收程式（顯示、截圖、錄影），也是相容模式的解碼器 |
| `mediamtx/` | 樹莓派的 MediaMTX 設定與啟動腳本 |
| `systemd/` | 樹莓派的服務、sudoers、隨身碟／綠燈／熱點／優化設定腳本 |
| `orin/` | Orin NX 的設定、服務與腳本 |
| `tests/` | 自動測試（只用標準函式庫） |

## 需要的東西

- Cupola360 攝影機（PoE，需要 **802.3at／PoE+** 供電器；802.3af 會讓攝影機反覆重開）
- 樹莓派 3（Ubuntu 22.04）或 Jetson Orin NX（JetPack 6），Python 3.10
- [MediaMTX](https://github.com/bluenviron/mediamtx) v1.21.4（放在 `~/mediamtx/`）
- USB 隨身碟（FAT32 即可）；樹莓派建議另加 RTC 模組（例如 DS3231），沒網路時錄影檔名時間才會準

## 快速安裝（樹莓派）

```bash
# 1. 程式放到 ~/cupola360，MediaMTX 放到 ~/mediamtx，並複製設定
cp ~/cupola360/mediamtx/cupola.yml ~/cupola360/mediamtx/start_mediamtx.sh ~/mediamtx/
# 2. eth0 設成攝影機網段固定 IP 192.168.2.50/24（無閘道），例如寫在 /etc/netplan/60-cupola-eth0.yaml 後 sudo netplan apply
# 3. 安裝服務、隨身碟、綠燈（需要 sudo）
sudo ~/cupola360/systemd/install_services.sh
sudo install -m 440 ~/cupola360/systemd/cupola.sudoers /etc/sudoers.d/cupola  # 免密碼重啟服務（選用）
sudo ~/cupola360/systemd/setup_usb.sh        # 先把腳本裡的隨身碟 UUID 改成自己的
sudo ~/cupola360/systemd/setup_led.sh
sudo ~/cupola360/systemd/apply_av_record.sh  # 錄影改錄有聲音的轉送路徑
# 4. 選用
sudo ~/cupola360/systemd/setup_hotspot.sh    # 手機熱點
sudo ~/cupola360/systemd/optimize_pi.sh      # 系統優化
```

網頁：同網路打開 `http://<樹莓派IP>:8000`（有 mDNS 時可用 `http://<主機名稱>.local:8000`）。
程式路徑預設是 `/home/leo/cupola360`，帳號不同時請改 `systemd/*.service` 和 `systemd/cupola.sudoers`。

隱私：照片、影片、錄影檔不放進這個倉庫（見 `.gitignore`）。攝影機出廠的網頁密碼請記得更改。

以下是開發時的詳細紀錄與實測結果。

---

## 收影像程式 cupola_receiver.py

`cupola_receiver.py` 會用 RTSP 接收 Cupola360 攝影機的影像，斷線會自動重連，也可以顯示畫面、定時截圖或錄影。

## 1. 在樹莓派安裝

```bash
sudo apt update
sudo apt install -y python3-opencv ffmpeg
```

把 `cupola_receiver.py` 複製到樹莓派（例如用 `scp` 或隨身碟）。

## 2. 先確認網址可以用

```bash
ffplay rtsp://<攝影機IP>:554/streaming
```

- 攝影機 IP 可用 Cupola360 下載頁 Tools 裡的「Camera Scanner」或「ONVIF Device Manager」找。
- 有設帳號密碼時：`rtsp://帳號:密碼@<攝影機IP>:554/streaming`
- 經過 Patrol Server 轉送：`rtsp://<伺服器IP>:8554/<path>`，子串流在後面加 `-0`。`path` 可在 `http://<伺服器IP>:3000/1/cupola360/streams/list` 查到。

### 目前這台攝影機（2026-11-25 實測）

- 攝影機接在樹莓派的網路孔（eth0），固定 IP `192.168.2.100`，RTSP 不需帳密
- 樹莓派 eth0 固定為 `192.168.2.50`（`/etc/netplan/60-cupola-eth0.yaml`）
- 子串流 `rtsp://192.168.2.100/substream`：640x320、10fps，樹莓派 3 可滿速接收（建議用這個）
- 主串流 `rtsp://192.168.2.100/streaming`：3840x1920、30fps，樹莓派 3 約 1 fps

```bash
python3 ~/cupola360/cupola_receiver.py --url rtsp://192.168.2.100/substream --snapshot-every 10
```

## 3. 執行

```bash
# 開視窗看畫面（需要桌面環境）；按 q 離開、s 截圖
python3 cupola_receiver.py --url rtsp://192.168.1.100:554/streaming --show

# 沒有螢幕時：每 10 秒截一張圖到 snapshots/
python3 cupola_receiver.py --url rtsp://192.168.1.100:554/streaming --snapshot-every 10

# 錄影成 MP4（每秒 10 張），Ctrl+C 停止並存檔
python3 cupola_receiver.py --url rtsp://192.168.1.100:554/streaming --record out.mp4 --record-fps 10
```

網址也可以放在環境變數，避免密碼留在指令紀錄：

```bash
export CUPOLA_RTSP_URL='rtsp://帳號:密碼@192.168.1.100:554/streaming'
python3 cupola_receiver.py --show
```

## 用網頁看畫面

兩個程式已設成 systemd 服務，**開機自動啟動、當掉 3 秒後自動重開**（安裝：`sudo ~/cupola360/systemd/install_services.sh`）：

```bash
systemctl status cupola-mediamtx cupola-viewer        # 看狀態
sudo systemctl restart cupola-mediamtx cupola-viewer  # 重新啟動（改設定後）
journalctl -u cupola-viewer -f                        # 看網頁的紀錄
sudo systemctl disable --now cupola-mediamtx cupola-viewer  # 取消開機啟動
```

改用服務後，不要再用 `start_mediamtx.sh` / `start_viewer.sh`，會和服務搶同一個埠。

在同一個網路的電腦或手機打開 `http://<樹莓派IP>:8000`。

右上角「畫質」選單，**預設 1080P**（會記住每台瀏覽器上次的選擇）：

| 選項 | 方式 | 實測 |
|---|---|---|
| 4K 主串流 | MediaMTX 用 WebRTC 原封不動轉送，電腦解碼 | 3840x1920、約 24～29 fps，緩衝約 0.3～0.4 秒 |
| 1080P 子串流 | 同上，轉送子串流 | 1920x960、約 15 fps、約 3 Mbps，緩衝約 0.08 秒（延遲最低） |
| 相容模式 | 樹莓派 Python 解碼子串流後縮成 960x480 MJPEG | 給不支援 WebRTC 的瀏覽器用；只有選這個時樹莓派才解碼 |

攝影機子串流設定（2026-11-25 改）：1920x960、15 fps、3000 kbps、GOP 30（原本 640x320、10 fps、2000 kbps、GOP 1）。主串流：3840x1920、30 fps、**5000 kbps**（原 8000）、GOP 60。

主串流調整實測（4K，各量 2×15 秒）：

| 設定 | 緩衝 | 卡頓（每 15 秒） | 結果 |
|---|---|---|---|
| 8000 kbps、GOP 60（原本） | 約 120～130 ms | 6～7 次、約 1.5 秒 | |
| **5000 kbps、GOP 60** | 約 100～120 ms | 2～7 次、約 0.5～1.9 秒 | 採用 |
| 5000 kbps、GOP 30 | 約 145 ms | 5～6 次、約 1.4～2.1 秒 | 較差，已改回 |

攝影機存檔 Video 設定時會重啟編碼器，MediaMTX 的連線會卡住（不斷線但收不到資料）。
`web_viewer.py` 內建**看門狗**（[mtx_watchdog.py](mtx_watchdog.py)）會自動處理：每 2 秒問 MediaMTX 本機 API（127.0.0.1:9997），
某條串流有人在看、但 8 秒內速率都低於 300 kbps，就自動重啟 MediaMTX（30 秒內最多一次）。
看速率而不是「有沒有資料」，是因為主串流卡住時音訊還會繼續送約 130 kbps。
實測（2026-11-25）：攝影機存檔改設定兩次，都在存檔後約 13 秒內自動恢復畫面。紀錄會出現在 `journalctl -u cupola-viewer`，關鍵字「看門狗」。
要關掉看門狗：在 `cupola-viewer.service` 的 ExecStart 加上 `--no-watchdog`。

樹莓派 MediaMTX 轉 4K 約用 0.7 顆核心，Wi-Fi 約 8 Mbps。
- **平面全景**：整張 360° 畫面
- **360° 檢視**：拖曳轉動視角、滾輪縮放、雙擊重設
- **截圖**：下載目前畫面
- 狀態列會顯示是否連線、解析度、fps 和觀看人數
- 紀錄檔：`~/cupola360/web_viewer.log`；停止：`pkill -f "python3 web_viewer.py"`
- 選項：`--port`（預設 8000）、`--quality`（JPEG 品質，預設 80）、`--max-fps`

實測（子串流 640x320）：網頁穩定 10 fps，一個人觀看時約佔樹莓派一顆核心的 40%。

### MediaMTX（4K 轉送）

- 安裝在 `~/mediamtx/`（v1.21.4，官方 GitHub，已驗證 SHA256），設定檔 `cupola.yml`，紀錄 `mediamtx.log`
- 有人看時才向攝影機拉流，沒人看 15 秒後自動停止
- 其他程式（VLC、NVR）也可以直接拉轉送的串流：`rtsp://<樹莓派IP>:8554/cam`（4K）、`/sub`（子串流）
- 瀏覽器分頁切到背景時，影片會暫停繪製，切回來就恢復
- 主串流的音訊是 AAC，WebRTC 不支援，所以網頁沒有聲音

## 通電自動錄影（4K，每次 10 分鐘）

- 隨身碟（序號 980D-2B32，FAT32，原本的檔案保留）開機自動掛載到 `/mnt/usb`（`sudo ~/cupola360/systemd/setup_usb.sh` 設定）
- 通電後攝影機一連上就錄主串流 4K + 聲音，存到 `/mnt/usb/cupola_rec/camr/`（2026-12-01 以前在 `cam/`），**每 1 分鐘一個 .mp4 檔（約 40MB）**，檔名是開始時間（含微秒，例如 `2026-12-01_14-32-04-084915.mp4`）
- **錄影錄轉送路徑 camr（有聲音）**：`web_viewer.py --rec-relay cam:camr --rec-audio`（參數在 `systemd/viewer.env`，改完 `sudo -n systemctl restart cupola-viewer`）。
  轉送（`rtp_relay.AvRelay`）影像原封不動，聲音依實際時間重標時間戳記、跑太快就丟掉多的 21ms 片段（`AudioRetimer`）。
  原因：攝影機聲音時間戳記剛開始串流時快約 4%，直接錄 cam 時 MediaMTX 會「detected drift … resetting」，每次少錄幾秒（2026-12-01 11:42 那輪中斷 3 次、共約 40 秒）。
  實測（2026-12-01 13:25，同時用平板看 4K 和 1080P）：10 個檔案完全接續、0 次重設、每段 20.0 fps、聲音和影像長度一致（a/v 1.000），停頓 >100ms 每分鐘 0～1 次
  - 套用（一次，需要 sudo）：`sudo ~/cupola360/systemd/apply_av_record.sh`
  - 平板建議看 1080P：看 4K 會塞滿樹莓派 3 的 Wi-Fi（網頁會丟畫面、SSH 變很慢），但不影響錄影

**系統優化**（2026-12-01，`sudo ~/cupola360/systemd/optimize_pi.sh`）：系統紀錄上限 50MB、關閉 apt 自動更新（斷電時更新到一半會弄壞系統；要更新請手動 `sudo apt update && sudo apt upgrade` 且別斷電）、移除 snap/lxd（沒有容器）、關閉藍牙。
結果：開機 1 分 28 秒 → **51 秒**；SD 卡剩餘 497MB → **1.2GB**；樹莓派上其他服務（Tailscale、avahi 等）都正常。
- 從開始錄起算 **10 分鐘自動停止**（[rec_session.py](rec_session.py)，用 MediaMTX API 關錄影）；服務中途重啟不會重新計時，**重新通電才再錄一輪**。改時間：`cupola-viewer.service` 加 `--rec-minutes N`（0＝一直錄）
- 隨身碟剩不到 4GB 時自動刪最舊的錄影（[rec_janitor.py](rec_janitor.py)），只刪 `cupola_rec` 裡的 .ts/.mp4
- 隨身碟沒插時 `/mnt/usb` 不可寫入，不會誤寫進 SD 卡
- **錄影格式 MP4（2026-12-01 起）**：分段式 MP4（`recordFormat: fmp4`、`recordPartDuration: 1s`），iPhone／平板可直接播。開頭先寫目錄，之後每 1 秒寫一小段，斷電只少最後一小段（不行的話可改回 `recordFormat: mpegts`，iPhone 要用 VLC 播 .ts）
  - 拔電實測（2026-12-01 17:13:46）：被切斷的檔案結構完整（391 段、結尾剛好在段落邊界），錄到 41.1 秒、821 張（20 fps），損失不到 1 秒；前面的檔案都完整，隨身碟原本 37 個檔案檢查碼完全相同。iPhone（檔案 App）實測可直接播放、有聲音（2026-12-01）
  - **聲音少約 5%、不同步（已修正，2026-12-01）**：那次通電每個 1 分鐘檔開頭約 2 秒沒聲音、結尾聲音提早約 3 秒結束。
    原因：攝影機每次開始送主串流，會先一口氣送出上一個關鍵畫面之後存的畫面（GOP 60＝最多 3 秒），影像時間軸因此一直比實際時間超前 0～3 秒（每次不同，實測 0.2～2.9 秒）；
    聲音照實際時間來。MediaMTX 以每軌第一個封包收到的時間對齊兩軌，聲音就落後那麼多，換檔時落在切點前的聲音被丟掉。
    修正：轉送（`rtp_relay.AudioDelay`）量出影像超前多少，聲音就延後同樣時間再送。實錄 3 輪（超前 0.7～1.0 秒）：接續的檔案聲音和影像頭尾對齊（差 < 0.3 秒）、聲音 0 丟棄 0 跳。
    每次通電第一個檔開頭約 3 秒沒聲音（等開頭那批舊畫面送完才開始送聲音）。轉送狀態可在 `http://<樹莓派IP>:8000/status` 的 `rec_relay` 看（`video_lead_s` 就是超前秒數）
  - 通電實測（2026-12-01 18:19，新版）：影像超前 0.44 秒；之後每個 1 分鐘檔 a/v 0.999～1.001、頭尾對齊（差 < 0.2 秒）、聲音 0 丟棄 0 跳
  - 已知：開機時鐘不準、通電後網路校時把時間往後調時，MediaMTX 會「detected drift … resetting」重開錄影，漏錄約 7 秒（每次通電最多一次，沒網路就不會發生）。加 RTC 模組（DS3231）可解決
  - 錄影計時狀態改存 `/tmp`：原本在 `/dev/shm`，systemd 的 RemoveIPC 會在 leo 的 SSH 全部登出時把它清掉，之後服務一重啟就會重新計時 10 分鐘
- **檔名加微秒（`%f`）**：樹莓派沒有電池時鐘，斷電後開機到網路校時前（實測 1～7 分鐘）時間會從上次存的時間繼續，只用到秒的話新檔可能和舊檔同名而蓋掉
- 突然斷電：最多影響最後那 1 分鐘的檔案，前面都完整（以下是改 MP4 前用 MPEG-TS 的實測）
  - 實測（2026-11-25 21:18 拔電）：拔電前的檔案都完整（各約 58 秒、可正常解碼）；被切斷的檔案錄了 36.8 秒、可以播，只損失最後約 2～3 秒；隨身碟原本 37 個檔案檢查碼完全相同；再通電後約 20 秒自動開始新一輪 10 分鐘
  - 斷電後 Linux 會提示 FAT「沒有正常卸載」，資料沒事；建議偶爾插到 Windows 用「掃描並修復」檢查一次
  - 開機時隨身碟辨識較慢，fstab 等待時間要 90 秒（`fix_usb_timeout.sh`）；錄影計時在隨身碟掛載後才開始
  - 改完設定後請等 1 分鐘再斷電：SD 卡上剛寫入約 30 秒內的檔案，斷電可能會變成空的
- MediaMTX `writeQueueSize: 8192`：FAT32 建新檔時會卡幾秒，佇列太小會丟畫面（預設 512 時 10 分鐘中斷約 6 次、少約 30 秒；加大後實測 0 次）

**綠燈（ACT）**：慢閃＝錄影中、恆亮＝這次已錄滿、快閃＝該錄卻沒在錄（等攝影機、隨身碟沒插、串流卡住）。權限：`sudo ~/cupola360/systemd/setup_led.sh`（[led_status.py](led_status.py)）。

## 參數

| 參數 | 說明 |
|---|---|
| `--url` | RTSP 網址（或用環境變數 `CUPOLA_RTSP_URL`） |
| `--udp` | 改用 UDP（預設 TCP，比較不會花屏） |
| `--show` | 開視窗顯示 |
| `--display-width` | 顯示寬度，預設 1280（不影響存檔） |
| `--snapshot-every` | 每幾秒自動截圖，0 為關閉 |
| `--snapshot-dir` | 截圖資料夾，預設 `snapshots` |
| `--record` | 錄影檔名 |
| `--record-fps` | 錄影幀率，預設 15 |
| `--reconnect-delay` | 斷線後幾秒重連，預設 3 |

## 加入自己的影像處理

在 `main()` 裡找到這行註解，把每一張畫面（OpenCV 的 BGR 陣列）交給你的程式：

```python
# 在這裡加入你自己的影像處理，例如 AI 辨識
```

## 常見問題

- **很卡或延遲很大**：360° 畫面解析度很高，樹莓派解碼吃力。可改用子串流（Patrol 網址加 `-0`），或在攝影機 Web UI 調低解析度和幀率。程式只保留最新畫面，所以延遲不會越積越多，但處理速度（log 顯示的 fps）可能低於攝影機的幀率。
- **一直顯示無法開啟串流**：確認樹莓派能 `ping` 到攝影機、帳號密碼正確，並先用 `ffplay` 測試。
- **`--show` 出現顯示錯誤**：SSH 連線時沒有桌面，改用 `--snapshot-every` 或 `--record`。

## Jetson Orin NX 版本（2026-11-26）

Orin NX（`ssh orin`，帳號 nvidia，JetPack 6.0 / L4T R36.3.0）跑的是同一套程式，差別都放在 `orin/`：

| 項目 | 樹莓派 | Orin NX |
|---|---|---|
| 程式 | `~/cupola360/` | 同（`/home/nvidia/cupola360/`） |
| MediaMTX | `~/mediamtx/`，設定 `mediamtx/cupola.yml` | `~/mediamtx/`（v1.21.4 arm64，已驗 SHA256），設定 `orin/cupola.yml` |
| 錄影位置 | USB 隨身碟 `/mnt/usb/cupola_rec` | 同一支隨身碟（980D-2B32）的另一個資料夾 `/mnt/usb/cupola_rec_orin/camv`（`sudo ~/cupola360/orin/setup_usb.sh` 設定掛載）；沒插就暫停錄影，網頁會顯示 |
| 錄影方式 | 每次通電錄 10 分鐘（會隨時拔電） | 不拔電，一直循環錄，**只保留最近 1 小時**（MediaMTX `recordDeleteAfter: 1h`，約 2.4GB） |
| 自動刪舊錄影 | 剩 < 4GB | 另加保險：隨身碟剩 < 4GB 也刪（只刪 `cupola_rec_orin` 裡的錄影，原本的檔案和 `cupola_rec/` 不動） |
| 綠燈 | led0 | 沒有可控制的 LED（`--no-led`） |
| eth0 固定 IP | netplan | NetworkManager 連線 `cupola-eth0`（192.168.2.50/24，無閘道） |
| 時間 | 沒 RTC | 有 RTC，沒網路時錄影檔名時間也準 |

一次設定（需要 sudo，會設 eth0、安裝服務、允許免密碼 restart）：

```bash
sudo ~/cupola360/orin/setup_orin.sh
```

**錄影開關**：網頁右上角有「開始錄影／停止錄影」按鈕（`--rec-control`），狀態存在 `~/cupola360/rec_state.json`，重開機或服務重啟後維持上次狀態（第一次預設是錄影中）。也可以用 `curl -X POST -d '{"on":false}' http://<OrinIP>:8000/api/record` 控制。

服務參數在 `orin/viewer.env`，改了不用重裝服務：`sudo -n systemctl restart cupola-viewer`。
`web_viewer.py --rec-max-gb N` 可另設錄影總量上限（預設不限）。

網頁：`http://<OrinIP>:8000`；RTSP 轉送：`rtsp://<OrinIP>:8554/cam`、`/sub`。

### Orin 錄影只錄影像（2026-11-26）

攝影機主串流的聲音（AAC 48kHz）時間戳記比實際時間**快約 6.8%**（實測 40 秒的聲音標成 42.7 秒；影像時間戳記是準的）。
MediaMTX 錄影時發現聲音和實際時間差超過 5 秒就重設錄影，結果每 20～60 秒漏掉 2～5 秒畫面（錄在 NVMe 和隨身碟都會）。
攝影機網頁沒有關聲音的選項、攝影機也不送 RTCP 時間（`useAbsoluteTimestamp` 會完全收不到），MediaMTX 又不能只錄其中一軌，所以：

- `web_viewer.py --rec-relay cam:camv` 啟動 [rtp_relay.py](rtp_relay.py)：把 `cam` 的影像封包原封不動推到 `camv`（不解碼、不重壓、丟掉聲音）
- MediaMTX 錄 `camv`，存在 `/mnt/usb/cupola_rec_orin/camv/`；`cam` 改成有人用才拉流
- 網頁按「停止錄影」會連轉送一起停；「開始錄影」再啟動
- 實測：連續 4 分多鐘沒有重設，每檔約 61 秒、39～40MB，前後相接沒有缺口
- 錄影沒有聲音（原本的聲音本來就會越來越不同步，網頁 WebRTC 也不支援 AAC）

### Orin 錄影警告、密碼、隨身碟不用 flush（2026-11-26）

- **錄影停止警告**：開著錄影但超過 2 分鐘沒有新的錄影檔，網頁頂端出現紅色警告、紀錄寫「錄影警告」（`--rec-stall-minutes` 可改）。恢復寫入後警告自動消失。
- **錄影開關密碼**：在 Orin 上 `python3 ~/cupola360/rec_auth.py set` 設定（只存加鹽雜湊在 `~/cupola360/rec_password`）。設定後網頁按開始／停止錄影會跳出密碼視窗（同一個分頁記住，關掉分頁就要重輸），API 要帶 `"password"`；看畫面不需要密碼。取消：`rm ~/cupola360/rec_password`。
- **隨身碟不用 flush**：Orin 不拔電，`sudo ~/cupola360/orin/usb_noflush.sh` 把 fstab 的 flush 拿掉並重新掛載（暫停服務約 5～10 秒）。

### 攝影機主串流改 20 fps（2026-11-26）

設 30 fps 時攝影機實際只送約 21.5 fps，而且隨機漏幀（28% 的間隔是 2～7 倍，最長 233ms，每分鐘約 70 次超過 100ms）。
改成 **20 fps**（位元率 5000 kbps、GOP 60 不變）後實測：平均 19.8 fps，間隔規律地 33ms／67ms 交替（攝影機內部是 30 fps、每 3 張丟 1 張），
超過 100ms 的停頓降到每分鐘約 11 次。若想要完全等間隔，可改 15 fps（每張 67ms）。

改攝影機設定：攝影機只接在 Orin 的 eth0，要用 SSH 轉接：`ssh -4 -N -L 127.0.0.1:18080:192.168.2.100:80 nvidia@<OrinIP>`，再開 `http://127.0.0.1:18080`。
存檔後攝影機會停送幾秒，看門狗會自動重啟 MediaMTX（實測錄影只少約 6 秒）。這個設定在攝影機上，樹莓派接回去也是 20 fps。

## 自動測試

只用標準函式庫，Windows、樹莓派、Orin 都能跑（約 8 秒，56 項）：

```bash
python3 -m unittest discover -s tests -t .
```

涵蓋：錄影開關（狀態保存、MediaMTX 同步、錄影碟、轉送、停止警告、同時呼叫）、看門狗（含「轉送卡住只重連」）、
影像轉送（用假的 RTSP 伺服器確認只轉影像、封包不變、可重連）、錄影清理、密碼、網頁 API。改程式後先跑一次再部署。

看門狗（2026-11-26 起）：錄影路徑 `camv` 卡住但來源 `cam` 正常時，只讓影像轉送重連，不重啟 MediaMTX（看網頁的人不會斷）；
來源也卡住、或 30 秒內重連過還是卡住，才重啟 MediaMTX。

相容模式（MJPEG）在 Orin 上原本打不開：JetPack 內建 OpenCV 用的是 FFmpeg 4.4，RTSP 的 `timeout` 在 4.x 代表「監聽等別人連進來」。
現在 `cupola_receiver.py` 依 FFmpeg 版本選參數（4.x 用 `stimeout`、5 以後用 `timeout`），樹莓派行為不變。
網頁狀態輪詢合併成一個：1080P／4K 模式每 4 秒、相容模式每 2 秒問一次 `/status`；錄影檔清單快取 5 秒。

刪舊錄影集中在 `rec_janitor.py`（2026-11-26）：保留時間 `--rec-keep-minutes`、剩餘空間 `--rec-min-free-gb`、總量上限 `--rec-max-gb`，
任何一個成立就從最舊的刪（最新那個不刪）。MediaMTX 的 `recordDeleteAfter` 都設 `0s`。Orin 用 `--rec-keep-minutes 60`，網頁顯示「保留最近 1 小時」。

### Orin 錄影段長、隨身碟自動掛載（2026-11-26）

- 錄影改成 **10 分鐘一個檔**（約 390MB）：Orin 不斷電，不需要樹莓派那樣 1 分鐘一段。FAT32 單檔上限 4GB（4K 約 1 小時 40 分）。
- **保留 1 小時只在開著錄影時才刪**：按「停止錄影」後舊錄影一直保留（例如要拔隨身碟出來複製）。空間不足（剩 < 4GB）的保險不管開關都會刪。
- **隨身碟插上就自動掛載**：`sudo ~/cupola360/orin/usb_automount.sh` 設定 udev 規則（只認 UUID 980D-2B32）。拔掉時自動卸載、錄影暫停；插回去幾秒內掛回，錄影開關開著就自動繼續錄。
- 拔隨身碟前請先在網頁按「停止錄影」（Orin 已拿掉 flush，錄影中直接拔損失會比較多）。
