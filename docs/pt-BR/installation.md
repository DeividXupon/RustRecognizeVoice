# Instalar o Xupon com voz

Execute os comandos a partir da raiz do repositório. A [demonstração](../../README.pt-BR.md) requer apenas Rust com Cargo e um terminal interativo. Para usar o microfone, instale Python 3.11 ou 3.12, Rust com suporte à edição 2024, um compilador C e PortAudio.

## Preparar o ambiente

No Ubuntu ou WSL, instale as dependências e prepare a aplicação.

```sh
sudo apt update
sudo apt install build-essential curl python3-venv libportaudio2 libspeexdsp1 pulseaudio-utils
bash scripts/setup.sh
```

Instale Rust pelo [rustup](https://rustup.rs/) se o comando `cargo` ainda não estiver disponível. O setup compila a interface, cria `.venv`, instala o openWakeWord com o runtime ONNX e baixa os extratores de áudio, Silero VAD e Smart Turn com verificação SHA-256. Também prepara o SearXNG integrado em um ambiente Python próprio. A aplicação usa a CPU para detecção local. [Dependências do worker](../../backend/requirements.txt) · [Busca na web](integrations.md#busca-direta-com-ddgs-e-searxng)

Para desenvolver, rode `make setup` depois de instalar os pacotes do sistema. Ele prepara o ambiente Python e as ferramentas Rust e ativa as verificações de commit neste clone. [Comandos de desenvolvimento](../../AGENTS.md#verify-a-change)

**Forneça o classificador da palavra de ativação separadamente.** Para reconhecer “Xupon”, coloque `xupon.onnx` em `models/`, junto de `melspectrogram.onnx` e `embedding_model.onnx`. A ausência do classificador deixa o detector aguardando o modelo. Confira a procedência do pacote recebido e a [avaliação do detector](../wake-word.md).

### Experimentar outro classificador

Se você ainda não tem o classificador Xupon, pode verificar o reconhecimento com o modelo público “hey jarvis”.

```sh
.venv/bin/python scripts/download-models.py --test-model
make run ARGS='--no-transcription --model models/hey_jarvis_v0.1.onnx --word "hey jarvis"'
```

Diga a frase para a qual o classificador foi treinado. `--word` altera o rótulo da interface. Ajuste o limiar ao seu classificador e ao ambiente. No Linux nativo, inclua `--pipeline legacy` dentro de `ARGS`. Para preparar os extratores em outra pasta, use `python3 scripts/download-models.py --output /pasta/dos/modelos`.

## Escolher idioma e serviços

Novas instalações iniciam em inglês. O setup cria arquivos locais a partir dos modelos em `config/` e preserva personalizações existentes. Para repetir apenas essa etapa, use `python3 scripts/setup-config.py`. Configure idioma, fuso e feriados em **Preferências** no painel web. O primeiro início importa o perfil local para SQLite. Este exemplo escolhe português brasileiro e feriados nacionais do Brasil.

```json
{
  "ui_language": "pt-BR",
  "speech_language": "pt-BR",
  "timezone": "America/Sao_Paulo",
  "holiday_region": "BR",
  "weather_location": "São Paulo, BR",
  "units": "metric"
}
```

Use seu fuso IANA ou `auto` para seguir o sistema. Escolha a sua cidade se quiser previsão sem precisar dizê-la. O perfil do idioma, a cidade e a região dos feriados são escolhas independentes. O launcher também lê `.env` e dá prioridade às variáveis já exportadas no processo. [Modelo regional](../../config/regional.example.json) · [Variáveis disponíveis](../../.env.example)

Para conversar com voz, **configure a credencial e a voz ElevenLabs e o projeto Google**. Para começar apenas com o detector local, siga direto para o comando com `--no-transcription`. [Configurar os provedores](providers.md)

## Executar

| O que você quer fazer | Comando a partir da raiz |
| --- | --- |
| Testar a ativação local com microfone | `make run ARGS=--no-transcription` |
| Conversar com voz usando a entrada e saída padrão do Windows no WSL | `make run` |
| Conversar no Linux com PortAudio/PulseAudio | `make run ARGS="--pipeline legacy"` |
| Transcrever um comando sem gerar resposta | `make run ARGS=--no-answer` |
| Ler a resposta escrita sem síntese de voz | `make run ARGS=--no-voice` |
| Conversar na tela dos olhos | `make run ARGS=--eyes` |
| Listar dispositivos | `make run ARGS=--list-devices` |

O modo streaming usa um host WASAPI em Rust no Windows, executado a partir do WSL Ubuntu x86_64. O setup o prepara quando encontra a interoperabilidade do Windows. Para reconstruí-lo, execute `bash scripts/setup-audio-host.sh`. O script usa `curl`, `dpkg-deb` e `sha256sum`, compila com as dependências fixadas e grava o executável, seu hash e as licenças em `.runtime/audio-host/`. A opção `--device` ou `--playback-backend pulse` também seleciona o fluxo legacy.

O launcher usa o worker Python embutido no binário Rust e o interpretador da instalação em `.venv`. A opção `--python /caminho/do/python` seleciona outro ambiente. Chaves, configurações locais, amostras, modelos, bancos, sessões e logs ficam fora do controle de versão.

[Conversar e usar o painel](voice.md) · [Resolver problemas com áudio e WSL](troubleshooting.md) · [Índice da documentação](../index.md)

## Configurar pelo celular

Inicie o Xupon e abra no navegador o endereço exibido no rodapé do terminal, por exemplo `http://192.168.1.50:8765`. Qualquer dispositivo na mesma sub-rede pode ler a conversa e alterar a configuração. Use uma rede de confiança, pois o endereço HTTP também recebe as chaves que você cadastrar.

Em **Voz e serviços**, escolha a transcrição e informe a chave e o ID da voz ElevenLabs. Em **Conta Google**, informe o projeto, abra a autorização e cole o código recebido. O Google Cloud CLI precisa estar instalado na máquina do Xupon. Em **Preferências**, ajuste os idiomas, a cidade, o fuso e as unidades. **Salvar e aplicar** aguarda a interação em andamento e reinicia o serviço de voz. A página **Atividade** mostra quando as mudanças entram em uso.

No Linux, use o IPv4 da interface conectada à sua rede. No WSL com NAT, o IP pode ser acessível apenas pelo Windows. Em instalações compatíveis, use a rede espelhada do WSL e permita a porta TCP 8765 para a sub-rede local nos firewalls do Windows e do Hyper-V. [Rede no WSL](https://learn.microsoft.com/pt-br/windows/wsl/networking)
