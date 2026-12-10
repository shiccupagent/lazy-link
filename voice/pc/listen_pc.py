"""listen_pc.py - runs on the PC in Whisper's venv (voice/tryvoice.py's job script): writes down what Whisper large-v3
hears in every RENDER_OUT/<voice>/<id>.wav, the same model and settings as check_pc.py, into RENDER_OUT/heard.json."""
import json, os
from pathlib import Path

from faster_whisper import WhisperModel

out = Path(os.environ["RENDER_OUT"])
cpu = os.environ.get("WHISPER_DEVICE") == "cpu"   # tryvoice.py --listen: the test lane, no graphics card
m = WhisperModel(os.path.join(os.environ["RENDER_ROOT"], "models", "whisper-large-v3"), device="cpu" if cpu else "cuda",
                 compute_type="int8" if cpu else "float16")
heard = {}
for f in sorted(out.glob("*/*.wav")):
    segs, _ = m.transcribe(str(f), language="en", beam_size=5)
    heard[f"{f.parent.name}/{f.stem}"] = " ".join(s.text.strip() for s in segs)
(out / "heard.json").write_text(json.dumps(heard, indent=1, ensure_ascii=False), encoding="utf-8")
print(f"Whisper listened to {len(heard)} lines", flush=True)
