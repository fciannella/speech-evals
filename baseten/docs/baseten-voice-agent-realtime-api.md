# Baseten Voice Agent Realtime API

# **Deployment version Pranjal Doshi IN (email redacted)**

**Date:** 2026-12-03

**Provider:** Baseten, chain voice-agent-nvidia-super-vl (ID owp9693j), production environment, AWS us-east-2. [Chain overview](https://app.baseten.co/chains/owp9693j/overview) (requires access to the Baseten workspace).

**Deployment ID:** 7qrjnzv3, deployed 2026-12-02 20:03 UTC.

**Models:** Nemotron 3.5 Transcribe speech recognition (H100), Nemotron 3.5 Super VL 120B-A12B NVFP4 with MTP as the talker LLM (B200), and Magpie Multilingual TTS (H100). An optional GLM-5.3 or GLM-5.3-Fast backend runs on Baseten Model APIs and is off by default.

# **Realtime endpoint**

wss://chain-owp9693j.api.baseten.co/environments/production/websocket

This is Baseten's hosted deployment of the NVIDIA voice agent. It exposes an OpenAI Realtime–compatible WebSocket, so a Realtime client works with two changes: the Api-Key authorization header and, for the backend, the x\_delegation field. The environment URL always serves the deployment that Baseten has promoted to production. Sessions report the model nvidia/NVIDIA-Nemotron-3.5-Super-VL-120B-A12B-NVFP4 in session.created.

# **Authentication**

Send a Baseten API key in the Authorization header when you open the WebSocket: Authorization: Api-Key \<BASETEN\_API\_KEY\>. The scheme is Api-Key, not Bearer. A missing or wrong key is rejected during the WebSocket handshake with HTTP 401\. The key must belong to the Baseten workspace that hosts this chain. The deployment owner issues keys; no key is printed in this document.

# **Run the Python client**

Download [baseten\_realtime\_client.py](https://drive.google.com/file/d/1oM3mBHcXAaiKRdx8nhIQes5x6jx4QOpN/view) and [baseten\_test\_prompt.wav](https://drive.google.com/file/d/1iTMZ3bJQr1VkV1REeZ7qfDp_MacRD9cs/view) to the same folder. Use Python 3.11+ on macOS or Linux. The client connects to the production endpoint above by default; pass \--url for another deployment.

python \-m pip install websockets==15.0.1 certifi

export BASETEN\_API\_KEY='\<your Baseten API key\>'

python baseten\_realtime\_client.py

python baseten\_realtime\_client.py \--wav baseten\_test\_prompt.wav \--output wav\_reply.wav

python baseten\_realtime\_client.py \--demo-tool \--text "Where is my order W1234567?"

python baseten\_realtime\_client.py \--backend glm-fast \--demo-tool \--text "Where is my order W1234567?"

The first command sends a text question, and the second streams the WAV ("How many legs does a spider have?") as microphone audio. The third registers a sample get\_order\_status tool that the client answers with a fixed result, and the fourth does the same with the GLM-5.3-Fast backend turned on. Each prints the reply transcript and saves 24 kHz mono audio. \--instructions sets the system prompt and \--voice picks a Magpie voice. All four commands were run against this endpoint on 2026-12-03 and returned a spoken reply.

# **Realtime turn flow**

Send session.update and wait for session.updated. To send text, use conversation.item.create followed by response.create. To stream microphone audio, send base64 audio in input\_audio\_buffer.append events, about 20 ms per event. Server-side turn detection ends the user turn and starts the reply on its own. The user transcript arrives as conversation.item.input\_audio\_transcription.completed.

Read response.output\_audio\_transcript.delta and response.output\_audio.delta for the reply text and audio, and check the status in response.done. With the backend on, one user turn produces several responses, each with its own response.done: the hand-off, a short holding line such as "Checking that order now.", and the answer. The backend also reports its state in mcp\_call items with server\_label backend. Treat the turn as finished when the latest of those is named idle and no response is still open, not at the first response.done.

# **Backend delegation**

By default the Super VL talker answers every turn itself. To hand tool use and multi-step requests to a larger model, add x\_delegation to session.update:

"x\_delegation": {"model": "zai-org/GLM-5.3-Fast", "api\_key": "\<BASETEN\_API\_KEY\>"}

The model can be zai-org/GLM-5.3-Fast or zai-org/GLM-5.3; both were tested. Leave x\_delegation out, or send false, for the talker alone. The backend runs on Baseten Model APIs, so its calls bill to the API key's organization and count against that organization's rate limits. The talker still decides when to delegate and answers simple turns without the backend.

The backend calls your client tools as ordinary function\_call items. Return the result in a function\_call\_output item and the backend continues on its own. Without the backend, send response.create after the function\_call\_output so the talker answers.

# **Client-side customization**

Send a session.update event after connecting. These settings were checked against the endpoint:

* **Persona and prompt.** instructions replaces the default system prompt, which asks for short, natural spoken replies.  
* **Voice.** audio.output.voice selects a Magpie voice, for example Magpie-Multilingual.EN-US.Aria. The default is Magpie-Multilingual.EN-US.Mia. session.created lists the available voices in x\_providers.tts.voices, in English, Spanish, French, German, Italian, Portuguese, Hindi, Japanese, Korean, Vietnamese and Arabic. A mid-session change is confirmed in session.updated. A top-level voice field is not applied; use audio.output.voice.  
* **Client tools.** tools and tool\_choice register your own functions. Your client runs each function\_call and returns a function\_call\_output item.  
* **Audio format.** audio.input.format and audio.output.format accept audio/pcm at 24,000 Hz (the default) or 16,000 Hz, and audio/pcmu (G.711 μ-law, 8 kHz) for telephony.  
* **Text input and control.** conversation.item.create with response.create sends text. response.cancel stops a reply: its response.done has status cancelled, and the next turn works normally.  
* **Backend.** x\_delegation, described above.

Turn detection is server\_vad. session.created reports a threshold of 0.5, 300 ms prefix padding and 450 ms of silence; we did not test whether the server applies other values sent by the client.

# **Sessions and capacity**

* **Scale to zero.** Every component scales to zero after 15 minutes without traffic. On 2026-12-03 one cold start opened the WebSocket after 24 s and then sent no session events for about 13 minutes; on another, the connection had not opened after 60 s. Before a test, open one session and wait for session.created. The sample client retries the connection and waits up to 20 minutes in total.  
* **Idle sessions.** session.created reports x\_idle\_timeout\_secs of 300, so a session with no activity for 5 minutes may be closed.  
* **Capacity.** Each component runs at most one replica. The LLM and the orchestrator are configured for 32 concurrent requests per replica. We have not load-tested this deployment; agree a session target with Baseten before a load test.

# **Test results (2026-12-03)**

We ran the following checks against this endpoint, and all passed: a wrong key was rejected with HTTP 401; session.created, then session.updated; text turns returned spoken replies, with first audio after 0.5 to 3.1 s (under 1 s for most turns); a follow-up question was answered from the conversation history; a spoken sentence with a name, zip code and order number was transcribed exactly at 24 kHz PCM, 16 kHz PCM and 8 kHz μ-law; a client tool was called and its result used, with no backend, with GLM-5.3-Fast and with GLM-5.3; response.cancel stopped a reply mid-audio; and custom instructions and a voice change were applied.

# **Known issues**

* **Questions transcribed as answers.** In several tries, "What is the capital of Japan?" was transcribed as "The capital of Japan is Tokyo.", and the agent replied to that text. The same audio was transcribed correctly on other tries, and other questions were always transcribed correctly.  
* **Requests the backend has no tool for.** With the backend on and no matching client tool, the agent can say it is checking (for example, "Checking the weather in Paris.") and then stop without an answer.  
* **Cold start.** The first session after 15 idle minutes waits for the models to start. Allow up to 20 minutes.

