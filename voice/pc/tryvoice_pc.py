"""PC side of voice/tryvoice.py: says every line of lines.json with one engine (engine.json, its voice/engines.json entry)
in each voice that run.json asks for, and writes RENDER_OUT/<voice>/<id>.wav plus RENDER_OUT/timing.json (load time,
seconds to make each line, seconds of audio, peak graphics memory). Usage: tryvoice_pc.py JOB. Runs in the engine's own
venv (tryvoice.py's job script makes it). One take per line, with the same seed for every engine, so a test is fair.

A voice in run.json is {"name", "mode": "clone" | "design" | "stock" | "instruct", ...}:
  clone     copy the voice of JOB/ref.wav (run.json "ref_text" is what it says)
  design    a voice made from "describe" (a written description)
  stock     a built-in voice, "speaker" (and "instruct" for the delivery, where the engine takes one)
  instruct  the cloned voice, told how to speak ("instruct")
A line that fails is logged with its error and skipped; the other lines and voices still run.
tryvoice_pc.py JOB --fetch-only: only download every mode's pinned weights (tryvoice.py --install-only)."""
import base64, gc, json, os, sys, time, traceback
from pathlib import Path

import numpy as np
import soundfile as sf
import torch

JOB = Path(sys.argv[1])
OUT = Path(os.environ["RENDER_OUT"])
E = json.loads((JOB / "engine.json").read_text(encoding="utf-8"))
RUN = json.loads((JOB / "run.json").read_text(encoding="utf-8")) if (JOB / "run.json").exists() else {}
LINES = json.loads((JOB / "lines.json").read_text(encoding="utf-8")) if (JOB / "lines.json").exists() else []
REF = JOB / "ref.wav"
REF_TEXT = RUN.get("ref_text", "")
SEED = int(RUN.get("seed", 20261209))
SRC = os.environ.get("ENGINE_SRC", "")


def weights(mode):
    """the mode's pinned weights in the Hugging Face cache ([repo, revision] or [repo, revision, [file patterns]])"""
    from huggingface_hub import snapshot_download
    m = E["models"][mode if mode in E["models"] else "clone"]
    return snapshot_download(m[0], revision=m[1], allow_patterns=m[2] if len(m) > 2 else None)


def save(path, wav, sr):
    a = wav.detach().float().cpu().numpy() if torch.is_tensor(wav) else np.asarray(wav, dtype=np.float32)
    a = np.squeeze(a)
    if a.ndim > 1:   # (channels, n) or (n, channels): keep one channel
        a = a[0] if a.shape[0] < a.shape[-1] else a[:, 0]
    sf.write(str(path), a.astype(np.float32), int(sr))


# ----------------------------------------------------------------------------------------------- engines
# Each returns say(text, path): make one line and write it to path. The model stays loaded for the whole voice.

def qwen3tts(v):
    from qwen_tts import Qwen3TTSModel
    model = Qwen3TTSModel.from_pretrained(weights(v["mode"]), device_map="cuda:0", dtype=torch.bfloat16,
                                          attn_implementation="sdpa")

    def say(text, path):
        if v["mode"] == "clone":
            wavs, sr = model.generate_voice_clone(text=text, language="English", ref_audio=str(REF), ref_text=REF_TEXT)
        elif v["mode"] == "design":
            wavs, sr = model.generate_voice_design(text=text, language="English", instruct=v["describe"])
        else:
            wavs, sr = model.generate_custom_voice(text=text, language="English", speaker=v["speaker"],
                                                   instruct=v.get("instruct", ""))
        save(path, wavs[0], sr)
    return say


def voxcpm2(v):
    from voxcpm import VoxCPM
    model = VoxCPM.from_pretrained(weights(v["mode"]), load_denoiser=False)
    sr = model.tts_model.sample_rate

    def say(text, path):
        if v["mode"] == "clone":   # "ultimate cloning": the clip and its words as the start, the same clip as the reference
            wav = model.generate(text=text, prompt_wav_path=str(REF), prompt_text=REF_TEXT, reference_wav_path=str(REF),
                                 cfg_value=2.0, inference_timesteps=10)
        else:                      # a voice from a description, written in brackets before the line
            wav = model.generate(text=f"({v['describe']}){text}", cfg_value=2.0, inference_timesteps=10)
        save(path, wav, sr)
    return say


def moss(v):
    from transformers import AutoModel, AutoProcessor
    import torchaudio
    # torchaudio 2.9 reads files only through torchcodec (which needs FFmpeg's DLLs on Windows): the processor only
    # loads the reference clip, so read it with soundfile instead (2026-12-10: every MOSS line failed on this)
    torchaudio.load = lambda p, *a, **k: (lambda x: (torch.from_numpy(x[0].T.copy()), x[1]))(
        sf.read(str(p), dtype="float32", always_2d=True))
    torch.backends.cuda.enable_cudnn_sdp(False)   # the card's advice: cuDNN SDPA is broken for this model
    path = weights(v["mode"])
    processor = AutoProcessor.from_pretrained(path, trust_remote_code=True)
    processor.audio_tokenizer = processor.audio_tokenizer.to("cuda")
    model = AutoModel.from_pretrained(path, trust_remote_code=True, attn_implementation="sdpa",
                                      torch_dtype=torch.bfloat16).to("cuda").eval()

    def say(text, path_out):
        msg = processor.build_user_message(text=text, reference=[str(REF)], language="English")
        batch = processor([[msg]], mode="generation")
        with torch.no_grad():
            out = model.generate(input_ids=batch["input_ids"].to("cuda"),
                                 attention_mask=batch["attention_mask"].to("cuda"), max_new_tokens=4096)
        m = next(iter(processor.decode(out)))
        save(path_out, m.audio_codes_list[0], processor.model_config.sampling_rate)
    return say


