# Troubleshooting: what went wrong for us, and the fix

**`check.py --tidy`, imagegen or local say the work folder isn't set.** If your PC runs an older runner, run `pc\Setup-PC.cmd` again; it upgrades the runner and keeps your models.

**The Mac can't connect.**
- The PC's network must be *Private* (Settings > Network & internet > your network > Private).
  On *Public*, the firewall rule doesn't apply. Setup warns you if it sees this.
- `ssh-keyscan` gets no answer: is `sshd` running? (Setup starts it and sets it to start at boot.)

**"WARNING: connection is not using a post-quantum key exchange algorithm."**
Newer Macs say this because Windows' built-in SSH server is an older OpenSSH. The link is still
encrypted and key-only; the warning goes away when Windows updates its OpenSSH.

**`pcjob` says the runner is DOWN.**
- Run `Setup-PC.cmd` again; it re-registers the task with a fresh password.
- The task needs the *Log on as a batch job* right; setup grants it. Some company-managed PCs block that.
- Look at `runner-start.log` in the work folder first: one line each time runner.ps1 starts, one when it is up, and
  the error and line number if it stopped (an error before where.json is read goes to `start.log` beside runner.ps1).
  No new line after a restart means the task never started it.
- The job account may restart its own task without admin: `schtasks /end /tn "\LazyLink\LazyRunner"`, then
  `schtasks /run` with the same name (older installs: `\RenderLink\RenderRunner`). Only when no job is running.
- A short DOWN after a big job is the runner packing `out.tar`; since 2026-12-12 it keeps its heartbeat while it packs.
- A job left running when the runner starts again is marked failed, never rerun: send it again. If the error goes on
  with "the PC itself restarted", Windows restarted (an update, a power cut, someone at the PC), not the runner.
  The job account can't read the System event log, but `C:\Windows\SoftwareDistribution\ReportingEvents.log` shows
  an update installed at that time (2026-12-12: a security update restarted a PC twice in six minutes, mid-day).

**A job fails with an error that is only a warning.**
PowerShell turns anything a program prints to stderr into an error when `$ErrorActionPreference` is
`Stop` and you capture with `2>&1`. Judge native programs by their exit code (`$LASTEXITCODE`), and
use `'Continue'` around chatty tools like Blender.

**A command works in a job but fails when run straight over SSH** ("untrusted mount point",
os error 448, or "uv trampoline failed to spawn Python"). Windows treats an SSH login as a network
logon and won't follow the folder links that uv's Python install uses. Send work as a job
(`pcjob run`); the runner is a scheduled task, a normal logon, so it works there.

**Move the work folder to other drives** (C: filling up). No junction or link: a process started over SSH refuses one
the `lazylink` account made (WinError 448), so pcjob's own checks would fail through it. Instead:
1. With the runners paused (`pcjob pause`) and no job running, copy the folder (robocopy /E /XJ) to its new home and
   check file counts and a hash sample. Tools and models want a fast drive; jobs and the media store a big one.
2. Python venvs and their .exe launchers name their own folder. Moving `C:\lazylink` to `M:\lazylink` keeps every path
   the same length, so swapping the drive letter byte for byte in pyvenv.cfg, .pth files and Scripts\*.exe keeps them
   working. Remake the junctions uv's Python installs use (robocopy /XJ skips them) with the new target.
3. Write `where.json` beside the runner, `{"root": "M:/lazylink", "jobs": "D:/lazylink/jobs", "media": "D:/lazylink/media",
   "env": {"TEMP": "M:/lazylink/tmp/temp", "HF_HOME": "..."}}`, and set config.json `pc_root`, `pc_jobs`, `pc_media` and
   `pc_runner_dir` (the folder the scheduled task starts the runner from) to the same folders. `pcjob push-runner`;
   the runner restarts on the new folders between jobs. Then lift the pause and run one job of each kind.
   Big models you seldom use can sit on the slower drive: add `"RENDER_COLD": "D:/lazylink"` to `env`. Local AI
   (`local/pc_job.py`, `local/setup-local-ai.ps1`) then looks in `$RENDER_COLD/models/llm` too, and image models go in
   config.json `extra_model_folders` (rerun `imagegen.py setup`). Chatterbox (`voice/speak.py`, `voice/clone.py`) finds
   its venv and model under `$RENDER_COLD` too when the work folder has none (same relative paths as in
   `voice/chatterbox.json`).
   A uv venv that won't start over SSH ("uv trampoline failed to spawn Python child process") may still be fine:
   an SSH session can't follow uv's `cpython-3.x-…` junctions on another drive, but runner jobs can. Test it in a job.
4. Only then delete the old copy. The scheduled task keeps starting the runner from its old folder (re-registering it
   needs Setup-PC as admin), so leave that runner folder in place: runner.ps1, where.json and install-runner.ps1,
   about 35 KB. It is the one thing left on the old drive; the runner's logs, heartbeats and holds are in the work
   folder. Don't keep a second runner.ps1 in `<work folder>\runner`: nothing runs it, and people read it as the live one.

**Quoting PowerShell over SSH breaks.**
Don't fight it: `pcjob` sends every command as base64 with `-EncodedCommand`.

**PowerShell variable names ignore case.** `$m` and `$M` are the same variable. One overwrote the other in our setup script.

**`lazylink` can't use some things.** A standard account can't use WMI, `taskkill`, the event log,
or programs installed only for another user. That's on purpose. Install tools into `C:\lazylink\tools`
instead (the scripts here do).

**Wake-on-LAN doesn't wake the PC.**
Cable, not Wi-Fi. BIOS: *Resume by PCI-E device* Enabled, *ErP* Disabled. Sleep, not shutdown.
Check `config.json` has the PC's wired network card address (`pcjob pair` fills it in).

**"The PC went quiet" doesn't mean it's off.** We once thought a remote hibernate had worked
because SSH stopped answering. The PC was still on, with the network just gone quiet. Remote
hibernate looked unreliable: a check that arrives while it writes memory to disk cancels it, and
a check after it (or after sleep) can wake the PC again when its network card wakes on any packet.
So `pcjob` never checks the PC after putting it down. config.json `"rest"` picks sleep (default) or
hibernate; test that `pcjob wake` brings the PC back from hibernate before you pick it.

**Downloads.** `fetch` resumes broken downloads and checks size + sha256 before using a file.
Some models on Hugging Face are *gated*: you sign in and accept the terms on the model's page yourself
(never your AI agent), and downloads need a read token from your Hugging Face settings. Such a file has
`"gated": "HF_TOKEN"` in `models.json`; fetch it through a key manager that sets the token for one command,
e.g. `keydrop run HF_TOKEN -- ./imagegen/imagegen.py fetch --models NAME`. The token goes to the PC over ssh
stdin into `secrets\` (job account only), the fetch job deletes it as it reads it, and `fetch` removes it again
when the job ends; it never lands in a job folder, a log or a command line. Revoke the token when you are done
if you like: files already downloaded keep working.

If ComfyUI says a model "is in models\comfy but ComfyUI does not look there", that ComfyUI was set up before Lazy
Link or by hand: any `imagegen.py fetch` adds our folder to its `extra_model_paths.yaml` (the rest stays).

**Model quirks we hit.**
- Fast ("distilled") image models barely change between seeds: change the prompt instead.
- Generated textures have seams; they need a make-tileable step before tiling.
- New sound effects can come out bright or clicky: check them before use.
- Picture-to-3D handles solid objects well; see-through glass and drawn cartoon faces come out badly.
