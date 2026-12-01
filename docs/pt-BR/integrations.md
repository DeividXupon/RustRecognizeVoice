# Pesquisa na web

A pesquisa na web é opcional e começa desativada em instalações novas. Em **Serviços → Ferramentas → Pesquisa web**, ative a pesquisa e escolha o buscador principal. Abra **Ordem da cascata** na engrenagem do cartão para adicionar, ordenar ou remover buscadores de reserva. Clique em **Salvar e aplicar**. Peça, por exemplo, “pesquise as notícias sobre…”. O painel exibe o andamento, o buscador utilizado e as fontes.

## Busca direta

```json
{
  "enabled": true,
  "engines": ["ddgs", "searxng"],
  "searxng_url": ""
}
```

O Xupon consulta os buscadores pela conexão do usuário e envia até dez trechos curtos e seus links ao redator. O painel mostra os mesmos links. Passa ao próximo buscador se a tentativa falhar ou ficar sem fontes utilizáveis. A ordem padrão é DDGS seguido de SearXNG. Inverta a ordem para priorizar SearXNG ou indique apenas um buscador. A busca usa os trechos retornados pelos buscadores como evidência.

No DDGS e no SearXNG, se a primeira página tiver de uma a nove fontes utilizáveis, o Xupon consulta uma segunda página dentro do mesmo prazo de dez segundos do buscador. Se essa consulta falhar, mantém os resultados da primeira página.

O roteador preserva nomes públicos, versões, números e lugares relevantes com a grafia do pedido, como “DDGS” e “Python 3.11”. O Xupon resolve expressões como “amanhã” e “ano que vem” no fuso da instalação antes da busca. O redator recebe a data resolvida e o dia da semana para pedidos sobre um dia específico. [Configuração do fuso](../reference/configuration.md#launcher-environment)

O setup instala o DDGS e uma versão fixa do SearXNG. O endereço externo do SearXNG aparece no cartão quando ele é o principal e na engrenagem quando é o reserva. Deixe o endereço em branco para usar o SearXNG integrado. O Xupon inicia o subprocesso quando precisa buscar e o encerra ao final da consulta. O subprocesso acessa buscadores públicos pela internet e usa um canal local com o Xupon, sem abrir uma porta. O endereço padrão antigo `http://127.0.0.1:8080` também seleciona esse modo. Informe outro endereço para usar uma instância externa com busca em JSON. [Modelo de configuração](../../config/research.example.json) · [API de busca do SearXNG](https://docs.searxng.org/dev/search_api.html)

### Exa

Em **Serviços → Ferramentas → Pesquisa web**, selecione **Exa** como principal e escolha o **Modo de busca da Exa** no cartão. Se a Exa for reserva, escolha o modo dentro da engrenagem da cascata. A escolha acompanha a Exa quando ela muda de posição. Em **Chaves de API**, informe a chave da Exa e clique em **Salvar e aplicar**. A variável de ambiente `EXA_API_KEY` tem prioridade sobre a chave salva.

Lite é o padrão. Auto equilibra velocidade e qualidade, Deep Lite expande a consulta e Deep pesquisa em várias etapas. Instant, Fast e Deep Reasoning aparecem como legados. Cada tentativa retorna até dez resultados com trechos das páginas. Com o idioma de fala `pt-BR`, o Xupon envia a preferência de país `BR`. Uma falha de autenticação, a falta de créditos ou a ausência de fontes utilizáveis faz a pesquisa continuar no próximo buscador da cascata. [API da Exa](https://exa.ai/docs/search/quickstart) · [Preços](https://exa.ai/pricing)

## Claude

Em **Serviços**, escolha **Claude** para interpretar pedidos, gerar respostas ou pesquisar na web. Cada cartão permite selecionar o modelo e adicionar o Claude como reserva na cascata. Os três serviços compartilham a chave da Anthropic salva no painel ou definida em `ANTHROPIC_API_KEY`. A pesquisa usa o país do idioma de fala e entrega fontes públicas citadas. [Configuração dos modelos](../guides/providers.md#claude) · [Chaves da Anthropic](https://platform.claude.com/settings/keys)

## OpenAI

Em **Serviços**, selecione **OpenAI** na entrada de voz, na interpretação de pedidos, na geração de respostas, na saída de voz ou na pesquisa web. Para usar a OpenAI como reserva, abra a engrenagem do serviço. Cada serviço tem seu próprio modelo. Todos usam a mesma chave em **Chaves de API** ou a variável `OPENAI_API_KEY` do lançador. A pesquisa usa o país do idioma de fala, quando disponível, e exige fontes públicas citadas. [Modelos e configuração](../guides/providers.md#openai) · [Criar chave](https://platform.openai.com/api-keys)

Na saída de voz da OpenAI, `[sussurro] É segredo. [normal] Pode falar.` pede um sussurro no primeiro trecho e a voz normal no segundo. O estilo continua até a próxima mudança. Uma risada, um suspiro ou uma pausa vale uma vez, na posição da marcação. Com `[happy]` ou `[feliz]`, o Xupon pede um sorriso na voz. Repetir a marcação mantém a entonação ao longo da frase.
