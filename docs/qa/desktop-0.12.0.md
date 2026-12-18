# Desktop first-run audit · December 18, 2026

These observations use the [public 0.12.0 installers](https://github.com/localune/localune/releases/tag/v0.12.0).
The two Ubuntu tests cover different parts of the installation. Their times cannot be added
to predict how long another machine will take.

## Installation

| Environment | Result from download start | Still untested in this run |
| --- | --- | --- |
| Clean Ubuntu 24.04 x86-64 KVM guest | DEB downloaded in 14 s. Package verification and installation with dependencies, then a healthy API at 140 s. The first CSV inspection and file readback finished at 145 s. | Physical GPU, graphical first launch and the desktop login refresh after joining the Docker group. The guest used a new group session and console launch. |
| [Clean Windows Server 2025 runner](https://github.com/localune/localune/actions/runs/50295703535) | Download and checksum at 13.6 s. Setup exited successfully at 21.9 s. Confirmed version, installed files, WSL archive, registry and Start menu shortcut. | Interactive Windows 10/11 setup, reboot, WSL boot, GPU access, onboarding and image generation. The installer is unsigned. |

The Ubuntu guest also exercised account setup, chat storage, personal memory and Library.
This does not qualify language model generation in a CPU-only VM.

## First image on Ubuntu

The separate GPU test used two RTX 3060 cards with 12 GiB each and 32 GiB of RAM.
It started with an empty desktop data location. Docker, drivers and the image engine
were already on the host. The test unpacked the checksum-verified DEB into an isolated
directory and started its packaged launcher on a private port.

1. Create a local account and open **Models → Quick setup → Images**.
2. Review the hardware, storage and component licenses. This station displayed a 13.11 GiB
   download estimate and 13.37 GiB required space. The estimate includes components
   that may already be available.
3. After setup, open **Images**. Use “A blue ceramic mug beside a red apple in morning light.”
   Leave the Qwen Image 2.1 Q4_K_M defaults at 832 × 1216, 35 steps and CFG 5.
4. Choose **Queue generate**. Check the completed run and download its output artifact.

An initial isolated run took 918 s for model setup and 178 s for image generation.
The resulting PNG showed both requested objects. The benchmark excludes manual pauses
between setup and submission.

A second run timed the entire path from the start of the DEB download through the
first successful PNG retrieval. A fresh account was ready after 51 s. Model setup
ran for 22 min 21 s. Generation took 2 min 55 s. **Total elapsed time was 26 min
11 s.** The browser monitor restarted during the model download. The same setup job
continued on the station, and the timer kept running. Other tests ran concurrently.
The two samples illustrate how much the initial download can vary.

## Ubuntu upgrade from 0.10.0

Installing the new DEB over a populated 0.10.0 desktop updated the system package.
The launcher followed the existing verified receipt and the API still reported 0.10.0.
The previous client also expects the former GitHub repository. **Keep the old installation
and data intact.** A new package alone is insufficient in this case.

In the disposable guest, a separately invoked native migration transaction verified its
backup and preserved the account, conversation, run and artifact identities. Database
integrity, the active version and two 0.12.0 starts were checked. This diagnostic handoff
is not part of the published installer.

Before recommending this upgrade broadly, qualify a supported handoff with administrator
approval, idle and dispatch checks, a verified backup and interruption recovery. Retest
from a populated 0.10.0 desktop. The new launcher warning only applies to future builds.
