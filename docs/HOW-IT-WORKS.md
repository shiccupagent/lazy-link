# How it works, and why it is built this way

## 1. Why a spare PC at all
A gaming GPU is an AI machine that sits idle most of the day. Cloud image tools charge per image or
cap you per day; a local model costs only electricity and makes as many as you want. On an RTX 3090
we measured 3-15 s per 1-megapixel image, about 2 s per sound effect, and a chat model that writes
about 200 tokens per second. The Mac (where your AI agent or you work) stays light: it only sends prompts
and receives files.

## 2. The safe link
The goal is to let the Mac in and nobody else, without giving it the keys to the PC.
- **A separate account, `lazylink`.** Standard rights (not an administrator), hidden from the sign-in
  screen, random password nobody knows. If something went wrong in a job, it can only touch what
  `lazylink` can touch: its own work folder, `C:\lazylink`.
  A PC set up before 2026-10-30 has the account `render` and the folder `C:\render` instead; that keeps
  working as it is: config.json `ssh_host` and `pc_root` name them, and the runner takes its folder from
  where it is installed. Running Setup-PC again (admin) moves it over to `lazylink` and `C:\lazylink`.
- **OpenSSH, key only.** Windows has an SSH server built in. Setup turns off passwords and allows
  exactly one account with exactly one key: the one `install-mac.sh` made on your Mac.
- **Firewall: home network only.** One rule: port 22, only on *Private* networks, only from your
  own subnet. If the PC joins a café Wi-Fi (a *Public* network), the door stays shut.
- **Pairing checks a fingerprint.** `pcjob pair` shows the PC's SSH fingerprint and you compare it
  with the PC's screen, so the Mac knows it is talking to your PC and not an impostor. After that,
  the Mac refuses to connect if the PC's identity ever changes.
- **One admin step.** Everything that needs admin is in `Setup-PC.cmd`, and `Undo-PC.cmd` reverses
  it. Everything after that (ComfyUI, models, chat models) installs as `lazylink`, without admin.

## 3. The job runner
The obvious way, running a long render straight over SSH, fails on Windows: when an SSH session
closes, Windows' OpenSSH ends every process that session started. A Wi-Fi blip or the Mac going
to sleep would kill a 20-minute job.

