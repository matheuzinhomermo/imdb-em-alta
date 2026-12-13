#!/usr/bin/env python3
"""
IMDb em alta — atualização diária.

1. Baixa os arquivos gratuitos do IMDb (datasets.imdbws.com, uso pessoal e não comercial).
2. Guarda uma "foto" com o número de votos de cada filme/série (pasta historico/dias).
3. Compara com os dias anteriores, calcula o crescimento e classifica a curva.
4. Gera site/dados.json, que a página site/index.html mostra.

Só usa a biblioteca padrão do Python; não precisa instalar nada.
"""
import datetime as dt
import email.utils
import gzip
import json
import math
import os
import shutil
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
PASTA_HIST = Path(os.environ.get("PASTA_HISTORICO", RAIZ / "historico"))
PASTA_DIAS = PASTA_HIST / "dias"
PASTA_SITE = Path(os.environ.get("PASTA_SITE", RAIZ / "site"))
URL_BASE = os.environ.get("IMDB_URL_BASE", "https://datasets.imdbws.com").rstrip("/")

NOMES_TIPO = {
    "movie": "Filme", "tvSeries": "Série", "tvMiniSeries": "Minissérie",
    "tvMovie": "Filme de TV", "tvSpecial": "Especial de TV", "short": "Curta",
    "tvShort": "Curta de TV", "video": "Vídeo", "videoGame": "Jogo",
}


def log(msg):
    print(msg, flush=True)


def carregar_config():
    with open(RAIZ / "config.json", encoding="utf-8") as f:
        return json.load(f)


# ---------------------------------------------------------------- download

def baixar(nome, destino, tentativas=4):
    """Baixa um arquivo do IMDb e devolve a data de atualização informada pelo servidor."""
    url = f"{URL_BASE}/{nome}"
    for i in range(1, tentativas + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "imdb-em-alta (uso pessoal)"})
            with urllib.request.urlopen(req, timeout=600) as r, open(destino, "wb") as f:
                shutil.copyfileobj(r, f, 1 << 20)
                modificado = r.headers.get("Last-Modified")
            tamanho = destino.stat().st_size / 1e6
            log(f"  baixado {nome} ({tamanho:.1f} MB)")
            return email.utils.parsedate_to_datetime(modificado) if modificado else None
        except Exception as e:  # rede instável: tenta de novo
            log(f"  falha ao baixar {nome} (tentativa {i}): {e}")
            if i == tentativas:
                raise
            time.sleep(30 * i)


def ler_tsv_gz(caminho):
    with gzip.open(caminho, "rt", encoding="utf-8", newline="\n") as f:
        next(f)  # cabeçalho
        for linha in f:
            yield linha.rstrip("\n").split("\t")


# ---------------------------------------------------------------- histórico

def salvar_dia(data, votos):
    PASTA_DIAS.mkdir(parents=True, exist_ok=True)
    caminho = PASTA_DIAS / f"{data.isoformat()}.tsv.gz"
    # mtime=0 deixa o arquivo idêntico byte a byte quando o conteúdo não muda
    with open(caminho, "wb") as bruto, gzip.GzipFile(fileobj=bruto, mode="wb", mtime=0) as gz:
        gz.write(b"tconst\tvotos\n")
        for tconst in sorted(votos):
            gz.write(f"{tconst}\t{votos[tconst]}\n".encode())
    return caminho


def apagar_antigos(hoje, dias_guardados):
    limite = hoje - dt.timedelta(days=dias_guardados)
    for arq in PASTA_DIAS.glob("*.tsv.gz"):
        if dt.date.fromisoformat(arq.name[:10]) < limite:
            arq.unlink()


