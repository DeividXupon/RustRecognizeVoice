# Xupon — novo detector openWakeWord

Relatório fornecido pelo treinamento no Google Colab, incorporado em 24/11/2026. Os números abaixo são dessa avaliação; não representam uma nova avaliação doméstica feita nesta integração.

Treinado do zero no Google Colab, com GPU T4 e extratores oficiais congelados. Não usa xupon_esculta.onnx.

- 50.000 positivos: 41.500 treino, 4.000 validação, 4.500 teste. Divisão por voz e gravação original preservada.
- 40.000 variações naturais e 10.000 experimentais incluídas; hashes conferidos.
- 9.697 negativos: palavras parecidas e fala TTS, fala natural FLEURS em português/inglês, silêncio e ruídos gerados.
- Janela final: 16 embeddings de 96 valores. Classificador e limiar selecionados somente com treino/validação.
- **Limiar recomendado: 0.999622**; eventos por subida do limiar, com intervalo mínimo de 2 segundos.
- **Teste positivo: 4487/4500 (99.71%).**
- **Falsos positivos em clipes: 0/1988.**
- **Negativos contínuos: 0 eventos em 2.163 h (0.000/h).**
- Fluxo misto: 100/100 chamadas detectadas, 0 eventos fora das chamadas, 17.85 minutos.
- ONNX passou pela checagem estrutural e executou pela API normal openWakeWord.Model.predict. Avaliação em lotes reproduz os contextos de 80 ms, validada numericamente contra a API normal.

Limitações: teste positivo representa 8 vozes e 90 gravações originais; as variações são correlacionadas. Pronúncia não foi revisada manualmente. Negativos TTS repetem vozes entre grupos, mas não frases; os sistemas de síntese positivos e negativos diferem. FLEURS usa divisões oficiais com frases repetidas entre grupos excluídas; independência de locutores negativos não verificada. Testes contínuos são concatenações de corpus, sem teste doméstico ao vivo. Quatro segundos iniciais de aquecimento foram excluídos. Zero falso positivo, se observado, não significa taxa real zero.

Detalhes por voz, família e perfil, histórico e verificações: [metrics.json](xupon-openwakeword-metrics.json). Fonte de fala natural: Google FLEURS, CC BY 4.0 — https://huggingface.co/datasets/google/fleurs.

Auditoria: os 50.000 WAVs coincidem com seus hashes e com o cache local; nenhum arquivo silencioso ou saturado foi encontrado. A versão CUDA do cálculo mel apresentou diferença no silêncio absoluto; a avaliação final usou mel na CPU e foi conferida contra a API normal.

Resultado por família: {"experimentais": {"detected": 893, "total": 900}, "naturais": {"detected": 3594, "total": 3600}}.

Uso: instale openwakeword 0.6.0 e execute `python usar_xupon.py arquivo.wav` na pasta com os três ONNX. Entrada mono PCM16, 16 kHz, blocos de 1.280 amostras; limiar exato 0.999622 e intervalo de 2 s entre eventos. O exemplo inclui o mesmo aquecimento usado na avaliação.

## Integração neste projeto

O classificador ativo é `models/xupon.onnx`, com SHA-256 `59d2a29646b86de48d9443662fe18b2be7edac1c844dcbdff7ae46d6e104ea98`. Os dois extratores oficiais fornecidos no pacote têm os mesmos hashes dos instalados neste projeto. A procedência e os parâmetros locais ficam em `models/xupon.model.json`.

Com `bash scripts/run.sh --pipeline streaming`, o detector reconhece **Xupon**, usa o limiar `0.999622`, uma única subida do limiar e intervalo mínimo de 2.000 ms. Uma subida durante o intervalo é descartada; um score mantido alto não gera um evento atrasado. Basta cair abaixo do próprio limiar para rearmar. A opção `--confirm-frames` permite experimentar mais blocos, mas altera a regra avaliada.

A inferência usa CPU e a API normal `openwakeword.Model.predict`, em blocos de 1.280 amostras. Ao carregar ou reiniciar os contextos do detector, o worker processa 50 blocos de silêncio sintético (quatro segundos de áudio), descartando seus scores. Isso não exige quatro segundos de espera em tempo real nem publica ativações de aquecimento.

Para testar um WAV local sem microfone ou serviços na nuvem:

```bash
.venv/bin/python scripts/usar_xupon.py arquivo.wav --assets models
```

O novo modelo não reproduz os resultados do relatório só por estar instalado: microfone, AEC, ambiente e áudio ao vivo ainda precisam de avaliação. Alterar o limiar, filtros ou regra de confirmação também muda as condições dos testes acima.

### Conferência local da integração

Em 24/11/2026, foram comparados 24 clipes (oito vozes do teste, com três perfis de variação cada) usando o carregamento do aplicativo e a API de referência, ambos com aquecimento. A diferença máxima entre os scores foi zero; ambos detectaram 23 dos 24 clipes no limiar recomendado. Esse teste pequeno verifica a integração e não substitui a avaliação completa do Colab. Outros 40 segundos de silêncio e ruído gaussiano baixo não produziram ativações. Não foi realizado teste doméstico ao vivo nesta conferência.
