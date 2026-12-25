#!/usr/bin/env python3
"""
IMDb em alta — atualização diária.

1. Baixa os arquivos gratuitos do IMDb (datasets.imdbws.com, uso pessoal e não comercial).
2. Guarda uma "foto" com o número de votos de cada filme/série (pasta historico/dias).
3. Guarda também os votos de cada episódio (pasta historico/episodios) e, para cada
   série, o episódio mais votado e o que mais ganhou votos no dia (historico/series).
   Séries são medidas pelo episódio: tamanho = votos do episódio mais votado; votos do
   dia = votos novos do episódio que mais ganhou. Assim, uma pessoa que dá nota em 150
   episódios de uma vez conta 1, e não 150.
4. Compara com os dias anteriores e calcula:
   - "disparando": votos novos de hoje contra o normal de títulos parecidos (mesmo tipo,
     tamanho e idade) nos últimos 30 dias, e por até um ano nos grupos raros;
   - "em alta": mistura os votos de hoje com o "disparando" (grande e acima do normal);
   - tendência da curva (exponencial, acelerando, linear, esfriando), descontando o
     volume geral do IMDb em cada dia (fim de semana, feriado).
5. Gera site/dados.json, que a página site/index.html mostra, e site/coleta.json, a
   lista de títulos para a coleta da divisão de notas (1 a 10) feita no seu PC.

Só usa a biblioteca padrão do Python; não precisa instalar nada.
"""
import datetime as dt
import email.utils
import gzip
import json
import math
import os
import shutil
import statistics
import tempfile
import time
import urllib.request
from collections import defaultdict
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
PASTA_HIST = Path(os.environ.get("PASTA_HISTORICO", RAIZ / "historico"))
PASTA_DIAS = PASTA_HIST / "dias"
PASTA_EP = PASTA_HIST / "episodios"
PASTA_SERIES = PASTA_HIST / "series"
PASTA_ESP = PASTA_HIST / "esperado"  # normal de cada título em cada dia (para os períodos)
PASTA_SITE = Path(os.environ.get("PASTA_SITE", RAIZ / "site"))
PASTA_NOTAS = Path(os.environ.get("PASTA_NOTAS", RAIZ / "notas_coletadas"))  # ramo "notas", do coletor no PC
URL_BASE = os.environ.get("IMDB_URL_BASE", "https://datasets.imdbws.com").rstrip("/")

NOMES_TIPO = {
    "movie": "Filme", "tvSeries": "Série", "tvMiniSeries": "Minissérie",
    "tvMovie": "Filme de TV", "tvSpecial": "Especial de TV", "short": "Curta",
    "tvShort": "Curta de TV", "video": "Vídeo", "videoGame": "Jogo",
}
TIPOS_SERIE = {"tvSeries", "tvMiniSeries"}


def log(msg):
    print(msg, flush=True)


def carregar_config():
    with open(RAIZ / "config.json", encoding="utf-8") as f:
        return json.load(f)


# ---------------------------------------------------------------- arquivos

def baixar(nome, destino, tentativas=4):
    """Baixa um arquivo do IMDb e devolve a data de atualização informada pelo servidor."""
    url = f"{URL_BASE}/{nome}"
    for i in range(1, tentativas + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "imdb-em-alta (uso pessoal)"})
            with urllib.request.urlopen(req, timeout=600) as r, open(destino, "wb") as f:
                shutil.copyfileobj(r, f, 1 << 20)
                modificado = r.headers.get("Last-Modified")
            log(f"  baixado {nome} ({destino.stat().st_size / 1e6:.1f} MB)")
            return email.utils.parsedate_to_datetime(modificado) if modificado else None
        except Exception as e:  # rede instável: tenta de novo
            log(f"  falha ao baixar {nome} (tentativa {i}): {e}")
            if i == tentativas:
                raise
            time.sleep(30 * i)


def ler_tsv_gz(caminho, pular_cabecalho=True):
    with gzip.open(caminho, "rt", encoding="utf-8", newline="\n") as f:
        if pular_cabecalho:
            next(f)
        for linha in f:
            yield linha.rstrip("\n").split("\t")


def gravar_tsv_gz(caminho, cabecalho, linhas):
    caminho.parent.mkdir(parents=True, exist_ok=True)
    # mtime=0 deixa o arquivo idêntico byte a byte quando o conteúdo não muda
    with open(caminho, "wb") as bruto, gzip.GzipFile(fileobj=bruto, mode="wb", mtime=0) as gz:
        gz.write((cabecalho + "\n").encode())
        for campos in linhas:
            gz.write(("\t".join(str(c) for c in campos) + "\n").encode())


# ---------------------------------------------------------------- histórico de títulos

def salvar_dia(data, foto):
    """foto: {tconst: (votos do próprio título, votos somados dos episódios)}"""
    gravar_tsv_gz(PASTA_DIAS / f"{data.isoformat()}.tsv.gz", "tconst\tvotos\tvotos_episodios",
                  ((t, foto[t][0], foto[t][1] or "") for t in sorted(foto)))


def apagar_antigos(pasta, hoje, dias):
    limite = hoje - dt.timedelta(days=dias)
    for arq in pasta.glob("*.tsv.gz"):
        if dt.date.fromisoformat(arq.name[:10]) < limite:
            arq.unlink()


def carregar_dias(ate, quantos):
    """
    Lê as fotos mais recentes (até a data 'ate'). Devolve [(data, {tconst: tamanho})],
    onde tamanho é o total de votos do filme ou a soma dos votos dos episódios da série.
    """
    datas = sorted(dt.date.fromisoformat(a.name[:10]) for a in PASTA_DIAS.glob("*.tsv.gz"))
    datas = [d for d in datas if d <= ate][-quantos:]
    resultado = []
    for d in datas:
        votos = {}
        for campos in ler_tsv_gz(PASTA_DIAS / f"{d.isoformat()}.tsv.gz"):
            ep = campos[2] if len(campos) > 2 else ""
            votos[campos[0]] = int(ep) if ep and int(ep) > 0 else int(campos[1])
        resultado.append((d, votos))
    return resultado