def carregar_dias(ate, quantos):
    """Lê as fotos mais recentes (até a data 'ate'). Devolve [(data, {tconst: votos})]."""
    datas = sorted(dt.date.fromisoformat(a.name[:10]) for a in PASTA_DIAS.glob("*.tsv.gz"))
    datas = [d for d in datas if d <= ate][-quantos:]
    resultado = []
    for d in datas:
        votos = {}
        for campos in ler_tsv_gz(PASTA_DIAS / f"{d.isoformat()}.tsv.gz"):
            votos[campos[0]] = int(campos[1])
        resultado.append((d, votos))
    return resultado


# ---------------------------------------------------------------- cálculos

def ritmo_diario(pontos, hoje):
    """
    pontos: [(data, votos)] em ordem. Devolve {data: votos novos por dia}
    para cada dia do calendário coberto. Se faltar um dia (o IMDb às vezes
    pula atualizações), o ganho é dividido igualmente entre os dias.
    """
    ritmo = {}
    for (d0, v0), (d1, v1) in zip(pontos, pontos[1:]):
        dias = (d1 - d0).days
        por_dia = (v1 - v0) / dias
        for k in range(1, dias + 1):
            ritmo[d0 + dt.timedelta(days=k)] = por_dia
    return ritmo


def classificar(ultimos, cfg_c):
    """ultimos: votos novos por dia, do mais antigo ao mais recente (7 valores)."""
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
    return classe, razao, math.exp(inclinacao) - 1, regularidade


