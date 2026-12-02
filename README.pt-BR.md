# Xupon

O Xupon é um assistente de voz com interface de terminal. Ele ouve a palavra de ativação no seu computador e pode conversar, consultar o clima e cuidar da sua agenda com os serviços que você configurar.

## Experimentar a interface

Com Make, Bash e as ferramentas do Rust instaladas, inicie a demonstração em um terminal na raiz do projeto.

```sh
make dev ARGS=--demo
```

Pressione **Espaço** para simular uma ativação e **Q** para sair. A demonstração funciona sem microfone, Python, modelos ou chaves de API. Também é possível iniciá-la diretamente com `cargo run --locked -- --demo`.

Use `make bootstrap` para instalar o assistente e suas dependências locais. Para rodar a demonstração com Docker, use `make docker-build`, `make docker-up` e `make docker-attach`. [Guia de instalação](docs/pt-BR/installation.md)

Use `make dev` para conversar pelo teclado. Depois de configurar a voz, use `make run` no WSL ou `make run ARGS="--pipeline legacy"` no Linux nativo, incluindo o Raspberry Pi, para iniciar na tela dos olhos. O classificador da palavra “Xupon” é fornecido separadamente. [Guia de instalação](docs/pt-BR/installation.md)

<a id="respostas-com-gemini"></a>
<a id="resposta-falada"></a>

[Configurar Gemini e ElevenLabs](docs/pt-BR/providers.md) · [Conversar e usar o painel](docs/pt-BR/voice.md) · [Configurar voz e avisos](docs/pt-BR/audio.md)

## Busca semântica de código com o Codex

O CocoIndex ajuda o Codex a responder perguntas e propor alterações com base no código deste repositório. Com a geração aumentada por recuperação (RAG), o modelo pode buscar pelo significado. Uma pergunta sobre o áudio do microfone pode levá-lo ao código de captura mesmo que você desconheça o nome da função. [CocoIndex Code](https://github.com/cocoindex-io/cocoindex-code)

Instale a ferramenta e inicialize o índice na sua cópia do projeto. Quando o assistente de configuração perguntar, escolha o modelo local de embeddings `Snowflake/snowflake-arctic-embed-xs`.

```sh
pipx install 'cocoindex-code[full]'
cd ~/projects/xupon-assistant  # Use o caminho da sua cópia do projeto.
ccc init
ccc index
ccc search "audio processing and microphone"
```

Cadastre o servidor MCP para que o Codex possa fazer a mesma busca. Confira se `cocoindex-code` aparece na lista de servidores.

```sh
codex mcp add cocoindex-code -- ccc mcp
codex mcp list
```

[Índice da documentação](docs/index.md) · [Desenvolver no projeto](AGENTS.md) · [English](README.md)

O código-fonte do Xupon é distribuído sob a [licença Apache 2.0](LICENSE).
