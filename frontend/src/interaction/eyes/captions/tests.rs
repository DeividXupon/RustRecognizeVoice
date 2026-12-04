//! Verify the caption cadence and word transitions.

use super::*;

/// Given a reply longer than the caption limit,
/// When the playhead crosses each word boundary,
/// Then the window grows to fifteen words and reveals the final word at its own boundary.
///
/// Source: docs/reference/controls.md#choose-a-run-mode
#[test]
fn the_caption_reveals_up_to_fifteen_words_in_playback_order() {
    let mut captions = Captions::default();
    let start = Instant::now();
    let text = "oi eu sou xupon tudo bem com você por aí hoje amigo sim pode me ouvir agora";
    let mut show = |played_ms| {
        captions.update(
            1,
            text,
            true,
            Some(ReplyTiming {
                played_ms,
                duration_ms: Some(5950),
            }),
            start + Duration::from_millis(played_ms),
        );
        captions.current.clone()
    };
    assert_eq!(show(349), "oi");
    assert_eq!(show(350), "oi eu");
    assert_eq!(
        show(4900),
        "oi eu sou xupon tudo bem com você por aí hoje amigo sim pode me"
    );
    assert_eq!(
        show(5250),
        "eu sou xupon tudo bem com você por aí hoje amigo sim pode me ouvir"
    );
    assert_eq!(
        show(5599),
        "eu sou xupon tudo bem com você por aí hoje amigo sim pode me ouvir"
    );
    assert_eq!(
        show(5600),
        "sou xupon tudo bem com você por aí hoje amigo sim pode me ouvir agora"
    );
}

/// Given two overlapping windows,
/// When the new word begins,
/// Then only the outgoing and incoming words change into particles.
///
/// Source: docs/reference/controls.md#choose-a-run-mode
#[test]
fn only_the_entering_and_leaving_words_turn_into_particles() {
    let mut captions = Captions::default();
    let start = Instant::now();
    let text = "oi eu sou xupon tudo bem com você por aí hoje amigo sim pode me ouvir agora";
    let clock = |played_ms| {
        Some(ReplyTiming {
            played_ms,
            duration_ms: Some(8500),
        })
    };
    captions.update(1, text, true, clock(7000), start);
    let area = Rect::new(0, 0, 120, 2);
    let screen = |captions: &mut Captions, now| {
        let mut buffer = Buffer::empty(area);
        captions.paint(&mut buffer, area, now);
        buffer
            .content()
            .iter()
            .map(|cell| cell.symbol())
            .collect::<String>()
    };
    captions.update(1, text, true, clock(7500), start);
    let duration = captions.transition.as_ref().unwrap().duration;
    assert_eq!(duration, Duration::from_millis(400));
    let before = screen(&mut captions, start);
    assert!(before.contains("oi eu sou xupon tudo bem com você por aí hoje amigo sim pode me"));
    let first_dust = screen(&mut captions, start + duration / 4);
    let first_column = |text: &str| text.chars().position(|glyph| glyph != ' ').unwrap();
    assert!(first_column(&first_dust) < first_column(&before));
    let last_column = |text: &str| text.trim_end().chars().count();
    assert!(last_column(&first_dust) > last_column(&before));
    let dust = screen(&mut captions, start + duration / 2);
    assert!(DUST.iter().any(|glyph| dust.contains(glyph)));
    assert!(dust.contains("eu sou xupon tudo bem com você por aí hoje amigo sim pode me"));
    assert!(!dust.contains("oi eu"));
    let shared_column = |text: &str| text[..text.find("eu sou").unwrap()].chars().count();
    assert!(shared_column(&dust) < shared_column(&before));
    let settled = screen(&mut captions, start + duration);
    assert!(settled.contains("eu sou xupon tudo bem com você por aí hoje amigo sim pode me ouvir"));
    assert!(!DUST.iter().any(|glyph| settled.contains(glyph)));

    let next = start + Duration::from_millis(500);
    captions.update(1, text, true, clock(8000), next);
    let final_duration = captions.transition.as_ref().unwrap().duration;
    assert_eq!(final_duration, Duration::from_millis(250));
    let next_dust = screen(&mut captions, next + final_duration / 2);
    assert!(next_dust.contains("sou xupon tudo bem com você por aí hoje amigo sim pode me ouvir"));
    assert!(!next_dust.contains("eu sou"));
    assert!(
        screen(&mut captions, next + final_duration)
            .contains("sou xupon tudo bem com você por aí hoje amigo sim pode me ouvir agora")
    );
}

/// Given a streaming reply using provisional timing,
/// When synthesis publishes its total or playback stops,
/// Then the caption never rewinds and stopping clears the turn's text.
///
/// Source: docs/engineering/frontend-worker.md#terminal-and-worker
#[test]
fn streamed_caption_accepts_measured_duration_and_clears_on_stop() {
    let mut captions = Captions::default();
    let now = Instant::now();
    let text = "Um dois três quatro cinco seis sete oito nove dez onze doze treze catorze quinze dezesseis.";
    captions.update(
        1,
        text,
        false,
        Some(ReplyTiming {
            played_ms: 2200,
            duration_ms: None,
        }),
        now,
    );
    assert_eq!(captions.end_word, 7);
    captions.update(
        1,
        text,
        true,
        Some(ReplyTiming {
            played_ms: 2200,
            duration_ms: Some(6000),
        }),
        now,
    );
    assert_eq!(captions.end_word, 7);
    captions.update(1, text, true, None, now);
    assert!(captions.current.is_empty());
    assert!(captions.transition.is_none());
}

/// Given a stream that reveals words faster than the measured duration allows,
/// When the audio duration arrives before the final two words,
/// Then the remaining words advance at equal intervals to the final word.
///
/// Source: docs/engineering/frontend-worker.md#terminal-and-worker
#[test]
fn late_duration_spreads_the_correction_over_remaining_words() {
    let mut captions = Captions::default();
    let start = Instant::now();
    let text = "um dois três quatro cinco seis";
    let mut show = |played_ms, duration_ms| {
        captions.update(
            1,
            text,
            true,
            Some(ReplyTiming {
                played_ms,
                duration_ms,
            }),
            start + Duration::from_millis(played_ms),
        );
        captions.end_word
    };
    assert_eq!(show(1050, None), 4);
    assert_eq!(show(1100, Some(3000)), 4);
    assert_eq!(show(1774, Some(3000)), 4);
    assert_eq!(show(1775, Some(3000)), 5);
    assert_eq!(show(2499, Some(3000)), 5);
    assert_eq!(show(2500, Some(3000)), 6);
}

/// Given a short reply with a provisional clock ahead of the audio,
/// When a late report reaches the final word with little playback time left,
/// Then the caption keeps the final word for that report and displays it immediately.
///
/// Source: docs/engineering/frontend-worker.md#terminal-and-worker
#[test]
fn the_final_word_waits_for_measured_playback() {
    let mut captions = Captions::default();
    let now = Instant::now();
    let text = "até amanhã";
    captions.update(
        1,
        text,
        true,
        Some(ReplyTiming {
            played_ms: 650,
            duration_ms: None,
        }),
        now,
    );
    assert_eq!(captions.current, "até");
    captions.update(
        1,
        text,
        true,
        Some(ReplyTiming {
            played_ms: 995,
            duration_ms: Some(1000),
        }),
        now + Duration::from_millis(345),
    );
    assert_eq!(captions.current, text);
    assert!(captions.transition.is_none());
}
