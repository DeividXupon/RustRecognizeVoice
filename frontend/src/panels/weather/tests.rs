use super::*;
use crate::{app::App, cli::Args, worker::WorkerEvent};
use clap::Parser;
use ratatui::{Terminal, backend::TestBackend};
use std::time::Instant;

fn report() -> WeatherReport {
    serde_json::from_str(include_str!(concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../tests/fixtures/weather.json"
    )))
    .unwrap()
}

fn message(id: u64, phase: ResearchPhase) -> WorkerEvent {
    WorkerEvent::Weather {
        id,
        phase,
        message: "Consultando…".into(),
        data: (phase == ResearchPhase::Done).then(report),
    }
}

#[test]
fn dismiss_during_fetch_stays_closed_on_result_and_new_request_reopens() {
    let mut app = App::new(&Args::parse_from(["xupon"]));
    app.detections = 7;
    let now = Instant::now();
    app.handle(message(7, ResearchPhase::Searching), now);
    assert!(app.weather.as_ref().unwrap().visible);
    assert!(app.close_weather());
    app.handle(message(7, ResearchPhase::Done), now);
    assert!(!app.weather.as_ref().unwrap().visible);
    assert!(app.weather.as_ref().unwrap().data.is_some());
    assert!(!app.close_weather());
    assert!(!app.stopped);
    app.detections = 8;
    app.handle(message(8, ResearchPhase::Searching), now);
    app.handle(message(7, ResearchPhase::Done), now);
    let panel = app.weather.as_ref().unwrap();
    assert!(panel.visible);
    assert_eq!(panel.request_id, 8);
    assert!(panel.data.is_none());
}

#[test]
fn error_and_missing_values_render_without_zero_or_old_forecast() {
    let mut panel = WeatherPanel {
        request_id: 1,
        visible: true,
        phase: ResearchPhase::Error,
        message: "Não encontrei essa cidade.".into(),
        data: None,
    };
    let mut terminal = Terminal::new(TestBackend::new(80, 24)).unwrap();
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

fn screen_text(terminal: &Terminal<TestBackend>) -> String {
    let buffer = terminal.backend().buffer();
    buffer
        .content
        .chunks(buffer.area.width as usize)
        .map(|row| row.iter().map(|c| c.symbol()).collect::<String>())
        .collect::<Vec<_>>()
        .join("\n")
}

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
        let mut terminal = Terminal::new(TestBackend::new(width, height)).unwrap();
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

#[test]
fn weather_events_decode_real_shape_and_keep_null_values() {
    let wire = serde_json::json!({"event":"weather", "id":3, "phase":"done",
        "data":serde_json::from_str::<serde_json::Value>(include_str!(concat!(env!("CARGO_MANIFEST_DIR"), "/../tests/fixtures/weather.json"))).unwrap()});
    let WorkerEvent::Weather {
        id,
        data: Some(data),
        ..
    } = serde_json::from_value(wire).unwrap()
    else {
        panic!("weather event")
    };
    assert_eq!(id, 3);
    assert_eq!(data.temperature, Some(24.2));
    assert_eq!(data.hourly.len(), 24);
    assert!(matches!(
        serde_json::from_str::<WorkerEvent>(r#"{"event":"weather","id":3,"phase":"searching"}"#)
            .unwrap(),
        WorkerEvent::Weather { data: None, .. }
    ));
}
