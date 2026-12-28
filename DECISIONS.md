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
| Morning brief | Built locally at 07:00 Melbourne time by default, so it works without the model and costs nothing. Goals are left out. |
| Long-range goals | Kept quiet. They are only sent to the model when your message touches on them. |
| Phone | A web page on localhost, shared with Tailscale Serve. The phone is only a client. |
| Voice | Optional ZONOS3-Mini with the Rupert voice, served by llama.cpp on localhost. Phonon 31m with the Hugh voice takes over when Rupert is slower than real time or fails, and stays in use for 15 minutes. Both implement `voice.VoiceEngine`, and other engines can be registered in `voice.ENGINES`. Model files are downloaded at install time. A consented cloned ZONOS3 voice can be supplied later from outside the repository. |
| Spoken input | Not included. Browser speech recognition can send audio to a third party. |
| Later | Notifications, coaching, mail and a local model. |
