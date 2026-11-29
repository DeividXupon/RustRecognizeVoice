# Pesquisa na web

A pesquisa na web é opcional e começa desativada em instalações novas. Abra **Pesquisa web** no painel, habilite o recurso e salve a ordem dos motores. Peça, por exemplo, “pesquise as notícias sobre…”. O painel exibe o andamento, o buscador utilizado e as fontes.

## Busca direta com DDGS e SearXNG

```json
{
  "enabled": true,
  "engines": ["ddgs", "searxng"],
  "searxng_url": ""
}
```

O Xupon consulta os buscadores pela conexão do usuário e envia até dez trechos curtos e seus links ao redator. O painel mostra os mesmos links. Usa o segundo buscador se o primeiro falhar ou ficar sem fontes utilizáveis. A ordem padrão é DDGS seguido de SearXNG. Inverta a ordem para priorizar SearXNG ou indique apenas um buscador. A busca usa os trechos retornados pelos buscadores como evidência.

Se a primeira página tiver de uma a nove fontes utilizáveis, o Xupon consulta uma segunda página dentro do mesmo prazo de dez segundos do buscador. Se essa consulta falhar, mantém os resultados da primeira página.

O roteador preserva nomes públicos, versões, números e lugares relevantes com a grafia do pedido, como “DDGS” e “Python 3.11”. O Xupon resolve expressões como “amanhã” e “ano que vem” no fuso da instalação antes da busca. O redator recebe a data resolvida e o dia da semana para pedidos sobre um dia específico. [Configuração do fuso](../reference/configuration.md#launcher-environment)

O setup instala o DDGS e uma versão fixa do SearXNG. No painel **Pesquisa na web**, deixe o endereço externo em branco para usar o SearXNG integrado. O Xupon inicia o subprocesso quando precisa buscar e o encerra ao final da consulta. O subprocesso acessa buscadores públicos pela internet e usa um canal local com o Xupon, sem abrir uma porta. O endereço padrão antigo `http://127.0.0.1:8080` também seleciona esse modo. Informe outro endereço para usar uma instância externa com busca em JSON. [Modelo de configuração](../../config/research.example.json) · [API de busca do SearXNG](https://docs.searxng.org/dev/search_api.html)
