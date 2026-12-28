# Sebastian

Sebastian is a private personal butler. It keeps its memory and logs on the HP ProDesk, reasons through a confidential hosted model, and is used from an Android phone over Tailscale.

## What it does

- Keeps memory, goals, tasks, handoffs, sign-off items and an append-only log on the ProDesk.
- Reasons with `deepseek-ai/DeepSeek-V4.1-Flash-1214` on NEAR AI Cloud's Confidential TEE tier.
- Verifies the model's hardware attestation before each prompt, encrypts the request to the verified model, and checks that the reply was signed by the model enclave.
- Stops sending prompts before spending more than US$5 in a calendar month.
- Holds every send, spend, outbound action and change to a signed-off plan until it is approved.
- Replies in British English.
- Prepares a morning brief of tasks, handoffs, work awaiting sign-off and anything needing attention.
- Optionally reads aloud with ZONOS3-Mini's Rupert voice, and switches to Phonon 31m's Hugh voice if Rupert is too slow or fails.

## Install on the ProDesk

Use Debian or Ubuntu. Set up Tailscale on the ProDesk and the phone first, signed in to the same account.

```bash
git clone https://github.com/Toby-Test/Sebastian.git
cd Sebastian
./install.sh
```

Run `./install.sh` on the ProDesk as your normal user. It will:

1. Install Python 3.12 and Sebastian in `~/.local/share/sebastian`.
2. Ask for your NEAR AI key and save it as `NEAR_AI_API_KEY` in `~/.config/sebastian/sebastian.env`, readable only by you.
3. Ask when the morning brief should be ready.
4. Offer the Rupert voice with Hugh as backup, Hugh only, or no voice, and download the model files.
5. Start Sebastian as a background service on `127.0.0.1:8765`.
6. Offer to share the page with Tailscale Serve. Approve HTTPS certificates if asked and leave Tailscale Funnel unticked.

Open the `https://….ts.net` address it shows in your phone's browser. You can add it to the home screen.

Run `./install.sh` again to change the key, brief time or voice. Your records are kept.

## Using Sebastian

Use the tabs on the page, or type commands in Chat. Type `help` for the full list.

| Command | Effect |
| --- | --- |
| `task Book the dentist` | Add a task |
| `delegate Sort the receipts` | Add a task you could hand off |
| `done 3` | Finish task 3 |
| `handoff Draft a packing list` | Give Sebastian a handoff |
| `finish 2 Here is the list` | Record a finished handoff |
| `signoff 1` / `return 1` | Accept or send back finished work |
| `remember I prefer tea` | Store a memory |
| `goal Run 5 km` and `plan 1 Three runs a week` | Set a goal and its plan |
| `approve plan 1` | Sign off a plan |
| `approve 4` / `decline 4` | Decide approval request 4 |
| `brief`, `list`, `spend` | See the brief, your lists or this month's spend |

Anything else is answered by the reasoning model.

On the ProDesk itself:

```bash
~/.local/bin/sebastian check    # verify the model without sending a prompt
~/.local/bin/sebastian brief
journalctl --user -u sebastian
```

## Voice

Rupert runs on ZONOS3-Mini through llama.cpp, and Hugh runs on Phonon 31m. Both stay on the ProDesk. The installer downloads their model files into `~/.local/share/sebastian/voice` and checks each file's checksum.

If Rupert produces speech slower than real time or fails, Sebastian reads that passage with Hugh and keeps using Hugh for 15 minutes before trying Rupert again. `SEBASTIAN_VOICE_MIN_SPEED` sets the threshold in seconds of audio per second of work.

To check both voices on the ProDesk:

```bash
~/.local/bin/sebastian voice-sample /tmp/voice-samples
```

### A cloned voice later

ZONOS3 can clone a voice from a short recording. Only use your own voice or one whose owner has clearly agreed. Keep the recording outside this repository:

1. Put a `.wav` or `.mp3` clip in `~/.local/share/sebastian/voices/`, for example `voice.wav`.
2. Write a note recording the speaker's consent in `voice.wav.consent` beside it.
3. Set `SEBASTIAN_VOICE_CLONE` in `~/.config/sebastian/sebastian.env` to the clip's full path.
4. Restart Sebastian with `systemctl --user restart sebastian`.

## Privacy and spending

- Records live in `~/.local/share/sebastian/store`. Back that folder up somewhere private.
- The web page listens only on localhost. Tailscale Serve makes it reachable inside your Tailscale network. Sebastian refuses requests that arrive through Tailscale Funnel.
- To allow only your own Tailscale account, set `SEBASTIAN_TAILSCALE_USER` to your Tailscale login in `sebastian.env` and restart the service.
- The monthly limit is fixed at US$5 in `sebastian/config.py`. `SEBASTIAN_MONTHLY_CAP_USD` can lower it but cannot raise it. Buy NEAR AI credit by hand and leave any automatic top-up off.
- Keep secrets, memory and logs out of this repository.

## Development

The tests use a mocked model and need only Python 3.12:

```bash
python3 -m unittest discover -s tests -v
```

To try the page offline with the mock model:

```bash
SEBASTIAN_MODEL=mock SEBASTIAN_STORE=/tmp/sebastian-demo python3 -m sebastian serve
```

Then open http://127.0.0.1:8765.

See [DECISIONS.md](DECISIONS.md) for the choices behind this build.
