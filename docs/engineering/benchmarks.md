# Benchmark the Linux voice assistant

Use `make bench-list MODULE=voice` to find the production owner, expected behavior, metrics and command for a workload. Start a performance change with one question, such as “Does changing the frame processor reduce idle CPU while preserving every 80 ms frame?” Run the existing behavior test, collect a baseline for that case, make the change and repeat on the same machine. Include both report IDs, the paired difference and the product outcome in the review. [Workload catalog](../../benchmarks/voice.toml) · [Behavior test workflow](testing.md)

## Workloads

| Case | Product outcome required for a measurement | Measurements |
| --- | --- | --- |
| `voice.startup` | The Rust release terminal extracts its embedded Python worker, loads the detector and speech services, receives the first input frame and exits cleanly. | Time from process launch until all three ready signals, group peak memory and installed size. |
| `voice.idle` | Ten minutes of silence produce zero activations. The reference wake call then activates exactly once. Capture keeps pace with the sample clock. | Steady-listening memory, mean busy CPU cores, gaps between frames, gaps over 160 ms and lost frames. |
| `voice.turn` | A spoken request creates one calendar entry for the recognized speaker and plays one reply. Replaying the same routed request keeps its original row ID and dispatches no second action. | Peak turn memory and milliseconds from end of speech to transcription, route decision, SQLite commit and first output. |
| `voice.soak` | For at least 30 minutes, alternate interrupting a reply with Space and completing the next turn. Check the calendar row, return to listening and close the terminal and its children. | Interruption latency, frame gaps, lost frames, peak memory and change in memory from the start of the active workload. |

The harness drives the production terminal through a pseudoterminal. The Linux `legacy` pipeline runs the public wake classifier, frame conversion, Silero VAD, turn coordination, tool validation, speaker authorization and SQLite. The fixture supplies repeatable external STT, router, writer, identity and TTS responses. The harness instruments the worker's calendar service to time dispatch and commit around the real operation. Smart Turn is included in the installation footprint. The selected legacy recognizer uses Silero for endpointing. The calendar database, profile and output files live in a disposable installation. [Worker composition](../../scripts/bench-worker.py) · [Workload assertions](../../scripts/benchkit/workloads.py)

## Run a workload

Use a 64-bit Linux checkout with Python 3.11 or 3.12, the project's Rust toolchain and native audio libraries. Setup downloads dependencies and models. The workload itself runs offline, using public settings and synthetic PCM. An existing development installation can start at the second command. [Linux installation](../guides/installation.md#install-prerequisites-and-the-worker)

```sh
bash scripts/setup.sh
.venv/bin/python scripts/download-models.py --test-model
make bench-build
make bench-list MODULE=voice
make bench CASE=voice.turn PROFILE=smoke
```

For a board without Cargo, prepare the executable on a build machine with the ARM64 Rust target and linker installed. `make bench-build TARGET=aarch64-unknown-linux-gnu DEST=.runtime/arm64` exports `xupon` and `release.json` together. Copy the two files to the target alongside the same public checkout, models and ARM64 Python runtime. Run `make bench CASE=voice.turn PROFILE=pi3bplus BENCH_RELEASE=.runtime/arm64/release.json` there. The collector verifies the executable's digest and attributes it to the source revision recorded on the build machine. For paired prebuilt measurements set both `BASE_RELEASE` and `CANDIDATE_RELEASE` to their respective manifests. Each checkout also supplies the public configuration templates for its revision.

| Profile | Where to run | Purpose |
| --- | --- | --- |
| `smoke` | Linux workstation or hosted ARM64 CI | Check the functional path quickly. Idle uses three seconds and soak uses one interrupted and one completed turn. |
| `local` | Linux development machine | Run the full workload and compare local changes. This is the default. |
| `pi3bplus` | Physical Raspberry Pi 3 Model B+, 64-bit Linux | Measure the complete workload on the 1 GB reference machine. |
| `pi3bplus-384` | Same Pi in a fresh delegated cgroup | Set the application limit to 384 MiB with zero swap and verify both limits. This explores the memory available to an app on a smaller installation. A 512 MB board still needs its own hardware trial. |

