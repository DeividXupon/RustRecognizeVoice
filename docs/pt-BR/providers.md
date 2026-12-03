# Configurar transcrição, respostas e voz

Os comandos abaixo partem de uma [instalação com voz](installation.md). O detector funciona localmente. Escolha os serviços de acordo com o modo que pretende usar. O perfil público separa transcrição (STT), interpretação da intenção, redação da resposta e síntese (TTS). [Modelo de provedores](../../config/providers.example.json)

Use `XUPON_SPEAKER_IDENTIFICATION_PROVIDER=none` para desativar a identificação de locutor independentemente da transcrição, das respostas e da síntese de voz.

## ElevenLabs

A transcrição padrão usa o Scribe v3 Live. A síntese usa a voz escolhida no seu workspace ElevenLabs. Abra **Serviços** no painel web e informe o ID da voz escolhida. A variável `XUPON_TTS_VOICE_ID` permite fornecer o ID ao launcher. Os scripts Python executados diretamente recebem as variáveis exportadas no shell ou os valores da instalação no SQLite. [Modelo de configuração](../../config/tts.example.json)

Use uma chave com **Speech to Text: Access** para transcrever e identificar locutores, **Text to Speech: Access** para sintetizar e **Voices: Read** para verificar a voz. Você pode exportar `ELEVENLABS_API_KEY` ou guardar a chave no arquivo configurado, por padrão `~/.config/xupon/elevenlabs-api-key`. O comando abaixo cadastra a chave com entrada oculta e confere o acesso à voz.

```sh
.venv/bin/python scripts/setup-elevenlabs.py
```

