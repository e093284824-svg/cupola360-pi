"""錄影空間管理：隨身碟剩餘空間不足時，自動刪掉最舊的錄影檔（循環錄影）。

MediaMTX 只能依「時間」刪舊檔，這裡改依「剩餘空間」刪，隨身碟多大就錄多久。
只會動 rec_dir 底下的錄影檔；rec_dir 所在的位置沒有掛載隨身碟時什麼都不做。
"""

import os
import shutil
import threading
import time

VIDEO_EXT = (".mp4", ".ts")


class RecJanitor:
    def __init__(self, rec_dir="/mnt/usb/cupola_rec", mount="/mnt/usb", min_free_gb=4.0,
                 target_free_gb=6.0, interval=60.0, log=print, max_rec_gb=0.0, cache_s=5.0,
                 clock=time.monotonic):
        self.rec_dir = rec_dir
        self.mount = mount
        self.min_free = min_free_gb * 1024 ** 3
        self.target_free = target_free_gb * 1024 ** 3
        # 錄影總量上限（0＝不限）：超過就刪最舊的，刪到上限的 95% 為止
        self.max_rec = max_rec_gb * 1024 ** 3
        self.target_rec = self.max_rec * 0.95
        self.interval = interval
        self.log = log
        # 掃描結果快取幾秒：網頁每 2 秒問狀態、錄影警告每 2 秒看最新檔，不用每次都掃隨身碟
        self.cache_s = cache_s
        self.clock = clock
        self._cache = None        # (掃描時間, [(mtime, size, path), ...] 舊到新)
        self._cache_lock = threading.Lock()

    def _scan(self):
        files = []
        for root, _dirs, names in os.walk(self.rec_dir):
            for n in names:
                if n.endswith(VIDEO_EXT):
                    p = os.path.join(root, n)
                    try:
                        st = os.stat(p)
                    except OSError:
                        continue
                    files.append((st.st_mtime, st.st_size, p))
        files.sort()
        return files

    def scan(self, fresh=False):
        """錄影檔清單 [(mtime, size, path)]，舊到新；cache_s 秒內重複呼叫直接用上次的結果。"""
        with self._cache_lock:
            now = self.clock()
            if fresh or self._cache is None or now - self._cache[0] >= self.cache_s:
                self._cache = (now, self._scan())
            return self._cache[1]

    def _files_oldest_first(self):
        return [p for _t, _s, p in self.scan(fresh=True)]

    def newest_mtime(self):
        """最新錄影檔的修改時間（epoch 秒）；沒掛載或沒有檔案回傳 None。"""
        if not os.path.ismount(self.mount):
            return None
        files = self.scan()
        return files[-1][0] if files else None

    def status(self):
        if not os.path.ismount(self.mount):
            return {"mounted": False}
        u = shutil.disk_usage(self.mount)
        scanned = self.scan()
        files = [p for _t, _s, p in scanned]
        size = sum(s for _t, s, _p in scanned)
        return {"mounted": True, "free_gb": round(u.free / 1024 ** 3, 1),
                "total_gb": round(u.total / 1024 ** 3, 1), "files": len(files),
                "rec_gb": round(size / 1024 ** 3, 2),
                "oldest": os.path.basename(files[0]) if files else None,
                "newest": os.path.basename(files[-1]) if files else None}

    def check(self):
        if not os.path.ismount(self.mount) or not os.path.isdir(self.rec_dir):
            return 0
        files = self._files_oldest_first()
        sizes = {}
        for p in files:
            try:
                sizes[p] = os.path.getsize(p)
            except OSError:
                sizes[p] = 0
        total = sum(sizes.values())
        low_space = shutil.disk_usage(self.mount).free < self.min_free
        over_cap = self.max_rec > 0 and total > self.max_rec
        if not low_space and not over_cap:
            return 0
        deleted = 0
        # 最新的那個檔案 MediaMTX 可能正在寫，不刪
        for p in files[:-1]:
            space_ok = not low_space or shutil.disk_usage(self.mount).free >= self.target_free
            cap_ok = not over_cap or total <= self.target_rec
            if space_ok and cap_ok:
                break
            try:
                os.remove(p)
                deleted += 1
                total -= sizes[p]
            except OSError as e:
                self.log(f"錄影清理：刪除失敗 {p}：{e}")
        if deleted:
            self.scan(fresh=True)   # 刪過檔，快取要更新
            why = "超過錄影上限" if over_cap else "空間不足"
            self.log(f"錄影清理：{why}，刪掉最舊的 {deleted} 個錄影檔，"
                     f"錄影共 {total / 1024 ** 3:.1f} GB，"
                     f"剩餘 {shutil.disk_usage(self.mount).free / 1024 ** 3:.1f} GB")
        return deleted

    def run_forever(self):
        while True:
            try:
                self.check()
            except Exception as e:
                self.log(f"錄影清理錯誤：{e}")
            time.sleep(self.interval)

    def start(self):
        threading.Thread(target=self.run_forever, daemon=True).start()
        return self
