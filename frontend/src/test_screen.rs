//! Keep rendered terminal evidence when a dashboard or panel assertion panics.

use ratatui::{Terminal, backend::TestBackend, style::Color};
use std::{
    fs,
    io::{self, BufWriter, Write},
    ops::{Deref, DerefMut},
    path::Path,
};

/// In-memory terminal that saves its last rendered cells while unwinding a failed UI test.
pub(crate) struct TestScreen(Terminal<TestBackend>);

impl TestScreen {
    /// Create the same Ratatui test backend used by layout assertions.
    pub(crate) fn new(width: u16, height: u16) -> Self {
        Self(Terminal::new(TestBackend::new(width, height)).expect("create in-memory terminal"))
    }

    /// Preserve cell positions and colors, including foreground-only indicators.
    fn save(&self, directory: &Path) -> io::Result<()> {
        fs::create_dir_all(directory)?;
        let buffer = self.backend().buffer();
        let (width, height) = (buffer.area.width, buffer.area.height);
        let mut svg = BufWriter::new(fs::File::create(directory.join("screen.svg"))?);
        writeln!(
            svg,
            r#"<svg xmlns="http://www.w3.org/2000/svg" width="{}" height="{}" font-family="monospace" font-size="15">"#,
            width * 10,
            height * 20
        )?;
        for y in 0..height {
            for x in 0..width {
                let cell = &buffer[(x, y)];
                let (left, top) = (x * 10, y * 20);
                let background = css_color(cell.bg, "#101418");
                writeln!(
                    svg,
                    r#"<rect x="{left}" y="{top}" width="10" height="20" fill="{background}"/>"#
                )?;
            }
            for x in 0..width {
                let cell = &buffer[(x, y)];
                if cell.symbol().trim().is_empty() {
                    continue;
                }
                let symbol = cell
                    .symbol()
                    .replace('&', "&amp;")
                    .replace('<', "&lt;")
                    .replace('>', "&gt;");
                let color = css_color(cell.fg, "#e6edf3");
                writeln!(
                    svg,
                    r#"<text x="{}" y="{}" fill="{color}">{symbol}</text>"#,
                    x * 10,
                    y * 20 + 16
                )?;
            }
        }
        writeln!(svg, "</svg>")?;
        svg.flush()
    }
}

impl Deref for TestScreen {
    type Target = Terminal<TestBackend>;
    fn deref(&self) -> &Self::Target {
        &self.0
    }
}

impl DerefMut for TestScreen {
    fn deref_mut(&mut self) -> &mut Self::Target {
        &mut self.0
    }
}

impl Drop for TestScreen {
    /// During unwinding a diagnostic failure must leave the original panic intact.
    fn drop(&mut self) {
        if std::thread::panicking()
            && let Some(path) = std::env::var_os("XUPON_TEST_REPORT")
            && let Err(error) = self.save(Path::new(&path))
        {
            eprintln!("Could not save terminal evidence: {error}");
        }
    }
}

/// Map the project's RGB palette and Ratatui's named ANSI colors to SVG fills.
fn css_color(value: Color, default: &str) -> String {
    match value {
        Color::Rgb(r, g, b) => format!("#{r:02x}{g:02x}{b:02x}"),
        Color::Reset | Color::Indexed(_) => default.to_owned(),
        Color::DarkGray => "dimgray".into(),
        Color::LightRed => "salmon".into(),
        Color::LightGreen => "lightgreen".into(),
        Color::LightYellow => "lightyellow".into(),
        Color::LightBlue => "lightblue".into(),
        Color::LightMagenta => "violet".into(),
        Color::LightCyan => "lightcyan".into(),
        color => color.to_string().to_lowercase(),
    }
}
