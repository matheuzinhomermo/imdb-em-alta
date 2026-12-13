#!/usr/bin/env python3
"""
IMDb em alta — atualização diária.

1. Baixa os arquivos gratuitos do IMDb (datasets.imdbws.com, uso pessoal e não comercial).
2. Guarda uma "foto" com o número de votos de cada filme/série (pasta historico/dias).
   Nas séries, soma também os votos dos episódios, que reagem antes a uma temporada nova.
3. Compara com os dias anteriores e calcula:
   - crescimento na semana em relação ao total de votos;
   - aceleração: ritmo desta semana contra o ritmo normal do próprio título;
   - tendência da curva (exponencial, acelerando, linear, esfriando).
   Tendência e aceleração descontam o volume geral do IMDb em cada dia
   (fim de semana, feriado), para não confundir isso com o título estourando.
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
import statistics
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
TIPOS_SERIE = {"tvSeries", "tvMiniSeries"}
UM_DIA = dt.timedelta(days=1)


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

def salvar_dia(data, foto):
    """foto: {tconst: (votos do título, votos somados dos episódios)}"""
    PASTA_DIAS.mkdir(parents=True, exist_ok=True)
    caminho = PASTA_DIAS / f"{data.isoformat()}.tsv.gz"
    # mtime=0 deixa o arquivo idêntico byte a byte quando o conteúdo não muda
    with open(caminho, "wb") as bruto, gzip.GzipFile(fileobj=bruto, mode="wb", mtime=0) as gz:
        gz.write(b"tconst\tvotos\tvotos_episodios\n")
        for tconst in sorted(foto):
            proprio, ep = foto[tconst]
            gz.write(f"{tconst}\t{proprio}\t{ep or ''}\n".encode())
    return caminho


def apagar_antigos(hoje, dias_guardados):
    limite = hoje - dt.timedelta(days=dias_guardados)
    for arq in PASTA_DIAS.glob("*.tsv.gz"):
        if dt.date.fromisoformat(arq.name[:10]) < limite:
            arq.unlink()


def carregar_dias(ate, quantos):
    """Lê as fotos mais recentes (até a data 'ate'). Devolve [(data, {tconst: votos totais})]."""
    datas = sorted(dt.date.fromisoformat(a.name[:10]) for a in PASTA_DIAS.glob("*.tsv.gz"))
    datas = [d for d in datas if d <= ate][-quantos:]
    resultado = []
    for d in datas:
        votos = {}
        for campos in ler_tsv_gz(PASTA_DIAS / f"{d.isoformat()}.tsv.gz"):
            ep = campos[2] if len(campos) > 2 else ""
            votos[campos[0]] = int(campos[1]) + (int(ep) if ep else 0)
        resultado.append((d, votos))
    return resultado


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
        por_dia = (v1 - v0) / dias
        for k in range(1, dias + 1):
            ritmo[d0 + dt.timedelta(days=k)] = por_dia
    return ritmo


def volume_diario(fotos):
    """Total de votos novos por dia, somando todos os títulos acompanhados."""
    pontos = []
    for (d0, f0), (d1, f1) in zip(fotos, fotos[1:]):
        total = sum(max(v - f0[t], 0) for t, v in f1.items() if t in f0)
        pontos.append((d0, d1, total))
    vol = {}
    for d0, d1, total in pontos:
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
    return classe, razao, math.exp(inclinacao) - 1, regularidade


def calcular(cfg, fotos, meta, notas, n_episodios):
    hoje, votos_hoje = fotos[-1]
    inicio_hist = fotos[0][0]
    cfg_c = cfg["classificacao"]
    cfg_a = cfg["aceleracao"]
    dias_min = cfg_c["dias_minimos"]
    dias_curva = cfg["dias_na_curva"]
    piso = cfg["guardar_a_partir_de_votos"]
    ano_estreia = (hoje - dt.timedelta(days=cfg["estreia_dias"])).year

    # volume geral do IMDb por dia; fator 1,0 = dia normal
    vol = volume_diario(fotos)
    vol_ref = statistics.median(vol.values()) if vol else 0
    fator = {d: (v / vol_ref if vol_ref else 1.0) for d, v in vol.items()}

    def normalizar(ritmo):
        return {d: r / fator[d] if fator.get(d) else r for d, r in ritmo.items()}

    # janelas da aceleração
    fim_base = hoje - dt.timedelta(days=cfg_a["dias_recentes"])
    ini_base = max(inicio_hist, fim_base - dt.timedelta(days=cfg_a["dias_base_max"]))
    dias_base = (fim_base - ini_base).days
    tem_aceleracao = dias_base >= cfg_a["dias_base_min"]
    k = cfg_a["suavizacao_votos_dia"]
    dias_recentes = [hoje - dt.timedelta(days=i) for i in range(cfg_a["dias_recentes"])]
    dias_da_base = [fim_base - dt.timedelta(days=i) for i in range(dias_base)]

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

        ritmo = espalhar(pontos)
        ritmo_n = normalizar(ritmo)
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
                classe, _, taxa, regular = classificar(ultimos, cfg_c)
                # salto de um dia: um único dia com muito mais votos que o normal da semana
                ordenados = sorted(ultimos)
                normal = ordenados[:-1][len(ordenados[:-1]) // 2]
                salto = (ordenados[-1] >= 50 and ordenados[-1] > 4 * max(normal, 1)
                         and ordenados[-2] < 2 * max(normal, 1))

        # ---- aceleração: ritmo desta semana contra o ritmo normal do próprio título
        aceleracao = recente_dia = base_dia = None
        if tem_aceleracao:
            rec = [ritmo_n[d] for d in dias_recentes if d in ritmo_n]
            if rec:
                recente_dia = sum(rec) / len(rec)
                primeiro_d, primeiro_v = pontos[0]
                if primeiro_d >= fim_base:
                    # o título nem era acompanhado antes desta semana: tinha menos de
                    # 'guardar_a_partir_de_votos' votos, então o ritmo normal era quase zero
                    base_dia = 0.0
                else:
                    base = []
                    # dias antes da primeira foto do título (ele tinha menos votos que o piso):
                    # estima que saiu de metade do piso até o valor da primeira foto
                    descobertos = (primeiro_d - ini_base).days
                    if descobertos > 0:
                        partida = min(piso / 2, primeiro_v)
                        estimado = (primeiro_v - partida) / descobertos
                    for d in dias_da_base:
                        if d in ritmo_n:
                            base.append(ritmo_n[d])
                        elif d <= primeiro_d and descobertos > 0:
                            base.append(estimado / fator.get(d, 1.0) if fator.get(d) else estimado)
                    base_dia = sum(base) / len(base) if base else None
                if base_dia is not None:
                    aceleracao = (max(recente_dia, 0) + k) / (max(base_dia, 0) + k)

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
            "episodios": n_episodios.get(tconst, 0),
            "votos": v_hoje,
            "novos_hoje": round(novos_hoje, 1),
            "cresc_hoje_pct": round(cresc_hoje, 3),
            "media_7d": round(media_dia, 1),
            "novos_semana": round(novos_semana),
            "cresc_pct": round(cresc, 3),
            "dias_janela": dias_janela,
            "aceleracao": round(aceleracao, 2) if aceleracao is not None else None,
            "ritmo_recente": round(recente_dia, 1) if recente_dia is not None else None,
            "ritmo_normal": round(base_dia, 1) if base_dia is not None else None,
            "classe": classe,
            "taxa_diaria": round(taxa, 3) if taxa is not None else None,
            "regularidade": round(regular, 2) if regular is not None else None,
            "salto": salto,
            "estreia": bool(m["ano"] and m["ano"] >= ano_estreia),
            "curva": curva,
        })

    ordem = "aceleracao" if tem_aceleracao else "cresc_pct"
    titulos.sort(key=lambda t: (t[ordem] is not None, t[ordem] or 0, t["cresc_pct"]), reverse=True)
    for i, t in enumerate(titulos, 1):
        t["posicao"] = i

    extra = {
        "ordem_padrao": ordem,
        "aceleracao_disponivel": tem_aceleracao,
        "dias_para_aceleracao": max(0, cfg_a["dias_recentes"] + cfg_a["dias_base_min"] - (hoje - inicio_hist).days),
        "volume_diario": [
            {"data": d.isoformat(), "votos": round(v), "fator": round(fator[d], 2)}
            for d, v in sorted(vol.items())
        ][-dias_curva:],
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


# ---------------------------------------------------------------- principal

def main():
    cfg = carregar_config()
    tipos = set(cfg["tipos"])
    piso = cfg["guardar_a_partir_de_votos"]
    somar_ep = cfg.get("somar_votos_dos_episodios", True) and bool(tipos & TIPOS_SERIE)

    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        log("Baixando notas e votos...")
        modificado = baixar("title.ratings.tsv.gz", tmp / "ratings.tsv.gz")
        hoje = (modificado.astimezone(dt.timezone.utc).date() if modificado
                else dt.datetime.now(dt.timezone.utc).date())
        log(f"  arquivo do IMDb de {hoje}")

        votos, notas = {}, {}
        for tconst, nota, n in ler_tsv_gz(tmp / "ratings.tsv.gz"):
            votos[tconst] = int(n)
            notas[tconst] = nota
        log(f"  {len(votos):,} títulos com nota")

        log("Baixando nomes e tipos dos títulos...")
        baixar("title.basics.tsv.gz", tmp / "basics.tsv.gz")
        meta = {}
        for campos in ler_tsv_gz(tmp / "basics.tsv.gz"):
            tconst = campos[0]
            if campos[1] in tipos and tconst in votos:
                ano, fim = campos[5], campos[6]
                meta[tconst] = {
                    "tipo": campos[1], "titulo": campos[2], "original": campos[3],
                    "ano": int(ano) if ano.isdigit() else None,
                    "ano_fim": int(fim) if fim.isdigit() else None,
                    "generos": [] if campos[8] == "\\N" else campos[8].split(","),
                }

        soma_ep, n_episodios = {}, {}
        if somar_ep:
            log("Baixando a lista de episódios...")
            baixar("title.episode.tsv.gz", tmp / "episode.tsv.gz")
            for campos in ler_tsv_gz(tmp / "episode.tsv.gz"):
                ep, serie = campos[0], campos[1]
                if ep in votos and serie in meta and meta[serie]["tipo"] in TIPOS_SERIE:
                    soma_ep[serie] = soma_ep.get(serie, 0) + votos[ep]
                    n_episodios[serie] = n_episodios.get(serie, 0) + 1
            log(f"  {sum(n_episodios.values()):,} episódios somados em {len(soma_ep):,} séries")

    foto = {}
    for t in meta:
        if votos[t] + soma_ep.get(t, 0) >= piso:
            foto[t] = (votos[t], soma_ep.get(t, 0))
    meta = {t: meta[t] for t in foto}
    notas = {t: float(notas[t]) for t in foto}
    log(f"  {len(foto):,} filmes/séries entram no histórico ({piso}+ votos)")

    salvar_dia(hoje, foto)
    apagar_antigos(hoje, cfg["dias_guardados"])

    precisa = max(cfg["dias_na_curva"],
                  cfg["aceleracao"]["dias_recentes"] + cfg["aceleracao"]["dias_base_max"],
                  cfg["classificacao"]["dias_minimos"]) + 1
    fotos = carregar_dias(hoje, precisa)
    dias_hist = len(list(PASTA_DIAS.glob("*.tsv.gz")))
    log(f"Fotos guardadas: {dias_hist} (de {fotos[0][0]} a {hoje})")

    if len(fotos) >= 2:
        titulos, diag, extra = calcular(cfg, fotos, meta, notas, n_episodios)
    else:
        titulos, diag, extra = [], None, {
            "ordem_padrao": "cresc_pct", "aceleracao_disponivel": False,
            "dias_para_aceleracao": cfg["aceleracao"]["dias_recentes"] + cfg["aceleracao"]["dias_base_min"],
            "volume_diario": [],
        }
    log(f"Títulos que passaram no filtro: {len(titulos):,} (ordem: {extra['ordem_padrao']})")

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
