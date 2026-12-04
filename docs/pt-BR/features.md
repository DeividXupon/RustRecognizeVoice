# Calendário, perfis, notificações e clima

## Agenda por voz

Diga “Xupon, anote almoço em família no dia 25 de dezembro às 12h30”, “o que tenho nesse dia?” ou “remova o almoço em família do dia 25 de dezembro”. A agenda usa o fuso da instalação. Informe a data se a conversa ainda não permite identificá-la. Sem hora informada, o Xupon cria um evento de dia inteiro.

Você pode criar até 50 eventos em um pedido, inclusive em meses diferentes. O Xupon valida o lote antes de gravá-lo e informa quantos foram criados e quantos já existiam. A tela mostra o primeiro dia do lote. A confirmação falada e a tela usam o resultado salvo em SQLite. Ao remover, especifique data e, quando necessário, título ou hora. Se houver mais de uma correspondência, o Xupon pede um detalhe. Pedidos explícitos como “apague todos os eventos do meu calendário de dezembro” permitem uma remoção em lote dos eventos do autor identificado.

| Tecla | Ação |
| --- | --- |
| `C` no painel principal | Abrir ou atualizar o calendário |
| `Esc` | Fechar a sobreposição |
| `←` / `→` | Dia anterior / seguinte |
| `↑` / `↓` | Semana anterior / seguinte |
| `[` / `]` | Mês anterior / seguinte |
| `PgUp` / `PgDn` | Rolar a lista do dia |
| `T` | Voltar para hoje |

