# Xupon

Assistente por voz com interface **Rust + Ratatui**: reconhece **“Xupon esculta”** localmente, transcreve o comando com ElevenLabs Scribe, gera a resposta com Gemini e fala com a voz personalizada do ElevenLabs.

A tela reúne microfone, histórico de volume, medidor, palavra de ativação, score e última transcrição, sem cabeçalho de apresentação nem bordas entre as seções. O fundo principal e os três blocos usam variações suaves de cinza escuro, com tons diferentes para microfone, ativação e transcrição. O painel aproveita a largura e a altura do terminal, com margens mínimas. Em terminais largos, microfone e ativação ficam lado a lado, com a maior parte da largura para o microfone; o gráfico de áudio cresce com a altura da janela. Ao detectar a palavra, o ponto fica verde e começa a captura do comando. O fim da fala é decidido localmente com Silero VAD e Smart Turn. Texto e voz da resposta chegam progressivamente; após a resposta, uma janela de 10 s permite continuar a conversa. O layout se adapta a terminais menores, a partir de 36 colunas × 16 linhas. `Q` ou `Ctrl+C` encerram o aplicativo e liberam o microfone. `Esc` fecha primeiro o painel de clima ou calendário, quando aberto; na tela principal, encerra o aplicativo.

O gráfico e o medidor mostram o microfone em **ciano**. Enquanto Xupon fala, passam a mostrar o volume da voz dele em **roxo**, inclusive nas frases de espera. Ao terminar ou interromper a reprodução, voltam ao microfone. No fluxo streaming, a animação acompanha as amostras efetivamente reproduzidas pela saída de áudio.

O padrão é **`--pipeline streaming`**, preparado para WSL/Windows com um host WASAPI residente em Rust. Para executar o fluxo anterior, use **`bash scripts/run.sh --pipeline legacy`**. Selecionar `--device` ou `--playback-backend pulse` também usa esse fluxo anterior. Coleta e demonstração continuam disponíveis separadamente.

**Modelo inicial de “Xupon esculta” configurado nesta pasta:** `models/xupon.onnx` é uma cópia do `xupon_esculta.onnx` fornecido pelo usuário. Execute `bash scripts/run.sh` para iniciar a detecção com ele. A origem, o SHA-256 e o formato estão em [models/xupon.model.json](models/xupon.model.json). Os binários ONNX são ignorados pelo Git; outra instalação precisa receber os modelos. Sem o classificador, a tela informa que a detecção está desativada. Veja [o guia de treinamento](docs/treinamento.md).

## Calendário local e eventos por voz

O Gemini pode chamar `calendario` para **consultar um dia/mês, criar ou remover um evento/anotação**, com datas no fuso `America/Sao_Paulo`. Exemplos:

- “Anota almoço em família no dia 25 de dezembro de 2026 às 12:30. Preciso levar a sobremesa.”
- “Coloca comprar pão amanhã no calendário.”
- “Mostra meu calendário de dezembro de 2026.”
- “O que tenho no dia 25 de dezembro?”
- “Remove o almoço em família do dia 25 de dezembro.”
- “Cria almoço dia 25 de dezembro às 12:30 e viagem dia 3 de janeiro às 9h.”
- “Apague todos os eventos do meu calendário.”
- “Remova todos os eventos de dezembro de 2026.”

A data precisa estar no pedido ou ser resolvida pelo contexto; se faltar, Xupon pergunta. Sem hora informada, o evento é de dia inteiro. O título pode ser resumido pela LLM, preservando a intenção e os detalhes fornecidos. A fala do calendário é construída diretamente do resultado persistido, sem uma segunda redação livre da LLM: consultas nunca confirmam remoção, e a tela recebe os mesmos dados usados na confirmação. O Gemini recebe um inventário local atualizado de até 40 eventos (com indicação de lista parcial ou indisponível) para resolver referências como “o outro”, sem executar uma operação só para descobrir a data.

É possível **criar até 50 eventos em um lote**, cada um com sua própria data, título e horário, inclusive em meses diferentes. Todo o lote é validado antes da gravação e salvo na mesma transação: se um item falhar, nenhuma criação parcial permanece. Repetições exatas reaproveitam os registros; a confirmação informa quantos foram criados e quantos já existiam. A tela abre no mês/dia do primeiro evento; os demais meses ficam disponíveis pela navegação normal.

A remoção individual filtra por data e, quando fornecidos, título, horário ou ID; se houver várias correspondências, pede esclarecimento sem apagar nada. Para **remoção em lote**, um pedido explícito pode apagar todos da agenda inteira, todos de um dia ou todos de um mês. A transação devolve a quantidade realmente removida e o mês atualizado. Uma agenda já vazia é informada como vazia, sem alegar remoção. Títulos são comparados sem distinguir maiúsculas ou acentos. Feriados da API são mantidos. Recorrência e edição ainda não estão implementadas.

A sobreposição usa uma grade mensal inspirada no Calendário do iOS, com fundos cinza, indicação de hoje, pontos distintos para eventos e feriados e **dois pulsos suaves no dia selecionado**, seguidos de destaque estável. A lista ao lado (ou abaixo em telas estreitas) mostra os feriados e todos os eventos desse dia, com rolagem para textos maiores. Um feriado não substitui nem impede uma anotação.

| Tecla | Ação |
| --- | --- |
| `C` na tela principal | Abre/atualiza o calendário, inclusive após reiniciar |
| `Esc` | Fecha somente a sobreposição |
| `←` / `→` | Dia anterior/seguinte |
| `↑` / `↓` | Semana anterior/seguinte |
| `[` / `]` | Mês anterior/seguinte, preservando o dia quando existir |
| `PgUp` / `PgDn` | Rola os textos do dia |
| `T` | Volta para hoje |

Os eventos ficam em **`data/calendar/calendar.sqlite3`**, com diretório `700` e banco `600`, fora do Git. Cada registro guarda ID estável, data, hora opcional, título, descrição, fuso e data de criação. Reiniciar a conversa ou o aplicativo não apaga os eventos. Esse calendário é local; não há sincronização com Google Calendar ou iCloud.

