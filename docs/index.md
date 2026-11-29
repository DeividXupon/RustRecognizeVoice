# Xupon documentation

To try Xupon immediately, [open the terminal demo](../README.md#try-the-demo). For spoken interaction, choose your installation guide below.

## Install and use Xupon

| Goal | English | Português |
| --- | --- | --- |
| Install voice support and choose a pipeline | [Installation](guides/installation.md) | [Instalação](pt-BR/installation.md) |
| Connect transcription, the language models and speech output | [Provider setup](guides/providers.md) | [Configurar provedores](pt-BR/providers.md) |
| Use the calendar, reminders, weather and optional services | [Features](guides/features.md) | [Calendário, perfis e clima](pt-BR/features.md) · [Pesquisa na web](pt-BR/integrations.md) |
| Operate the terminal and follow a conversation | [Modes and controls](reference/controls.md) | [Conversar com o Xupon](pt-BR/voice.md) · [Voz e avisos](pt-BR/audio.md) |
| Look up an environment setting or local profile | [Configuration reference](reference/configuration.md) | [Configuração da instalação](pt-BR/installation.md) |
| Diagnose the microphone, Windows host or Linux audio | [Troubleshooting](guides/troubleshooting.md) | [Diagnóstico de áudio](pt-BR/troubleshooting.md) |
| Train and evaluate the wake-word classifier | [Wake-word model](wake-word.md) | [Treinar o detector](treinamento.md) |

## Develop Xupon

Start with the [development instructions and checks](../AGENTS.md) or the [architecture map](architecture.md). Each guide below links to the code and tests for its area.

- [Find and run a behavior test](engineering/testing.md) links product evidence, owners, tests and reproduction commands.
- [Test real providers and devices](engineering/live-tests.md) lists network contracts, CI credentials and local hardware trials.
- [Benchmark the Linux assistant](engineering/benchmarks.md) covers the offline voice workloads, Raspberry Pi resource budgets and comparisons between revisions.
- [Replace a provider](engineering/providers.md) covers the STT, router, writer and TTS contracts.
- [Write and validate a commit](engineering/commits.md) covers message syntax, atomic scope, agent staging and performance evidence.
- [Change a voice turn](engineering/voice-interaction.md) covers capture, cancellation, memory, playback and latency measurements.
- [Change intent routing](engineering/intent-routing.md) covers tool selection, resumable requests and the bilingual evaluation.
- [Change the frontend or worker protocol](engineering/frontend-worker.md) covers terminal commands, native audio packets and packaging.
- [Manage installation storage](engineering/storage.md) covers SQLite records, settings, diagnostics and upgrades.
- [Evaluate a wake policy change](wake-word.md#what-the-evaluation-measured) gives false-activation and missed-call measurements and the limits of the training evidence.