def cosyvoice3(v):
    sys.path[:0] = [SRC, os.path.join(SRC, "third_party", "Matcha-TTS")]
    from cosyvoice.cli.cosyvoice import AutoModel
    model = AutoModel(model_dir=weights(v["mode"]))

    def say(text, path):
        if v["mode"] == "clone":
            gen = model.inference_zero_shot(text, "You are a helpful assistant.<|endofprompt|>" + REF_TEXT, str(REF),
                                            stream=False)
        else:
            gen = model.inference_instruct2(text, f"You are a helpful assistant. {v['instruct']}<|endofprompt|>",
                                            str(REF), stream=False)
        parts = [o["tts_speech"].squeeze(0).cpu().numpy() for o in gen]
        save(path, np.concatenate(parts), model.sample_rate)
    return say


def zonos3(v):
    sys.path.insert(0, os.path.join(SRC, "model", "src"))
    if os.name == "nt" and "fcntl" not in sys.modules:
        # ZONOS3's codec imports the Unix file lock at the top but only locks on its Linux compile path (2026-12-10:
        # every line failed on the import); a do-nothing stand-in is enough on Windows, one job at a time
        import types
        sys.modules["fcntl"] = types.SimpleNamespace(LOCK_SH=1, LOCK_EX=2, LOCK_NB=4, LOCK_UN=8, flock=lambda *a, **k: None)
    os.environ.setdefault("ZONOS3_DUAL_CODEC_CUDA_GRAPH", "0")   # plain kernels: nothing to capture or cache
    from zonos3.generation import SAMPLE_RATE
    from zonos3.reference.lm import Zonos3LM
    from zonos3.reference.synth import ReferenceAssets, synthesize
    from zonos3.utils import release
    weights(v["mode"])   # the pinned files into the cache first
    dev = torch.device("cuda")
    lm = Zonos3LM.load(release.RELEASE_LM, device=dev, dtype=torch.float32)
    assets = ReferenceAssets.load(steer_bundle=None, accent_adapters=None, laci_heads={})
    assets.grow(lm)
    if getattr(release, "RELEASE_TEXT_ROWS", None):
        from zonos3.models.text_extra import TextExtraRows
        lm.append_text_rows(TextExtraRows.load(release.RELEASE_TEXT_ROWS))
    stock = Path(SRC) / "assets" / "default_voices" / "English"
    clip = REF if v["mode"] == "clone" else next(p for p in sorted(stock.glob(v["speaker"] + "_*"))
                                                 if p.suffix in (".wav", ".mp3"))
    print(f"zonos3: voice from {clip.name}", flush=True)
    b64 = base64.b64encode(clip.read_bytes()).decode()

    def say(text, path):
        req = {"text": text, "language": "en_us", "seed": SEED, "speaker_audio_base64": b64, "speaker_audio_name": clip.name}
        r = synthesize(lm, req, assets=assets, device=dev, dtype=torch.float32)
        pcm = np.asarray(r.pcm)
        save(path, pcm.astype(np.float32) / (32768.0 if pcm.dtype == np.int16 else 1.0), SAMPLE_RATE)
    return say


ENGINES = {"qwen3tts": qwen3tts, "voxcpm2": voxcpm2, "moss": moss, "cosyvoice3": cosyvoice3, "zonos3": zonos3}


def main():
    timing = {"engine": E["key"], "voices": {}, "torch": torch.__version__}
    for v in RUN["voices"]:
        rec = {"mode": v["mode"], "seconds": {}, "audio_s": {}, "errors": {}}
        timing["voices"][v["name"]] = rec
        d = OUT / v["name"]
        d.mkdir(parents=True, exist_ok=True)
        torch.cuda.empty_cache(); torch.cuda.reset_peak_memory_stats()
        t = time.time()
        try:
            say = ENGINES[E["key"]](v)
        except Exception:
            rec["load_error"] = traceback.format_exc()[-3000:]
            print(f"{v['name']}: could not load\n{rec['load_error']}", flush=True)
            continue
        rec["load_s"] = round(time.time() - t, 1)
        print(f"{v['name']}: loaded in {rec['load_s']} s", flush=True)
        for ln in LINES:
            f = d / f"{ln['id']}.wav"
            torch.manual_seed(SEED); np.random.seed(SEED % 2**32)
            torch.cuda.synchronize(); t = time.time()
            try:
                say(ln["text"], f)
            except Exception:
                rec["errors"][ln["id"]] = traceback.format_exc()[-2000:]
                print(f"{v['name']} {ln['id']}: failed\n{rec['errors'][ln['id']]}", flush=True)
                continue
            torch.cuda.synchronize()
            rec["seconds"][ln["id"]] = round(time.time() - t, 2)
            rec["audio_s"][ln["id"]] = round(sf.info(str(f)).duration, 2)
            print(json.dumps({"voice": v["name"], "id": ln["id"], "seconds": rec["seconds"][ln["id"]],
                              "audio_s": rec["audio_s"][ln["id"]]}), flush=True)
        rec["peak_vram_gb"] = round(torch.cuda.max_memory_allocated() / 1e9, 2)
        rec["peak_reserved_gb"] = round(torch.cuda.max_memory_reserved() / 1e9, 2)
        del say
        gc.collect(); torch.cuda.empty_cache()
    (OUT / "timing.json").write_text(json.dumps(timing, indent=1), encoding="utf-8")
    ok = sum(len(r["seconds"]) for r in timing["voices"].values())
    print(f"{ok} lines made", flush=True)
    return 0 if ok else 1


if __name__ == "__main__":
    if "--fetch-only" in sys.argv:
        for mode in E["models"]:
            print(f"{mode}: {weights(mode)}", flush=True)
        sys.exit(0)
    sys.exit(main())