Para verificar uma credencial existente, use `.venv/bin/python scripts/setup-elevenlabs.py --check`. O configurador consulta a voz sem gerar áudio e grava o arquivo de chave com permissão `600` após validar o acesso. A variável de ambiente tem prioridade. Reinicie a aplicação depois de alterar a configuração. Transcrição, identificação opcional pela Speaker Library e síntese usam a conta ElevenLabs. A [documentação das gravações de locutor](features.md#cadastro-e-autoria) explica o uso da Speaker Library. [Autenticação ElevenLabs](https://elevenlabs.io/docs/api-reference/authentication) · [Preços de API](https://elevenlabs.io/pricing/api)

## Sherpa-ONNX para identificação local de locutor

Em **Serviços → Pessoas → Identificar quem fala**, selecione **Sherpa-ONNX · CAM++ INT8** e salve. O Xupon usa os áudios já aprovados no [cadastro de voz](features.md#cadastro-e-autoria). Para perfis que só têm um ID do ElevenLabs, conclua o cadastro com as gravações locais. A opção equivalente na instalação é `XUPON_SPEAKER_IDENTIFICATION_PROVIDER=sherpa_onnx`.

Com as gravações cadastradas, o Xupon baixa automaticamente cerca de 8,6 MB para `models/sherpa-onnx-campplus-int8/` na primeira identificação. O próprio worker compara as vozes na CPU. Com o modelo em cache, a identificação roda offline e dispensa chave de API. Os áudios e vetores de voz usados nessa identificação ficam no dispositivo. [Modelo CAM++ INT8](https://huggingface.co/Luigi/campplus-zh-en-onnx)

## Groq Whisper para transcrição

Em **Serviços → Entrada de voz**, selecione **Groq** e salve sua chave da Groq em **Chaves de API**. Se você já usa a Groq para intenção, a transcrição usa a mesma chave. O Whisper Large V3 recebe o áudio quando você termina de falar e transcreve no idioma de fala configurado. Na engrenagem da entrada de voz, escolha uma reserva para falhas de API ou limites de uso. Pelo ambiente, use `XUPON_STT_PROVIDER=groq` e `GROQ_API_KEY`. [Transcrição da Groq](https://console.groq.com/docs/speech-to-text)

## UncloseAI Parakeet V3 para transcrição

No painel **Serviços**, selecione **UncloseAI (Parakeet V3)** em **Entender minha fala**. Também é possível selecionar pelo `XUPON_STT_PROVIDER=uncloseai`. Na primeira inicialização com o Parakeet selecionado, o Xupon baixa cerca de 2,5 GB para a pasta `models/` da instalação. Aguarde o carregamento antes de falar.

O próprio Xupon executa o modelo na CPU. Com os arquivos baixados, a transcrição funciona offline e sem chave de API. O Parakeet detecta automaticamente o idioma, inclusive português, e a transcrição aparece ao fim da fala. [Modelo Parakeet](https://huggingface.co/nvidia/parakeet-tdt-0.6b-v3)

## Piper para voz local

Em **Serviços → Saída de voz**, selecione **Piper · Local**, escolha **Cadu**, **Edresson**, **Faber** ou **Jeff** em **Voz do Piper** e salve. Cadu é a voz padrão. No primeiro uso, o Xupon instala o Piper em `.runtime/piper` e baixa a voz brasileira selecionada para `models/piper`. O primeiro uso de cada voz precisa de internet. As vozes baixadas funcionam offline. No Raspberry Pi, use um sistema de 64 bits.

Antes da primeira execução de uma instalação, defina `tts` como `piper` em `config/providers.json` e preencha `piper_voice` em `config/tts.json`. Os IDs de voz são `pt_BR-cadu-medium`, `pt_BR-edresson-low`, `pt_BR-faber-medium` e `pt_BR-jeff-medium`. Use o painel para editar a configuração salva ou defina `XUPON_TTS_PROVIDER=piper` e `XUPON_PIPER_VOICE` para aplicar sua escolha na inicialização.

Use `XUPON_PIPER_MODEL` para apontar para uma voz `.onnx` instalada com seu arquivo `.onnx.json`. O Xupon procura um servidor compatível na porta local 5000 e, se necessário, inicia um em uma porta disponível. Defina `XUPON_PIPER_PORT` para usar uma porta específica. Um servidor externo nessa porta usa a voz que já estiver carregada. O Xupon encerra o servidor que iniciou quando o processo de voz termina. O Piper sintetiza localmente sem chave da ElevenLabs. [Servidor HTTP do Piper](https://github.com/OHF-Voice/piper1-gpl/blob/main/docs/API_HTTP.md) · [Fichas das vozes brasileiras](https://huggingface.co/rhasspy/piper-voices/tree/661e39caff61dcfcbbd2178a7c2dd0144b858b0e/pt/pt_BR)

## Google e Gemini

Em **Serviços → Chaves de API**, a linha **Conta Google** mostra se há uma credencial configurada. Selecione a linha para abrir a configuração da conta.

Configure `GOOGLE_CLOUD_PROJECT` ou o projeto em **Conta Google** no painel web. `--cloud-project ID` escolhe o projeto para uma execução. Ative a API Vertex AI (`aiplatform.googleapis.com`), o faturamento e a permissão de inferência para **o modelo de intenção e o redator**. O perfil atual usa `gemini-3.5-flash-lite` para compreender o objetivo, propor ações e avaliar os resultados e `gemini-3.1-flash-lite` para produzir o texto. A escolha do roteador aceita `XUPON_ROUTER_PROVIDER` e `XUPON_ROUTER_MODEL`. [Modelo de configuração Google](../../config/cloud.example.json) · [Roteamento e chamadas aos modelos](../architecture.md#intent-routing)

Em **Conta Google**, clique em **Conectar conta Google**. Se o painel oferecer a instalação do Google Cloud CLI, confirme o download na máquina do Xupon. Em plataformas que exigem instalação manual, deixe o `gcloud` disponível no `PATH` dessa máquina. Abra a página de autorização do Google, autorize a conta e cole o código. O Xupon salva a credencial ADC em `data/dashboard/google/` na instalação e usa esse arquivo para renovar os tokens. Implantações automatizadas podem indicar um arquivo ADC com `GOOGLE_APPLICATION_CREDENTIALS`. Se você fizer apenas transcrição com ElevenLabs, `bash scripts/run.sh --no-answer` dispensa a geração de respostas. [API de geração](https://docs.cloud.google.com/gemini-enterprise-agent-platform/reference/models/inference) · [Preços do Google](https://cloud.google.com/model-garden/pricing)

Para transcrever com Google no lugar de ElevenLabs, configure `XUPON_STT_PROVIDER=google`, forneça um projeto com a API Speech-to-Text e credenciais Google. A troca de STT preserva a escolha de síntese. Para o reconhecimento local da palavra de ativação, use `--no-transcription`.

## Kilo Gateway

O Kilo Gateway e o provedor que executa o modelo podem impor limites de requisições. O Xupon mostra a cota de 200 por hora por IP quando o gateway a identifica na resposta. Para os demais códigos HTTP 429, o Xupon informa que a requisição foi limitada. [Cota dos modelos gratuitos](https://kilo.ai/docs/gateway/usage-and-billing#free-model-rate-limits) · [Limites dos provedores](https://kilo.ai/docs/getting-started/using-kilo-for-free)

No painel web, abra **Serviços** e selecione **Kilo Gateway** em **Provedor de respostas**. Use o padrão `kilo-auto/free` ou informe um ID do catálogo. Os modelos gratuitos permitem **200 requisições por hora por IP**, com ou sem chave. Para um modelo que exige autenticação, informe a chave do Kilo. Para voltar ao acesso anônimo, selecione **Remover chave salva** e salve. [Catálogo de modelos](https://kilo.ai/models) · [Limites do Kilo](https://kilo.ai/docs/gateway/usage-and-billing)

Para usar o Kilo na interpretação, selecione **Kilo Gateway** em **Provedor de intenção**. O modelo padrão é `baidu/ernie-5.5-flash-preview:free` e aceita requisições sem chave. Para usar um modelo pago, como `moonshotai/kimi-k2.6`, informe uma chave do Kilo com acesso ao modelo. A interpretação e a redação têm configurações independentes. O cadastro privado de perfis continua usando Gemini no Vertex AI.

Quando interpreta a fala, o Kilo recebe a transcrição atual e o contexto relevante ao objetivo. Na redação, o Kilo recebe os dados usados para escrever a resposta, incluindo histórico, preferências relevantes e resultados de ferramentas quando disponíveis. O modo Auto Free pode encaminhar requisições a provedores que registram entradas e respostas. Confira os termos do modelo antes de enviar dados pessoais ou confidenciais. [Política de dados dos modelos](https://kilo.ai/docs/gateway/models-and-providers)

O launcher aceita `XUPON_ROUTER_PROVIDER=kilo` e `XUPON_KILO_ROUTER_MODEL` para a interpretação, além de `XUPON_LLM_PROVIDER=kilo` e `XUPON_KILO_MODEL` para a redação. Os dois usam `KILO_API_KEY` quando fornecida. [Modelo de ambiente](../../.env.example)

## Groq e OpenRouter para intenção

Em **Serviços → Provedor de intenção**, selecione **Groq** ou **OpenRouter**, informe a chave de API do provedor e salve. A Groq usa `openai/gpt-oss-20b` por padrão e o OpenRouter usa `baidu/ernie-5.5-flash-preview:free`. Os dois modelos padrão oferecem cotas gratuitas e exigem chave. Para usar outro modelo, escolha um com suporte a JSON Schema e chamadas nativas de função. A redação é configurada separadamente em **Provedor de respostas**. [Limites da Groq](https://console.groq.com/docs/rate-limits) · [Modelos gratuitos do OpenRouter](https://openrouter.ai/docs/guides/routing/model-variants/free)

### Escolher modelos de intenção e respostas

O painel carrega as sugestões ao abrir **Serviços** ou trocar de provedor. Use a seta ao lado do ID editável para abrir a lista e buscar por nome ou ID. As opções mostram a janela de contexto em tokens, a quantidade publicada de parâmetros quando disponível e a indicação de variantes gratuitas dos gateways. O Gemini oferece modelos de texto documentados nas duas funções. Ao usar Gemini para ambas, escolha dois modelos diferentes. Pelo ambiente, `XUPON_GEMINI_MODEL` define o modelo de respostas. [Modelos Gemini](https://docs.cloud.google.com/gemini-enterprise-agent-platform/models/guides/gemini-3-5-flash) · [Parâmetros GPT-OSS](https://deploymentsafety.openai.com/gpt-oss)

O Kilo Gateway lista modelos de texto para respostas e exige suporte a JSON Schema e ferramentas para intenção. O OpenRouter lista candidatos com esses recursos, e o Xupon verifica se os endpoints aceitam chamadas obrigatórias de função antes de preencher o ID. A Groq usa os modelos compatíveis da documentação. Com uma chave configurada, a lista é limitada aos modelos disponíveis para a conta. [Catálogo do Kilo](https://kilo.ai/docs/gateway/models-and-providers) · [Catálogo do OpenRouter](https://openrouter.ai/docs/api/api-reference/models/list-all-models-and-their-properties) · [JSON Schema na Groq](https://console.groq.com/docs/structured-outputs)

Pelo ambiente, use `XUPON_ROUTER_PROVIDER=groq` com `GROQ_API_KEY` ou `XUPON_ROUTER_PROVIDER=openrouter` com `OPENROUTER_API_KEY`. Para trocar o modelo, use `XUPON_GROQ_ROUTER_MODEL` ou `XUPON_OPENROUTER_ROUTER_MODEL`. A chave do ambiente tem prioridade sobre a salva no painel. [Modelo de ambiente](../../.env.example)

## Verificar cada etapa

1. Inicie em `--no-transcription` e verifique o nível do microfone e a ativação.
2. Inicie em `--no-answer` e confira a transcrição final de uma frase curta. Esta etapa usa o serviço STT escolhido.
3. Inicie em `--no-voice` e observe a resposta escrita. Erros sobre projeto, cota ou permissão aparecem no painel.
4. Inicie sem essas opções para ouvir a voz. Uma falha de síntese ou reprodução ainda permite ler a resposta.

[Controles da conversa](voice.md) · [Voz e avisos locais](audio.md) · [Pesquisa na web](integrations.md)

## Reservas em caso de erro

Em **Serviços**, abra a engrenagem no cabeçalho do bloco desejado. Selecione **Adicionar reserva**, ajuste a prioridade com as setas, feche a janela e salve. Por exemplo, com ElevenLabs como voz principal e Piper instalado como primeira reserva, uma falha de autenticação antes do primeiro áudio passa a fala para o Piper. Cada pedido começa pelo principal. As reservas de transcrição, identificação de voz, intenção e respostas são independentes.
