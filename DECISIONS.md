# Decisions

| Topic | Choice |
| --- | --- |
| Home | The HP ProDesk, running Debian-based Linux. |
| Store | One SQLite file in `~/.local/share/sebastian/store`, private to the user. The log table refuses updates and deletes. |
| Model | `deepseek-ai/DeepSeek-V4.1-Flash-1214`, pinned in code. Each call first checks that NEAR AI still lists it as a verifiable model on its own hardware. |
| Verification | The official `nearai-inference-sdk` verifies the gateway and model attestation before the prompt is sent. Requests use end-to-end encryption to the verified model. Replies must carry a `provider_tee` signature. Any failure stops the call. |
| Spend | US$5 per calendar month in Melbourne time. Before each call Sebastian reserves the worst-case cost, then settles it from the reported token usage at the live price. If usage is unknown, the reservation stands. The limit cannot be raised by configuration or approval. |
| Swapping models | `gateway.Backend` is the only part tied to a provider. A local model can replace it later. |
| What the model sees | The current message, a few recent messages, and a short selection of relevant memories, tasks, handoffs and goals. |
| Approvals | Each request stores the exact action and a fingerprint of it. Approval is a tap or a typed `approve <number>`, and it is logged. The model can propose actions but cannot approve them. |
| Signed-off plans | A plan is signed off when you mark it so. Later changes wait for approval. |
| Send, spend, outbound | No mailbox, payment method or outside service is connected. Approved requests are recorded and nothing leaves the machine. |
| Morning brief | Built locally at 07:00 Melbourne time by default, so it works without the model and costs nothing. Goals are left out. Today's training is included from the deterministic programme. Other coach items appear only as tasks or attention items. |
| Long-range goals | Kept quiet. They are only sent to the model when your message touches on them. |
| Phone | A web page on localhost, shared with Tailscale Serve. The phone is only a client. |
| Voice | Optional ZONOS3-Mini with the Rupert voice, served by llama.cpp on localhost. Phonon 31m with the Hugh voice takes over when Rupert is slower than real time or fails, and stays in use for 15 minutes. Both implement `voice.VoiceEngine`, and other engines can be registered in `voice.ENGINES`. Model files are downloaded at install time. A consented cloned ZONOS3 voice can be supplied later from outside the repository. |
| Spoken input | Optional. The phone records a short WAV and the ProDesk transcribes it with a local Vosk model. Browser speech recognition is not used, because it can send audio to a third party. Replies stay conversational. A spoken yes or spoken approve never approves. Approvals stay a tap or a typed command. |
| Notifications | The installed phone page shows Android notifications for the brief, pending approvals, attention items and waiting sign-off. They only open that page. They do not send, spend or change a plan. |
| Coach | The phone Coach tab shows today's session from the stored programme, plus mobility, food and supplements. Manual entry covers the profile, goal phase, morning grip check-in, learning, mental training, physical training, macros, measurements, workouts, sets and fitness goals. Records stay in the local store, never in git. Daily macro targets live with the profile. Readiness, calorie changes, progression and deload are deterministic. If the user is sore or too tired, Sebastian proposes a lighter session for that day. A tracked goal that stops moving for seven days gets a proposed change of approach. A signed-off plan still waits for approval. Coach text uses British English and metric units. |
| Later | Mail, a local model, and openGym if it is set up. Workout delivery and logging stay on the phone page until then. |
