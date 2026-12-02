# Conversar com o Xupon

No painel, diga **“Xupon”**, aguarde o indicador verde e fale seu pedido. Você vê a transcrição parcial durante a captura. A transcrição final inicia a resposta escrita e, quando configurada, a voz. O medidor é ciano para o microfone e roxo para o áudio do Xupon, incluindo avisos de espera. O painel se adapta a telas a partir de 36 colunas × 16 linhas.

| Controle | O que acontece |
| --- | --- |
| `Espaço` durante uma resposta | Interrompe a voz. O texto continua chegando. |
| `↑`, `↓`, `PageUp`, `PageDown` | Percorrem uma resposta comprida |
| `Tab` ao iniciar com `--eyes` | Alterna entre painel e olhos |
| `C`, `W`, `N` | Abrem o calendário, a última previsão ou as notificações |
| `Esc` | Fecha o painel sobreposto. Na tela principal, sai. |
| `Q` ou `Ctrl+C` | Encerra o aplicativo e libera os dispositivos |

Para iniciar diretamente com os olhos, use `make run` no WSL ou `make run ARGS="--pipeline legacy"` no Linux nativo. Os olhos acordam ao ouvir o chamado e acompanham escuta, processamento, resposta e espera. O áudio reproduzido controla as ondas violetas. Expressões como `[curious]`, `[giggles]` e `[proud]` acompanham o texto na fala, e `[normal]` retoma a expressão neutra. Para ver expressões aleatórias a cada dois segundos sem microfone, use `make run ARGS=--demo`. [Expressões reconhecidas](../../contracts/expressions.json)

## Continuar ou interromper

Quando a voz termina de tocar, você tem **10 segundos** para continuar sem repetir a palavra de ativação. Um pequeno histórico do áudio preserva o início da frase. Enquanto o Xupon fala, a interrupção automática requer outro chamado e uma saída com referência de eco disponível. Você sempre pode usar Espaço. Depois da janela, diga “Xupon” novamente.

Em streaming, o fim da janela pode tocar uma única despedida local. O grupo depende de o pedido ter sido atendido ou ainda exigir esclarecimento. Uma nova ativação ou Espaço cancela o áudio. A despedida não prolonga o histórico nem reabre a escuta. Ela requer áudios válidos do grupo e fica desativada em `--no-voice` e em encerramentos por falha, interrupção ou perda do microfone. [Sons de espera e despedida](audio.md)

## Contexto da conversa

Por padrão, a primeira pergunta transcrita abre uma sessão de **15 minutos**. Cada pergunta seguinte garante pelo menos **15 minutos** de contexto a partir daquele instante. Uma pergunta no minuto 5 estende o vencimento até o minuto 20. O painel mostra o tempo restante e o número de perguntas.

O redator recebe o histórico da sessão. O roteador examina a fala atual e até quatro registros recentes. Se “e amanhã?” ainda depender de um detalhe que esses registros não esclarecem, o roteador pode consultar o resumo por tópicos. Uma saudação abre seu próprio assunto. Pedidos como “consulte o clima de Paris e leia minha agenda de amanhã” podem usar duas ferramentas, na ordem falada. Quando o resultado depende de um detalhe ausente, o Xupon pode perguntar e retomar o trabalho pendente. [Arquitetura do roteador](../architecture.md#intent-routing)

Diga “inicie uma nova conversa” para limpar a referência anterior. O painel destaca a nova conversa por oito segundos. Uma nova ativação, o fechamento da janela de escuta ou uma simples mudança de assunto preservam a sessão. Perguntas, respostas e fontes da pesquisa ficam no contexto salvo no SQLite local. O aplicativo recupera o contexto ainda válido após reiniciar. A tela **Sessões** do dashboard mostra os resumos das sessões encerradas nos últimos 30 dias. Respostas interrompidas recebem uma indicação. Se a gravação falhar, o painel avisa e a conversa continua em memória. O prazo segue correndo com a aplicação fechada. [Prazos, persistência e fila de áudio](../../config/pipeline.json)

## Quando o microfone encerra a fala

Após o chamado, há até 5 s para começar. A transcrição abre quando o detector confirma fala. A captura inclui até 320 ms anteriores para preservar os primeiros fonemas. O limite absoluto do comando é de 30 s. A captura e a finalização do mesmo comando bloqueiam uma segunda ativação simultânea.

No streaming, o Silero VAD observa blocos de 32 ms e requer 96 ms de fala consecutiva. Após 500 ms de silêncio, o Smart Turn avalia o final da frase. Uma conclusão provável fecha o turno. Uma pausa normal tem teto de 2,5 s, com margem de até 5 s antes do primeiro texto parcial. Em hesitações, `hesitation_seconds` em `config/pipeline.json` permite de 4 a 15 s, com 8 s por padrão. Voltar a falar invalida o resultado de uma pausa anterior. Se o modelo falhar ou estiver ausente, o Xupon avisa e usa 1 s de silêncio local.

Depois de cerca de 2,5 s de uma hesitação, pode tocar um sinal curto de atenção, como “hmm”. O microfone continua ativo. O áudio requer full duplex com cancelamento de eco e para quando a pessoa retoma a fala. Com o prazo esgotado, o Xupon pede esclarecimento. O mostrador **ÚLTIMO AVISO SONORO** informa o motivo após a confirmação do player. As pistas do detector também respondem a outras vozes, música ou TV. As teclas `+` e `-` ajustam apenas o limiar da palavra de ativação.

O STT pode exibir um aviso após 2 s sem palavras novas e um erro após 10 s sem progresso, com tolerância própria para uma hesitação reconhecida. Parciais, pontuação ou a última mensagem de um segmento não decidem sozinhos o fim do streaming. Para um comando curto, o Scribe pode receber preenchimento de silêncio antes do commit sem prolongar a captura real. O áudio enviado ao STT durante a conversa sai após ativação ou continuação confirmada. O Xupon guarda o texto da conversa e as métricas de tempo separadamente.

No modo legacy, a transcrição encerra após 1 s de silêncio local ou 2 s sem texto novo, com tolerância inicial de 5 s. Um bip de duas notas (660 e 880 Hz, 240 ms) pode tocar após 500 ms de pausa ou 1 s sem texto. O intervalo mínimo entre bipes é de 3,5 s. [Silero VAD](https://github.com/snakers4/silero-vad/tree/v6.2.3) · [Smart Turn v3.2](https://huggingface.co/pipecat-ai/smart-turn-v3) · [Finalização de segmentos do Scribe](https://elevenlabs.io/docs/eleven-api/guides/how-to/speech-to-text/realtime/transcripts-and-commit-strategies)

[Calendário, perfis e clima](features.md) · [Pesquisa na web](integrations.md) · [Diagnóstico de áudio](troubleshooting.md)
