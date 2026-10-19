# Self-hosted voice: XTTS-v2

`ddi_ai/voice_engine/providers/xtts.py` (`XTTSProvider`, registry name `xtts`) talks to a
self-hosted XTTS-v2 HTTP server. It is the no-API-cost alternative to ElevenLabs (Req 9.3, 9.4).

## Run the server

```
docker compose -f docker-compose.xtts.yml up -d
```

- GPU: NVIDIA GPU with ~6 GB VRAM or more, NVIDIA driver and NVIDIA Container Toolkit.
- The image in the compose file (`ghcr.io/coqui-ai/xtts-streaming-server:latest-cuda121`) is an
  example. Confirm the tag, the API and the licence before relying on it. The XTTS-v2 weights are
  under the Coqui Public Model License (non-commercial unless licensed); check it fits your use.
- The server has no authentication. The compose file binds it to `127.0.0.1:8020`. Do not expose
  it publicly; put it behind an authenticating proxy if it must be reachable from other hosts.

## Configure DDI-Ai

```yaml
voice:
  engine_provider: xtts
  xtts:
    base_url: http://localhost:8020
    language: en            # default; SynthesisOptions.language overrides per request
    cache_dir: data/voice/xtts_cache
    timeout_seconds: 120
    stream_chunk_size: 20
```

## How it works

| Step | Server call | Notes |
| --- | --- | --- |
| Clone | `POST /clone_speaker` (multipart `wav_file`) | Samples are joined into one WAV when they share a format. Latents are cached in `cache_dir/<sha256>.json`; the voice id is `xtts-<sha256>`. Re-enrolling identical samples uses the cache. |
| Synthesize | `POST /tts` | Sends text, language and the cached latents; the reply is base64 WAV (24 kHz). |
| Stream | `POST /tts_stream` | Chunked WAV for the AI tutor (Req 9.10). |
| Delete | none | Removes the cached latents (revocation, Req 11.14). |
| Languages | `GET /languages` | XTTS-v2 covers en, es, fr, de, it, pt, pl, tr, ru, nl, cs, ar, zh-cn, ja, hu, ko, hi. |

Consent is checked by `VoiceProvider` before every clone and synthesis call, as for every provider.

## Fine-tuning

`XTTSProvider.fine_tune()` raises `NotImplementedError`. Zero-shot latents need no training.
For a fine-tuned speaker:

1. Collect 10+ minutes of approved, transcribed clips (upload enrollment produces 5-15 s clips).
2. Run the coqui TTS recipe `recipes/ljspeech/xtts_v2/train_gpt_xtts.py` on a GPU host.
3. Mount the resulting checkpoint into the server and restart it.

Any implementation must check consent first, exactly like `clone_voice`.

## Quality check

Compare against ElevenLabs with the voice quality checker (`ddi_ai/voice_engine/quality.py`):
speaker similarity and WER on the same script. This has not been measured for this setup yet.
