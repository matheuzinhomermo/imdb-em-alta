# IMDb em alta

Mostra quais filmes e séries estão ganhando votos mais rápido no IMDb. Atualiza sozinho todo dia, de graça, usando o GitHub.

Dados: [IMDb Non-Commercial Datasets](https://developer.imdb.com/non-commercial-datasets/), para uso pessoal e não comercial.

## Como colocar no ar (uma vez só, uns 10 minutos)

### 1. Criar o repositório
1. Entre no [github.com](https://github.com) e clique em **+** (canto de cima) → **New repository**.
2. Em *Repository name*, escreva `imdb-em-alta`.
3. Marque **Public**. A página grátis só funciona em repositório público.
4. Não marque nada mais e clique em **Create repository**.

### 2. Enviar os arquivos
1. Descompacte o arquivo `imdb-em-alta.zip` no seu computador.
2. **Mostre os arquivos ocultos**, porque existe uma pasta chamada `.github`, com ponto no começo, que o computador esconde:
   - **Mac:** no Finder, aperte `Cmd + Shift + .` (ponto).
   - **Windows:** no Explorador de Arquivos, vá em **Exibir** → **Mostrar** → **Itens ocultos**.
3. Na página do repositório novo, clique no link **uploading an existing file**.
4. Abra a pasta `imdb-em-alta`, selecione **tudo o que está dentro dela** (inclusive `.github`) e arraste para a página.
5. Clique em **Commit changes**.
6. Confira se aparece a pasta `.github` na lista de arquivos do repositório. Sem ela, a atualização automática não funciona.

### 3. Ligar a página
1. No repositório, vá em **Settings** → **Pages** (menu da esquerda).
2. Em *Build and deployment* → *Source*, escolha **GitHub Actions**.

### 4. Rodar pela primeira vez
1. Clique na aba **Actions**. Se o GitHub perguntar, clique no botão verde para ativar os workflows.
2. Clique em **Atualizar ranking**, à esquerda, e depois em **Run workflow** → **Run workflow**.
3. Espere uns 3 a 5 minutos, até aparecer um ✓ verde.

### 5. Abrir
A página fica em:

```
https://SEU-USUARIO.github.io/imdb-em-alta/
```

Troque `SEU-USUARIO` pelo seu nome de usuário do GitHub. No celular, abra o link e use **Adicionar à tela de início** para ter um atalho, como se fosse um app.

## O que esperar nos primeiros dias

- **Dia 1:** guarda a primeira foto dos votos. Ainda não tem ranking.
- **Dia 2:** primeiro ranking. Os números “por semana” são estimativas, marcados com `*`.
- **Dia 8:** aparecem as tendências (exponencial, acelerando, linear, esfriando).
- **Curva:** vai se completando até chegar a 30 dias.

A atualização roda sozinha todo dia às 8h23 e às 18h23 (horário de Brasília). Não depende do seu computador.

- Filmes e séries têm **rankings separados**, em duas abas.
- O ranking é ordenado por **Em alta**: o que está grande e acima do normal ao mesmo tempo (média, meio a meio, entre os votos de hoje e o Disparando).
- **Disparando**: votos novos do dia divididos pelo normal de títulos parecidos (mesmo tipo, tamanho e idade), calculado com todos os dias do último mês e ajustado ao movimento do IMDb no dia. Mostra quem saiu do normal de repente, mesmo que seja pequeno.
- **Séries** são medidas pelo episódio: “Votos” é o total do episódio mais votado e “Hoje” são os votos novos do episódio que mais ganhou. Uma pessoa que dá nota em 150 episódios de uma vez conta 1, e não 150.
- A **nota** (joinha azul ou rosa) aparece quando a divisão de notas de 1 a 10 do título já foi coletada.

## Coletor de notas (no seu PC)

A divisão de notas de 1 a 10 (o joinha azul ou rosa) é coletada no seu PC, porque o IMDb bloqueia os servidores do GitHub. Para instalar, abra o PowerShell e cole:

```
irm https://raw.githubusercontent.com/matheuzinhomermo/imdb-em-alta/main/coletor/instalar.ps1 | iex
```

Ele pede a chave do GitHub (que só pode gravar neste projeto), agenda a coleta para todo dia às 9h e ao entrar no Windows, e faz a primeira coleta na hora. Os números vão para o ramo `notas` do repositório. Tudo fica na pasta `imdb-coletor` dentro da sua pasta de usuário; o que aconteceu em cada coleta está em `coletor.log`.

## Mudar os filtros

1. No repositório, clique em `config.json` e depois no lápis ✏️ (*Edit*).
2. Mude os números, por exemplo `"min_votos_total": 500` ou `"min_votos_novos_semana": 50`.
3. Clique em **Commit changes**. A próxima atualização já usa os números novos. Para ver na hora, rode de novo pela aba **Actions**.

Na página, a seção **Sobre os filtros** mostra quantos títulos passariam com outros números e quantos votos por semana é normal para cada tamanho de título. Use isso para decidir.

Outras opções do `config.json`:
- `tipos`: quais tipos entram (`movie` = filme, `tvSeries` = série, `tvMiniSeries` = minissérie; dá para incluir `tvMovie`, `tvSpecial`).
- `estreia_dias`: até quantos dias depois do ano de lançamento conta como estreia.
- `classificacao`: os limites que separam exponencial, acelerando, linear e esfriando. `classificar_a_partir_de_votos_dia` é o mínimo de votos por dia para classificar; abaixo disso aparece “pouco volume”.
- `series`: os mínimos para séries, que são menores porque séries são medidas pelo episódio.
- `em_alta`: o peso dos votos de hoje no “Em alta” (0,5 = meio a meio com o Disparando).
- `acima_do_esperado`: quantos títulos parecidos são necessários para a comparação do “Disparando” valer.
- `coleta_de_notas`: limites testados no diagnóstico da lista de coleta da divisão de notas e quantos dias de votos por episódio ficam guardados.

## Se algo der errado

- **A página diz que ainda não há dados:** a primeira execução ainda não terminou, ou falhou. Veja a aba **Actions**.
- **Apareceu um ✗ vermelho em Actions:** clique nele para ver a mensagem. Se for “falha ao baixar”, o IMDb estava fora do ar, e a execução do dia seguinte resolve. O histórico não se perde.
- **O GitHub mandou e-mail dizendo que o workflow falhou:** mesma coisa; abra a aba **Actions**.

## Como funciona (para curiosos)

- `scripts/atualizar.py` baixa `title.ratings.tsv.gz` (votos), `title.basics.tsv.gz` (nomes e tipos) e `title.episode.tsv.gz` (episódios de cada série), guarda a foto do dia e calcula tudo. Filmes são medidos pelos próprios votos; séries, pelo episódio (o mais votado e o que mais ganhou votos no dia, guardados em `historico/series`).
- Os votos de cada episódio ficam em `historico/episodios` no branch `dados`: o estado completo de hoje e do dia anterior, mais um arquivo por dia (35 dias) só com os episódios que ganharam votos.
- A tendência desconta o movimento geral do IMDb em cada dia: se todo mundo ganha 60% mais votos no sábado, isso não conta como o título acelerando. O “Disparando” também desconta: cada dia do último mês usado na comparação é ajustado ao movimento daquele dia.
- `.github/workflows/teste-imdb.yml` é um teste manual que tenta abrir uma página de notas do IMDb pelos servidores do GitHub.
- A comparação do “Disparando” usa os últimos 30 dias. Para lançamentos que entraram no histórico depois que ele começou, compara primeiro com títulos da mesma semana de vida (`historico/primeira_vez.tsv.gz` guarda o dia em que cada título entrou). Grupos com poucos títulos, como lançamentos gigantes, guardam os exemplos de cada dia por até um ano em `historico/comparacao`, para a comparação deles ficar mais precisa com o tempo.
- `site/coleta.json` é a lista da contagem especial (divisão de notas de 1 a 10, coletada no seu PC): os 200 filmes e as 200 séries com mais votos no dia são coletados todo dia, os 100 primeiros aparecem, e quem já entrou e saiu passa para a coleta mensal (`historico/lista_coleta.tsv.gz`).
- O histórico fica no branch `dados` do repositório, um arquivo por dia, por até 120 dias. Ele é regravado num único commit, para o repositório não crescer sem parar.
- `site/index.html` é a página; ela lê `dados.json`, gerado a cada atualização.
- `.github/workflows/atualizar.yml` é o agendamento diário.