Use a quiet machine with consistent cooling, power supply, governor and background services. Use a normal user login with cgroup v2 and CPU and memory controller delegation. The launcher creates a transient `systemd --user` scope. Its application leaf contains the terminal and descendants from the first exec. A sibling leaf contains the collector and acoustic stimulus. A workstation or CI container without delegation can still exercise the smoke behavior. The report records unavailable counters. [Raspberry Pi 3 B+ specifications](https://www.raspberrypi.com/products/raspberry-pi-3-model-b-plus/) · [Linux cgroup v2](https://docs.kernel.org/admin-guide/cgroup-v2.html) · [Controlling noise in benchmarks](https://pyperf.readthedocs.io/en/latest/system.html)

```sh
make bench CASE=voice.idle PROFILE=pi3bplus
make bench CASE=voice.turn PROFILE=pi3bplus-384
make bench CASE=voice.soak PROFILE=pi3bplus
```

`STARTUP=repeat` measures an ordinary launch after Cargo has verified the release build. For a first start after reboot, prepare dependencies, models and `make bench-build` on a clean revision before rebooting. On the next boot, run `make bench CASE=voice.startup PROFILE=pi3bplus STARTUP=post-reboot` before launching Xupon. The collector reads the saved binary and records a per-user boot marker. Report checksums are calculated after measurement. Use separate boots for repeated first-start trials.

### Replay and physical audio

`AUDIO=replay` clocks mono PCM at 16 kHz through the microphone boundary and advances the reply WAV on a software clock. The checked-in clips say “Hey Jarvis” and “Schedule a benchmark appointment for January eighth.” They were generated with eSpeak NG 1.51, voice `en-us`, speed 155, then resampled from 22,050 Hz using SciPy `resample_poly` with factors 320 and 441. The resulting PCM is clipped to signed little-endian 16-bit samples. The fixture hashes are verified for every run. [Public fixture files](../../benchmarks/fixtures) · [Expected hashes](../../scripts/benchkit/catalog.py)

For a physical trial, select the intended default input and output, place the speaker within range of the microphone and keep gain and placement fixed across revisions. The collector plays the same reference through the speaker. Xupon records through its actual microphone and plays its reply on the system output. A silence trial needs a quiet room. Start with `make bench CASE=voice.turn PROFILE=smoke AUDIO=physical`. Use `PROFILE=pi3bplus AUDIO=physical` for reference evidence. Record the fixture placement with the run IDs. Output timestamps measure software submission or drain. Measuring sound reaching a listener requires an external synchronized recording.

## Resource budgets

The initial targets for the terminal, worker and children are **256 MiB during steady listening** and **384 MiB peak across a turn**. The kernel charges application memory, including charged file pages, to the application cgroup. The collector samples memory, swap, CPU time, host available memory, frequency and temperature at about 250 ms intervals. It records firmware power and thermal flags on the Pi at startup, periodically and at shutdown. A current throttle or newly latched event makes the run inconclusive. [Kernel memory accounting](https://docs.kernel.org/admin-guide/cgroup-v2.html) · [Raspberry Pi firmware diagnostics](https://www.raspberrypi.com/documentation/computers/os.html#vcgencmd)

A resettable `memory.peak` file descriptor measures the exact phase high-water mark. On older kernels the sampled maximum supplies a lower bound and the lifetime kernel peak supplies an upper bound. A budget between those bounds stays unmeasured. Latency uses the shared monotonic clock. A gap above two 80 ms frame periods counts as late. A missing frame, failed product assertion, OOM or surviving product process fails the workload.

Read `/sys/fs/cgroup/cgroup.controllers` on the target to check available controllers. Some Pi installations expose CPU accounting while omitting memory. The ordinary board profile still exercises the product and records phase timings. Where process membership is available it also samples proportional resident memory across the application processes as `sampled_pss_mib`. This diagnostic excludes some kernel-charged memory, so the memory budget stays unmeasured. The 384 MiB stress profile requires the kernel to apply both limits.

Each run writes `report.json` and `summary.txt` to a unique directory below `logs/benchmarks/`. Set `OUTPUT` to choose another parent. The report includes raw metrics with units defined in the catalog, timestamped counters, numeric events, app limits, OS, board, kernel, affinity, governor, dependency versions, model and fixture hashes, revision and binary digest. Disk usage is allocated KiB for the release executable, the active virtual environment and the public model set. A development virtual environment includes its development tools in that total. The report contains numeric observations and no household recordings or transcripts. [Report schema](../../benchmarks/report.schema.json)

| Result | Meaning for the review |
| --- | --- |
| `measured` | The product behavior passed and the required counters are available. The summary gives the observed budget outcome. |
| `inconclusive` | Inspect `issues` for missing counters, conflicting bounds, thermal limits or the wrong platform. Preserve the partial data. A functional smoke can pass CI when only host counters are unavailable. |
| `failed` | Inspect the last observed phase, OOM counter and remaining processes. Reproduce the behavior failure before interpreting timings. |

### First physical turn

An isolated replay on a Raspberry Pi 3 B+ Rev 1.4 (64-bit Linux 6.18.50, Python 3.12.16) reached the first frame in 31.69 s. It activated once, committed one calendar event, drained the reply and replayed the request with one total tool dispatch. Two input overruns discarded 38,080 samples, equivalent to 2.38 s of audio. The run therefore **failed**. Lost-frame reporting rounds each overrun up to an 80 ms frame, giving 30 lost frames.

The highest sampled application PSS was 214.69 MiB. The kernel exposed CPU accounting and omitted the memory controller, so the 384 MiB turn budget remains unverified. Firmware readings stayed clear during this trial. The raw report ID is `63f53d009c3042d89c72b3ca64427845`. This single working-tree measurement is diagnostic evidence and is ineligible for calibration.

### Capture reset on the Pi 3 B+

The same offline turn on the same board reproduced the failure with 32 lost frames (39,040 samples). In a separate diagnostic run, the initial device connection and the accepted wake each triggered a synchronous openWakeWord reset. They occupied the capture thread for 2.78 s and 2.76 s respectively. Both input overruns occurred on the next read. The PortAudio queue holds 128 blocks of 20 ms, or 2.56 s. The second stall also encountered audio still waiting in the queue. Baseline report `b00756b159754733acbeace209d84c9a`, instrumented report `40675c7790394aa0a8019257c0f9c1cc`.

The adapter now saves the model's temporal buffers immediately after the startup warm-up. Each live reset restores the saved state. The queue capacity, threshold, reference audio and replay clock are unchanged. The regression test checks repeated resets against the original score for every frame of the public wake recording. [Detector reset test](../../tests/backend/wake/integration/test_detector_reset.py)

| Corrected replay report | Lost 80 ms frames | Highest sampled application PSS | End of speech to reply playback |
| --- | ---: | ---: | ---: |
| `fe5a8c825b5e462c90b71b74a5f8f6f8` | 0 | 192.67 MiB | 891 ms |
| `b020065784a14f72ba27155135cab063` | 0 | 192.18 MiB | 815 ms |
| `ccf161efea8a4a04b5063a360228f6c2` | 0 | 188.98 MiB | 892 ms |

All three runs passed the turn behavior, including one calendar write, completed playback and one total dispatch after retry. They used software-paced audio on the physical board. The kernel booted with `cgroup_disable=memory`, leaving the 384 MiB budget unmeasured. Rerun `voice.turn` under `pi3bplus-384` after the memory controller is available. These working-tree runs establish the outcome for the short replay only.

## Evaluate request behavior

Run the same English and Brazilian Portuguese dialogue fixtures through classified routing and the request orchestrator. Both variants use a disposable SQLite installation and simulated public lookup, weather and device operations. The reference transcript stays the same across variants. The corpus covers pronoun resolution, missing information, an instruction to stop searching, confirmation and a lookup whose first result is empty. [Evaluation driver](../../scripts/evaluate-requests.py) · [Dialogue fixtures](../../tests/fixtures/request-dialogues.json)

```sh
.venv/bin/python scripts/evaluate-requests.py
.venv/bin/python scripts/evaluate-requests.py --language pt --max-replans 0
```

Run with `--live` to evaluate the configured intent and reply models on the same synthetic questions. The tool results still come from fixtures. Each output line contains paired per-turn observations for one language. Include both the report and model settings when making a quality or latency comparison.

Task success checks the expected reply evidence, interaction type and tool calls. Goal accuracy checks the structured goal category and expected terms when the architecture produces that data. Clarification metrics count extra and missing clarification or confirmation. The tool metric checks the expected number of distinct calls and required subject. Policy violations count dispatches forbidden for that turn. Replanning success counts scenarios recovered with an alternate strategy. Total latency spans accepted text through the last response fragment and excludes speech recognition and synthesis. Token totals contain only provider-reported numeric counts. The offline run exercises workflow behavior and leaves model token counts unset.

## Comparing revisions

Use one harness checkout, one virtual environment and the same model files for both application revisions. Prepare a clean baseline and candidate checkout, for example with `git worktree add --detach ../xupon-base <base-commit>` and a second worktree at `../xupon-candidate`. Keep the three checkouts fixed during collection. Choose the case affected by the change and give each series its own output directory.

```sh
export CASE=voice.turn PROFILE=pi3bplus AUDIO=replay
export BASE_TREE=../xupon-base CANDIDATE_TREE=../xupon-candidate
mkdir -p logs/benchmarks
series=$(mktemp -d "$PWD/logs/benchmarks/series.XXXXXXXX")

CANDIDATE_TREE="$BASE_TREE" make bench-pair PAIRS=10 OUTPUT="$series/aa"
set -- "$series"/aa/pairs-*
make bench-calibrate BASE="$1/base" CANDIDATE="$1/candidate" OUTPUT="$series/calibration"
set -- "$series"/calibration/*/calibration.json
calibration=$1

make bench-pair PAIRS=3 OUTPUT="$series/ab"
set -- "$series"/ab/pairs-*
export BASE="$1/base" CANDIDATE="$1/candidate" CALIBRATION="$calibration"
make bench-compare OUTPUT="$series/analysis"
```

The driver alternates A/B and B/A. Calibration takes at least ten pairs **of the same baseline binary**. Its per-metric noise allowance is the largest absolute paired difference observed. The A/B comparison reports the median paired difference in native units, plus the contributing run IDs. A positive difference means more time, memory, CPU, disk or missed timing. A p95 is available from 100 observations onward. The frame-gap comparison uses p95 when both reports have enough frames. Short series retain their median and observed maximum.

Comparisons start in advisory mode. If a candidate exceeds calibrated noise, collect another independent A/B series using both of the original revisions. Retain the raw report directories alongside the calibration manifest, which references them by relative path. Attach the series directory to a performance review so another contributor can reproduce the verdict. Once calibrated on the reference Pi, a release operator can opt in to enforcement.

```sh
make bench-pair PAIRS=3 OUTPUT="$series/confirm"
set -- "$series"/confirm/pairs-*
make bench-compare CONFIRM_BASE="$1/base" CONFIRM_CANDIDATE="$1/candidate" \
  ENFORCE=1 OUTPUT="$series/decision"
```

Enforcement requires a matching reference board, clean builds and valid calibration. A previously met memory budget crossed by the candidate blocks promotion. An above-noise regression requires fresh confirmation and blocks if reproduced. Reused reports, missing required counters, mixed builds and mismatched workloads or environments cannot qualify a release. Capture separate series for replay, physical audio, restricted memory and post-reboot starts.

Pre-commit validates catalog entries, fixture hashes and the report format. The hosted ARM64 pull-request job runs the offline turn and saves its diagnostics. Physical-board measurements are operator-run on trusted revisions. An agent needs the owner's explicit permission for SSH access to a private board. [Git hooks](../../lefthook.yml) · [Hosted benchmark workflow](../../.github/workflows/benchmarks.yml) · [GitHub-hosted runner platforms](https://docs.github.com/en/actions/reference/runners/github-hosted-runners)
