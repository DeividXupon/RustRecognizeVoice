//! Embed the Python worker and shared assets in the terminal distribution.

use std::{env, fs, io, path::Path};

/// Discover package sources recursively so Cargo rebuilds when an embedded file changes.
fn collect_sources(base: &Path, directory: &Path, manifest: &mut String) -> io::Result<()> {
    println!("cargo:rerun-if-changed={}", directory.display());
    let mut entries = fs::read_dir(directory)?.collect::<io::Result<Vec<_>>>()?;
    entries.sort_by_key(|entry| entry.file_name());
    for entry in entries {
        let path = entry.path();
        if entry.file_type()?.is_dir() {
            if entry.file_name() != "__pycache__" {
                collect_sources(base, &path, manifest)?;
            }
        } else if path
            .extension()
            .is_some_and(|ext| ext == "py" || ext == "json")
        {
            let name = path
                .strip_prefix(base)
                .unwrap()
                .to_str()
                .unwrap()
                .replace('\\', "/");
            manifest.push_str(&format!(
                "    ({name:?}, include_bytes!({:?})),\n",
                path.canonicalize()?
            ));
        }
    }
    Ok(())
}

/// Build the embedded source manifest and publish the inputs Cargo must track.
fn main() -> io::Result<()> {
    let backend = Path::new("../backend");
    let mut sources = String::from("const EMBEDDED: &[(&str, &[u8])] = &[\n");
    collect_sources(backend, &backend.join("xupon"), &mut sources)?;
    for name in [
        "xupon/assets/wake/xupon.onnx",
        "xupon/assets/wake/hey_jarvis_v0.1.onnx",
        "xupon/assets/wake/NOTICE.txt",
        "xupon/assets/audio-cues/soft-research-tone.wav",
    ] {
        let path = backend.join(name);
        println!("cargo:rerun-if-changed={}", path.display());
        sources.push_str(&format!(
            "    ({name:?}, include_bytes!({:?})),\n",
            path.canonicalize()?
        ));
    }
    collect_sources(Path::new(".."), Path::new("../locales"), &mut sources)?;
    sources.push_str("    (\"contracts/expressions.json\", include_bytes!(concat!(env!(\"CARGO_MANIFEST_DIR\"), \"/../contracts/expressions.json\"))),\n];\n");
    println!("cargo:rerun-if-changed=../web/dist");
    println!("cargo:rerun-if-changed=../contracts/expressions.json");
    fs::write(
        Path::new(&env::var_os("OUT_DIR").unwrap()).join("embedded.rs"),
        sources,
    )
}