So the Mac doesn't run jobs; it **drops them off**. A job is a folder with a `job.ps1` script.
`pcjob run` packs it, copies it to `C:\lazylink\jobs\<id>\`, and writes a `ready` marker last.
A scheduled task (the *runner*) runs as `lazylink` from boot, whether or not anyone is signed in, and:
- runs one job at a time, oldest first; a job sent with `pcjob run --first`, or moved with `pcjob first ID`, goes ahead
  of every job without it (for a deadline, such as a film's renders on its last evening); `pcjob first ID --top` puts it
  before those too;
- lets short jobs go between the long ones (Windows): a job with a time limit of 10 minutes or less doesn't wait behind a
  day of renders. After each long job, short ones run for up to 10 minutes in all, oldest first, then the next long job
  starts. A short job that reaches its limit ends as "too long for short", which says nothing against the job: send it
  again with a longer limit. Lazy Link's picture, sound and voice commands do both by themselves: a small batch gets a
  short limit, and is sent again as a long job if that was not enough. On Windows, a second runner
  takes `--lane test` jobs (short CPU or browser jobs, at most 15 min each, so they run beside a long GPU job instead of waiting behind it);
- keeps the PC awake while a job runs;
- puts each job in a Windows *job object*, so a timeout or `pcjob cancel` ends the job and
  everything it started (no orphan holding the GPU);
- ends a job cancelled while it still waits its turn at once, without starting it (`pcjob list` shows
  `cancelling` for the second or two before that, and doesn't count it as a job ahead);
- writes `status.json` (queued, running, done, failed, timeout, cancelled) and packs the results;
- keeps ONE ComfyUI up between ComfyUI jobs (Windows): a job that sends `warm.json` gets the one the
  last job left running, so it skips ComfyUI's start and, on the same model, the model load. The runner
  owns it in its own job object; it stops before any other kind of job (Blender, voice, setup: they get
  the whole GPU), when a job fails, after 10 minutes with no job, after 4 hours, and with the runner.
  `LAZY_WARM=0` on the Mac turns it off. Tested by `pc/test-runner-warm.ps1` on the PC.
- raises itself (and so its jobs) from a scheduled task's Below Normal CPU, Low I/O and Low memory priority to Normal (Windows):
  on 2026-11-21 busy normal-priority tests cut its disk reads from ~5000/s to 35/s, so ComfyUI took 10 min to start and the queue stalled.
- runs voice and music jobs at Above Normal CPU priority (Windows), so other work on the PC cannot starve the few threads that
  feed the card (on 2026-12-22, beside 8 test jobs, a voice job took 5 times as long and the card sat at its idle clock;
  on 2026-12-23, with every core busy, 3 voice lines took 39 to 47 s above normal and 286 to 664 s at normal). The sender asks
  for it (job.json `"priority": "above"`); the runner raises the job, everything it starts and the warm ComfyUI, looking every 2 s,
  because Windows starts a child of an Above Normal process at Normal. If Windows refuses, the job runs at Normal and says so in
  `pcjob status` and its log. Every other job stays at Normal. Film renders and Blender keep many cores busy
  and would starve the rest. Pictures gained nothing with 9 to 16 of 20 cores busy (41 to 57 s above, 48 to 54 s at normal), but were
  never measured with every core busy: measure that before saying they never need it.
  Tested by `pc/test-runner-priority.ps1` on the PC.
The Mac checks the status and fetches the results when it's done. Every waiting `pcjob` on the Mac shares one read of the PC's queue (`.pc-snapshot.json`), looked at every 15 s while a job runs or is next, every 60 s while it waits behind others and every 150 s while the PC holds its queue: on 2026-12-09 twenty waiters each checking every 10 s opened 36 PowerShells on the PC while its owner was using it.

## 4. Wake-on-LAN and sleep
The Mac can wake a sleeping PC by sending a *magic packet*: a broadcast on your home network that
the PC's network card listens for, even while asleep. It needs:
- a network **cable** (Wi-Fi cards don't listen while asleep);
- the BIOS setting usually called *Resume by PCI-E device* / *Wake on LAN* = Enabled, and
  *ErP* = Disabled (ErP cuts standby power to the network card);
- sleep, not a full shutdown (with Windows' *Fast Startup* on, a shut-down PC can't be woken).
`pcjob run` wakes the PC by itself, about 20 s from sleep. When the job is done it puts the PC back
to sleep **only if this job woke it and nobody is signed in and using it**.

## 5. ComfyUI, headless
ComfyUI is the open-source engine behind most local image tools. We install our own pinned copy in
`C:\lazylink\tools` (any ComfyUI you already have is left alone) and never open its web page:
it runs on 127.0.0.1 (the PC only); jobs send work through its HTTP API and collect the files.
On Windows the runner keeps it up between jobs (section 3); elsewhere each job starts and stops its own.
Starting takes 13-55 s and a model's first load a few more, which is why you batch.
Recipes for sound and 3D are ComfyUI's own templates, converted to the API format by ComfyUI's own
frontend (`imagegen.py convert`), so they stay right as ComfyUI changes.

## 6. Picking models: licence first
Before a model is even tried, check its licence for commercial use. Several popular models are
non-commercial only (we rejected FLUX.1 dev, Qwen-Image 2.1, MMAudio and AudioLDM for that).
Then a side-by-side test on your real use, judged by eye and ear, not by a benchmark.
`models.json` is the one list: file, official URL, size, sha256, licence and settings.

## 7. The local chat model and Whisper
llama.cpp runs open chat models on the GPU; Qwen3-30B-A3B and gpt-oss-20b both write about 200
tokens per second on a 3090. They're good for bulk jobs (naming 300 sound files, summarising logs)
so your AI agent spends its own effort on the parts that need it, then checks the results.
Whisper large-v3 turns speech into text with word timings: captions, transcripts, and lip-sync.

## 8. Quality gates
Fast generation makes it easy to ship junk. So: look at every image (models drift toward famous
characters), measure sounds for harsh peaks before listening, and render 3D models as turntable
pictures before they go into a game.

## 9. A shared folder (optional)
Moving big files over SSH is fine for jobs, but a Mac that is short of space wants a folder on the PC's big drive
that Finder opens like a disk. `mac/pcshare setup` puts "Set up Mac shared folder" on the PC's desktop; double-click
it once and say Yes. It adds a second hidden standard account, `macshare`, that may only open that folder (the
job account and you can too), shares the folder encrypted, and opens port 445 on Private networks from the home
network only. The password is random: `pcshare keychain` moves it straight into the Mac's keychain and deletes the
PC's copy, so nobody types or sees it, and the Mac never holds your own Windows password. `pcshare check` says
whether it all works; `setup-share.ps1 -Undo` (admin) takes it off and leaves the files.
