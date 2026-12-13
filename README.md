<div align="center">

# ✳ AI Station

### Your own AI. Made simple. No platform censorship.

Chat, images, video, voices, music and agents — on your own computer.

**[Download 0.11.0](https://github.com/jahu/ai-station/releases/tag/v0.11.0)** · **[See it in action](https://ai-station.dev/)** · [Installation guide](https://ai-station.dev/install/) · [Release notes](docs/releases/0.11.0.md)

Linux & Windows · Local inference · Cloud optional · [Free for noncommercial use](LICENSE)

![AI Station: conversations, media creation and your Library](docs/media/station-tour.gif)

</div>

AI Station brings local AI into one app. Ask a question, drop in an image, make a
film or describe a recurring job. Start in the conversation; open a dedicated
workspace when you want more control.

You don't need to assemble separate model servers and creative tools. Guided
setup checks your hardware and helps you install compatible models. Your files,
conversations and generated work stay on your machine. Local generation has no
AI Station subscription or per-token fee.

This is an early release. **We need testers and honest feedback**, especially on
installation and everyday use. [Tell us what worked, what broke or what was confusing.](https://github.com/jahu/ai-station/issues/new)

## Get started

| Your computer        | Official installer                                                                                                       |
| -------------------- | ------------------------------------------------------------------------------------------------------------------------ |
| Windows 10 / 11, x64 | [Download Setup.exe](https://github.com/jahu/ai-station/releases/download/v0.11.0/AI-Station-0.11.0-windows-x64-Setup.exe) |
| Ubuntu 24.04, x86-64 | [Download .deb](https://github.com/jahu/ai-station/releases/download/v0.11.0/AI-Station-0.11.0-linux-amd64.deb)            |

1. Install and open AI Station.
2. Create your account and follow guided setup. Review model sizes and licenses
   before downloading.
3. Open the conversation and describe what you want to do.

The app bundles Python and its application components. Windows setup prepares its
own WSL2 environment; Docker Desktop and a separate Ubuntu installation are not
needed. Windows 10 requires 21H2/22H2 with KB5020030 or a newer cumulative update.

**Before installing:** Windows packages are currently unsigned. Use the official
assets and `SHA256SUMS`; don't disable Windows security. Linux NVIDIA media has
real GPU qualification; physical Windows GPU testing is still pending. macOS is
not supported yet. Models need additional disk space, and available features depend
on your hardware. [Full installation steps and requirements →](https://ai-station.dev/install/)

Already using the desktop app? Open **Settings → Updates → Update and restart**.
Version 0.4 and older need a one-time installation of the newer desktop client.

## New in 0.11.0 · Avatar profiles and full-length podcasts

Attach a portrait and a voice sample in Chat, then paste a public video link
into the same message. For example, try this with one of your own Shorts.

> Take the first 30 seconds of this YouTube Short [link]. Have the person in
> my photo explain the same idea in their own words, using my voice sample.
> Keep the original language.

Chat transcribes the speech, rewrites it, checks the meaning and animates
the portrait. The finished MP4 appears in the conversation and your Library.
You can also ask for a different language or attach an MP4, MOV or WebM.
For links, enable web access. If the platform requires sign-in, attach the file.

Use a local Chat model with Whisper, Fish S2 Pro and a ready avatar engine.
Choose **Quality · Wan 20** for expressive motion or **Fast · Sonic 12** for
quicker previews. Rendering can take hours. Check wording and pronunciation
before sharing.

For audio only, use **Add podcast** for an MP3 or MP4, or paste a public
recording link with Web enabled. Select a separate voice sample and ask Chat
to retell the complete episode in fresh words. The [podcast workflow](docs/podcasts.md)
exports a single MP3 and accepts recordings up to four hours and 4 GiB.

[Avatar setup and limits](docs/avatars.md#retell-a-short-video-in-chat) · [Release notes](docs/releases/0.11.0.md) · [Set up Hermes Agent](docs/managed-inference.md#hermes-agent)

## What can I do with it?

**Optional [personal memory](docs/memory.md)** learns useful
details from conversations and recalls them in new chats. Review, correct or
forget saved context at any time. Extraction and semantic indexing run locally;
automatic learning is off until you enable it.

| Workspace                    | Use it for                                                                                                                                                          |
| ---------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Chat and research**        | Pick a local LLM, attach files, search the web and read pages. Follow up in the same conversation.                                                                  |
| **Create and edit images**   | Generate an image, edit it using reference images, or upscale a result. Choose compatible models, including uncensored weights.                                     |
| **Make videos and avatars**  | Animate a still image, create scenes from text, add generated sound, or turn a portrait and recording into a speaking presenter.                                    |
| **Make audio and music**     | Generate speech, use a reference voice, transcribe recordings and create instrumental or vocal tracks.                                                              |
| **Produce a finished film**  | Creative Studio brings shots, narration, music and captions into an editable storyboard and MP4 export, with reusable brand identities.                             |
| **Create agents**            | Describe a job and schedule. Review the proposed tools and permissions, then enable it. Agents can research, create media, analyze files and run scoped local code. |
| **Keep and reuse your work** | Find results in your private Library, reuse them as inputs, download them, or delete them through Trash or permanent deletion.                                      |

**Why AI Station?** The focus is making local AI usable as one product. Conversation,
creative tools, models and recurring jobs share the same workspace and history.
You can inspect what ran, stop it and keep its results. Existing compatible local
services can stay in place. [How it fits alongside other tools →](docs/alternatives.md)

### Your local AI capabilities, available to external agents

The optional MCP server lets external assistants use your AI Station
conversation, media tools and Library over one authenticated endpoint. Enable it
under **Settings → Integrations → MCP Server** and issue a scoped credential.
AI Station queues the work and keeps it visible in its normal history. The guide
includes Hermes Agent, Codex, Claude Code and generic client setup, with the
current qualification status. [Connect an MCP client →](docs/mcp.md)

Through **Managed inference**, OpenAI-compatible clients can use an installed
model under a stable alias. AI Station loads it as needed and coordinates its
resources with image, audio and video work. Use the same station from a private
Hermes Agent profile for both local inference and MCP tools.
[Connect through the inference gateway →](docs/managed-inference.md)

## Live: a different face, a different voice

Choose a portrait and a short voice recording in **Live**, then start your browser
camera and microphone. AI Station transforms the preview locally; it keeps the
same references throughout the session and stops capture when you leave the page.
Live camera frames and microphone samples are not recorded by default.

Choose **Face swap** to keep your camera scene, or **Animated portrait** to drive
the reference portrait with your expressions and head motion, keeping its hair
and appearance. The optional portrait extension reuses the prepared Live runtime;
start facing the camera with a relaxed expression to calibrate motion.

An administrator prepares the optional runtime from the Live page, with reviewed
sizes and component licenses. The first qualified profile uses Linux and NVIDIA
GPUs with compute capability 7.5 or newer: one GPU per enabled medium, at least
4 GiB VRAM each and 16 GiB system RAM. Face and voice together currently require
two compatible GPUs. Use localhost or your private HTTPS address for camera/mic
permissions; ordinary HTTP LAN access cannot provide browser capture.

This experimental Linux feature runs locally. On two RTX 3060 12 GB cards,
Face swap with voice reached about **10 fps** and Animated portrait with voice
about **5 fps**; the portrait engine alone measured **6.7 fps**. These are real
model tests with synthetic browser capture, separately from the owner’s hands-on
feedback. OBS/Zoom virtual-device export is not included.
[Implementation and measured qualification →](docs/plans/live-identity.md)

![Live Animated portrait with Morgan Freeman and the synthetic webcam participant visible in Show local input](website/assets/live.png)

*Actual local-model preview. The inset is a fictional, AI-generated webcam
participant; the main view animates a public-domain Morgan Freeman portrait.
Synthetic demonstration, not authentic footage or an endorsement.*

## Made locally

These examples were created in AI Station on an i7-6900K workstation with
32 GB RAM and two RTX 3060 12 GB cards. They come from a separate demo account.

<p align="center">
  <a href="website/assets/showcase/maya-original.webp"><img src="website/assets/showcase/maya-original.webp" width="270" alt="Before: a fictional presenter generated locally, wearing a navy blazer" /></a>
  <a href="website/assets/showcase/maya-edited.webp"><img src="website/assets/showcase/maya-edited.webp" width="270" alt="After: the presenter in an emerald blazer with a gold brooch" /></a>
</p>

**Generate, then edit.** Qwen created the portrait; LUSTIFY changed the outfit.
[Original prompt](website/assets/showcase/portrait-workspace.webp) · [Edit settings](website/assets/showcase/edit-workspace.webp)

[![A locally generated coastal scene, animated with Wan and given its own soundscape](website/assets/showcase/coastal-original.webp)](https://ai-station.dev/#showcase)

| Try the examples                                          | What you'll see or hear                                                       |
| --------------------------------------------------------- | ----------------------------------------------------------------------------- |
| [Film with sound](https://ai-station.dev/#showcase)       | A generated photograph animated with Wan, with a local MMAudio soundscape.    |
| [Text to video](https://ai-station.dev/#text-to-video)    | An eight-second coastal film with sound, made from a written description.     |
| [Speaking avatar](https://ai-station.dev/#workflow-title) | A fictional studio presenter created and animated in one conversation.        |
| [Music](https://ai-station.dev/#music-title)              | Two original 45-second tracks: a cinematic instrumental and English synthpop. |
| [Agents](https://ai-station.dev/#agents-showcase)         | Agent ideas and a recorded market-research example with its report and chart. |

The website also has English speech samples and clearly labeled synthetic voice
impressions. These are demonstrations, not endorsements or built-in celebrity
presets. Public media and its sources are recorded in [asset provenance](website/asset-provenance.json).
Direct publishing to social networks is still planned.

## Live face, portrait and voice

**Live face, portrait and voice transformation — on your own computer.**
Open **Live**, choose references, and start your camera and microphone.

- **Face swap:** change your face while keeping your camera scene.
- **Animated portrait:** bring a reference portrait to life with your expressions
  and head movement, including its hair and skin appearance.
- **Optional voice transformation:** keep one voice reference throughout the
  session, with local processing and explicit Start/Stop controls.

The optional runtime has guided setup. This first profile requires Linux and
compatible NVIDIA GPUs; face/portrait and voice together need two cards. Camera
and microphone use localhost or private HTTPS. No capture is saved by default.
[Release notes and exact test coverage →](docs/releases/0.8.0.md)

## Real hardware, real timings

Recorded on the workstation above. Two 12 GB cards are separate devices;
individual runtimes determine whether a job can use both.

| Workload         | Model and settings                                             | Measured time or speed      |
| ---------------- | -------------------------------------------------------------- | --------------------------- |
| Local chat       | RVN 27B Q4_K_M, llama.cpp, both GPUs, one 345-token completion | **16.9 generated tokens/s** |
| Image generation | LUSTIFY v10 Turbo Q4_0, 768×1024, 8 steps                      | **1 min 40 s**              |
| Continuous video | SVI Pro Q4, 832×480 or 480×832, 15 fps, one GPU, 10 seconds    | **About 1 h 46 min**        |
| Live portrait + voice | LivePortrait + SeedVC, two RTX 3060 12 GB, 512×512 preview | **About 5 fps** |
| Speaking avatar  | Sonic, 512×768, both GPUs, complete 40.08-second recording     | **2 h 27 min 18 s**         |

These are recorded runs, not speed promises. Historical image timings exclude the
new Edit inspection and review stages. Hardware, model, settings and job length
change the result. [Full measurements and methodology →](docs/benchmarks.md)

## Your models, your data

AI Station adds no platform content filter. Compatible uncensored models can
support adult/NSFW creation; each model still has its own capabilities, behavior
and license.

Local inference needs no cloud AI account. External providers are optional;
web search and downloads use the network. Private accounts separate conversations,
Library, memory and agents while sharing installed models and hardware.
[Private remote access](docs/private-network-access.md) supports using your station
from another device.

## Under the hood

A Docker control plane manages the interface, state and queue. A native user-level
Host Runner handles the GPUs, local processes and validated file access.
Work follows **Task → Run → Events → Artifacts**, with inspectable history.

```mermaid
flowchart TB
    User["Conversation and workspaces"] --> API
    subgraph Control["Docker control plane"]
        API["API"] --> Runs["Run engine · workers · scheduler"]
        Runs --> State["SQLite · events · memory · artifacts"]
    end
    Runs -->|"Typed API · private Unix socket"| Runner
    subgraph Host["Native Host Runner"]
        Runner["Permissions · paths · owned processes"]
        Runner --> LLM["Local LLM runtimes"]
        Runner --> Media["Image · video · audio runtimes"]
        Runner --> Tools["Scoped file · code · Git tools"]
    end
```

The control plane gets no privileged container, Docker socket or unrestricted
host mount. The Runner exposes typed operations. Existing external runtimes
retain their ownership. [Architecture](docs/architecture.md) · [Security](docs/security-model.md)

<details>
<summary>Develop or install from source</summary>

Linux prerequisites: Git, Python 3.12 with venv support, Docker Engine and Compose.
Configure existing model/runtime paths in `.env` as described in the setup guide.

```bash
git clone --branch master https://github.com/jahu/ai-station.git
cd ai-station
cp .env.example .env
./scripts/bootstrap.sh
./scripts/start.sh
```

Open **http://127.0.0.1:8765**. For development, use `./scripts/dev.sh`;
run `./scripts/check-all.sh` for verification. Normal tests use fake executors;
real integrations are opt-in. Feature PRs target `develop`.

[Setup and extension guide](docs/getting-started.md) · [Contributor guidance](AGENTS.md) · [Contributing](CONTRIBUTING.md)

</details>

## Help us improve it

Try it on your hardware. Report what you tried, what you expected and what
happened — bugs and confusing UX both matter. Please remove private files and
credentials from public reports.

[Report a bug or suggest an improvement](https://github.com/jahu/ai-station/issues/new) · [Operator QA checklist](docs/qa/README.md)

| Learn more          | Guides                                                                                                                                                                                |
| ------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Use your station    | [Chat](docs/local-chat.md) · [Models](docs/models.md) · [Library](docs/library.md) · [Memory](docs/memory.md)                                                                         |
| Create and automate | [Images](docs/image-workflows.md) · [Video](docs/video.md) · [Avatars](docs/avatars.md) · [Audio](docs/audio.md) · [Agents](docs/agents.md) · [Studio](docs/plans/creative-studio.md) |
| Run and maintain    | [Installation](docs/getting-started.md) · [Backups](docs/operations.md) · [Verification](docs/verification.md)                                                                        |

## License

Source-available under [PolyForm Noncommercial 1.0.0](LICENSE).
**Free for permitted noncommercial use; other commercial use requires a separate written license.**
Models and dependencies retain their own licenses.
[Commercial licensing](COMMERCIAL.md) · [Contribution terms](CONTRIBUTING.md) · [Notice](NOTICE)