def calcular(cfg, fotos, meta, notas):
    hoje, votos_hoje = fotos[-1]
    cfg_c = cfg["classificacao"]
    dias_min = cfg_c["dias_minimos"]
    dias_curva = cfg["dias_na_curva"]
    inicio_hist = fotos[0][0]
    ano_estreia = (hoje - dt.timedelta(days=cfg["estreia_dias"])).year

    titulos = []
    candidatos_diag = []
    for tconst, v_hoje in votos_hoje.items():
        if tconst not in meta:
            continue
        pontos = [(d, fv[tconst]) for d, fv in fotos if tconst in fv]
        if len(pontos) < 2:
            continue

        # janela de até 7 dias para trás
        alvo = hoje - dt.timedelta(days=7)
        base_d, base_v = next((d, v) for d, v in pontos if d >= alvo)
        if base_d == hoje:  # sem foto anterior dentro da janela, usa a mais recente antes dela
            base_d, base_v = pontos[-2]
        dias_janela = (hoje - base_d).days
        novos_janela = v_hoje - base_v
        media_dia = novos_janela / dias_janela
        novos_semana = media_dia * 7  # se houver menos de 7 dias, é uma estimativa
        cresc = novos_semana / base_v * 100 if base_v else 0.0

        candidatos_diag.append((v_hoje, novos_semana))
        if v_hoje < cfg["min_votos_total"] or novos_semana < cfg["min_votos_novos_semana"]:
            continue

        d_ant, v_ant = pontos[-2]
        novos_hoje = (v_hoje - v_ant) / (hoje - d_ant).days
        cresc_hoje = novos_hoje / v_ant * 100 if v_ant else 0.0

        ritmo = ritmo_diario(pontos, hoje)
        curva = []
        for k in range(dias_curva - 1, -1, -1):
            d = hoje - dt.timedelta(days=k)
            curva.append(round(ritmo[d], 1) if d in ritmo else None)

        ultimos = [ritmo.get(hoje - dt.timedelta(days=k)) for k in range(dias_min - 1, -1, -1)]
        classe = razao = taxa = regular = None
        salto = False
        if all(x is not None for x in ultimos):
            classe, razao, taxa, regular = classificar(ultimos, cfg_c)
            # salto de um dia: um único dia com muito mais votos que o normal da semana
            maior = max(ultimos)
            resto = sorted(ultimos)[:-1]
            normal = resto[len(resto) // 2]
            salto = maior >= 50 and maior > 4 * max(normal, 1) and sorted(ultimos)[-2] < 2 * max(normal, 1)

        m = meta[tconst]
        titulos.append({
            "id": tconst,
            "titulo": m["titulo"],
            "original": m["original"] if m["original"] != m["titulo"] else None,
            "tipo": NOMES_TIPO.get(m["tipo"], m["tipo"]),
            "ano": m["ano"],
            "ano_fim": m["ano_fim"],
            "generos": m["generos"],
            "nota": notas.get(tconst),
            "votos": v_hoje,
            "novos_hoje": round(novos_hoje, 1),
            "cresc_hoje_pct": round(cresc_hoje, 3),
            "media_7d": round(media_dia, 1),
            "novos_semana": round(novos_semana),
            "cresc_pct": round(cresc, 3),
            "dias_janela": dias_janela,
            "classe": classe,
            "taxa_diaria": round(taxa, 3) if taxa is not None else None,
            "regularidade": round(regular, 2) if regular is not None else None,
            "salto": salto,
            "estreia": bool(m["ano"] and m["ano"] >= ano_estreia),
            "curva": curva,
        })

    titulos.sort(key=lambda t: t["cresc_pct"], reverse=True)
    for i, t in enumerate(titulos, 1):
        t["posicao"] = i
    return titulos, diagnostico(candidatos_diag)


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


# ---------------------------------------------------------------- principal

def main():
    cfg = carregar_config()
    tipos = set(cfg["tipos"])
    piso = cfg["guardar_a_partir_de_votos"]

    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        log("Baixando notas e votos...")
        modificado = baixar("title.ratings.tsv.gz", tmp / "ratings.tsv.gz")
        hoje = (modificado.astimezone(dt.timezone.utc).date() if modificado
                else dt.datetime.now(dt.timezone.utc).date())
        log(f"  arquivo do IMDb de {hoje}")

        votos, notas = {}, {}
        for tconst, nota, n in ler_tsv_gz(tmp / "ratings.tsv.gz"):
            n = int(n)
            if n >= piso:
                votos[tconst] = n
                notas[tconst] = float(nota)
        log(f"  {len(votos):,} títulos com {piso}+ votos")

        log("Baixando nomes e tipos dos títulos...")
        baixar("title.basics.tsv.gz", tmp / "basics.tsv.gz")
        meta = {}
        for campos in ler_tsv_gz(tmp / "basics.tsv.gz"):
            tconst = campos[0]
            if tconst in votos and campos[1] in tipos:
                ano = campos[5]
                fim = campos[6]
                meta[tconst] = {
                    "tipo": campos[1], "titulo": campos[2], "original": campos[3],
                    "ano": int(ano) if ano.isdigit() else None,
                    "ano_fim": int(fim) if fim.isdigit() else None,
                    "generos": [] if campos[8] == "\\N" else campos[8].split(","),
                }
        log(f"  {len(meta):,} filmes/séries entram no histórico")

    foto = {t: votos[t] for t in meta}
    salvar_dia(hoje, foto)
    apagar_antigos(hoje, cfg["dias_guardados"])

    fotos = carregar_dias(hoje, max(cfg["dias_na_curva"], cfg["classificacao"]["dias_minimos"]) + 1)
    dias_hist = len(list(PASTA_DIAS.glob("*.tsv.gz")))
    log(f"Fotos guardadas: {dias_hist} (de {fotos[0][0]} a {hoje})")

    if len(fotos) >= 2:
        titulos, diag = calcular(cfg, fotos, meta, notas)
    else:
        titulos, diag = [], None
    log(f"Títulos que passaram no filtro: {len(titulos):,}")

    dados = {
        "gerado_em": dt.datetime.now(dt.timezone.utc).isoformat(timespec="minutes"),
        "data_imdb": hoje.isoformat(),
        "primeira_foto": fotos[0][0].isoformat(),
        "fotos": len(fotos),
        "filtros": {
            "min_votos_total": cfg["min_votos_total"],
            "min_votos_novos_semana": cfg["min_votos_novos_semana"],
            "dias_minimos_classificacao": cfg["classificacao"]["dias_minimos"],
        },
        "total_no_filtro": len(titulos),
        "titulos": titulos[: cfg["max_titulos_na_pagina"]],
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