A grade destaca o dia selecionado e distingue eventos e feriados. Com `holiday_region` configurado como `BR`, o Xupon consulta os feriados nacionais da BrasilAPI enviando apenas o ano. O cache vale sete dias. A agenda continua funcionando se o serviço estiver indisponível. O calendário aceita anos de 1900 a 2199. Eventos pessoais ficam em `data/xupon.sqlite3`, sobrevivem ao reinício e podem coexistir com feriados. Recorrência, edição e sincronização com agendas externas ficam fora das operações disponíveis. [Feriados nacionais na BrasilAPI](https://brasilapi.com.br/docs#tag/Feriados-Nacionais)

## Cadastro e autoria

1. Diga “Xupon, quero me cadastrar”. Fale nome e sobrenome, ouça a soletração e confirme ou corrija. Você pode dizer “cancelar cadastro” durante a entrevista.
2. Leia os três textos depois de ouvir “Sua vez”. Aprove cada gravação ou peça para gravá-la de novo. Se o Xupon tiver dúvida sobre a resposta, mantém a tomada e pede esclarecimento.
3. Informe as preferências de tratamento e escolha uma palavra ou frase secreta na sua língua. O Xupon oculta a resposta ao desafio no painel e no histórico. Cada perfil guarda no SQLite as preferências, os caminhos dos três WAVs aprovados e um verificador scrypt do segredo. Os WAVs de cadastro ficam em `data/people/`.

No Sherpa-ONNX, a identificação usa as gravações locais aprovadas no cadastro. Para usar o ElevenLabs, cadastre o locutor na Speaker Library e associe seu ID ao perfil do Xupon. [Configurar Sherpa-ONNX](providers.md#sherpa-onnx-para-identificação-local-de-locutor) · [Vincular um ID do ElevenLabs](../engineering/storage.md#upgrade-an-installation)

Com o ElevenLabs selecionado para identificação, cada fala concluída gera uma solicitação adicional do Scribe v2 com `diarize=true` e `use_speaker_library=true`. Rótulos como `speaker_0` identificam alguém naquele trecho. Para criar ou remover um evento pessoal ou consultar o ntfy por voz, o Xupon exige a voz reconhecida ou a identificação pelo nome seguida pelo desafio do perfil. Confirmar uma sugestão de grafia resolve apenas o nome. O segredo autoriza uma operação por vez. Perfis antigos sem segredo podem usar a voz já registrada. [API de identificação](https://elevenlabs.io/docs/api-reference/speech-to-text/convert)

## Receber lembretes com ntfy

Após criar um evento como autor identificado, abra a configuração com **N** ou diga “abra a configuração do ntfy”. A tela mostra a pessoa que fez o pedido. Se o Xupon perguntar de quem é a configuração, diga ou soletre o nome e conclua a identificação. Uma nova fala limpa a tela anterior e mudar de assunto descarta a identificação incompleta.

1. Instale o ntfy no celular. No painel, **I** mostra o QR para a App Store e **A** para o Google Play. Um terminal pequeno mostra o link. [Instalar e assinar um tópico](https://docs.ntfy.sh/subscribe/phone/)
2. Adicione no aplicativo o tópico exato da tela no servidor indicado. O tópico padrão segue `xupon-{nome}-{6 dígitos}`. O sufixo é gerado uma vez para o perfil. Quem conhece o nome de um tópico público pode ler e publicar mensagens. Lembretes contêm título, data e hora do evento.
3. Aguarde o teste, agendado para dez minutos depois. **T** solicita um teste, **Enter** confirma o recebimento após o horário, **R** atualiza a tela, **↑ / ↓** rolam as instruções e **Esc** fecha o painel. Abrir a tela não agenda outro teste. Um “sim” por voz confirma o recebimento quando responde à pergunta específica sobre o teste.

Só o recebimento confirmado grava `notifications.status: confirmed` no perfil. O cadastro permanece após reiniciar. Antes da confirmação, o SQLite guarda o tópico reservado e o estado do teste em tabelas separadas da inscrição. Se o teste ainda estiver agendado, o Xupon pode reutilizá-lo ao criar outro evento. Se a rede falhar, o evento continua salvo e você pode pedir o reenvio. Após migração de um perfil antigo, adicione o tópico que a tela mostra agora e confirme seu teste.

| Antecedência | Horário local do aviso | Quando se aplica |
| --- | --- | --- |
| 8 ou 5 dias | 12h | Evento criado com mais de 8 ou 5 dias de antecedência, respectivamente |
| 3, 2 ou 1 dia | 12h | O horário do aviso ainda está no futuro |
| 3 horas | Horário do evento menos 3 horas | Evento com hora definida e aviso ainda no futuro |

Os lembretes pertencem ao autor. Um evento de dia inteiro só recebe os avisos baseados em data. Criações repetidas reaproveitam o agendamento. Ao apagar um evento, o Xupon cancela avisos locais e solicita o cancelamento dos já enviados ao servidor. Os registros antigos sem autor permanecem sem destinatário.

**Mantenha o Xupon em execução para encaminhar lembretes distantes.** O serviço verifica pendências a cada 15 segundos e envia cada aviso quando entra na janela de três dias do servidor. Depois do aceite, o servidor pode entregar com o painel fechado. Ao reiniciar, o Xupon retoma envios e cancelamentos pendentes cujo prazo ainda se aplica. A confirmação do cadastro se refere ao teste recebido no celular. [Janela de agendamento](https://docs.ntfy.sh/publish/#scheduled-delivery) · [Cancelamento de mensagens](https://docs.ntfy.sh/publish/#canceling-scheduled-notifications)

## Previsão do tempo

Diga “vai chover amanhã em Lisboa?” ou “e no Rio de Janeiro?”. Se você omitir a cidade, o Xupon usa `weather_location` da sua configuração. Em uma instalação nova, deixe o local explícito na pergunta até configurar a cidade. O país ou estado ajuda a resolver cidades homônimas. A ferramenta recebe local, país opcional e deslocamento de dias. O endpoint público usado pelo Xupon dispensa chave. [Open-Meteo](https://open-meteo.com/en/docs) · [Geocodificação](https://open-meteo.com/en/docs/geocoding-api)

A previsão vai de hoje até 15 dias à frente com horários da cidade e unidades configuradas. A tela mostra condições atuais, sensação térmica, chuva, vento, umidade, índice UV, previsão horária, nascer e pôr do sol e até três dias a partir da data pedida. **Esc** fecha a sobreposição e **W** reabre o resultado salvo da última consulta. Faça uma nova pergunta para atualizar os dados. Valores ausentes aparecem como “—”.

## Personalidade das respostas

Abra **Personalidade** no painel web. **Padrão (English)** e **Padrão (Português)** trazem o mesmo estilo em dois idiomas. Uma instalação nova seleciona o perfil que corresponde à configuração de fala. Esse estilo responde com calma, clareza e cordialidade, com frases curtas e pausas naturais. O idioma das respostas segue a configuração de fala.

Escolha um dos perfis de fábrica em **Perfil para consultar ou editar** para ler suas instruções de resposta e voz. Para criar um perfil pessoal, escolha **Novo perfil**, dê um nome, escreva o texto e clique em **Salvar perfil**. As instruções para a voz são opcionais. Selecione o nome em **Perfil ativo** quando quiser usá-lo. Seus perfis ficam salvos na instalação, e o Xupon aplica a mudança ao terminar a interação em andamento.
