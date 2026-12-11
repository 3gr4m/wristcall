# Silero VAD model

`silero_vad.onnx` is the voice activity detection model of [Silero VAD](https://github.com/snakers4/silero-vad),
unmodified, under the MIT License (`SILERO_LICENSE`, the upstream `LICENSE` verbatim).

| | |
|---|---|
| Upstream file | `src/silero_vad/data/silero_vad.onnx` |
| Version | v6.2 (the same file ships in tags `v6.2`, `v6.2.1`, `v6.2.2` and `v6.2.3`) |
| Size | 2327524 bytes |
| SHA-256 | `1a153a22f4509e292a94e67d6f9b85e8deb25b4988682b7e174c65279d8788e3` |

`server/tests/test_vad.py` checks the hash. To update the model, replace the file from an upstream tag and change
the version and hash here in the same commit.
