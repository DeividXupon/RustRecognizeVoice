# Xupon

Xupon is a voice assistant for the terminal. Say its wake word to ask a question, check the weather or add a calendar event. Wake detection runs on your computer. You choose the services for transcription, replies and speech.

## Try the demo

From the checkout, run this in an interactive terminal with Make, Bash and the Rust toolchain installed. The demo works without a microphone, models or service accounts.

```sh
make run ARGS=--demo
```

Press **Space** to simulate a wake and **Q** to quit. You can also start the demo directly with `cargo run --locked -- --demo`.

Use `make bootstrap` to install the assistant and its local dependencies. To run the demo with Docker, use `make docker-build`, `make docker-up` and `make docker-attach`. [Installation guide](docs/guides/installation.md)

Run `make run` to chat by keyboard. After voice setup, use `make run ARGS="--pipeline streaming"` on WSL or `make run ARGS="--pipeline legacy"` on native Linux, including Raspberry Pi. The Xupon wake-word classifier is supplied separately. [Voice installation guide](docs/guides/installation.md)

## Semantic code search with Codex

CocoIndex helps Codex answer questions and propose edits using source code from this repository. With retrieval-augmented generation (RAG), the model can search by meaning. A question about microphone audio can lead it to the capture code even when you don’t know the function name. [CocoIndex Code](https://github.com/cocoindex-io/cocoindex-code)

Install the CLI and initialize it in your checkout. When prompted, choose the local embedding model `Snowflake/snowflake-arctic-embed-xs`.

```sh
pipx install 'cocoindex-code[full]'
cd ~/projects/xupon-assistant  # Use the path to your checkout.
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
