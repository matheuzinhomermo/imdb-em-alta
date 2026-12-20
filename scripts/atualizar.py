#!/usr/bin/env python3
"""
IMDb em alta — atualização diária.

1. Baixa os arquivos gratuitos do IMDb (datasets.imdbws.com, uso pessoal e não comercial).
2. Guarda uma "foto" com o número de votos de cada filme/série (pasta historico/dias).
   Filmes são medidos pelos próprios votos; séries, pela soma dos votos dos episódios.
3. Guarda também os votos de cada episódio (pasta historico/episodios), para saber
   quais episódios ganharam votos e precisam ter a divisão de notas coletada.
4. Compara com os dias anteriores e calcula:
   - "em alta": votos novos de hoje contra o normal de títulos parecidos (mesmo tipo,
     tamanho e idade) nos últimos 30 dias, e por até um ano nos grupos raros;
   - tendência da curva (exponencial, acelerando, linear, esfriando), descontando o
     volume geral do IMDb em cada dia (fim de semana, feriado).
5. Gera site/dados.json, que a página site/index.html mostra.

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
PASTA_SITE = Path(os.environ.get("PASTA_SITE", RAIZ / "site"))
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
    apagar_antigos(PASTA_EP / "dias", hoje, cfg["coleta_de_notas"]["dias_de_episodios_guardados"])
    return por_serie


# ---------------------------------------------------------------- cálculos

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


def esperado_por_grupo(fotos, meta, cfg, fator, primeira_vez):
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
    hoje, f_hoje = fotos[-1]
    limite = hoje - dt.timedelta(days=cfg_a.get("dias_de_comparacao", 30))

    def chaves_do_exemplo(t, m, dia, v0):
        tipo = "serie" if m["tipo"] in TIPOS_SERIE else "filme"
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
    for (d0, f0), (d1, f1) in zip(fotos, fotos[1:]):
        if d1 <= limite:
            continue
        dias = (d1 - d0).days
        fs = [fator.get(d0 + dt.timedelta(days=k)) or 1.0 for k in range(1, dias + 1)]
        f_medio = sum(fs) / len(fs)
        dias_usados += 1
        ultimo = d1 == hoje
        for t, v in f1.items():
            v0 = f0.get(t)
            m = meta.get(t)
            if m is None or not v0 or v0 <= 0:
                continue
            taxa = (v - v0) / dias / v0 / f_medio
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
    for t in f_hoje:
        m = meta.get(t)
        v0 = fotos[-2][1].get(t) if len(fotos) >= 2 else None
        if m is None or not v0 or v0 <= 0:
            continue
        tipo = "serie" if m["tipo"] in TIPOS_SERIE else "filme"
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


# ---------------------------------------------------------------- notas (divisão de 1 a 10)

def carregar_notas():
    """
    Lê as coletas da divisão de notas (pasta notas, um arquivo JSON por coleta) e
    devolve {tconst: [votos com nota 1, ..., votos com nota 10]}, sempre da coleta mais recente.
    """
    notas = {}
    for arq in sorted((RAIZ / "notas").glob("*.json")):
        with open(arq, encoding="utf-8") as f:
            notas.update(json.load(f)["histogramas"])
    return notas


def aprovacao(tconst, m, notas, eps_da_serie):
    """
    Filme: votos de 6 a 10 e de 1 a 5 (a página calcula a porcentagem).
    Série: média dos episódios de cada temporada e, depois, média das temporadas,
    em % de votos de 6 a 10. None se ainda não houver divisão coletada.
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
    medias = [sum(v) / len(v) for v in por_temporada.values()]
    return {"pct_pos": round(sum(medias) / len(medias) * 100, 6)}


