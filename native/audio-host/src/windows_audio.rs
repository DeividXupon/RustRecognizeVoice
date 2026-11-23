use crate::{
    dsp::EchoProcessor,
    protocol::{self, Command, Input, Output},
};
use anyhow::{Result, ensure};
use crossbeam_channel::Sender;
use serde_json::json;
use sonora_common_audio::push_resampler::PushResampler;
use std::{
    collections::VecDeque,
    mem::size_of,
    ptr, thread,
    time::{Duration, Instant},
};
use windows::{
    Win32::{
        Devices::FunctionDiscovery::PKEY_Device_FriendlyName,
        Foundation::{CloseHandle, HANDLE, PROPERTYKEY},
        Media::Audio::{Endpoints::IAudioEndpointVolume, *},
        System::{
            Com::{
                StructuredStorage::{PropVariantClear, PropVariantToStringAlloc},
                *,
            },
            Threading::{CreateEventW, WaitForMultipleObjects},
        },
    },
    core::{Interface, PCWSTR, PWSTR, implement},
};

#[implement(IMMNotificationClient)]
struct Notifications(Sender<()>);
impl IMMNotificationClient_Impl for Notifications_Impl {
    fn OnDefaultDeviceChanged(
        &self,
        _flow: EDataFlow,
        role: ERole,
        _id: &PCWSTR,
    ) -> windows::core::Result<()> {
        if role == eConsole {
            let _ = self.0.try_send(());
        }
        Ok(())
    }
    fn OnDeviceStateChanged(
        &self,
        _id: &PCWSTR,
        _state: DEVICE_STATE,
    ) -> windows::core::Result<()> {
        let _ = self.0.try_send(());
        Ok(())
    }
    fn OnDeviceAdded(&self, _id: &PCWSTR) -> windows::core::Result<()> {
        let _ = self.0.try_send(());
        Ok(())
    }
    fn OnDeviceRemoved(&self, _id: &PCWSTR) -> windows::core::Result<()> {
        let _ = self.0.try_send(());
        Ok(())
    }
    fn OnPropertyValueChanged(
        &self,
        _id: &PCWSTR,
        _key: &PROPERTYKEY,
    ) -> windows::core::Result<()> {
        Ok(())
    }
}
fn owned_string(value: PWSTR) -> Result<String> {
    let result = unsafe { value.to_string() };
    unsafe { CoTaskMemFree(Some(value.0.cast())) };
    Ok(result?)
}
fn device_id(device: &IMMDevice) -> Result<String> {
    owned_string(unsafe { device.GetId()? })
}
fn device_name(device: &IMMDevice) -> Result<String> {
    unsafe {
        let store = device.OpenPropertyStore(STGM_READ)?;
        let mut value = store.GetValue(&PKEY_Device_FriendlyName)?;
        let name = PropVariantToStringAlloc(&value);
        let _ = PropVariantClear(&mut value);
        owned_string(name?)
    }
}
#[derive(Clone, Copy)]
struct Format {
    rate: u32,
    channels: usize,
    bits: usize,
    float: bool,
    block: usize,
}
struct Stream {
    client: IAudioClient,
    event: HANDLE,
    format: Format,
    size: u32,
    raw: bool,
}
impl Stream {
    fn open(device: &IMMDevice, capture: bool, loopback: bool) -> Result<Self> {
        unsafe {
            let client: IAudioClient = device.Activate(CLSCTX_ALL, None)?;
            let mut raw = false;
            if capture
                && !loopback
                && let Ok(client2) = client.cast::<IAudioClient2>()
            {
                let properties = AudioClientProperties {
                    cbSize: size_of::<AudioClientProperties>() as u32,
                    bIsOffload: false.into(),
                    eCategory: AudioCategory_Other,
                    Options: AUDCLNT_STREAMOPTIONS_RAW,
                };
                raw = client2.SetClientProperties(&properties).is_ok();
            }
            let format_ptr = client.GetMixFormat()?;
            let base = *format_ptr;
            let float = if base.wFormatTag == 0xfffe {
                (*(format_ptr as *const WAVEFORMATEXTENSIBLE))
                    .SubFormat
                    .data1
                    == 3
            } else {
                base.wFormatTag == 3
            };
            let format = Format {
                rate: base.nSamplesPerSec,
                channels: base.nChannels as usize,
                bits: base.wBitsPerSample as usize,
                float,
                block: base.nBlockAlign as usize,
            };
            ensure!(
                format.rate.is_multiple_of(100) && (8000..=192000).contains(&format.rate),
                "Taxa do dispositivo não suportada: {}",
                format.rate
            );
            ensure!(
                format.channels > 0 && format.channels <= 8 && matches!(format.bits, 16 | 24 | 32),
                "Formato de áudio não suportado"
            );
            let flags = AUDCLNT_STREAMFLAGS_EVENTCALLBACK
                | if loopback {
                    AUDCLNT_STREAMFLAGS_LOOPBACK
                } else {
                    0
                };
            let result = client.Initialize(
                AUDCLNT_SHAREMODE_SHARED,
                flags,
                400_000,
                0,
                format_ptr,
                None,
            );
            CoTaskMemFree(Some(format_ptr.cast()));
            result?;
            let event = CreateEventW(None, false, false, None)?;
            if let Err(error) = client.SetEventHandle(event) {
                let _ = CloseHandle(event);
                return Err(error.into());
            }
            let size = client.GetBufferSize()?;
            Ok(Self {
                client,
                event,
                format,
                size,
                raw,
            })
        }
    }
}
impl Drop for Stream {
    fn drop(&mut self) {
        unsafe {
            let _ = self.client.Stop();
            let _ = CloseHandle(self.event);
        }
    }
}

