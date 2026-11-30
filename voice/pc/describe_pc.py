"""PC side of voice/describe.py: says each line still listed in JOB/todo.json (all of them when there is no todo.json yet)
with Ming-3.0-TTS, in the voice its description asks for. Usage: describe_pc.py JOB ROUND.
Runs inside the Ming venv from the Ming code folder (describe.py's job script puts it there). Writes JOB/att/<key>_<ROUND>.wav
per line (check_pc.py listens to these) and appends this round to RENDER_OUT/timing.json (load time, graphics memory,
seconds to make each line, and which lines were said this round). Each round uses its own seed, so a redo is a new take."""
import json, os, sys, time
from pathlib import Path

sys.path.insert(0, os.getcwd())   # the job script runs from the Ming code folder (describe.py's job script cds there)
import soundfile as sf
import torch
from huggingface_hub import snapshot_download
from ming_tts import MingTTS

JOB = Path(sys.argv[1])
RND = int(sys.argv[2])
OUT = Path(os.environ["RENDER_OUT"])
cfg = json.loads((JOB / "ming.json").read_text(encoding="utf-8"))
jobs = json.loads((JOB / "sentences.json").read_text(encoding="utf-8"))
todo = set(json.loads((JOB / "todo.json").read_text(encoding="utf-8"))) if (JOB / "todo.json").exists() else {j["key"] for j in jobs}
st = cfg["settings"]
att = JOB / "att"
att.mkdir(exist_ok=True)

t = time.time()
path = snapshot_download(cfg["model_repo"], revision=cfg["model_sha"])
torch.cuda.reset_peak_memory_stats()
model = MingTTS(path, text_normalization=st["text_normalization"])
load_s = time.time() - t
print(f"round {RND}: Ming loaded in {load_s:.1f} s", flush=True)

rec = {"round": RND, "ids": [], "seconds": {}, "audio_s": {}}
for j in jobs:
    if j["key"] not in todo:
        continue
    says = j.get("says") or [j["text"]]
    text = says[RND % len(says)]   # the spoken spelling on the rounds it is tried (describe.py --respell)
    f = att / f"{j['key']}_{RND}.wav"
    torch.manual_seed(7 + 101 * RND)
    torch.cuda.synchronize(); t = time.time()
    model.synthesize(task=st["task"], text=text, instruction=j["voice"], use_zero_spk_emb=st["use_zero_spk_emb"],
                     output_path=str(f))
    torch.cuda.synchronize(); dt = time.time() - t
    rec["ids"].append(j["key"])
    rec["seconds"][j["key"]] = round(dt, 2)
    rec["audio_s"][j["key"]] = round(sf.info(str(f)).duration, 2)
    print(json.dumps({"id": j["key"], "round": RND, "seconds": rec["seconds"][j["key"]]}), flush=True)

OUT.mkdir(parents=True, exist_ok=True)
timing_path = OUT / "timing.json"
timing = json.loads(timing_path.read_text(encoding="utf-8")) if timing_path.exists() else {"rounds": []}
timing.update({"load_s": round(load_s, 1), "peak_vram_gb": round(torch.cuda.max_memory_allocated() / 1e9, 2),
               "ming_version": cfg["version"]})
timing["rounds"].append(rec)
timing_path.write_text(json.dumps(timing, indent=1), encoding="utf-8")