def calcular(cfg, fotos, meta, ep_por_serie, notas, eps_da_serie, primeira_vez):
    hoje, votos_hoje = fotos[-1]
    cfg_c = cfg["classificacao"]
    dias_min = cfg_c["dias_minimos"]
    dias_curva = cfg["dias_na_curva"]
    ano_estreia = (hoje - dt.timedelta(days=cfg["estreia_dias"])).year

    vol = volume_diario(fotos)
    vol_ref = statistics.median(vol.values()) if vol else 0
    fator = {d: (v / vol_ref if vol_ref else 1.0) for d, v in vol.items()}
    esperado, dias_comparacao, dias_longos = esperado_por_grupo(fotos, meta, cfg, fator, primeira_vez)

    titulos, candidatos_diag, novos_do_dia = [], [], {}
    for tconst, v_hoje in votos_hoje.items():
        if tconst not in meta:
            continue
        pontos = [(d, fv[tconst]) for d, fv in fotos if tconst in fv]
        if len(pontos) < 2:
            continue

        d_ant, v_ant = pontos[-2]
        novos_hoje = (v_hoje - v_ant) / (hoje - d_ant).days
        novos_do_dia[tconst] = novos_hoje

        # janela de até 7 dias para trás
        alvo = hoje - dt.timedelta(days=7)
        base_d, base_v = next((d, v) for d, v in pontos if d >= alvo)
        if base_d == hoje:
            base_d, base_v = pontos[-2]
        dias_janela = (hoje - base_d).days
        media_dia = (v_hoje - base_v) / dias_janela
        novos_semana = media_dia * 7  # com menos de 7 dias, é uma estimativa
        cresc = novos_semana / base_v * 100 if base_v else 0.0

        candidatos_diag.append((v_hoje, novos_semana))
        if v_hoje < cfg["min_votos_total"] or novos_semana < cfg["min_votos_novos_semana"]:
            continue

        ritmo = espalhar(pontos)
        ritmo_n = {d: r / fator[d] if fator.get(d) else r for d, r in ritmo.items()}

        # ---- Em alta: votos de hoje ÷ normal de títulos parecidos (mesmo tipo,
        # tamanho e idade) nos últimos dias, ajustado ao movimento do IMDb de hoje.
        # Os votos de hoje entram com um desconto pelo acaso, que depende de quantas
        # pessoas votaram: com P pessoas, o número varia uns 3 x raiz de P para mais ou
        # para menos. Num filme, cada voto é uma pessoa. Numa série, uma pessoa pode dar
        # nota em dezenas de episódios de uma vez, mas só uma vez em cada episódio; então
        # o mínimo de pessoas é o número de votos novos do episódio que mais ganhou.
        # Ex.: +147 votos com +1 em 147 episódios = talvez 1 pessoa, quase sem peso;
        # +3.000 votos com +300 no episódio mais votado = pelo menos 300 pessoas.
        # O normal tem piso de 2 votos por dia, pelo mesmo motivo.
        n = max(novos_hoje, 0)
        max_ep = None
        if meta[tconst]["tipo"] in TIPOS_SERIE and ep_por_serie.get(tconst):
            max_ep = max(0, max(ep_por_serie[tconst])) / (hoje - d_ant).days
        pessoas = n if max_ep is None else min(n, max_ep)
        conservador = n * max(0.0, 1 - 3 / math.sqrt(pessoas)) if pessoas > 0 else 0.0
        esp = esperado.get(tconst)
        acima = conservador / max(esp, 2.0) if esp is not None else None
        curva = []
        for i in range(dias_curva - 1, -1, -1):
            d = hoje - dt.timedelta(days=i)
            curva.append(round(ritmo[d], 1) if d in ritmo else None)

        # ---- tendência (descontando o volume do IMDb no dia)
        ultimos = [ritmo_n.get(hoje - dt.timedelta(days=i)) for i in range(dias_min - 1, -1, -1)]
        classe = taxa = regular = None
        salto = False
        if all(x is not None for x in ultimos):
            if sum(ultimos) / len(ultimos) < cfg_c["classificar_a_partir_de_votos_dia"]:
                classe = "pouco_volume"  # com poucos votos por dia, a curva é quase só sorte
            else:
                classe, taxa, regular = classificar(ultimos, cfg_c)
                ordenados = sorted(ultimos)
                normal = ordenados[:-1][len(ordenados[:-1]) // 2]
                salto = (ordenados[-1] >= 50 and ordenados[-1] > 4 * max(normal, 1)
                         and ordenados[-2] < 2 * max(normal, 1))

        m = meta[tconst]
        titulos.append({
            "id": tconst,
            "titulo": m["titulo"],
            "tipo": NOMES_TIPO.get(m["tipo"], m["tipo"]),
            "serie": m["tipo"] in TIPOS_SERIE,
            "ano": m["ano"],
            "ano_fim": m["ano_fim"],
            "votos": v_hoje,
            "novos_hoje": round(novos_hoje, 1),
            "cresc_hoje_pct": round(novos_hoje / v_ant * 100, 3) if v_ant else 0.0,
            "media_7d": round(media_dia, 1),
            "novos_semana": round(novos_semana),
            "cresc_pct": round(cresc, 3),
            "dias_janela": dias_janela,
            "acima": round(acima, 2) if acima is not None else None,
            "esperado_hoje": round(esp, 1) if esp is not None else None,
            "max_episodio": round(max_ep) if max_ep is not None else None,
            "classe": classe,
            "taxa_diaria": round(taxa, 3) if taxa is not None else None,
            "regularidade": round(regular, 2) if regular is not None else None,
            "salto": salto,
            "estreia": bool(m["ano"] and m["ano"] >= ano_estreia),
            "aprovacao": aprovacao(tconst, m, notas, eps_da_serie),
            "curva": curva,
        })

    titulos.sort(key=lambda t: (t["acima"] is not None, t["acima"] or 0, t["cresc_pct"]), reverse=True)
    # filmes e séries têm rankings separados, cada um com a própria numeração
    contador = defaultdict(int)
    for t in titulos:
        contador[t["serie"]] += 1
        t["posicao"] = contador[t["serie"]]

    extra = {
        "ordem_padrao": "acima",
        "dias_de_comparacao": dias_comparacao,
        "dias_de_comparacao_grupos_raros": dias_longos,
        "volume_diario": [
            {"data": d.isoformat(), "votos": round(v), "fator": round(fator[d], 2)}
            for d, v in sorted(vol.items())
        ][-dias_curva:],
        "diagnostico_coleta": diagnostico_coleta(cfg, novos_do_dia, meta, ep_por_serie),
    }
    return titulos, diagnostico(candidatos_diag), extra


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


def diagnostico_coleta(cfg, novos_do_dia, meta, ep_por_serie):
    """
    Para cada limite de votos por dia: quantos itens entrariam na lista de coleta da
    divisão de notas e quantas páginas isso daria (filmes + episódios que ganharam votos).
    """
    resultado = []
    for limite in cfg["coleta_de_notas"]["limites_votos_dia"]:
        itens = [t for t, n in novos_do_dia.items() if n >= limite and t in meta]
        series = [t for t in itens if meta[t]["tipo"] in TIPOS_SERIE]
        eps = [x for s in series for x in ep_por_serie.get(s, [])]
        resultado.append({
            "limite": limite,
            "itens": len(itens),
            "filmes": len(itens) - len(series),
            "series": len(series),
            "episodios_com_1_ou_mais": sum(1 for x in eps if x >= 1),
            "episodios_com_5_ou_mais": sum(1 for x in eps if x >= 5),
            "episodios_com_20_ou_mais": sum(1 for x in eps if x >= 20),
        })
    return resultado


def primeiros_de_cada_ordem(titulos, quantos):
    """
    A página deixa ordenar por várias colunas. Para cada uma, e separadamente para
    filmes e séries, manda os 'quantos' primeiros; assim um título forte em votos da
    semana aparece mesmo que não esteja entre os primeiros da ordem padrão.
    """
    escolhidos = {}
    for serie in (False, True):
        do_tipo = [t for t in titulos if t["serie"] == serie]
        for chave in ("acima", "cresc_pct", "cresc_hoje_pct", "novos_semana", "novos_hoje", "votos"):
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

    salvar_dia(hoje, foto)
    apagar_antigos(PASTA_DIAS, hoje, cfg["dias_guardados"])
    primeira_vez = atualizar_primeira_vez(hoje, foto)
    log(f"  {sum(1 for d in primeira_vez.values() if d):,} títulos com dia de entrada conhecido")

    episodios = [e for e in episodios if e[1] in foto]
    log(f"Guardando {len(episodios):,} episódios...")
    ep_por_serie = salvar_episodios(hoje, episodios, cfg)

    fotos = carregar_dias(hoje, max(cfg["dias_na_curva"], cfg["classificacao"]["dias_minimos"]) + 1)
    log(f"Fotos guardadas: {len(list(PASTA_DIAS.glob('*.tsv.gz')))} (de {fotos[0][0]} a {hoje})")

    if len(fotos) >= 2:
        notas = carregar_notas()
        eps_da_serie = defaultdict(list)
        for ep, serie, temporada, _num, _v in episodios:
            if ep in notas:
                eps_da_serie[serie].append((ep, temporada))
        log(f"Divisões de notas coletadas: {len(notas):,}")
        titulos, diag, extra = calcular(cfg, fotos, meta, ep_por_serie, notas, eps_da_serie, primeira_vez)
    else:
        titulos, diag, extra = [], None, {"ordem_padrao": "acima", "volume_diario": [], "diagnostico_coleta": []}
    log(f"Títulos que passaram no filtro: {len(titulos):,}")
    for linha in extra["diagnostico_coleta"]:
        log(f"  coleta com {linha['limite']}+ votos/dia: {linha['itens']} itens "
            f"({linha['filmes']} filmes, {linha['series']} séries, "
            f"{linha['episodios_com_1_ou_mais']} episódios com votos novos)")

    dados = {
        "gerado_em": dt.datetime.now(dt.timezone.utc).isoformat(timespec="minutes"),
        "data_imdb": hoje.isoformat(),
        "primeira_foto": fotos[0][0].isoformat(),
        "fotos": len(fotos),
        "filtros": {
            "min_votos_total": cfg["min_votos_total"],
            "min_votos_novos_semana": cfg["min_votos_novos_semana"],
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
    log("Pronto: site/dados.json atualizado.")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        log(f"ERRO: {e}")
        raise
