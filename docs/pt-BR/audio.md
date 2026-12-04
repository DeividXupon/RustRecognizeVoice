# Configurar a voz e os avisos sonoros

Escolha [ElevenLabs](providers.md#elevenlabs) ou [Piper](providers.md#piper-para-voz-local) para sintetizar as respostas. O ElevenLabs usa o modelo, o ID de voz, a direção e a estabilidade do perfil da instalação. O Piper usa a voz carregada no servidor local. Configure o idioma falado conforme o [guia de instalação](installation.md).

## Ouvir e interromper

No modo streaming, a síntese começa conforme o texto chega. O Piper solicita uma frase por vez ao servidor local. O ElevenLabs usa o WebSocket Text to Dialogue, com uma voz por resposta. Se esse transporte falhar antes de entregar o primeiro áudio, o Xupon pode usar HTTP por frases com os mesmos modelo e voz. Uma falha após o início do áudio interrompe a fala e mantém o texto disponível. O PCM é mono, 16 bits, 24 kHz. O player confirma o fim da reprodução no dispositivo.

No modo legacy, o Xupon valida o WAV completo antes de reproduzi-lo. Em ambos os modos, use Espaço para parar a voz, ou inicie o app com `--no-voice` para ler respostas. Interromper a reprodução descarta buffers pendentes. Uma solicitação já enviada ao ElevenLabs pode consumir créditos. O resultado e o tempo da síntese aparecem nos detalhes da interação em **Atividade**. [WebSocket](https://elevenlabs.io/docs/api-reference/text-to-dialogue/ttd-websocket) · [Streaming HTTP](https://elevenlabs.io/docs/api-reference/text-to-speech/stream) · [Continuidade entre frases](https://elevenlabs.io/docs/eleven-api/guides/how-to/text-to-speech/request-stitching)

## Preparar os avisos locais

Abra **Configuração → Sinais sonoros** para ouvir o perfil **Padrão do Xupon**. Ele traz falas curtas em português e inglês e um toque de pesquisa. O idioma das frases segue a configuração da voz. Use o botão de copiar ao lado do perfil para personalizar frases na sua instalação. O botão de reprodução gera falas ausentes com o TTS selecionado e reaproveita o áudio salvo. Durante a conversa, a primeira seleção também pode iniciar a geração em segundo plano. [Perfis do dashboard](../engineering/frontend-worker.md#local-web-dashboard)

O aviso de espera do perfil padrão pode tocar depois de dois segundos, após a decisão de intenção. Um esclarecimento ou uma resposta rápida dispensa a espera falada. Durante uma pausa na fala, o assistente pode confirmar que está ouvindo. Quando o tempo de continuação termina, a despedida depende de o pedido ter recebido resposta. O perfil sorteia as falas de cada situação. Espaço interrompe o aviso e a voz daquele turno. [Controles e fim da captura](voice.md)

Instalações que mantêm catálogos antigos podem preparar as gravações desses catálogos com os comandos abaixo.

```sh
.venv/bin/python scripts/generate-waiting-audio.py
.venv/bin/python scripts/generate-error-audio.py
```

O primeiro comando salva gravações no diretório do catálogo antigo. O segundo prepara o aviso de falha em `data/system-audio/` para o idioma falado. Os arquivos e manifestos permanecem na instalação. O painel registra a causa técnica de falhas de transcrição, resposta ou síntese.

## Sons durante pesquisas

O perfil padrão tem falas distintas para o começo da pesquisa e para fontes encontradas. O toque de pesquisa usa duas notas suaves com uma pausa no restante do ciclo de quatro segundos. A confirmação de fonte e a resposta final têm prioridade na saída de voz. Uma falha, um novo chamado ou Espaço cancelam os sons pendentes. [Sinais do perfil padrão](../engineering/voice-interaction.md#bundled-audio-cues)

Para preparar a mistura de teclado e cantarolar de um catálogo antigo, use os comandos abaixo. O primeiro script baixa o áudio de teclado e requer `soundfile`. Se necessário, instale-o com `.venv/bin/python -m pip install soundfile`. O segundo sintetiza tomadas de cantarolar ausentes ou incompatíveis com o perfil da voz. [Áudio de teclado original](https://api.elevenlabs.io/v1/shared-sound-generations/WXkdCsywkoqlYq3DC6Z0/audio)

```sh
.venv/bin/python scripts/download-research-typing.py
.venv/bin/python scripts/generate-research-humming.py
```

A preparação mantém o original em `data/waiting-audio/research-typing.wav`, a mistura em `research-typing-humming.wav` e os hashes no manifesto. A troca de voz pode exigir nova geração das tomadas.

## Expressão durante as respostas

As direções do ElevenLabs orientam a fala e permanecem ocultas no texto exibido. O redator pode alternar a interpretação até três vezes e incluir até duas vocalizações e duas pausas. O Piper sintetiza apenas o texto falado.

| Marcação | Resultado esperado |
| --- | --- |
| `[ameaca]`, `[proclamacao]` | Registro grave teatral ou projeção solene |
| `[ofendido]`, `[resmungo]` | Indignação ou resmungo de brincadeira |
| `[encantado]`, `[triunfo]`, `[espanto]` | Curiosidade, orgulho ou surpresa |
| `[sussurro]`, `[enfase]` | Fala suave ou ênfase moderada |
| `[risada]`, `[gargalhada]`, `[suspiro]` | Risada breve, aberta ou suspiro |
| `[pausa]`, `[pausa curta]`, `[pausa longa]` | Pausa indicada |
| `[normal]` | Retorno ao tom neutro |

O estilo escolhido continua até outra marcação ou `[normal]`. Também são reconhecidos `[laugh]`, `[chuckle]`, `[sigh]`, `[gasp]`, `[breath]`, `[cough]`, `[throat-clearing]`, `[short pause]` e `[long pause]`. Uma marcação recebida em fragmentos aguarda o fechamento do colchete. Colchetes desconhecidos viram parênteses na fala. [Audio Tags do ElevenLabs](https://elevenlabs.io/docs/overview/capabilities/text-to-speech/best-practices)
