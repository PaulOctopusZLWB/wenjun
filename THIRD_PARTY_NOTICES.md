# Third-Party Notices & Dependency License Inventory

WenJun (闻君) is licensed under `PolyForm-Noncommercial-1.0.0` (see [LICENSE](LICENSE)).
The noncommercial restriction applies strictly to WenJun's own code and documentation. **All third-party libraries, runtimes, binaries, and pretrained models listed below remain under their respective original licenses.**

This repository does **not** bundle proprietary or GPL-licensed binaries in its default installation.

---

## 1. Python Core Runtime Dependencies (`pyproject.toml`)

| Package | License | Role |
| --- | --- | --- |
| `cryptography` | Apache-2.0 OR BSD-3-Clause | Local Ed25519 identity keys & signed memory event chain |
| `fastapi` | MIT | Local control panel HTTP/SSE API |
| `numpy` | BSD-3-Clause (with 0BSD/MIT/Zlib/CC0 components) | Audio & embedding vector computation |
| `pydantic` | MIT | Configuration & API schema validation |
| `python-multipart` | Apache-2.0 | Browser multipart file upload parsing (`POST /api/ingest/upload`) |
| `pyyaml` | MIT | Markdown frontmatter & metadata parsing |
| `scikit-learn` | BSD-3-Clause | Clustering & similarity utilities |
| `scipy` | BSD-3-Clause | Signal processing & statistical scoring |
| `soundfile` | BSD-3-Clause (**bundles `libsndfile` under LGPL-2.1**) | WAV audio reading/writing |
| `threadpoolctl` | BSD-3-Clause | BLAS/OpenMP thread control |
| `typer` | MIT | CLI entrypoints (`wenjun`, `pcn`) |
| `umap-learn` | BSD-3-Clause | 2D voiceprint projection map |
| `uvicorn` | BSD-3-Clause | ASGI server bound to localhost |

### Note on LGPL-2.1 Dynamic Libraries (`libsndfile`, `soxr`)

- `soundfile` dynamically loads `libsndfile` (**LGPL-2.1**).
- Optional `funasr` installs `soxr` (**LGPL-2.1-or-later**) as a transitive audio resampling dependency.
- WenJun installs and invokes these packages dynamically via Python/pip/uv without statically linking or modifying them. If you redistribute packaged binaries or container images, retain the LGPL-2.1 notice and preserve users' ability to relink or replace the LGPL libraries.

### Note on MPL-2.0 Transitive Dependencies

- `certifi` (**MPL-2.0**) and `tqdm` (**MPL-2.0 AND MIT**) may be installed transitively. WenJun does not modify their source files.

---

## 2. Audio Transcoding (`ffmpeg` / Optional `imageio-ffmpeg`)

- For non-WAV formats (such as `.m4a`, `.mp3`, `.ogg`, `.flac`, `.mp4`), WenJun invokes an external `ffmpeg` executable in a **separate OS subprocess** (`audio_transcode.py`).
- **System `ffmpeg` is recommended** (e.g., `brew install ffmpeg` on macOS or `apt install ffmpeg` on Linux).
- The optional Python extra `ffmpeg-bundled` (`imageio-ffmpeg`, Python wrapper BSD-2-Clause) ships a prebuilt `ffmpeg` binary compiled with `--enable-gpl` (**GPL-2.0+ / GPL-3.0**). Because of GPL redistribution obligations, `imageio-ffmpeg` is **excluded from default dependencies and default Docker builds**. Do not bundle GPL-compiled `ffmpeg` binaries into proprietary or noncommercial-restricted redistributions without satisfying GPL terms for that binary.

---

## 3. Optional Local ASR / Voiceprint / Emotion Stack (`--extra funasr` / `--extra whisper` / `--extra mlx-whisper`)

Installed only when the user opts in (`uv sync --extra funasr`, `uv sync --extra whisper`, or `uv sync --extra mlx-whisper`):

| Component | License | Notes |
| --- | --- | --- |
| `funasr` | MIT | Local ASR / VAD / punctuation / speaker diarization runtime |
| `modelscope` | Apache-2.0 | Model hub download client |
| `torch`, `torchaudio` | BSD-3-Clause | Local PyTorch inference runtime |
| `faster-whisper` | MIT | Optional multilingual CTranslate2 Whisper runtime (Linux / CUDA / CPU) |
| `mlx-whisper` | MIT | Optional multilingual Apple Silicon MLX Whisper runtime (macOS arm64) |

### Pretrained Model Weights (Downloaded by User at Runtime — Not Shipped in Repository)

| Model ID (ModelScope) | Upstream License | Capability |
| --- | --- | --- |
| `iic/speech_seaco_paraformer_large_asr_nat-zh-cn-16k-common-vocab8404-pytorch` (`paraformer-zh`) | Apache-2.0 | Chinese/mixed ASR |
| `iic/SenseVoiceSmall` | Apache-2.0 | Multilingual ASR |
| `iic/speech_fsmn_vad_zh-cn-16k-common-pytorch` (`fsmn-vad`) | Apache-2.0 | Voice Activity Detection |
| `iic/punc_ct-transformer_cn-en-common-vocab471067-large` (`ct-punc`) | Apache-2.0 | Punctuation restoration |
| `iic/speech_campplus_sv_zh-cn_16k-common` (`cam++`) | Apache-2.0 | 192-D speaker voiceprint embedding |
| `iic/emotion2vec_plus_base` | Apache-2.0 | Acoustic emotion classification (optional) |

Users downloading weights from ModelScope or Hugging Face are independently responsible for complying with the corresponding model licenses.

---

## 4. Web Control Panel Dependencies (`web/package.json`)

| Package | License | Scope |
| --- | --- | --- |
| `react`, `react-dom` | MIT | Runtime |
| `@tanstack/react-query` | MIT | Runtime |
| `recharts` | MIT | Runtime |
| `pinyin-pro` | MIT | Runtime |
| `vite`, `vitest`, `@vitejs/plugin-react`, `jsdom`, `@testing-library/*` | MIT | Build / Test |
| `typescript`, `@playwright/test` | Apache-2.0 | Build / E2E Test |
| `caniuse-lite` (transitive build metadata) | CC-BY-4.0 | Build-time only |

---

## 5. Native macOS Menu Bar Companion (`macos/ZhiJiStatus`)

Uses only Apple system frameworks (`SwiftUI`, `AppKit`, `Foundation`, `AVFoundation`, `UserNotifications`, `ServiceManagement`) with zero external Swift Package dependencies.
