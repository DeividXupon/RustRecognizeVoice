//! Visible terminal cells across panel sizes and states.

use super::*;

/// Given the terminal forecast panel,
/// When the forecast fails or a metric is missing,
/// Then the display shows unavailability without old data or invented zeroes.
///
/// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/panels/weather/tests.rs#L47
#[test]
fn error_and_missing_values_render_without_zero_or_old_forecast() {
    let mut panel = WeatherPanel {
        request_id: 1,
        visible: true,
        phase: ResearchPhase::Error,
        message: "Não encontrei essa cidade.".into(),
        data: None,
    };
    let mut terminal = crate::test_screen::TestScreen::new(80, 24);
    terminal
        .draw(|f| draw(f, &panel, &App::new(&Args::parse_from(["xupon"]))))
        .unwrap();
    assert!(screen_text(&terminal).contains("Não encontrei essa cidade."));
    let mut data = report();
    data.temperature = None;
    data.humidity = None;
    data.daily[0].minimum = None;
    panel.data = Some(data);
    terminal
        .draw(|f| draw(f, &panel, &App::new(&Args::parse_from(["xupon"]))))
        .unwrap();
    let text = screen_text(&terminal);
    assert!(text.contains(crate::tr!("Humidity", "Umidade")) && text.contains("—"));
    assert!(text.contains("— / 28°"));
    assert!(!text.contains("Não encontrei"));
}

/// Given the terminal forecast panel,
/// When the overlay changes size,
/// Then the close hint remains visible.
///
/// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/panels/weather/tests.rs#L85
#[test]
fn overlay_adapts_and_keeps_close_hint_visible() {
    for (width, height) in [
        (120, 38),
        (96, 28),
        (80, 24),
        (48, 22),
        (36, 16),
        (20, 8),
        (1, 1),
    ] {
        let mut app = App::new(&Args::parse_from(["xupon"]));
        app.detections = 1;
        app.handle(message(1, ResearchPhase::Done), Instant::now());
        let mut terminal = crate::test_screen::TestScreen::new(width, height);
        terminal
            .draw(|f| {
                crate::ui::draw(f, &mut app, Instant::now());
            })
            .unwrap();
        let text = screen_text(&terminal);
        if width >= 36 && height >= 16 {
            assert!(text.contains("São Paulo"), "{width}x{height}: {text}");
            assert!(
                text.contains("Esc") && text.contains(crate::tr!("close", "fechar")),
                "{width}x{height}: {text}"
            );
            assert!(text.contains("Open-Meteo"));
            assert!(text.contains(crate::tr!("FORECAST", "PREVISÃO")));
        }
        if width == 120 {
            assert!(text.contains(crate::tr!("CURRENT CONDITIONS", "CONDIÇÕES AGORA")));
            assert!(text.contains(crate::tr!("HOURLY", "POR HORA")));
            assert!(text.contains(crate::tr!("Sunrise", "Nascer do sol")));
        }
        // Optionally export the actual render buffer to inspect colors and clipping.
        if let Ok(path) = std::env::var("XUPON_WEATHER_PREVIEW") {
            let cells: Vec<_> = terminal.backend().buffer().content.iter().map(|c|
                    serde_json::json!({"text": c.symbol(), "fg": format!("{:?}", c.fg), "bg": format!("{:?}", c.bg)})).collect();
            std::fs::write(
                format!("{path}-{width}x{height}.json"),
                serde_json::to_string(
                    &serde_json::json!({"width":width,"height":height,"cells":cells}),
                )
                .unwrap(),
            )
            .unwrap();
        }
        app.close_weather();
        terminal
            .draw(|f| {
                crate::ui::draw(f, &mut app, Instant::now());
            })
            .unwrap();
        assert!(!screen_text(&terminal).contains(crate::tr!("reopen", "reabrir")));
    }
}
