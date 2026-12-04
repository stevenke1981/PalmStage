# PalmStage 重播與效能量測

在專案根目錄用 Windows PowerShell 執行。建議沿用同一台電腦、相同畫面與 `uv.lock` 比對結果。

```powershell
uv sync --locked --python 3.12
New-Item -ItemType Directory -Force out
```

## 特效模擬重播

本機需有可從指令列呼叫的 FFmpeg。重播使用合成手部地標，會寫入 640 × 480 的 H.264 影片、代表影格和 JSON。流程包含畫線、比讚填面、雙拳清除、蓄力和煙火。JSON 的每幀耗時只計 Qt 繪製。

```powershell
ffmpeg -version
uv run --locked python benchmarks/effects_replay.py --tag final --output out/effects
```

回歸測試可直接在本機執行。Qt 測試使用離屏畫布。

```powershell
uv run --locked python -m pytest -q tests/test_path_render.py tests/test_stage_effects.py
```

## 建立標準追蹤樣本

`--make-clip` 由 MediaPipe 公開的比讚照片建立 AVI。第一次執行會下載固定來源，也可用 `--thumb-jpeg` 指定內容雜湊相符的本機原圖。樣本包含紅方塊，供追蹤基準檢查鏡像。

```powershell
uv run --locked python benchmarks/tracking_fps.py --make-clip out/tracking-640x480.avi
uv run --locked python benchmarks/tracking_fps.py --clip out/tracking-640x480.avi --require-30 --output out/tracking-current.json
```

若使用自備素材，可加上 `--no-marker` 關閉標記檢查。以同一支 AVI 比較不同版本，並分開啟動 Python 程序。

## 選用的歷史模型與實體攝影機量測

若舊版程式使用獨立的 MediaPipe 模型，準備舊版工作樹及其模型後，可從同一測試程式指定 `--repo` 和 `--model`。下例使用名為 `palmstage-baseline` 的相鄰資料夾，以及舊版 Hand Landmarker Float16 v1。模型僅供舊版對照。

```powershell
$baselineModel = 'out/hand_landmarker.task'
Invoke-WebRequest 'https://storage.googleapis.com/mediapipe-models/hand_landmarker/hand_landmarker/float16/1/hand_landmarker.task' -OutFile $baselineModel
(Get-FileHash $baselineModel -Algorithm SHA256).Hash
uv run --locked python benchmarks/tracking_fps.py --clip out/tracking-640x480.avi --repo ../palmstage-baseline --model $baselineModel --output out/tracking-baseline.json
```

模型預期 SHA-256 為 `fbc2a30080c3c557093b5ddfc334698132eb341044ccee322ccf8bcf3607cde1`。實體攝影機模式會開啟指定鏡頭，請先關閉占用鏡頭的應用程式。

```powershell
uv run --locked python benchmarks/tracking_fps.py --camera 0 --seconds 20 --output out/tracking-camera.json
```

影片模式預設每版啟動 5 個新執行緒，每輪讀至檔尾。攝影機模式預設啟動 1 個執行緒，從第一張有效影格起量測 20 秒。兩種模式都略過前 5 張有效影格的計時。`--runs`、`--warmup` 可調整重複次數及暖機影格。`--require-30` 要求每輪穩定發布速率至少 30 FPS，並於影片模式檢查發布間隔 p95 不超過 33.33 ms。報告分開記錄擷取與發布，包含每幀數值、姿態與鏡像檢查，不會儲存影像或觸發桌面動作。
