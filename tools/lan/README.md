# 區網工具

需要 Python 3.8 以上,不必安裝其他套件。Windows 若沒有 `python3` 指令,請改用 `py`。

## Wi-Fi 診斷

```bash
python3 tools/lan/wifi_check.py          # 頻段、訊號、頻道、延遲與建議
python3 tools/lan/wifi_check.py --speed  # 加測對外網速(約 25 MB 流量)
```

只讀取資訊,不會更改電腦或路由器設定。

## 檔案互傳

```bash
python3 tools/lan/lan_share.py
```

同一個 Wi-Fi 的裝置用瀏覽器開啟畫面上的網址,輸入 PIN 即可上傳、下載與測速。
檔案放在 `~/LAN-Share`(可用 `--dir` 更改),放進資料夾的檔案也會出現在網頁。
同名檔案會自動編號,不會覆蓋。

- 傳輸是 HTTP、未加密:只在家中等信任的網路使用,不要在公共 Wi-Fi 使用,也不要在路由器開連接埠轉發。
- 知道 PIN 的人可以看到共享資料夾第一層的所有檔案,不要把整個家目錄設為共享資料夾。

測試:`python3 -m unittest discover -s tools/lan`
