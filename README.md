# Xupon

Xupon is a voice assistant for the terminal. Say its wake word to ask a question, check the weather or add a calendar event. Wake detection runs on your computer. You choose the services for transcription, replies and speech.

## Try the demo

From the checkout, run this in an interactive terminal with Rust and Cargo installed. The demo works without a microphone, models or service accounts.

```sh
cargo run --locked -- --demo
```

Press **Space** to simulate a wake and **Q** to quit.

To speak to Xupon, follow the [voice installation guide](docs/guides/installation.md). The Xupon wake-word classifier is supplied separately.

## Semantic code search with Codex

CocoIndex helps Codex answer questions and propose edits using source code from this repository. With retrieval-augmented generation (RAG), the model can search by meaning. A question about microphone audio can lead it to the capture code even when you don’t know the function name. [CocoIndex Code](https://github.com/cocoindex-io/cocoindex-code)

Install the CLI and initialize it in your checkout. When prompted, choose the local embedding model `Snowflake/snowflake-arctic-embed-xs`.

```sh
pipx install 'cocoindex-code[full]'
cd ~/projects/RustRecognizeVoice  # Use the path to your checkout.
ccc init
ccc index
ccc search "audio processing and microphone"
```

Register the MCP server so Codex can run the same search. Check that `cocoindex-code` appears in the server list.

```sh
codex mcp add cocoindex-code -- ccc mcp
codex mcp list
```

[Documentation](docs/index.md) · [Developer guide](AGENTS.md) · [Português](README.pt-BR.md)

Xupon’s source code is licensed under the [Apache License 2.0](LICENSE).