def atualizar_primeira_vez(hoje, foto):
    """
    Guarda o dia em que cada título entrou no histórico (historico/primeira_vez.tsv.gz).
    Quem já estava na primeira foto fica sem data, porque pode ter estreado muito antes.
    """
    arq = PASTA_HIST / "primeira_vez.tsv.gz"
    registro = {}
    if arq.exists():
        for t, data in ler_tsv_gz(arq):
            registro[t] = dt.date.fromisoformat(data) if data else None
    else:  # primeira vez: reconstrói com as fotos que já existem
        datas = sorted(dt.date.fromisoformat(a.name[:10]) for a in PASTA_DIAS.glob("*.tsv.gz"))
        for i, d in enumerate(datas):
            for campos in ler_tsv_gz(PASTA_DIAS / f"{d.isoformat()}.tsv.gz"):
                registro.setdefault(campos[0], d if i else None)
    for t in foto:
        registro.setdefault(t, hoje)
    gravar_tsv_gz(arq, "tconst\tdata", ((t, d.isoformat() if d else "") for t, d in sorted(registro.items())))
    return registro


# ---------------------------------------------------------------- histórico de episódios

def ler_estado_episodios(caminho):
    """Devolve (data, {episodio: votos}) de um arquivo de estado, ou (None, {})."""
    if not caminho.exists():
        return None, {}
    linhas = ler_tsv_gz(caminho, pular_cabecalho=False)
    data = dt.date.fromisoformat(next(linhas)[0].split("=")[1])
    next(linhas)  # nomes das colunas
    return data, {c[0]: int(c[4]) for c in linhas}


def salvar_episodios(hoje, episodios, cfg):
    """
    episodios: [(episodio, serie, temporada, numero, votos)].
    Mantém dois estados completos (o de hoje e o do último dia anterior) e um arquivo
    por dia só com os episódios que ganharam ou perderam votos.
    Também grava, por dia, um resumo de cada série (historico/series): votos do
    episódio mais votado ontem e hoje, votos novos do episódio que mais ganhou e a soma
    dos votos novos de todos os episódios.
    Devolve {serie: [votos novos de cada episódio que mudou]}.
    """
    atual, anterior = PASTA_EP / "atual.tsv.gz", PASTA_EP / "anterior.tsv.gz"
    data_atual, estado_atual = ler_estado_episodios(atual)
    if data_atual is not None and data_atual < hoje:
        shutil.copyfile(atual, anterior)  # o estado de ontem vira a referência
        data_ref, ref = data_atual, estado_atual
    else:
        data_ref, ref = ler_estado_episodios(anterior)

    gravar_tsv_gz(atual, f"data={hoje.isoformat()}\nepisodio\tserie\ttemporada\tnumero\tvotos",
                  sorted(episodios))

    mudancas, por_serie = [], defaultdict(list)
    if data_ref is not None:
        for ep, serie, _temp, _num, votos in episodios:
            novos = votos - ref.get(ep, 0)
            if novos:
                mudancas.append((ep, serie, novos))
                por_serie[serie].append(novos)
        gravar_tsv_gz(PASTA_EP / "dias" / f"{hoje.isoformat()}.tsv.gz",
                      f"desde={data_ref.isoformat()}\nepisodio\tserie\tvotos_novos", sorted(mudancas))
        log(f"  {len(mudancas):,} episódios mudaram desde {data_ref}")

        resumo = defaultdict(lambda: [0, 0, 0, 0])  # tamanho ontem, tamanho hoje, maior ganho, soma
        for ep, serie, _temp, _num, votos in episodios:
            r = resumo[serie]
            antes = ref.get(ep, 0)
            r[0] = max(r[0], antes)
            r[1] = max(r[1], votos)
            r[2] = max(r[2], votos - antes)
            r[3] += votos - antes
        gravar_tsv_gz(PASTA_SERIES / f"{hoje.isoformat()}.tsv.gz",
                      f"desde={data_ref.isoformat()}\nserie\ttamanho_ontem\ttamanho_hoje\tmaior_ganho\tsoma_ganhos",
                      ((sr, *r) for sr, r in sorted(resumo.items())))
    apagar_antigos(PASTA_EP / "dias", hoje, cfg["coleta_de_notas"]["dias_de_episodios_guardados"])
    apagar_antigos(PASTA_SERIES, hoje, cfg["dias_guardados"])
    return por_serie


def carregar_series(ate, quantos):
    """
    Lê os resumos diários das séries (até a data 'ate'). Devolve {data: (dias desde o
    resumo anterior, {serie: (tamanho_ontem, tamanho_hoje, maior_ganho, soma_ganhos)})}.
    """
    resultado = {}
    arqs = sorted(a for a in PASTA_SERIES.glob("*.tsv.gz") if dt.date.fromisoformat(a.name[:10]) <= ate)
    for arq in arqs[-quantos:]:
        d = dt.date.fromisoformat(arq.name[:10])
        linhas = ler_tsv_gz(arq, pular_cabecalho=False)
        desde = dt.date.fromisoformat(next(linhas)[0].split("=")[1])
        next(linhas)
        resultado[d] = ((d - desde).days or 1, {c[0]: tuple(int(x) for x in c[1:]) for c in linhas})
    return resultado


# ---------------------------------------------------------------- cálculos

def tipo_do_grupo(t, m, com_episodios):
    """Filme; série medida pelo episódio; ou série sem episódios listados (pela página)."""
    if m["tipo"] not in TIPOS_SERIE:
        return "filme"
    return "serie_ep" if t in com_episodios else "serie_pag"


def exemplos_por_dia(fotos, series, com_episodios):
    """
    Para cada dia com foto: {título: (tamanho no dia anterior, votos novos por dia)}.
    Filmes (e séries sem episódios listados) vêm das fotos; séries com episódios vêm
    do resumo do dia (episódio mais votado e episódio que mais ganhou).
    Devolve [(dia anterior, dia, {título: (tamanho, ganho por dia)})].
    """
    resultado = []
    for (d0, f0), (d1, f1) in zip(fotos, fotos[1:]):
        dias = (d1 - d0).days
        ex = {}
        for t, v in f1.items():
            if t in com_episodios:
                continue
            v0 = f0.get(t)
            if v0:
                ex[t] = (v0, (v - v0) / dias)
        if d1 in series:
            gap, resumo = series[d1]
            for t, (tam0, _tam1, ganho, _soma) in resumo.items():
                if tam0 > 0:
                    ex[t] = (tam0, max(ganho, 0) / gap)
        resultado.append((d0, d1, ex))
    return resultado


