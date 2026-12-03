//! Terminal interaction state, detector feedback, expressive eyes and layout.

pub(crate) mod app;
pub(crate) mod composer;
#[cfg(test)]
mod detection_reference;
pub(crate) mod error_dialog;
pub(crate) mod eyes;
mod history;
pub(crate) mod ui;
