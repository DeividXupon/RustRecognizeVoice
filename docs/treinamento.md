# Treinar “Xupon”

<a id="modelo-atual-instalado"></a>

## Modelo para a palavra Xupon

O classificador avaliado reconhece **“Xupon”** e foi treinado do zero no Google Colab com GPU T4, 50.000 positivos e extratores oficiais congelados. Ele é fornecido separadamente para instalação em `models/xupon.onnx`, com entrada float32 `[batch, 16, 96]` e saída `[batch, 1]`. O setup baixa os extratores `melspectrogram.onnx` e `embedding_model.onnx` e confere seus hashes. [Instalação](pt-BR/installation.md)

O padrão é **`0.999622`**, evento por subida do limiar, uma confirmação e intervalo mínimo de **2 segundos**. A inferência usa CPU e a API normal do openWakeWord 0.6.0. Ao abrir ou reiniciar o detector, são processados 50 blocos de silêncio sintético, cujos scores são descartados, reproduzindo o aquecimento da avaliação.

Consulte o [relatório completo](detector-xupon.md) e as [métricas recebidas do Colab](xupon-openwakeword-metrics.json): 4.487/4.500 positivos detectados (99,71%), 0/1.988 clipes negativos com falso positivo e 0 eventos em 2,163 h de negativos contínuos. Esses números não são uma medição doméstica nova: as limitações de corpus, vozes e pronúncia estão documentadas no relatório.

Execute `bash scripts/run.sh`. Para validar um arquivo sem serviços na nuvem, use `.venv/bin/python scripts/usar_xupon.py arquivo.wav --assets models`.

## Gravar seus exemplos neste projeto

Abra o coletor com `bash scripts/run.sh --collect`. Os WAVs ficam em `data/xupon/` (mono, 16 bits, 16 kHz). Grave variações naturais de distância e entonação, mantendo a pronúncia pretendida. Reserve vozes e gravações independentes para a avaliação. O [guia de coleta](pt-BR/collection.md) explica como salvar, ouvir e excluir uma amostra e como continuar um lote.

## Criar variações locais das gravações

`scripts/augment-wakeword-audio.py` transforma os originais sem efeitos do lote `data/xupon-1000-variacoes/`: 50 perfis por áudio, sendo 40 mais naturais e 10 experimentais. Combina velocidade, tom, ruídos sintetizados, filtros, reverberação, rádio e efeitos robóticos. Não chama a ElevenLabs, não consome créditos e não altera o modelo de ativação.

Use um ambiente separado para não modificar as dependências do assistente:

```bash
python3 -m venv --without-pip .runtime/audio-augmentation
.venv/bin/python -m pip --python .runtime/audio-augmentation/bin/python install 'librosa==0.11.0'
.runtime/audio-augmentation/bin/python scripts/augment-wakeword-audio.py --workers 4
```

O destino padrão é `data/xupon-50000-variacoes/`. `--limit-sources 2` permite começar com 100 arquivos; executar novamente sem esse limite retoma o lote e verifica os arquivos já concluídos. Cada origem tem um registro de conclusão; alterações nos parâmetros, no gerador ou no manifesto de origem exigem outra pasta `--output`. Os áudios originais são preservados e suas cópias com efeito ficam em `naturais/<perfil>/` e `experimentais/<perfil>/`. A partir do projeto, é possível ouvir um perfil com:

```bash
bash scripts/run.sh --collect --word Xupon --samples-dir data/xupon-50000-variacoes/naturais/35_rapido_ventilador
```

`manifest.jsonl` registra fonte, voz, efeito, parâmetros e hash de cada WAV. `split_by_voice.json` sugere uma divisão que mantém a mesma voz e todas as suas variantes no mesmo grupo. A divisão é apenas metadado; o script não treina modelos. Revise a pronúncia e a inteligibilidade, especialmente nos experimentais, e use gravações reais independentes para avaliação. Os efeitos não criam novos locutores, não representam distâncias físicas medidas e não mudam as condições de uso dos áudios de origem.

