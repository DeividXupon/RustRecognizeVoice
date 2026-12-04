//! Verify turn-scoped feedback in the live eyes view.

use super::*;
use crate::{cli::Args, test_screen::TestScreen, worker::WorkerEvent};
use clap::Parser;
use ratatui::style::Color;

/// Given live eyes receiving microphone and playback events,
/// When a spoken turn starts, pauses and changes to output,
/// Then capture creates waves, silence lets them expire, and output removes them.
///
/// Source: docs/reference/controls.md#choose-a-run-mode
#[test]
fn input_waves_follow_the_active_capture() {
    let mut app = App::new(&Args::parse_from(["xupon", "--eyes"]));
    app.speech_ready = true;
    let mut eyes = LiveEyes::new();
    let mut terminal = TestScreen::new(80, 24);
    let start = Instant::now();
    let mic = |sequence, level_db| WorkerEvent::Frame {
        sequence,
        level_db,
        score: None,
    };
    let mut draw = |app: &App, ms| {
        let now = start + Duration::from_millis(ms);
        terminal.draw(|frame| eyes.draw(frame, app, now)).unwrap();
        eyes.listening.is_active()
    };

    app.handle(mic(1, -15.), start);
    assert!(!draw(&app, 0));
    app.handle(
        WorkerEvent::TurnStarted {
            id: 1,
            trigger: "wake".into(),
        },
        start,
    );
    assert!(!draw(&app, 0));
    app.handle(mic(2, -22.), start + Duration::from_millis(80));
    assert!(draw(&app, 80));
    app.handle(mic(3, -78.), start + Duration::from_millis(160));
    assert!(draw(&app, 160));
    assert!(!draw(&app, 600));

    app.handle(mic(4, -22.), start + Duration::from_millis(640));
    assert!(draw(&app, 640));
    app.voice_phase = VoicePhase::Playing;
    assert!(!draw(&app, 660));
    app.voice_phase = VoicePhase::Idle;
    app.speech_phase = TranscriptionPhase::Transcribing;
    assert!(!draw(&app, 680));
}

/// Given the live eyes and scores relative to the detector threshold,
/// When the peak climbs, the threshold changes and the peak expires,
/// Then the purple bar eases between the documented fill levels and starts draining after one second.
///
/// Source: docs/reference/controls.md#choose-a-run-mode
#[test]
fn wake_meter_keeps_a_brief_peak_relative_to_the_threshold() {
    let mut app = App::new(&Args::parse_from(["xupon", "--eyes", "--threshold", "0.5"]));
    let mut eyes = LiveEyes::new();
    let mut terminal = TestScreen::new(20, 12);
    let start = Instant::now();
    app.model_loaded = true;
    let frame = |sequence, score| WorkerEvent::Frame {
        level_db: -15.,
        score,
        sequence,
    };
    let mut filled_cells = |app: &App, now| {
        terminal.draw(|frame| eyes.draw(frame, app, now)).unwrap();
        let row = &terminal.backend().buffer().content()[..20];
        assert!(row.iter().all(|cell| cell.symbol() == "━"));
        row.iter()
            .take_while(|cell| cell.fg == Color::Rgb(139, 53, 255))
            .count()
    };

    let mut at = start;
    let mut previous = 0;
    let step = Duration::from_millis(240);
    for (index, (score, filled)) in [(0.0125, 2), (0.05, 5), (0.125, 10), (0.25, 15)]
        .into_iter()
        .enumerate()
    {
        app.handle(frame(index as u64 + 1, Some(score)), at);
        assert_eq!(filled_cells(&app, at), previous);
        at += step;
        assert_eq!(filled_cells(&app, at), filled, "score {score}");
        previous = filled;
    }

    app.handle(frame(5, Some(0.0)), at);
    app.handle(
        WorkerEvent::WakeSettings {
            threshold: 0.25,
            confirm_frames: 1,
            progress: 0,
        },
        at,
    );
    assert_eq!(filled_cells(&app, at), 15);
    assert_eq!(filled_cells(&app, at + step), 20);

    let expires = at - step + Duration::from_secs(1);
    assert_eq!(filled_cells(&app, expires - Duration::from_millis(1)), 20);
    assert_eq!(filled_cells(&app, expires), 20);
    assert_eq!(filled_cells(&app, expires + step / 4), 17);
    assert_eq!(filled_cells(&app, expires + step / 2), 10);
    assert_eq!(filled_cells(&app, expires + step * 3 / 4), 2);
    assert_eq!(filled_cells(&app, expires + step), 0);
}

/// Given idle expressive eyes,
/// When noise arrives or only conversation memory remains active,
/// Then the eyes stay closed.
///
/// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/interaction/eyes/mod.rs#L257
#[test]
fn noise_does_not_open_the_eyes_and_memory_does_not_keep_them_open() {
    let mut app = App::new(&Args::parse_from(["xupon", "--eyes"]));
    let start = Instant::now();
    app.model_loaded = true;
    app.speech_ready = true;
    let frame = |score| WorkerEvent::Frame {
        level_db: -2.,
        score: Some(score),
        sequence: 1,
    };
    app.handle(frame(0.01), start);
    assert!(live_expression(&app, start).is_none());
    app.handle(frame(1.), start);
    assert!(live_expression(&app, start).is_none());
    app.handle(
        WorkerEvent::TurnStarted {
            id: 1,
            trigger: "wake".into(),
        },
        start,
    );
    assert_eq!(live_expression(&app, start), Some("curious"));
    let later = start + Duration::from_secs(4);
    app.speech_phase = TranscriptionPhase::Done;
    app.answer_phase = AnswerPhase::Generating;
    assert_eq!(live_expression(&app, later), Some("thoughtful"));
    app.answer_phase = AnswerPhase::Done;
    app.voice_phase = VoicePhase::Playing;
    assert_eq!(live_expression(&app, later), Some("friendly"));
    let tagged = |id, tag| WorkerEvent::VoiceLevel {
        id,
        level_db: -12.0,
        playing: true,
        expression: Some(String::from(tag)),
        reply_timing: None,
    };
    app.handle(tagged(app.detections, "laughs"), later);
    app.handle(tagged(app.detections - 1, "angry"), later);
    assert_eq!(live_expression(&app, later), Some("laughs"));
    app.handle(tagged(app.detections, "sad"), later);
    assert_eq!(live_expression(&app, later), Some("sad"));
    app.handle(
        WorkerEvent::VoiceLevel {
            id: app.detections,
            level_db: -90.0,
            playing: false,
            expression: None,
            reply_timing: None,
        },
        later,
    );
    app.voice_phase = VoicePhase::Done;
    app.conversation_remaining = 6;
    assert_eq!(live_expression(&app, later), Some("curious"));
    app.conversation_remaining = 0;
    app.context_active = true;
    assert!(live_expression(&app, later).is_none());
}
