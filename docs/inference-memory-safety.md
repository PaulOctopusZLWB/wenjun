# Local inference memory safety

The resident CAM++ and emotion2vec entry points wrap their models in
`BoundedFeatureModel`. Transcription segments and source audio are unchanged.

- Emotion inference windows are at most 10 seconds. Long-segment scores are
  duration-weighted means of window scores.
- CAM++ windows are at most 15 seconds. Long-segment voiceprints are a normalized,
  duration-weighted mean of unit window vectors. Short inputs retain their original
  inference behavior. This aggregation is a segment summary, not a guarantee that
  emotion or speaker identity stays constant throughout a long segment.
- Files are streamed through a reusable temporary WAV; only one window is loaded.
  Inputs over two hours, over 192 kHz, or over eight channels are rejected.
  Final tails shorter than 100 ms are omitted, without padding.
- Wire batches are processed one item at a time. A process-wide file lock shared
  by extraction and resident Paraformer serializes heavy inference across callers.
- MPS allocator budgets are capped at the smaller of 25% of its recommended working
  set and the worker budget. Extraction workers have a 6 GiB footprint budget;
  resident Paraformer has 12 GiB. A 250 ms watchdog exits with code 75 when the
  footprint exceeds the budget. On macOS this includes compressed memory.
  This is a polling backstop, not an OS-enforced instantaneous allocation limit.
- OOM exits the worker rather than retrying in its exception handler. The adapter
  reaps it and the next request gets a fresh process. Successful database writes
  survive; partial task failures enter the existing bounded queue retry policy.
- Extraction adapters recycle workers after 16 wire requests and close them at
  pipeline file boundaries. MPS unused caches are released after window inference.
- Rotating worker diagnostics live under
  `~/.local/state/personal-context-node/inference/{embed,emotion}.log` (1 MiB plus
  two backups per kind). `PCN_INFERENCE_LOG_DIR` overrides the directory.
  Logs include input paths/durations and footprint/MPS allocation measurements.

Validation includes fake-model window aggregation, fatal OOM without replay,
watchdog termination without large allocations, process recycling, sequential
orchestration, and bounded real MPS inference on a 25-second recording excerpt.
Long-running leak/quality evaluation remains separate from these safety checks.