## Validação do detector

O openWakeWord é um detector de palavras treinadas, não um transcritor que aceita qualquer texto como configuração. A [lista oficial de classificadores](https://github.com/dscripka/openWakeWord/blob/v0.6.0/openwakeword/__init__.py) inclui “alexa”, “hey mycroft”, “hey jarvis”, “hey rhasspy”, timers e weather; não inclui “Xupon”. Por isso, este projeto usa o classificador específico descrito no relatório. Renomear outro ONNX não altera a palavra reconhecida.

O aplicativo já usa os modelos compartilhados de espectrograma e embeddings. O treinamento customizado deve produzir a última etapa dessa cadeia: `xupon.onnx`, um classificador binário compatível com openWakeWord. Não é necessário treinar todo o extrator de áudio novamente.

## Pronúncia em português

O [projeto upstream declara suporte de treinamento a inglês](https://github.com/dscripka/openWakeWord#language-support). O mantenedor também [explica que a geração de negativos adversariais assume texto em inglês](https://github.com/dscripka/openWakeWord/issues/181). Assim, escrever “Xupon” no notebook não garante que a voz sintética pronuncie a palavra como você.

Recomendação para este projeto: defina a pronúncia desejada, ouça as amostras sintéticas antes de treinar e valide com gravações reais em português. Uma aproximação fonética em inglês pode servir a um experimento inicial, mas não deve ser considerada validada sem esse teste. Para um conjunto de treino em português, a geração de positivos e negativos pode exigir adaptação do notebook detalhado.

## Caminho para futuros treinamentos

1. Abra o [Colab simplificado indicado pelo projeto](https://colab.research.google.com/drive/1q1oe2zOyZp7UsB3jJiQ1IFn8z5YfjwEb?usp=sharing) em um ambiente com os recursos indicados pelo notebook.
2. Defina o nome do modelo como `xupon` e a frase alvo com a pronúncia pretendida. Ouça uma amostra dos positivos gerados antes de iniciar o treinamento completo.
3. Para maior controle de dados e pronúncia, use o [notebook detalhado](https://github.com/dscripka/openWakeWord/blob/main/notebooks/automatic_model_training.ipynb) e a [configuração oficial de exemplo](https://github.com/dscripka/openWakeWord/blob/main/examples/custom_model.yml). Inclua diferentes vozes, velocidades, distâncias e condições de sala. Use negativos com conversa em português, televisão, música, ruído doméstico e palavras parecidas.
4. Reserve gravações de validação que não entraram no treino. Quando houver várias pessoas, separe também falantes entre treino e avaliação.
5. Exporte o classificador **ONNX** e salve como `models/xupon.onnx`, ao lado de `melspectrogram.onnx` e `embedding_model.onnx`.
6. Execute `cargo run --release --locked` e teste no microfone/cômodo onde o assistente ficará.

O tempo e a qualidade de futuros treinamentos dependem dos dados, da pronúncia e do hardware. Para o modelo atual, os resultados do teste reservado estão no relatório; ainda falta avaliação doméstica ao vivo.

## Avaliar antes de integrar automações

Faça uma sessão com chamadas explícitas em diferentes volumes/distâncias e outra com áudio em que a chamada não aparece. Conte chamadas perdidas e ativações indevidas por hora, e ajuste `--threshold`. Registre também o atraso entre a fala e a confirmação verde. O limiar padrão reproduz o recomendado pelo Colab; qualquer alteração precisa ser reavaliada.

O teste com o modelo pronto “hey jarvis” comprova o caminho microfone → openWakeWord → interface; o desempenho desse modelo não comprova o desempenho de Xupon. Novas versões do modelo customizado podem substituir `models/xupon.onnx`; reinicie o aplicativo após a troca.

Os modelos distribuídos pelo openWakeWord têm condições próprias; confira a seção de licença do upstream e as licenças dos dados utilizados antes de distribuir um modelo treinado.
