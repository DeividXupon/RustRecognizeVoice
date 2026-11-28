//! Compatibility of the panel with its worker payload.

use super::*;

/// Given the terminal forecast panel,
/// When the worker sends a forecast with null values,
/// Then the real wire shape decodes without manufacturing data.
///
/// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/panels/weather/tests.rs#L143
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