def espalhar(pontos):
    """
    pontos: [(data, votos)] em ordem. Devolve {data: votos novos por dia}
    para cada dia do calendário coberto. Se faltar um dia (o IMDb às vezes
    pula atualizações), o ganho é dividido igualmente entre os dias.
    """
    ritmo = {}
    for (d0, v0), (d1, v1) in zip(pontos, pontos[1:]):
        dias = (d1 - d0).days
        for k in range(1, dias + 1):
            ritmo[d0 + dt.timedelta(days=k)] = (v1 - v0) / dias
    return ritmo


def volume_diario(fotos):
    """Total de votos novos por dia, somando todos os títulos acompanhados."""
    vol = {}
    for (d0, f0), (d1, f1) in zip(fotos, fotos[1:]):
        total = sum(max(v - f0[t], 0) for t, v in f1.items() if t in f0)
        dias = (d1 - d0).days
        for k in range(1, dias + 1):
            vol[d0 + dt.timedelta(days=k)] = total / dias
    return vol


def classificar(ultimos, cfg_c):
    """ultimos: votos novos por dia (já descontado o volume do IMDb), do mais antigo ao mais recente."""
    ultimos = [max(v, 0) for v in ultimos]  # remoções de votos pelo IMDb não contam como negativo
    n = len(ultimos)
    # mediana em vez de média: um salto de um dia só não muda a classificação
    inicio = sorted(ultimos[:3])[1]
    fim = sorted(ultimos[-3:])[1]
    razao = (fim + 1) / (inicio + 1)

    # ajuste de uma curva exponencial: log(votos do dia) contra o dia
    ys = [math.log(max(v, 0) + 1) for v in ultimos]
    xs = list(range(n))
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    syy = sum((y - my) ** 2 for y in ys)
    inclinacao = sxy / sxx
    regularidade = (sxy * sxy) / (sxx * syy) if syy > 0 else 0.0

    if razao < cfg_c["esfriando_abaixo_de"]:
        classe = "esfriando"
    elif razao <= cfg_c["linear_ate"]:
        classe = "linear"
    elif (inclinacao >= cfg_c["exponencial_crescimento_diario_min"]
          and regularidade >= cfg_c["exponencial_regularidade_min"]):
        classe = "exponencial"
    else:
        classe = "acelerando"
    return classe, math.exp(inclinacao) - 1, regularidade


def faixa_idade(ano, ano_hoje):
    idade = ano_hoje - ano if ano else 99
    if idade <= 0:
        return "0"
    if idade == 1:
        return "1"
    if idade <= 4:
        return "2-4"
    if idade <= 9:
        return "5-9"
    return "10+"


def media_aparada(valores, cortar=0.05):
    """
    Média sem os 5% maiores e os 5% menores valores: os maiores são os próprios
    títulos estourando, e os menores costumam ser remoções de votos em massa feitas
    pelo IMDb. Nenhum dos dois representa o 'normal' do grupo.
    """
    ordenados = sorted(valores)
    corte = math.floor(len(ordenados) * cortar)
    fica = ordenados[corte: len(ordenados) - corte] or ordenados
    return sum(fica) / len(fica)


def faixa_dias(primeira, dia):
    """
    Idade em dias, para títulos que entraram no histórico depois que ele começou
    (cruzaram 200 votos): é quase sempre a semana da estreia. Títulos que já estavam
    lá no começo não têm essa data (None).
    """
    if not primeira:
        return None
    dias = (dia - primeira).days
    for limite, nome in ((7, "d0-6"), (14, "d7-13"), (28, "d14-27"), (56, "d28-55"),
                         (112, "d56-111"), (224, "d112-223"), (365, "d224-364")):
        if dias < limite:
            return nome
    return None


def niveis_do_grupo(tipo, idade, log_tam, idade_dias=None):
    """
    Do grupo mais parecido ao mais largo, para quando faltar título parecido.
    Com idade em dias conhecida, compara primeiro com títulos da mesma semana de vida.
    """
    q = math.floor(log_tam * 4)  # quarto de potência de 10
    m = math.floor(log_tam * 2)  # meia potência de 10
    p = math.floor(log_tam)      # potência de 10
    por_dias = ((tipo, idade_dias, "q", q), (tipo, idade_dias, "m", m),
                (tipo, idade_dias, "p", p)) if idade_dias else ()
    por_ano = ((tipo, idade, "q", q), (tipo, idade, "m", m), (tipo, idade, "p", p))
    return por_dias + por_ano + (((tipo, idade_dias),) if idade_dias else ()) + (
        (tipo, idade),
        (tipo, "q", q),
        ("q", q),
    )


def chave_texto(chave):
    return "|".join(str(x) for x in chave)


def chave_de_texto(texto):
    tipo, idade, q = texto.split("|")
    return (tipo, idade, int(q))


