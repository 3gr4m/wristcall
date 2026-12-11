# Test fixtures

## `speech_en_16k.wav`

Synthetic English speech for the voice activity tests: 16 kHz, mono, 16-bit PCM, about 4.9 seconds. It was made
with macOS text-to-speech (the built-in voice "Samantha") and converted with `afconvert`; no person recorded it, so it
carries no third-party voice or performance rights. On macOS, this regenerates it byte for byte:

```sh
say -v Samantha "Hello, this is a wristcall test. Please write down a short note for tomorrow." -o /tmp/speech_en.aiff
afconvert -f WAVE -d LEI16@16000 -c 1 /tmp/speech_en.aiff server/tests/fixtures/speech_en_16k.wav
```

SHA-256: `4154c93bfc7157e2a5947a050e112e1539675714563aff9b50a26c1e92ec6bb9`. Licensed with the server (AGPL-3.0).
