"""
IMDb em alta — coletor da divisão de notas (1 a 10). Roda no seu PC.

O que faz, uma vez por dia:
1. Baixa a lista do dia (coleta.json) publicada pela página do projeto.
2. Abre o IMDb no Edge, escondido, e pede a divisão de notas de cada título da
   lista ao mesmo serviço que as páginas do IMDb usam (50 títulos por pedido).
3. Manda para o GitHub (ramo "notas") só os títulos cuja divisão mudou desde a
   última coleta, num arquivo por dia.
4. Mostra uma notificação do Windows dizendo se terminou ou se deu erro.

Arquivos na pasta do coletor:
- token.txt   chave do GitHub (só pode gravar neste projeto). Não compartilhe.
- estado.json última divisão enviada de cada título e o dia da última coleta.
- coletor.log o que aconteceu em cada execução.
"""
import base64
import datetime as dt
import gzip
import io
import json
import subprocess
import sys
import time
import traceback
import urllib.error
import urllib.request
from pathlib import Path

PASTA = Path(__file__).resolve().parent
ESTADO = PASTA / "estado.json"
TOKEN = PASTA / "token.txt"
LOG = PASTA / "coletor.log"

REPO = "matheuzinhomermo/imdb-em-alta"
RAMO = "notas"
LISTA = "https://matheuzinhomermo.github.io/imdb-em-alta/coleta.json"
LOTE = 50          # títulos por pedido
PARALELO = 4       # pedidos ao mesmo tempo
ESPERAR_LISTA_HORAS = 5   # se a lista de hoje ainda não saiu, espera até isso
INTERVALO_MIN = 15        # de quanto em quanto tempo olha de novo