struct Capture {
    stream: Stream,
    reader: IAudioCaptureClient,
    samples: VecDeque<f32>,
    qpc: u64,
    valid_timestamp: bool,
}
impl Capture {
    fn new(device: &IMMDevice, loopback: bool) -> Result<Self> {
        let stream = Stream::open(device, true, loopback)?;
        let reader = unsafe { stream.client.GetService()? };
        Ok(Self {
            stream,
            reader,
            samples: VecDeque::new(),
            qpc: 0,
            valid_timestamp: false,
        })
    }
    fn poll(&mut self) -> Result<bool> {
        let mut gap = false;
        unsafe {
            while self.reader.GetNextPacketSize()? > 0 {
                let (mut data, mut frames, mut flags, mut position, mut qpc) =
                    (ptr::null_mut(), 0, 0, 0, 0);
                self.reader.GetBuffer(
                    &mut data,
                    &mut frames,
                    &mut flags,
                    Some(&mut position),
                    Some(&mut qpc),
                )?;
                let format = self.stream.format;
                if flags & AUDCLNT_BUFFERFLAGS_DATA_DISCONTINUITY.0 as u32 != 0 {
                    gap = true;
                    self.samples.clear();
                }
                if self.samples.is_empty() {
                    self.qpc = qpc;
                }
                self.valid_timestamp = flags & AUDCLNT_BUFFERFLAGS_TIMESTAMP_ERROR.0 as u32 == 0;
                for frame in 0..frames as usize {
                    let mut mono = 0.0f32;
                    if flags & AUDCLNT_BUFFERFLAGS_SILENT.0 as u32 == 0 {
                        for channel in 0..format.channels {
                            let sample = data.add(frame * format.block + channel * format.bits / 8);
                            mono += match (format.float, format.bits) {
                                (true, 32) => ptr::read_unaligned(sample.cast::<f32>()),
                                (_, 16) => {
                                    ptr::read_unaligned(sample.cast::<i16>()) as f32 / 32768.0
                                }
                                (_, 24) => {
                                    let v = (*sample as i32)
                                        | ((*sample.add(1) as i32) << 8)
                                        | ((*sample.add(2) as i32) << 16);
                                    ((v << 8) >> 8) as f32 / 8388608.0
                                }
                                (_, 32) => {
                                    ptr::read_unaligned(sample.cast::<i32>()) as f32 / 2147483648.0
                                }
                                _ => 0.0,
                            };
                        }
                    }
                    self.samples
                        .push_back((mono / format.channels as f32).clamp(-1.0, 1.0));
                }
                self.reader.ReleaseBuffer(frames)?;
                ensure!(
                    self.samples.len() <= format.rate as usize,
                    "A captura acumulou atraso excessivo"
                );
            }
        }
        Ok(gap)
    }
    fn frame(&mut self) -> Option<(u64, Vec<f32>)> {
        let count = self.stream.format.rate as usize / 100;
        if self.samples.len() < count {
            return None;
        }
        let qpc = self.qpc;
        self.qpc += 100_000;
        Some((qpc, self.samples.drain(..count).collect()))
    }
}
struct Span {
    start: u64,
    end: u64,
    source_start: u64,
    source_frames: u64,
}
struct Turn {
    id: u64,
    pcm: VecDeque<f32>,
    received: u64,
    consumed: u64,
    played: u64,
    spans: VecDeque<Span>,
    finished: bool,
    started: bool,
    end_frame: Option<u64>,
    flush: bool,
    last_report: Instant,
}
struct Renderer {
    stream: Stream,
    writer: IAudioRenderClient,
    clock: IAudioClock,
    frequency: u64,
    volume: IAudioEndpointVolume,
    name: String,
    diagnostic_silence: bool,
    written: u64,
    turn: Option<Turn>,
    resampler: PushResampler<f32>,
}
impl Renderer {
    fn new(device: &IMMDevice, diagnostic_silence: bool) -> Result<Self> {
        let stream = Stream::open(device, false, false)?;
        let writer = unsafe { stream.client.GetService()? };
        let clock: IAudioClock = unsafe { stream.client.GetService()? };
        let frequency = unsafe { clock.GetFrequency()? };
        let volume = unsafe { device.Activate(CLSCTX_ALL, None)? };
        let resampler = PushResampler::new(240, stream.format.rate as usize / 100, 1);
        Ok(Self {
            stream,
            writer,
            clock,
            frequency,
            volume,
            name: device_name(device)?,
            diagnostic_silence,
            written: 0,
            turn: None,
            resampler,
        })
    }
    fn cancel(&mut self, out: &Output) -> Result<()> {
        if let Some(turn) = self.turn.take() {
            out.event(json!({"event":"cancelled","turn_id":turn.id,"played_frames":turn.played}));
        }
        unsafe {
            self.stream.client.Stop()?;
            self.stream.client.Reset()?;
            self.stream.client.Start()?;
        }
        self.written = 0;
        self.resampler = PushResampler::new(240, self.stream.format.rate as usize / 100, 1);
        Ok(())
    }
    fn begin(&mut self, id: u64, out: &Output) -> Result<()> {
        self.cancel(out)?;
        unsafe {
            if !self.diagnostic_silence
                && (self.volume.GetMute()?.as_bool()
                    || self.volume.GetMasterVolumeLevelScalar()? == 0.0)
            {
                out.event(json!({"event":"error","turn_id":id,"message":format!("Saída padrão do Windows está muda ou com volume zero: {}", self.name)}));
                return Ok(());
            }
        }
        self.turn = Some(Turn {
            id,
            pcm: VecDeque::new(),
            received: 0,
            consumed: 0,
            played: 0,
            spans: VecDeque::new(),
            finished: false,
            started: false,
            end_frame: None,
            flush: false,
            last_report: Instant::now(),
        });
        Ok(())
    }
    fn feed(&mut self, id: u64, pcm: Vec<i16>, out: &Output) {
        if let Some(turn) = self.turn.as_mut()
            && turn.id == id
            && !turn.finished
        {
            if turn.received - turn.played + pcm.len() as u64 > 72000 {
                out.event(
                    json!({"event":"error","turn_id":id,"message":"Fila de saída excedida."}),
                );
                self.turn = None;
                return;
            }
            turn.received += pcm.len() as u64;
            turn.pcm.extend(pcm.into_iter().map(|s| s as f32 / 32768.0));
        }
    }
    fn finish(&mut self, id: u64) {
        if let Some(turn) = self.turn.as_mut()
            && turn.id == id
        {
            turn.finished = true;
        }
    }
    fn poll(&mut self, out: &Output) -> Result<()> {
        let format = self.stream.format;
        let block = format.rate as usize / 100;
        unsafe {
            let mut position = 0;
            self.clock.GetPosition(&mut position, None)?;
            let played_device = position.saturating_mul(format.rate as u64) / self.frequency;
            if let Some(turn) = self.turn.as_mut() {
                while let Some(span) = turn.spans.front() {
                    if played_device <= span.start {
                        break;
                    }
                    let frames = ((played_device - span.start).min(span.end - span.start)
                        * span.source_frames
                        / (span.end - span.start))
                        .min(span.source_frames);
                    turn.played = turn.played.max(span.source_start + frames);
                    if played_device < span.end {
                        break;
                    }
                    turn.spans.pop_front();
                }
                if turn.played > 0 && !turn.started {
                    turn.started = true;
                    out.event(
                        json!({"event":"started","turn_id":turn.id,"played_frames":turn.played}),
                    );
                }
                if turn.started && turn.last_report.elapsed() >= Duration::from_millis(40) {
                    out.event(
                        json!({"event":"progress","turn_id":turn.id,"played_frames":turn.played}),
                    );
                    turn.last_report = Instant::now();
                }
                if turn.end_frame.is_some_and(|end| played_device >= end)
                    || (turn.finished && turn.received == 0)
                {
                    out.event(
                        json!({"event":"drained","turn_id":turn.id,"played_frames":turn.received}),
                    );
                    self.turn = None;
                }
            }
            let available = self.stream.size - self.stream.client.GetCurrentPadding()?;
            for _ in 0..available as usize / block {
                let mut source = [0.0f32; 240];
                let mut actual = 0;
                if let Some(turn) = self.turn.as_mut() {
                    if turn.pcm.len() >= 240 || turn.finished {
                        actual = turn.pcm.len().min(240);
                        for sample in source.iter_mut().take(actual) {
                            *sample = turn.pcm.pop_front().unwrap();
                        }
                    }
                    if actual > 0 {
                        turn.spans.push_back(Span {
                            start: self.written,
                            end: self.written + block as u64,
                            source_start: turn.consumed,
                            source_frames: actual as u64,
                        });
                        turn.consumed += actual as u64;
                        turn.flush = true;
                    } else if turn.finished && turn.pcm.is_empty() && turn.flush {
                        turn.end_frame = Some(self.written + block as u64);
                        turn.flush = false;
                    }
                }
                if self.diagnostic_silence {
                    source.fill(0.0);
                }
                let mut samples = vec![0.0f32; block];
                self.resampler.resample(&source, &mut samples);
                let data = self.writer.GetBuffer(block as u32)?;
                for (frame, sample) in samples.iter().enumerate() {
                    for channel in 0..format.channels {
                        let p = data.add(frame * format.block + channel * format.bits / 8);
                        let s = sample.clamp(-1.0, 1.0);
                        match (format.float, format.bits) {
                            (true, 32) => ptr::write_unaligned(p.cast::<f32>(), s),
                            (_, 16) => ptr::write_unaligned(p.cast::<i16>(), (s * 32767.0) as i16),
                            (_, 24) => {
                                let v = (s * 8388607.0) as i32;
                                *p = v as u8;
                                *p.add(1) = (v >> 8) as u8;
                                *p.add(2) = (v >> 16) as u8;
                            }
                            (_, 32) => {
                                ptr::write_unaligned(p.cast::<i32>(), (s * 2147483647.0) as i32)
                            }
                            _ => {}
                        }
                    }
                }
                self.writer.ReleaseBuffer(block as u32, 0)?;
                self.written += block as u64;
            }
        }
        Ok(())
    }
}
struct Session {
    input: Capture,
    reference: Capture,
    output: Renderer,
    aec: EchoProcessor,
    input_id: String,
    output_id: String,
    input_name: String,
    output_name: String,
    ref_count: usize,
    last_ref_qpc: u64,
    aec_ready: bool,
    sequence: u64,
}
impl Session {
    fn open(enumerator: &IMMDeviceEnumerator, diagnostic_silence: bool) -> Result<Self> {
        let input_device = unsafe { enumerator.GetDefaultAudioEndpoint(eCapture, eConsole)? };
        let output_device = unsafe { enumerator.GetDefaultAudioEndpoint(eRender, eConsole)? };
        let input = Capture::new(&input_device, false)?;
        let reference = Capture::new(&output_device, true)?;
        let output = Renderer::new(&output_device, diagnostic_silence)?;
        let aec = EchoProcessor::new(input.stream.format.rate, reference.stream.format.rate);
        let result = Self {
            input_id: device_id(&input_device)?,
            output_id: device_id(&output_device)?,
            input_name: device_name(&input_device)?,
            output_name: device_name(&output_device)?,
            input,
            reference,
            output,
            aec,
            ref_count: 0,
            last_ref_qpc: 0,
            aec_ready: false,
            sequence: 0,
        };
        unsafe {
            result.reference.stream.client.Start()?;
            result.input.stream.client.Start()?;
            result.output.stream.client.Start()?;
        }
        Ok(result)
    }
    fn poll(&mut self, out: &Output, generation: u64) -> Result<()> {
        self.output.poll(out)?;
        let ref_gap = self.reference.poll()?;
        let mic_gap = self.input.poll()?;
        if ref_gap || mic_gap {
            self.aec = EchoProcessor::new(
                self.input.stream.format.rate,
                self.reference.stream.format.rate,
            );
            self.ref_count = 0;
            self.aec_ready = false;
            out.event(json!({"event":"aec","ready":false}));
            if mic_gap {
                out.event(json!({"event":"capture_gap","message":"Descontinuidade do dispositivo de entrada.","discard_through_sequence":self.sequence}));
            }
        }
        while let Some((qpc, frame)) = self.reference.frame() {
            self.aec.render(&frame)?;
            self.last_ref_qpc = qpc;
            self.ref_count += 1;
        }
        let ready =
            self.ref_count >= 10 && self.reference.valid_timestamp && self.input.valid_timestamp;
        if ready != self.aec_ready {
            self.aec_ready = ready;
            out.event(json!({"event":"aec","ready":ready,"processor":"sonora-aec3-0.3.0","raw_capture":self.input.stream.raw}));
        }
        while let Some((qpc, frame)) = self.input.frame() {
            let delay = (qpc.saturating_sub(self.last_ref_qpc) / 10_000).min(500) as i32;
            let cleaned = self.aec.capture(&frame, delay)?;
            self.sequence += 1;
            if !out.capture(generation, self.sequence, qpc, &cleaned) {
                out.event(
                    json!({"event":"capture_gap","message":"Consumidor de captura atrasado.","discard_through_sequence":self.sequence}),
                );
            }
        }
        Ok(())
    }
    fn endpoints_changed(&self, e: &IMMDeviceEnumerator) -> bool {
        let current = || -> Result<(String, String)> {
            Ok((
                device_id(&unsafe { e.GetDefaultAudioEndpoint(eCapture, eConsole)? })?,
                device_id(&unsafe { e.GetDefaultAudioEndpoint(eRender, eConsole)? })?,
            ))
        };
        current().map_or(true, |(i, o)| i != self.input_id || o != self.output_id)
    }
}
pub fn run() -> Result<()> {
    let diagnostic_silence = match std::env::args().nth(1) {
        None => false,
        Some(arg) if arg == "--diagnostic-silence" => true,
        Some(_) => anyhow::bail!("Unknown audio-host argument"),
    };
    unsafe {
        CoInitializeEx(None, COINIT_MULTITHREADED).ok()?;
    }
    let enumerator: IMMDeviceEnumerator =
        unsafe { CoCreateInstance(&MMDeviceEnumerator, None, CLSCTX_ALL)? };
    let (change_tx, change_rx) = crossbeam_channel::bounded(8);
    let callback: IMMNotificationClient = Notifications(change_tx).into();
    unsafe {
        enumerator.RegisterEndpointNotificationCallback(&callback)?;
    }
    let (events_tx, events_rx) = crossbeam_channel::bounded(512);
    let (capture_tx, capture_rx) = crossbeam_channel::bounded(100);
    let out = Output {
        events: events_tx,
        capture: capture_tx,
    };
    thread::spawn(move || {
        if let Err(e) = protocol::write_output(std::io::stdout().lock(), events_rx, capture_rx) {
            eprintln!("IPC output: {e}");
            std::process::exit(0);
        }
    });
    let (input_tx, input_rx) = crossbeam_channel::bounded(64);
    let close_tx = input_tx.clone();
    thread::spawn(move || {
        if let Err(e) = protocol::read_input(std::io::stdin().lock(), input_tx) {
            eprintln!("IPC input: {e}");
            let _ = close_tx.send(Input::Control(Command::Shutdown));
        }
    });
    let mut session: Option<Session> = None;
    let mut generation = 0u64;
    let mut next_retry = Instant::now();
    let mut announced = false;
    loop {
        let changed = change_rx.try_iter().next().is_some();
        if changed
            && session
                .as_ref()
                .is_some_and(|s| s.endpoints_changed(&enumerator))
        {
            if let Some(mut old) = session.take() {
                let _ = old.output.cancel(&out);
            }
            generation += 1;
            out.event(json!({"event":"device_changed","generation":generation,"waiting":true,"aec_ready":false,"message":"Reconectando aos dispositivos padrão do Windows."}));
            next_retry = Instant::now();
        }
        if session.is_none() && Instant::now() >= next_retry {
            match Session::open(&enumerator, diagnostic_silence) {
                Ok(s) => {
                    generation += 1;
                    out.event(json!({"event":if announced{"device_changed"}else{"ready"},"generation":generation,"waiting":false,"input_name":s.input_name,"output_name":s.output_name,"aec_ready":false,"sample_rate":16000,"output_sample_rate":24000,"raw_capture":s.input.stream.raw,"diagnostic_silence":diagnostic_silence}));
                    session = Some(s);
                    announced = true;
                }
                Err(e) => {
                    eprintln!("Audio devices: {e:#}");
                    if !announced {
                        generation += 1;
                        out.event(json!({"event":"ready","generation":generation,"waiting":true,"aec_ready":false,"message":"Aguardando dispositivos padrão de áudio do Windows."}));
                        announced = true;
                    }
                    next_retry = Instant::now() + Duration::from_millis(500);
                }
            }
        }
        for message in input_rx.try_iter() {
            if matches!(message, Input::Control(Command::Shutdown)) {
                unsafe {
                    let _ = enumerator.UnregisterEndpointNotificationCallback(&callback);
                }
                return Ok(());
            }
            if let Some(s) = session.as_mut() {
                let command_id = match &message {
                    Input::Control(
                        Command::Begin { turn_id }
                        | Command::Finish { turn_id }
                        | Command::Cancel { turn_id },
                    ) => Some(*turn_id),
                    Input::Pcm(id, _) => Some(*id),
                    _ => None,
                };
                let result = match message {
                    Input::Control(Command::Begin { turn_id }) => s.output.begin(turn_id, &out),
                    Input::Control(Command::Cancel { turn_id }) => {
                        if s.output.turn.as_ref().is_some_and(|t| t.id == turn_id) {
                            s.output.cancel(&out)
                        } else {
                            Ok(())
                        }
                    }
                    Input::Control(Command::Finish { turn_id }) => {
                        s.output.finish(turn_id);
                        Ok(())
                    }
                    Input::Pcm(id, pcm) => {
                        s.output.feed(id, pcm, &out);
                        Ok(())
                    }
                    _ => Ok(()),
                };
                if let Err(e) = result {
                    eprintln!("Audio command: {e:#}");
                    let id = s.output.turn.take().map(|t| t.id).or(command_id);
                    if let Some(id) = id {
                        out.event(json!({"event":"error","turn_id":id,"message":"Falha na saída Windows."}));
                    }
                }
            } else if let Input::Control(Command::Begin { turn_id }) = message {
                out.event(json!({"event":"error","turn_id":turn_id,"message":"Saída padrão do Windows indisponível."}));
            }
        }
        if let Some(s) = session.as_mut() {
            if let Err(e) = s.poll(&out, generation) {
                eprintln!("Audio recovery: {e:#}");
                if let Some(turn) = s.output.turn.take() {
                    out.event(json!({"event":"error","turn_id":turn.id,"message":"O dispositivo de áudio desconectou."}));
                }
                session = None;
                generation += 1;
                out.event(json!({"event":"device_changed","generation":generation,"waiting":true,"aec_ready":false,"message":"Reconectando o áudio Windows."}));
                next_retry = Instant::now() + Duration::from_millis(500);
            } else {
                unsafe {
                    WaitForMultipleObjects(
                        &[
                            s.input.stream.event,
                            s.reference.stream.event,
                            s.output.stream.event,
                        ],
                        false,
                        10,
                    );
                }
            }
        } else {
            thread::sleep(Duration::from_millis(20));
        }
    }
}
