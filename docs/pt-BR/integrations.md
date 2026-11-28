# Pesquisas na web e jogos com OpenCode

Pesquisa e Play TV são opcionais e começam desativados em instalações novas. Cada integração usa um processo OpenCode local com funções próprias. Configure as contas e os caminhos da sua instalação antes de habilitá-las.

## Habilitar pesquisa

1. Instale o CLI `opencode` no PATH ou em `~/.opencode/bin/opencode`. O contrato HTTP foi verificado com a versão 1.17.17.
2. Conecte sua conta com `opencode providers login --provider opencode` ou exporte `OPENCODE_API_KEY`. O arquivo nativo alternativo é `$XDG_DATA_HOME/opencode/auth.json`, normalmente `~/.local/share/opencode/auth.json`. Para outro arquivo de credenciais, indique seu caminho em `credentials_file`.
3. Habilite `enabled` em `config/research.json`, reinicie o painel e peça “pesquise as notícias sobre…” ou “confira esta fonte…”. O painel exibe progresso, fontes, modelo e tentativas. A chave e o áudio da conversa ficam fora da consulta. [Modelo de configuração](../../config/research.example.json) · [Pesquisa web do OpenCode](https://opencode.ai/docs/websearch/)

O serviço de pesquisa escuta em loopback com porta dinâmica e autenticação interna. Só habilita `websearch` e `webfetch`. A cópia temporária de credenciais contém apenas o registro do provedor OpenCode e é removida ao encerrar. Uma falha na pesquisa aparece no painel e permite continuar usando o microfone e as respostas diretas.

Com `prefer_free: true`, o Xupon lê o catálogo local `/config/providers`, seleciona modelos com custo declarado zero, texto e ferramentas e tenta um por vez. Para os valores de exemplo, a operação tem 120 s de prazo total, até 18 s por tentativa gratuita e reserva de 30 s para `opencode/glm-5.3-flash`. A primeira resposta com pesquisa efetiva e fontes válidas encerra as tentativas. Se o catálogo estiver inacessível ou nenhum candidato funcionar, a reserva pode usar saldo do Console. Com `prefer_free: false`, o pedido vai diretamente ao modelo de reserva. Uma nova ativação cancela as tentativas seguintes. [Catálogo do OpenCode](https://opencode.ai/docs/console/models/)

As pesquisas concluídas da mesma conversa reutilizam a sessão e o workspace em `data/opencode-research/`, inclusive após reinício. O ID acompanha o contexto da conversa. Tentativas interrompidas são limpas antes da próxima. Dizer “inicie uma nova conversa” encerra o vínculo da sessão anterior e comunica eventuais erros de limpeza no painel. O modo `--no-voice` mantém a pesquisa e as fontes em texto. A [configuração de áudio](audio.md) explica a espera falada e as confirmações.

## Abrir um jogo no PC ou na TV

Indique o jogo e o destino, por exemplo “abra Majora na TV”. Se faltar um deles, o Xupon pergunta. É possível começar no PC ou usar Moonlight na TV. Com a TV, abra Moonlight e escolha o PC e o Desktop. Confira imagem, som e controle na sessão atual.

Configure em `config/play-tv.json` a skill `play-tv` e seus caminhos para Sunshine e os quatro jogos. São eles Ocarina clássico (Ship of Harkinian), Breath of the Wild (Cemu), Ocarina remake (Lichii) e Majora PT-BR (Zelda 64: Recompiled). Habilite o recurso após conferir os arquivos. O adaptador relê a configuração e a skill a cada pedido. Uma mudança entre preparação e execução invalida o pedido antigo. [Modelo de configuração](../../config/play-tv.example.json)

O comando abaixo verifica os caminhos e processos configurados sem abrir um jogo. Execute-o na raiz do repositório, no WSL com interoperabilidade do Windows.

```sh
PYTHONPATH=backend .venv/bin/python -m xupon.features.media_control.service check
```

O agente de jogos carrega a skill em um serviço sob demanda e usa `opencode/glm-5.3-flash`. A seleção de modelos gratuitos se aplica à pesquisa. A ponte Windows valida os arquivos e Sunshine, abre ou reutiliza o jogo e tenta trazer a janela ao primeiro plano. Para Majora, a configuração exige Zelda 64: Recompiled. Outro jogo aberto requer que você salve e feche a partida. Controles, saves e pareamentos continuam sob seu comando.

O painel distingue “preparando jogo”, “ação verificada” e “precisa de atenção”. Cada ação tem uma sessão isolada e um registro privado em `data/play-tv/jobs/`. Repetições do mesmo pedido reutilizam o resultado. Uma execução de resultado incerto pede conferência. Cancelar invalida um pedido que ainda não começou. Você pode fechar manualmente um jogo já aberto.
