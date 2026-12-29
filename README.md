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
- Optionally hears spoken messages on the phone page. Speech is transcribed on the ProDesk. A spoken yes never approves anything.
- Shows Android notifications for the morning brief, pending approvals and other attention items. A notification only opens the phone page.
- Coaches daily learning, mental training, physical training, macros, workouts and fitness goals from manual phone entry, using the profile and goal phase kept in the local store.
- Shows today's training programme, readiness, mobility, food and supplements on the Coach tab and in the morning brief.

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
5. Offer spoken input, and download a small local speech model if you accept.
6. Start Sebastian as a background service on `127.0.0.1:8765`.
7. Offer to share the page with Tailscale Serve. Approve HTTPS certificates if asked and leave Tailscale Funnel unticked.

Open the `https://….ts.net` address it shows in your phone's browser. You can add it to the home screen. Allow notifications, and allow the microphone if you want to speak.

Run `./install.sh` again to change the key, brief time, voice or spoken input. Your records are kept.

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
| `coach` | See coaching records |
| `log workout Easy 5 km` | Record learning, training, macros, a workout or fitness |
| `macros 2500 180 280 70` | Record today's kcal, protein, carbohydrate and fat |
| `weigh 80` / `measure waist 82` | Record weight or another measurement |
| `set squat 5 100 felt steady` | Record how a set went |
| `today` | Show today's session, readiness, food and supplements |
| `checkin grip 55 soreness 2 sleep 4` | Record the morning grip, soreness and sleep |

Anything else is answered by the reasoning model.

On the ProDesk itself:

```bash
~/.local/bin/sebastian check    # verify the model without sending a prompt
~/.local/bin/sebastian brief
journalctl --user -u sebastian
```

## Notifications

The phone page can show Android notifications for today's brief, pending approvals, open attention items and finished work awaiting sign-off. Add Sebastian to the home screen, then tap **Allow notifications** on the Brief tab.

A notification only opens the brief, the approvals list or the tasks list. It does not send mail, spend money or change a signed-off plan. Android may delay a notification while the page is closed. Open Sebastian, or leave the installed page available, when you want the morning alert promptly.

## Spoken input

Tap **Speak** on the Chat tab, talk, then tap **Stop**. The recording goes to the ProDesk over Tailscale and is transcribed there. It is not sent to a browser speech service.

Replies and the brief can still be read aloud with Rupert, or Hugh if Rupert is slow. A spoken yes, or a spoken `approve`, does not approve anything. Approvals stay a tap or a typed `approve <number>`.

## Coach

Use the Coach tab to see today's session from the ramp-up or main programme, record the morning grip check-in, log daily macros, record weight and other measurements, and note how sets went. You can also type `today`, `checkin`, `macros`, `weigh`, `measure`, `set` or another coaching command in Chat.

The programme tables live in the code. Your check-ins, profile, measurements, macros and training notes stay in the local store. They are not kept in this repository. Load a profile from a JSON file outside the checkout with `sebastian coach-load /path/to/coach-profile.json`.

Readiness, calorie changes, progression and deload suggestions are worked out locally. The reasoning model may explain them and cannot override them. If grip readiness says train lighter, today's session drops one set per exercise. If you say you are sore or too tired, Sebastian can still propose a lighter session for that day. An unsigned plan can take that lighter session at once. A signed-off plan waits for your approval. If a tracked goal stops moving for seven days, Sebastian proposes a changed approach. An unsigned plan is updated at once. A signed-off plan waits for your approval. The morning brief includes today's training. Workout delivery and logging stay on this phone page. openGym can be added later if you set it up.

## Voice

Rupert runs on ZONOS3-Mini through llama.cpp, and Hugh runs on Phonon 31m. Both stay on the ProDesk. The installer downloads their model files into `~/.local/share/sebastian/voice` and checks each file's checksum.

If Rupert is slower than real time at the start of a passage, or fails, Sebastian reads on with Hugh and keeps using Hugh for 15 minutes before trying Rupert again. `SEBASTIAN_VOICE_MIN_SPEED` sets the threshold in seconds of audio per second of work.

The phone page plays a long passage in short parts, so sound starts after the first part is ready. The button at the top says “Preparing…” until then. If the voice fails, a message stays on the page until you tap it.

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
SEBASTIAN_MODEL=mock SEBASTIAN_LISTEN=mock SEBASTIAN_STORE=/tmp/sebastian-demo python3 -m sebastian serve
```

Then open http://127.0.0.1:8765.

See [DECISIONS.md](DECISIONS.md) for the choices behind this build.
