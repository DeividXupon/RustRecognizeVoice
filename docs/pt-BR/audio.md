# Configurar a voz e os avisos sonoros

[Configure a voz e a chave ElevenLabs](providers.md) antes de sintetizar falas. A resposta usa Eleven v4 e o perfil de voz da instalação. O ID escolhido define o timbre. A direção de interpretação e a estabilidade do perfil influenciam a dicção e a expressividade. Configure o idioma falado conforme o [guia de instalação](installation.md).

## Ouvir e interromper

No modo streaming, a síntese começa conforme o texto chega. O transporte normal é o WebSocket Text to Dialogue, com uma voz por resposta. Se falhar antes de entregar o primeiro áudio, o Xupon pode usar HTTP por frases com os mesmos modelo e voz. Uma falha após o início do áudio interrompe a fala e mantém o texto disponível. O PCM é mono, 16 bits, 24 kHz. Uma resposta pode receber até 12 MB de PCM, cerca de 250 s. O player confirma o fim da reprodução no dispositivo.

No modo legacy, o Xupon valida o WAV completo antes de reproduzi-lo. Em ambos os modos, use Espaço para parar a voz, ou inicie o app com `--no-voice` para ler respostas. Interromper a reprodução descarta buffers pendentes. Uma solicitação de síntese já enviada pode consumir créditos. Problemas de transporte aparecem em `logs/worker.log` com tipo de erro, códigos de fechamento e quantidade de áudio. [WebSocket](https://elevenlabs.io/docs/api-reference/text-to-dialogue/ttd-websocket) · [Streaming HTTP](https://elevenlabs.io/docs/api-reference/text-to-speech/stream) · [Continuidade entre frases](https://elevenlabs.io/docs/eleven-api/guides/how-to/text-to-speech/request-stitching)

## Preparar os avisos locais

Para usar esperas, respostas curtas de atenção e despedidas, gere os WAVs da voz configurada. Uma síntese de arquivo novo ou desatualizado usa a conta ElevenLabs. O gerador reaproveita arquivos que correspondem ao roteiro e à voz. A reprodução posterior é local. Na instalação em português, consulte o [banco de roteiros](../../config/waiting-audio.json).

```sh
.venv/bin/python scripts/generate-waiting-audio.py
.venv/bin/python scripts/generate-error-audio.py
```

O banco de espera fica em `data/waiting-audio/` no perfil português. Os roteiros definem a categoria, os pesos de sorteio e a expressão de cada som. O streaming espera a decisão de intenção e o atraso configurado em `delay_ms` (1 s no perfil fornecido). Se o texto completo terminar em menos de 300 ms, dispensa a espera falada mesmo com a saída de voz ainda em preparação. Um esclarecimento também dispensa a espera normal. Um aviso iniciado termina antes da voz final. Espaço interrompe o aviso e a voz daquele turno. `enabled: false` desativa o banco. Áudios ainda ausentes ou incompatíveis são ignorados.

Na janela de continuação, o banco `farewell` usa os grupos `answered` e `incomplete`, com dez falas em cada no perfil português. O sorteio ocorre dentro do grupo correspondente, evitando repetir a última fala. O banco `listening` fornece os sinais de atenção durante pausas. O legacy tem agendamento próprio para avisos de espera. [Controles e fim da captura](voice.md)

O segundo comando prepara o aviso de falha de serviço em `data/system-audio/` para o idioma português. Usa a voz configurada ou reaproveita um aviso antigo compatível. O streaming pode tocá-lo em caso de falha de transcrição, resposta ou síntese. O painel preserva a causa técnica. Espaço, outra ativação e `--no-voice` suprimem a reprodução. O aviso e seu manifesto permanecem privados na instalação.

## Sons durante pesquisas

Uma consulta demorada pode usar uma espera normal, uma das nove falas de pesquisa, um loop de teclado com cantarolar e uma das oito confirmações de fonte encontrada do perfil português. O loop para para a confirmação e para a voz final. Uma falha, um novo chamado ou Espaço cancelam os sons pendentes. Pesquisas rápidas com fontes válidas também podem anunciar a conclusão. A opção `research_loop.enabled` controla o fundo e `research_loop.gain` seu volume.

Para restaurar ou refazer a mistura local, use os comandos abaixo. O primeiro script baixa o áudio de teclado e requer `soundfile`. Se necessário, instale-o com `.venv/bin/python -m pip install soundfile`. O segundo sintetiza tomadas de cantarolar ausentes ou incompatíveis com o perfil da voz. [Áudio de teclado original](https://api.elevenlabs.io/v1/shared-sound-generations/WXkdCsywkoqlYq3DC6Z0/audio)

```sh
.venv/bin/python scripts/download-research-typing.py
.venv/bin/python scripts/generate-research-humming.py
```

A preparação mantém o original em `data/waiting-audio/research-typing.wav`, a mistura em `research-typing-humming.wav` e os hashes no manifesto. A troca de voz pode exigir nova geração das tomadas.

## Expressão durante as respostas

O Xupon tem uma interpretação teatral e curiosa. As direções locais orientam a fala e permanecem ocultas no texto exibido. O redator pode alternar a interpretação até três vezes e incluir até duas vocalizações e duas pausas. O som e a duração de cada pausa variam conforme o provedor.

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
