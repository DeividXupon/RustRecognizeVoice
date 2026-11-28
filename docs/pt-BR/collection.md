# Gravar e revisar amostras da palavra de ativação

Use a coleta para reunir gravações locais antes de treinar um classificador. Ela funciona com microfone e ambiente Python preparados, inclusive sem modelo de ativação ou serviços na nuvem. Inicie o coletor em um terminal com pelo menos 60 colunas × 22 linhas.

```sh
bash scripts/run.sh --collect
```

O microfone começa **parado**. Clique com o esquerdo, diga a palavra uma vez e clique novamente para salvar. A meta é de 200 amostras por pasta. A tela recupera os WAVs existentes ao iniciar. Para escolher outra pasta, use `bash scripts/run.sh --collect --samples-dir /pasta/das/amostras`.

| Ação | No painel principal | Na lista aberta com `L` |
| --- | --- | --- |
| Começar ou encerrar uma gravação | Clique esquerdo ou `Espaço` | `Espaço` |
| Ouvir ou parar de ouvir a última amostra | Clique do meio ou `P` | Clique do meio ou `P` |
| Apagar a última amostra | Clique direito ou `Backspace` | Clique direito |
| Escolher uma amostra | Abra a lista com `L` | `↑`, `↓`, roda do mouse ou clique na linha |
| Ouvir a seleção | Abra a lista | `Enter` ou botão **Ouvir selecionado** |
| Apagar a seleção | Abra a lista | `Delete`, `Backspace` ou botão **Apagar** |
| Voltar ou sair | `Q`, `Ctrl+C` ou `Esc` | `Esc` fecha a lista |

O clique direito apaga a última gravação apenas uma vez. Salvar uma nova amostra libera esse atalho, mesmo se você já tiver fechado e reaberto o aplicativo. Na lista, **Backspace apaga a seleção atual** e permite continuar revisando outros itens. Mantenha `.collection.json` junto dos WAVs para preservar a trava do atalho, e use apenas uma sessão de coleta por diretório. O arquivo `.session.lock` evita alterações concorrentes.

O player termina de salvar antes de atender um pedido de reprodução. Se a amostra acabou de ser descartada, o painel mostra o motivo. Começar outra gravação interrompe a reprodução. Parar ou sair com uma gravação válida em andamento finaliza o arquivo. A coleta descarta tomadas com menos de 0,35 s ou perda de áudio e encerra automaticamente a gravação aos 10 s. O botão de gravação é bloqueado ao atingir 200 amostras.

Os arquivos em `data/xupon/` usam PCM mono, 16 bits, 16 kHz. A captura padrão pede blocos de 20 ms e latência de 200 ms. Usa conversão para mono e reamostragem sem ganho automático ou redução de ruído. Para comparar o filtro opcional SpeexDSP com a captura padrão, grave em outra pasta.

```sh
bash scripts/run.sh --collect --denoise --samples-dir data/comparacao-filtro
```

O filtro reduz graves abaixo de 70 Hz e aplica supressão de até 20 dB. Use o mesmo tratamento na detecção se treinar o classificador com esse áudio. `--raw-audio` seleciona a captura padrão sem filtro. Os WAVs existentes permanecem como foram gravados. [Filtro SpeexDSP](https://www.speex.org/docs/api/speex-api-reference/group__SpeexPreprocessState.html)

## Se o terminal interceptar o mouse

Use `P` para reproduzir a última amostra. Para identificar que botões chegam à aplicação, feche a coleta e execute `python3 scripts/check-mouse.py` no mesmo terminal. Clique nos três botões e pressione `Q`. O relatório de botões recebidos aparece em `logs/mouse-check.log`. O diagnóstico funciona sem captura de áudio. No SSH, quem reproduz a amostra é a máquina onde o coletor está rodando. [Diagnóstico de saída no WSL](troubleshooting.md#conferir-a-saída-da-coleta)

Ouça o material antes de gerar variações. Separe vozes e gravações independentes para avaliação. As instruções de treino explicam como organizar os lotes e avaliar falsos acionamentos. [Treinamento em português](../treinamento.md) · [Avaliação da palavra de ativação](../wake-word.md)
