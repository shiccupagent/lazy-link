"""speak_pc.py ROUND - runs on the PC in Chatterbox's venv (voice/speak.py sends it). Says every sentence of
sentences.json still listed in todo.json (all of them in round 0) in its voice (refs/<voice>.wav), with a new seed each
round, into att/<key>_<round>.wav. A sentence with "says" (written + spoken spelling, speak.py --respell) takes them in
turn by round. check_pc.py then listens to them. Offline: the model loads from the PC's own
copy (voice/chatterbox.json "dir") and the job sets HF_HUB_OFFLINE."""
import json, os, sys
import soundfile as sf, torch
from chatterbox.tts import ChatterboxTTS

def model_dir(rel):
    """The work folder's copy, else RENDER_COLD's (seldom-used models can live on a slower drive)."""
    roots = [r for r in (os.environ["RENDER_ROOT"], os.environ.get("RENDER_COLD")) if r]
    return next((os.path.join(r, rel) for r in roots if os.path.isdir(os.path.join(r, rel))), os.path.join(roots[0], rel))


rnd = int(sys.argv[1])
jobs = json.load(open("sentences.json"))
todo = set(json.load(open("todo.json"))) if os.path.exists("todo.json") else {j["key"] for j in jobs}
cfg = json.load(open("chatterbox.json"))
model = ChatterboxTTS.from_local(model_dir(cfg["dir"]), "cuda" if torch.cuda.is_available() else "cpu")
os.makedirs("att", exist_ok=True)
for j in jobs:
    if j["key"] in todo:
        torch.manual_seed(7 + 101 * rnd)
        says = j.get("says") or [j["text"]]
        wav = model.generate(says[rnd % len(says)], audio_prompt_path=os.path.join("refs", j["voice"] + ".wav"),
                             exaggeration=j["exaggeration"], cfg_weight=j["cfg"])
        sf.write(os.path.join("att", f"{j['key']}_{rnd}.wav"), wav.squeeze(0).cpu().numpy(), model.sr)
print(f"round {rnd}: said {len(todo)} sentences", flush=True)