def esperado_por_grupo(exemplos, meta, cfg, fator, primeira_vez, com_episodios, gravar_raros=True):
    """
    Para cada título, quantos votos novos por dia seriam normais hoje para títulos
    parecidos: mesmo tipo (filme ou série), mesma idade e tamanho parecido.

    A referência junta todos os dias guardados dos últimos 'dias_de_comparacao' dias,
    não só o dia de hoje: cada dia de cada título vira um exemplo de "título deste
    tamanho e idade ganhou tanto por cento de votos".
    Grupos raros (poucos títulos, como lançamentos gigantes) ainda guardam os exemplos
    de cada dia num arquivo à parte (pasta historico/comparacao) por até um ano;
    assim a comparação deles fica mais precisa com o tempo, sem pesar a atualização.
    Idade: em anos (ano de lançamento) para todos e, para quem entrou no histórico
    depois que ele começou, também em semanas de vida, que é a comparação preferida.
    Cada exemplo é descontado do movimento geral do IMDb naquele dia (fim de semana,
    feriado), e o resultado é ajustado ao movimento de hoje.
    O próprio título não entra no grupo dele.
    Se o grupo tiver poucos títulos, a faixa de tamanho é alargada antes de misturar
    idades, porque a idade é o que mais muda o ritmo de votos.
    O 'normal' do grupo é a média sem os 5% maiores e os 5% menores exemplos.
    """
    cfg_a = cfg["acima_do_esperado"]
    minimo = cfg_a["min_titulos_no_grupo"]
    hoje, ex_hoje = exemplos[-1][1], exemplos[-1][2]
    limite = hoje - dt.timedelta(days=cfg_a.get("dias_de_comparacao", 30))

    def chaves_do_exemplo(t, m, dia, v0):
        tipo = tipo_do_grupo(t, m, com_episodios)
        q = math.floor(math.log10(v0) * 4)
        chaves = [(tipo, faixa_idade(m["ano"], dia.year), q)]
        idade_dias = faixa_dias(primeira_vez.get(t), dia)
        if idade_dias:
            chaves.append((tipo, idade_dias, q))
        return chaves

    # exemplos guardados só no grupo mais fino; os grupos largos juntam os finos
    finos = defaultdict(lambda: ([], []))  # chave: (taxas, títulos)
    de_hoje = []  # exemplos do último dia, para o arquivo dos grupos raros
    dias_usados = 0
    for d0, d1, ex in exemplos:
        if d1 <= limite:
            continue
        dias = (d1 - d0).days
        fs = [fator.get(d0 + dt.timedelta(days=k)) or 1.0 for k in range(1, dias + 1)]
        f_medio = sum(fs) / len(fs)
        dias_usados += 1
        ultimo = d1 == hoje
        for t, (v0, ganho) in ex.items():
            m = meta.get(t)
            if m is None or not v0 or v0 <= 0:
                continue
            taxa = ganho / v0 / f_medio
            for chave in chaves_do_exemplo(t, m, d1, v0):
                taxas, titulos = finos[chave]
                taxas.append(taxa)
                titulos.append(t)
                if ultimo:
                    de_hoje.append((chave, t, taxa))

    # grupos raros: guarda os exemplos de hoje e junta os de antes da janela
    pasta_longa = PASTA_HIST / "comparacao"
    raro = cfg_a.get("grupo_raro_abaixo_de_titulos", 60)
    distintos = {k: len(set(v[1])) for k, v in finos.items()}
    raros = {k for k, n in distintos.items() if n < raro}
    if gravar_raros:
        if dias_usados and de_hoje:
            gravar_tsv_gz(pasta_longa / f"{hoje.isoformat()}.tsv.gz", "chave\ttconst\ttaxa",
                          ((chave_texto(k), t, f"{x:.4g}") for k, t, x in de_hoje if k in raros))
        apagar_antigos(pasta_longa, hoje, cfg_a.get("dias_de_comparacao_longa", 365))
    dias_longos = 0
    for arq in sorted(pasta_longa.glob("*.tsv.gz")):
        if dt.date.fromisoformat(arq.name[:10]) > limite:
            continue  # esses dias já estão na janela normal
        dias_longos += 1
        for chave, t, taxa in ler_tsv_gz(arq):
            k = chave_de_texto(chave)
            if k[0] == "serie":
                continue  # exemplos antigos de séries pela soma dos episódios: outra medida
            if k in finos and k not in raros:
                continue  # o grupo já tem exemplos de sobra na janela normal
            taxas, titulos = finos[k]
            taxas.append(float(taxa))
            titulos.append(t)

    def membros(nivel):
        """Chaves finas que fazem parte de um grupo de qualquer nível."""
        por_ano = [k for k in finos if not str(k[1]).startswith("d")]
        if nivel[0] == "q":
            return [k for k in por_ano if k[2] == nivel[1]]
        if len(nivel) == 3:  # (tipo, "q", q): todas as idades
            return [k for k in por_ano if k[0] == nivel[0] and k[2] == nivel[2]]
        if len(nivel) == 2:  # (tipo, idade): todos os tamanhos
            return [k for k in finos if k[:2] == nivel]
        tipo, idade, escala, n = nivel
        div = {"q": 1, "m": 2, "p": 4}[escala]
        return [k for k in finos if k[:2] == (tipo, idade) and k[2] // div == n]

    grupos = {}

    def grupo(nivel):
        if nivel not in grupos:
            taxas, titulos = [], []
            for k in membros(nivel):
                taxas += finos[k][0]
                titulos += finos[k][1]
            contagem = defaultdict(int)
            for t in titulos:
                contagem[t] += 1
            normal = media_aparada(taxas) if len(contagem) >= minimo else None
            grupos[nivel] = (normal, taxas, titulos, contagem)
        return grupos[nivel]

    fator_hoje = fator.get(hoje) or 1.0
    esperado = {}
    for t, (v0, _ganho) in ex_hoje.items():
        m = meta.get(t)
        if m is None or not v0 or v0 <= 0:
            continue
        tipo = tipo_do_grupo(t, m, com_episodios)
        niveis = niveis_do_grupo(tipo, faixa_idade(m["ano"], hoje.year), math.log10(v0),
                                 faixa_dias(primeira_vez.get(t), hoje))
        for nivel in niveis:
            normal, taxas, titulos, contagem = grupo(nivel)
            if normal is None:
                continue
            proprios = contagem.get(t, 0)
            if proprios:
                if len(contagem) - 1 < minimo:
                    continue  # sem ele, o grupo fica pequeno demais
                if proprios / len(taxas) >= 0.02:  # pesa no grupo: refaz sem ele
                    normal = media_aparada([x for x, u in zip(taxas, titulos) if u != t])
            esperado[t] = max(normal * v0 * fator_hoje, 1.0)
            break
    return esperado, dias_usados, dias_longos


# ---------------------------------------------------------------- períodos (7 dias, 30 dias, datas)

def guardar_esperados(cfg, exemplos, meta, fator, primeira_vez, com_episodios, esperado_hoje):
    """
    Guarda o normal de cada título em cada dia (pasta historico/esperado, um arquivo por dia).
    É o que permite calcular o Em alta e o Disparando de um período inteiro: soma os votos
    novos dos dias e compara com a soma dos normais desses mesmos dias.
    Dias que ainda não têm arquivo (os de antes desta função existir) são calculados uma
    única vez, com os dados que existiam naquele dia. Só entram títulos que ganharam votos.
    Devolve {dia: {título: normal por dia}} dos últimos 'dias_na_curva' dias.
    """
    dias = cfg["dias_na_curva"]
    hoje = exemplos[-1][1]
    PASTA_ESP.mkdir(parents=True, exist_ok=True)
    for i, (d0, d1, ex) in enumerate(exemplos):
        if (hoje - d1).days >= dias:
            continue
        arq = PASTA_ESP / f"{d1.isoformat()}.tsv.gz"
        if d1 == hoje:
            esp = esperado_hoje
        elif arq.exists():
            continue
        else:
            esp, _, _ = esperado_por_grupo(exemplos[:i + 1], meta, cfg, fator, primeira_vez,
                                           com_episodios, gravar_raros=False)
            log(f"  normal de {d1} calculado (dia que faltava)")
        gravar_tsv_gz(arq, f"dias={(d1 - d0).days}\ntconst\tesperado",
                      ((t, f"{esp[t]:.3g}") for t, (_v0, g) in sorted(ex.items()) if t in esp and g > 0))
    apagar_antigos(PASTA_ESP, hoje, dias + 5)

    por_dia = {}
    for arq in sorted(PASTA_ESP.glob("*.tsv.gz")):
        d1 = dt.date.fromisoformat(arq.name[:10])
        if (hoje - d1).days >= dias or d1 > hoje:
            continue
        with gzip.open(arq, "rt", encoding="utf-8") as f:
            cab = f.readline().strip()
            gap = int(cab.split("=")[1]) if cab.startswith("dias=") else 1
            f.readline()
            linhas = [l.rstrip("\n").split("\t") for l in f]
        valores = {t: float(e) for t, e in linhas}
        for k in range(gap):  # um dia que o IMDb pulou fica dividido igualmente
            por_dia[d1 - dt.timedelta(days=k)] = valores
    return por_dia


def montar_periodo(titulos, esperados, hoje, dias_curva):
    """
    Dados para a página calcular qualquer período dos últimos 'dias_curva' dias:
    para cada título que passou no filtro, os votos novos de cada dia (a curva) e o
    normal de cada dia. A conta do período é feita na própria página.
    """
    datas = [hoje - dt.timedelta(days=i) for i in range(dias_curva - 1, -1, -1)]
    campos = ("id", "titulo", "tipo", "serie", "por_episodio", "ano", "ano_fim", "votos",
              "classe", "salto", "estreia", "aprovacao", "curva")
    lista = []
    for t in titulos:
        esp = [esperados.get(d, {}).get(t["id"]) for d in datas]
        # num dia sem voto novo o normal não é guardado; usa o do dia mais próximo,
        # que muda pouco de um dia para o outro (só onde o título tem dado no dia)
        conhecidos = [i for i, e in enumerate(esp) if e is not None]
        if conhecidos:
            for i, (e, g) in enumerate(zip(esp, t["curva"])):
                if e is None and g is not None:
                    esp[i] = esp[min(conhecidos, key=lambda j: abs(j - i))]
        esp = [float(f"{e:.3g}") if e is not None else None for e in esp]
        item = {k: t[k] for k in campos}
        item["esperado"] = esp
        lista.append(item)
    return {"dias": [d.isoformat() for d in datas], "titulos": lista}


# ---------------------------------------------------------------- notas (divisão de 1 a 10)

def carregar_notas():
    """
    Lê as coletas da divisão de notas e devolve ({tconst: [votos com nota 1, ..., 10]},
    hora da coleta mais recente). Fontes, da mais antiga à mais nova:
    - pasta notas (JSON, coletas feitas à mão no começo do projeto);
    - ramo "notas" do GitHub (coletor no PC): um arquivo por dia só com o que mudou.
    Fica sempre a divisão mais recente de cada título.
    """
    notas, ultima = {}, None
    for arq in sorted((RAIZ / "notas").glob("*.json")):
        with open(arq, encoding="utf-8") as f:
            notas.update(json.load(f)["histogramas"])
    for arq in sorted((PASTA_NOTAS / "notas").glob("*.tsv.gz")):
        linhas = ler_tsv_gz(arq, pular_cabecalho=False)
        coletado_em = next(linhas)[0].split("=", 1)[1]
        next(linhas)  # lista=
        next(linhas)  # nomes das colunas
        for c in linhas:
            notas[c[0]] = [int(x) for x in c[1:11]]
        ultima = coletado_em
    return notas, ultima


def aprovacao(tconst, m, notas, eps_da_serie, eps_com_votos=None):
    """
    Filme: votos de 6 a 10 e de 1 a 5 (a página calcula a porcentagem).
    Série: média dos episódios de cada temporada e, depois, média das temporadas,
    em % de votos de 6 a 10. Só aparece quando pelo menos 95% dos episódios com votos
    já tiverem a divisão coletada. None se ainda não houver.
    """
    if m["tipo"] not in TIPOS_SERIE:
        h = notas.get(tconst)
        return {"pos": sum(h[5:]), "neg": sum(h[:5])} if h else None
    por_temporada = defaultdict(list)
    for ep, temporada in eps_da_serie.get(tconst, ()):
        h = notas.get(ep)
        if h and sum(h):
            por_temporada[temporada].append(sum(h[5:]) / sum(h))
    if not por_temporada:
        return None
    if eps_com_votos and sum(len(v) for v in por_temporada.values()) < 0.95 * eps_com_votos.get(tconst, 0):
        return None
    medias = [sum(v) / len(v) for v in por_temporada.values()]
    return {"pct_pos": round(sum(medias) / len(medias) * 100, 6)}


def calcular(cfg, fotos, series, meta, ep_por_serie, notas, eps_da_serie, primeira_vez, eps_com_votos=None):
    hoje = fotos[-1][0]
    cfg_c = cfg["classificacao"]
    cfg_s = cfg.get("series", {})
    dias_min = cfg_c["dias_minimos"]
    dias_curva = cfg["dias_na_curva"]
    ano_estreia = (hoje - dt.timedelta(days=cfg["estreia_dias"])).year
    peso_votos = cfg.get("em_alta", {}).get("peso_votos_de_hoje", 0.5)

    vol = volume_diario(fotos)
    vol_ref = statistics.median(vol.values()) if vol else 0
    fator = {d: (v / vol_ref if vol_ref else 1.0) for d, v in vol.items()}

    com_episodios = {t for _gap, resumo in series.values() for t in resumo}
    exemplos = exemplos_por_dia(fotos, series, com_episodios)
    esperado, dias_comparacao, dias_longos = esperado_por_grupo(
        exemplos, meta, cfg, fator, primeira_vez, com_episodios)

    # votos novos por dia de cada título, dia a dia (filmes pelas fotos, séries pelo episódio)
    ritmos = defaultdict(dict)
    for d0, d1, ex in exemplos:
        for t, (_v0, ganho) in ex.items():
            for k in range(1, (d1 - d0).days + 1):
                ritmos[t][d0 + dt.timedelta(days=k)] = ganho
    hoje_ex = exemplos[-1][2]
    resumo_hoje = series.get(hoje, (1, {}))[1]

    titulos, candidatos_diag, novos_do_dia = [], [], {}
    for tconst, (v_ant, novos_hoje) in hoje_ex.items():
        m = meta.get(tconst)
        if m is None:
            continue
        serie = m["tipo"] in TIPOS_SERIE
        por_ep = tconst in com_episodios
        votos = resumo_hoje[tconst][1] if por_ep and tconst in resumo_hoje else fotos[-1][1].get(tconst, v_ant)
        novos_do_dia[tconst] = novos_hoje

        ritmo = ritmos[tconst]
        semana = [ritmo[d] for d in (hoje - dt.timedelta(days=i) for i in range(7)) if d in ritmo]
        novos_semana = sum(semana) / len(semana) * 7  # com menos de 7 dias, é uma estimativa
        candidatos_diag.append((votos, novos_semana))
        minimos = cfg_s if serie else cfg
        if votos < minimos.get("min_votos_total", cfg["min_votos_total"]) or \
                novos_semana < minimos.get("min_votos_novos_semana", cfg["min_votos_novos_semana"]):
            continue

        ritmo_n = {d: r / fator[d] if fator.get(d) else r for d, r in ritmo.items()}

        # ---- Disparando: votos de hoje ÷ normal de títulos parecidos (mesmo tipo,
        # tamanho e idade) nos últimos dias, ajustado ao movimento do IMDb de hoje.
        # Os votos de hoje entram com um desconto pelo acaso: com N pessoas votando, o
        # número varia uns 3 x raiz de N para mais ou para menos. Num filme, cada voto é
        # uma pessoa; numa série, os votos do dia já são os do episódio que mais ganhou,
        # e cada pessoa só vota uma vez em cada episódio.
        # O normal tem piso de 2 votos por dia, pelo mesmo motivo.
        # ---- Em alta: votos de hoje (com o mesmo desconto) e Disparando juntos, numa
        # média geométrica: votos^p x Disparando^(1-p) = votos ÷ normal^(1-p).
        # Assim um título só fica no alto se for grande E estiver acima do normal.
        n = max(novos_hoje, 0)
        conservador = n * max(0.0, 1 - 3 / math.sqrt(n)) if n > 0 else 0.0
        esp = esperado.get(tconst)
        acima = em_alta = None
        if esp is not None:
            acima = conservador / max(esp, 2.0)
            em_alta = conservador / max(esp, 2.0) ** (1 - peso_votos)

        curva = []
        for i in range(dias_curva - 1, -1, -1):
            d = hoje - dt.timedelta(days=i)
            curva.append(round(ritmo[d], 1) if d in ritmo else None)

        # ---- tendência (descontando o volume do IMDb no dia)
        ultimos = [ritmo_n.get(hoje - dt.timedelta(days=i)) for i in range(dias_min - 1, -1, -1)]
        classe = taxa = regular = None
        salto = False
        minimo_dia = (cfg_s if serie else cfg_c).get("classificar_a_partir_de_votos_dia",
                                                     cfg_c["classificar_a_partir_de_votos_dia"])
        if all(x is not None for x in ultimos):
            if sum(ultimos) / len(ultimos) < minimo_dia:
                classe = "pouco_volume"  # com poucos votos por dia, a curva é quase só sorte
            else:
                classe, taxa, regular = classificar(ultimos, cfg_c)
                ordenados = sorted(ultimos)
                normal = ordenados[:-1][len(ordenados[:-1]) // 2]
                salto = (ordenados[-1] >= 5 * minimo_dia / 2 and ordenados[-1] > 4 * max(normal, 1)
                         and ordenados[-2] < 2 * max(normal, 1))

        titulos.append({
            "id": tconst,
            "titulo": m["titulo"],
            "tipo": NOMES_TIPO.get(m["tipo"], m["tipo"]),
            "serie": serie,
            "por_episodio": por_ep,
            "ano": m["ano"],
            "ano_fim": m["ano_fim"],
            "votos": votos,
            "novos_hoje": round(novos_hoje, 1),
            "soma_episodios_hoje": resumo_hoje[tconst][3] if por_ep and tconst in resumo_hoje else None,
            "cresc_hoje_pct": round(novos_hoje / v_ant * 100, 3) if v_ant else 0.0,
            "em_alta": round(em_alta, 2) if em_alta is not None else None,
            "acima": round(acima, 2) if acima is not None else None,
            "esperado_hoje": round(esp, 1) if esp is not None else None,
            "classe": classe,
            "taxa_diaria": round(taxa, 3) if taxa is not None else None,
            "regularidade": round(regular, 2) if regular is not None else None,
            "salto": salto,
            "estreia": bool(m["ano"] and m["ano"] >= ano_estreia),
            "aprovacao": aprovacao(tconst, m, notas, eps_da_serie, eps_com_votos),
            "curva": curva,
        })

    titulos.sort(key=lambda t: (t["em_alta"] is not None, t["em_alta"] or 0, t["novos_hoje"]), reverse=True)
    # filmes e séries têm rankings separados, cada um com a própria numeração
    contador = defaultdict(int)
    for t in titulos:
        contador[t["serie"]] += 1
        t["posicao"] = contador[t["serie"]]

    esperados = guardar_esperados(cfg, exemplos, meta, fator, primeira_vez, com_episodios, esperado)

    dias_series = len(series)
    extra = {
        "_periodo": montar_periodo(titulos, esperados, hoje, dias_curva),
        "ordem_padrao": "em_alta",
        "peso_votos_de_hoje": peso_votos,
        "dias_de_comparacao": dias_comparacao,
        "dias_de_comparacao_grupos_raros": dias_longos,
        "dias_series_por_episodio": dias_series,
        "volume_diario": [
            {"data": d.isoformat(), "votos": round(v), "fator": round(fator[d], 2)}
            for d, v in sorted(vol.items())
        ][-dias_curva:],
        "diagnostico_coleta": diagnostico_coleta(novos_do_dia, meta, ep_por_serie),
    }
    return titulos, diagnostico(candidatos_diag), extra, novos_do_dia


def diagnostico(candidatos):
    """Quantos títulos passariam com outros filtros — ajuda a escolher os números do config."""
    grade = []
    for mt in (200, 500, 1000, 2000, 5000):
        for ms in (25, 50, 100, 200, 500):
            n = sum(1 for v, s in candidatos if v >= mt and s >= ms)
            grade.append({"min_votos_total": mt, "min_votos_novos_semana": ms, "titulos": n})
    faixas = []
    for lo, hi in ((200, 500), (500, 1000), (1000, 5000), (5000, 20000), (20000, 100000), (100000, None)):
        sel = sorted(s for v, s in candidatos if v >= lo and (hi is None or v < hi))
        if sel:
            faixas.append({
                "de": lo, "ate": hi, "titulos": len(sel),
                "mediana_novos_semana": round(sel[len(sel) // 2], 1),
                "p90_novos_semana": round(sel[int(len(sel) * 0.9)], 1),
            })
    return {"grade": grade, "faixas": faixas}


def diagnostico_coleta(novos_do_dia, meta, ep_por_serie):
    """
    Lista de coleta da divisão de notas: os N filmes e as N séries com mais votos no dia
    (séries pelo episódio que mais ganhou). Mostra o corte (votos do N-ésimo) e quantas
    páginas de episódio isso daria: todo episódio que mudou, só os com 5+ ou 20+ votos
    novos, ou coletando cada episódio quando ele junta 20 ou 50 votos novos.
    """
    resultado = []
    filmes = sorted((n for t, n in novos_do_dia.items() if meta[t]["tipo"] not in TIPOS_SERIE), reverse=True)
    series = sorted((t for t in novos_do_dia if meta[t]["tipo"] in TIPOS_SERIE),
                    key=lambda t: novos_do_dia[t], reverse=True)
    for n in (100, 200):
        sel = series[:n]
        eps = [x for s in sel for x in ep_por_serie.get(s, [])]
        resultado.append({
            "quantos": n,
            "corte_filmes": round(filmes[n - 1]) if len(filmes) >= n else None,
            "corte_series": round(novos_do_dia[sel[-1]]) if len(sel) >= n else None,
            "episodios_com_1_ou_mais": sum(1 for x in eps if x >= 1),
            "episodios_com_5_ou_mais": sum(1 for x in eps if x >= 5),
            "episodios_com_20_ou_mais": sum(1 for x in eps if x >= 20),
            "paginas_juntando_20": round(sum(min(1.0, max(x, 0) / 20) for x in eps)),
            "paginas_juntando_50": round(sum(min(1.0, max(x, 0) / 50) for x in eps)),
        })
    return resultado


def atualizar_lista_coleta(hoje, novos_do_dia, meta, eps_por_serie, quantos=200, mostrar=100):
    """
    Lista da contagem especial (divisão de notas de 1 a 10, coletada no seu PC):
    os 'quantos' filmes e as 'quantos' séries com mais votos no dia (séries pelo
    episódio que mais ganhou) são coletados todo dia; os 'mostrar' primeiros aparecem.
    Quem já entrou alguma vez e saiu passa para a coleta mensal.
    Guarda em historico/lista_coleta.tsv.gz e gera site/coleta.json, com os episódios
    de cada série (o coletor pega a divisão de notas de todos eles).
    """
    arq = PASTA_HIST / "lista_coleta.tsv.gz"
    lista = {}
    if arq.exists():
        for t, tipo, entrou, ultima in ler_tsv_gz(arq):
            lista[t] = [tipo, entrou, ultima]
    diaria = {}
    for tipo, eh_serie in (("filme", False), ("serie", True)):
        ordem = sorted((t for t in novos_do_dia if (meta[t]["tipo"] in TIPOS_SERIE) == eh_serie),
                       key=lambda t: novos_do_dia[t], reverse=True)[:quantos]
        diaria[tipo] = ordem
        for t in ordem:
            if t in lista:
                lista[t][2] = hoje.isoformat()
            else:
                lista[t] = [tipo, hoje.isoformat(), hoje.isoformat()]
    gravar_tsv_gz(arq, "tconst\ttipo\tentrou\tultima_vez_no_top",
                  ((t, *v) for t, v in sorted(lista.items())))
    no_top = set(diaria["filme"]) | set(diaria["serie"])
    coleta = {
        "data": hoje.isoformat(),
        "diaria": diaria,
        "mostrar": {k: v[:mostrar] for k, v in diaria.items()},
        "mensal": sorted(t for t in lista if t not in no_top),
    }
    series_listadas = set(diaria["serie"]) | {t for t in coleta["mensal"] if lista[t][0] == "serie"}
    coleta["episodios"] = {s: eps_por_serie[s] for s in sorted(series_listadas) if eps_por_serie.get(s)}
    PASTA_SITE.mkdir(parents=True, exist_ok=True)
    with open(PASTA_SITE / "coleta.json", "w", encoding="utf-8") as f:
        json.dump(coleta, f, ensure_ascii=False, separators=(",", ":"))
    return coleta


def primeiros_de_cada_ordem(titulos, quantos):
    """
    A página deixa ordenar por várias colunas. Para cada uma, e separadamente para
    filmes e séries, manda os 'quantos' primeiros; assim um título forte em votos da
    semana aparece mesmo que não esteja entre os primeiros da ordem padrão.
    """
    escolhidos = {}
    for serie in (False, True):
        do_tipo = [t for t in titulos if t["serie"] == serie]
        for chave in ("em_alta", "acima", "cresc_hoje_pct", "novos_hoje"):
            ordem = sorted(do_tipo, key=lambda t: (t[chave] is not None, t[chave] or 0), reverse=True)
            for t in ordem[:quantos]:
                escolhidos[t["id"]] = t
    return sorted(escolhidos.values(), key=lambda t: (t["serie"], t["posicao"]))


# ---------------------------------------------------------------- principal

def main():
    cfg = carregar_config()
    tipos = set(cfg["tipos"])
    piso = cfg["guardar_a_partir_de_votos"]
    tem_series = bool(tipos & TIPOS_SERIE)

    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        log("Baixando notas e votos...")
        modificado = baixar("title.ratings.tsv.gz", tmp / "ratings.tsv.gz")
        hoje = (modificado.astimezone(dt.timezone.utc).date() if modificado
                else dt.datetime.now(dt.timezone.utc).date())
        log(f"  arquivo do IMDb de {hoje}")

        votos = {}
        for tconst, _nota, n in ler_tsv_gz(tmp / "ratings.tsv.gz"):
            votos[tconst] = int(n)
        log(f"  {len(votos):,} títulos com nota")

        log("Baixando nomes e tipos dos títulos...")
        baixar("title.basics.tsv.gz", tmp / "basics.tsv.gz")
        meta = {}
        for campos in ler_tsv_gz(tmp / "basics.tsv.gz"):
            tconst, tipo = campos[0], campos[1]
            if tipo in tipos and (tconst in votos or tipo in TIPOS_SERIE):
                ano, fim = campos[5], campos[6]
                meta[tconst] = {
                    "tipo": tipo, "titulo": campos[2],
                    "ano": int(ano) if ano.isdigit() else None,
                    "ano_fim": int(fim) if fim.isdigit() else None,
                }

        episodios = []
        if tem_series:
            log("Baixando a lista de episódios...")
            baixar("title.episode.tsv.gz", tmp / "episode.tsv.gz")
            for ep, serie, temporada, numero in ler_tsv_gz(tmp / "episode.tsv.gz"):
                if ep in votos and serie in meta and meta[serie]["tipo"] in TIPOS_SERIE:
                    episodios.append((ep, serie, "" if temporada == "\\N" else temporada,
                                      "" if numero == "\\N" else numero, votos[ep]))

    soma_ep = defaultdict(int)
    for _ep, serie, _t, _n, v in episodios:
        soma_ep[serie] += v

    foto = {}
    for t, m in meta.items():
        proprio = votos.get(t, 0)
        tamanho = soma_ep[t] if m["tipo"] in TIPOS_SERIE and soma_ep.get(t) else proprio
        if tamanho >= piso:
            foto[t] = (proprio, soma_ep.get(t, 0))
    meta = {t: meta[t] for t in foto}
    log(f"  {len(foto):,} filmes/séries entram no histórico ({piso}+ votos)")
    # tipo e ano de cada título do histórico, para estudar como o ritmo muda com tamanho e idade
    gravar_tsv_gz(PASTA_HIST / "anos.tsv.gz", "tconst\ttipo\tano",
                  ((t, m["tipo"], m["ano"] or "") for t, m in sorted(meta.items())))

    salvar_dia(hoje, foto)
    apagar_antigos(PASTA_DIAS, hoje, cfg["dias_guardados"])
    primeira_vez = atualizar_primeira_vez(hoje, foto)
    log(f"  {sum(1 for d in primeira_vez.values() if d):,} títulos com dia de entrada conhecido")

    episodios = [e for e in episodios if e[1] in foto]
    log(f"Guardando {len(episodios):,} episódios...")
    ep_por_serie = salvar_episodios(hoje, episodios, cfg)

    fotos = carregar_dias(hoje, max(cfg["dias_na_curva"], cfg["classificacao"]["dias_minimos"]) + 1)
    log(f"Fotos guardadas: {len(list(PASTA_DIAS.glob('*.tsv.gz')))} (de {fotos[0][0]} a {hoje})")

    series = carregar_series(hoje, max(cfg["dias_na_curva"], cfg["classificacao"]["dias_minimos"]) + 1)
    log(f"Resumos de séries por episódio: {len(series)} dia(s)")

    if len(fotos) >= 2:
        notas, notas_em = carregar_notas()
        eps_da_serie = defaultdict(list)
        eps_por_serie = defaultdict(list)
        eps_com_votos = defaultdict(int)
        for ep, serie, temporada, _num, v in episodios:
            eps_por_serie[serie].append(ep)
            if v > 0:
                eps_com_votos[serie] += 1
            if ep in notas:
                eps_da_serie[serie].append((ep, temporada))
        log(f"Divisões de notas coletadas: {len(notas):,} (última coleta: {notas_em})")
        titulos, diag, extra, novos_do_dia = calcular(cfg, fotos, series, meta, ep_por_serie, notas,
                                                      eps_da_serie, primeira_vez, eps_com_votos)
        extra["notas_coletadas_em"] = notas_em
        periodo = extra.pop("_periodo")
        coleta = atualizar_lista_coleta(hoje, novos_do_dia, meta, eps_por_serie)
        log(f"Lista de coleta: {len(coleta['diaria']['filme'])} filmes e {len(coleta['diaria']['serie'])} "
            f"séries por dia, {len(coleta['mensal'])} na coleta mensal")
    else:
        titulos, diag, extra = [], None, {"ordem_padrao": "em_alta", "volume_diario": [], "diagnostico_coleta": []}
        periodo = {"dias": [], "titulos": []}
    log(f"Títulos que passaram no filtro: {len(titulos):,}")
    for linha in extra["diagnostico_coleta"]:
        log(f"  top {linha['quantos']}: corte {linha['corte_filmes']} votos/dia (filmes), "
            f"{linha['corte_series']} no episódio que mais ganhou (séries); episódios com votos novos: "
            f"{linha['episodios_com_1_ou_mais']} (5+: {linha['episodios_com_5_ou_mais']}, "
            f"20+: {linha['episodios_com_20_ou_mais']}); juntando 20: ~{linha['paginas_juntando_20']} páginas")

    dados = {
        "gerado_em": dt.datetime.now(dt.timezone.utc).isoformat(timespec="minutes"),
        "data_imdb": hoje.isoformat(),
        "primeira_foto": fotos[0][0].isoformat(),
        "fotos": len(fotos),
        "filtros": {
            "min_votos_total": cfg["min_votos_total"],
            "min_votos_novos_semana": cfg["min_votos_novos_semana"],
            "series": cfg.get("series", {}),
            "dias_minimos_classificacao": cfg["classificacao"]["dias_minimos"],
            "classificar_a_partir_de_votos_dia": cfg["classificacao"]["classificar_a_partir_de_votos_dia"],
        },
        **extra,
        "total_no_filtro": len(titulos),
        "total_por_tipo": {"filme": sum(1 for t in titulos if not t["serie"]),
                           "serie": sum(1 for t in titulos if t["serie"])},
        "titulos": primeiros_de_cada_ordem(titulos, cfg["max_titulos_na_pagina"]),
        "diagnostico": diag,
    }
    PASTA_SITE.mkdir(parents=True, exist_ok=True)
    with open(PASTA_SITE / "dados.json", "w", encoding="utf-8") as f:
        json.dump(dados, f, ensure_ascii=False, separators=(",", ":"))
    with open(PASTA_SITE / "periodo.json", "w", encoding="utf-8") as f:
        json.dump(periodo, f, ensure_ascii=False, separators=(",", ":"))
    log(f"Pronto: site/dados.json e site/periodo.json ({len(periodo['titulos']):,} títulos) atualizados.")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        log(f"ERRO: {e}")
        raise
