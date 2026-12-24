# NVDA Streamer Video Recorder

- **Author & Publisher:** Nguyễn Văn Khang (<k90421173@gmail.com>)
- **Add-on ID:** `nvdaStreamerRecorder`
- **Version:** `1.1.0`
- **NVDA Compatibility:** `2023.1.0` – `2026.3.1`
- **License:** GNU General Public License v2.0 (`GPL v2`)

---

## Overview (English)

**NVDA Streamer Video Recorder** is an accessibility-first desktop and Streamer Webcam Picture-in-Picture (PiP) video recording add-on for NVDA. It allows blind and visually impaired creators, educators, and presenters to record high-quality MP4 videos while continuing to hear NVDA speech in their headphones—without any NVDA audio leaking into the recording.

### Key Features

- **Kernel-Level NVDA Speech Exclusion (WASAPI Process Loopback):** Uses Windows 10/11 `ActivateAudioInterfaceAsync` (`VIRTUAL_AUDIO_DEVICE_PROCESS_LOOPBACK`) to exclude the `nvda.exe` process tree directly at the Windows audio mixer level—no virtual audio cables required. Includes automatic fallback to endpoint-gated loopback on older Windows builds.
- **Speaker Mode Mic Ducking:** Uses real-time WASAPI per-PID audio session metering (`IAudioMeterInformation`) and NVDA `speech.pre_speech` hooks across all synthesizers so users without headphones can automatically duck the microphone while NVDA speaks.
- **Streamer Webcam PiP Overlay:** Pure-Python anti-aliased RGBA PNG masks and colored borders for Bubble Circle, Rounded 16:9, and Flat 16:9 webcam frames, with four-corner placement, mirror toggle, and physical PnP camera priority.
- **Spoken Webcam Framing & Lighting Check (`NVDA+V` -> `K`):** Captures warmup frames from the physical camera and speaks brightness, privacy-shutter warnings, and face-centering guidance.
- **Capture-Excluded Control Hub (`WDA_EXCLUDEFROMCAPTURE`):** Opening the control hub (`NVDA+V` twice or `NVDA+V` -> `U`) or settings dialog (`NVDA+V` -> `S`) hides the UI from the recorded desktop video.
- **Hardware Acceleration & Crash-Safe Segments:** Automatically probes `h264_nvenc`, `h264_qsv`, `h264_amf`, and falls back to `libx264`, recording resilient `.ts` segments muxed into `+faststart` MP4.
- **One-Click FFmpeg Installer (`NVDA+V` -> `F`):** Automatically locates existing FFmpeg installations or downloads and extracts official static builds into NVDA's user configuration directory with spoken progress.

### Keyboard Shortcuts

Press **`NVDA + V`** to activate the single-key command layer (focus stays in your active window), then press:

| Key | Action |
| :--- | :--- |
| `R` / `Space` | Start recording or stop & save MP4 |
| `P` | Pause or resume recording |
| `T` | Report elapsed time, webcam status, and audio isolation mode |
| `W` | Toggle Streamer Webcam PiP overlay |
| `G` | Cycle webcam corner position (4 corners) |
| `C` | Cycle webcam frame shape (Bubble Circle / Rounded 16:9 / Flat 16:9) |
| `Z` | Cycle webcam size (Small 18% / Medium 24% / Large 32%) |
| `K` | Spoken webcam framing, privacy shutter & lighting check |
| `M` | Toggle microphone recording |
| `A` | Toggle system audio recording |
| `N` | Cycle NVDA speech isolation mode (Headphones / Speakers Ducking / Off) |
| `O` | Open recordings output folder (`Videos\NVDA Streamer Recordings`) |
| `S` | Open advanced settings dialog |
| `U` (or `NVDA+V` twice) | Open accessible action hub |
| `F` | Auto-download and configure FFmpeg |
| `B` | Toggle NVDA browse mode screen layout (original `NVDA+V` behavior) |
| `H` / `F1` | Open browseable shortcut help |
| `Esc` | Cancel command layer |

**Direct Global Shortcuts:**
- `NVDA + Shift + V`: Start or Stop recording immediately
- `NVDA + Alt + V`: Pause or Resume recording immediately
- `NVDA + Ctrl + V`: Announce current recording duration, webcam, and audio status

---

## Tổng quan (Tiếng Việt)

**NVDA Streamer Video Recorder** là add-on quay video màn hình và góc Webcam Streamer chuyên nghiệp dành cho người dùng NVDA, tích hợp công nghệ tách sạch 100% tiếng đọc NVDA ngay tại nhân Windows WASAPI (`Process-Excluded Loopback`) mà không cần cài đặt cáp âm thanh ảo.

- **Tách sạch tiếng NVDA cấp nhân hệ điều hành:** Người dùng vẫn nghe đầy đủ giọng đọc NVDA qua tai nghe khi thao tác, trong khi video MP4 xuất ra chỉ giữ âm thanh gốc của máy tính và giọng thuyết minh Micro.
- **Chế độ Loa ngoài thông minh:** Tự động ngắt Micro khi NVDA phát tiếng qua theo dõi mức đỉnh phiên âm thanh WASAPI theo PID và hook `speech.pre_speech` trên mọi bộ đọc.
- **Trợ lý giọng nói kiểm tra góc mặt & độ sáng Webcam (`NVDA+V` -> `K`):** Cảnh báo nắp che riêng tư đang đóng, đánh giá độ sáng và hướng dẫn căn giữa khung hình.
- **Ẩn bảng điều khiển khỏi video quay (`WDA_EXCLUDEFROMCAPTURE`):** Mở hộp thoại cài đặt hoặc bảng menu `NVDA+V` ngay trong lúc quay mà không bị lọt vào khung hình video.

---

## Building from Source

```bash
python build_addon.py
```

This packages `addon/` into `dist/nvdaStreamerRecorder-1.1.0.nvda-addon`.

## License

Licensed under the [GNU General Public License v2.0](LICENSE).
