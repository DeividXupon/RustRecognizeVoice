# Diagnosticar microfone, saída e ativação

## Ver qual dispositivo está em uso

Rode estes comandos a partir da raiz da instalação. O primeiro consulta o modo automático e o segundo lista os dispositivos PortAudio do modo legacy. No PortAudio, `*` marca a entrada padrão. Se ela for virtual, selecione o microfone desejado nas configurações de som e reabra o Xupon. No macOS, verifique também se o terminal pode acessar o microfone.

```sh
bash scripts/run.sh --list-devices
bash scripts/run.sh --pipeline legacy --list-devices
```

No fluxo streaming, o host acompanha os dispositivos padrão do Windows para a função `eConsole`. Ele solicita captura RAW ao driver e mostra o resultado em `raw_capture`. Ao trocar ou desconectar um dispositivo, o host cancela buffers pendentes, reinicia o cancelador de eco e tenta reabrir a cada 500 ms. Repita um comando interrompido após o painel voltar a ouvir. O contexto válido permanece disponível. [Dispositivos padrão do Windows](https://learn.microsoft.com/en-us/windows/win32/coreaudio/getting-the-default-device-endpoint-for-stream-routing) · [Notificações de troca](https://learn.microsoft.com/en-us/windows/win32/api/mmdeviceapi/nn-mmdeviceapi-immnotificationclient)

Se faltar o host, execute `bash scripts/setup-audio-host.sh` no WSL Ubuntu x86_64 com interoperabilidade Windows. Ele compila para `x86_64-pc-windows-gnu` usando o toolchain fixado e prepara `.runtime/audio-host/xupon-audio-host.exe`. Abra **Atividade** no painel web e filtre por dispositivos de áudio ou por diagnóstico.

## Ouvindo durante a reprodução

No streaming, o cancelamento de eco (AEC3) usa o loopback da saída para tratar a captura. O Xupon só aceita a palavra de ativação durante a própria fala quando dispõe da referência e dos timestamps. Use Espaço para interromper se essa condição faltar. A qualidade do cancelamento depende do microfone, dos alto-falantes e do ambiente. [Implementação Sonora](https://docs.rs/sonora/0.3.0/sonora/)

No modo legacy, o detector pausa durante a reprodução e por mais 350 ms. O player pode usar PortAudio, PulseAudio ou Windows/NAudio. Para configurar os dispositivos de saída do player Windows, consulte o [modelo de áudio](../../config/audio.example.json).

## Preparar o modo legacy no WSL

No Ubuntu 24.04/WSLg x86_64, você pode instalar as bibliotecas apenas para o projeto.

```sh
bash scripts/setup-audio-wsl.sh
bash scripts/run.sh --pipeline legacy
```

O instalador extrai as bibliotecas para `.runtime/audio/`. O launcher usa a fonte padrão do PulseAudio do WSLg neste processo. O assistente legacy sem um índice de dispositivo usa `pacat --record`. A seleção explícita de uma entrada usa SoundDevice/PortAudio. [Captura SoundDevice](https://python-sounddevice.readthedocs.io/en/latest/api/streams.html) · [Reamostragem SoXR](https://python-soxr.readthedocs.io/en/latest/soxr.html)

Se preferir as bibliotecas do sistema, os comandos abaixo as instalam e listam as fontes de entrada.

```sh
sudo apt install libasound2-plugins pulseaudio-utils
pactl info
pactl list short sources
```

O WSLg geralmente fornece `PULSE_SERVER=unix:/mnt/wslg/PulseServer`. Escolha uma entrada de microfone. Nomes com `monitor` costumam representar a saída do computador. Se o PortAudio precisar de uma rota ALSA para o PulseAudio, incorpore as linhas abaixo a seu `~/.asoundrc` preservando as demais definições.

```text
pcm.!default { type pulse }
ctl.!default { type pulse }
```

Use `bash scripts/run.sh --device 2` para selecionar uma entrada pelo índice exibido e iniciar o modo legacy. Reinicie para trocar manualmente de índice. Nesse modo, perder dados, encerrar a conexão ou ficar 1,5 s sem amostras inicia a reconexão. O painel volta a indicar a entrada ativa quando recebe áudio. São até três falhas consecutivas, com 500 ms entre tentativas. Dez segundos de captura estável renovam o limite. O watchdog da interface aguarda até 15 s. Repita a frase cuja transcrição foi interrompida.

Para usar a saída do Windows no modo legacy, execute `python3 scripts/setup-windows-audio.py` e inicie com `bash scripts/run.sh --pipeline legacy --playback-backend windows`. Para usar o servidor de áudio do Linux, selecione `--playback-backend pulse`. [Licença NAudio](../../licenses/NAudio.txt)

## Há volume no medidor, mas o chamado não funciona

1. Se a tela indicar demonstração, saia com **Q** e rode `make run` para abrir a escuta com o áudio padrão do sistema.
2. Se aparecer “aguardando modelo”, confira seu classificador e os dois extratores na pasta de modelos. O classificador Xupon precisa ser fornecido separadamente. [Instalação e teste com modelo alternativo](installation.md#experimentar-outro-classificador)
3. Use `bash scripts/run.sh --no-transcription` para separar o teste de ativação dos serviços de rede. Na tela, observe o score e o limiar enquanto diz a palavra. O score é uma saída do classificador, em uma escala própria.
4. Ajuste `+` (ou `=`) para elevar o limiar, ou `-` para baixá-lo em passos de 0,01. Anote tanto falhas de detecção quanto ativações por conversa, ruído e TV. A mudança não reescreve o ONNX.

Para reproduzir os parâmetros da avaliação do Xupon, use `bash scripts/run.sh --threshold 0.999622 --confirm-frames 1 --cooldown-ms 2000` com o modelo Xupon selecionado. O detector avalia blocos de 80 ms. Com uma confirmação, só a subida do limiar aciona o chamado. É preciso cair abaixo do limiar e respeitar o intervalo mínimo de 2 s para acionar outra vez. `--confirm-frames` aceita 1 a 25. Reiniciar o detector aquece a inferência com 50 blocos de silêncio sintético sem emitir ativações. [Métricas e limitações da avaliação](../wake-word.md)

## Medir a demora até a resposta

A página **Atividade** do painel usa a tabela `turn_metrics` para exibir por turno os instantes da última fala detectada, fim de captura, STT final, primeiro texto, primeiros bytes de áudio e início ou fim da reprodução, quando disponíveis. A métrica `response_latency_ms` usa a última fala detectada e o início confirmado da saída. Medir o instante em que o som chega ao ouvinte requer o dispositivo real.

Para comparar os transportes legacy e streaming, comece pela prévia local com `.venv/bin/python scripts/benchmark-pipeline.py --count 30`. O guia técnico explica o que o teste inclui, os custos da opção `--live` e os resultados da avaliação histórica com 30 pares. Para medir a contribuição da compreensão do pedido e da execução das ferramentas, use a avaliação específica do roteador. [Medição da entrega de áudio](../engineering/voice-interaction.md#measure-audio-delivery) · [Avaliação do roteador](../engineering/intent-routing.md#evaluate-the-router)