As datas nacionais vêm da [BrasilAPI](https://brasilapi.com.br/docs#tag/Feriados-Nacionais), por `GET /api/feriados/v1/{ano}`. Apenas o ano é enviado; títulos e anotações nunca são enviados à BrasilAPI. A lista é armazenada por sete dias e pode ser usada como cache com aviso quando não for possível atualizar. A indisponibilidade dos feriados não impede salvar eventos; o painel informa a falha. Feriados estaduais/municipais não estão incluídos. O calendário suporta anos de 1900 a 2199.

### Figuras conhecidas e autoria

Os perfis locais ficam em **`data/people/deivid.md`** e **`data/people/jessica.md`**, fora do Git, com permissão `600`. O cabeçalho JSON guarda nome, IDs de locutor e estado das notificações; a seção `## Contexto` começa vazia e pode receber informações relevantes no futuro. Esse texto entra no contexto do Gemini quando a voz corresponde ao perfil. Atualizar o cadastro de notificações preserva o texto do Markdown.

Deivid usa o Speaker ID já cadastrado, `Deivid-Souza`; Jessica começa sem ID. Para vincular uma voz posteriormente, cadastre o locutor na ElevenLabs e inclua o ID exato tanto em `config/speakers.json` quanto em `speaker_ids` do perfil. Dizer um nome não cadastra nem associa uma voz automaticamente.

Antes de criar um evento ou lote, o sistema exige uma figura conhecida. Com voz desconhecida, vazia ou identificação indisponível, guarda o pedido e pergunta quem está criando. Responder “Sou Deivid” ou “Sou Jessica” retoma a criação; um nome não cadastrado pede cadastro primeiro. O nome mencionado no título de um evento não identifica seu autor. As pendências ficam vinculadas à conversa; reiniciar o contexto não reaproveita uma criação anterior. A identificação é para personalização, não autenticação. O autor aparece na lista de eventos do dia.

**Remover também exige identificação**, tanto para um evento quanto para “apagar todos”. Sem ela, pergunta “Quem está solicitando a remoção?” e não altera o calendário. A exclusão no banco filtra pelo autor identificado: eventos de outra pessoa e registros antigos sem autoria ficam preservados, inclusive se um ID exato for informado. A resposta informa quando esses registros foram mantidos. Informar um nome depois de mudar de assunto não retoma uma exclusão antiga; é preciso fazer o pedido novamente.

Se a transcrição trouxer um nome parecido, como **David** em vez de **Deivid**, Xupon pergunta **“Você é o Deivid?”** antes de criar ou remover. Um “sim” em resposta a essa pergunta retoma o pedido; uma negativa pede o nome novamente. Havendo várias figuras com nomes semelhantes, pergunta qual delas é a pessoa. A sugestão não cadastra um apelido nem altera o Speaker ID.

Respostas como **“É o D-E-I-V-I-D, Deivid”**, **“D E I V I D”** e **“Sou Deivid, Deivid”** também identificam a pessoa. **“Eu, o David”** pede a confirmação **“Você é o Deivid?”**; tanto “sim” quanto “sim, eu sou o David” confirmam essa sugestão. Ao responder uma pergunta de identidade do sistema, o nome e sua confirmação são processados diretamente, sem uma nova decisão de ferramenta pelo Gemini. O sistema retoma a operação já guardada, sem ampliar o pedido nem trocar o evento selecionado. Uma soletração citada no título de um evento ou nomes contraditórios não identificam quem está falando.

### Notificações com ntfy

Pressione **N** ou diga **“Abra a configuração do ntfy”** para abrir a tela de configuração. Ela também aparece durante o primeiro cadastro por voz. **Esc** fecha a tela sem parar o microfone; o medidor de áudio continua no topo. Os fundos cinza mantêm o estilo dos demais painéis.

A tela mostra **somente a pessoa que fez o pedido atual**, sem seleção de outros perfis. Se a voz não identificar a pessoa, Xupon pergunta de quem é a configuração; nenhum tópico aparece até ela informar o nome. Uma nova fala limpa a tela anterior. A tela mostra o tópico exato, servidor, situação do cadastro e horário do teste no fuso de São Paulo. **T** agenda o teste para dez minutos depois; **Enter** declara que você recebeu a notificação, com conferência do horário pelo sistema. **R** atualiza os dados, e **↑ / ↓** rolam as instruções. Abrir ou atualizar a tela não envia testes nem confirma recebimento.

Após perguntar de quem é a configuração, o pedido fica guardado nesta conversa: o nome respondido retoma diretamente a abertura da tela, sem outra decisão do Gemini. **“Eu, o David” → “Você é o Deivid?” → “Sim”** abre somente a configuração de Deivid. Nomes exatos e soletrados também funcionam. Confirmar a identidade não confirma recebimento da notificação. Mudar de assunto ou reiniciar a conversa descarta essa identificação incompleta.

O **QR code abre a loja para instalar o ntfy**: **I** seleciona a [App Store do iPhone](https://apps.apple.com/us/app/ntfy/id1625396347), **A** seleciona o [Google Play](https://play.google.com/store/apps/details?id=io.heckel.ntfy). Depois de instalar, adicione no aplicativo o tópico exibido. O QR não faz login nem confirma o cadastro. Em terminais pequenos, a tela mostra o link e o tamanho necessário para exibir o QR inteiro, sem recortá-lo.

Depois da primeira criação, Xupon orienta a instalar o [ntfy no celular](https://docs.ntfy.sh/subscribe/phone/), adicionar o tópico **`xupon-{nome}-{6 dígitos}`** no servidor `ntfy.sh` e soletra letras, hífens e cada dígito. O nome usa o identificador do perfil em minúsculas. O sufixo numérico é sorteado uma vez e salvo; não muda a cada evento ou reinício. Agenda um teste neutro para **dez minutos depois** e pede confirmação. Só após a pessoa dizer que recebeu, depois do horário do teste, grava `notifications.status: confirmed` no seu `.md`. A confirmação persiste entre reinícios e evita repetir o cadastro. Se houver falha de rede, o evento permanece salvo; o usuário pode pedir para reenviar o teste.

**O cadastro é confirmado ou não existe.** Antes da confirmação, o Markdown guarda somente o tópico reservado, sem `status`. Não há estado `pending` de cadastro. O controle técnico do teste fica separado em `data/people/notification-tests.json`, sem marcar a pessoa como cadastrada. Ao criar outro evento sem cadastro, Xupon volta a pedir a instalação/configuração e abre a tela do ntfy. Se o teste ainda estiver no futuro, reutiliza esse agendamento; se já passou, agenda outro para dez minutos depois. Uma menção solta a “chegou”, o nome da pessoa ou um “sim” sobre outro assunto não confirma recebimento. “Sim” só vale como resposta à pergunta direta sobre a notificação de teste. A confirmação grava também se veio da voz ou do botão de recebimento no teclado.

Perfis antigos são migrados uma vez, preservando nome, Speaker IDs e contexto. Eles recebem o novo tópico; cadastros e testes do tópico antigo não são considerados confirmação do novo. Adicione no celular o tópico mostrado na tela atual.

Novos eventos com autor possuem estes lembretes, no fuso **America/Sao_Paulo**:

| Antecedência | Horário | Condição na criação |
| --- | --- | --- |
| 8 dias | 12:00 | Data do evento a mais de 8 dias |
| 5 dias | 12:00 | Data do evento a mais de 5 dias |
| 3, 2 e 1 dia | 12:00 | Horário do aviso ainda no futuro |
| 3 horas | Horário do evento menos 3 horas | Evento com hora informada e aviso ainda no futuro |

Eventos de dia inteiro não ganham um horário inventado. Os avisos ficam no SQLite junto do calendário e só são enviados ao tópico do autor depois da confirmação do ntfy. Eventos antigos sem autor não são atribuídos a alguém automaticamente. Criações repetidas não duplicam os lembretes; apagar um evento cancela os avisos locais e solicita o cancelamento dos que já estavam agendados no servidor.

O [ntfy aceita agendamento com até três dias de antecedência](https://docs.ntfy.sh/publish/#scheduled-delivery). Por isso, o aplicativo verifica os avisos a cada 15 segundos enquanto está rodando e os encaminha quando entram nessa janela. **Mantenha o Xupon rodando para encaminhar avisos de eventos distantes**; depois que o servidor aceita o agendamento, ele entrega mesmo com o painel fechado. Ao reiniciar, o aplicativo retoma os pendentes e as tentativas de envio/cancelamento, sem disparar avisos cujo horário já passou. A sequência estável de cada aviso permite [substituir ou cancelar o agendamento](https://docs.ntfy.sh/publish/#canceling-scheduled-notifications) em vez de criar cópias durante novas tentativas. Aceite do servidor não é confirmação de leitura no celular.

Os tópicos acima usam o servidor público sem autenticação: quem souber o nome pode acompanhar/publicar mensagens. Os lembretes contêm título, data e hora do evento; não enviam o contexto pessoal do Markdown. Para conteúdo privado, será necessário configurar tópicos com controle de acesso ou um servidor próprio.

## Clima com Open-Meteo

Perguntas sobre temperatura, chuva e previsão usam uma ferramenta dedicada do [Open-Meteo](https://open-meteo.com/en/docs), sem passar pela pesquisa do OpenCode. O Gemini identifica a intenção, cidade e período e redige a resposta a partir dos dados retornados. Não é necessário cadastrar uma chave do Open-Meteo para o endpoint público utilizado.

Sem local informado, a consulta usa **São Paulo, Brasil**. Uma cidade explícita é resolvida pela [API de geocodificação](https://open-meteo.com/en/docs/geocoding-api); país ou estado ajudam a distinguir cidades homônimas. A previsão abrange hoje e até 15 dias à frente, com datas e horários locais, temperaturas em °C e vento em km/h. Perguntas conceituais sobre meteorologia continuam sendo respondidas diretamente.

Exemplos: “Como está o tempo?”, “Vai chover amanhã em São Paulo?”, “E no Rio de Janeiro?” e “Qual a temperatura em Lisboa?”. A ferramenta recebe somente local, país opcional e deslocamento de dias; o histórico da conversa não é enviado ao Open-Meteo.

A consulta abre uma **sobreposição no terminal** com condições atuais, sensação térmica, chance de chuva na hora, vento, umidade, UV, previsão horária, até três dias a partir do dia solicitado e nascer/pôr do sol. Em telas menores, o painel usa linhas compactas. **Esc fecha só essa tela**, mantendo microfone, contexto e reprodução. **W reabre a última consulta**; os dados são uma fotografia da consulta, e uma nova pergunta busca uma atualização. Fechar durante o carregamento não reabre a tela quando os dados chegam. Valores ausentes aparecem como “—”; cidade não encontrada, falhas de rede e limite de previsão produzem mensagens explícitas, sem inventar clima nem trocar a cidade por São Paulo.

## Comando por voz e transcrição

Execute `bash scripts/run.sh` (ou `bash scripts/run.sh --threshold 0.99` para um limiar mais exigente). Diga **“Xupon esculta”**, aguarde o ponto verde e fale o comando. O ponto permanece verde durante a captura e o texto parcial aparece enquanto você fala. Ao encerrar, o painel aguarda a confirmação da ElevenLabs e mostra o texto final da última ativação. Em seguida, o Gemini gera a resposta na mesma área; a síntese pode começar antes de o texto inteiro estar pronto. `↑`/`↓` e `PageUp`/`PageDown` percorrem textos maiores.

Depois de a resposta terminar de tocar, você tem **10 s para continuar falando sem repetir a palavra de ativação**. O Silero confirma o início da fala antes de abrir outra transcrição. Depois dessa janela, diga **“Xupon esculta”** novamente para continuar com o histórico preservado. Durante a voz do assistente, a interrupção automática exige **“Xupon esculta”**; fala comum e ruído não interrompem. **Espaço** para somente a voz e mantém a geração do texto.

No streaming, quando essa janela termina sem nova fala, Xupon toca **uma despedida local**, uma única vez. Há **10 falas para pedidos respondidos** e **10 para pedidos que ainda precisavam de informação**. O grupo vem da decisão contextual do Gemini no último turno: se ele pediu esclarecimento, usa as falas de questão pendente; se respondeu, usa as confirmações de encerramento. Ao continuar a conversa, a próxima resposta define novamente o grupo.

Os roteiros ficam nos presets `farewell` em `config/waiting-audio.json`, com `outcome` igual a `answered` ou `incomplete`. O sorteio respeita os pesos e evita repetir a última fala de cada grupo. “Deixamos isso em aberto. Me chama depois.” é a mais frequente entre as pendentes; a fala sobre o mistério é ocasional. Se faltarem os áudios do grupo escolhido, não substitui por uma despedida do outro grupo. As falas anteriores permanecem salvas, mas saíram do sorteio.

A despedida aparece no painel com a animação roxa da voz, não entra no histórico, não altera seu prazo nem reabre a escuta. Uma nova ativação ou Espaço cancela o áudio. Não toca após falha de resposta, voz ou ferramenta, perda do microfone, interrupção com Espaço ou com `--no-voice`; sem o banco local de presets, encerra a janela silenciosamente.

### Configuração local e repositório

As configurações da conta e do computador não são versionadas. Execute `python3 scripts/setup-config.py` para copiar os seis arquivos `config/*.example.json` para suas versões locais; `setup.sh` e `run.sh` também fazem isso automaticamente, sem sobrescrever arquivos existentes. Configure o projeto Google, o ID da voz ElevenLabs e, se usar esses recursos, os locutores, a saída Windows, a pesquisa OpenCode e os caminhos do Play TV. Pesquisa, identificação de locutor e Play TV vêm desativados nos exemplos, até você configurar suas contas e caminhos.

Chaves permanecem em variáveis de ambiente ou nos arquivos de credenciais externos descritos abaixo. Não coloque credenciais nos arquivos `.example.json`. O Git ignora configurações locais, `.env`, chaves, áudios, modelos, histórico em `data/`, sessões do OpenCode, logs, dependências e executáveis. Os presets de voz e o modelo personalizado de ativação precisam ser gerados ou fornecidos localmente depois de clonar; seus roteiros e os scripts de preparação estão no repositório.

### Persistência da conversa

A **primeira pergunta transcrita** inicia uma conversa com prazo de **60 minutos**. Cada nova pergunta recebida antes do vencimento garante pelo menos **mais 20 minutos a partir daquele momento**, sem encurtar o prazo que já existia: `novo_vencimento = máximo(vencimento_atual, horário_da_pergunta + 20 minutos)`.

| Momento da pergunta | Vencimento da mesma conversa |
| --- | --- |
| Minuto 0 | Minuto 60 |
| Minuto 10 | Continua no minuto 60 |
| Minuto 57 | Estendido para o minuto 77 |

Todas as perguntas e respostas dessa conversa são mantidas e incluídas no contexto enviado ao Gemini, sem o antigo limite de seis trocas. A pergunta é registrada antes da geração da resposta. Silêncio, a palavra de ativação sozinha, respostas do assistente e erros de transcrição não renovam o prazo. Ao vencer, o histórico é descartado e a próxima pergunta inicia outra conversa com 60 minutos.

O estado é salvo em **`data/conversation.json`**, com escrita atômica em segundo plano e permissão `600`. Reiniciar o aplicativo recupera o contexto se ele ainda estiver válido; o tempo continua correndo com o aplicativo fechado. Encerrar a janela de escuta, desconectar o microfone ou interromper a voz não apaga a conversa. Respostas interrompidas levam uma nota no contexto para o assistente não presumir que foram ouvidas inteiras. Não são salvos áudios nem credenciais nesse arquivo. Uma falha de gravação é informada no painel e a conversa continua em RAM.

O painel mostra o tempo restante do **contexto** e a quantidade de perguntas. [config/pipeline.json](config/pipeline.json) define `conversation_initial_minutes`, `conversation_extension_minutes` e `conversation_file`; `followup_seconds` controla apenas a janela de escuta de 10 segundos. A mesma persistência funciona nos pipelines streaming e legacy.

Quando um comando de voz reinicia o contexto (por exemplo, “quero falar de outra coisa” ou “reseta o contexto”), o painel mostra **CONTEXTO REINICIADO · Nova conversa iniciada.** em verde por **8 segundos**, e a linha do prazo destaca **Novo contexto**. O aviso só aparece depois de aplicar o reset; ativações comuns, retomada do histórico salvo e vencimento natural não o acionam. Eventos duplicados ou de uma sessão antiga não renovam o destaque. A área existente de avisos é reaproveitada, inclusive no layout compacto; erros de memória continuam tendo prioridade.

### Identificação do locutor

Uma linha entre o medidor de áudio e a transcrição mostra **Voz conhecida · ID: meu-locutor**, **Voz desconhecida** e o ID retornado, ou o estado da identificação. A cada nova fala o estado anterior é limpo. Rótulos como `speaker_0` identificam somente um falante dentro daquele trecho; não são um cadastro persistente. Falhas de conexão, permissão ou identificação inconclusiva aparecem separadamente e não são tratadas como voz desconhecida.

O cadastro fica em [Speech to Text → Speakers](https://elevenlabs.io/app/speech-to-text/speakers) na ElevenLabs. [config/speakers.json](config/speakers.example.json) contém os IDs exatos reconhecidos pelo projeto, por exemplo `meu-locutor`; ao cadastrar outra pessoa, adicione também seu ID à lista `speaker_ids`. A chave local já utilizada pelo TTS precisa ter **Speech to Text: Access**, no mesmo workspace dos locutores. A lista de locutores da interface exige autorização própria, portanto o aplicativo usa os IDs explicitamente configurados.

Quando a captura termina, uma cópia da fala em PCM mono de 16 kHz é enviada como WAV ao Scribe v2, com `diarize=true` e `use_speaker_library=true`. É **uma requisição adicional de Speech to Text por fala**, sujeita aos créditos/custos da ElevenLabs. A identificação acontece em segundo plano, em paralelo à resposta: a transcrição principal usa o Scribe em tempo real e o Gemini não recebe a identidade. A consulta à Speaker Library permanece separada do streaming de transcrição. Espera inicial sem fala, coleta e demonstração não enviam pedidos de identificação. O áudio auxiliar não é salvo em disco pelo Xupon. A identificação também funciona em `--no-voice`, `--no-answer` e no pipeline legacy; `--no-transcription` a desativa.

Apenas uma correspondência exata entre o ID retornado e a lista configurada aparece como conhecida; uma fala com vários locutores é inconclusiva. Resultados de turnos antigos são descartados e a fila mantém no máximo o último pedido pendente. Para desligar a funcionalidade, use `"enabled": false` em `config/speakers.json`. Referência: [API de transcrição e Speaker Library](https://elevenlabs.io/docs/api-reference/speech-to-text/convert).

### Respostas com Gemini

O texto final de cada ativação é enviado ao **Gemini 3.1 Flash-Lite** (`gemini-3.1-flash-lite`), pelo endpoint `global` do Google Cloud. Perguntas diretas usam uma chamada; pedidos que exigem pesquisa usam uma chamada para decidir, a consulta pelo OpenCode e outra chamada Gemini para redigir a resposta. O painel mostra **VOCÊ**, a transcrição e **XUPON · GEMINI**, com o estado “Gerando resposta…” seguido da resposta. Em telas pequenas, a área rola até a resposta quando ela chega; use `↑` para rever a pergunta.

A geração usa raciocínio `MINIMAL`. A decisão com calendário disponível permite até 4096 tokens para descrever lotes; as demais chamadas normais mantêm o limite de 512 tokens de saída. O Gemini recebe a transcrição final e o histórico válido da conversa: parciais de transcrição, silêncio e falhas não geram pedidos. A API `streamGenerateContent` entrega a resposta por SSE. A primeira rodada escolhe uma função: responder, pedir esclarecimento, consultar clima/calendário, pesquisar ou executar Play TV quando habilitado. Resposta e esclarecimento são escolhas internas, sem chamada a outro serviço. A decisão e o texto vêm na mesma requisição, inclusive com pesquisa desativada. O primeiro resultado só é liberado depois dessa decisão; após clima, pesquisa ou Play TV, a segunda rodada oferece apenas `responder_ao_usuario` para entregar o texto final. Ela não pode executar calendário, pesquisa ou jogos novamente. O calendário usa confirmação direta do banco, sem essa segunda rodada. A resposta é validada antes de seguir ao painel e à síntese; uma resposta em texto simples também é aceita por compatibilidade. Em `--pipeline legacy`, a resposta completa é gerada antes da síntese, usando o mesmo histórico persistente.

Quando falta informação essencial, a escolha de esclarecimento contém uma única pergunta curta sobre o que falta, sem conselho, metáfora, prefácio ou risada. O prompt pede até 12 palavras; o aplicativo rejeita esclarecimentos com mais de 18 palavras, 180 caracteres, várias perguntas ou tags de atuação. A decisão considera o histórico: uma resposta curta que completa uma pergunta anterior não é automaticamente incompleta. As pistas locais de hesitação ajudam na captura, mas não são a única barreira entre um fragmento e os presets normais.

A personalidade em `python/answers.py` apresenta Xupon como um mestre do mal entre os agentes de IA, curioso e paciente para explicar. No dia a dia, a atitude é confiante e prestativa; a arrogância teatral fica para provocações claramente brincalhonas, disputas de brincadeira ou perguntas sobre seu poder. Dúvidas, críticas, correções e tarefas simples não motivam superioridade ou resmungos. Comentários sobre si — nome, identidade, personalidade, poder, genialidade, maldade ou feitos — só aparecem quando o usuário perguntar explicitamente sobre ele. O estilo de voz continua brilhante, teatral e expressivo; seus traços influenciam a maneira de responder sem precisar virar o assunto. Respostas simples continuam curtas; explicações podem se desenvolver quando necessário. A personalidade também funciona com `--no-voice`, sem marcações de voz. A continuidade da conversa é gerenciada por `python/conversation_memory.py`.

O Gemini usa o projeto de `config/cloud.json` (ou `--cloud-project`). A API `aiplatform.googleapis.com` precisa estar habilitada, com faturamento e permissão de inferência. No fluxo streaming, o Gemini prefere Application Default Credentials (ADC), usa o login existente do `gcloud` quando ADC não está configurado e renova o token em segundo plano antes de expirar. Não salva uma chave Google no projeto nem inicia um processo `gcloud` por fala. As conexões de rede são reutilizadas; chamadas têm timeout e erros aparecem no painel. Uma nova ativação cancela o trabalho anterior e seus buffers de áudio; eventos com ID antigo não alteram a conversa atual.

Para usar somente a transcrição, execute `bash scripts/run.sh --no-answer`; esse modo usa ElevenLabs e não exige projeto nem autenticação Google. Os modos `--no-transcription`, `--collect` e `--demo` não enviam pedidos ao Gemini. O uso do Gemini é cobrado separadamente da transcrição, conforme a [tabela oficial de preços](https://cloud.google.com/model-garden/pricing). Referências: [modelo e recursos](https://docs.cloud.google.com/gemini-enterprise-agent-platform/models/gemini/3-1-flash-lite) e [API de geração](https://docs.cloud.google.com/gemini-enterprise-agent-platform/reference/models/inference).

### Pesquisas na internet com OpenCode

Para começar outro assunto e limpar o contexto, diga **“Xupon esculta, quero falar de outra coisa”**. Também são aceitos **“vamos mudar de assunto”**, **“reseta o contexto”** e **“vamos começar do zero”**. O comando é reconhecido localmente antes de enviar a fala ao Gemini: descarta as perguntas/respostas anteriores, cria outro ID de conversa e reinicia o prazo de 60 minutos. O novo assunto pode vir na mesma fala, por exemplo “Quero falar de outra coisa. Qual é a capital do Japão?”. Negações e citações não disparam o comando.

Se houver uma sessão de pesquisa vinculada à conversa anterior, o Xupon desfaz o vínculo salvo e solicita seu encerramento/remoção no OpenCode antes de gerar a nova resposta. Isso não chama modelos do OpenCode. Falhas na limpeza remota são informadas no painel; a nova conversa usa outro contexto mesmo assim. Sessões pessoais do CLI não são alteradas. Play TV já usa sessões isoladas por ação, sem histórico compartilhado entre pedidos. O reset também funciona no modo legacy e é preservado após reiniciar o painel.

O Gemini decide pelo pedido e pelo histórico se precisa da função `consultar_web`: informações atuais, verificação de fontes, leitura de uma URL ou pesquisa explicitamente solicitada. Conversa comum, explicações estáveis, cálculos e conteúdo já fornecido recebem resposta direta. A função aceita somente uma consulta pública; o histórico inteiro, o áudio, a identidade do locutor e as credenciais dos outros serviços não são enviados ao OpenCode.

### Jogos na TV com a skill play-tv

O mesmo Gemini escolhe entre responder, `consultar_web` e `play_tv`, usando a fala e o contexto da conversa. Não há um classificador Jev nem uma chamada adicional só para escolher a ferramenta. “Abre o Majora na TV” aciona Play TV; “pesquisa novidades do Zelda” pesquisa; “o que é Moonlight?” recebe uma explicação. “Abre Zelda” sem uma versão definida pede esclarecimento. “Abre esse então” pode usar o jogo identificado na conversa. O destino TV ou PC precisa ter sido informado; caso contrário, o Xupon pergunta antes de executar. No modo PC a ponte não inicia Sunshine nem pede Moonlight. Há no máximo uma ferramenta por turno.

[config/play-tv.json](config/play-tv.example.json) habilita a função, aponta para a skill do Windows e contém os caminhos dos quatro jogos: Ocarina clássico/Ship of Harkinian, Breath of the Wild/Cemu, Ocarina remake/Lichii e Majora PT-BR/Zelda 64: Recompiled. O agente `xupon-play-tv` inicia sob demanda em um serviço OpenCode separado, carrega somente a skill `play-tv` e usa o modelo já configurado `opencode/glm-5.3-flash`. A cadeia de modelos gratuitos continua exclusiva da pesquisa. O uso dos modelos continua sujeito à cobrança normal dos provedores.

A cada pedido, o serviço relê a skill e `config/play-tv.json`. Quando o conteúdo muda, reinicia somente seu próprio processo OpenCode para invalidar a cópia e o cache interno da skill. O agente recebe o plano com executável, argumentos e destino e deve recusar a execução se ele contrariar a skill. Os caminhos executáveis continuam definidos no JSON: mudanças de instalação precisam ser refletidas nele também. Project64 é bloqueado para Majora na própria ponte; o Recompiled usa o diretório de trabalho indicado na skill. O agente de jogos só pode carregar essa skill e executar o comando exato da ponte Windows atribuído à ativação. A pesquisa continua restrita à web. A ponte valida os arquivos, verifica Sunshine e processos, abre ou reutiliza o jogo e tenta colocar sua janela em primeiro plano. Não fecha outro jogo, escolhe saves, reaplica configurações nem altera pareamentos. Se outro jogo estiver aberto, o Xupon pede que o usuário salve e feche a partida. Ajustes de controles/emuladores descritos na skill ainda não são automatizados por essa ponte.

Os pedidos ficam em `data/play-tv/jobs/`, com estado e resultado gravados em arquivos privados. Cada pedido registra a versão da skill/configuração: se mudar antes da execução, a ponte interrompe o pedido antigo. Chamadas repetidas ao mesmo pedido reaproveitam o resultado; uma operação que ficou incompleta não é repetida automaticamente. Ações Windows são serializadas também entre processos. A confirmação vem da ponte, nunca apenas do texto produzido pelo agente. Cancelar antes da execução invalida o pedido; se a abertura já começou, cancelar não fecha o jogo. Cada ação usa uma sessão de execução isolada, removida ao concluir; as referências da conversa são resolvidas pelo Gemini, e as sessões persistentes de pesquisa continuam independentes.

O painel mostra **Play TV · preparando jogo…**, **ação verificada** ou **precisa de atenção**. Os presets e sons de pesquisa não são usados para abrir jogos. O Xupon orienta a abrir Moonlight na TV e selecionar o PC e Desktop; imagem, som e controle na TV dependem de verificação na sessão atual.

Para conferir os quatro caminhos e processos sem iniciar jogos, execute `.venv/bin/python python/play_tv.py check`. Após instalar esta atualização do código, reinicie com `bash scripts/run.sh`. Mudanças posteriores na skill ou na configuração são lidas no próximo pedido, sem reiniciar o painel. Os testes de roteamento e execução usam ferramentas falsas; a verificação real da integração usa o modo `check`, sem iniciar aplicativos.

### Serviço de pesquisa

O Xupon inicia um processo próprio `opencode serve` ao habilitar respostas e o encerra ao sair. O serviço escuta somente em loopback, com porta dinâmica e autenticação interna. Sua configuração permite apenas `websearch` e `webfetch`. A pesquisa tenta primeiro os **modelos gratuitos disponíveis no provedor OpenCode**, um por vez, e usa **`opencode/glm-5.3-flash` como reserva** se nenhum concluir uma consulta válida. O catálogo precisa indicar preço zero de entrada, saída e demais custos informados, além de suporte a texto e ferramentas; o nome conter “free” não é suficiente. Geração automática de títulos, resumos e compactação ficam desativadas para evitar chamadas auxiliares ao modelo pago. `--no-answer`, `--no-transcription`, coleta e demonstração não iniciam esse serviço; `--no-voice` mantém as pesquisas sem os avisos falados.

As pesquisas da mesma conversa reutilizam **uma sessão do OpenCode**, inclusive ao trocar de modelo ou reiniciar o painel. A sessão acompanha o ID do contexto das falas: 60 minutos inicialmente, estendidos até pelo menos 20 minutos após cada nova pergunta. Quando esse contexto expira, a próxima conversa recebe outra sessão; o OpenCode não mantém um prazo independente. O histórico de pesquisas fica em `data/opencode-research/opencode.db`, com o vínculo da conversa em `session.json`, dentro de diretório privado (`700`; arquivos `600`). O subdiretório `workspace/` também é mantido, pois o OpenCode precisa do mesmo diretório de trabalho para retomar a sessão após reiniciar. Apenas pesquisas concluídas são mantidas: uma tentativa interrompida ou malsucedida é abortada e suas mensagens são removidas antes da próxima tentativa. A validação exige ferramentas e fontes da consulta atual, sem aproveitar evidências antigas para declarar sucesso. Chamadas internas sem um ID de conversa continuam usando sessões temporárias.

A credencial é lida de `OPENCODE_API_KEY`, quando definida, ou do registro `opencode` no arquivo nativo `$XDG_DATA_HOME/opencode/auth.json` (por padrão `~/.local/share/opencode/auth.json`). Para conectar o Console neste WSL, execute `opencode providers login --provider opencode`. O campo opcional `credentials_file` em `config/research.json` permite apontar para outro arquivo nativo `auth.json`; ele contém apenas um caminho, nunca a chave. Só o registro do Console é copiado para o estado temporário do serviço, com permissão `600` e diretórios `700`; a cópia é removida ao encerrar. Configurações, plugins e credenciais de outros provedores não são herdados. Reinicie o painel após conectar ou trocar a credencial.

[config/research.json](config/research.example.json) controla `enabled`, o prazo da pesquisa, o máximo de etapas e a pasta persistente (`session_directory`, por padrão `data/opencode-research`). `prefer_free: true` habilita a ordem gratuitos → reserva; `false` usa o GLM diretamente. O limite total é `timeout_seconds: 120`, com até `free_attempt_seconds: 18` por tentativa gratuita e `fallback_reserve_seconds: 30` reservados ao GLM. O tempo disponível é dividido entre os candidatos restantes, incluindo a limpeza das tentativas; falhas rápidas deixam mais tempo para os próximos. Um modelo com cota esgotada, indisponível, lento demais ou sem fontes válidas cede lugar ao seguinte. A busca para no primeiro sucesso. Se não for possível consultar o catálogo gratuito, usa a reserva e informa isso no painel. Uma nova ativação cancela a tentativa atual e impede iniciar as seguintes.

O CLI precisa estar disponível como `opencode` ou em `~/.opencode/bin/opencode`; foi validado o contrato HTTP da versão **1.17.17**, que difere da documentação mais recente. O catálogo é lido pela rota local `/config/providers`, sem registrar credenciais. A consulta e a resposta têm limites; resultados sem consulta web efetiva ou sem fontes são tratados como falha. O cliente não executa comandos de terminal nem modifica arquivos por solicitação do modelo. Falhas de configuração, cota, conexão ou modelo aparecem na pesquisa sem derrubar o microfone ou as respostas diretas. A gratuidade e a disponibilidade podem mudar conforme o [catálogo do OpenCode](https://opencode.ai/docs/console/models/).

O bloco de resposta mantém **OpenCode · pesquisando na internet…**, **pesquisa concluída** ou **pesquisa falhou** visível mesmo ao rolar o texto. As fontes consultadas aparecem abaixo da resposta, junto do modelo que concluiu a pesquisa, indicação gratuito/reserva e número de tentativas. Esses detalhes ficam no painel; o Gemini recebe somente o conteúdo e as fontes para redigir a resposta. O indicador só aparece se houver uma chamada de pesquisa e é limpo na próxima ativação.

Se a frase de espera normal já terminou, houve pesquisa e nenhum texto de resposta ficou disponível, o Xupon sorteia **uma de nove falas de pesquisa**, sem repetir a última reproduzida. Exemplos: “Vou conferir isso na internet”, “Deixa eu consultar algumas fontes” e “Vou ampliar meus conhecimentos sobre isso na internet”. Esses presets usam a mesma voz ElevenLabs, ficam em `data/waiting-audio` e têm sorteio independente das falas normais. Há uma pausa de 0,4 s entre os áudios. Resposta antecipada, erro de pesquisa, nova ativação ou Espaço suprimem o aviso ainda não iniciado. O player serializa a voz final e os presets; o TTS da resposta só abre após chegar texto para sintetizar.

Depois da fala de pesquisa, toca **digitação com cantarolar em loop** até a voz final ficar pronta. O efeito exato da biblioteca ElevenLabs é **“Rapid keyboard clacking (fast typing like a pro gamer).”**, ID `WXkdCsywkoqlYq3DC6Z0`, já marcado para repetição. Duas tomadas de cantarolar sem palavras, geradas com a voz do Xupon, são misturadas em volume baixo ao teclado. O fundo de 27,48 s repete localmente, sem sobrepor a resposta, e para em erro, nova ativação ou Espaço. O painel mostra “Digitando e cantarolando…”; o fundo não aciona o medidor roxo das falas. No streaming, usa a mesma saída WASAPI e referência de eco, com descarte do som pendente ao cancelar. O modo legacy também repete o fundo e remove seu WAV temporário ao encerrar.

Quando a pesquisa termina com fontes válidas, Xupon sorteia **uma de oito confirmações**, como “Achei”, “Encontrei” ou “Já tenho uma fonte”, sem repetir a última. O fundo para para esse aviso; uma fala de espera já iniciada termina antes dele. A confirmação toca uma única vez, inclusive em pesquisas rápidas, e antecede a resposta final. Enquanto ela toca, a síntese da resposta pode continuar. Se ainda houver espera depois do aviso, o fundo retorna. Falhas, ausência de fontes e eventos de outra ativação não anunciam sucesso.

O teclado original permanece em `data/waiting-audio/research-typing.wav`; a mistura usada pelo painel está em `research-typing-humming.wav` (PCM mono/24 kHz), com hashes e perfil da voz no manifesto. `research_loop.gain` em [config/waiting-audio.json](config/waiting-audio.json) controla o volume (atualmente `0.65`); `research_loop.enabled: false` desativa o fundo. Para recuperar o teclado, execute `.venv/bin/python scripts/download-research-typing.py`: ele baixa o [áudio original da biblioteca](https://api.elevenlabs.io/v1/shared-sound-generations/WXkdCsywkoqlYq3DC6Z0/audio) e converte para o player usando `soundfile` (`.venv/bin/python -m pip install soundfile`). Depois, `.venv/bin/python scripts/generate-research-humming.py` gera apenas as tomadas de cantarolar ausentes ou alteradas e prepara a mistura local. A geração usa créditos ElevenLabs; reproduzir os arquivos salvos não faz novas chamadas. Se o perfil da voz mudar, regenere a mistura para evitar tocar o cantarolar da voz anterior.

Para regenerar apenas os presets ausentes ou alterados, use `.venv/bin/python scripts/generate-waiting-audio.py`; arquivos válidos são reaproveitados. O GLM 5.3 Flash usa a conta do OpenCode Console e está sujeito ao acesso, saldo e cotas desse provedor. Referências: [modelos OpenCode](https://opencode.ai/docs/console/models/), [pesquisa web](https://opencode.ai/docs/websearch/) e [chamadas de ferramentas do Gemini](https://docs.cloud.google.com/gemini-enterprise-agent-platform/models/tools/function-calling).

### Resposta falada

A resposta é enviada progressivamente ao **ElevenLabs**, modelo **Eleven v4** (`eleven_v4`), com a voz personalizada definida localmente em `config/tts.json`. O perfil `xupon-mestre-do-mal-v1` mantém a personalidade vaidosa, teatral e curiosa. A transcrição e a síntese de voz usam a conta ElevenLabs; o Gemini continua responsável pela geração das respostas.

[config/tts.json](config/tts.example.json) define provedor, voz, modelo, idioma `pt`, estabilidade `0.5`, direção base e caminho da credencial, sem conter a chave. A identidade vem da voz criada pelo usuário; o perfil de fala pede português brasileiro, teatralidade, vaidade e dicção clara. As intenções e vocalizações são traduzidas para **Audio Tags** do ElevenLabs. Não são enviados o prompt antigo do Gemini nem direções SSML. A estabilidade `0.5` pede o equilíbrio entre consistência e interpretação, preservando os demais ajustes salvos na voz.

A chave é lida de **`ELEVENLABS_API_KEY`**, quando definida, ou de **`~/.config/xupon/elevenlabs-api-key`**, fora do repositório. O cadastro local usa digitação oculta e salva com permissão `600`. Para cadastrar ou verificar, execute no WSL, na pasta do projeto:

```bash
.venv/bin/python scripts/setup-elevenlabs.py
# Apenas verifica a credencial existente e o acesso à voz; não gera áudio:
.venv/bin/python scripts/setup-elevenlabs.py --check
```

Crie a chave no workspace da voz, com **Text to Speech: Access** para sintetizar, **Speech to Text: Access** para transcrever e identificar locutores e **Voices: Read** para a verificação. O configurador confere o ID antes de salvar, não imprime a chave e não gera síntese paga. A variável de ambiente tem prioridade sobre o arquivo local. Reinicie o painel depois de alterar a configuração ou cadastrar uma chave. A chave Google anterior não é usada para falar.

O fluxo padrão usa o WebSocket **Text to Dialogue** (`/v1/text-to-dialogue/stream-input`), com uma voz e um contexto por resposta. Texto chega conforme é gerado, e PCM mono de 16 bits/24 kHz é reproduzido progressivamente. Se esse transporte não estiver disponível antes de receber qualquer áudio, existe fallback para **HTTP streaming por frases**, mantendo voz e modelo e encadeando os IDs das requisições anteriores. Depois que qualquer áudio foi recebido, uma falha não reinicia a resposta nem troca de provedor. Não há conversão MP3 nem alteração de pitch/velocidade.

O recebimento da voz funciona em uma tarefa independente da reprodução, com limite total de **12 MB de PCM por resposta** (250 s nessa taxa). Assim, ouvir uma fala longa não impede receber o restante do áudio e as mensagens que mantêm a conexão ativa. A fila do player continua curta; Espaço ou uma nova ativação cancelam o recebimento e descartam o áudio pendente. A conclusão exige o marcador final do provedor e o esvaziamento da saída. Falhas de conexão registram somente o tipo do erro, códigos de fechamento e quantidade de áudio em `logs/worker.log`. Referência: [buffers e timeout de conexões WebSocket](https://websockets.readthedocs.io/en/15.0.1/topics/keepalive.html).

Em `--pipeline legacy`, a integração continua usando `POST /v1/text-to-speech/{voice_id}` com `output_format=wav_24000`: espera e valida o WAV completo antes de abrir o player. Nos dois caminhos, a credencial fica no header `xi-api-key`; somente o texto e as direções de interpretação são enviados para síntese.

O texto aparece imediatamente; o painel informa “Gerando voz…”, “Falando” e “Voz concluída”. **Espaço** cancela a síntese pendente ou interrompe a reprodução. Use `bash scripts/run.sh --no-voice` para manter somente a resposta escrita. `--no-answer`, `--no-transcription`, `--collect` e `--demo` também desativam TTS. Falhas de credencial, quota ou áudio mantêm a resposta escrita disponível.

No fluxo streaming, captura, resposta, presets e avisos usam o mesmo **host WASAPI residente no Windows**, preparado por `bash scripts/setup-audio-host.sh`. A reprodução confirma avanço e esvaziamento do dispositivo; o fim da resposta não é inferido apenas do fim da transferência de rede. O PCM das respostas não precisa passar por WAV temporário nem por um processo PowerShell por reprodução.

Entrada e saída seguem automaticamente os **dispositivos padrão do Windows para a função `eConsole`**. O host acompanha notificações de troca ou desconexão, reabre os dispositivos e invalida áudio pendente da configuração anterior. Não há seleção fixa do Logitech. [config/audio.json](config/audio.example.json), com campos `null` por padrão, permanece como configuração do player anterior usado pela coleta e pelo modo legacy; não substitui os dispositivos automáticos do host.

O cancelamento de eco usa **AEC3 local, via Sonora `0.3.0`**, port Rust do processamento de áudio WebRTC M145, com dependências e lockfile fixados em `native/audio-host/`. O loopback da saída fornece a referência para tratar a captura. A detecção de “Xupon esculta” durante a reprodução só fica habilitada quando a referência e os timestamps estão disponíveis; sem essa condição, o detector é suspenso durante a saída e Espaço continua funcionando. Isso precisa ser validado com o microfone, alto-falantes e ambiente reais: testes sintéticos do AEC não comprovam isolamento acústico completo.

Em `--pipeline legacy`, o player Windows/NAudio continua disponível com `python3 scripts/setup-windows-audio.py`; mantém o WAV em `.runtime/tts` até concluir ou cancelar. Nesse fluxo, o detector é suspenso durante a reprodução e por mais 350 ms. Pressione Espaço antes de chamar novamente. `--playback-backend pulse` seleciona o caminho anterior via PulseAudio.

Falhas de síntese ou reprodução mantêm a resposta em texto disponível. Cancelar descarta o resultado, mas não desfaz uma requisição já enviada ao ElevenLabs. A síntese usa o plano e os créditos da conta ElevenLabs, separadamente dos serviços Google. Referências: [Text to Dialogue WebSocket](https://elevenlabs.io/docs/api-reference/text-to-dialogue/ttd-websocket), [HTTP streaming](https://elevenlabs.io/docs/api-reference/text-to-speech/stream), [continuidade entre requisições](https://elevenlabs.io/docs/eleven-api/guides/how-to/text-to-speech/request-stitching), [Audio Tags](https://elevenlabs.io/docs/overview/capabilities/text-to-speech/best-practices) e [autenticação](https://elevenlabs.io/docs/api-reference/authentication).

### Falas durante a espera

Os 20 presets originais ficam em `data/waiting-audio/`, gerados com a mesma voz ElevenLabs das respostas. **15 continuam no sorteio**: os cinco que comentam a própria genialidade, poder, feitiços ou obra foram retirados da configuração, preservando os WAVs. Os ativos misturam frases de espera, “Hmm…”, risadinhas, suspiro e inspiração com interjeições. Os roteiros e as marcações de interpretação estão em [config/waiting-audio.json](config/waiting-audio.json).

Depois de concluir a transcrição, o painel aguarda **pelo menos 1 segundo e a decisão contextual do Gemini**. No streaming, os presets normais ficam bloqueados enquanto essa decisão não chega. Se a intenção for pedir esclarecimento, permanecem bloqueados durante todo o turno: só a pergunta curta é falada. Para uma resposta ou ferramenta válida, se a voz final ainda não estiver pronta, sorteia **um preset normal por ativação**, sem repetir o último reproduzido. Uma pesquisa demorada pode acrescentar o aviso específico de internet descrito acima. Se a voz final chegar antes, não toca o preset; se o preset já começou, termina antes da resposta, sem sobrepor áudio. O painel mostra qual preset está tocando e mantém a proteção contra eco. O modo legacy conserva o agendamento anterior dos presets.

Se o **texto completo da resposta ficar pronto em menos de 300 ms**, contados do início da geração, o streaming dispensa a fala de espera durante todo o turno, mesmo que o TTS demore para entregar áudio. Apenas receber o primeiro trecho rapidamente não basta. O agendamento respeita um piso de 300 ms mesmo com `delay_ms` menor, para avaliar essa condição antes de começar o preset; o atraso configurado continua valendo quando for maior. Isso não altera os sinais de atenção durante a captura nem as despedidas.

**Espaço** interrompe o preset e cancela também a voz da resposta daquela ativação; a resposta escrita continua disponível. Uma nova ativação cancela a espera anterior. `--no-voice` também desliga os presets. Em `config/waiting-audio.json`, `enabled: false` desliga somente as falas de espera e `delay_ms` ajusta o atraso.

Os WAVs são reutilizados localmente: **reproduzir um preset não faz chamadas nem consome créditos de síntese**. Para gerar arquivos ausentes ou atualizar roteiros/voz, execute explicitamente:

```bash
.venv/bin/python scripts/generate-waiting-audio.py
```

Esse comando usa os créditos ElevenLabs apenas para gerar arquivos ainda não válidos para a configuração atual. Pode ser retomado: valida o áudio e o hash do roteiro/voz antes de reutilizar cada arquivo. O painel nunca gera presets automaticamente; arquivos ausentes, corrompidos ou de outra configuração são ignorados. O manifesto local identifica a voz, o roteiro e o WAV, sem armazenar a chave.

### Aviso de falha do serviço

No pipeline streaming, falhas de transcrição, geração da resposta ou síntese de voz tocam um aviso local com **Gabriel – Casual**, voz masculina jovem em português brasileiro, diferente do Xupon: “Infelizmente, algo deu errado ao enviar sua solicitação ao Xupon. Tente novamente mais tarde. Se o serviço continuar sem responder, é melhor falar com o criador.” A causa técnica continua no painel. O aviso não entra no histórico, respeita `--no-voice`, Espaço e nova ativação, e usa a mesma saída sem sobreposição. Uma falha no próprio dispositivo de saída pode impedir sua reprodução.

Gere uma vez com `.venv/bin/python scripts/generate-error-audio.py`. O WAV e seu manifesto ficam em `data/system-audio/`, fora do Git; a reprodução funciona sem rede e não gera nova cobrança de síntese. Quando o Gemini retorna várias ferramentas na decisão inicial, há uma única tentativa adicional **antes de executar qualquer operação**. Se ainda não escolher uma função, o pedido falha sem executar as chamadas conflitantes.

### Reações nas respostas

As instruções em `python/reactions.py`, usadas pelo gerador de respostas, pedem intenções de fala conforme o contexto, com no máximo três mudanças de interpretação, duas vocalizações e duas pausas por resposta. Esses limites são orientações ao modelo. Cálculos e respostas objetivas permanecem diretos. O aplicativo converte as marcações locais para direções em inglês e vocalizações do ElevenLabs; essas marcações não aparecem no painel. O painel mostra apenas as palavras da resposta.

| Marcação | Tratamento no Xupon |
|---|---|
| `[ameaca]` | Ameaça teatral controlada, registro mais baixo e vogal da palavra decisiva alongada. |
| `[proclamacao]` | Projeção solene e crescente, com peso na palavra decisiva do trecho. |
| `[ofendido]` | Em provocação claramente brincalhona: fala mais rápida e aguda, palavras curtas e consoantes firmes. |
| `[encantado]` | Curiosidade e entusiasmo, com explicação paciente e clara. |
| `[triunfo]` | Orgulho expansivo ao resolver um problema. |
| `[resmungo]` | Aborrecimento fingido durante uma brincadeira, com energia e entonação que caem no final. |
| `[espanto]` | Direção `[surprised]`. |
| `[sussurro]` | Pede uma interpretação suave e sussurrada no estilo. |
| `[enfase]` | Pede ênfase moderada, sem gritar. |
| `[risada]` | Vocalização breve `[chuckles]`. |
| `[gargalhada]` | Vocalização aberta `[laughing]`. |
| `[suspiro]` | Vocalização `[sighs]`. |
| `[pausa curta]`, `[pausa]` | Evento `[short pause]`. |
| `[pausa longa]` | Evento `[long pause]`. |
| `[normal]` | Pede a retomada de um tom neutro com `[neutral tone]`. |

Mudanças de interpretação valem até a próxima marcação de estilo ou `[normal]`; todos os trechos usam a mesma voz personalizada. O parser incremental guarda marcações incompletas entre os deltas do Gemini: fragmentos como `[ris` não aparecem no painel nem são enviados à voz antes de completar a marcação. Também são aceitos os eventos do Tuiuminal: `[laugh]`, `[chuckle]`, `[sigh]`, `[gasp]`, `[breath]`, `[cough]`, `[throat-clearing]`, `[short pause]` e `[long pause]`, além dos aliases anteriores. Risadas e suspiros não acrescentam “Ha, ha!” ou “Ah...” ao texto. **A interpretação e a duração das pausas são generativas e podem variar.** Apenas marcações conhecidas viram controles; colchetes desconhecidos viram parênteses no texto enviado à voz, preservando o original no painel. Com `--no-voice`, as instruções não pedem marcações de interpretação.

### Fim da captura e avisos

No fluxo streaming, o fim do comando é decidido localmente:

- **Silero VAD v6.2.3** (ONNX/CPU) analisa blocos de 32 ms. Exige 96 ms consecutivos para confirmar fala, com limiar de entrada 0,60 e continuidade 0,35. Estalos isolados não reiniciam o contador.
- Após **500 ms sem fala**, o **Smart Turn v3.2** avalia até os últimos 8 s de áudio. Uma probabilidade de conclusão maior que `0.5` encerra um pedido completo. Pistas textuais de hesitação (como “uma dúvida em… é…”) ou prosódia inconclusa concedem até **8 s de pausa**, ajustáveis em `config/pipeline.json` (`hesitation_seconds`, de 4 a 15). Pedidos completos mantêm o encerramento rápido, com limite normal de 2.500 ms. Enquanto o primeiro parcial não chega, aguarda até 5 s de pausa para não cortar uma frase antes de conhecer seu texto. Os prazos são arredondados pelos blocos de áudio e incluem a duração da inferência.
- A inferência Smart Turn roda em outra thread, com uma avaliação ativa e no máximo uma pendente. Se a voz voltar, resultados calculados sobre a pausa anterior são descartados. O microfone continua sendo lido durante a inferência.
- **2 s sem palavras novas no STT geram um aviso**, sem concluir uma frase ainda em andamento. **10 s sem progresso geram erro de transcrição**, exceto durante uma pausa de raciocínio já reconhecida, que tem seu próprio limite. Texto vazio, duplicatas e mudanças apenas de pontuação ou maiúsculas não reiniciam esse prazo. Os resultados de segmentos da ElevenLabs não substituem a decisão local. O streaming usa `commit_strategy=manual`: o coordenador encerra a captura e solicita o texto final.

O modelo `models/smart-turn-v3.2-cpu.onnx` e sua licença são baixados por `scripts/download-models.py` com revisão fixa e SHA-256 verificado. Usa ONNX Runtime CPU e extração de características com `transformers==4.57.6`, sem precisar de PyTorch ou GPU. Se o modelo não estiver disponível ou falhar, o painel informa a limitação e usa **1 s de silêncio local** para encerrar; a coleta de amostras não depende desse modelo.

Após a ativação, há **5 s para começar a falar**, sem abrir STT enquanto não houver fala confirmada. Ao confirmar o início, o envio inclui até 320 ms anteriores aos primeiros fonemas; o silêncio de espera mais antigo não ocupa a fila de rede. Uma palavra que começa junto ao limite recebe os 96 ms necessários para confirmação. O limite absoluto do comando é **30 s**. Uma nova ativação fica bloqueada enquanto o comando atual está sendo capturado/finalizado. O envio não bloqueia o microfone; filas e espera pelo resultado final têm limites. Parciais podem mudar e não são apresentados como texto final em caso de falha.

Em **`--pipeline legacy`**, a transcrição também usa ElevenLabs, com encerramento após 1 s de silêncio local ou 2 s sem texto novo, pelo primeiro limite atingido. Apenas a espera pelo primeiro texto tem tolerância de 5 s, pois o Scribe começa a processar após acumular cerca de 2 s de áudio. Depois do primeiro texto, o prazo volta a 2 s. Nesse modo, o prazo de texto pode encerrar uma fala se a transcrição atrasar.

No streaming, uma hesitação recebe um **“hmm”, “sim” ou “ok” após cerca de 2,5 s de pausa**, escolhido entre os presets de finalidade `listening`, sem repetição imediata e com intervalo mínimo de **2,5 s entre inícios dos avisos**, inclusive entre ativações. A transcrição e o microfone continuam ativos: esses sinais não finalizam o turno, não entram no histórico e não renovam a pausa. O som para se a pessoa retomar a fala. O host usa a referência da saída no AEC; sem full duplex com cancelamento de eco, mantém apenas a espera visual. Os presets são locais: `scripts/generate-waiting-audio.py` gera os ausentes uma única vez.

Quando a pausa de raciocínio chega ao limite, finaliza a transcrição e pede ao Gemini **uma pergunta curta e contextual**, como “Uma dúvida sobre o quê?”. Esse turno não disponibiliza pesquisa nem Play TV e não toca a fala comum de espera. A pergunta e a resposta continuam no mesmo contexto; depois, a janela habitual de continuação permite responder sem repetir a ativação. O limite absoluto de captura continua sendo 30 s. As pistas textuais são heurísticas conservadoras, não uma garantia de compreensão: a entonação, o idioma e erros do STT podem afetar a decisão.

No modo **legacy**, permanece o aviso de duas notas após 500 ms de pausa ou 1 s sem texto novo, com intervalo compartilhado de 3,5 s. Esse modo conserva o encerramento anterior; a escuta ativa com fala simultânea pertence ao pipeline streaming com AEC.

O painel inferior **ÚLTIMO AVISO SONORO** mostra a fala e seu motivo, por exemplo `Hmm… · Pausa para concluir o raciocínio · continuo ouvindo`. No legacy, mostra o motivo do bip e o tempo observado. O motivo só aparece após o reprodutor confirmar o som; avisos suprimidos pelo intervalo mínimo ou falhas de reprodução não geram uma nova indicação. O último motivo permanece após a transcrição e é limpo na próxima ativação. A onda fica roxa durante a fala de atenção e volta ao microfone quando ela termina.

O bip legado usa duas notas ascendentes (660 e 880 Hz, 240 ms), com entrada e saída suaves. No streaming, as falas de atenção usam a saída compartilhada do host WASAPI e a mesma referência de eco dos outros sons. A reprodução não bloqueia a captura nem depende da campainha do terminal. Avisos atrasados e pedidos recebidos após o fim da captura são descartados; uma falha de saída é informada sem interromper a transcrição.

Essa combinação reduz a influência de ventilação, chiado e pequenos impactos, mas não identifica o dono da voz: TV, música com voz e outras pessoas ainda podem contar como fala. Voz muito baixa ou pausas longas também exigem validação no ambiente real. Os limiares acima pertencem ao fim do comando; o ajuste `+`/`-` da interface continua controlando apenas a ativação de **“Xupon esculta”**.

A implementação usa [Silero VAD](https://github.com/snakers4/silero-vad/tree/v6.2.3) e [Smart Turn](https://github.com/pipecat-ai/smart-turn), com o [modelo oficial v3.2](https://huggingface.co/pipecat-ai/smart-turn-v3). A regra anterior de progresso das palavras foi inspirada no [intervalo entre palavras do Deepgram](https://developers.deepgram.com/docs/understanding-end-of-speech-detection), sem usar a API desse serviço.

A transcrição usa **ElevenLabs Scribe v3 Live** (`scribe_v3_live`), em português (`language_code=pt`), com PCM mono de 16 bits/16 kHz pelo WebSocket `/v1/speech-to-text/realtime`. Parciais atualizam o painel enquanto você fala; somente a transcrição confirmada inicia uma resposta. A chave é a mesma utilizada pelo TTS, com a permissão **Speech to Text: Access**. Não é necessário ativar Google Speech-to-Text. Referências: [API em tempo real](https://elevenlabs.io/docs/api-reference/speech-to-text/v-1-speech-to-text-realtime) e [finalização dos segmentos](https://elevenlabs.io/docs/eleven-api/guides/how-to/speech-to-text/realtime/transcripts-and-commit-strategies).

Quando o comando termina com menos de 2 s de áudio enviado, o cliente completa o trecho com silêncio antes de solicitar a confirmação. Isso acontece após o encerramento local, sem prolongar a captura do microfone nem alterar o áudio usado para identificar o locutor.

Configure o ID do seu projeto Google em `config/cloud.json` para o Gemini; use `config/cloud.example.json` como modelo. Para entrar pela conta do CLI, execute `gcloud auth login --no-launch-browser`; ADC configurado tem prioridade no fluxo streaming. `--cloud-project ID` ou `GOOGLE_CLOUD_PROJECT` substituem o projeto do arquivo e afetam a geração de respostas, não a transcrição.

O áudio só é enviado ao STT depois de uma ativação ou de fala confirmada na janela de continuação. Na ativação, o buffer recupera os blocos posteriores à confirmação da palavra; na continuação, preserva até 320 ms anteriores à confirmação do início da fala. A espera silenciosa da janela não mantém uma transcrição aberta. Os modelos locais e suas licenças são baixados pelo setup com SHA-256 verificado. A rede roda fora do loop de captura. O áudio dos comandos não é salvo em disco; perguntas e respostas são persistidas no arquivo da conversa até seu vencimento. As métricas locais guardam tempos e estados, sem conteúdo da conversa. A transcrição usa os créditos/custos da conta ElevenLabs, conforme a [tabela de preços](https://elevenlabs.io/pricing/api).

Para usar apenas a ativação local, execute `bash scripts/run.sh --no-transcription`. O modo `--collect` continua destinado às gravações de treinamento e não usa serviços de nuvem. Falhas de conexão, chave, cota ou permissão aparecem na área de transcrição; uma falha de rede permite tentar outra ativação. Se a chave não estava disponível ao iniciar, cadastre-a e reinicie o painel.

## Coletar as 200 gravações para treinamento

```bash
bash scripts/run.sh --collect
```

Esse modo não exige modelo treinado. Começa com o microfone **parado** e mostra `0 / 200` (ou o total já salvo). Cada ciclo **Gravar → Parar e salvar** cria uma amostra; diga “Xupon esculta” uma vez em cada gravação. No painel principal, os cliques funcionam em **qualquer posição**, sem precisar acertar um botão.

| Controle | Ação |
| --- | --- |
| Clique esquerdo em qualquer ponto do painel | Inicia ou encerra uma gravação |
| Clique direito | Apaga **somente a última gravação**, uma única vez |
| Clique do meio | Reproduz a última gravação; repita para parar a reprodução |
| `L` | Abre/fecha a lista completa |
| `↑` / `↓`, roda do mouse ou clique em uma linha | Seleciona uma amostra na lista |
| `Enter` ou botão **Ouvir selecionado** | Reproduz a amostra selecionada |
| `Esc` na lista | Volta ao painel |
| `Espaço` / `P` / `Backspace` | Alternativas de teclado para gravar, reproduzir a última e apagar a última |
| `Q`, `Ctrl+C` ou `Esc` no painel | Sai; uma gravação válida em andamento é finalizada e salva |

Os controles do painel indicam o botão físico: **ESQ grava, DIR apaga, MEIO ouve**. Use `L` para abrir a lista. Dentro da lista, o esquerdo seleciona uma linha ou aciona **Ouvir selecionado / Voltar**, sem iniciar gravações. **Direito e meio continuam agindo sobre a última amostra**, não sobre a linha selecionada. Não é possível apagar ou reproduzir enquanto uma gravação estiver em andamento. Iniciar uma gravação interrompe uma reprodução.

Se clicar no meio logo após parar, a reprodução espera o salvamento terminar e toca a nova amostra. Uma gravação descartada não faz tocar a anterior por engano. Pedidos de reprodução bloqueados mostram o motivo na tela.

As amostras ficam em **`data/xupon/*.wav`**, em PCM mono, 16 bits, 16 kHz. Para outra pasta: `bash scripts/run.sh --collect --samples-dir /pasta/das/amostras`. O contador e a lista são recuperados dos WAVs válidos ao iniciar; `L` também atualiza a lista. O botão de gravação fica bloqueado ao atingir 200 amostras.

A trava de exclusão é persistida em `.collection.json`. Após apagar a última, não é possível continuar apagando as anteriores, nem reabrindo o aplicativo: é necessário salvar uma **nova** gravação para liberar outra exclusão. Reproduzir ou abrir a lista não libera exclusões. Mantenha esse arquivo junto dos WAVs. O arquivo `.session.lock` impede dois coletores de modificar a mesma pasta simultaneamente.

Gravações com menos de 0,35 s são descartadas com aviso. Ao chegar a 10 s, a gravação é encerrada e salva automaticamente. Perda de áudio descarta a amostra com erro, sem alterar as gravações anteriores. A gravação não é filtrada pelo reconhecimento de fala: ouça as amostras e descarte a última se estiver ruim. O painel coleta exemplos; o treinamento do classificador é a etapa seguinte, descrita no guia.

O layout de coleta requer ao menos 60 colunas × 22 linhas. Use um terminal com suporte a eventos de mouse; os atalhos de teclado funcionam mesmo se o terminal interceptar cliques. `data/` é ignorada pelo Git.

Se o clique do meio não causar nenhuma mudança, saia com `Q` e execute `python3 scripts/check-mouse.py` na mesma sessão de terminal/SSH. Clique com cada botão e pressione `Q`: o teste mostra quais cliques chegaram e salva `logs/mouse-check.log`, sem capturar áudio nem registrar texto digitado. `MEIO: pressionou` confirma que o evento chegou pelo terminal; se apenas os outros botões aparecem, o bloqueio ocorre antes do aplicativo. `P` também reproduz a última amostra. Por SSH, o áudio é reproduzido no dispositivo da máquina que executa o coletor, não é transmitido pelo terminal.

## Instalação (Linux / Ubuntu / WSL)

Requisitos: Rust stable atual, compilador C/linker, Python **3.11 ou 3.12** e PortAudio. O pipeline streaming usa WSL/Windows x86_64 e o host de áudio preparado abaixo. Linux sem Windows pode usar `--pipeline legacy`. SpeexDSP é necessário somente para `--denoise`; a reprodução legacy pelo WSLg usa `pacat` de `pulseaudio-utils`. A palavra de ativação, o VAD, o Smart Turn e o AEC rodam localmente na CPU. A transcrição requer internet e uma chave ElevenLabs com **Speech to Text: Access**. A geração de respostas também requer o projeto Google com Gemini habilitado. `--no-transcription` permite executar o detector offline depois de instalar dependências, modelos e o host.

```bash
sudo apt update
sudo apt install build-essential python3-venv libportaudio2 libspeexdsp1
# Instale Rust seguindo https://rustup.rs, se cargo ainda não existir.
bash scripts/setup.sh
bash scripts/setup-audio-host.sh  # WSL/Windows: host residente do pipeline streaming
cargo run --release --locked
# Linux sem Windows ou comparação com o fluxo anterior:
# cargo run --release --locked -- --pipeline legacy
```

`setup.sh` cria `.venv`, instala o openWakeWord 0.6.0 e baixa os modelos compartilhados de áudio, Silero VAD e Smart Turn com verificação SHA-256. O classificador personalizado `models/xupon.onnx` precisa ser fornecido separadamente. Usa ONNX; a dependência TFLite do pacote upstream é intencionalmente omitida com `--no-deps`, pois não há wheel adequado para todas as versões de Python. As dependências efetivamente usadas estão em `python/requirements.txt`.

`setup-audio-host.sh` compila o processo Windows a partir do WSL Ubuntu x86_64, sem `sudo`. Requer `curl`, `dpkg-deb` e `sha256sum`; prepara Rust `1.100.0` quando necessário e baixa pacotes fixos de MinGW `13.2.0`/Binutils `2.41`, com SHA-256 verificado, em `.runtime/audio-host/toolchain`. Compila `native/audio-host/` com `--locked` para `x86_64-pc-windows-gnu` e grava `.runtime/audio-host/xupon-audio-host.exe`. O executável, seu hash e licenças ficam nessa pasta local, ignorada pelo Git. A interoperabilidade WSL precisa permitir iniciar executáveis Windows.

Execute os comandos a partir desta pasta. A aplicação procura `.venv/bin/python` (`.venv/Scripts/python.exe` no Windows); para outro ambiente, use `--python /caminho/do/python`. O backend Python é embutido no binário Rust; os modelos e o ambiente Python continuam sendo externos.

## Testar a tela imediatamente

```bash
cargo run --locked -- --demo
```

Não exige Python, modelos ou microfone. Pressione **espaço** para simular a confirmação. A tela identifica explicitamente que é uma demonstração.

## Testar outro modelo de referência

Há um teste opcional com o modelo oficial **“hey jarvis”**:

```bash
.venv/bin/python scripts/download-models.py --test-model
cargo run --release --locked -- --model models/hey_jarvis_v0.1.onnx --word "hey jarvis"
```

Diga “hey jarvis”. Esse teste valida a integração com um modelo pronto; **não reconhece Xupon**. `--word` apenas muda o texto da interface; o que é reconhecido é determinado pelo treinamento do arquivo ONNX.

Depois de exportar o modelo customizado, copie-o para `models/xupon.onnx` e execute o comando padrão. Os arquivos `melspectrogram.onnx` e `embedding_model.onnx` devem ficar na mesma pasta do classificador. Para outra pasta: `python3 scripts/download-models.py --output /pasta/dos/modelos`.

## Microfone e sensibilidade

```bash
cargo run --locked -- --list-devices
cargo run --release --locked -- --device 2
bash scripts/run.sh --threshold 0.85 --confirm-frames 3 --cooldown-ms 2500
```

No streaming, a entrada e a saída padrão `eConsole` do Windows são acompanhadas automaticamente, inclusive durante trocas. O host captura na taxa nativa, trata o eco com a referência de loopback e entrega PCM mono de 16 bits/16 kHz; o openWakeWord recebe blocos de 80 ms. O modo RAW é solicitado ao driver, mas dispositivos virtuais ou drivers podem não oferecê-lo; o estado `raw_capture` informa o resultado.

`--list-devices` mostra a entrada e a saída padrão do Windows usadas pelo pipeline streaming. `--pipeline legacy --list-devices` lista as entradas PortAudio usadas pela coleta e pelo modo legacy. `--device 2` seleciona uma delas e entra no fluxo legacy: nesse caminho, a entrada padrão é escolhida na abertura e a conversão contínua usa SoXR. Reinicie para aplicar mudanças manuais de seleção.

Na **coleta**, a voz é salva por padrão **sem redução de ruído ou ganho automático**. O sinal passa apenas pela conversão para mono e reamostragem contínua; filtros de ruído podem alterar o timbre e produzir artefatos em falas curtas. Essa captura usa blocos de 20 ms e solicita 200 ms de latência ao dispositivo. O AEC do novo host pertence ao assistente streaming e não reescreve as amostras de treinamento.

A redução de ruído do [SpeexDSP](https://www.speex.org/docs/api/speex-api-reference/group__SpeexPreprocessState.html) fica disponível como opção: `bash scripts/run.sh --collect --denoise --samples-dir data/comparacao-filtro`. Ela inclui filtro de graves abaixo de 70 Hz e supressão de até 20 dB, sem ganho automático. Ao usar um modelo treinado com essa opção, mantenha o mesmo tratamento na detecção com `--denoise`. `--raw-audio` continua aceito e equivale ao padrão sem filtro. Áudios anteriores não são reescritos.

Na **coleta e no fluxo legacy no WSL**, `--playback-backend auto` tenta reproduzir o WAV original pelo **Windows/WASAPI**, usando NAudio 2.2.1. Essa saída também evita o servidor de som do WSLg. A preparação local é `python3 scripts/setup-windows-audio.py`, também executada por `setup-audio-wsl.sh`: baixa duas bibliotecas com SHA-256 verificado em `.runtime/windows-audio`, sob [licença MIT](licenses/NAudio.txt), sem instalar nada globalmente. O Windows precisa conseguir acessar a pasta via `wslpath`.

O player de amostras aguarda confirmação de avanço antes de indicar reprodução. Usa a saída multimídia padrão do Windows, salvo escolha explícita em `config/audio.json`, e informa seu nome; clique do meio ou `P` toca/para, e a lista usa a mesma saída. O cancelamento usa um arquivo de controle próprio, não a entrada redirecionada do PowerShell. Se o Windows não iniciar na coleta, o modo automático usa PulseAudio e **avisa na tela**. Para diagnosticar somente essa saída nativa, use `--collect --playback-backend windows`. O motivo de falhas fica em `logs/worker.log`, com prefixo `Playback:`.

Para comparar com a saída Linux, use `bash scripts/run.sh --collect --playback-backend pulse`. Essa opção usa `pacat` diretamente no PulseAudio, com reamostragem e transição de 5 ms nas extremidades, sem modificar o WAV salvo. Ela aguarda o esvaziamento do buffer. O teste de retorno pelo monitor confirmou a preservação do sinal nessa rota, mas esse monitor fica **antes** da saída física do Windows e não comprova a qualidade final do som do WSLg. Se faltar `pacat`, execute `bash scripts/setup-audio-wsl.sh`. Fora do WSL, o padrão continua usando SoundDevice.

O padrão agora exige **score ≥ `0.80` em três blocos consecutivos** de 80 ms. Uma queda abaixo do limiar reinicia a confirmação; um pico isolado não ativa. O score precisa cair abaixo de 60% do limiar para rearmar e o intervalo mínimo entre ações continua em 2 s. Blocos recebidos durante esse intervalo não contam para a próxima confirmação.

No painel de detecção, **`+` aumenta a exigência** e **`-` a reduz**, em passos de `0.01` (de 1 em 1 na escala de 0 a 100), permitindo escolher `0.99`. `=` também aumenta, sem precisar de Shift. O painel mostra o score atual, o mínimo exigido e o progresso da confirmação. O ajuste descarta a confirmação parcial e preserva o bloqueio de repetição. As teclas afetam somente a sessão atual; use `bash scripts/run.sh --threshold 0.99` para já abrir em 99. `--confirm-frames` aceita de 1 a 25 blocos; mais blocos exigem uma resposta sustentada por mais tempo.

O score é a resposta do classificador entre 0 e 1, **não uma porcentagem de semelhança ou uma probabilidade calibrada**. Um corte maior pode reduzir ativações indevidas, mas também perder chamadas reais; `0.80` é um ponto de partida mais rigoroso, não uma calibração comprovada. O [openWakeWord recomenda ajustar o limiar no ambiente de uso](https://github.com/dscripka/openWakeWord#threshold-scores-for-activation). Se outras falas também produzirem scores altos e sustentados, será necessário melhorar o treino com exemplos negativos, incluindo essas falas, e avaliar em gravações separadas do treino. O ajuste não treina nem modifica o ONNX.

## WSL e diagnóstico

O pipeline streaming comunica Python no WSL com `.runtime/audio-host/xupon-audio-host.exe` por pipes locais. Captura e reprodução não passam pelo WSLg. Se faltar o executável, execute `bash scripts/setup-audio-host.sh`; erros do host ficam em **`logs/audio-host.log`**, e erros do worker em **`logs/worker.log`**. Os nomes dos dispositivos e o estado de reconexão aparecem no painel. Ao trocar ou desconectar a entrada/saída padrão, o host cancela os buffers pendentes, reinicia o AEC e tenta reabrir os dispositivos a cada 500 ms. Um comando interrompido deve ser repetido; a janela de escuta é encerrada, enquanto o histórico válido e a última resposta visível permanecem.

Para **coleta e modo legacy**, o microfone do Windows precisa estar acessível ao Linux. No assistente legacy sem `--device`, a captura usa `pacat --record` diretamente no PulseAudio do WSLg, com a fonte padrão `@DEFAULT_SOURCE@`; coleta e seleção explícita usam SoundDevice. Para preparar essas dependências globalmente:

```bash
sudo apt install libasound2-plugins pulseaudio-utils
pactl info
pactl list short sources
```

Para a coleta ou seleção explícita via PortAudio/ALSA, se necessário, configure no seu `~/.asoundrc` (preservando qualquer configuração existente):

```text
pcm.!default { type pulse }
ctl.!default { type pulse }
```

O `PULSE_SERVER` normalmente é fornecido pelo WSLg. Confira se aponta para o socket existente, tipicamente `unix:/mnt/wslg/PulseServer`. Entradas com nome `monitor` costumam representar a saída do computador; selecione a entrada do microfone. Essas configurações são do caminho anterior; o host streaming acessa WASAPI diretamente. O caminho de instalação usado neste projeto é WSL/Ubuntu com Python 3.12.

### Preparar coleta e modo legacy sem bibliotecas de áudio globais

Com o binário e o ambiente Python já preparados, no Ubuntu 24.04/WSLg x86_64:

```bash
bash scripts/setup-audio-wsl.sh
bash scripts/run.sh --pipeline legacy
# Para gravar amostras:
# bash scripts/run.sh --collect
```

O primeiro comando baixa e extrai as bibliotecas em `.runtime/audio`, ignorada pelo Git. O segundo usa essas bibliotecas e conecta a entrada padrão do WSLg apenas para este processo, sem modificar `~/.asoundrc`. Para listar os dispositivos desse caminho, use `bash scripts/run.sh --pipeline legacy --list-devices`.

`--demo` significa que **a aplicação não captura áudio**, mesmo com o microfone fisicamente ligado. Para ouvir, saia com `Q` e execute `bash scripts/run.sh` sem essa opção. Sem `models/xupon.onnx`, o estado esperado é **“Ouvindo · aguardando modelo”**, e o nível de áudio varia com os sons recebidos.

Falhas de dependências, dispositivo, modelo ou perda de áudio aparecem na tela. No **assistente legacy**, uma conexão encerrada, perda de dados ou 1,5 s sem amostras inicia a reconexão automática. O painel mostra **MICROFONE · RECONECTANDO** e só volta a indicar entrada ativa quando recebe áudio novamente. Há um intervalo de 500 ms entre tentativas e limite de três falhas consecutivas; dez segundos de captura estável renovam esse limite. A transcrição incompleta é descartada e deve ser repetida. O watchdog da interface dá até 15 s para a recuperação. Nesse caminho, a entrada padrão é reaberta ou o mesmo índice de `--device` é preservado.

## Organização e próxima ação

- `src/main.rs`: loop da interface, teclado e ciclo de vida do processo.
- `src/ui.rs`: tela Ratatui.
- `src/app.rs`: estado e **`on_wake`**, ponto para integrar a próxima ação do assistente.
- `src/detection.rs`: limiar, confirmação e controle de repetição.
- `src/worker.rs`: inicia o Python e recebe eventos JSON por pipe local; mantém os módulos Python embutidos no binário.
- `python/worker.py`: seleciona streaming/legacy, lê áudio e executa a inferência openWakeWord.
- `python/pipeline.py`: turnos, contexto temporário, janela de continuação, filas limitadas, cancelamento e métricas.
- `python/conversation_memory.py`: histórico persistente, prazo inicial de 60 minutos e renovação mínima de 20 minutos.
- `python/people.py` e `python/people_workflow.py`: perfis Markdown, contexto pessoal e confirmação de autoria antes de criar eventos.
- `python/calendar_service.py` e `src/calendar.rs`: calendário persistente, feriados, operações em lote e sobreposição na TUI.
- `python/ntfy_onboarding.py` e `python/calendar_reminders.py`: teste de dez minutos, confirmação no perfil, agendamento e cancelamento dos lembretes.
- `python/ntfy_settings.py` e `src/ntfy.rs`: configuração por teclado/voz, estado dos perfis e QR codes das lojas.
- `python/streaming.py`: Gemini SSE, ElevenLabs WebSocket e fallback HTTP por frases.
- `python/research_routing.py`: decisão contextual do Gemini e retorno da pesquisa para a resposta final.
- `python/opencode_research.py` e `config/research.json`: serviço OpenCode residente, pesquisas web, sessões isoladas e cancelamento.
- `python/reactions.py`: parser incremental que separa texto visível e direções para a voz.
- `python/cloud_auth.py`: cache e renovação de credenciais Google para o Gemini.
- `python/audio_host.py` e `native/audio-host/`: IPC de áudio, WASAPI residente, dispositivos automáticos e AEC3 Sonora.
- `python/microphone.py`: captura WSLg/SoundDevice e recuperação de conexões no caminho legacy.
- `python/notification.py` e `python/waiting_audio.py`: definição dos avisos e banco local de presets.
- `python/transcription.py` e `python/smart_turn.py`: captura, Silero VAD e decisão assíncrona de fim de fala.
- `python/eleven_stt.py`: transcrição ElevenLabs por WebSocket, parciais, confirmação final e cancelamento.
- `python/speakers.py` e `config/speakers.json`: identificação na Speaker Library da ElevenLabs e IDs cadastrados exibidos no painel.
- `config/cloud.json`, `config/tts.json` e `config/pipeline.json`: projeto, voz e limites da conversa; não contêm chaves.
- `src/collection.rs` e `src/collection_ui.rs`: estado, botões, lista e controles da coleta.
- `python/collector.py`: captura sob comando, WAVs, reprodução e trava persistente de exclusão.

A TUI envia `wake` e recebe `pipeline_ready`, `turn_started` e `conversation`, além de `transcription`, `answer`, `voice`, `speaker` e `context`. O evento `conversation` acompanha apenas a janela de escuta; `context` informa a conversa persistente, seu prazo e a quantidade de perguntas, independentemente do ID do turno. O Python atribui o ID do turno, inclusive nas continuações sem palavra de ativação; o Rust ignora eventos de turnos antigos. Entre Python e host Windows, pacotes binários com tamanho prefixado transportam comandos JSON, eventos e PCM; `stdout` fica reservado ao protocolo e diagnósticos vão para `stderr`. Eventos de saída confirmam início, avanço, término ou cancelamento, permitindo esvaziar o áudio do turno interrompido antes do próximo.

Nesta etapa, a ação captura o comando e responde em texto e voz. Para acrescentar MQTT ou automações, processe o comando depois da transcrição; operações demoradas devem continuar fora do loop de captura e da interface.

## Verificação

```bash
cargo fmt --check
cargo test --locked
cargo clippy --locked --all-targets -- -D warnings
.venv/bin/python -m unittest discover -s python -p 'test_*.py' -v
cargo test --manifest-path native/audio-host/Cargo.toml --locked
```

Os testes cobrem confirmação, repetição, áudio interrompido, ausência de modelo, PCM, downmix e reamostragem de 44,1/48 kHz. Testes de lógica não medem a precisão do classificador Xupon; isso exige falas positivas e áudio negativo independentes do treino.

O encerramento tem testes para estalos, ruído contínuo, retomada da fala durante inferência, resultado Smart Turn atrasado, pausa incompleta, fallback sem modelo, falta de progresso no STT, bipes com intervalo compartilhado de 3,5 s e limite de 30 s. Os testes legacy preservam a regra antiga de 2 s sem texto. Há verificações locais com Silero e Smart Turn ONNX reais; isso valida execução do modelo, não a acurácia de fim de fala no ambiente do usuário.

Os testes do pipeline usam provedores assíncronos falsos: verificam áudio antes do fim do LLM, tags fragmentadas, término inteiro dos presets, filas limitadas, cancelamento, falhas depois do primeiro áudio, IDs antigos, troca de dispositivo e a janela de 10 s com preservação dos primeiros fonemas. A persistência é testada com relógio controlado: 60 minutos iniciais, pergunta no minuto 57 estendendo até 77, retenção de mais de seis trocas, retomada após reiniciar, expiração, falhas de disco e descarte de respostas de sessões antigas. Os testes do host cobrem framing, DSP, eco sintético e reamostragem; não substituem uma medição acústica com o hardware. A suíte de testes não precisa enviar áudio do usuário à nuvem. Os registros históricos `logs/streaming-endpoint-validation.json` e `logs/streaming-tui-validation.json`, quando presentes, pertencem ao fluxo anterior e não comprovam o novo pipeline.

A coleta também tem testes para exclusão única após reiniciar, limite de 200 arquivos, bloqueio de sessões concorrentes, falha de escrita, formato WAV e preservação do final da fala ao parar. O fluxo de mouse, gravação e reprodução foi verificado em terminal com áudio WSLg usando pastas temporárias de teste.

### Medir latência

Durante o uso, `logs/pipeline-metrics.jsonl` recebe um registro por turno com resultado e marcos de tempo monotônicos: captura, última fala, fim do turno, STT final, primeiro token, primeiros bytes de áudio e início/fim da reprodução. Quando os marcos estão disponíveis, `response_latency_ms` mede da última fala detectada ao início confirmado da saída da resposta. Não grava texto, áudio, tokens de autenticação ou chaves. Esse indicador ainda depende do VAD e da confirmação do player; não é uma medição física do som chegando ao ouvido.

Para comparar os provedores nos dois caminhos:

```bash
# Prévia dos 30 pares, sem chamadas pagas:
.venv/bin/python scripts/benchmark-pipeline.py --count 30
# Execução real: usa Gemini e ElevenLabs configurados:
.venv/bin/python scripts/benchmark-pipeline.py --live --count 30
```

O benchmark alterna a ordem legacy/streaming para as mesmas 30 perguntas de teste e salva `logs/benchmark-pipeline-<data>.json`, com p50/p95, resultados e erros. Faz 60 gerações LLM e 60 turnos de síntese; o fallback por frases pode fazer mais de uma requisição TTS por turno. Ao contrário da telemetria do painel, esse relatório inclui as perguntas fixas de teste e suas respostas. Não usa microfone, não reproduz áudio e só salva WAVs se solicitado com `--save-audio 1` (até `3`).

O tempo comparado é **até a entrega do primeiro áudio ao cliente**: WAV completo no caminho legacy e primeiro bloco PCM no streaming. Exclui STT, decisão de fim da fala, host, presets e histórico. Não mede quando o som chega ao ouvido.

A execução de [30 pares reais](logs/benchmark-pipeline-30-pairs-v2.json), com a mesma voz, modelo e configuração, concluiu todos os pares:

| Entrega de áudio ao cliente | Legacy | Streaming |
| --- | ---: | ---: |
| Mediana (p50) | 2.988 ms | 2.025 ms |
| p95 | 5.007 ms | 2.699 ms |

A redução entre as medianas foi de **32,21%**; a mediana das reduções calculadas par a par foi de **34,93%**. Dos 30 turnos streaming, 21 usaram WebSocket e nove usaram o fallback HTTP para respostas curtas rejeitadas pelo serviço de diálogo. A duração média do áudio foi semelhante: 4,77 s no legacy e 4,75 s no streaming. As respostas são geradas novamente em cada caminho, portanto seu conteúdo e duração podem variar.

O resultado supera a meta de 30% para esse recorte de entrega dos provedores. Ainda é necessário verificar latência audível, qualidade da voz, interrupção, eco e troca de dispositivos no ambiente real, combinando a telemetria dos turnos com testes acústicos. O benchmark não comprova esses critérios nem garante o mesmo ganho em toda requisição.

## Referências

- [openWakeWord oficial](https://github.com/dscripka/openWakeWord): modelos, pipeline e treinamento.
- [Smart Turn](https://github.com/pipecat-ai/smart-turn): detecção local de fim de fala.
- [Pipeline de voz Pipecat](https://docs.pipecat.ai/pipecat/learn/pipeline): referência de arquitetura.
- [Dispositivos padrão Windows](https://learn.microsoft.com/en-us/windows/win32/coreaudio/getting-the-default-device-endpoint-for-stream-routing) e [notificações de mudança](https://learn.microsoft.com/en-us/windows/win32/api/mmdeviceapi/nn-mmdeviceapi-immnotificationclient).
- [Sonora 0.3.0](https://docs.rs/sonora/0.3.0/sonora/): processamento local de áudio e AEC3.
- [API de captura SoundDevice](https://python-sounddevice.readthedocs.io/en/latest/api/streams.html).
- [Reamostragem contínua SoXR](https://python-soxr.readthedocs.io/en/latest/soxr.html).
- [Ratatui](https://ratatui.rs/).
