# Treinar “Xupon”

## Modelo inicial instalado

O arquivo `xupon_esculta.onnx` fornecido pelo usuário foi copiado, sem alterar seu conteúdo, para `models/xupon.onnx`. O comando `bash scripts/run.sh` já o utiliza. Entrada: embeddings float32 `[1, 16, 96]`; saída: score float32 `[1, 1]`. O carregamento pelo openWakeWord e a inferência foram verificados com os modelos compartilhados deste projeto.

No teste funcional inicial com dez gravações existentes, três superaram o antigo limiar de 0,5 em dois blocos consecutivos. Cinco segundos de silêncio não ativaram o detector. Isso **não mede precisão**: as gravações não têm rótulos auditados e podem ter sido usadas no treino. Os resultados estão em `logs/xupon-model-validation.json`; a origem e o SHA-256 estão em `models/xupon.model.json`.

O padrão atual é mais rigoroso: limiar `0.80` e três blocos consecutivos. Na comparação das mesmas dez gravações, somente uma atende a essa regra; isso demonstra também o risco de perder chamadas válidas ao aumentar o filtro. Scores e sequências por limiar estão em `logs/threshold-comparison.json`. Use `+`/`-` no painel para ajustar na sessão, ou `--threshold` e `--confirm-frames` ao iniciar. O conjunto atual não permite estimar a taxa de falsos positivos nem escolher um limiar ótimo.

## Gravar seus exemplos neste projeto

Execute `bash scripts/run.sh --collect` para abrir o coletor com meta de 200 amostras. Clique com o esquerdo em qualquer ponto do painel, diga a palavra uma vez e clique novamente para salvar. O direito apaga a última apenas uma vez; uma nova gravação libera outra exclusão. O meio reproduz a última. `L` abre a lista e `Enter` reproduz a seleção. Na lista, o esquerdo seleciona gravações.

Os WAVs ficam em `data/xupon/` (mono, 16 bits, 16 kHz). O painel lembra o progresso ao reabrir. Grave variações naturais de distância e entonação, mantendo a pronúncia pretendida. Essas 200 gravações são exemplos positivos para preparar o conjunto de dados; elas não substituem os negativos, a separação de validação e o treinamento do modelo. Não foram usadas para treinar automaticamente nenhum ONNX.

## O que foi validado

O openWakeWord é um detector de palavras treinadas, não um transcritor que aceita qualquer texto como configuração. A [lista oficial de classificadores](https://github.com/dscripka/openWakeWord/blob/v0.6.0/openwakeword/__init__.py) inclui “alexa”, “hey mycroft”, “hey jarvis”, “hey rhasspy”, timers e weather; não inclui “Xupon”. Portanto, para este projeto, precisamos produzir um classificador específico ou obter um já treinado para a mesma pronúncia. Renomear outro ONNX não altera a palavra reconhecida.

O aplicativo já usa os modelos compartilhados de espectrograma e embeddings. O treinamento customizado deve produzir a última etapa dessa cadeia: `xupon.onnx`, um classificador binário compatível com openWakeWord. Não é necessário treinar todo o extrator de áudio novamente.

## Pronúncia em português

O [projeto upstream declara suporte de treinamento a inglês](https://github.com/dscripka/openWakeWord#language-support). O mantenedor também [explica que a geração de negativos adversariais assume texto em inglês](https://github.com/dscripka/openWakeWord/issues/181). Assim, escrever “Xupon” no notebook não garante que a voz sintética pronuncie a palavra como você.

Recomendação para este projeto: defina a pronúncia desejada, ouça as amostras sintéticas antes de treinar e valide com gravações reais em português. Uma aproximação fonética em inglês pode servir a um experimento inicial, mas não deve ser considerada validada sem esse teste. Para um conjunto de treino em português, a geração de positivos e negativos pode exigir adaptação do notebook detalhado.

## Caminho para o primeiro modelo

1. Abra o [Colab simplificado indicado pelo projeto](https://colab.research.google.com/drive/1q1oe2zOyZp7UsB3jJiQ1IFn8z5YfjwEb?usp=sharing) em um ambiente com os recursos indicados pelo notebook.
2. Defina o nome do modelo como `xupon` e a frase alvo com a pronúncia pretendida. Ouça uma amostra dos positivos gerados antes de iniciar o treinamento completo.
3. Para maior controle de dados e pronúncia, use o [notebook detalhado](https://github.com/dscripka/openWakeWord/blob/main/notebooks/automatic_model_training.ipynb) e a [configuração oficial de exemplo](https://github.com/dscripka/openWakeWord/blob/main/examples/custom_model.yml). Inclua diferentes vozes, velocidades, distâncias e condições de sala. Use negativos com conversa em português, televisão, música, ruído doméstico e palavras parecidas.
4. Reserve gravações de validação que não entraram no treino. Quando houver várias pessoas, separe também falantes entre treino e avaliação.
5. Exporte o classificador **ONNX** e salve como `models/xupon.onnx`, ao lado de `melspectrogram.onnx` e `embedding_model.onnx`.
6. Execute `cargo run --release --locked` e teste no microfone/cômodo onde o assistente ficará.

O tempo e a qualidade dependem do conjunto de dados, da pronúncia e do hardware. O treinamento do modelo inicial foi feito fora deste projeto; ainda não há precisão medida em um conjunto independente.

## Avaliar antes de integrar automações

Faça uma sessão com chamadas explícitas em diferentes volumes/distâncias e outra com áudio em que a chamada não aparece. Conte chamadas perdidas e ativações indevidas por hora, e ajuste `--threshold`. Registre também o atraso entre a fala e a confirmação verde. O limiar padrão do aplicativo é um ponto de partida.

O teste com o modelo pronto “hey jarvis” comprova o caminho microfone → openWakeWord → interface; o desempenho desse modelo não comprova o desempenho de Xupon. Novas versões do modelo customizado podem substituir `models/xupon.onnx`; reinicie o aplicativo após a troca.

Os modelos distribuídos pelo openWakeWord têm condições próprias; confira a seção de licença do upstream e as licenças dos dados utilizados antes de distribuir um modelo treinado.