def log(msg):
    linha = f"{dt.datetime.now():%Y-%m-%d %H:%M:%S}  {msg}"
    print(linha, flush=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(linha + "\n")


def avisar(titulo, texto):
    """Notificação do Windows (canto da tela). Se falhar, só registra no log."""
    t = titulo.replace("'", "''")
    x = texto.replace("'", "''")
    ps = (
        "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null;"
        "$xml = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02);"
        f"$t = $xml.GetElementsByTagName('text'); $t.Item(0).AppendChild($xml.CreateTextNode('{t}')) | Out-Null;"
        f"$t.Item(1).AppendChild($xml.CreateTextNode('{x}')) | Out-Null;"
        "$app = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe';"
        "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show([Windows.UI.Notifications.ToastNotification]::new($xml))"
    )
    try:
        subprocess.run(["powershell", "-NoProfile", "-Command", ps], timeout=30,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception as e:
        log(f"(não deu para mostrar a notificação: {e})")


def ler_estado():
    if ESTADO.exists():
        return json.loads(ESTADO.read_text(encoding="utf-8"))
    return {"ultima_lista": None, "ultimo_mes_mensal": None, "notas": {}}


def gravar_estado(estado):
    tmp = ESTADO.with_suffix(".tmp")
    tmp.write_text(json.dumps(estado, separators=(",", ":")), encoding="utf-8")
    tmp.replace(ESTADO)


def baixar_lista():
    req = urllib.request.Request(f"{LISTA}?t={int(time.time())}", headers={"Cache-Control": "no-cache"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode("utf-8"))


# ---------------------------------------------------------------- GitHub

def github(metodo, caminho, corpo=None):
    token = TOKEN.read_text(encoding="utf-8").strip()
    dados = json.dumps(corpo).encode() if corpo is not None else None
    req = urllib.request.Request(f"https://api.github.com/repos/{REPO}/{caminho}", data=dados, method=metodo,
                                 headers={"Authorization": f"Bearer {token}",
                                          "Accept": "application/vnd.github+json",
                                          "Content-Type": "application/json",
                                          "User-Agent": "imdb-em-alta-coletor"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def garantir_ramo():
    """Cria o ramo 'notas' (separado do resto do projeto) se ainda não existir."""
    status, _ = github("GET", f"git/ref/heads/{RAMO}")
    if status == 200:
        return
    leia = ("Divisão de notas (1 a 10) coletada pelo coletor no PC.\n"
            "Um arquivo por dia em notas/, só com os títulos que mudaram desde a coleta anterior.\n")
    s1, arvore = github("POST", "git/trees", {"tree": [{"path": "LEIA-ME.md", "mode": "100644",
                                                        "type": "blob", "content": leia}]})
    s2, commit = github("POST", "git/commits", {"message": "Início do ramo de notas",
                                                "tree": arvore.get("sha"), "parents": []})
    s3, _ = github("POST", "git/refs", {"ref": f"refs/heads/{RAMO}", "sha": commit.get("sha")})
    if s3 != 201:
        raise RuntimeError(f"não consegui criar o ramo '{RAMO}' no GitHub ({s1}/{s2}/{s3}). "
                           "Confira se a chave tem permissão de gravar conteúdo neste projeto.")
    log(f"Ramo '{RAMO}' criado no GitHub.")


def enviar(caminho, conteudo, mensagem):
    status, atual = github("GET", f"contents/{caminho}?ref={RAMO}")
    corpo = {"message": mensagem, "branch": RAMO, "content": base64.b64encode(conteudo).decode()}
    if status == 200 and isinstance(atual, dict) and atual.get("sha"):
        corpo["sha"] = atual["sha"]
    status, resp = github("PUT", f"contents/{caminho}", corpo)
    if status not in (200, 201):
        raise RuntimeError(f"o GitHub recusou o envio ({status}): {resp.get('message', '')}")


# ---------------------------------------------------------------- coleta

JS_COLETA = """
async ([ids, lote, paralelo]) => {
  const cab = {'x-imdb-client-name': 'imdb-web-next-localized', 'x-imdb-user-language': 'pt-BR', 'x-imdb-user-country': 'BR'};
  const res = {}, falhas = [];
  const pedir = async (grupo) => {
    const q = '{' + grupo.map((id, i) => `t${i}:title(id:"${id}"){...h}`).join(' ') +
      '} fragment h on Title{id aggregateRatingsBreakdown{histogram{histogramValues{rating voteCount}}}}';
    for (let tentativa = 0; tentativa < 3; tentativa++) {
      try {
        const r = await fetch('https://caching.graphql.imdb.com/?query=' + encodeURIComponent(q), {credentials: 'omit', headers: cab});
        if (r.status !== 200) throw new Error('status ' + r.status);
        const j = await r.json();
        for (const v of Object.values(j.data || {})) {
          if (!v) continue;
          const h = Array(10).fill(0);
          for (const x of (v.aggregateRatingsBreakdown?.histogram?.histogramValues || [])) h[x.rating - 1] = x.voteCount;
          res[v.id] = h;
        }
        return;
      } catch (e) { await new Promise(ok => setTimeout(ok, 2000 * (tentativa + 1))); }
    }
    falhas.push(...grupo);
  };
  const grupos = [];
  for (let i = 0; i < ids.length; i += lote) grupos.push(ids.slice(i, i + lote));
  let k = 0;
  const trabalhador = async () => { while (k < grupos.length) { const g = grupos[k++]; await pedir(g); } };
  await Promise.all(Array.from({length: paralelo}, trabalhador));
  return {res, falhas};
}
"""


def coletar(ids):
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        navegador = p.chromium.launch(channel="msedge", headless=True)
        pagina = navegador.new_page(locale="pt-BR")
        pagina.goto("https://www.imdb.com/", wait_until="domcontentloaded", timeout=120000)
        resultado = {}
        falhas = []
        for i in range(0, len(ids), 2000):  # em blocos, para não deixar a página travada muito tempo
            r = pagina.evaluate(JS_COLETA, [ids[i:i + 2000], LOTE, PARALELO])
            resultado.update(r["res"])
            falhas += r["falhas"]
        navegador.close()
    return resultado, falhas


def montar_ids(lista, estado, mes):
    """Filmes e episódios das séries da lista diária; uma vez por mês, também a lista mensal."""
    eps = lista.get("episodios", {})
    ids = list(lista["diaria"]["filme"])
    for s in lista["diaria"]["serie"]:
        ids += eps.get(s, []) or [s]
    mensal = estado.get("ultimo_mes_mensal") != mes
    if mensal:
        for t in lista.get("mensal", []):
            ids += eps.get(t, []) or [t]
    vistos, unicos = set(), []
    for t in ids:
        if t not in vistos:
            vistos.add(t)
            unicos.append(t)
    return unicos, mensal


def arquivo_do_dia(lista_data, coletado_em, mudou):
    texto = io.StringIO()
    texto.write(f"coletado_em={coletado_em}\nlista={lista_data}\n")
    texto.write("tconst\t" + "\t".join(f"nota_{i}" for i in range(1, 11)) + "\n")
    for t in sorted(mudou):
        texto.write(t + "\t" + "\t".join(str(x) for x in mudou[t]) + "\n")
    bruto = io.BytesIO()
    with gzip.GzipFile(fileobj=bruto, mode="wb", mtime=0) as gz:
        gz.write(texto.getvalue().encode("utf-8"))
    return bruto.getvalue()


def main():
    estado = ler_estado()
    inicio_espera = time.time()
    avisou_espera = False
    while True:
        lista = baixar_lista()
        if lista.get("data") != estado.get("ultima_lista"):
            break
        if time.time() - inicio_espera > ESPERAR_LISTA_HORAS * 3600:
            log(f"A lista nova ainda não saiu; a última ({lista.get('data')}) já foi coletada. Tento de novo depois.")
            return
        if not avisou_espera:
            log(f"Lista {lista.get('data')} já coletada; esperando a lista nova (olho a cada {INTERVALO_MIN} min).")
            avisou_espera = True
        time.sleep(INTERVALO_MIN * 60)

    agora = dt.datetime.now().astimezone()
    mes = agora.strftime("%Y-%m")
    ids, mensal = montar_ids(lista, estado, mes)
    log(f"Lista {lista['data']}: {len(ids):,} títulos para coletar" + (" (inclui a coleta mensal)" if mensal else ""))
    t0 = time.time()
    hist, falhas = coletar(ids)
    minutos = (time.time() - t0) / 60
    log(f"Coletados {len(hist):,} em {minutos:.1f} min; {len(falhas)} falharam.")
    if not hist:
        raise RuntimeError("nenhuma divisão de notas veio do IMDb (bloqueio ou sem internet?)")

    antigas = estado.get("notas", {})
    mudou = {t: h for t, h in hist.items() if antigas.get(t) != h}
    garantir_ramo()
    conteudo = arquivo_do_dia(lista["data"], agora.isoformat(timespec="minutes"), mudou)
    enviar(f"notas/{lista['data']}.tsv.gz", conteudo,
           f"Notas coletadas em {agora:%d/%m %H:%M} ({len(mudou):,} títulos mudaram)")
    antigas.update(hist)
    estado.update({"ultima_lista": lista["data"], "notas": antigas})
    if mensal:
        estado["ultimo_mes_mensal"] = mes
    gravar_estado(estado)
    log(f"Enviado: {len(mudou):,} títulos mudaram.")
    aviso = f"{len(hist):,} títulos em {max(minutos, 0.1):.1f} min; {len(mudou):,} mudaram."
    if falhas:
        aviso += f" {len(falhas)} não vieram (tento de novo amanhã)."
    avisar("Coleta de notas terminada", aviso)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        log("ERRO: " + "".join(traceback.format_exception(e)).strip())
        avisar("Coleta de notas com erro", f"{e}"[:200] + " — veja coletor.log na pasta imdb-coletor.")
        sys.exit(1)
