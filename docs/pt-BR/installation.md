# Instalar o Xupon com voz

Execute os comandos a partir da raiz do repositório. A [demonstração](../../README.pt-BR.md) funciona em um terminal interativo com Rust e Cargo. Para usar o microfone, prepare as dependências locais.

## Rodar a demonstração com Docker

Use Make, o Docker em execução no modo de containers Linux e Docker Compose 2.24 ou posterior. O primeiro build baixa as dependências e os modelos de áudio compartilhados. [Instalar o Docker Compose](https://docs.docker.com/compose/install/)

```sh
make docker-build
make docker-up
make docker-attach
```

`make docker-build` compila o Xupon e instala as dependências na imagem. `make docker-up` inicia a demonstração em segundo plano. O Compose lê `.env` quando esse arquivo existe. [Modelo de ambiente](../../.env.example)

`make docker-attach` abre a demonstração em execução. Pressione **Ctrl+P** e depois **Ctrl+Q** para voltar ao terminal e deixar a demonstração rodando. `make docker-shell` abre o Bash no container em execução. Digite `exit` para voltar ao terminal da máquina. `make docker-down` remove o container e mantém o volume `data`.

Para usar o microfone ou o painel web, siga a instalação nativa abaixo.

## Preparar o ambiente

Use Make, Bash e acesso à internet para preparar a instalação local.

```sh
make bootstrap
```

No Debian, Ubuntu e Ubuntu no WSL, o bootstrap instala pelo APT os pacotes de sistema que estiverem faltando, incluindo compilador, Git, curl e bibliotecas de áudio. Essa etapa pode pedir `sudo`. No macOS, use `xcode-select --install` se as ferramentas de linha de comando estiverem faltando. Em outras distribuições Linux, instale o compilador C, Git, curl, PortAudio, SpeexDSP e os utilitários do PulseAudio pelo gerenciador do sistema.

O bootstrap reaproveita Python 3.11 ou 3.12 e Rust a partir da versão 1.88. Se precisar baixá-los, usa `.runtime/`. Guarda um `.venv` incompatível nessa pasta antes de criar o novo ambiente e cria `.env` apenas quando ele ainda não existe. Também instala as dependências do worker e o SearXNG, baixa os modelos compartilhados, cria os arquivos de configuração e compila o Xupon. [Script de bootstrap](../../scripts/bootstrap.sh) · [Busca na web](integrations.md#busca-direta)

Para desenvolver, rode `make setup` com os pré-requisitos locais instalados. Ele instala as ferramentas de desenvolvimento e ativa as verificações de commit neste clone. [Comandos de desenvolvimento](../../AGENTS.md#verify-a-change)

**Forneça o classificador da palavra de ativação separadamente.** Para reconhecer “Xupon”, coloque `xupon.onnx` em `models/`, junto de `melspectrogram.onnx` e `embedding_model.onnx`. A ausência do classificador deixa o detector aguardando o modelo. Confira a procedência do pacote recebido e a [avaliação do detector](../wake-word.md).

### Experimentar outro classificador

Se você ainda não tem o classificador Xupon, pode verificar o reconhecimento com o modelo público “hey jarvis”.

```sh
.venv/bin/python scripts/download-models.py --test-model
make dev ARGS='--no-transcription --model models/hey_jarvis_v0.1.onnx --word "hey jarvis"'
```

Diga a frase para a qual o classificador foi treinado. `--word` altera o rótulo da interface. Ajuste o limiar ao seu classificador e ao ambiente. Para preparar os extratores em outra pasta, use `python3 scripts/download-models.py --output /pasta/dos/modelos`.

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
| Testar a ativação local com microfone | `make dev ARGS=--no-transcription` |
| Conversar por voz e teclado no painel | `make dev` |
| Conversar na tela dos olhos com o microfone padrão do sistema | `make run` |
| Transcrever um comando sem gerar resposta | `make dev ARGS=--no-answer` |
| Ler a resposta escrita sem síntese de voz | `make dev ARGS=--no-voice` |
| Conversar pelo teclado, sem abrir dispositivos de áudio | `bash scripts/run.sh` |
| Listar dispositivos | `make dev ARGS=--list-devices` |

Com `make dev`, o painel mostra o microfone, o detector e a reprodução de voz. Diga a palavra de ativação para falar ou pressione **/** para digitar. Digite ou cole e pressione **Enter** para enviar. **Esc** volta aos atalhos e preserva o rascunho. O histórico reúne perguntas faladas, mensagens digitadas e respostas da sessão. Use a roda do mouse sobre a conversa, **↑/↓** ou **Page Up/Page Down** para rolar. Fora do campo de mensagem, **Home** volta ao início e **End** vai à mensagem mais recente.

Clique em **Nova sessão** ao lado do campo ou pressione **Ctrl+N** para encerrar o contexto atual e limpar a conversa na tela. A próxima pergunta inicia o novo contexto.

O modo automático usa o host WASAPI quando ele está instalado no Windows ou no WSL. No macOS e no Linux, usa PortAudio e abre o microfone padrão do sistema. `make dev ARGS=--list-devices` marca essa entrada com `*` e mostra a saída padrão. Use `--device` para selecionar outra entrada. No WSL, `bash scripts/setup-audio-host.sh` prepara o host em `.runtime/audio-host/`. A opção `--pipeline streaming` exige esse host.

O launcher usa o worker Python embutido no binário Rust e o interpretador da instalação em `.venv`. A opção `--python /caminho/do/python` seleciona outro ambiente. Chaves, configurações locais, amostras, modelos, bancos, sessões e logs ficam fora do controle de versão.

[Conversar e usar o painel](voice.md) · [Resolver problemas com áudio e WSL](troubleshooting.md) · [Índice da documentação](../index.md)

## Configurar pelo celular

Inicie o Xupon e abra no navegador o endereço exibido no rodapé do terminal, por exemplo `http://192.168.1.50:8765`. Qualquer dispositivo na mesma sub-rede pode ler a conversa e alterar a configuração. Use uma rede de confiança, pois o endereço HTTP também recebe as chaves que você cadastrar.

Em **Serviços**, escolha a transcrição e informe a chave e o ID da voz ElevenLabs. Em **Conta Google**, informe o projeto e selecione **Conectar conta Google**. Se o painel pedir permissão para instalar o Google Cloud CLI na máquina do Xupon, confirme. Abra a autorização do Google e cole o código recebido. Em **Preferências**, ajuste os idiomas, a cidade, o fuso e as unidades. **Salvar e aplicar** aguarda a interação em andamento e reinicia o serviço de voz. A página **Atividade** mostra quando as mudanças entram em uso.

No Linux, use o IPv4 da interface conectada à sua rede. No WSL com NAT, o IP pode ser acessível apenas pelo Windows. Em instalações compatíveis, use a rede espelhada do WSL e permita a porta TCP 8765 para a sub-rede local nos firewalls do Windows e do Hyper-V. [Rede no WSL](https://learn.microsoft.com/pt-br/windows/wsl/networking)
